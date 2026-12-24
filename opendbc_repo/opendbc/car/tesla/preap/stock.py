import copy
import math
from opendbc.can import CANDefine, CANParser, CANPacker
from opendbc.car import Bus, get_safety_config, structs
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.interfaces import CarStateBase, CarControllerBase
from opendbc.car.lateral import apply_steer_angle_limits_vm, get_max_angle_vm
from opendbc.car.tesla.values import DBC, GEAR_MAP, STEER_THRESHOLD, CarControllerParams
from opendbc.car.tesla.preap.buttons import CruiseButtons
from opendbc.car.tesla.preap.engagement import PreAPEngagement
from opendbc.car.tesla.preap.aol import qualified, no_pedal_acc_qualified
from opendbc.car.tesla.preap.can import TeslaCANPreAP
from opendbc.car.tesla.preap.stock_cc import StockCCSpoofer
from opendbc.car.tesla.preap.no_pedal_acc import CruiseThrottle, NoPedalACCController
from opendbc.car.vehicle_model import VehicleModel

_DOORS = ("DOOR_STATE_FL", "DOOR_STATE_FR", "DOOR_STATE_RL", "DOOR_STATE_RR", "DOOR_STATE_FrontTrunk", "BOOT_STATE")


# BogPilot's per-frame steering table and cap, enforced by the panda at (speed - 1 m/s); here at the actual speed,
# so a command that passes this always passes there.
_RATE_BP = (2., 7., 17.)
_RATE_UP = (8., 4., 2.5)
_RATE_DOWN = (9., 5., 4.5)
_MAX_ANGLE = 360.


def _interp(x, xs, ys):
  if x <= xs[0]:
    return ys[0]
  for i in range(1, len(xs)):
    if x <= xs[i]:
      return ys[i - 1] + (x - xs[i - 1]) * (ys[i] - ys[i - 1]) / (xs[i] - xs[i - 1])
  return ys[-1]


# Comfort limit, BogPilot's current tesla_ap1 CarControllerParams (bogpilot-tesla 51794aca). Turn-in (away from center)
# per 50 Hz frame: 3.0 deg at 5 m/s, 1.9 at 10, 0.9 at 15, 0.6 from 20 m/s. The older (0., 5., 15.) -> (10., 1.6, .3)
# table halved turn-in below 15 m/s and held it to 15 deg/s on the highway. On this car's logs (2026-12-19/20) tight
# turns reached 81-85 % of the requested curvature on entry and 108-113 % on the exit, right-turn exits the most.
# Unwind is unchanged. Applied from the same previous angle as the table above and the vehicle-model limits, so the
# command meets all of them: it is only ever tighter than what the panda enforces.
_SMOOTH_UP_BP = (0., 5., 10., 15., 20.)
_SMOOTH_UP = (10., 3.0, 1.9, .9, .6)
_SMOOTH_DOWN_BP = (0., 5., 15.)
_SMOOTH_DOWN = (10., 7., .8)


def _rate_limit(angle, previous, up, down):
  highest = previous + (up if previous > 0 else down)
  lowest = previous - (down if previous >= 0 else up)
  return max(-_MAX_ANGLE, min(_MAX_ANGLE, max(lowest, min(highest, angle))))


def apply_rate_table(angle, previous, speed):
  return _rate_limit(angle, previous, _interp(speed, _RATE_BP, _RATE_UP), _interp(speed, _RATE_BP, _RATE_DOWN))


def apply_comfort_limit(angle, previous, speed):
  # BogPilot's apply_std_steer_angle_limits convention: moving away from center, including from exactly 0, is a wind-up.
  steer_up = previous * angle >= 0. and abs(angle) > abs(previous)
  rate = _interp(speed, _SMOOTH_UP_BP, _SMOOTH_UP) if steer_up else _interp(speed, _SMOOTH_DOWN_BP, _SMOOTH_DOWN)
  return max(previous - rate, min(previous + rate, angle))


def get_stock_params(ret):
  ret.safetyConfigs = [get_safety_config(structs.CarParams.SafetyModel.teslaPreap, 0)]
  ret.steerLimitTimer = 0.4
  # lagd starts from this + 0.2 s. lagd only learns above 50 mph and learned 0.39 s there on this car (routes
  # 0000002b-0000002f), but it rarely gets enough engaged highway time to run, so this start value is what most drives
  # use. In 15 low-speed turns (3-13 m/s, routes 00000073-0000007d) desired curvature reached the measured yaw curvature
  # after 0.24 s (command to wheel 0.16 s), so 0.4 s had the planner acting about 0.16 s early in town. 0.3 s total, as
  # BogPilot and NotAutopilot use for Pre-AP, splits the low-speed and highway values.
  ret.steerActuatorDelay = 0.1
  ret.steerAtStandstill = True
  ret.steerControlType = structs.CarParams.SteerControlType.angle
  ret.radarUnavailable = True
  ret.alphaLongitudinalAvailable = False
  ret.openpilotLongitudinalControl = False
  ret.pcmCruise = True
  return ret


class PreAPStockCarState(CarStateBase):
  def __init__(self, CP):
    super().__init__(CP)
    self.can_define = CANDefine(DBC[CP.carFingerprint][Bus.party])
    self.engagement = PreAPEngagement(True, 400)  # NAP double-pull window
    self.engagement.no_pedal_acc = no_pedal_acc_qualified(CP)
    self.v_cruise_actual_kph = 0.0
    self.no_pedal_brake_handoff = False
    self.no_pedal_stock_active = False
    self.stock_throttle = CruiseThrottle()
    self.hands_on_level = 0
    self.cruise_buttons = self.prev_cruise_buttons = 0
    self.speed_units = "MPH"
    self.cruiseEnabled = self.enableLongControl = self.enableJustCC = False
    self.preap_cc_cancel_needed = self.preap_cc_engage_needed = False
    self.pedal_speed_kph = 0.0
    self.di_cruise_state = "OFF"
    self.pccEvent = None
    self.pedal_feedback = None
    self.pedal_command_failed = False
    self.pedal_personality = 1
    # Cruise-stalk distance dial: 1..7 once stable, 0 = not reported (SNA or not yet read).
    self.follow_dial = self.follow_dial_candidate = 0
    self.follow_dial_since_ns = 0
    self.preap_accel_max = .3
    self.preap_lateral_authorized = False
    self.das_control = {}
    self.can_now_ns = self.physical_stw_stamp_ns = 0
    self.echo_stamp_ns = 0
    self.cancel_echo_stamp_ns = 0
    self.pending_echo = None
    self.echo_packer = CANPacker(DBC[CP.carFingerprint][Bus.party])

  def update(self, can_parsers):
    return update_stock(self, can_parsers)


FOLLOW_DIAL_SETTLE_NS = 300_000_000


def follow_dial_position(raw) -> int:
  """DTR_Dist_Rq: 0, 33, 66, 100, 133, 166, 200 = dial positions 1..7; 255 (SNA) or anything else = 0."""
  raw = int(raw)
  return raw // 33 + 1 if 0 <= raw <= 200 and raw % 33 in (0, 1, 2) else 0


def update_follow_dial(cs, raw, now_ns) -> None:
  """Take a dial position only once it has held for FOLLOW_DIAL_SETTLE_NS, so a fast turn does not
  step the follow time through every detent on its way (the dial is sampled at 10 Hz)."""
  position = follow_dial_position(raw)
  if position != cs.follow_dial_candidate:
    cs.follow_dial_candidate, cs.follow_dial_since_ns = position, now_ns
  elif now_ns - cs.follow_dial_since_ns >= FOLLOW_DIAL_SETTLE_NS:
    cs.follow_dial = position


def update_stock(cs, can_parsers):
  cp_pt = can_parsers[Bus.pt]
  cp_chassis = can_parsers[Bus.chassis]
  ret = structs.CarState()
  ret.vEgoRaw = cp_chassis.vl["ESP_B"]["ESP_vehicleSpeed"] * CV.KPH_TO_MS
  ret.vEgo, ret.aEgo = cs.update_speed_kf(ret.vEgoRaw)
  ret.gasPressed = cp_pt.vl["DI_torque1"]["DI_pedalPos"] > 2.0
  # Two brake sources, as both references and the panda: the brake switch message and the drive inverter's bit.
  di_brake = cp_chassis.vl["DI_torque2"]["DI_brakePedal"] == 1
  di_brake or cp_chassis.vl["BrakeMessage"]["driverBrakeStatus"] == 2
  ret.brakePressed = di_brake or cp_chassis.vl["BrakeMessage"]["driverBrakeStatus"] != 1

  epas_status = cp_chassis.vl["EPAS_sysStatus"]
  cs.hands_on_level = epas_status["EPAS_handsOnLevel"]
  ret.steeringAngleDeg = -epas_status["EPAS_internalSAS"]
  ret.steeringRateDeg = -cp_chassis.vl["STW_ANGLHP_STAT"]["StW_AnglHP_Spd"]
  ret.steeringTorque = -epas_status["EPAS_torsionBarTorque"]
  ret.steeringPressed = cs.update_steering_pressed(abs(ret.steeringTorque) > STEER_THRESHOLD, 5)

  eac_status = cs.can_define.dv["EPAS_sysStatus"]["EPAS_eacStatus"].get(int(epas_status["EPAS_eacStatus"]), None)
  ret.steerFaultPermanent = eac_status not in ("EAC_ACTIVE", "EAC_AVAILABLE", "EAC_INHIBITED")
  ret.steerFaultTemporary = eac_status == "EAC_INHIBITED"

  eac_error_code = cs.can_define.dv["EPAS_sysStatus"]["EPAS_eacErrorCode"].get(int(epas_status["EPAS_eacErrorCode"]), None)
  ret.steeringDisengage = cs.hands_on_level >= 2 or (eac_status == "EAC_INHIBITED" and eac_error_code in (
    "EAC_ERROR_HIGH_ANGLE_REQ", "EAC_ERROR_HIGH_ANGLE_RATE_REQ", "EAC_ERROR_HIGH_ANGLE_SAFETY", "EAC_ERROR_HIGH_ANGLE_RATE_SAFETY",
  ))
  if eac_error_code is None or eac_error_code == "SNA":
    ret.steerFaultPermanent = True
  cs.engagement.handle_steering_disengage(ret.steeringDisengage or ret.steerFaultPermanent)

  cruise_state = cs.can_define.dv["DI_state"]["DI_cruiseState"].get(int(cp_chassis.vl["DI_state"]["DI_cruiseState"]), None)
  cs.di_cruise_state = cruise_state or "OFF"
  speed_units = cs.can_define.dv["DI_state"]["DI_speedUnits"].get(int(cp_chassis.vl["DI_state"]["DI_speedUnits"]), None)
  if speed_units is not None:
    cs.speed_units = speed_units

  from opendbc.car.tesla.preap.pedal_profile import qualified as pedal_qualified, accel_max
  use_pedal = pedal_qualified(cs.CP)
  feedback = cs.pedal_feedback
  # A latched pedal command failure counts as lost feedback: longitudinal fault, engagement reset, new pull needed.
  feedback_ready = (use_pedal and feedback is not None and feedback.ready(cp_chassis._last_update_nanos) and
                    not cs.pedal_command_failed)
  if use_pedal:
    ret.gasPressed = bool(feedback is not None and feedback.gas_pressed())
    if feedback is not None:
      feedback.torque_level = float(cp_pt.vl['DI_torque1']['DI_torqueMotor'])
    cs.preap_accel_max = accel_max(ret.vEgo, cs.pedal_personality)
  elif cs.engagement.no_pedal_acc:
    ret.gasPressed = cs.stock_throttle.gas_pressed(cp_pt, cp_chassis, ret.vEgoRaw, speed_units, cs.di_cruise_state)
  pedal_long_allowed = feedback_ready
  long_control_allowed = pedal_long_allowed if use_pedal else True

  ret.cruiseState.available = use_pedal or cruise_state in ("STANDBY", "ENABLED", "STANDSTILL", "OVERRIDE", "PRE_FAULT", "PRE_CANCEL")
  if speed_units == "KPH":
    ret.vEgoCluster = cp_chassis.vl["DI_state"]["DI_digitalSpeed"] * CV.KPH_TO_MS
    ret.cruiseState.speed = max(ret.vEgoCluster, 1e-3)
  elif speed_units == "MPH":
    ret.vEgoCluster = cp_chassis.vl["DI_state"]["DI_digitalSpeed"] * CV.MPH_TO_MS
    ret.cruiseState.speed = max(ret.vEgoCluster, 1e-3)
  cs.v_cruise_actual_kph = ret.cruiseState.speed * CV.MS_TO_KPH if speed_units in ("MPH", "KPH") else 0.0
  if cs.engagement.no_pedal_acc and speed_units in ("MPH", "KPH"):
    # Pre-AP displays vehicle speed in bits 32-40, set speed in 48-55. The shared AP DBC scales the former by 0.5.
    display_speed = cp_chassis.vl["DI_state"]["DI_cruiseSet"] * 2
    ret.vEgoCluster = display_speed * (CV.MPH_TO_MS if speed_units == "MPH" else CV.KPH_TO_MS) if display_speed < 255 else ret.vEgo
  ret.cruiseState.standstill = False
  ret.standstill = ret.vEgoRaw < 0.1
  ret.accFaulted = cruise_state == "FAULT" or (use_pedal and not feedback_ready)

  ret.gearShifter = GEAR_MAP[cs.can_define.dv["DI_torque2"]["DI_gear"].get(int(cp_chassis.vl["DI_torque2"]["DI_gear"]), "DI_GEAR_INVALID")]
  ret.doorOpen = any(int(cp_chassis.vl["GTW_carState"][door]) != 0 for door in _DOORS)
  ret.leftBlinker = cp_chassis.vl["GTW_carState"]["BC_indicatorLStatus"] == 1
  ret.rightBlinker = cp_chassis.vl["GTW_carState"]["BC_indicatorRStatus"] == 1
  _ = cp_chassis.vl["SDM1"]
  belt_time = cp_chassis.ts_nanos["SDM1"]["SDM_bcklDrivStatus"]
  ret.seatbeltUnlatched = not (belt_time and 0 <= cp_chassis._last_update_nanos - belt_time <= 1_000_000_000 and
                              cp_chassis.vl["SDM1"]["SDM_bcklDrivStatus"] == 1)
  ret.stockAeb = False
  ret.stockLkas = False

  cs.can_now_ns = cp_chassis._last_update_nanos
  current_stw = copy.copy(cp_chassis.vl["STW_ACTN_RQ"])
  stamp = cp_chassis.ts_nanos["STW_ACTN_RQ"]["SpdCtrlLvr_Stat"]
  if cs.pending_echo is not None:
    # Packed only while one of our stalk frames is awaiting its echo: every frame, it cost card about 0.1 ms.
    received = cs.echo_packer.make_can_msg("STW_ACTN_RQ", 0, current_stw)[1]
    expected, expires = cs.pending_echo
    if 0 < stamp <= cs.can_now_ns <= expires and received == expected:
      cs.echo_stamp_ns = stamp
      if int(current_stw["SpdCtrlLvr_Stat"]) == 1:
        cs.cancel_echo_stamp_ns = stamp
      cs.pending_echo = None
    elif cs.can_now_ns > expires:
      cs.pending_echo = None
  cs.prev_cruise_buttons = cs.cruise_buttons
  if stamp != 0 and stamp == cs.echo_stamp_ns:
    cs.cruise_buttons = cs.prev_cruise_buttons
  else:
    cs.cruise_buttons = int(current_stw["SpdCtrlLvr_Stat"])
    cs.msg_stw_actn_req = current_stw
    cs.physical_stw_stamp_ns = stamp
    update_follow_dial(cs, current_stw["DTR_Dist_Rq"], cs.can_now_ns)

  curr_time_ms = cp_chassis._last_update_nanos // 1_000_000
  ret.buttonEvents = cs.engagement.process_buttons(
    cs.cruise_buttons, cs.prev_cruise_buttons, curr_time_ms, ret.vEgo, cs.speed_units,
    use_pedal, pedal_long_allowed, long_control_allowed, ret.brakePressed, cs.di_cruise_state,
  )

  can_engage = cs.engagement.check_can_engage(ret.doorOpen, ret.gearShifter, ret.seatbeltUnlatched)
  if use_pedal and not feedback_ready:
    cs.engagement.cruiseEnabled = cs.engagement.enableLongControl = cs.engagement.enableJustCC = False
    cs.engagement.pending_enable = False
  ret.cruiseState.enabled = can_engage and (cs.engagement.cruiseEnabled if use_pedal else
    cruise_state in ("ENABLED", "STANDSTILL", "OVERRIDE", "PRE_FAULT", "PRE_CANCEL"))
  if cs.engagement.no_pedal_acc:
    stock_active = cruise_state in ("ENABLED", "OVERRIDE")
    if (cs.no_pedal_stock_active and not stock_active) or ret.brakePressed:
      cs.engagement.enableLongControl = False
    cs.no_pedal_stock_active = stock_active
    ret.cruiseState.enabled = can_engage and cs.engagement.enableLongControl and stock_active
  if (use_pedal or cs.engagement.no_pedal_acc) and cs.engagement.enableLongControl:
    ret.cruiseState.speed = cs.engagement.pedal_speed_kph * CV.KPH_TO_MS

  cs.cruiseEnabled = cs.engagement.cruiseEnabled
  cs.enableLongControl = cs.engagement.enableLongControl
  cs.enableJustCC = cs.engagement.enableJustCC
  cs.pedal_speed_kph = cs.engagement.pedal_speed_kph
  cs.preap_cc_cancel_needed = cs.engagement.preap_cc_cancel_needed
  cs.preap_cc_engage_needed = cs.engagement.preap_cc_engage_needed

  return ret


def get_stock_parsers(CP):
  dbc = DBC[CP.carFingerprint][Bus.party]
  return {
    Bus.party: CANParser(dbc, [], 0),
    Bus.pt: CANParser(dbc, [("DI_torque1", 100)], 0),
    Bus.chassis: CANParser(dbc, [("ESP_B", 50), ("BrakeMessage", 50), ("DI_state", 10),
      ("DI_torque2", 100), ("GTW_carState", 10), ("STW_ANGLHP_STAT", 50),
      ("EPAS_sysStatus", 25), ("STW_ACTN_RQ", 10), ("SDM1", math.nan)], 0),
  }


class PreAPStockCarController(CarControllerBase):
  def __init__(self, dbc_names, CP):
    super().__init__(dbc_names, CP)
    self.admitted = qualified(CP)
    self.pedal_control = None
    self.codec = TeslaCANPreAP(CANPacker(dbc_names[Bus.party]))
    self.no_pedal_acc = NoPedalACCController() if no_pedal_acc_qualified(CP) else None
    self.stock_cc = StockCCSpoofer(no_pedal_acc=self.no_pedal_acc is not None)
    self.apply_angle_last = 0.0
    self.VM = VehicleModel(CP)

  def update(self, CC, CS, now_nanos):
    sends = []
    if not self.admitted:
      actuators = CC.actuators.as_builder()
      actuators.steeringAngleDeg = 0.0
      self.frame += 1
      return actuators, sends
    lat_active = CC.latActive and CS.hands_on_level < 2 and CS.preap_lateral_authorized
    # Pedal ownership requires cancelling OEM cruise on every active cycle.
    # Its physical cancel edge is handled by PreAPEngagement instead.
    if self.pedal_control is None and CC.cruiseControl.cancel and CS.cruiseEnabled:
      CS.cruiseEnabled = CS.enableLongControl = CS.enableJustCC = False
      CS.pedal_speed_kph = 0.0
      CS.preap_cc_cancel_needed = True
      CS.engagement.cruiseEnabled = CS.engagement.enableLongControl = CS.engagement.enableJustCC = False
      CS.engagement.pending_enable = False
      CS.engagement.pedal_speed_kph = 0.0
    if self.frame % 2 == 0:
      requested = max(CS.out.steeringAngleDeg - 20.0, min(CS.out.steeringAngleDeg + 20.0, CC.actuators.steeringAngleDeg))
      previous_angle = self.apply_angle_last
      self.apply_angle_last = apply_steer_angle_limits_vm(requested, self.apply_angle_last, CS.out.vEgoRaw,
        CS.out.steeringAngleDeg, lat_active, CarControllerParams, self.VM)
      if lat_active:
        self.apply_angle_last = apply_rate_table(self.apply_angle_last, previous_angle, CS.out.vEgoRaw)
        # Outside the lateral-accel envelope (engaging while the driver holds a large angle) the panda rejects every
        # frame until the command is back inside, so return at the table's rate there, as without the comfort limit.
        if abs(previous_angle) <= get_max_angle_vm(max(CS.out.vEgoRaw, 1.), self.VM, CarControllerParams):
          self.apply_angle_last = apply_comfort_limit(self.apply_angle_last, previous_angle, CS.out.vEgoRaw)
      sends.append(self.codec.create_steering_control((self.frame // 2) % 16, self.apply_angle_last, lat_active))
      sends.append(self.codec.create_epas_control((self.frame // 2) % 16, 1))
    CS.pccEvent = None
    if self.pedal_control is not None:
      sends.extend(self.pedal_control.update(CC, CS, self.frame, now_nanos))
    stalk_action = None
    if self.no_pedal_acc is not None and CS.out.canValid and not CS.out.canTimeout:
      stalk_action = self.no_pedal_acc.update(CC, CS, self.frame)
      CS.no_pedal_brake_handoff = self.no_pedal_acc.brake_handoff_edge
      if stalk_action == CruiseButtons.CANCEL:
        CS.preap_cc_cancel_needed = True
        CS.enableLongControl = CS.engagement.enableLongControl = False
        stalk_action = None
    sends.extend(self.stock_cc.update(CS, self.frame, self.codec, 0, stalk_action=stalk_action))
    if self.stock_cc.pcc_event:
      CS.pccEvent = self.stock_cc.pcc_event
    actuators = CC.actuators.as_builder()
    actuators.steeringAngleDeg = self.apply_angle_last
    for address, data, bus in sends:
      if address == 0x45 and bus == 0:
        CS.pending_echo = (bytes(data), CS.can_now_ns + 100_000_000)
    self.frame += 1
    return actuators, sends
