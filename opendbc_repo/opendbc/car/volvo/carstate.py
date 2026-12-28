from opendbc.car import Bus, ButtonType, create_button_events, structs
from opendbc.can.parser import CANParser
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.dashboard_speed_limit import Tracker as LimitTracker, parser_expiry, volvo_sign
from opendbc.car.interfaces import CarStateBase
from opendbc.car import DT_CTRL
from opendbc.car.volvo.eucd_carstate import eucd_all_frames
from opendbc.car.volvo.helpers import C1RackMonitor, RackAcceptanceMonitor, pscm_status_supported
from opendbc.car.volvo.values import (C1_GAP_RELEASE_FRAMES, C1_GAP_TAP_S, C1_ACC_BRAKE_GRACE_FRAMES, C1_BUTTON_STOCK_SIGNALS,
                                       CAR, DBC, VolvoC1PlatformConfig, volvo_c1_acc_owns_brake, volvo_c1_aol_allowed)

GearShifter = structs.CarState.GearShifter
TransmissionType = structs.CarParams.TransmissionType

SPEED_TO_MS = 0.003977 # Must match VOLVO_SPEED_TO_MS in opendbc/safety/modes/volvo_cma.h
STEERING_PRESSED_THRESHOLD = 2
RELAYED_MAIN = ('LCA', 'LCA_2', 'LCA_3', 'LCA_4', 'LCA_5')
RELAYED_PARTY = ('PSCM', 'PSCM_RELATED')


def frames_since_last_update(cp: CANParser, name: str) -> list[dict[str, float]]:
  values = cp.vl[name]
  all_values = cp.vl_all[name]
  count = len(all_values[next(iter(values))]) if values else 0
  return [{sig: all_values[sig][i] for sig in values} for i in range(count)]


class CarState(CarStateBase):
  def __init__(self, CP):
    super().__init__(CP)
    self.is_c1 = isinstance(CAR(CP.carFingerprint).config, VolvoC1PlatformConfig)
    self.gas_pressed_prev = False
    self.dispatch_lca_2_msg = False
    self.msg_pscm = {}
    self.msg_lca = {}
    self.msg_lca_2 = {}
    self.msg_lca_3 = {}
    self.pilot_assist_engaged = False
    self.msg_lca_5 = {}
    self.msg_pscm_related = {}
    self.pscm_related_raw = b''
    self.msg_lca_4 = {}
    self.stock_frames: dict[str, list[dict[str, float]]] = {name: [] for name in RELAYED_MAIN + RELAYED_PARTY}
    self.lat_commanding = False
    self.rack_monitor = RackAcceptanceMonitor()
    self.c1_msg_pscm = {}
    self.c1_lka_torque = 0
    self.c1_lat_requested = False  # set by CarController: OP wants to steer
    self.c1_lat_steering = False  # set by CarController: its last FSM1 frame steered (direction 3)
    self.c1_rack_monitor = C1RackMonitor()
    self.c1_brake_hold = False  # stock ACC holding the car at standstill (0x1B0 byte 2 bit 6)
    self.c1_brake_status = 0  # 0x1B0 BrakeStatus (byte 2 bits 2-0): 5 ACC braking, 1 stopping/standstill, 0 none (v40aeb0)
    # Phase C2 (CarControllerParams.C1_FULLSTOP_HOLD): set by the car controller while OP holds the car after its own stop
    # with the camera in standby; ACC then counts as active, as OP tells the car (volvo_c1.h VOLVO_C1_C2_MAX_US)
    self.c1_c2_hold = False
    self.c1_tko_hold = False  # takeover PoC: OP owns ACC, the camera reports standby (CarControllerParams.C1_OP_TAKEOVER_FLAG)
    self.c1_ecm_dropped_in_hold = False  # the ECM dropped ACC in the takeover's hold: ACC reads off until the hold flags clear
    self.c1_gear_exit_hold = False  # out of D with the stock standstill hold latched: ACC reads off until the camera drops it
    self.c1_cam_acc_active = False  # the camera's own ACCStatusActive
    self.c1_cam_target = False  # the camera's ACCStatusTracking (0x30 byte 7 bit 0): it has a target (8f, not 8e)
    # The stock CCButtons frame as the CEM sent it (bytes 0-6), so a Resume can carry the same bytes a real press does
    self.c1_buttons_stock = None
    self.c1_lka_on = False  # dash LKA switch, CEM0 (0x210) byte 0 bit 2
    self.c1_aol_allowed = False
    self.c1_stock_acc_request_frames = []
    self.c1_stock_acc_mode_frames = []
    self.c1_button_frames = []  # every car CCButtons since the last update, for the Resume relay to the camera
    self.c1_brake_msg_frames = []  # every car 0x1B0 since the last update, for the brake test's relay to the camera
    self.c1_fsm0_frames = []  # every camera FSM0 since the last update, for the brake test's relay to the car
    self.c1_ecm_acc_frames = []  # the ECM's ACC and ECM7 frames since the last update (C3)
    self.c1_ecm7_frames = []
    self.c1_ecm3_frames = []  # the ECM's ECM3 (0x145) frames since the last update (C3: hides the standstill-hold flag)
    self.c1_ecm4_frames = []  # the ECM's 0x28C and 0x55 frames since the last update (the pull-away's override spoof)
    self.c1_pedal_frames = []
    self.c1_fsm3_frames = []  # every camera FSM3 (0x270) since the last update (the FSM3 cancel mask)
    self.c1_fsm5_frames = []  # every camera FSM5 (0x355) since the last update (the FSM5 active replay)
    self.c1_acc_brake_age = C1_ACC_BRAKE_GRACE_FRAMES + 1  # frames since ACC last owned the brake
    self.c1_brake_pressure = 0  # 0x1B0 BrakePress0
    self.c1_brake_light = False  # 0x0F5 byte 3 bit 7: the brake light (bit 6 is its inverse), on from a light touch BrakePedalActive misses
    self.c1_brake_light_frames = []  # every 0x0F5 since the last update as (light, inverse): the pull-away's brake light (volvo_c1.h)
    # The FSM's road-sign speed limit (RSI), the Speed Limit Controller's "Dashboard" source
    self.dashboard_limit = LimitTracker()
    self.c1_set_button_type = ButtonType.setCruise
    self.c1_gap_on_frames = 0  # distance button bit on for this many updates (C1_GAP_TAP_S)
    self.c1_gap_off_frames = 0
    self.c1_gap_pressed = False  # a press event sent, its release still due
    self.c1_gap_tap_release = False  # a tap's press sent, its release goes out next update
    self.c1_button_states = dict.fromkeys(
      ("ACCOnOffBtn", "ACCStopBtn", "ACCSetBtn", "ACCResumeBtn", "ACCMinusBtn", "TimeGapIncreaseBtn", "TimeGapDecreaseBtn"), False
    )

  def _c1_gap_events(self, bit: bool) -> list:
    """The distance buttons as short / long presses (see C1_GAP_TAP_S): the car keeps a tap's bit on about 1.7 s."""
    events = []
    if self.c1_gap_tap_release:
      self.c1_gap_tap_release = False
      events.append(structs.CarState.ButtonEvent(pressed=False, type=ButtonType.gapAdjustCruise))
    if bit:
      self.c1_gap_on_frames += 1
      self.c1_gap_off_frames = 0
      if not self.c1_gap_pressed and self.c1_gap_on_frames * DT_CTRL >= C1_GAP_TAP_S:
        self.c1_gap_pressed = True  # held: a press from here on
        events.append(structs.CarState.ButtonEvent(pressed=True, type=ButtonType.gapAdjustCruise))
    elif self.c1_gap_on_frames:
      self.c1_gap_off_frames += 1
      if self.c1_gap_off_frames >= C1_GAP_RELEASE_FRAMES:
        if self.c1_gap_pressed:
          events.append(structs.CarState.ButtonEvent(pressed=False, type=ButtonType.gapAdjustCruise))
        else:  # a tap: press now, release on the next update
          events.append(structs.CarState.ButtonEvent(pressed=True, type=ButtonType.gapAdjustCruise))
          self.c1_gap_tap_release = True
        self.c1_gap_on_frames = self.c1_gap_off_frames = 0
        self.c1_gap_pressed = False
    return events

  def update(self, can_parsers) -> structs.CarState:
    if self.is_c1:
      return self._update_c1(can_parsers)
    return self._update_spa(can_parsers)

  def _update_spa(self, can_parsers):
    cp_main = can_parsers[Bus.main]
    cp_pt = can_parsers[Bus.pt]
    cp_party = can_parsers[Bus.party]

    ret = structs.CarState()
    ret.vEgoRaw = cp_main.vl["SPEED"]["SPEED"] * SPEED_TO_MS
    ret.vEgo, ret.aEgo = self.update_speed_kf(ret.vEgoRaw)
    ret.standstill = ret.vEgoRaw <= 0.1 # 0.1 m/s
    ret.gasPressed = cp_pt.vl["ECM_1"]["ACCELERATOR_PEDAL_POS"] > 1.0  # percent
    ret.brakePressed = cp_main.vl["LCA_2"]["BRAKE_PEDAL_PRESSED_B"] == 1
    ret.parkingBrake = False # TODO: add parking brake
    ret.espActive = cp_main.vl["LCA_2"]["ESC_ACTUATING"] == 1 and cp_main.vl["LCA_2"]["ESC_ELIGIBLE"] == 1
    ret.steeringAngleDeg = cp_party.vl['PSCM']['PSCM_ANGLE_SENSOR']
    ret.steeringTorque = -cp_party.vl['DRIVER_INPUT']['STEERING_DRIVER_INPUT']  # Car right turn is negative, openpilot right turn is positive
    ret.steeringPressed = abs(ret.steeringTorque) > STEERING_PRESSED_THRESHOLD
    self.msg_pscm_related = cp_party.vl['PSCM_RELATED']
    rack_refusing = self.rack_monitor.update(self.lat_commanding, int(self.msg_pscm_related['LCA_ENABLED_ECHO']))
    ret.steerFaultTemporary = rack_refusing or not pscm_status_supported(self.msg_pscm_related, self.pscm_related_raw)
    self.eps_active = True  # Assume EPS is active for now

    cruise_raw = cp_pt.vl["BUS1_CRUISE_CONTROL"]["CRUISE_CONTROL_SPA_ENABLED"] == 1 # inverted (0 = cruise on, 1 = cruise off)
    ret.cruiseState.enabled = cruise_raw

    ret.cruiseState.available = True  # TODO: Determine actual availability

    self.gas_pressed_prev = ret.gasPressed
    ret.cruiseState.speed = 0  # TODO: Find cruise set speed
    ret.cruiseState.nonAdaptive = False
    ret.cruiseState.standstill = ret.standstill # TODO: Find cruise control standstill signal

    gearPosition = cp_main.vl['GEAR_POSITION']['GEAR_POSITION']
    if gearPosition == 0:
      ret.gearShifter = GearShifter.park
    elif gearPosition == 1:
      ret.gearShifter = GearShifter.reverse
    elif gearPosition == 2:
      ret.gearShifter = GearShifter.neutral
    elif gearPosition == 3:
      ret.gearShifter = GearShifter.drive
    elif gearPosition == 4: # B mode
      ret.gearShifter = GearShifter.drive

    ret.leftBlinker = False # TODO FlexRay
    ret.rightBlinker = False # TODO FlexRay

    ret.doorOpen = False # TODO: add door open
    ret.seatbeltUnlatched = False # TODO: add seatbelt unlatched

    # Store entire message dictionaries
    self.msg_pscm = cp_party.vl['PSCM']
    self.msg_lca = cp_main.vl['LCA']
    self.msg_lca_2 = cp_main.vl['LCA_2']
    self.msg_lca_3 = cp_main.vl['LCA_3']
    self.msg_lca_4 = cp_main.vl['LCA_4']
    self.msg_lca_5 = cp_main.vl['LCA_5']
    self.stock_frames = {name: frames_since_last_update(cp_main, name) for name in RELAYED_MAIN}
    self.stock_frames.update({name: frames_since_last_update(cp_party, name) for name in RELAYED_PARTY})

    self.pilot_assist_engaged = cp_main.vl['LCA_2']['PILOT_ASSIST_ENGAGED'] == 1

    return ret

  def _update_c1(self, can_parsers):
    cp = can_parsers[Bus.pt]
    cp_cam = can_parsers[Bus.cam]
    ret = structs.CarState()

    ret.vEgoRaw = cp.vl["VehicleSpeed1"]["VehicleSpeed"] * CV.KPH_TO_MS
    ret.vEgo, ret.aEgo = self.update_speed_kf(ret.vEgoRaw)
    ret.standstill = ret.vEgoRaw < 0.1

    ret.steeringAngleDeg = cp.vl["PSCM1"]["SteeringAngleServo"]
    ret.steeringTorque = cp.vl["PSCM1"]["LKATorque"]
    ret.steeringPressed = False

    ret.gasPressed = cp.vl["PedalandBrake"]["AccPedal"] > 5.0
    # While stock ACC brakes or holds the car it trips the same pressure bits as the pedal. Ignore them then, same as
    # volvo_c1.h. A pedal tap makes ACC cancel, which clears the ACC-owned state. See volvo_c1_acc_owns_brake.
    brake_status = int(cp.vl["BrakeMessages"]["BrakeStatus"])
    self.c1_brake_status = brake_status  # v40aeb0 latch test: the BCM must reach 5 (ACC braking) before it will latch a hold
    self.c1_brake_hold = bool(cp.vl["BrakeMessages"]["BrakeHold"])
    self.c1_brake_pressure = int(cp.vl["BrakeMessages"]["BrakePress0"])
    self.c1_brake_light = bool(cp.vl["wheelspeed0"]["BrakeLight"])
    self.c1_brake_light_frames = [(bool(f["BrakeLight"]), bool(f["BrakeLightInv"])) for f in eucd_all_frames(cp, "wheelspeed0")]
    self.c1_cam_acc_active = bool(cp_cam.vl["FSM0"]["ACCStatusActive"])
    self.c1_cam_target = bool(cp_cam.vl["FSM0"]["ACCStatusTracking"])
    # The takeover's hold ends when the ECM drops ACC (0x145 byte 7 bits 1-0 no longer 0b11): volvo_c1.h volvo_c1_tko_update
    # drops the controls on that frame. OP's hold flags only clear when its stage machine catches up (10-190 ms), so ACC read
    # active and selfdrived saw the panda's refusal first: TAKE CONTROL IMMEDIATELY / Controls Mismatch at a standstill
    # (routes 8f 139.0, 92 175.7, 94 47.1, 9d 70.2). ACC reads off from that same 0x145 now, a plain pcmDisable. Only in the
    # takeover, as in the panda: the C2 hold alone doesn't follow the ECM.
    if self.c1_tko_hold and any((int(f["Byte_7"]) & 0x3) != 0x3 for f in eucd_all_frames(cp, "ECM3")):
      self.c1_ecm_dropped_in_hold = True
    if not (self.c1_c2_hold or self.c1_tko_hold):
      self.c1_ecm_dropped_in_hold = False
    acc_active = self.c1_cam_acc_active or ((self.c1_c2_hold or self.c1_tko_hold) and not self.c1_ecm_dropped_in_hold)
    ret.gearShifter = {
      0: GearShifter.park,
      1: GearShifter.reverse,
      2: GearShifter.neutral,
      3: GearShifter.drive,
    }.get(int(cp.vl["TCM0"]["GearShifter"]), GearShifter.unknown)
    # Out of D with the stock standstill hold latched (Auto Brake Hold or the driver's Set at 0, never OP's takeover/C2 hold):
    # the car drops ACC itself 0.08-0.48 s later, but on route a4 the gear reached R first in 5 of 6 shifts (D-N-R takes
    # 32-521 ms) and openpilot, still engaged, showed TAKE CONTROL IMMEDIATELY / Reverse Gear. ACC reads off from the first
    # non-D frame, so the N frame is a plain disengage and R finds openpilot off; the controller's Cancel releases the hold
    # (handoff 0.70 G1/G2). The latch ends when the camera drops ACC.
    stock_hold = self.c1_cam_acc_active and self.c1_brake_hold and ret.vEgoRaw < 0.1 and not (self.c1_c2_hold or self.c1_tko_hold)
    gear_seen = cp.ts_nanos["TCM0"]["GearShifter"] > 0  # before the first TCM0 the parser's 0 reads as park
    if stock_hold and gear_seen and ret.gearShifter != GearShifter.drive:
      self.c1_gear_exit_hold = True
    if not self.c1_cam_acc_active:
      self.c1_gear_exit_hold = False
    pressure_bits = bool(cp.vl["PedalandBrake"]["BrakePedalActive2"] or cp.vl["PedalandBrake"]["BrakePedalActive"])
    acc_owns_brake = volvo_c1_acc_owns_brake(brake_status, self.c1_brake_hold, acc_active)
    self.c1_acc_brake_age = 0 if acc_owns_brake else min(self.c1_acc_brake_age + 1, C1_ACC_BRAKE_GRACE_FRAMES + 1)
    grace = acc_active and self.c1_acc_brake_age <= C1_ACC_BRAKE_GRACE_FRAMES
    ret.brakePressed = pressure_bits and not acc_owns_brake and not grace
    # Only the hold flag (0x1B0 byte 2 bit 6, 0xE0/0xE1: ACC holding the car at standstill). Status 5 is ACC braking and
    # 1 the transition around it, not a hold: counting them showed the "brake hold" warning whenever ACC braked.
    ret.brakeHoldActive = self.c1_brake_hold

    ret.cruiseState.available = bool(cp_cam.vl["FSM0"]["ACCStatusOnOff"])
    ret.cruiseState.enabled = acc_active and not self.c1_gear_exit_hold
    ret.cruiseState.speed = cp.vl["ACC"]["SpeedTargetACC"] * CV.KPH_TO_MS
    ret.cruiseState.nonAdaptive = False
    ret.cruiseState.standstill = ret.standstill

    turn_signal = int(cp.vl["MiscCarInfo"]["TurnSignal"])
    ret.leftBlinker, ret.rightBlinker = self.update_blinker_from_stalk(
      50, turn_signal == 1, turn_signal == 3)
    ret.doorOpen = False
    ret.seatbeltUnlatched = False

    button_types = {
      "ACCOnOffBtn": ButtonType.mainCruise,
      "ACCStopBtn": ButtonType.cancel,
      # "+" is the Set button: while ACC is active it raises the set speed, so it is accelCruise, which also accepts a
      # pending Speed Limit Controller limit (route 00000021: as setCruise it was ignored). Chosen at the press.
      "ACCSetBtn": self.c1_set_button_type,
      "ACCResumeBtn": ButtonType.resumeCruise,
      "ACCMinusBtn": ButtonType.decelCruise,
      "TimeGapIncreaseBtn": ButtonType.gapAdjustCruise,
      "TimeGapDecreaseBtn": ButtonType.gapAdjustCruise,
    }
    button_events = []
    if cp.vl["CCButtons"]["ACCSetBtn"] and not self.c1_button_states["ACCSetBtn"]:
      self.c1_set_button_type = ButtonType.accelCruise if ret.cruiseState.enabled else ButtonType.setCruise
      button_types["ACCSetBtn"] = self.c1_set_button_type
    for signal, button_type in button_types.items():
      if button_type == ButtonType.gapAdjustCruise:
        continue
      pressed = bool(cp.vl["CCButtons"][signal])
      button_events.extend(create_button_events(pressed, self.c1_button_states[signal], {True: button_type}))
      self.c1_button_states[signal] = pressed
    button_events.extend(self._c1_gap_events(any(cp.vl["CCButtons"][s] for s in ("TimeGapIncreaseBtn", "TimeGapDecreaseBtn"))))
    ret.buttonEvents = button_events
    self.c1_buttons_stock = {name: int(cp.vl["CCButtons"][name]) for name in C1_BUTTON_STOCK_SIGNALS}
    self.c1_button_frames = [{name: int(frame[name]) for name in C1_BUTTON_STOCK_SIGNALS} for frame in eucd_all_frames(cp, "CCButtons")]

    # Always on lateral follows the driver's LKA on/off, and only once stock ACC has been switched on (standby or active)
    self.c1_lka_on = bool(cp.vl["CEM0"]["LKA_State"])
    self.c1_aol_allowed = volvo_c1_aol_allowed(self.c1_lka_on, ret.cruiseState.available)

    if self.CP.openpilotLongitudinalControl:
      # every camera 0x160/0x280 frame since the last update; OP sends one frame for each
      self.c1_stock_acc_request_frames = eucd_all_frames(cp_cam, "FSM2")
      self.c1_stock_acc_mode_frames = eucd_all_frames(cp_cam, "FSM4")
      self.c1_brake_msg_frames = eucd_all_frames(cp, "BrakeMessages")
      self.c1_fsm0_frames = eucd_all_frames(cp_cam, "FSM0")
      self.c1_ecm_acc_frames = eucd_all_frames(cp, "ACC")  # C3 (CarControllerParams.C1_OP_C3_FLAG)
      self.c1_ecm7_frames = eucd_all_frames(cp, "ECM7")
      self.c1_ecm3_frames = eucd_all_frames(cp, "ECM3")
      self.c1_ecm4_frames = eucd_all_frames(cp, "ECM4")  # the pull-away's override spoof (C1_OP_PULLAWAY_SPOOF_FLAG)
      self.c1_pedal_frames = eucd_all_frames(cp, "PedalandBrake")
      self.c1_fsm3_frames = eucd_all_frames(cp_cam, "FSM3")
      self.c1_fsm5_frames = eucd_all_frames(cp_cam, "FSM5")

    self.c1_msg_pscm = cp.vl["PSCM1"]
    self.c1_lka_torque = int(cp.vl["PSCM1"]["LKATorque"])
    # the PSCM refusing OP's steering (C1RackMonitor): a visible temporary fault instead of a silent drift
    ret.steerFaultTemporary = self.c1_rack_monitor.update(self.c1_lat_requested, self.c1_lat_steering,
                                                           int(cp.vl["PSCM1"]["LKAActive"]))

    # FSM5 (0x355) SpeedSign: the camera's road-sign reading in 5 km/h steps, 0 = no sign. On route
    # 7c7d3d5e5ff31d51/00000016 it read 40/50/60 and, unlike the vision model, not the roundabout's 25 advisory.
    timestamp, expiry = parser_expiry(cp_cam, "FSM5", "SpeedSign")
    if timestamp > self.dashboard_limit.observation.observed_ns:
      status, value_mps = volvo_sign(cp_cam.vl["FSM5"]["SpeedSign"])
      self.dashboard_limit.update(timestamp, status, value_mps, valid_until_ns=expiry)

    return ret

  @staticmethod
  def get_can_parsers(CP):
    if isinstance(CAR(CP.carFingerprint).config, VolvoC1PlatformConfig):
      return CarState._c1_can_parsers(CP)
    return {
      Bus.main: CANParser(DBC[CP.carFingerprint][Bus.main], [
        ("SPEED", 50), ("GEAR_POSITION", 40), ("LCA", 100), ("LCA_2", 50),
        ("LCA_3", 67), ("LCA_4", 29), ("LCA_5", 50),
      ], 0),
      Bus.pt: CANParser(DBC[CP.carFingerprint][Bus.pt], [
        ("ECM_1", 100), ("BUS1_CRUISE_CONTROL", 5),
      ], 1),
      Bus.party: CANParser(DBC[CP.carFingerprint][Bus.party], [
        ("PSCM", 100), ("DRIVER_INPUT", 100), ("PSCM_RELATED", 100),
      ], 2),
    }

  @staticmethod
  def _c1_can_parsers(CP):
    return {
      Bus.pt: CANParser(
        DBC[CP.carFingerprint][Bus.pt],
        [
          ("VehicleSpeed1", 50),
          ("CCButtons", 100),
          ("PSCM1", 50),
          ("PedalandBrake", 100),
          ("BrakeMessages", 50),
          ("TCM0", 10),
          ("ACC", 17),
          ("ECM7", float("nan")),  # C3 only: optional, it never invalidates CAN
          ("ECM3", float("nan")),  # C3 only: hides the standstill-hold flag (0x145 byte0); never invalidates CAN
          ("ECM4", float("nan")),  # the pull-away's override spoof (0x28C byte 1 bit 6); never invalidates CAN
          ("MiscCarInfo", 25),
          ("CEM0", 40),
          ("wheelspeed0", float("nan")),  # the brake light only (early ECM hand-back): optional, never invalidates CAN
        ],
        0,
      ),
      Bus.cam: CANParser(
        DBC[CP.carFingerprint][Bus.cam],
        [
          ("FSM0", 100),
          ("FSM1", 50),
          ("FSM5", 10),
        ] + ([("FSM2", 50), ("FSM4", 40), ("FSM3", float("nan"))] if CP.openpilotLongitudinalControl else []),
        2,
      ),
    }
