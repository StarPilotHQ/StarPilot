"""Mixed longitudinal CAN message builders."""
import math

from opendbc.car import structs
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.hyundaican import hyundai_checksum
from opendbc.car.hyundai.hyundaicanfd import CanBus
from opendbc.car.hyundai.values import HyundaiFlags


def create_checksum_can_canfd_blended(packer, bus, addr, values):
  dat = packer.make_can_msg(addr, bus, values)[1]
  return hyundai_checksum(dat[1:8])


def create_acc_commands_can_canfd_blended(packer, enabled, accel, upper_jerk, idx, hud_control, set_speed,
                                          stopping, long_override, use_fca, CP):
  commands = []
  bus = CanBus(CP).ECAN

  scc11_values = {
    "aReqRaw": accel,
    "aReqValue": accel,
    "JerkUpperLimit": upper_jerk,
    "JerkLowerLimit": 5.0,
    "ComfortBandUpper": 0.0,
    "ComfortBandLower": 0.0,
    "COUNTER": idx % 0x10,
  }
  scc11_values["CHECKSUM"] = create_checksum_can_canfd_blended(packer, bus, "SCC11", scc11_values)
  commands.append(packer.make_can_msg("SCC11", bus, scc11_values))

  scc12_values = {
    "MainMode_ACC": 1,
    "ACCMode_Inactive": 0 if enabled else 1,
    "TauGapSet": hud_control.leadDistanceBars,
    "VSetDis": set_speed if enabled else 0,
    "ACC_ObjDist": 1,
    "ACCMode": 2 if enabled and long_override else 1 if enabled else 0,
    "StopReq": 1 if stopping else 0,
    "ACC_ObjDist_Ref": 1,
    "COUNTER": idx % 0x10,
  }
  scc12_values["CHECKSUM"] = create_checksum_can_canfd_blended(packer, bus, "SCC12", scc12_values)
  commands.append(packer.make_can_msg("SCC12", bus, scc12_values))

  scc14_values = {
    "ACC_ObjRelSpd": 3.6,  # Preserve HDA I raw 200 with the corrected SCC14 offset.
    "ObjValid": 1,
    "ObjStatus": 1,
    "COUNTER": idx % 0x10,
  }
  scc14_values["CHECKSUM"] = create_checksum_can_canfd_blended(packer, bus, "SCC14", scc14_values)
  commands.append(packer.make_can_msg("SCC14", bus, scc14_values))

  if use_fca and not (CP.flags & HyundaiFlags.CAMERA_SCC):
    fca11_values = {
      "cr_vsm_deccmd": 255,
      "cf_vsm_deccmdact": 0,
      "COUNTER": idx % 15,
    }
    fca11_values["CHECKSUM"] = create_checksum_can_canfd_blended(packer, bus, "FCA11", fca11_values)
    commands.append(packer.make_can_msg("FCA11", bus, fca11_values))

  return commands


def create_acc_commands_can_canfd_blended_hda2(packer, enabled, accel, accel_last, upper_jerk, idx,
                                               hud_control, set_speed, stopping, long_override, use_fca, CP, *, lead=None, reference_gap=204.6):
  commands = []
  bus = CanBus(CP).ECAN
  jerk = 5.0

  if not enabled or long_override:
    accel_raw, accel_value = 0.0, 0.0
  else:
    accel_raw = accel
    accel_value = max(accel_last - jerk / 50.0, min(accel, accel_last + jerk / 50.0))

  # Stock mixed HDA II uses inverted validity and raw 2046/510 for no target.
  visible = lead is not None
  message_values = [
    ("SCC11", {
      "aReqRaw": accel_raw,
      "aReqValue": accel_value,
      "JerkUpperLimit": upper_jerk,
      "JerkLowerLimit": jerk if enabled else 1.0,
    }),
    ("SCC12", {
      "MainMode_ACC": 1,
      "ACCMode_Inactive": 0 if enabled else 1,
      "TauGapSet": hud_control.leadDistanceBars,
      "VSetDis": set_speed,
      "ACC_ObjDist": lead.distance if visible else 204.6,
      "ACC_ObjDist_Ref": reference_gap if enabled else 204.6,
      "ACCMode": 2 if enabled and long_override else 1 if enabled else 0,
      "StopReq": 1 if stopping else 0,
    }),
    ("SCC14", {
      # Quantize before the DBC offset so half steps round exactly as in 0x51.
      "ACC_ObjRelSpd": math.floor(lead.relative_speed * 10 + .5) / 10 if visible else 34.6,
      "ObjValid": int(not visible),
      # The planner drives the cluster icon independently of optional range data.
      "ObjStatus": (2 if enabled else 1) if hud_control.leadVisible else 0,
    }),
  ]

  if use_fca and not (CP.flags & HyundaiFlags.CAMERA_SCC):
    # Retained original bytes; the FCA deceleration sentinel semantics remain unverified.
    message_values.append(("FCA11", {
      "cr_vsm_deccmd": 255,
      "cf_vsm_deccmdact": 0,
    }))

  for name, values in message_values:
    values["COUNTER"] = idx % 0xF
    values["CHECKSUM"] = create_checksum_can_canfd_blended(packer, bus, name, values)
    commands.append(packer.make_can_msg(name, bus, values))

  return commands


# Adapted from yufeng66/opendbc ce8837831fe4500b38969611daac8e2362592403, Hyundai Palisade HDA II.
ADRV_0x51_RADIUS_MIN = 10
ADRV_0x51_RADIUS_STRAIGHT = 8191
ADRV_0x51_RADIUS_STOPPED = -8192
ADRV_0x51_ACC_MOVING_SPEED = 30  # 0.01 m/s
# The ADRV smooths the yaw rate behind its path radius (bytes 12-13). A 0.2 s low-pass on ESP12 YAW_RATE came closer to the ADRV's own
# radius in every speed band (stock cruise drives, 2026-12-23; median curvature error in curves: above 8 m/s 4.2e-4 -> 2.4e-4 1/m,
# below 8 m/s 40e-4 -> 13e-4 1/m)
ADRV_0x51_RADIUS_YAW_TAU = 0.2  # s
ADRV_0x51_FORWARD_GEARS = (structs.CarState.GearShifter.drive, structs.CarState.GearShifter.sport,
                           structs.CarState.GearShifter.low, structs.CarState.GearShifter.manumatic)


def _clip_int(x: float, lo: int, hi: int) -> int:
  return max(lo, min(hi, int(round(x))))


def adrv_0x51_can_canfd_blended_data(counter: int, forward_gear: bool, reverse_gear: bool, speed: float,
                                     yaw_rate_deg: float, steer_angle_deg: float, acc_engaged: bool,
                                     radius_yaw_rate_deg: float | None = None, *, target=None) -> bytes:
  # speed in m/s (not signed), yaw rate in deg/s and steering angle in deg, both left-positive as on ESP12 / SAS11
  # radius_yaw_rate_deg: the yaw rate for the path radius only (bytes 12-13), None = yaw_rate_deg; bytes 4-5 always carry yaw_rate_deg
  yaw = _clip_int(yaw_rate_deg * 100., -0x8000, 0x7FFF)
  radius_yaw = yaw if radius_yaw_rate_deg is None else _clip_int(radius_yaw_rate_deg * 100., -0x8000, 0x7FFF)
  steer = _clip_int(steer_angle_deg * 10., -0x8000, 0x7FFF)
  spd = _clip_int(speed * 100., 0, 0xFFFF)

  if spd == 0:
    radius = ADRV_0x51_RADIUS_STOPPED
  elif radius_yaw == 0:
    radius = ADRV_0x51_RADIUS_STRAIGHT
  else:
    r = (-spd if reverse_gear else spd) / 100. / math.radians(radius_yaw / 100.)
    radius = int(math.copysign(min(max(abs(round(r)), ADRV_0x51_RADIUS_MIN), ADRV_0x51_RADIUS_STRAIGHT), r))

  dat = bytearray(32)
  dat[2] = counter & 0xFF
  dat[3] = 0x09 if forward_gear else 0x08
  dat[4:6] = yaw.to_bytes(2, 'little', signed=True)
  dat[6:8] = steer.to_bytes(2, 'little', signed=True)
  dat[8:10] = spd.to_bytes(2, 'little')
  dat[12:14] = (radius & 0x3FFF).to_bytes(2, 'little')
  # Primary target only. Factory frames also carry range and speed without an associated sensor ID.
  slot, camera_id, distance, relative = target if target is not None else (0xFF, 0, 0x7FF, 0)
  dat[14] = slot
  dat[15] = 0xFF  # no target
  dat[16] = 0x02 if acc_engaged and spd >= ADRV_0x51_ACC_MOVING_SPEED else 0x00  # the ADRV clears it at a stop
  dat[17] = camera_id
  # Bits 151 and 162 start the 11-bit decimetre range and signed 0.1 m/s relative speed.
  fields = min(spd // 100, 0x7F) | (distance << 7) | ((relative & 0x7FF) << 18) | 0xE0000000
  dat[18:22] = fields.to_bytes(4, 'little')
  dat[22] = 0xFF
  dat[25] = 0x40
  dat[26] = 0x1F
  dat[28] = 0x50 if acc_engaged else 0x10

  crc = hkg_can_fd_checksum(0x51, None, dat)
  dat[0:2] = crc.to_bytes(2, 'little')
  return bytes(dat)


RADAR_0x398_GAP_BASE = 0x45
RADAR_0x398_GAP_DEFAULT = 0x5D  # bar 3, what this emulation sent before it carried the bar (and for a bar outside 1-4)


# The car ahead in a neighbor lane, one slot in 0x399 (left) and one in 0x39a (right): distance in 0.1 m (10 bits, 0 = no car), and with a car
# bits 12-15 and 19 of the slot set, as in the car's own frames
SIDE_CAR_PRESENT = 0xF << 12 | 1 << 19


def side_car_slot(distance: float) -> int:
  raw = _clip_int(distance * 10., 0, 0x3FF)
  return raw | SIDE_CAR_PRESENT if raw else 0


def side_car_frame_values(left: float, right: float, bit_19: bool) -> tuple[dict, dict]:
  # the payload bytes 2-7 of 0x399 (slot at bit 31, bit 17 always set, bit 19 unknown) and 0x39a (slot at bit 16, byte 7 always 0xFF)
  dat_399 = (side_car_slot(left) << 31 | (0x0A if bit_19 else 0x02) << 16).to_bytes(8, 'little')
  dat_39a = (side_car_slot(right) << 16 | 0xFF << 56).to_bytes(8, 'little')
  return {f"BYTE{i}": dat_399[i] for i in range(2, 8)}, {f"BYTE{i}": dat_39a[i] for i in range(2, 8)}


def side_distances(tracks, curvature):
  # yufeng66 stock_acc/side_cars.py. Only the display consumes these distances.
  left = right = 80.
  for d, y in tracks:
    if 0. < d < 80.:
      offset = y - curvature * min(d, 50.) ** 2 / 2
      if 1.8 < offset < 4.5:
        left = min(left, d)
      elif -4.5 < offset < -1.8:
        right = min(right, d)
  return left if left < 80. else 0., right if right < 80. else 0.


def create_radar_aux_messages(packer, CAN, frame, hda2=False, *, bars=0, sides=None):
  commands = []

  message_specs = (
    ("RADAR_0x363", 2, {"FCA_ESA": 1}),
    ("RADAR_0x398", 5, {"BYTE4": 0x80, "BYTE5": 0x5D}),
    ("RADAR_0x399", 5, {"BYTE2": 0x02}),
    ("RADAR_0x39a", 5, {"BYTE7": 0xFF}),
    ("RADAR_0x39b", 5, {}),
    ("RADAR_0x39c", 5, {"BYTE5": 0xE0, "BYTE6": 0x79}),
    ("RADAR_0x43a", 20, {"BYTE2": 0x07}),
  ) if hda2 else (
    ("RADAR_0x363", 2, {"FCA_ESA": 1}),
    ("RADAR_0x398", 5, {"BYTE4": 0x80, "BYTE5": 0x10}),
  )

  for addr, freq, values in message_specs:
    if frame % freq != 0:
      continue

    # Mixed HDA II counters advance per transmission, independently of the 100 Hz loop.
    counter = frame // freq % 15 if hda2 else frame % 16
    if hda2 and addr == "RADAR_0x398" and bars in (1, 2, 3, 4):
      values = values | {"BYTE5": RADAR_0x398_GAP_BASE | (bars << 3)}
    if hda2 and sides is not None and addr in ("RADAR_0x399", "RADAR_0x39a"):
      values = side_car_frame_values(*sides, False)[int(addr == "RADAR_0x39a")]
    msg_values = values | {"COUNTER": counter}
    msg_values["CHECKSUM"] = create_checksum_can_canfd_blended(packer, CAN.ECAN, addr, msg_values)
    commands.append(packer.make_can_msg(addr, CAN.ECAN, msg_values))

  return commands


def create_blended_adrv_messages(packer, CAN, frame, CS=None, engaged=False, *, lead=None):
  msg = packer.make_can_msg("ADRV_0x51", CAN.ACAN, {})
  if CS is None or not getattr(CS, 'adrv_current', False):
    return [msg]
  gear = CS.out.gearShifter
  forward = gear in ADRV_0x51_FORWARD_GEARS
  target = None
  stamp, _ = CS.adrv_tracks
  if forward and lead is not None and lead.distance <= 200. and stamp and 0 <= CS.adrv_now - stamp <= 100_000_000:
    # A hardware slot can change objects before the next radarState update.
    slot, point = CS.adrv_slots.get(lead.radar_track_id, (0xFF, None))
    if point is not None and (abs(point.dRel - lead.distance) > max(2., .2 * abs(lead.relative_speed)) or
                              abs(point.vRel - lead.relative_speed) > 2.5):
      slot = 0xFF
    cam_stamp, camera_id, cam_distance = CS.adrv_camera
    if not (cam_stamp and 0 <= CS.adrv_now - cam_stamp <= 60_000_000 and
            cam_distance > 1. and abs(cam_distance - lead.distance) <= max(3., .15 * lead.distance)):
      camera_id = 0
    target = (slot, camera_id, math.floor(lead.distance * 10 + .5), math.floor(lead.relative_speed * 10 + .5))
  data = adrv_0x51_can_canfd_blended_data(msg[1][2], forward, gear == structs.CarState.GearShifter.reverse,
                                         CS.adrv_speed, CS.adrv_yaw_rate, CS.out.steeringAngleDeg, engaged, CS.adrv_radius_yaw_rate, target=target)
  return [(msg[0], data, msg[2])]
