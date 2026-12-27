from opendbc.car.gps import CarGpsTracker, get_car_gps_config
import math

from opendbc.can import CANDefine, CANParser
from opendbc.can.dbc import DBC as CANDBC
from opendbc.car import Bus, create_button_events, structs
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.ford.fordcan import CanBus
from opendbc.car.ford.stock_cruise import FordStockCruiseButton
from opendbc.car.ford.values import CAR, DBC, CarControllerParams, FordFlags, FORD_CD6_CARS, FORD_EV_CARS
from opendbc.car.interfaces import CarStateBase
from opendbc.car.dashboard_speed_limit import Tracker as LimitTracker, ford_sign, parser_expiry

ButtonType = structs.CarState.ButtonEvent.Type
GearShifter = structs.CarState.GearShifter
TransmissionType = structs.CarParams.TransmissionType


class CarState(CarStateBase):
  def __init__(self, CP):
    super().__init__(CP)
    self.car_gps_tracker = CarGpsTracker(CP)
    self.car_gps_supported = self.car_gps_tracker.config is not None
    can_define = CANDefine(DBC[CP.carFingerprint][Bus.pt])
    if CP.transmissionType == TransmissionType.automatic:
      if CP.carFingerprint == CAR.FORD_MONDEO_MK5:
        self.shifter_values = can_define.dv["Gear_Shift_by_Wire_FD1"]["TrnRng_D_RqGsm"]
      elif CP.flags & FordFlags.ALT_STEER_ANGLE:
        self.shifter_values = can_define.dv["TransGearData"]["GearLvrPos_D_Actl"]
      else:
        self.shifter_values = can_define.dv["PowertrainData_10"]["TrnRng_D_Rq"]

    self.distance_button = 0
    self.dashboard_limit = LimitTracker()
    self.lc_button = 0
    self.cancel_button = False
    self.cancel_resume_button = FordStockCruiseButton()
    self.cruise_buttons = {ButtonType.accelCruise: False, ButtonType.decelCruise: False}
    self.steering_angle_offset_deg = 0.0
    self.lkas_available = False
    self.lkas_available_ts_nanos = 0
    self.lateral_motion_control = None
    # Classic CAN EPS telemetry (0x417 TrailerAid_Data2, 0x3CC Lane_Assist_Data3, 0x082 EPAS_INFO, 0x07E)
    self.lat_ctl_lim_stat = 0          # 0=None, 1=LimitClose, 2=LimitReached, 3=LimitWithDriverActive
    self.lat_ctl_ste_stat = 0          # 0=Unavailable, 1=Available, 2=ContLatCtrl, 3=RampOut, 4=Denied
    self.steer_drive_mode = 0          # 0x417 SelDrvMdeSte_D_Stat
    self.chassis_drive_mode = 0        # 0x41E BrakeSysFeatures_3 SelDrvMdeChassis2_D_Rq
    self.lat_ctl_telemetry_seen = False
    self.eps_module_stat = 2           # 0x082 SteMdule_D_Stat (2=Normal_Op_Full_Assist)
    self.eps_current_amps = 0.0        # 0x082 SteMdule_I_Est
    self.eps_voltage_v = 0.0           # 0x082 SteMdule_U_Meas
    self.la_act_avail = 0              # 0x3CC LaActAvail_D_Actl
    self.la_act_deny = False           # 0x3CC LaActDeny_B_Actl
    self.la_hands_off = False          # 0x3CC LaHandsOff_B_Actl
    self.tja_hands_on_conf = False     # 0x3CC TjaHandsOnCnfdnc_B_Est
    self.pinion_checksum_valid = True
    self.engine_rpm = 0.0              # 0x204 EngVehicleSpThrottle EngAout_N_Actl
    # Standstill RCM 0x091 yaw-rate bias tracker (zeros permanent sensor offset like -0.010 rad/s)
    self._yaw_rate_bias = 0.0
    self._yaw_standstill_frames = 0
    self._yaw_standstill_accum = 0.0
    self._abs_active_frames = 0

  def get_car_gps(self):
    return self.car_gps_tracker.get()

  def update(self, can_parsers) -> structs.CarState:
    cp = can_parsers[Bus.pt]
    cp_cam = can_parsers[Bus.cam]

    ret = structs.CarState()

    # Occasionally on startup, the ABS module recalibrates the steering pinion offset, so we need to block engagement
    # The vehicle usually recovers out of this state within a minute of normal driving
    if self.CP.flags & FordFlags.ALT_STEER_ANGLE:
      park_aid = cp.vl["ParkAid_Data"]
      ret.vehicleSensorsInvalid = (cp.ts_nanos["ParkAid_Data"]["ExtSteeringAngleReq2"] == 0 or
                                   cp.ts_nanos["SteeringPinion_Data_Alt"]["StePinRelInit_An_Sns"] == 0 or
                                   int((park_aid["ExtSteeringAngleReq2"] + 1000) * 10) in (32766, 32767) or
                                   park_aid["EPASExtAngleStatReq"] != 0 or park_aid["ApaSys_D_Stat"] not in (0, 1))
    else:
      ret.vehicleSensorsInvalid = cp.vl["SteeringPinion_Data"]["StePinCompAnEst_D_Qf"] != 3

    # car speed
    ret.vEgoRaw = cp.vl["BrakeSysFeatures"]["Veh_V_ActlBrk"] * CV.KPH_TO_MS
    ret.vEgo, ret.aEgo = self.update_speed_kf(ret.vEgoRaw)
    ret.standstill = cp.vl["DesiredTorqBrk"]["VehStop_D_Stat"] == 1
    yaw_msg = cp.vl["Yaw_Data_FD1"]
    raw_yaw = float(yaw_msg["VehYaw_W_Actl"])
    yaw_qf_ok = int(yaw_msg.get("VehYawWActl_D_Qf", 3)) == 3
    # Auto-zero permanent standstill RCM 0x091 yaw bias (e.g. -0.010 rad/s on CD6 Aviator)
    # after >=1.5 s continuous standstill with valid QF=3 so non-pinion Fords get unbiased yaw curvature.
    # Bounded to +-0.015 rad/s so yaw bias correction stays within Panda's 0.002 m^-1 curvature margin at 10 m/s.
    if ret.standstill and yaw_qf_ok and abs(ret.vEgoRaw) < 0.05 and math.isfinite(raw_yaw) and abs(raw_yaw) <= 0.02:
      self._yaw_standstill_frames += 1
      if self._yaw_standstill_frames <= 150:
        self._yaw_standstill_accum += raw_yaw
        if self._yaw_standstill_frames == 150:
          mean_bias = self._yaw_standstill_accum / 150.0
          if 0.002 <= abs(mean_bias) <= 0.015:
            self._yaw_rate_bias = mean_bias
      else:
        cand = 0.99 * self._yaw_rate_bias + 0.01 * raw_yaw
        self._yaw_rate_bias = max(-0.015, min(0.015, cand)) if abs(cand) >= 0.0015 else 0.0
    else:
      self._yaw_standstill_frames = 0
      self._yaw_standstill_accum = 0.0
    ret.yawRate = raw_yaw - self._yaw_rate_bias

    # gas pedal & engine RPM (0x204 EngVehicleSpThrottle)
    eng_throttle = cp.vl["EngVehicleSpThrottle"]
    ret.gasPressed = eng_throttle["ApedPos_Pc_ActlArb"] / 100. > 1e-6
    rpm_val = eng_throttle.get("EngAout_N_Actl", 0.0)
    self.engine_rpm = float(rpm_val) if math.isfinite(rpm_val) else 0.0

    # brake pedal
    ret.brakePressed = cp.vl["EngBrakeData"]["BpedDrvAppl_D_Actl"] == 2
    ret.parkingBrake = cp.vl["DesiredTorqBrk"]["PrkBrkStatus"] in (1, 2)

    # steering wheel
    if self.CP.flags & FordFlags.ALT_STEER_ANGLE:
      initial_angle = cp.vl["SteeringPinion_Data_Alt"]["StePinRelInit_An_Sns"]
      if not ret.vehicleSensorsInvalid:
        self.steering_angle_offset_deg = cp.vl["ParkAid_Data"]["ExtSteeringAngleReq2"] - initial_angle
      ret.steeringAngleDeg = initial_angle + self.steering_angle_offset_deg
    else:
      pinion = cp.vl["SteeringPinion_Data"]
      ret.steeringAngleDeg = pinion["StePinComp_An_Est"]
      # Passive Nexteer T3T6/CD6 0x07E checksum check (MM531A: ~(byte0 + byte1 + cnt) & 0xFF).
      # Gated strictly to CD6 (matching Panda ford_bp_100hz) because non-CD6 gas variants may omit StePinAn_No_Cs.
      if self.CP.carFingerprint in FORD_CD6_CARS and cp.ts_nanos["SteeringPinion_Data"]["StePinAn_No_Cs"] > 0:
        rel_raw = int(round((pinion["StePinRelInit_An_Sns"] + 3200.0) * 10.0)) & 0xFFFF
        cnt_raw = int(pinion["StePinAn_No_Cnt"]) & 0xF
        expected_cs = (~(((rel_raw >> 8) + (rel_raw & 0xFF) + cnt_raw) & 0xFF)) & 0xFF
        self.pinion_checksum_valid = int(pinion["StePinAn_No_Cs"]) == expected_cs
      else:
        self.pinion_checksum_valid = True
    epas = cp.vl["EPAS_INFO"]
    ret.steeringTorque = epas["SteeringColumnTorque"]
    ret.steeringPressed = self.update_steering_pressed(abs(ret.steeringTorque) > CarControllerParams.STEER_DRIVER_ALLOWANCE, 5)
    ret.steerFaultTemporary = epas["EPAS_Failure"] == 1
    ret.steerFaultPermanent = epas["EPAS_Failure"] in (2, 3)
    self.eps_module_stat = int(epas.get("SteMdule_D_Stat", 2))
    self.eps_current_amps = float(epas.get("SteMdule_I_Est", 0.0))
    self.eps_voltage_v = float(epas.get("SteMdule_U_Meas", 0.0))
    ret.espDisabled = cp.vl["Cluster_Info1_FD1"]["DrvSlipCtlMde_D_Rq"] != 0  # 0 is default mode
    # the PSCM stops lane assist (LaActAvail_D_Actl -> 0) when ABS is active.
    # On Ford EVs (Mach-E / F-150 Lightning), blended regen/eBooster can briefly pulse AbsActv_B_Actl
    # over road undulations with no cluster ESC light or PSCM dropout (Issue #19). Debounce 200 ms
    # (20 frames @ 100 Hz) on EVs so brief bump blips don't false-disable while real ABS/ESC still trips promptly.
    abs_active = bool(cp.vl["DesiredTorqBrk"]["AbsActv_B_Actl"])
    if self.CP.carFingerprint in FORD_EV_CARS:
      self._abs_active_frames = self._abs_active_frames + 1 if abs_active else 0
      ret.espActive = self._abs_active_frames >= 20
    else:
      ret.espActive = abs_active

    if self.CP.flags & FordFlags.CANFD:
      lka3 = cp.vl["Lane_Assist_Data3_FD1"]
      self.lat_ctl_ste_stat = int(lka3["LatCtlSte_D_Stat"])
      self.lat_ctl_lim_stat = int(lka3["LatCtlLim_D_Stat"])
      self.lat_ctl_telemetry_seen = True
      ret.steerFaultTemporary |= self.lat_ctl_ste_stat not in (1, 2, 3)
    elif not self.CP.flags & FordFlags.LKA_STEERING:
      # Classic CAN T3T6/CD6: LatCtlSte_D_Stat and LatCtlLim_D_Stat are broadcast on 0x417 TrailerAid_Data2
      # (event-driven 30 ms MDT + 1 Hz cyclic), while 0x3CC carries LKA/TJA availability and hands-on status.
      if cp.ts_nanos["TrailerAid_Data2"]["LatCtlSte_D_Stat"] > 0:
        trailer = cp.vl["TrailerAid_Data2"]
        self.lat_ctl_telemetry_seen = True
        self.lat_ctl_lim_stat = int(trailer["LatCtlLim_D_Stat"])
        self.lat_ctl_ste_stat = int(trailer["LatCtlSte_D_Stat"])
        self.steer_drive_mode = int(trailer["SelDrvMdeSte_D_Stat"])
        if self.CP.carFingerprint in FORD_CD6_CARS:
          # Classic CAN 0x417 LatCtlSte_D_Stat: 0=Inactive, 1=Available, 2=Active, 3=RampOut; >=4 is fault/denied
          ret.steerFaultTemporary |= self.lat_ctl_ste_stat not in (0, 1, 2, 3)
      if cp.ts_nanos["Lane_Assist_Data3_FD1"]["LaActAvail_D_Actl"] > 0:
        lka3 = cp.vl["Lane_Assist_Data3_FD1"]
        self.la_act_avail = int(lka3["LaActAvail_D_Actl"])
        self.la_act_deny = bool(lka3["LaActDeny_B_Actl"])
        self.la_hands_off = bool(lka3["LaHandsOff_B_Actl"])
        self.tja_hands_on_conf = bool(lka3["TjaHandsOnCnfdnc_B_Est"])
      if "BrakeSysFeatures_3" in cp.ts_nanos and cp.ts_nanos["BrakeSysFeatures_3"]["SelDrvMdeChassis2_D_Rq"] > 0:
        self.chassis_drive_mode = int(cp.vl["BrakeSysFeatures_3"]["SelDrvMdeChassis2_D_Rq"])
    if self.CP.flags & FordFlags.LKA_STEERING:
      self.lkas_available_ts_nanos = cp.ts_nanos["Lane_Assist_Data3_FD1"]["LaActAvail_D_Actl"]
      self.lkas_available = (self.lkas_available_ts_nanos > 0 and
                             cp.vl["Lane_Assist_Data3_FD1"]["LaActAvail_D_Actl"] == 3 and
                             cp.vl["Lane_Assist_Data3_FD1"]["LaActDeny_B_Actl"] == 0)
      self.lateral_motion_control = cp_cam.vl["LateralMotionControl"]
      ret.steerFaultTemporary |= not self.lkas_available

    # cruise state
    is_metric = cp.vl["INSTRUMENT_PANEL"]["METRIC_UNITS"] == 1 if not self.CP.flags & FordFlags.CANFD else False
    ret.cruiseState.speed = cp.vl["EngBrakeData"]["Veh_V_DsplyCcSet"] * (CV.KPH_TO_MS if is_metric else CV.MPH_TO_MS)
    ret.cruiseState.enabled = cp.vl["EngBrakeData"]["CcStat_D_Actl"] in (4, 5)
    ret.cruiseState.available = cp.vl["EngBrakeData"]["CcStat_D_Actl"] in (3, 4, 5)
    ret.cruiseState.nonAdaptive = cp.vl["Cluster_Info1_FD1"]["AccEnbl_B_RqDrv"] == 0
    ret.cruiseState.standstill = cp.vl["EngBrakeData"]["AccStopMde_D_Rq"] == 3
    ret.accFaulted = cp.vl["EngBrakeData"]["CcStat_D_Actl"] in (1, 2)
    if not self.CP.openpilotLongitudinalControl:
      ret.accFaulted = ret.accFaulted or cp_cam.vl["ACCDATA"]["CmbbDeny_B_Actl"] == 1

    # gear
    if self.CP.transmissionType == TransmissionType.automatic:
      if self.CP.carFingerprint == CAR.FORD_MONDEO_MK5:
        gear = self.shifter_values.get(cp.vl["Gear_Shift_by_Wire_FD1"]["TrnRng_D_RqGsm"])
      elif self.CP.flags & FordFlags.ALT_STEER_ANGLE:
        gear = self.shifter_values.get(cp.vl["TransGearData"]["GearLvrPos_D_Actl"])
      else:
        gear = self.shifter_values.get(cp.vl["PowertrainData_10"]["TrnRng_D_Rq"])
      if self.CP.carFingerprint in (CAR.FORD_EDGE_MK2, CAR.FORD_MONDEO_MK5) and gear == "SPORT_DRIVESPORT":
        gear = "SPORT"
      ret.gearShifter = self.parse_gear_shifter(gear)
    elif self.CP.transmissionType == TransmissionType.manual:
      if bool(cp.vl["BCM_Lamp_Stat_FD1"]["RvrseLghtOn_B_Stat"]):
        ret.gearShifter = GearShifter.reverse
      else:
        ret.gearShifter = GearShifter.drive

    # safety
    ret.stockFcw = bool(cp_cam.vl["ACCDATA_3"]["FcwVisblWarn_B_Rq"])
    ret.stockAeb = bool(cp_cam.vl["ACCDATA_2"]["CmbbBrkDecel_B_Rq"])

    # button presses
    ret.leftBlinker = cp.vl["Steering_Data_FD1"]["TurnLghtSwtch_D_Stat"] == 1
    ret.rightBlinker = cp.vl["Steering_Data_FD1"]["TurnLghtSwtch_D_Stat"] == 2
    # TODO: block this going to the camera otherwise it will enable stock TJA
    ret.genericToggle = bool(cp.vl["Steering_Data_FD1"]["TjaButtnOnOffPress"])
    prev_distance_button = self.distance_button
    prev_lc_button = self.lc_button
    self.distance_button = cp.vl["Steering_Data_FD1"]["AccButtnGapTogglePress"]
    self.lc_button = bool(cp.vl["Steering_Data_FD1"]["TjaButtnOnOffPress"])
    prev_cancel_button = self.cancel_button
    cancel, _ = self.cancel_resume_button.update(
      bool(cp.vl["Steering_Data_FD1"]["CcAslButtnCnclResPress"]),
      ret.cruiseState.available, ret.cruiseState.enabled)
    self.cancel_button = bool(cp.vl["Steering_Data_FD1"]["CcAslButtnCnclPress"]) or cancel

    # lock info
    ret.doorOpen = any([cp.vl["BodyInfo_3_FD1"]["DrStatDrv_B_Actl"], cp.vl["BodyInfo_3_FD1"]["DrStatPsngr_B_Actl"],
                        cp.vl["BodyInfo_3_FD1"]["DrStatRl_B_Actl"], cp.vl["BodyInfo_3_FD1"]["DrStatRr_B_Actl"]])
    ret.seatbeltUnlatched = cp.vl["RCMStatusMessage2_FD1"]["FirstRowBuckleDriver"] == 2

    # blindspot sensors
    if self.CP.flags & FordFlags.HAS_BSM:
      cp_bsm = cp_cam if self.CP.flags & FordFlags.CANFD else cp
      ret.leftBlindspot = cp_bsm.vl["Side_Detect_L_Stat"]["SodDetctLeft_D_Stat"] != 0
      ret.rightBlindspot = cp_bsm.vl["Side_Detect_R_Stat"]["SodDetctRight_D_Stat"] != 0

    # Stock steering buttons so that we can passthru blinkers etc.
    self.buttons_stock_values = cp.vl["Steering_Data_FD1"]
    # Stock values from IPMA so that we can retain some stock functionality
    self.acc_tja_status_stock_values = cp_cam.vl["ACCDATA_3"]
    self.lkas_status_stock_values = cp_cam.vl["IPMA_Data"]

    button_events = [
      *create_button_events(self.distance_button, prev_distance_button, {1: ButtonType.gapAdjustCruise}),
      *create_button_events(self.lc_button, prev_lc_button, {1: ButtonType.lkas}),
    ]

    if self.CP.openpilotLongitudinalControl:
      button_events += create_button_events(self.cancel_button, prev_cancel_button, {1: ButtonType.cancel})
      for button, signals in (
        (ButtonType.accelCruise, ('CcAslButtnSetIncPress', 'CcAslButtnResIncPress', 'CcAslButtnIndxIncPress')),
        (ButtonType.decelCruise, ('CcAslButtnSetDecPress', 'CcAslButtnResDecPress', 'CcAslButtnIndxDecPress')),
      ):
        pressed = any(self.buttons_stock_values[signal] for signal in signals)
        button_events += create_button_events(pressed, self.cruise_buttons[button], {1: button})
        self.cruise_buttons[button] = pressed

    ret.buttonEvents = button_events

    timestamp, expiry = parser_expiry(cp_cam, "Traffic_RecognitnData", "TsrVLim1MsgTxt_D_Rq")
    if timestamp > self.dashboard_limit.observation.observed_ns:
      speed = int(cp_cam.vl["Traffic_RecognitnData"]["TsrVLim1MsgTxt_D_Rq"])
      unit = int(cp_cam.vl["Traffic_RecognitnData"]["TsrVlUnitMsgTxt_D_Rq"])
      status, value_mps = ford_sign(speed, unit)
      self.dashboard_limit.update(timestamp, status, value_mps, valid_until_ns=expiry)

    self.car_gps_tracker.update(cp)
    return ret

  @staticmethod
  def get_can_parsers(CP):
    dbc_name = DBC[CP.carFingerprint][Bus.pt]
    cam_messages = [("IPMA_Data", 1)]
    if "Traffic_RecognitnData" in CANDBC(dbc_name).name_to_msg:
      cam_messages.append(("Traffic_RecognitnData", math.nan))
    pt_messages = []
    if CP.flags & FordFlags.NEW_PORT:
      # Subscribe before the first update so the new ports cannot miss their first source frame.
      pt_messages = [
        ("BrakeSysFeatures", 50), ("Yaw_Data_FD1", 100), ("DesiredTorqBrk", 50),
        ("EngVehicleSpThrottle", 100), ("EngBrakeData", 10), ("EPAS_INFO", 50),
        ("Cluster_Info1_FD1", 10), ("Steering_Data_FD1", 10),
        ("BodyInfo_3_FD1", 2), ("RCMStatusMessage2_FD1", 10),
      ]
      if CP.flags & FordFlags.ALT_STEER_ANGLE:
        pt_messages += [("ParkAid_Data", 50), ("SteeringPinion_Data_Alt", 100)]
      else:
        pt_messages.append(("SteeringPinion_Data", 100))
      if CP.flags & FordFlags.CANFD:
        pt_messages.append(("Lane_Assist_Data3_FD1", 30))
      else:
        pt_messages.append(("INSTRUMENT_PANEL", 1))
      if CP.transmissionType == TransmissionType.automatic:
        gear = ("Gear_Shift_by_Wire_FD1" if CP.flags & FordFlags.CANFD else
                "TransGearData" if CP.flags & FordFlags.ALT_STEER_ANGLE else "PowertrainData_10")
        pt_messages.append((gear, 10))
    if CP.transmissionType == TransmissionType.manual:
      pt_messages.append(("BCM_Lamp_Stat_FD1", 10))
    if CP.flags & FordFlags.LKA_STEERING:
      pt_messages.append(("Lane_Assist_Data3_FD1", 30))
      cam_messages.append(("LateralMotionControl", 20))
    elif not (CP.flags & FordFlags.CANFD):
      # Optional Classic CAN EPS telemetry (0x417/0x41E are event-driven + 1 Hz cyclic; math.nan avoids false timeouts)
      pt_messages += [("TrailerAid_Data2", math.nan), ("Lane_Assist_Data3_FD1", math.nan)]
      if "BrakeSysFeatures_3" in CANDBC(dbc_name).name_to_msg:
        pt_messages.append(("BrakeSysFeatures_3", math.nan))
    gps = get_car_gps_config(CP)
    if gps is not None:
      pt_messages += [(name, float("nan")) for name in gps.messages]

    pt_signals = None
    if CP.carFingerprint == CAR.FORD_ESCAPE_MK4_5:
      # Decode the fields used by CarState on these high-rate frames. CANParser
      # retains its checksum and counter fields and existing freshness checks.
      pt_signals = {
        "BrakeSysFeatures": ("Veh_V_ActlBrk", "VehVActlBrk_D_Qf"),
        "Yaw_Data_FD1": ("VehYaw_W_Actl", "VehYawWActl_D_Qf"),
        "DesiredTorqBrk": ("VehStop_D_Stat", "PrkBrkStatus", "AbsActv_B_Actl"),
        "EngVehicleSpThrottle": ("ApedPos_Pc_ActlArb",),
        "EPAS_INFO": ("SteeringColumnTorque", "EPAS_Failure"),
        "EngBrakeData": ("BpedDrvAppl_D_Actl", "Veh_V_DsplyCcSet", "CcStat_D_Actl", "AccStopMde_D_Rq"),
      }

    return {
      Bus.pt: CANParser(dbc_name, pt_messages, CanBus(CP).main, signals=pt_signals),
      Bus.cam: CANParser(dbc_name, cam_messages, CanBus(CP).camera),
    }
