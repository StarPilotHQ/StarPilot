"""Map picture and next maneuver for driving models that take navigation inputs."""
import math
import struct
import time

import numpy as np

from openpilot.starpilot.models.nav_models import NAV_MODELS, STEERING_ONLY

ENDPOINT = 'navModelInputs'
PARAM = 'NavAutoDrive'
SIZE = 256
COMMANDS = 46
HEADER = struct.Struct('<Q??6x')  # monotonic ns, map valid, maneuver valid
VECTOR_BYTES = (COMMANDS + 1) * 4
PACKET_SIZE = HEADER.size + VECTOR_BYTES + SIZE * SIZE
AROUND_CAR_SHAPE = (3, SIZE, SIZE)
AROUND_CAR_NUMBERS = 45
AROUND_CAR_PACKET_SIZE = HEADER.size + AROUND_CAR_NUMBERS * 4 + 3 * SIZE * SIZE
MAP_AGE_NS = 500_000_000
APPLIED = 'navModelApplied'
APPLIED_HEADER = struct.Struct('<Q??H')  # monotonic ns of the model frame, map given to it, it slows for turns itself, age of that map in ms
APPLIED_AGE_NS = 200_000_000
MANEUVER_AGE_NS = 2_000_000_000
NAV_AGE_NS = MANEUVER_AGE_NS - MAP_AGE_NS  # what goes into a packet stays under the limit while the packet is held
MAX_DISTANCE_M = 2000.  # farther than this the model refuses lane changes and asks for speed
TURN_DESIRES = (1, 2, 5, 6)  # turn left/right and keep left/right: the map gives these instead

# Valhalla maneuver types the model was trained on, from Mapbox step wording.
SIDED = {  # (straight, right, left)
  'depart': (1, 2, 3), 'arrive': (4, 5, 6),
  'on ramp': (17, 18, 19), 'off ramp': (20, 20, 21), 'fork': (22, 23, 24),
  'roundabout': (26, 26, 26), 'rotary': (26, 26, 26), 'roundabout turn': (26, 26, 26),
  'exit roundabout': (27, 27, 27), 'exit rotary': (27, 27, 27), 'notification': (28, 28, 28),
}
TURNS = {'straight': 8, 'slightright': 9, 'right': 10, 'sharpright': 11, 'uturn': 13,
         'sharpleft': 14, 'left': 15, 'slightleft': 16}
FIRST_DRIVEN = 7  # depart and arrive types sit below this and are not fed


def valhalla_type(kind: str, modifier: str) -> int | None:
  if not kind or kind == 'merge':
    return None  # Valhalla gives no maneuver at a merge, so the model never saw one
  side = modifier.replace(' ', '').lower()
  if kind in SIDED:
    straight, right, left = SIDED[kind]
    return right if 'right' in side else left if 'left' in side else straight
  return TURNS.get(side, 8)


def maneuver_vector(nav, speed: float, now_ns: int) -> np.ndarray | None:
  """One-hot of the next driven maneuver and its distance in hundreds of meters, or None when stale."""
  stamp = nav.locationMonoTime or nav.frameMonoTime
  if not 0 < stamp <= now_ns or not 0 <= now_ns - nav.frameMonoTime <= NAV_AGE_NS or not math.isfinite(speed):
    return None
  driven = max(0., speed) * (now_ns - stamp) * 1e-9
  vector = np.zeros(COMMANDS + 1, dtype=np.float32)
  for maneuver in (nav.instruction, nav.nextManeuver):
    command = valhalla_type(maneuver.maneuverType, maneuver.maneuverModifier)
    distance = maneuver.distanceMeters - driven
    if command is not None and command >= FIRST_DRIVEN and math.isfinite(distance) and distance >= 0:
      vector[command], vector[-1] = 1, min(distance, MAX_DISTANCE_M) / 100
      break
  return vector


def enabled(params) -> bool:
  from openpilot.common.params import UnknownKeyName
  try:
    return params.get_bool(PARAM)
  except (UnknownKeyName, OSError, RuntimeError):
    return False


def encode(stamp_ns: int, image: np.ndarray | None, vector: np.ndarray | None) -> bytes:
  picture = np.zeros((SIZE, SIZE), dtype=np.uint8) if image is None else image
  numbers = np.zeros(COMMANDS + 1, dtype=np.float32) if vector is None else vector
  return HEADER.pack(stamp_ns, image is not None, vector is not None) + numbers.astype('<f4', copy=False).tobytes() + picture.tobytes()


def decode(packet: bytes | None, now_ns: int) -> tuple[np.ndarray | None, np.ndarray | None]:
  """(map, maneuver vector) from a packet; None for whichever is missing, invalid or stale."""
  if packet is None or len(packet) != PACKET_SIZE:
    return None, None
  stamp, map_valid, vector_valid = HEADER.unpack_from(packet)
  if not 0 <= now_ns - stamp <= MAP_AGE_NS:
    return None, None
  vector = np.frombuffer(packet, '<f4', count=COMMANDS + 1, offset=HEADER.size)
  image = np.frombuffer(packet, np.uint8, offset=HEADER.size + VECTOR_BYTES).reshape(SIZE, SIZE)
  if not np.isfinite(vector).all():
    vector_valid = False
  return image if map_valid else None, vector if vector_valid else None


def encode_around_car(stamp_ns: int, drawn: tuple[np.ndarray, np.ndarray] | None) -> bytes:
  if drawn is None:
    return HEADER.pack(stamp_ns, False, False) + bytes(AROUND_CAR_PACKET_SIZE - HEADER.size)
  picture, numbers = drawn
  return HEADER.pack(stamp_ns, True, True) + numbers.astype('<f4', copy=False).tobytes() + picture.tobytes()


def decode_around_car(packet: bytes | None, now_ns: int) -> tuple[np.ndarray | None, np.ndarray | None]:
  """(picture, numbers), both or neither."""
  if packet is None or len(packet) != AROUND_CAR_PACKET_SIZE:
    return None, None
  stamp, valid, _ = HEADER.unpack_from(packet)
  numbers = np.frombuffer(packet, '<f4', count=AROUND_CAR_NUMBERS, offset=HEADER.size)
  if not valid or not 0 <= now_ns - stamp <= MAP_AGE_NS or not np.isfinite(numbers).all():
    return None, None
  return np.frombuffer(packet, np.uint8, offset=HEADER.size + AROUND_CAR_NUMBERS * 4).reshape(AROUND_CAR_SHAPE), numbers


class ModelFeed:
  """modeld's side: the latest packet, applied to a model's nav inputs every frame."""

  def __init__(self, sock, applied=None):
    self.sock = sock
    self.applied = applied
    self.packet = None
    self.map_given = False

  @classmethod
  def open(cls, params, model):
    try:
      npy = getattr(model, 'npy', {})
      if enabled(params) and 'nav_map' in npy and 'navigation' in npy:
        from openpilot.cereal import messaging
        return cls(messaging.sub_sock(ENDPOINT, conflate=True), messaging.pub_sock(APPLIED))
    except Exception:
      pass
    return None

  def fill(self, model, inputs: dict, desire: np.ndarray, now_ns: int | None = None) -> None:
    self.map_given = False
    if 'nav_map' not in getattr(model, 'npy', ()):
      return
    try:
      packet = self.sock.receive(non_blocking=True)
    except Exception:
      packet = None
    if packet is not None:
      self.packet = packet
    now_ns = time.monotonic_ns() if now_ns is None else now_ns
    around_car = np.shape(model.npy['nav_map'])[-3:] == AROUND_CAR_SHAPE
    image, vector = (decode_around_car if around_car else decode)(self.packet, now_ns)
    inputs['nav_map'] = 0. if image is None else image
    inputs['navigation'] = 0. if vector is None else vector
    if image is not None:
      desire[list(TURN_DESIRES)] = 0.
      self.map_given = True
    if self.applied is not None:
      try:
        age = (now_ns - HEADER.unpack_from(self.packet)[0]) // 1_000_000 if image is not None else 0
        self.applied.send(APPLIED_HEADER.pack(now_ns, image is not None, getattr(model, 'model_id', '') not in STEERING_ONLY, min(max(age, 0), 65535)))
      except Exception:
        pass


class PlanFeed:
  """plannerd's side: whether the model slows for the route map it was given on its latest frame."""

  def __init__(self, sock):
    self.sock = sock
    self.stamp, self.valid = 0, False

  @classmethod
  def open(cls, params):
    try:
      if enabled(params):
        from openpilot.cereal import messaging
        return cls(messaging.sub_sock(APPLIED, conflate=True))
    except Exception:
      pass
    return None

  def live(self, now_ns: int | None = None) -> bool:
    try:
      note = self.sock.receive(non_blocking=True)
      if note is not None:
        self.stamp, given, slows, _ = APPLIED_HEADER.unpack(note) if len(note) == APPLIED_HEADER.size else (0, False, False, 0)
        self.valid = given and slows
    except Exception:
      self.valid = False
    now_ns = time.monotonic_ns() if now_ns is None else now_ns
    return bool(self.valid and 0 <= now_ns - self.stamp <= APPLIED_AGE_NS)
