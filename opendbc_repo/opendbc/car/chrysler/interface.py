#!/usr/bin/env python3
from opendbc.car import get_safety_config, structs
from opendbc.car.chrysler.carcontroller import CarController
from opendbc.car.chrysler.carstate import CarState
from opendbc.car.chrysler.radar_interface import RadarInterface
from opendbc.car.chrysler.values import CAR, CUSW_CARS, RAM_HD, RAM_DT, RAM_CARS, WK2_2019, ChryslerFlags, \
  ChryslerSafetyFlags
from opendbc.car.chrysler.wk2 import PROFILE_BY_FP, body_dimensions
from opendbc.car.interfaces import CarInterfaceBase

# Stock radar track addresses used by RadarInterface (bus 1). Presence means the
# OEM forward radar ECU is talking — not that Pacifica fusion DBC scales/FCW are safe
# for this platform (see issue 26842). Used to gate the WK2-2019 alpha-long radar opt-in.
_CHRYSLER_RADAR_ADDRS = frozenset(range(0x2a2, 0x2b4 + 2, 2)) | frozenset(range(0x2c2, 0x2d4 + 2, 2))


class CarInterface(CarInterfaceBase):
  CarState = CarState
  CarController = CarController
  RadarInterface = RadarInterface

  DRIVABLE_GEARS = (structs.CarState.GearShifter.low,)

  @staticmethod
  def get_lateral_body_dimensions(cp):
    return body_dimensions(cp)

  def update_button_enable(self, buttonEvents: list[structs.CarState.ButtonEvent]):
    # SET+, SET−, and RES all engage this Jeep. Other cars keep the shared rule.
    if self.CP.carFingerprint in WK2_2019 and self.CP.openpilotLongitudinalControl:
      button = structs.CarState.ButtonEvent.Type
      for b in buttonEvents:
        if b.type in (button.accelCruise, button.decelCruise, button.resumeCruise) and not b.pressed:
          return True
      return False
    if self.CP.pcmCruise:
      return False
    return super().update_button_enable(buttonEvents)

  @staticmethod
  def _get_params(ret: structs.CarParams, candidate, fingerprint, car_fw, alpha_long, is_release, docs) -> structs.CarParams:
    ret.brand = "chrysler"

    # TODO: Chrysler CUSW in dashcam pending comma safety validation and a fix for LKAS fault on disengage
    # The RAM HD safety profile is compiled only in ALLOW_DEBUG Panda builds.
    ret.dashcamOnly = candidate in CUSW_CARS or (candidate in RAM_HD and is_release)

    # Radar parsing is forced off for Chrysler until per-platform validation.
    # History: https://github.com/commaai/openpilot/issues/26842 — false planner FCWs
    # on Pacifica Hybrid from noisy/incorrect fusion-radar parse (adeeb disabled in #27190;
    # haraschax noted tracks look wrong: slow non-stationary ghosts + missing true lead).
    # WK2-2019 alpha long is the only exception (see below): it uses its own decoder and
    # phantom filter, never the Pacifica fusion parse. Keep OEM radar ECU up.
    ret.radarUnavailable = True
    ret.steerActuatorDelay = 0.1
    ret.steerLimitTimer = 0.4

    # safety config
    ret.safetyConfigs = [get_safety_config(structs.CarParams.SafetyModel.chrysler)]
    if candidate in RAM_HD:
      ret.safetyConfigs[0].safetyParam |= ChryslerSafetyFlags.RAM_HD.value
    elif candidate in RAM_DT:
      ret.safetyConfigs[0].safetyParam |= ChryslerSafetyFlags.RAM_DT.value
    elif candidate in CUSW_CARS:
      ret.safetyConfigs = [get_safety_config(structs.CarParams.SafetyModel.chryslerCusw)]

    CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)
    if candidate not in RAM_CARS:
      # Newer FW versions standard on the following platforms, or flashed by a dealer onto older platforms have a higher minimum steering speed.
      new_eps_platform = candidate in (CAR.CHRYSLER_PACIFICA_2019_HYBRID, CAR.CHRYSLER_PACIFICA_2020,
                                       *WK2_2019, CAR.DODGE_DURANGO)
      new_eps_firmware = any(fw.ecu == 'eps' and fw.fwVersion[:4] >= b"6841" for fw in car_fw)
      if new_eps_platform or new_eps_firmware:
        ret.flags |= ChryslerFlags.HIGHER_MIN_STEERING_SPEED.value

    # Chrysler
    if candidate in (CAR.CHRYSLER_PACIFICA_2018, CAR.CHRYSLER_PACIFICA_2018_HYBRID, CAR.CHRYSLER_PACIFICA_2019_HYBRID,
                     CAR.CHRYSLER_PACIFICA_2020, CAR.DODGE_DURANGO):
      ret.lateralTuning.init('pid')
      ret.lateralTuning.pid.kpBP, ret.lateralTuning.pid.kiBP = [[9., 20.], [9., 20.]]
      ret.lateralTuning.pid.kpV, ret.lateralTuning.pid.kiV = [[0.15, 0.30], [0.03, 0.05]]
      ret.lateralTuning.pid.kf = 0.00006

    # Jeep
    elif candidate == CAR.JEEP_CHEROKEE_5TH_GEN:
      ret.steerActuatorDelay = 0.15

    elif candidate == CAR.JEEP_GRAND_CHEROKEE or candidate in WK2_2019:
      ret.steerActuatorDelay = 0.2
      ret.flags |= ChryslerFlags.JEEP_BRAKE_HOLD_AVAILABLE.value

      ret.lateralTuning.init('pid')
      ret.lateralTuning.pid.kpBP, ret.lateralTuning.pid.kiBP = [[9., 20.], [9., 20.]]
      ret.lateralTuning.pid.kpV, ret.lateralTuning.pid.kiV = [[0.15, 0.30], [0.03, 0.05]]
      ret.lateralTuning.pid.kf = 0.00006

      # --- WK2 2019-21 only; do not apply to other Chrysler/Jeep ---
      if candidate in WK2_2019:
        # Softer high-speed P/I vs stock Jeep PID (ping-pong reports on this fingerprint).
        ret.lateralTuning.pid.kpV, ret.lateralTuning.pid.kiV = [[0.12, 0.22], [0.02, 0.035]]
        ret.flags |= ChryslerFlags.ALPHA_LONG_AVAILABLE.value
        # Curb from the fingerprint's profile (resolved once; not re-checked while driving).
        ret.mass = PROFILE_BY_FP[candidate].curb_kg
        ret.alphaLongitudinalAvailable = (not is_release) or docs
        if alpha_long and ret.alphaLongitudinalAvailable:
          ret.openpilotLongitudinalControl = True
          ret.pcmCruise = False
          ret.safetyConfigs[0].safetyParam |= ChryslerSafetyFlags.LONG_CONTROL.value
          ret.minEnableSpeed = -1.  # advertise auto-resume / SNG capability
          ret.autoResumeSng = True
          # Fusion radar on bus 1, alpha long only. wk2_radar.py decodes it and drops
          # slot-hopping/multipath phantoms (#26842); radard only uses it to refine vision
          # leads and the planner only to cap acceleration toward stopped objects. Without
          # every track address seen on bus 1 the parser never goes valid and would raise
          # radarFault, so radar stays off.
          ret.radarUnavailable = not _CHRYSLER_RADAR_ADDRS.issubset(fingerprint[1])

    # Ram
    elif candidate == CAR.RAM_1500_5TH_GEN:
      ret.steerActuatorDelay = 0.2
      ret.minEnableSpeed = 14.5
      ret.minSteerSpeed = 0.5

    elif candidate == CAR.RAM_HD_5TH_GEN:
      ret.steerActuatorDelay = 0.2

    else:
      raise ValueError(f"Unsupported car: {candidate}")

    if ret.flags & ChryslerFlags.HIGHER_MIN_STEERING_SPEED:
      # TODO: allow these cars to steer down to 13 m/s if already engaged.
      # TODO: Durango 2020 may be able to steer to zero once above 38 kph
      ret.minSteerSpeed = 17.5  # m/s 17 on the way up, 13 on the way down once engaged.

    if candidate not in CUSW_CARS and 0x4FF in fingerprint[0]:
      ret.flags |= ChryslerFlags.STEERING_SPEED_BYPASS.value
      ret.minSteerSpeed = 0.

    ret.centerToFront = ret.wheelbase * 0.44
    if (0x62cc033 if candidate in CUSW_CARS else 0x2d0) in fingerprint[0]:
      ret.flags |= ChryslerFlags.HAS_BSM.value

    return ret
