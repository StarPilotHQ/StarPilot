import math
from dataclasses import dataclass

from opendbc.can import CANParser
from opendbc.car import Bus, structs
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.interfaces import RadarInterfaceBase
from opendbc.car.hyundai import escc
from opendbc.car.hyundai.hyundaicanfd import CanBus
from opendbc.car.hyundai.values import (CAR, DBC, HyundaiFlags, HYUNDAI_MRR35_RADAR_DBC, HYUNDAI_MRR30_RADAR_DBC,
                                        HYUNDAI_GV70_RADAR_DBC, HYUNDAI_G90_RADAR_DBC, is_blended)

RADAR_START_ADDR = 0x500
RADAR_MSG_COUNT = 32
G90_RADAR_MSG_COUNT = 64
G90_RADAR_CYCLE_NS = 20_000_000
MRREVO14F_RADAR_START_ADDR = 0x602
MRREVO14F_RADAR_MSG_COUNT = 16
MRREVO14F_RADAR_CYCLE_NS = 20_000_000  # track messages are published at 50 Hz
MRR30_RADAR_START_ADDR = 0x210
MRR30_RADAR_MSG_COUNT = 16
MRR30_RADAR_CYCLE_NS = 20_000_000
GV70_RADAR_CYCLE_NS = 50_000_000
MRR35_RADAR_START_ADDR = 0x3A5
MRR35_RADAR_MSG_COUNT = 32
MRR35_RADAR_CYCLE_NS = 50_000_000  # 20 Hz
I30_RADAR_IDLE_UPDATES = 10  # 100 ms without a complete radar cycle

# 2022+ Kia Stinger: 10 object slots x 3 frames (0x238..0x255, 8 bytes, 50 Hz) on bus 1. No radar DBC; decoded by hand.
STINGER_2022_RADAR_BUS = 1
STINGER_2022_RADAR_START_ADDR = 0x238
STINGER_2022_RADAR_SLOT_COUNT = 10
STINGER_2022_RADAR_MSG_COUNT = 30
STINGER_2022_MAX_TRIPLET_SPAN_NS = 20_000_000

# Suppress measured near-centre stopped-lead speed undershoot without changing oncoming tracks.
STINGER_2022_STOP_UNDERSHOOT_SPEED = -0.7  # m/s
STINGER_2022_STOP_UNDERSHOOT_MAX_LATERAL = 2.0  # m

# Measured radar/wheel-speed bias; taper to zero at standstill.
STINGER_2022_EGO_SPEED_OFFSET = 0.14  # m/s
STINGER_2022_EGO_SPEED_OFFSET_RAMP = 1.0  # m/s


def stinger_2022_radar(CP) -> bool:
  return CP.carFingerprint == CAR.KIA_STINGER_2022


def stinger_2022_radar_available(fingerprint) -> bool:
  return all(fingerprint[STINGER_2022_RADAR_BUS].get(addr) == 8
             for addr in range(STINGER_2022_RADAR_START_ADDR, STINGER_2022_RADAR_START_ADDR + STINGER_2022_RADAR_MSG_COUNT))


def _field(dat: bytes, start: int, size: int) -> int:
  return (int.from_bytes(dat, "big") >> (64 - start - size)) & ((1 << size) - 1)


@dataclass(frozen=True)
class Stinger2022CandidateObject:
  slot: int
  object_id: int
  cycle: int
  type_raw: int
  distance: float
  lateral_raw: float
  absolute_speed: float

  def relative_speed(self, ego_speed: float) -> float:
    if not math.isfinite(ego_speed):
      raise ValueError("ego speed must be finite")
    radar_ego_speed = ego_speed - STINGER_2022_EGO_SPEED_OFFSET * min(max(ego_speed, 0.0) / STINGER_2022_EGO_SPEED_OFFSET_RAMP, 1.0)
    return self.settled_absolute_speed() - radar_ego_speed

  def settled_absolute_speed(self) -> float:
    if STINGER_2022_STOP_UNDERSHOOT_SPEED < self.absolute_speed < 0.0 and \
       abs(self.lateral_raw) < STINGER_2022_STOP_UNDERSHOOT_MAX_LATERAL:
      return 0.0
    return self.absolute_speed


def decode_stinger_2022_triplet(slot: int, payloads: tuple[bytes, ...]) -> Stinger2022CandidateObject | None:
  if not 0 <= slot < STINGER_2022_RADAR_SLOT_COUNT or len(payloads) != 3 or any(len(dat) != 8 for dat in payloads):
    return None
  a, b, c = payloads
  cycle = _field(a, 44, 2)
  object_id = _field(a, 56, 7)
  if cycle != _field(b, 0, 2) or cycle != _field(c, 0, 2):
    return None
  if object_id != _field(b, 57, 7) or object_id != _field(c, 43, 7):
    return None
  distance_raw = _field(a, 0, 13)
  if object_id == 0 or distance_raw == 0:
    return None

  return Stinger2022CandidateObject(
    slot=slot, object_id=object_id, cycle=cycle, type_raw=_field(a, 13, 3),
    distance=distance_raw * 0.05, lateral_raw=_field(a, 16, 12) * 0.05 - 102.4,
    absolute_speed=_field(a, 32, 12) * 0.05 - 100.0,
  )


class Stinger2022ObjectDecoder:
  def __init__(self):
    self.frames: dict[tuple[int, int], tuple[int, bytes]] = {}

  def update(self, timestamp_ns: int, address: int, dat: bytes, bus: int) -> Stinger2022CandidateObject | None:
    end_addr = STINGER_2022_RADAR_START_ADDR + STINGER_2022_RADAR_MSG_COUNT
    if bus != STINGER_2022_RADAR_BUS or not STINGER_2022_RADAR_START_ADDR <= address < end_addr or len(dat) != 8:
      return None
    slot, part = divmod(address - STINGER_2022_RADAR_START_ADDR, 3)
    self.frames[slot, part] = (timestamp_ns, dat)
    if part != 2 or any((slot, i) not in self.frames for i in range(3)):
      return None
    triple = [self.frames[slot, i] for i in range(3)]
    times = [t for t, _ in triple]

    # Consume the complete cycle so repeated final frames cannot reuse old parts.
    for i in range(3):
      del self.frames[slot, i]

    if max(times) != timestamp_ns or max(times) - min(times) > STINGER_2022_MAX_TRIPLET_SPAN_NS:
      return None

    return decode_stinger_2022_triplet(slot, tuple(dat for _, dat in triple))


CAMERA_RADAR_PLATFORMS = frozenset((
  CAR.HYUNDAI_TUCSON_4TH_GEN, CAR.HYUNDAI_TUCSON_2025, CAR.HYUNDAI_TUCSON_HEV_2025,
  CAR.HYUNDAI_SANTA_CRUZ_1ST_GEN, CAR.KIA_SPORTAGE_5TH_GEN, CAR.KIA_EV6,
  CAR.GENESIS_GV60_EV_1ST_GEN, CAR.HYUNDAI_IONIQ_5, CAR.KIA_CARNIVAL_4TH_GEN,
  CAR.KIA_CARNIVAL_2025, CAR.KIA_K4_2025, CAR.HYUNDAI_KONA_2ND_GEN,
  CAR.HYUNDAI_KONA_HEV_2ND_GEN, CAR.HYUNDAI_SONATA_2024, CAR.HYUNDAI_SONATA_HEV_2024,
  CAR.HYUNDAI_IONIQ_6, CAR.KIA_K5_2025, CAR.KIA_NIRO_EV_2ND_GEN,
  CAR.KIA_NIRO_HEV_2ND_GEN, CAR.KIA_SORENTO_2024,
))
CAMERA_RADAR_DBC = {1: "hyundai_radar_210_21f_generated", 2: "hyundai_radar_3a5_3c4_generated"}


def camera_radar_lateral_sign(car_fw) -> float:
  for fw in car_fw:
    if fw.ecu != structs.CarParams.Ecu.fwdRadar or not fw.fwVersion.startswith(b"\xf1\x00"):
      continue
    tokens = fw.fwVersion[2:].split()
    if len(tokens) > 1 and tokens[1] == b"RDR":
      return 1.
    if tokens and tokens[0].endswith(b"__"):
      return -1.
  return 0.


def camera_radar_track_family(cp, fingerprint, car_fw) -> int:
  if cp.carFingerprint == CAR.HYUNDAI_I30_2026:
    # Classic CAN car, but the radar publishes the same CAN FD track bank on bus 1.
    bank = fingerprint.get(1, {})
    return int(bool(cp.flags & HyundaiFlags.CAMERA_SCC) and camera_radar_lateral_sign(car_fw) == 1. and
               all(bank.get(addr) == 32 for addr in range(MRR30_RADAR_START_ADDR, MRR30_RADAR_START_ADDR + MRR30_RADAR_MSG_COUNT)))
  if (cp.carFingerprint not in CAMERA_RADAR_PLATFORMS or not cp.flags & HyundaiFlags.CANFD_CAMERA_SCC or
      cp.flags & (HyundaiFlags.CANFD_LKA_STEER_MSG | HyundaiFlags.CANFD_ANGLE_STEERING) or
      not camera_radar_lateral_sign(car_fw)):
    return 0
  bus = fingerprint.get(CanBus(cp).ACAN, {})
  if all(bus.get(addr) == 32 for addr in range(MRR30_RADAR_START_ADDR, MRR30_RADAR_START_ADDR + MRR30_RADAR_MSG_COUNT)):
    return 1
  if all(bus.get(addr) == 24 for addr in range(MRR35_RADAR_START_ADDR, MRR35_RADAR_START_ADDR + MRR35_RADAR_MSG_COUNT)):
    return 2
  return 0


def blended_track_radar(CP) -> bool:
  # Exact mixed classic PT / HDA-II steering identity, independently observed
  # by the existing factory. Never relabel another classic or CANFD car.
  return bool(CP.brand == 'hyundai' and is_blended(CP) and CP.flags & HyundaiFlags.CANFD_LKA_STEER_MSG)


def radar_dbc(CP, camera_family: int = 0):
  if camera_family in CAMERA_RADAR_DBC:
    return CAMERA_RADAR_DBC[camera_family]
  return HYUNDAI_GV70_RADAR_DBC if blended_track_radar(CP) else DBC[CP.carFingerprint].get(Bus.radar)


def radar_bus(CP, camera_family: int = 0) -> int:
  if camera_family in CAMERA_RADAR_DBC:
    return CanBus(CP).ACAN
  offset = CanBus(CP).offset if CP.flags & HyundaiFlags.CANFD else 0
  # Frozen Ioniq 6 camera-SCC wiring exposes the MRR35 object bank on bus 1;
  # its LKA/HDA-II wiring and the other MRR35 cars expose it on bus 0.
  if CP.carFingerprint == CAR.HYUNDAI_IONIQ_6 and CP.flags & HyundaiFlags.CANFD_CAMERA_SCC:
    return offset + 1
  return offset

# POC for parsing corner radars: https://github.com/commaai/openpilot/pull/24221/


def get_radar_can_parser(CP, camera_family: int = 0):
  if stinger_2022_radar(CP):
    # Only the ego speed comes from a DBC; the object frames are decoded by hand (Stinger2022ObjectDecoder).
    return CANParser(DBC[CP.carFingerprint][Bus.pt], [("WHL_SPD11", 50)], 0)
  if radar_dbc(CP, camera_family) is None:
    return None

  start, count = radar_message_range(CP, camera_family)
  if camera_family in CAMERA_RADAR_DBC:
    slots = ("1_", "2_") if camera_family == 1 else ("",)
    state = "STATE_ALT" if camera_family == 1 else "STATE"
    names = [f"RADAR_TRACK_{addr:x}" for addr in range(start, start + count)]
    signals = tuple(slot + field for slot in slots for field in (state, "LONG_DIST", "LAT_DIST", "REL_SPEED"))
    return CANParser(radar_dbc(CP, camera_family), [(name, 20) for name in names], radar_bus(CP, camera_family), signals=dict.fromkeys(names, signals),
                     store_history=False)
  mrr35 = radar_dbc(CP, camera_family) == HYUNDAI_MRR35_RADAR_DBC
  g90 = radar_dbc(CP, camera_family) == HYUNDAI_G90_RADAR_DBC
  gv70 = radar_dbc(CP, camera_family) == HYUNDAI_GV70_RADAR_DBC
  messages = [(f"RADAR_TRACK_{addr:x}",
               20 if mrr35 and addr == start + count - 1 else
               float("nan") if mrr35 or g90 and addr >= start + RADAR_MSG_COUNT else 20 if gv70 else 50) for addr in range(start, start + count)]
  mrr30 = radar_dbc(CP, camera_family) == HYUNDAI_MRR30_RADAR_DBC
  # MRR35 publishes many unused/unknown fields in each object packet. Decode
  # the four consumed track fields, retaining parser integrity fields automatically.
  selected = ({name: ('STATE', 'LONG_DIST', 'LAT_DIST', 'REL_SPEED') for name, _ in messages} if mrr35 else None)
  if mrr30 or gv70:
    track_fields = tuple(f'{slot}_{field}' for slot in (1, 2) for field in ('STATE', 'LONG_DIST', 'LAT_DIST', 'REL_SPEED'))
    if gv70 and blended_track_radar(CP) and CP.openpilotLongitudinalControl:
      track_fields += ("1_MOTION_STATE", "2_MOTION_STATE")
    selected = {name: track_fields for name, _ in messages}
  elif g90 or radar_dbc(CP, camera_family) == "hyundai_kia_mando_front_radar_generated":
    selected = {name: ('STATE', 'AZIMUTH', 'LONG_DIST', 'REL_SPEED') for name, _ in messages}
  return CANParser(radar_dbc(CP, camera_family), messages, radar_bus(CP, camera_family) if mrr35 or mrr30 or gv70 else 1,
                   signals=selected, store_history=not g90)


def radar_message_range(CP, camera_family: int = 0) -> tuple[int, int]:
  if camera_family == 1:
    return MRR30_RADAR_START_ADDR, MRR30_RADAR_MSG_COUNT
  if camera_family == 2:
    return MRR35_RADAR_START_ADDR, MRR35_RADAR_MSG_COUNT
  if stinger_2022_radar(CP):
    return STINGER_2022_RADAR_START_ADDR, STINGER_2022_RADAR_MSG_COUNT
  if radar_dbc(CP, camera_family) == HYUNDAI_G90_RADAR_DBC:
    return RADAR_START_ADDR, G90_RADAR_MSG_COUNT
  if radar_dbc(CP, camera_family) in (HYUNDAI_MRR30_RADAR_DBC, HYUNDAI_GV70_RADAR_DBC):
    return MRR30_RADAR_START_ADDR, MRR30_RADAR_MSG_COUNT
  if radar_dbc(CP, camera_family) == HYUNDAI_MRR35_RADAR_DBC:
    return MRR35_RADAR_START_ADDR, MRR35_RADAR_MSG_COUNT
  if radar_dbc(CP, camera_family) == "hyundai_mrrevo14f_radar_generated":
    return MRREVO14F_RADAR_START_ADDR, MRREVO14F_RADAR_MSG_COUNT
  return RADAR_START_ADDR, RADAR_MSG_COUNT


class RadarInterface(RadarInterfaceBase):
  def __init__(self, CP, *, camera_family: int = 0):
    super().__init__(CP)
    self.use_escc = escc.selected(CP)
    if self.use_escc:
      self.rcp = CANParser(DBC[CP.carFingerprint][Bus.pt], [("ESCC", 50)], 0)
      self.rcp.message_states[escc.ADDRESS].require_exact_size = True
      self.rcp.message_states[escc.ADDRESS].timeout_threshold = escc.MAX_AGE_NS
      self.trigger_msg = escc.ADDRESS
      self.radar_off_can = False
      return
    self.camera_family = camera_family
    self.updated_messages = set()
    self.start_addr, self.msg_count = radar_message_range(CP, camera_family)
    self.g90 = radar_dbc(CP, camera_family) == HYUNDAI_G90_RADAR_DBC
    self.mrrevo14f = self.start_addr == MRREVO14F_RADAR_START_ADDR
    self.mrr35 = self.start_addr == MRR35_RADAR_START_ADDR
    self.gv70 = radar_dbc(CP, camera_family) == HYUNDAI_GV70_RADAR_DBC
    self.mrr30 = self.start_addr == MRR30_RADAR_START_ADDR and not self.gv70
    self.stinger_2022 = stinger_2022_radar(CP)
    self.camera_radar_sign = camera_radar_lateral_sign(CP.carFw) if camera_family in CAMERA_RADAR_DBC else 1.
    self.last_mrr35_trigger_ns = 0
    self.i30_radar = CP.carFingerprint == CAR.HYUNDAI_I30_2026
    self.i30_idle_updates = 0
    if self.stinger_2022:
      self.stinger_2022_decoder = Stinger2022ObjectDecoder()
      self.stinger_2022_objects: dict[int, Stinger2022CandidateObject] = {}
      self.v_ego = 0.0
    self.trigger_msg = self.start_addr + (RADAR_MSG_COUNT if self.g90 else self.msg_count) - 1

    self.palisade_state = None
    # Optional display input stays independent of carState and radar validity.
    if self.gv70 and blended_track_radar(CP) and CP.openpilotLongitudinalControl and not CP.radarUnavailable:
      self.adrv_camera = CANParser(DBC[CP.carFingerprint][Bus.pt], [("CAM_0x180", 33)], CanBus(CP).CAM, store_history=False)
      self.adrv_camera.message_states[0x180].require_exact_size = True
    self.radar_off_can = CP.radarUnavailable
    self.rcp = get_radar_can_parser(CP, camera_family)

  def update(self, can_strings):
    if self.use_escc:
      return escc.update_lead(self, can_strings)
    rr = self._update_radar(can_strings)
    if not self.i30_radar or self.radar_off_can:
      return rr

    # Factory cruise does not use these tracks. Losing them must not disengage steering:
    # keep publishing empty tracks at 20 Hz, so radard falls back to vision leads.
    self.i30_idle_updates = 0 if rr is not None else self.i30_idle_updates + 1
    lost = self.i30_idle_updates >= I30_RADAR_IDLE_UPDATES and self.i30_idle_updates % 5 == 0
    if lost or (rr is not None and rr.errors.canError):
      self.pts.clear()
      return structs.RadarData()
    return rr

  def _update_radar(self, can_strings):
    if self.radar_off_can or (self.rcp is None):
      return super().update(None)

    checked_mrr35 = self.mrr35 and (self.CP.carFingerprint == CAR.HYUNDAI_IONIQ_6 or self.camera_family == 2)
    if (self.g90 or self.mrr30 or self.gv70 or checked_mrr35) and can_strings:
      if self.palisade_state is not None and self.adrv_camera.update(can_strings):
        cam = self.adrv_camera.vl[0x180]
        # In-lane object in the first slot. Range calibration from yufeng66/opendbc ce883783.
        object_id = int(cam["OBJECT_ID"]) if cam["OBJECT_STATUS"] in (0x2D, 0x28) else 0
        self.palisade_state.adrv_camera = (self.adrv_camera.ts_nanos[0x180]["COUNTER"], object_id, cam["OBJECT_DISTANCE"])
      radar_bus = self.rcp.bus
      end_addr = self.start_addr + self.msg_count
      expected_length = 8 if self.g90 else 32 if self.mrr30 or self.gv70 else 24
      entries = [can_strings] if not isinstance(can_strings[0], list | tuple) else can_strings
      can_strings = [(timestamp, [frame for frame in frames if frame[2] == radar_bus and
                                  (not self.start_addr <= frame[0] < end_addr or len(frame[1]) == expected_length)])
                     for timestamp, frames in entries]

    vls = self.rcp.update(can_strings)
    self.updated_messages.update(vls)
    if self.stinger_2022:
      self._update_stinger_2022_tracks(can_strings)

    if self.trigger_msg not in self.updated_messages:
      return None

    if self.mrr35:
      trigger_ns = self.rcp.ts_nanos[self.trigger_msg]["LONG_DIST"]
      if trigger_ns <= self.last_mrr35_trigger_ns:
        self.updated_messages.clear()
        return None
      self.last_mrr35_trigger_ns = trigger_ns

    rr = self._update_stinger_2022() if self.stinger_2022 else self._update(self.updated_messages)
    self.updated_messages.clear()

    return rr

  def _update_stinger_2022_tracks(self, can_strings):
    if "WHL_SPD11" in self.rcp.vl and self.rcp.ts_nanos["WHL_SPD11"]["WHL_SPD_FL"] > 0:
      whl = self.rcp.vl["WHL_SPD11"]
      wheel_speed = 0.25 * (whl["WHL_SPD_FL"] + whl["WHL_SPD_FR"] + whl["WHL_SPD_RL"] + whl["WHL_SPD_RR"])
      self.v_ego = wheel_speed * CV.KPH_TO_MS * self.CP.wheelSpeedFactor

    end_addr = self.start_addr + self.msg_count
    for timestamp_ns, frames in can_strings:
      for address, dat, src in frames:
        if src != STINGER_2022_RADAR_BUS or not (self.start_addr <= address < end_addr) or len(dat) != 8:
          continue

        self.updated_messages.add(address)
        obj = self.stinger_2022_decoder.update(timestamp_ns, address, bytes(dat), src)
        if obj is not None:
          self.stinger_2022_objects[obj.object_id] = obj

  def _update_stinger_2022(self):
    ret = structs.RadarData()
    if not self.rcp.can_valid or self.rcp.ts_nanos["WHL_SPD11"]["WHL_SPD_FL"] == 0:
      # objects decoded in an error cycle must not be published in the next one
      self.stinger_2022_objects.clear()
      ret.errors.canError = True
      return ret

    current_ids = set()
    for object_id, obj in self.stinger_2022_objects.items():
      current_ids.add(object_id)
      pt = self.pts.get(object_id)
      if pt is None:
        pt = structs.RadarData.RadarPoint()
        pt.trackId = self.track_id
        self.track_id += 1
        self.pts[object_id] = pt

      pt.dRel = obj.distance
      pt.yRel = -obj.lateral_raw  # in car frame's y axis, left is positive
      pt.vRel = obj.relative_speed(self.v_ego)

    # tracks not seen this cycle are dropped
    for oid in list(self.pts.keys()):
      if oid not in current_ids:
        del self.pts[oid]

    self.stinger_2022_objects.clear()

    ret.points = list(self.pts.values())
    return ret

  def _update(self, updated_messages):
    ret = structs.RadarData()
    if self.rcp is None:
      return ret

    if not self.rcp.can_valid:
      ret.errors.canError = True
      if self.camera_family:
        self.pts.clear()
        return ret

    if self.mrr30 or self.gv70:
      trigger_time = self.rcp.ts_nanos[self.trigger_msg]["1_LONG_DIST"]
      if self.palisade_state is not None:
        self.palisade_state.adrv_slots.clear()
        self.palisade_state.adrv_tracks = (trigger_time, []) if self.rcp.can_valid else (0, ())
      camera_tracks = self.camera_family == 1
      cycle_ns = MRR35_RADAR_CYCLE_NS if camera_tracks else GV70_RADAR_CYCLE_NS if self.gv70 else MRR30_RADAR_CYCLE_NS
      valid_states = (2, 3) if camera_tracks else (3, 4)
      states = ("1_STATE_ALT", "2_STATE_ALT") if camera_tracks else ("1_STATE", "2_STATE")

    for addr in range(self.start_addr, self.start_addr + self.msg_count):
      msg = self.rcp.vl[addr]

      if self.mrr30 or self.gv70:
        source_time = self.rcp.ts_nanos[addr]["1_LONG_DIST"]
        fresh = addr in updated_messages and 0 < source_time and 0 <= trigger_time - source_time <= cycle_ns
        for index, state in enumerate(states, 1):
          track_key = addr * 2 + index - 1
          if fresh and self.camera_radar_sign and msg[state] in valid_states:
            point = self.pts.get(track_key)
            if point is None:
              point = structs.RadarData.RadarPoint()
              point.trackId = self.track_id
              self.track_id += 1
              self.pts[track_key] = point
            point.dRel = msg[f"{index}_LONG_DIST"]
            point.yRel = self.camera_radar_sign * msg[f"{index}_LAT_DIST"]
            point.vRel = msg[f"{index}_REL_SPEED"]
            if self.palisade_state is not None and self.palisade_state.adrv_tracks[0]:
              self.palisade_state.adrv_slots[point.trackId] = (track_key - 2 * self.start_addr, point)
              if msg[f"{index}_MOTION_STATE"] == 2:
                self.palisade_state.adrv_tracks[1].append((point.dRel, point.yRel))
          elif track_key in self.pts:
            del self.pts[track_key]
        continue

      if self.mrr35:
        trigger_ns = self.last_mrr35_trigger_ns
        source_ns = self.rcp.ts_nanos[addr]["LONG_DIST"]
        fresh = addr in updated_messages and 0 <= trigger_ns - source_ns <= MRR35_RADAR_CYCLE_NS
        if fresh and self.camera_radar_sign and msg["STATE"] in (3, 4):
          point = self.pts.get(addr)
          if point is None:
            point = structs.RadarData.RadarPoint()
            point.trackId = self.track_id
            self.track_id += 1
            self.pts[addr] = point
          point.dRel = msg["LONG_DIST"]
          point.yRel = self.camera_radar_sign * msg["LAT_DIST"]
          point.vRel = msg["REL_SPEED"]
        elif addr in self.pts:
          del self.pts[addr]
        continue

      if self.mrrevo14f:
        trigger_time = self.rcp.ts_nanos[self.trigger_msg]["1_DISTANCE"]
        source_time = self.rcp.ts_nanos[addr]["1_DISTANCE"]
        fresh = addr in updated_messages and 0 <= trigger_time - source_time <= MRREVO14F_RADAR_CYCLE_NS
        for index in (1, 2):
          track_key = addr * 2 + index - 1
          valid = fresh and msg[f"{index}_DISTANCE"] != 255.75
          if valid:
            point = self.pts.get(track_key)
            if point is None:
              point = structs.RadarData.RadarPoint()
              point.trackId = self.track_id
              self.track_id += 1
              self.pts[track_key] = point
            point.dRel = msg[f"{index}_DISTANCE"]
            point.yRel = msg[f"{index}_LATERAL"]
            point.vRel = msg[f"{index}_SPEED"]
          elif track_key in self.pts:
            del self.pts[track_key]
        continue

      if self.g90 and addr >= self.start_addr + RADAR_MSG_COUNT:
        trigger_time = self.rcp.ts_nanos[self.trigger_msg]["LONG_DIST"]
        source_time = self.rcp.ts_nanos[addr]["LONG_DIST"]
        if addr not in updated_messages or not 0 <= trigger_time - source_time <= G90_RADAR_CYCLE_NS:
          self.pts.pop(addr, None)
          continue

      point = self.pts.get(addr)
      if msg['STATE'] not in (3, 4):
        if point is None:
          # Retain the original ID sequence without constructing an empty track.
          self.track_id += 1
        else:
          del self.pts[addr]
        continue

      if point is None:
        point = structs.RadarData.RadarPoint()
        point.trackId = self.track_id
        self.pts[addr] = point
        self.track_id += 1

      azimuth = math.radians(msg['AZIMUTH'])
      distance = msg['LONG_DIST']
      point.dRel = math.cos(azimuth) * distance
      point.yRel = 0.5 * -math.sin(azimuth) * distance
      point.vRel = msg['REL_SPEED']

    ret.points = list(self.pts.values())
    return ret
