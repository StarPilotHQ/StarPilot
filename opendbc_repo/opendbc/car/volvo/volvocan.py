from opendbc.car.volvo.eucd_params import LongMode
from opendbc.car.volvo.helpers import (checksum_2_lca_2_message, checksum_1_pscm_related_message, checksum_lca_5_message)
from opendbc.car.volvo.values import CarControllerParams

## C1
def create_c1_pscm_message(packer, msg_pscm: dict):
  values = {
    "LKATorque": 0,
    "SteeringAngleServo": msg_pscm["SteeringAngleServo"],
    "byte0": msg_pscm["byte0"],
    "byte3": msg_pscm["byte3"],
    "byte4": msg_pscm["byte4"],
    "byte7": msg_pscm["byte7"],
    "LKAActive": int(msg_pscm["LKAActive"]) & 0xD,
  }
  return packer.make_can_msg("PSCM1", 2, values)

def create_c1_checksum(data: bytes) -> int:
  angle_raw = ((data[4] & 0x3F) << 8) | data[5]
  direction = data[7] & 0x3
  checksum_sum = (data[3] + direction + angle_raw + (angle_raw >> 8)) & 0xFF
  return checksum_sum ^ 0xFF

def create_c1_steering_control(packer, apply_angle: float, lat_active: bool):
  values = {
    "SET_X_E3": 0xE3,
    "SET_X_B4": 0xB4,
    "SET_X_08": 0x08,
    "TrqLim": 0,
    "LKAAngleReq": apply_angle,
    "LKASteerDirection": 3 if lat_active else 0,
    "SET_X_25": 0x25,
    "SET_X_02": 0x02,
  }
  data = packer.make_can_msg("FSM1", 0, values)[1]
  values["Checksum"] = create_c1_checksum(data)
  return packer.make_can_msg("FSM1", 0, values)


def create_c1_cancel(packer, stock: dict | None = None, bus: int = 0):
  """ACC Cancel. With the stock frame's bytes (carstate.c1_buttons_stock) it carries what a real press carries (route
  0000002e: the car ignored the all-zero frame); on bus 2 it is the relay of one of the car's frames to the camera."""
  values = {**stock} if stock else {}
  values["ACCStopBtn"] = 1
  return packer.make_can_msg("CCButtons", bus, values)


def create_c1_set(packer, stock: dict | None = None, bus: int = 0):
  """Set (+) button for the camera: re-engages its ACC above 30 km/h after a scoped stop (eucd_p3 resync)."""
  values = {**stock} if stock else {}
  values["ACCSetBtn"] = 1
  return packer.make_can_msg("CCButtons", bus, values)


def create_c1_resume(packer, stock: dict | None = None, bus: int = 0):
  """Resume button. With the stock frame's bytes 0-6 (carstate.c1_buttons_stock) it carries what a real press carries;
  without them it falls back to the cancel frame's shape (all other bytes 0). On bus 2 it is the relay of one of the
  car's frames to the camera."""
  values = {**stock} if stock else {}
  values["ACCResumeBtn"] = 1
  return packer.make_can_msg("CCButtons", bus, values)


# V40 longitudinal: the camera's 0x160 (FSM2, accel request) and 0x280 (FSM4, mode and traction) carry no counter or
# checksum, so OP's frames are the stock frame with its own values. Copying the stock frame keeps the camera's masked
# copy (every 5th 0x160) and every bit OP doesn't decide.
# The masked copy is the frame before it ANDed with this:
C1_FSM2_MASK = bytes((0x6F, 0xFF, 0x2A, 0xBF, 0xFF, 0x2F, 0xFF, 0x7F))

def c1_next_long_mode(mode: LongMode, accel: float) -> LongMode:
  CCP = CarControllerParams
  if mode == LongMode.BRAKE and accel < CCP.C1_BRAKE_EXIT:
    return LongMode.BRAKE
  if mode == LongMode.DRIVE and accel >= CCP.C1_DRIVE_EXIT:
    return LongMode.DRIVE
  if accel < CCP.C1_BRAKE_ENTER:
    return LongMode.BRAKE
  if accel >= CCP.C1_DRIVE_ENTER:
    return LongMode.DRIVE
  return LongMode.COAST


def c1_traction(accel: float, mode: LongMode) -> int:
  # 0x280 ACC_TractionRequest: unsigned in drive, signed in coast, 0 in brake
  if mode == LongMode.BRAKE:
    return 0
  traction = round(CarControllerParams.C1_TRACTION_GAIN * accel)
  if mode == LongMode.DRIVE:
    return min(max(traction, 0), 255)
  return min(max(traction, -127), -1) & 0xFF


def create_c1_acc_request(packer, stock_fsm2: dict, accel: float, brake: bool | None = None):
  # 0x160 with OP's accel request; brake sets both hydraulic request flags
  CCP = CarControllerParams
  values = {**stock_fsm2, "ACC_AccelRequest": min(max(accel, CCP.C1_ACCEL_REQUEST_MIN), CCP.C1_ACCEL_REQUEST_MAX)}
  if brake is not None:
    values["ACC_BrakeRequest"] = int(brake)
    values["ACC_BrakeRequest_B"] = int(brake)
  return packer.make_can_msg("FSM2", 0, values)


def create_c1_fullstop_request(packer, stock_fsm2: dict, accel: float, flag_a: bool, flag_b: bool):
  """Phase C: 0x160 as the camera sends it at its own standstill, the stopping bit (byte 0 bit 3) set, flags A/B as given.
  Byte 2 bit 1 (the camera's ACC-not-active marker, never set while its ACC is active or holding) is cleared: in the hold
  the camera goes to standby and sets it, and the brake module dropped the hold 70 ms after OP's copy carried it (route 5d).
  Byte 3 bit 7 (Byte_3_b7_3 0x10) is cleared too: another standby marker (never set in 70k active/holding frames); routes
  5e/5f the camera set it going to standby, OP's copy carried it and the brake module dropped the hold 90-110 ms later."""
  values = {**stock_fsm2, "Byte_0": int(stock_fsm2["Byte_0"]) | 0x08,
            "Byte_2_b4_0": int(stock_fsm2["Byte_2_b4_0"]) & ~0x02,
            "Byte_3_b7_3": int(stock_fsm2["Byte_3_b7_3"]) & ~0x10,
            "ACC_AccelRequest": min(max(accel, CarControllerParams.C1_ACCEL_REQUEST_MIN), 0.),
            "ACC_BrakeRequest": int(flag_a), "ACC_BrakeRequest_B": int(flag_b)}
  return packer.make_can_msg("FSM2", 0, values)


def create_c1_pullaway_request(packer, stock_fsm2: dict, counts: int):
  """Pull-away (v40_pullaway_spec.md): the camera's 0x160 with its stopping bit (byte 0 bit 3) cleared and the request set to
  counts of 0.08 m/s^2. Every other bit is the camera's, so its hydraulic flags and standby markers must already be clear
  (volvo_c1.h volvo_c1_pa_request_ok refuses them; the controller ends the window instead)."""
  values = {**stock_fsm2, "Byte_0": int(stock_fsm2["Byte_0"]) & ~0x08, "ACC_AccelRequest": counts * 0.08}
  return packer.make_can_msg("FSM2", 0, values)


def create_c1_pa_spoof(packer, name: str, stock: dict, pedal: int):
  """Pull-away override spoof (routes 77/78), for the camera only (bus 2): the car's 0x28C (ECM4) with byte 1 bit 6, the ECM's
  driver-override flag, set; or its 0x55 (PedalandBrake) with AccPedal (byte 1 bits 1-0, byte 2, 0.1 %) = pedal. Every other
  byte is the car's (volvo_c1.h volvo_c1_pa_spoof_tx_ok)."""
  values = {k: int(v) for k, v in stock.items() if k.startswith("Byte_")}
  if name == "ECM4":
    values["Byte_1"] |= 0x40
  else:
    values["Byte_1"] = (values["Byte_1"] & 0xFC) | ((pedal >> 8) & 0x3)
    values["Byte_2"] = pedal & 0xFF
  return packer.make_can_msg(name, 2, values)


def create_c1_ecm_exit_request(packer, stock_fsm2: dict):
  """ECM-led exit (route 00000060): the camera's own 0x160 (its request, no hydraulic flags in standby) with only its two
  standby markers cleared (byte 2 bit 1, byte 3 bit 7), so the ECM keeps seeing an active camera until it drops ACC itself."""
  values = {**stock_fsm2, "Byte_2_b4_0": int(stock_fsm2["Byte_2_b4_0"]) & ~0x02,
            "Byte_3_b7_3": int(stock_fsm2["Byte_3_b7_3"]) & ~0x10}
  return packer.make_can_msg("FSM2", 0, values)


def create_c1_fsm3_clean(packer, stock: dict):
  """FSM3 cancel mask: the camera's 0x270 for the car (bus 0) with byte 6 bit 0, its own ACC cancel marker, cleared. Never set
  in stock; forwarded to an ECM that still had ACC engaged it came before every ACC lockout (routes 5e/5f/60). No counter or
  checksum, so only that bit changes (volvo_c1.h volvo_c1_fsm3_tx_ok)."""
  values = {**stock, "Byte_6": int(stock["Byte_6"]) & ~0x01}
  return packer.make_can_msg("FSM3", 0, values)


def create_c1_fsm5_active(packer, stock: dict, active_b0: int, parity: int):
  """FSM5 active replay: the camera's 0x355 for the car (bus 0) with byte 0 = its last ACTIVE byte 0 (0xCB; 0xCF = ACC on
  but not engaged) and byte 5 = parity (0x55/0xAA, alternating frame to frame as the camera does). Byte 2 (vehicle speed) and
  the rest stay live. In 4 of 4 lockouts the camera's 0xCF reached the ECM while it still had ACC engaged (5e/5f/60/65)
  (volvo_c1.h volvo_c1_fsm5_tx_ok)."""
  values = {**stock, "NEW_SIGNAL_1": active_b0, "NEW_SIGNAL_5": parity}
  return packer.make_can_msg("FSM5", 0, values)


def create_c1_fsm0_hold(packer, stock: dict):
  """Phase C2: the camera's standby 0x30 for the car with ACCStatusActive set and its cancel reason cleared (volvo_c1.h).
  Byte 7 bit 4 (Byte_7_b7_3 0x02) is cleared too: the camera shows it only around its stop (route 77's hold: 5.2 s after the
  ECM's b9, then 87 s clear), and every OP hold that replayed it throughout (0x9e, 60/65/67/8f) was dropped after 6-15 s."""
  values = {**stock, "ACCStatusActive": 1, "Byte_3_b7_2": 0, "FCWSomething": 0,
            "Byte_7_b7_3": int(stock["Byte_7_b7_3"]) & ~0x02}
  return packer.make_can_msg("FSM0", 0, values)


def create_c1_ecm_acc_off(packer, name: str, stock: dict, standby: bool = False):
  """C3 double logic (leomonde's method): the car's ECM frame for the camera (bus 2) masked to the ACC STANDBY state, so the
  FSM believes ACC is standby (the driver stopped the car) and raises no fault, while OP keeps the brake module believing the
  FSM is active (create_c1_fsm0_hold). The mask must be COMPLETE and consistent or the FSM faults (route 51: active markers are
  0x2B5 byte4 bit0 + byte2 bit6, i.e. 0x63/0xf2; standby = 0x62/0xb2; 0x2C5 byte1 = 0x45 standby / 0x00 off). The earlier C3
  cleared only 0x2B5 byte4 bit0 and set 0x2C5 byte1=0 (off), leaving byte2 bit6 active -> half-standby/half-active -> fault."""
  values = {k: int(v) for k, v in stock.items() if k.startswith("Byte_")}
  if standby and name == "ACC":
    pass  # the takeover (handoff 0.34): unchanged, stock standby keeps the set speed in byte 1 (8e/90: 0x38/0x41)
  elif name == "ACC":  # 0x2C5: SpeedTargetACC zeroed (byte0 bit0 + byte1) = ACC off. NB byte1 is the speed target and VARIES
    values["Byte_0"] &= 0xFE  # (0x45/0x52/0x5e... across drives) - do NOT hardcode a standby value; the active/standby
    values["Byte_1"] = 0      # signal lives in 0x2B5, so 0x2C5 just shows "no speed target" (off)
  elif name == "ECM3":  # 0x145: hide the ECM's standstill-hold flag (byte0 0xA1 normal -> 0xA9/0xB9 bits 3/4 set ~at the
    values["Byte_0"] &= 0xE7  # standby transition). It precedes EVERY observed FSM fault by 20-40 ms (routes 57/5b/5c) while
    #                           C3 tells the same camera "ACC off" - the contradiction the FSM faults on. byte6 is the frame
    #                           checksum and does NOT depend on byte0 (identical for 0xA1/0xA9 at matched counter), so clearing
    #                           bits 3/4 keeps the frame valid; byte5 (counter), byte6 (checksum), byte7 (status) are replayed.
    if standby:  # the takeover (handoff 0.34): byte 7 bit 0 cleared too, ff -> fe / fb -> fa as at the ECM's own drop
      values["Byte_7"] &= 0xFE
  else:  # 0x2B5 ECM7: clear BOTH ACC-active markers - byte 4 bit 0 AND byte 2 bit 6 (THIS was the real fix; the old C3
    values["Byte_4"] &= 0xFE  # cleared only byte4, leaving byte2 bit6 active -> half-standby/half-active -> fault)
    values["Byte_2"] &= 0xBF
  return packer.make_can_msg(name, 2, values)


def create_c1_brake_relay(packer, stock: dict):
  # The car's 0x1B0 for the camera (bus 2): hide braking OR the standstill HOLD the camera never asked for, so the FSM
  # never sees "ACC off (C3) but the brake module is holding" and faults (routes 00000057/5a: the FSM faulted ~20 ms after
  # BrakeHold latched). While the car reports ACC braking (status 5) OR the brake module has latched the hold (byte 2 bit 6),
  # the status, both pressures and the hold flag are zeroed; otherwise unchanged. leomonde's V60 masks the hold the same way.
  values = {**stock}
  if int(stock["BrakeStatus"]) == 5 or int(stock.get("BrakeHold", 0)):
    values.update({"BrakeStatus": 0, "BrakePress0": 0, "BrakePress1": 0, "BrakeHold": 0})
  return packer.make_can_msg("BrakeMessages", 2, values)


def create_c1_fsm0_relay(packer, stock: dict, tracking: bool):
  # The camera's FSM0 (0x30) for the car (bus 0): ACCStatusTracking set while OP brakes and ACC is active, as the
  # camera sets it in every frame of its own braking; otherwise unchanged
  values = {**stock}
  if tracking and int(stock["ACCStatusActive"]):
    values["ACCStatusTracking"] = 1
  return packer.make_can_msg("FSM0", 0, values)


def create_c1_acc_mode(packer, stock_fsm4: dict, accel: float | None = None, mode: LongMode | None = None,
                       target_kph: float | None = None):
  # 0x280 with OP's mode and its traction for accel; without a mode the stock frame is copied. In brake mode a target
  # speed (byte 5 SpeedTarget, the speed the braking aims for) replaces the camera's when it is lower.
  values = {**stock_fsm4}
  if mode is not None:
    values["ACC_Mode"] = int(mode)
    values["ACC_TractionRequest"] = c1_traction(accel, mode)
    if mode == LongMode.BRAKE and target_kph is not None:
      values["SpeedTarget"] = min(int(stock_fsm4["SpeedTarget"]), max(int(round(target_kph)), 0))
  return packer.make_can_msg("FSM4", 0, values)


## CMA/SPA
def create_lca_message(packer, msg_lca: dict, authority_pos: float, authority_neg: float):
  """LCA (0x58) - enable bits plus the torque-authority envelope"""
  values = msg_lca | {
    'NEW_SIGNAL_1': 3,
    'LCA_ENABLE_INV': 0,
    'LKA_INACTIVE': 7, # suppress LKA
    'LANE_KEEP_ACTIVE_INV': 3,
    'RIGHT_TORQUE_AUTHORITY': round(authority_pos),
    'LEFT_TORQUE_AUTHORITY': round(authority_neg),
    'NEW_SIGNAL_6': 15, # car usually keeps at 15 unless driver overrides pilot assist
  }
  return packer.make_can_msg('LCA', 2, values)

def create_pscm_message(packer, msg_pscm: dict):
  """PSCM (0x16) relayed party -> main with hands-on-wheel spoofed"""
  values = msg_pscm | {
    'HANDS_ON_WHEEL_ALERT_FLAGS': 3,  # follow timer
    'HANDS_ON_WHEEL_ALERT_TIMER': 0,  # seconds since last hands on wheel
  }
  return packer.make_can_msg('PSCM', 0, values)

def create_lca_3_message(packer, msg_lca_3: dict):
  """LCA_3 (0x57) - enables PSCM to accept LCA commands"""
  values = msg_lca_3 | {
    'LCA_ACCEPT_COMMANDS_RELATED': 15,
    'LCA_ACCEPT_COMMANDS_INV': 0,
    'LKA_ACTIVE': 0, # suppress LKA
    'LKA_MODE': 0, # suppress LKA
    'LKA_INACTIVE': 1, # suppress LKA
  }
  return packer.make_can_msg('LCA_3', 2, values)

def create_lca_2_message(packer, msg_lca_2: dict):
  """LCA_2 (0x69) - spoof PILOT_ASSIST_ENGAGED=1 so PSCM accepts LCA commands"""
  values = msg_lca_2 | {'PILOT_ASSIST_ENGAGED': 1}
  dat = packer.make_can_msg('LCA_2', 2, values)[1]
  values['CHECKSUM_2'] = checksum_2_lca_2_message(dat[0], dat[1], dat[3], dat[4])
  return packer.make_can_msg('LCA_2', 2, values)

def create_lca_5_message(packer, target_angle_deg: float, msg_lca_5: dict):
  """LCA_5 (0x67) - the angle command at 0.05596 deg/count"""
  values = msg_lca_5 | {'LCA_5_STEER': target_angle_deg}
  dat = packer.make_can_msg('LCA_5', 2, values)[1]
  values['CHECKSUM'] = checksum_lca_5_message(dat[0], dat[1], dat[3], dat[4], dat[5])
  return packer.make_can_msg('LCA_5', 2, values)

def create_pscm_related_message(packer, msg_pscm_related: dict, stock_lca_engaged: bool):
  """
  PSCM_RELATED (0x17) relayed party -> main. When stock Pilot Assist isn't engaged,
  LCA_ENABLED_ECHO is cleared so the rest of the car doesn't see a PA echo for
  openpilot's steering.
  """
  if stock_lca_engaged:
    return packer.make_can_msg('PSCM_RELATED', 0, msg_pscm_related)

  values = msg_pscm_related | {'LCA_ENABLED_ECHO': 0}
  dat = packer.make_can_msg('PSCM_RELATED', 0, values)[1]
  values['CHECKSUM_1'] = checksum_1_pscm_related_message(dat[1], dat[2])
  return packer.make_can_msg('PSCM_RELATED', 0, values)

def create_lca_4_message(packer, msg_lca_4: dict):
  """LCA_4 (0x90) - hold LCA_ENABLE at 3 so PSCM thinks Pilot Assist is on and accepts LCA commands"""
  values = msg_lca_4 | {
    'LCA_ENABLE': 3,
    'LKA_ACTIVE': 0, # suppress LKA
  }
  return packer.make_can_msg('LCA_4', 2, values)
