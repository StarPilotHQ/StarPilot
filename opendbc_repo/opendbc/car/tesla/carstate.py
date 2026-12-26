import copy
from opendbc.car.dashboard_speed_limit import Tracker as LimitTracker
from opendbc.car.tesla.speed_limit import update_dashboard_limit
from opendbc.can import CANDefine, CANParser
from opendbc.car import Bus, create_button_events, structs
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.interfaces import CarStateBase
from opendbc.car.tesla.preap.stock import PreAPStockCarState, get_stock_parsers
from opendbc.car.tesla.hw1 import HW1CarState, get_hw1_can_parsers
from opendbc.car.tesla.values import CAR, DBC, CANBUS, GEAR_MAP, STEER_THRESHOLD, STEER_DISENGAGE_THRESHOLD, TeslaFlags, TeslaSafetyFlags

# DAS_autopilotState values with stock Autosteer/FSD steering: ACTIVE_NOMINAL, ACTIVE_RESTRICTED, ACTIVE_NAV, ACTIVE_FSD and
# ABORTING (still handing back). DISABLED, UNAVAILABLE, AVAILABLE, ABORTED, FAULT and SNA don't block engaging.
AUTOPILOT_ENGAGED = (3, 4, 5, 6, 8)


class TeslaScreenCANParser(CANParser):
  def __init__(self):
    # Screen gestures are optional; their silence is not a control-bus fault.
    super().__init__('tesla_model3_vehicle', [('UI_status2', float('nan'))], CANBUS.vehicle)

  def update(self, strings, sendcan=False):
    if strings and not isinstance(strings[0], list | tuple):
      strings = [strings]
    return super().update([(stamp, [frame for frame in frames if frame[0] == 0x3DF and len(frame[1]) == 8])
                           for stamp, frames in strings], sendcan)


DASH_SPEED_MAX_OFF = 0.05  # of the true speed, plus 1 m/s: how far the dash number may be from it to be used


class CarState(CarStateBase):
  def __init__(self, CP):
    super().__init__(CP)
    if CP.carFingerprint == CAR.TESLA_MODEL_S_PREAP:
      self.preap = PreAPStockCarState(CP)
      self.engagement = self.preap.engagement
      self.preap_lateral_authorized = False
      return
    if CP.carFingerprint == CAR.TESLA_MODEL_S_HW1:
      self.hw1 = HW1CarState(CP)
      self.hands_on_level = 0
      self.das_control = {}
      return
    self.dashboard_limit = LimitTracker()
    self.cooperative_steering = (CP.carFingerprint in (CAR.TESLA_MODEL_3, CAR.TESLA_MODEL_Y) and
                                bool(CP.safetyConfigs[0].safetyParam & TeslaSafetyFlags.COOP_STEERING))
    self.can_define = CANDefine(DBC[CP.carFingerprint][Bus.party])
    self.shifter_values = self.can_define.dv["DI_systemStatus"]["DI_gear"]

    self.active_touch_points = None
    self.autopark = False
    self.autopark_prev = False
    self.cruise_enabled_prev = False
    self.cruise_state_source_ns = 0
    self.cruise_override = False

    self.hands_on_level = 0
    self.das_control = None
    self.das_acc_state = None
    self.stalkless_cancel = False
    self.stock_steering = False
    self.stock_steering_prev = False
    self.seatbelt_unlatched = True

  def update_screen_button(self, parser):
    events = []
    for count in parser.vl_all['UI_status2']['UI_activeTouchPoints']:
      count = int(count)
      if self.active_touch_points is not None:
        events.extend(create_button_events(count, self.active_touch_points, {3: structs.CarState.ButtonEvent.Type.lkas}))
      self.active_touch_points = count
    return events

  def update_autopark_state(self, autopark_state: str, cruise_enabled: bool):
    autopark_now = autopark_state in ("ACTIVE", "COMPLETE", "SELFPARK_STARTED")
    if autopark_now and not self.autopark_prev and not self.cruise_enabled_prev:
      self.autopark = True
    if not autopark_now:
      self.autopark = False
    self.autopark_prev = autopark_now
    self.cruise_enabled_prev = cruise_enabled

  def update_stock_steering_state(self, steering_now: bool, cruise_enabled_prev: bool):
    # The car's own steering coming up with cruise off, as the panda latches its pass-through (tesla_stock_lkas)
    if steering_now and not self.stock_steering_prev and not cruise_enabled_prev:
      self.stock_steering = True
    if not steering_now:
      self.stock_steering = False
    self.stock_steering_prev = steering_now

  def update(self, can_parsers) -> structs.CarState:
    if self.CP.carFingerprint == CAR.TESLA_MODEL_S_PREAP:
      ret = self.preap.update(can_parsers)
      self.hands_on_level = self.preap.hands_on_level
      self.di_cruise_state = self.preap.di_cruise_state
      return ret
    if self.CP.carFingerprint == CAR.TESLA_MODEL_S_HW1:
      ret = self.hw1.update(can_parsers)
      self.hands_on_level = self.hw1.hands_on_level
      self.das_control = self.hw1.das_control
      return ret
    cp_party = can_parsers[Bus.party]
    cp_ap_party = can_parsers[Bus.ap_party]
    ret = structs.CarState()

    # Vehicle speed
    ret.vEgoRaw = cp_party.vl["DI_speed"]["DI_vehicleSpeed"] * CV.KPH_TO_MS
    ret.vEgo, ret.aEgo = self.update_speed_kf(ret.vEgoRaw)

    # The speed the dash shows (dzid26): about 1 % over the true speed, in whole display units. The units come from
    # DI_state (as for the set speed) since DI_uiSpeedUnits' bit is in doubt (32 here, 33 in dzid26's DBC).
    display_units = self.can_define.dv["DI_state"]["DI_speedUnits"].get(int(cp_party.vl["DI_state"]["DI_speedUnits"]), None)
    ui_speed = cp_party.vl["DI_speed"]["DI_uiSpeed"]
    cluster = ui_speed * (CV.KPH_TO_MS if display_units == "KPH" else CV.MPH_TO_MS)
    # Only a number near the true speed (the dash reads about 1 % over, in whole units): a stale or glitched byte, or a
    # unit change seen on one message before the other, falls back to the true speed
    if 0 <= ui_speed < 255 and display_units in ("MPH", "KPH") and abs(cluster - ret.vEgo) <= DASH_SPEED_MAX_OFF * ret.vEgo + 1.:
      ret.vEgoCluster = cluster
    else:
      ret.vEgoCluster = ret.vEgo

    # Brake pedal
    ret.brakePressed = cp_party.vl["ESP_status"]["ESP_driverBrakeApply"] == 2

    # Steering wheel
    epas_status = cp_party.vl["EPAS3S_sysStatus"]
    self.hands_on_level = epas_status["EPAS3S_handsOnLevel"]
    ret.steeringAngleDeg = -epas_status["EPAS3S_internalSAS"]
    ret.steeringRateDeg = -cp_ap_party.vl["SCCM_steeringAngleSensor"]["SCCM_steeringAngleSpeed"]
    ret.steeringTorque = -epas_status["EPAS3S_torsionBarTorque"]

    # stock handsOnLevel uses >0.5 for 0.25s, but is too slow
    ret.steeringPressed = self.update_steering_pressed(abs(ret.steeringTorque) > STEER_THRESHOLD, 5)

    eac_status = self.can_define.dv["EPAS3S_sysStatus"]["EPAS3S_eacStatus"].get(int(epas_status["EPAS3S_eacStatus"]), None)
    ret.steerFaultPermanent = eac_status == "EAC_FAULT"
    ret.steerFaultTemporary = eac_status == "EAC_INHIBITED"

    # FSD disengages using union of handsOnLevel (slow overrides) and high angle rate faults (fast overrides, high speed)
    eac_error_code = self.can_define.dv["EPAS3S_sysStatus"]["EPAS3S_eacErrorCode"].get(int(epas_status["EPAS3S_eacErrorCode"]), None)
    ret.steeringDisengage = self.hands_on_level >= 3 or (eac_status == "EAC_INHIBITED" and
                                                         eac_error_code == "EAC_ERROR_HIGH_ANGLE_RATE_SAFETY") or (
                                                           self.cooperative_steering and abs(ret.steeringTorque) > STEER_DISENGAGE_THRESHOLD)

    # Cruise state
    cruise_state = self.can_define.dv["DI_state"]["DI_cruiseState"].get(int(cp_party.vl["DI_state"]["DI_cruiseState"]), None)
    self.cruise_state_source_ns = cp_party.ts_nanos["DI_state"]["DI_cruiseState"]
    speed_units = self.can_define.dv["DI_state"]["DI_speedUnits"].get(int(cp_party.vl["DI_state"]["DI_speedUnits"]), None)

    self.cruise_override = cruise_state == "OVERRIDE"

    pedal_bit = cp_party.vl["DI_speed"]["DI_accelPedalPressed"] == 1
    ret.gasPressed = pedal_bit
    if self.CP.openpilotLongitudinalControl:
      pedal_position = cp_party.vl["DI_systemStatus"]["DI_accelPedalPos"]
      now = cp_party.last_nonempty_nanos
      pedal_ts = cp_party.ts_nanos["DI_systemStatus"]["DI_accelPedalPos"]
      # The pressed bit can chatter at 0%. Require fresh pedal position and normal cruise before discounting it.
      pedal_fresh = 0 < pedal_ts <= now <= pedal_ts + 30_000_000
      cruise_fresh = 0 < self.cruise_state_source_ns <= now <= self.cruise_state_source_ns + 200_000_000
      released = pedal_fresh and pedal_position == 0 and cruise_fresh and cruise_state in ("ENABLED", "STANDSTILL")
      ret.gasPressed = pedal_position > 0 or (pedal_bit and not released)
    autopark_state = self.can_define.dv["DI_state"]["DI_autoparkState"].get(int(cp_party.vl["DI_state"]["DI_autoparkState"]), None)
    cruise_enabled = cruise_state in ("ENABLED", "STANDSTILL", "OVERRIDE", "PRE_FAULT", "PRE_CANCEL")
    self.update_stock_steering_state(cp_ap_party.vl["DAS_steeringControl"]["DAS_steeringControlType"] != 0, self.cruise_enabled_prev)
    self.update_autopark_state(autopark_state, cruise_enabled)

    # Match panda safety cruise engaged logic
    ret.cruiseState.enabled = cruise_enabled and not self.autopark
    if speed_units == "KPH":
      ret.cruiseState.speed = max(cp_party.vl["DI_state"]["DI_digitalSpeed"] * CV.KPH_TO_MS, 1e-3)
    elif speed_units == "MPH":
      ret.cruiseState.speed = max(cp_party.vl["DI_state"]["DI_digitalSpeed"] * CV.MPH_TO_MS, 1e-3)
    ret.cruiseState.available = cruise_state == "STANDBY" or ret.cruiseState.enabled
    ret.cruiseState.standstill = False  # This needs to be false, since we can resume from stop without sending anything special
    ret.standstill = cp_party.vl["ESP_B"]["ESP_vehicleStandstillSts"] == 1
    ret.accFaulted = cruise_state == "FAULT"

    # Gear
    ret.gearShifter = GEAR_MAP[self.can_define.dv["DI_systemStatus"]["DI_gear"].get(int(cp_party.vl["DI_systemStatus"]["DI_gear"]), "DI_GEAR_INVALID")]

    hw4_gen2 = bool(self.CP.flags & TeslaFlags.HW4_GEN2)
    if hw4_gen2:
      # 2026+ Model Y (lukasloetkolben). Never read UI_warning or DAS_status here: a message read is a message the
      # parser then requires, and this car sends neither.
      ret.doorOpen = cp_party.vl["VehicleState"]["anyDoorOpen"] == 1
      ret.leftBlindspot = cp_ap_party.vl["DAS_statusGen2"]["DAS_blindSpotRearLeft"] != 0
      ret.rightBlindspot = cp_ap_party.vl["DAS_statusGen2"]["DAS_blindSpotRearRight"] != 0
      # Blinkers and seatbelt, only available with the vehicle bus tapped
      if self.CP.flags & TeslaFlags.HW4_GEN2_VEHICLE_BUS:
        cp_vehicle = can_parsers[Bus.adas]
        ret.leftBlinker = cp_vehicle.vl["ID3F5VCFRONT_lighting"]["VCFRONT_indicatorLeftRequest"] != 0
        ret.rightBlinker = cp_vehicle.vl["ID3F5VCFRONT_lighting"]["VCFRONT_indicatorRightRequest"] != 0
        # VCFRONT_vehicleStatus is multiplexed, the restraint signals are on page 0
        if cp_vehicle.vl["VCFRONT_vehicleStatus"]["VCFRONT_vehicleStatusIndex"] == 0:
          self.seatbelt_unlatched = cp_vehicle.vl["VCFRONT_vehicleStatus"]["VCFRONT_driverBuckleStatus"] != 1
        ret.seatbeltUnlatched = self.seatbelt_unlatched
    else:
      # Doors
      ret.doorOpen = cp_party.vl["UI_warning"]["anyDoorOpen"] == 1

      # Blinkers
      ret.leftBlinker = cp_party.vl["UI_warning"]["leftBlinkerBlinking"] in (1, 2)
      ret.rightBlinker = cp_party.vl["UI_warning"]["rightBlinkerBlinking"] in (1, 2)

      # Seatbelt
      ret.seatbeltUnlatched = cp_party.vl["UI_warning"]["buckleStatus"] != 1

      # Blindspot
      ret.leftBlindspot = cp_ap_party.vl["DAS_status"]["DAS_blindSpotRearLeft"] != 0
      ret.rightBlindspot = cp_ap_party.vl["DAS_status"]["DAS_blindSpotRearRight"] != 0

    # AEB
    ret.stockAeb = cp_ap_party.vl["DAS_control"]["DAS_aebEvent"] == 1

    # LKAS
    ret.stockLkas = cp_ap_party.vl["DAS_steeringControl"]["DAS_steeringControlType"] == 2  # LANE_KEEP_ASSIST

    # Stock Autosteer must not be engaged (includes FSD). Leaving it switched on in the Tesla's settings is fine
    # (AmyJeanes, via bfayers): only an engaged state counts. DAS_status is also sent by the Model X and HW2.5 cars
    # that lack DAS_settings.
    if hw4_gen2:
      # DAS_status (0x39b) isn't sent; the gen2 replacement is not decoded for the autopilot state, so here Autosteer
      # must still be switched off in the Tesla's settings (DAS_settings, on the party bus on this car)
      ret.invalidLkasSetting = cp_party.vl["DAS_settings"]["DAS_autosteerEnabled"] != 0
    else:
      ret.invalidLkasSetting = cp_ap_party.vl["DAS_status"]["DAS_autopilotState"] in AUTOPILOT_ENGAGED
    # DAS_status is only sent at about 2.4 Hz. If the car's own steering was up before cruise, the panda passes it through
    # and blocks openpilot, so don't engage on that cruise; it is cancelled once the panda takes openpilot's messages again.
    ret.invalidLkasSetting = ret.invalidLkasSetting or (cruise_enabled and self.stock_steering)

    button_events = []
    if self.CP.flags & TeslaFlags.AOL_SCREEN_BUTTON:
      button_events += self.update_screen_button(can_parsers[Bus.adas])

    # Stalkless Model 3: the car sees the driver's cancel and its own DAS_control goes to ACC_CANCEL_GENERIC_SILENT (13),
    # which is blocked while the comma sends DAS_control, so raise it as a cancel press (Curtis Jenkins, via dzid26).
    # Only with cruise on: the DAS also sends 13 with cruise off, and a cancel press switches Always On Lateral off.
    acc_state = int(cp_ap_party.vl["DAS_control"]["DAS_accState"])
    if self.CP.flags & TeslaFlags.STALKLESS and self.das_acc_state is not None:
      cancel = acc_state == 13 and (self.stalkless_cancel or (self.das_acc_state != 13 and cruise_enabled))
      button_events += create_button_events(cancel, self.stalkless_cancel, {1: structs.CarState.ButtonEvent.Type.cancel})
      self.stalkless_cancel = cancel
    self.das_acc_state = acc_state
    if button_events:
      ret.buttonEvents = button_events

    # Buttons # ToDo: add Gap adjust button

    if self.CP.carFingerprint in (CAR.TESLA_MODEL_3, CAR.TESLA_MODEL_Y) and not hw4_gen2:
      update_dashboard_limit(self.dashboard_limit, cp_party, cp_ap_party, speed_units)

    # Messages needed by carcontroller
    self.das_control = copy.copy(cp_ap_party.vl["DAS_control"])

    return ret

  def update_button_enable(self, buttonEvents):
    if self.CP.carFingerprint == CAR.TESLA_MODEL_S_PREAP and self.CP.openpilotLongitudinalControl:
      if not self.preap.enableLongControl:
        return False
      if any(event.type == structs.CarState.ButtonEvent.Type.setCruise and not event.pressed for event in buttonEvents):
        return True
    return super().update_button_enable(buttonEvents)

  @staticmethod
  def get_can_parsers(CP):
    if CP.carFingerprint == CAR.TESLA_MODEL_S_PREAP:
      return get_stock_parsers(CP)
    if CP.carFingerprint == CAR.TESLA_MODEL_S_HW1:
      return get_hw1_can_parsers(CP)
    return {
      Bus.party: CANParser(DBC[CP.carFingerprint][Bus.party], [], CANBUS.party),
      Bus.ap_party: CANParser(DBC[CP.carFingerprint][Bus.party], [], CANBUS.autopilot_party),
      **({Bus.adas: TeslaScreenCANParser()} if CP.flags & TeslaFlags.AOL_SCREEN_BUTTON else {}),
      # the screen button is never offered on HW4 gen2, so the two never meet
      **({Bus.adas: CANParser('tesla_model3_vehicle', [], CANBUS.vehicle)}
         if CP.flags & TeslaFlags.HW4_GEN2_VEHICLE_BUS and not CP.flags & TeslaFlags.AOL_SCREEN_BUTTON else {}),
    }
