from opendbc.car import ACCEL_MAX_TAKEOFF
import numpy as np
from opendbc.car import Bus, get_safety_config, structs
from opendbc.car.carlog import carlog
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.ford.carcontroller import CarController
from opendbc.car.ford.carstate import CarState
from opendbc.car.ford.fordcan import CanBus
from opendbc.car.ford.radar_interface import RadarInterface
from opendbc.car.ford.values import CarControllerParams, DBC, Ecu, FordFlags, RADAR, FordSafetyFlags, CAR, FORD_CANFD_CARS, FORD_CLASSIC_CARS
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
    # PCM doesn't allow acceleration near cruise_speed,
    # so limit limits of pid to prevent windup
    ACCEL_MAX_VALS = [ACCEL_MAX_TAKEOFF if faster_takeoffs else CarControllerParams.ACCEL_MAX, 0.2]
    ACCEL_MAX_BP = [cruise_speed - 2., cruise_speed - .4]
    return CarControllerParams.ACCEL_MIN, np.interp(current_speed, ACCEL_MAX_BP, ACCEL_MAX_VALS)

  @staticmethod
  def _get_params(ret: structs.CarParams, candidate, fingerprint, car_fw, alpha_long, is_release, docs) -> structs.CarParams:
    ret.brand = "ford"

    ret.radarUnavailable = Bus.radar not in DBC[candidate]
    ret.steerControlType = structs.CarParams.SteerControlType.angle
    ret.steerActuatorDelay = 0.05 if ret.flags & FordFlags.LKA_STEERING else 0.22
    ret.steerLimitTimer = 1.0
    ret.steerAtStandstill = True

    ret.longitudinalTuning.kiBP = [0.]
    ret.longitudinalTuning.kiV = [0.3] if candidate == CAR.FORD_MUSTANG_MACH_E_MK1 else [0.5]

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
