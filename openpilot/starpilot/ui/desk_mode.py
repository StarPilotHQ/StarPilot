"""Desk mode: turn the small screen upside down while the comma sits tilted on a desk, offroad only."""

import json
import math
import time

from openpilot.starpilot.saved_source import read_saved

KEY = "deskMode"
PARAM_KEY = "OnroadCustomizations"
MAX_BYTES = 16384
FLIP_BELOW_DEG = 80.0
UPRIGHT_ABOVE_DEG = 85.0
HOLD_S = 1.0
STALE_S = 3.0


def saved_enabled(params) -> bool:
  try:
    raw, readable = read_saved(params, PARAM_KEY, MAX_BYTES)
    if not readable or not raw:
      return False
    document = json.loads(raw)
    return isinstance(document, dict) and document.get(KEY) is True
  except (AttributeError, OSError, TypeError, ValueError, UnicodeError, RecursionError):
    return False


def screen_angle(v) -> float | None:
  """Degrees between the screen's up edge and level ground: 90 mounted upright, 0 lying flat, below 0 upside down."""
  try:
    x, y, z = (float(a) for a in v)
  except (TypeError, ValueError):
    return None
  norm = math.sqrt(x * x + y * y + z * z)
  if not math.isfinite(norm) or not 5.0 <= norm <= 15.0:
    return None
  return math.degrees(math.asin(max(-1.0, min(1.0, x / norm))))


def wants_flip(angle: float, flipped: bool) -> bool:
  return angle < (UPRIGHT_ABOVE_DEG if flipped else FLIP_BELOW_DEG)


class DeskMode:
  def __init__(self, read=None, clock=time.monotonic):
    self._read = read
    self._clock = clock
    self._sock = None
    self.flipped = False
    self._since = None
    self._last_sample = None

  def _latest(self):
    if self._read is not None:
      return self._read()
    from openpilot.cereal import messaging
    if self._sock is None:
      self._sock = messaging.sub_sock("accelerometer", conflate=True, timeout=0)
    msg = messaging.recv_one_or_none(self._sock)
    if msg is None or msg.which() != "accelerometer":
      return None
    event = msg.accelerometer
    if event.which() != "acceleration":
      return None
    return list(event.acceleration.v)

  def reset(self) -> bool:
    self._sock = None
    self.flipped = False
    self._since = None
    self._last_sample = None
    return False

  def update(self, enabled: bool, onroad: bool) -> bool:
    if not enabled or onroad:
      return self.reset()
    now = self._clock()
    try:
      angle = screen_angle(self._latest())
    except Exception:
      angle = None
    if angle is None:
      if self._last_sample is None or now - self._last_sample > STALE_S:
        self.flipped = False
        self._since = None
      return self.flipped
    self._last_sample = now
    if wants_flip(angle, self.flipped) == self.flipped:
      self._since = None
    elif self._since is None:
      self._since = now
    elif now - self._since >= HOLD_S:
      self.flipped = not self.flipped
      self._since = None
    return self.flipped
