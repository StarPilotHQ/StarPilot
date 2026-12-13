from opendbc.car import ACCEL_MAX_TAKEOFF
import numpy as np
from opendbc.car import Bus, get_safety_config, structs
from opendbc.car.carlog import carlog
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.ford.carcontroller import CarController
from opendbc.car.ford.carstate import CarState
from opendbc.car.ford.fordcan import CanBus
from opendbc.car.ford.radar_interface import RadarInterface
from opendbc.car.ford.values import CarControllerParams, DBC, Ecu, FordFlags, RADAR, FordSafetyFlags, CAR, FORD_CANFD_CARS, FORD_CLASSIC_CARS, FORD_CD6_CARS, FORD_EV_CARS
from opendbc.car.interfaces import CarInterfaceBase

TransmissionType = structs.CarParams.TransmissionType


class CarInterface(CarInterfaceBase):
  CarState = CarState
  CarController = CarController
  RadarInterface = RadarInterface

  DRIVABLE_GEARS = (structs.CarState.GearShifter.low, structs.CarState.GearShifter.manumatic)

  @staticmethod
  def get_lateral_body_dimensions(cp):
    # Official OEM exterior body dimensions (width excl. mirrors, length, height) in meters
    # for road-edge clearance bounding in Lane Centering across all 16 Ford & Lincoln platforms.
    return {
      CAR.LINCOLN_AVIATOR_MK2: (2.022, 5.062, 1.773),
      CAR.FORD_EXPLORER_MK6: (2.004, 5.049, 1.778),
      CAR.FORD_F_150_MK14: (2.029, 5.885, 1.961),
      CAR.FORD_F_150_LIGHTNING_MK1: (2.032, 5.911, 1.989),
      CAR.FORD_MUSTANG_MACH_E_MK1: (1.882, 4.714, 1.626),
      CAR.FORD_EXPEDITION_MK4: (2.029, 5.334, 1.946),
      CAR.LINCOLN_NAVIGATOR_MK4: (2.029, 5.334, 1.938),
      CAR.FORD_RANGER_MK2: (1.918, 5.350, 1.890),
      CAR.FORD_ESCAPE_MK4: (1.882, 4.585, 1.679),
      CAR.FORD_ESCAPE_MK4_5: (1.882, 4.585, 1.679),
      CAR.FORD_BRONCO_SPORT_MK1: (1.887, 4.387, 1.783),
      CAR.FORD_MAVERICK_MK1: (1.844, 5.072, 1.745),
      CAR.FORD_FOCUS_MK4: (1.825, 4.378, 1.452),
      CAR.FORD_EDGE_MK2: (1.928, 4.796, 1.735),
      CAR.FORD_MONDEO_MK5: (1.852, 4.871, 1.482),
      CAR.FORD_TRANSIT_MK5: (2.065, 5.532, 2.093),
    }.get(cp.carFingerprint)

  @staticmethod
  def get_pid_accel_limits(CP, current_speed, cruise_speed, *, faster_takeoffs=False):
    # PCM doesn't allow acceleration near cruise_speed, so limit PID to prevent windup.
    # Ford ICE automatic transmissions (e.g. 10R60/10R80) calibrate their ACC shift schedule
    # to CarControllerParams.ACCEL_MAX (2.0 m/s^2); commanding 3.5 m/s^2 triggers WOT shift-hold
    # in 1st gear to near-redline. Allow ACCEL_MAX_TAKEOFF only on single-speed Ford EVs.
    ev_takeoff = faster_takeoffs and CP.carFingerprint in FORD_EV_CARS
    max_accel = (float(np.interp(current_speed, [5., 10.], [ACCEL_MAX_TAKEOFF, CarControllerParams.ACCEL_MAX]))
                 if ev_takeoff else CarControllerParams.ACCEL_MAX)
    ACCEL_MAX_VALS = [max_accel, 0.2]
    ACCEL_MAX_BP = [cruise_speed - 2., cruise_speed - .4]
    return CarControllerParams.ACCEL_MIN, np.interp(current_speed, ACCEL_MAX_BP, ACCEL_MAX_VALS)

  @staticmethod
  def _get_params(ret: structs.CarParams, candidate, fingerprint, car_fw, alpha_long, is_release, docs) -> structs.CarParams:
    ret.brand = "ford"

    ret.radarUnavailable = Bus.radar not in DBC[candidate]
    ret.steerControlType = structs.CarParams.SteerControlType.angle
    if ret.flags & FordFlags.LKA_STEERING:
      ret.steerActuatorDelay = 0.05
    elif candidate in FORD_CD6_CARS:
      # System-ID on CD6 (Lincoln Aviator MK2 / Ford Explorer MK6, shared Nexteer T3T6 PSCM):
      # 0.40s highway / 0.46s city total delay (lagd adds +0.20s -> 0.44s)
      ret.steerActuatorDelay = 0.24
    elif candidate in (
      CAR.FORD_F_150_LIGHTNING_MK1,
      CAR.FORD_F_150_MK14,
      CAR.FORD_EXPEDITION_MK4,
      CAR.LINCOLN_NAVIGATOR_MK4,
      CAR.FORD_RANGER_MK2,
    ):
      # System-ID on CAN-FD BOF REPS (F-150 Lightning RL38-14D003-AA, Issues #8 & #12, n=2,691, R^2=0.9968):
      # 0.18-0.22s curve delay / 0.34s sub-highway straight delay (lagd adds +0.20s -> 0.28s midpoint,
      # preventing +200-240 ms early curve turn-in below lagd's 50 mph estimation threshold)
      ret.steerActuatorDelay = 0.08
    elif candidate == CAR.FORD_MUSTANG_MACH_E_MK1:
      # System-ID on Mach-E GE1 CAN-FD EPS (Issues #10 & #17, residualLagMs=-162 ms at 0.22s):
      # Measured effective delay ~0.17-0.25s (lagd adds +0.20s -> 0.30s initial baseline, eliminating
      # excessive early phase lead and over-aggressive turn-in below lagd's highway estimation speed)
      ret.steerActuatorDelay = 0.10
    else:
      ret.steerActuatorDelay = 0.22
    ret.steerLimitTimer = 1.0
    ret.steerAtStandstill = True

    ret.longitudinalTuning.kiBP = [0.]
    if candidate == CAR.FORD_MUSTANG_MACH_E_MK1:
      # Mustang Mach-E: instant electric motor torque needs gentle integral gain
      # to avoid low-speed surge and brake overshoot.
      ret.longitudinalTuning.kiV = [0.3]
    elif candidate == CAR.FORD_F_150_LIGHTNING_MK1:
      # F-150 Lightning (3,084 kg): smooth 0.42 below 22 mph to avoid low-speed surge, ramping to upstream
      # StarPilot/BluePilot 0.50 above 45 mph so set-speed raises accelerate crisply against EV coast drag (Issue #16).
      ret.longitudinalTuning.kiBP = [10., 20.]
      ret.longitudinalTuning.kiV = [0.42, 0.50]
    else:
      # All non-EV Ford/Lincoln platforms (10-speed, 8-speed, hybrid eCVT, manual):
      # keep smooth 0.35 across city/suburban speeds (0-49 mph) so braking never overshoots aTarget,
      # and gently lift to 0.48 above 50 mph for highway hill-climb speed hold without top-gear droop.
      ret.longitudinalTuning.kiBP = [22., 32.]
      ret.longitudinalTuning.kiV = [0.35, 0.48]

    if not ret.radarUnavailable and DBC[candidate][Bus.radar] == RADAR.DELPHI_MRR:
      # average of 33.3 Hz radar timestep / 4 scan modes = 60 ms
      # MRR_Header_Timestamps->CAN_DET_TIME_SINCE_MEAS reports 61.3 ms
      ret.radarDelay = 0.06

    CAN = CanBus(fingerprint=fingerprint)
    cfgs = [get_safety_config(structs.CarParams.SafetyModel.ford)]
    if CAN.main >= 4:
      cfgs.insert(0, get_safety_config(structs.CarParams.SafetyModel.noOutput))
    ret.safetyConfigs = cfgs

    new_port = bool(ret.flags & FordFlags.NEW_PORT)
    if candidate in FORD_CANFD_CARS | FORD_CLASSIC_CARS:
      # Explicit stock/OP-long selection on these families
      ret.alphaLongitudinalAvailable = True
      longitudinal_requested = bool(alpha_long)
    else:
      ret.alphaLongitudinalAvailable = True if new_port else ret.radarUnavailable
      longitudinal_requested = bool(alpha_long and ret.alphaLongitudinalAvailable) if new_port else alpha_long or not ret.radarUnavailable
    if longitudinal_requested:
      ret.safetyConfigs[-1].safetyParam |= FordSafetyFlags.LONG_CONTROL.value
      ret.openpilotLongitudinalControl = True
    if new_port:
      ret.safetyConfigs[-1].safetyParam |= FordSafetyFlags.NEW_PORT.value

    if ret.flags & FordFlags.CANFD:
      ret.safetyConfigs[-1].safetyParam |= FordSafetyFlags.CANFD.value

      # TRON (SecOC) platforms are not supported
      # LateralMotionControl2, ACCDATA are 16 bytes on these platforms
      if len(fingerprint[CAN.camera]):
        if fingerprint[CAN.camera].get(0x3d6) != 8 or fingerprint[CAN.camera].get(0x186) != 8:
          carlog.error('dashcamOnly: SecOC is unsupported')
          ret.dashcamOnly = True
    elif ret.flags & FordFlags.LKA_STEERING:
      ret.safetyConfigs[-1].safetyParam |= FordSafetyFlags.LKA_STEERING.value
    else:
      # Lock out if the car does not have needed lateral and longitudinal control APIs.
      # Note that we also check CAN for adaptive cruise, but no known signal for LCA exists
      pscm_config = next((fw for fw in car_fw if fw.ecu == Ecu.eps and b'\x22\xDE\x01' in fw.request), None)
      if pscm_config:
        if len(pscm_config.fwVersion) != 24:
          carlog.error('dashcamOnly: Invalid EPS FW version')
          ret.dashcamOnly = True
        else:
          config_tja = pscm_config.fwVersion[7]  # Traffic Jam Assist
          config_lca = pscm_config.fwVersion[8]  # Lane Centering Assist
          if config_tja != 0xFF or config_lca != 0xFF:
            carlog.error('dashcamOnly: Car lacks required lateral control APIs')
            ret.dashcamOnly = True

    # Auto Transmission: 0x732 ECU or Gear_Shift_by_Wire_FD1
    found_ecus = [fw.ecu for fw in car_fw]
    if Ecu.shiftByWire in found_ecus or 0x5A in fingerprint[CAN.main] or docs:
      ret.transmissionType = TransmissionType.automatic
    else:
      ret.transmissionType = TransmissionType.manual
      ret.minEnableSpeed = 20.0 * CV.MPH_TO_MS

    # BSM: Side_Detect_L_Stat, Side_Detect_R_Stat
    # TODO: detect bsm in car_fw?
    if 0x3A6 in fingerprint[CAN.main] and 0x3A7 in fingerprint[CAN.main]:
      ret.flags |= FordFlags.HAS_BSM.value

    # LCA can steer down to zero
    ret.minSteerSpeed = 0.

    ret.autoResumeSng = ret.minEnableSpeed == -1.
    if candidate != CAR.LINCOLN_AVIATOR_MK2:
      ret.centerToFront = ret.wheelbase * 0.44

    return ret
