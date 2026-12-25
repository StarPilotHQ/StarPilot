import numpy as np
import math
from collections import defaultdict

from opendbc.can import CANDefine, CANParser
from opendbc.car import Bus, create_button_events, structs
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car import DT_CTRL
from opendbc.car.honda.canfd_longitudinal import CanfdRadarTracker, qualified as canfd_long_qualified
from opendbc.car.honda.hondacan import CanBus
from opendbc.car.honda.values import CAR, DBC, STEER_THRESHOLD, HondaFlags, CruiseButtons, CruiseSettings, \
                                                 GearShifter, CarControllerParams
from opendbc.car.interfaces import CarStateBase
from opendbc.car.dashboard_speed_limit import Tracker as LimitTracker, honda_sign, parser_expiry
from opendbc.can.dbc import DBC as CANDBC

TransmissionType = structs.CarParams.TransmissionType
SteerControlType = structs.CarParams.SteerControlType
ButtonType = structs.CarState.ButtonEvent.Type

# A pull of the deceleration paddle is reported for this long, so that a slow consumer cannot miss it
REGEN_PULL_FRAMES = int(0.1 / DT_CTRL)

BUTTONS_DICT = {CruiseButtons.RES_ACCEL: ButtonType.accelCruise, CruiseButtons.DECEL_SET: ButtonType.decelCruise,
                CruiseButtons.MAIN: ButtonType.mainCruise, CruiseButtons.CANCEL: ButtonType.cancel}
SETTINGS_BUTTONS_DICT = {CruiseSettings.DISTANCE: ButtonType.gapAdjustCruise, CruiseSettings.LKAS: ButtonType.lkas}


class CarState(CarStateBase):
  def __init__(self, CP):
    super().__init__(CP)
    can_define = CANDefine(DBC[CP.carFingerprint][Bus.pt])

    if CP.transmissionType != TransmissionType.manual:
      self.gearbox_msg = "GEARBOX_AUTO"
      if CP.transmissionType == TransmissionType.cvt:
        self.gearbox_msg = "GEARBOX_CVT"
      self.shifter_values = can_define.dv[self.gearbox_msg]["GEAR_SHIFTER"]

    self.car_state_scm_msg = "SCM_FEEDBACK"
    if CP.flags & HondaFlags.NIDEC_ALT_SCM_MESSAGES:
      self.car_state_scm_msg = "SCM_BUTTONS"

    self.brake_error_msg = "HYBRID_BRAKE_ERROR" if CP.flags & HondaFlags.HYBRID else "STANDSTILL"

    self.steer_status_values = defaultdict(lambda: "UNKNOWN", can_define.dv["STEER_STATUS"]["STEER_STATUS"])

    self.brake_switch_prev = False
    self.brake_switch_active = False
    self.low_speed_alert = False

    self.dynamic_v_cruise_units = bool(self.CP.flags & (HondaFlags.BOSCH_RADARLESS | HondaFlags.BOSCH_ALT_RADAR | HondaFlags.BOSCH_CANFD))
    self.cruise_setting = 0
    self.scm_ambient_light = 0
    self.v_cruise_pcm_prev = 0
    self.dashboard_limit = LimitTracker()

    # When available we use cp.vl["CAR_SPEED"]["ROUGH_CAR_SPEED_2"] to populate vEgoCluster
    # However, on cars without a digital speedometer this is not always present (HRV, FIT, CRV 2016, ILX and RDX)
    self.dash_speed_seen = False
    self.is_metric = False
    self.v_cruise_factor = 1.

    # Accord 11G openpilot longitudinal (CAN FD): radar handover state, read by the carcontroller
    self.canfd_radar = CanfdRadarTracker() if canfd_long_qualified(CP) else None
    # The radar disable leaves the brake module needing a few seconds after startup to clear prior faults
    self.initial_acc_fault_cleared = False
    self.initial_acc_fault_cleared_timer = int(10 / DT_CTRL)

    # Hybrid deceleration paddles: stock ACC cancels itself on a pull, openpilot longitudinal has to do the same
    self.has_regen_paddles = (self.canfd_radar is not None and bool(CP.flags & HondaFlags.HYBRID) and
                              CP.transmissionType == TransmissionType.automatic)
    self.regen_stage_prev = 0
    self.regen_pull_frames = 0

  def update_regen_paddle(self, stage: int) -> bool:
    """True for a moment after each pull of the deceleration paddle, i.e. each step up of the regen stage.

    The selected stage itself is not a pedal: it stays on after the paddle is released, and the PCM only clears it
    a few frames after openpilot engages, so treating it as one would block or cancel the next engagement.
    """
    if stage > self.regen_stage_prev:
      self.regen_pull_frames = REGEN_PULL_FRAMES
    pulled = self.regen_pull_frames > 0
    self.regen_pull_frames = max(0, self.regen_pull_frames - 1)
    self.regen_stage_prev = stage
    return pulled

  def update(self, can_parsers) -> structs.CarState:
    cp = can_parsers[Bus.pt]
    cp_cam = can_parsers[Bus.cam]
    if self.CP.flags & HondaFlags.HAS_BSM:
      cp_body = can_parsers[Bus.body]
    if self.canfd_radar is not None:
      self.canfd_radar.update(cp, can_parsers[Bus.radar])

    ret = structs.CarState()

    # car params
    v_weight_v = [0., 1.]  # don't trust smooth speed at low values to avoid premature zero snapping
    v_weight_bp = [1., 6.]   # smooth blending, below ~0.6m/s the smooth speed snaps to zero

    # update prevs, update must run once per loop
    prev_cruise_buttons = self.cruise_buttons
    prev_cruise_setting = self.cruise_setting
    self.cruise_setting = cp.vl["SCM_BUTTONS"]["CRUISE_SETTING"]
    self.cruise_buttons = cp.vl["SCM_BUTTONS"]["CRUISE_BUTTONS"]
    if self.CP.carFingerprint == CAR.HONDA_ACCORD_11G:
      self.scm_ambient_light = cp.vl["SCM_BUTTONS"]["AMBIENT_LIGHT_MAYBE"]

    # used for car hud message
    # TODO: find CAR_SPEED for HONDA_ODYSSEY_TWN or use ACC_HUD w/ detection
    self.is_metric = self.CP.carFingerprint in (CAR.HONDA_ODYSSEY_TWN,) or not cp.vl["CAR_SPEED"]["IMPERIAL_UNIT"]
    self.v_cruise_factor = CV.MPH_TO_MS if self.dynamic_v_cruise_units and not self.is_metric else CV.KPH_TO_MS

    # ******************* parse out can *******************

    # blend in transmission speed at low speed, since it has more low speed accuracy
    # STANDSTILL->WHEELS_MOVING bit can be noisy around zero, so use XMISSION_SPEED
    v_wheel = sum([cp.vl["WHEEL_SPEEDS"][f"WHEEL_SPEED_{s}"] for s in ("FL", "FR", "RL", "RR")]) / 4.0 * CV.KPH_TO_MS
    v_weight = float(np.interp(v_wheel, v_weight_bp, v_weight_v))
    lowspeed_source = cp.vl["CAR_SPEED"]["CAR_SPEED"] if self.CP.carFingerprint == CAR.ACURA_INTEGRA else cp.vl["ENGINE_DATA"]["XMISSION_SPEED"]
    ret.vEgoRaw = (1. - v_weight) * lowspeed_source * CV.KPH_TO_MS * self.CP.wheelSpeedFactor + v_weight * v_wheel
    ret.vEgo, ret.aEgo = self.update_speed_kf(ret.vEgoRaw)
    ret.standstill = lowspeed_source < 1e-5

    # doorOpen is true if we can find any door open, but signal locations vary, and we may only see the driver's door
    # TODO: Test the eight Nidec cars without SCM signals for driver's door state, may be able to consolidate further
    if self.CP.flags & HondaFlags.HAS_ALL_DOOR_STATES:
      ret.doorOpen = any([cp.vl["DOORS_STATUS"]["DOOR_OPEN_FL"], cp.vl["DOORS_STATUS"]["DOOR_OPEN_FR"],
                          cp.vl["DOORS_STATUS"]["DOOR_OPEN_RL"], cp.vl["DOORS_STATUS"]["DOOR_OPEN_RR"]])
    elif "DRIVERS_DOOR_OPEN" in cp.vl["SCM_BUTTONS"]:
      ret.doorOpen = bool(cp.vl["SCM_BUTTONS"]["DRIVERS_DOOR_OPEN"])
    else:
      ret.doorOpen = bool(cp.vl["SCM_FEEDBACK"]["DRIVERS_DOOR_OPEN"])

    ret.seatbeltUnlatched = bool(cp.vl["SEATBELT_STATUS"]["SEATBELT_DRIVER_LAMP"] or not cp.vl["SEATBELT_STATUS"]["SEATBELT_DRIVER_LATCHED"])

    steer_status = self.steer_status_values[cp.vl["STEER_STATUS"]["STEER_STATUS"]]
    ret.steerFaultPermanent = steer_status not in ("NORMAL", "NO_TORQUE_ALERT_1", "NO_TORQUE_ALERT_2", "LOW_SPEED_LOCKOUT", "TMP_FAULT")
    if self.CP.flags & HondaFlags.BOSCH_ALT_RADAR:
      # TODO: See if this logic works for all other Honda
      min_steer_speed = max(CarControllerParams.STEER_GLOBAL_MIN_SPEED, self.CP.minSteerSpeed)
      expected_low_speed_lockout = steer_status == "LOW_SPEED_LOCKOUT" and ret.vEgo < min_steer_speed
      ret.steerFaultTemporary = steer_status != "NORMAL" and not expected_low_speed_lockout
    else:
      # LOW_SPEED_LOCKOUT is not worth a warning
      # NO_TORQUE_ALERT_2 can be caused by bump or steering nudge from driver
      # FIXME: the stock camera stops steering on NO_TORQUE_ALERT_1
      ret.steerFaultTemporary = steer_status not in ("NORMAL", "LOW_SPEED_LOCKOUT", "NO_TORQUE_ALERT_2")

    if (self.CP.carFingerprint == CAR.ACURA_MDX_4G) and (steer_status == "TJA_LOW_SPEED_LOCKOUT"):
      ret.steerFaultPermanent = False
      ret.steerFaultTemporary = False

    if self.CP.flags & HondaFlags.EPS_FW_UNREAD:
      ret.steerFaultPermanent = True

    if self.CP.steerControlType == SteerControlType.angle and self.CP.flags & HondaFlags.EPS_ANGLE_LOOP_FW:
      # the angle-loop EPS's angle is a valid absolute angle only while all three sensor status bits read 1; outside
      # that the EPS would servo from a false angle, so do not steer
      sensors = cp.vl["STEERING_SENSORS"]
      if not all(sensors[f"STEER_SENSOR_STATUS_{i}"] == 1 for i in (1, 2, 3)):
        ret.steerFaultTemporary = True

    # All Honda EPS cut off slightly above standstill, some much higher
    # Don't alert in the near-standstill range, but alert for per-vehicle configured minimums above that
    if CarControllerParams.STEER_GLOBAL_MIN_SPEED < ret.vEgo < (self.CP.minSteerSpeed + 0.5):
      self.low_speed_alert = True
    elif ret.vEgo > (self.CP.minSteerSpeed + 1.):
      # TODO: better handle delayed steering enablement on ALT_RADAR cars
      self.low_speed_alert = False
    ret.lowSpeedAlert = self.low_speed_alert

    if self.CP.flags & HondaFlags.BOSCH_RADARLESS:
      ret.accFaulted = bool(cp.vl["CRUISE_FAULT_STATUS"]["CRUISE_FAULT"])
    else:
      if self.CP.openpilotLongitudinalControl:
        if (self.CP.carFingerprint == CAR.ACURA_MDX_4G or self.canfd_radar is not None) and \
           (self.CP.flags & HondaFlags.BOSCH_ALT_BRAKE):
          ret.accFaulted = bool(cp.vl["BRAKE_MODULE"]["CRUISE_FAULT"])
        else:
          ret.accFaulted = bool(cp.vl[self.brake_error_msg]["BRAKE_ERROR_1"] or cp.vl[self.brake_error_msg]["BRAKE_ERROR_2"])

      # Log non-critical stock ACC/LKAS faults if Nidec (camera)
      if not (self.CP.flags & HondaFlags.BOSCH):
        ret.carFaultedNonCritical = bool(cp_cam.vl["ACC_HUD"]["ACC_PROBLEM"] or cp_cam.vl["LKAS_HUD"]["LKAS_PROBLEM"])

    ret.espDisabled = cp.vl["VSA_STATUS"]["ESP_DISABLED"] != 0

    if self.CP.carFingerprint not in (CAR.HONDA_ODYSSEY_TWN,):
      self.dash_speed_seen = self.dash_speed_seen or cp.vl["CAR_SPEED"]["ROUGH_CAR_SPEED_2"] > 1e-3
      if self.dash_speed_seen:
        conversion = CV.KPH_TO_MS if self.is_metric else CV.MPH_TO_MS
        ret.vEgoCluster = cp.vl["CAR_SPEED"]["ROUGH_CAR_SPEED_2"] * conversion

    ret.steeringAngleDeg = cp.vl["STEERING_SENSORS"]["STEER_ANGLE"]
    ret.steeringRateDeg = cp.vl["STEERING_SENSORS"]["STEER_ANGLE_RATE"]

    ret.leftBlinker, ret.rightBlinker = self.update_blinker_from_stalk(
      250, cp.vl["SCM_FEEDBACK"]["LEFT_BLINKER"], cp.vl["SCM_FEEDBACK"]["RIGHT_BLINKER"])
    ret.brakeHoldActive = cp.vl["VSA_STATUS"]["BRAKE_HOLD_ACTIVE"] == 1
    ret.parkingBrake = bool(cp.vl[self.car_state_scm_msg]["PARKING_BRAKE_ON"])

    if self.CP.transmissionType == TransmissionType.manual:
      ret.gearShifter = GearShifter.reverse if bool(cp.vl[self.car_state_scm_msg]["REVERSE_LIGHT"]) else GearShifter.drive
    else:
      gear_position = self.shifter_values.get(cp.vl[self.gearbox_msg]["GEAR_SHIFTER"], None)
      ret.gearShifter = self.parse_gear_shifter(gear_position)

    if self.CP.flags & HondaFlags.GAS_INTERCEPTOR:
      sensor = cp.vl["GAS_SENSOR"]
      ret.gasPressed = sensor["STATE"] != 0 or (sensor["INTERCEPTOR_GAS"] + sensor["INTERCEPTOR_GAS2"]) / 2.0 > 492
    else:
      ret.gasPressed = cp.vl["POWERTRAIN_DATA"]["PEDAL_GAS"] > 1e-5

    if self.has_regen_paddles:
      ret.regenBraking = self.update_regen_paddle(int(cp.vl["GEARBOX_AUTO"]["REGEN_STAGE_SELECTION"]))

    ret.steeringTorque = cp.vl["STEER_STATUS"]["STEER_TORQUE_SENSOR"]
    ret.steeringPressed = abs(ret.steeringTorque) > STEER_THRESHOLD.get(self.CP.carFingerprint, 1200)

    if self.CP.flags & HondaFlags.BOSCH:
      # The PCM always manages its own cruise control state, but doesn't publish it
      if self.CP.flags & HondaFlags.BOSCH_RADARLESS:
        ret.cruiseState.nonAdaptive = cp_cam.vl["ACC_HUD"]["CRUISE_CONTROL_LABEL"] != 0

      if not self.CP.openpilotLongitudinalControl:
        # ACC_HUD is on camera bus on radarless cars
        acc_hud = cp_cam.vl["ACC_HUD"] if self.CP.flags & HondaFlags.BOSCH_RADARLESS else cp.vl["ACC_HUD"]
        ret.cruiseState.nonAdaptive = acc_hud["CRUISE_CONTROL_LABEL"] != 0
        ret.cruiseState.standstill = acc_hud["CRUISE_SPEED"] == 252.

        # On set, cruise set speed pulses between 254~255 and the set speed prev is set to avoid this.
        ret.cruiseState.speed = self.v_cruise_pcm_prev if acc_hud["CRUISE_SPEED"] > 160.0 else acc_hud["CRUISE_SPEED"] * self.v_cruise_factor
        self.v_cruise_pcm_prev = ret.cruiseState.speed
    else:
      ret.cruiseState.speed = cp.vl["CRUISE"]["CRUISE_SPEED_PCM"] * CV.KPH_TO_MS

    if self.CP.flags & HondaFlags.BOSCH_ALT_BRAKE:
      ret.brakePressed = cp.vl["BRAKE_MODULE"]["BRAKE_PRESSED"] != 0
    else:
      powertrain_data = cp.vl["POWERTRAIN_DATA"]
      # brake switch has shown some single time step noise, so only considered when
      # switch is on for at least 2 consecutive CAN samples
      # brake switch rises earlier than brake pressed but is never 1 when in park
      brake_switch_vals = cp.vl_all["POWERTRAIN_DATA"]["BRAKE_SWITCH"]
      if len(brake_switch_vals):
        brake_switch = powertrain_data["BRAKE_SWITCH"] != 0
        if len(brake_switch_vals) > 1:
          self.brake_switch_prev = brake_switch_vals[-2] != 0
        self.brake_switch_active = brake_switch and self.brake_switch_prev
        self.brake_switch_prev = brake_switch
      ret.brakePressed = (powertrain_data["BRAKE_PRESSED"] != 0) or self.brake_switch_active

    ret.cruiseState.enabled = cp.vl["POWERTRAIN_DATA"]["ACC_STATUS"] != 0
    ret.cruiseState.available = bool(cp.vl[self.car_state_scm_msg]["MAIN_ON"])

    if self.canfd_radar is not None:
      # Faults left over from before the radar handover take a few seconds to clear after startup. accFaulted is not
      # reversible until offroad, so hold engagement off through cruiseState.available instead during that window.
      if ret.accFaulted:
        if not self.initial_acc_fault_cleared:
          ret.accFaulted = False
          ret.cruiseState.available = False
      elif self.initial_acc_fault_cleared_timer == 0:
        self.initial_acc_fault_cleared = True
      self.initial_acc_fault_cleared_timer = max(0, self.initial_acc_fault_cleared_timer - 1)

      # Engagement follows the radar handover: until openpilot authors ACC_CONTROL nobody would act on its
      # longitudinal commands, so hold engagement off; a failed or lost handover is a cruise fault for the drive
      if not self.canfd_radar.handover_complete:
        ret.cruiseState.available = False
      if self.canfd_radar.handover_fault:
        ret.accFaulted = True

    if self.CP.flags & HondaFlags.BOSCH:
      # TODO: find the radarless AEB_STATUS bit and make sure ACCEL_COMMAND is correct to enable AEB alerts
      if not (self.CP.flags & HondaFlags.BOSCH_RADARLESS):
        ret.stockAeb = (not self.CP.openpilotLongitudinalControl) and bool(cp.vl["ACC_CONTROL"]["AEB_STATUS"] and cp.vl["ACC_CONTROL"]["ACCEL_COMMAND"] < -1e-5)
    else:
      ret.stockAeb = bool(cp_cam.vl["BRAKE_COMMAND"]["AEB_REQ_1"] and cp_cam.vl["BRAKE_COMMAND"]["COMPUTER_BRAKE"] > 1e-5)

    self.acc_hud = False
    self.lkas_hud = False
    if not (self.CP.flags & HondaFlags.BOSCH):
      ret.stockFcw = cp_cam.vl["BRAKE_COMMAND"]["FCW"] != 0
      self.acc_hud = cp_cam.vl["ACC_HUD"]
      self.stock_brake = cp_cam.vl["BRAKE_COMMAND"]
    if self.CP.flags & HondaFlags.BOSCH_RADARLESS or self.CP.carFingerprint == CAR.HONDA_ACCORD_11G:
      self.lkas_hud = cp_cam.vl["LKAS_HUD"]

    if self.CP.flags & HondaFlags.HAS_BSM:
      # BSM messages are on B-CAN, requires a panda forwarding B-CAN messages to CAN 0
      # more info here: https://github.com/commaai/openpilot/pull/1867
      ret.leftBlindspot = cp_body.vl["BSM_STATUS_LEFT"]["BSM_ALERT"] == 1
      ret.rightBlindspot = cp_body.vl["BSM_STATUS_RIGHT"]["BSM_ALERT"] == 1

    ret.buttonEvents = [
      *create_button_events(self.cruise_buttons, prev_cruise_buttons, BUTTONS_DICT),
      *create_button_events(self.cruise_setting, prev_cruise_setting, SETTINGS_BUTTONS_DICT),
    ]

    # The TSR byte has explicit speed-sign codes 97..113 and 125 for unavailable.
    # A parser's default zero has no timestamp and is never evidence of absence.
    source = cp if self.CP.flags & HondaFlags.BOSCH and not self.CP.flags & (HondaFlags.BOSCH_RADARLESS | HondaFlags.BOSCH_CANFD) else cp_cam
    timestamp, expiry = parser_expiry(source, "CAMERA_MESSAGES", "SPEED_LIMIT_SIGN")
    if timestamp > self.dashboard_limit.observation.observed_ns:
      raw = int(source.vl["CAMERA_MESSAGES"]["SPEED_LIMIT_SIGN"])
      status, speed = honda_sign(raw)
      self.dashboard_limit.update(timestamp, status, speed, valid_until_ns=expiry)

    return ret

  def get_can_parsers(self, CP):
    dbc_name = DBC[CP.carFingerprint][Bus.pt]
    has_tsr = "CAMERA_MESSAGES" in CANDBC(dbc_name).name_to_msg
    on_pt = CP.flags & HondaFlags.BOSCH and not CP.flags & (HondaFlags.BOSCH_RADARLESS | HondaFlags.BOSCH_CANFD)
    pt_messages = [("CAMERA_MESSAGES", math.nan)] if has_tsr and on_pt else []
    if CP.flags & HondaFlags.GAS_INTERCEPTOR:
      pt_messages.append(("GAS_SENSOR", 50))
    canfd_long = canfd_long_qualified(CP)
    if canfd_long:
      # Radar-alive and relay-open detection for the deferred radar disable: both go silent on purpose (the radar
      # is disabled, the camera ends up behind the open relay), so skip their alive/timeout checks.
      pt_messages += [("ACC_CONTROL", math.nan), ("STEERING_CONTROL", math.nan), ("RADAR_REFERENCE", 0)]
    parsers = {
      Bus.pt: CANParser(dbc_name, pt_messages, CanBus(CP).pt),
      Bus.cam: CANParser(dbc_name, [("CAMERA_MESSAGES", math.nan)] if has_tsr and not on_pt else [], CanBus(CP).camera),
    }
    if CP.flags & HondaFlags.GAS_INTERCEPTOR:
      parsers[Bus.pt].message_states[0x201].ignore_checksum = True
      parsers[Bus.pt].message_states[0x201].ignore_counter = True
    if CP.flags & HondaFlags.HAS_BSM:
      parsers[Bus.body] = CANParser(DBC[CP.carFingerprint][Bus.body], [], CanBus(CP).radar)
    if canfd_long:
      # The radar's tick references keep running while its data messages are disabled; they phase the look-alikes.
      #   0x710 RADAR_SUPP_TICK_REFERENCE (1 Hz), 0x730 RADAR_HUD_TICK_REFERENCE (10 Hz), 0x750 RADAR_50HZ_TICK_REFERENCE
      parsers[Bus.radar] = CANParser(dbc_name, [
        ("RADAR_SUPP_TICK_REFERENCE", 0),
        ("RADAR_HUD_TICK_REFERENCE", 0),
        ("RADAR_50HZ_TICK_REFERENCE", 0),
      ], CanBus(CP).radar)

    return parsers
