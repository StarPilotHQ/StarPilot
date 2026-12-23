from opendbc.car import get_safety_config, scale_rot_inertia, scale_tire_stiffness, structs
from opendbc.car.interfaces import CarInterfaceBase
from opendbc.car.rivian.carcontroller import CarController
from opendbc.car.rivian.carstate import CarState
from opendbc.car.rivian.radar_interface import RADAR_MSG_COUNT, RADAR_START_ADDR, RadarInterface
from opendbc.car.rivian.values import CAR, ModelLine, RivianFlags, RivianSafetyFlags, WMI
from opendbc.car.vin import is_valid_vin, VIN_UNKNOWN


class CarInterface(CarInterfaceBase):
  CarState = CarState
  CarController = CarController
  RadarInterface = RadarInterface

  @classmethod
  def get_params(cls, candidate, fingerprint, car_fw, alpha_long, is_release, docs, *, vin=VIN_UNKNOWN):
    ret = super().get_params(candidate, fingerprint, car_fw, alpha_long, is_release, docs)
    if not ret.flags & RivianFlags.GEN2 and is_valid_vin(vin) and vin[:4] == WMI.RIVIAN_TRUCK + ModelLine.R1T and vin[9] in 'NPR':
      ret.wheelbase = 3.45
      ret.centerToFront = ret.wheelbase * CAR.RIVIAN_R1.config.specs.centerToFrontRatio
      ret.rotationalInertia = scale_rot_inertia(ret.mass, ret.wheelbase)
      ret.tireStiffnessFront, ret.tireStiffnessRear = scale_tire_stiffness(ret.mass, ret.wheelbase, ret.centerToFront, ret.tireStiffnessFactor)
    return ret

  @staticmethod
  def _get_params(ret: structs.CarParams, candidate, fingerprint, car_fw, alpha_long, is_release, docs) -> structs.CarParams:
    ret.brand = "rivian"

    ret.safetyConfigs = [get_safety_config(structs.CarParams.SafetyModel.rivian)]

    # GEN2 (2025+) doesn't have SCCM_WheelTouch on the bus
    if 0x321 not in fingerprint[0]:
      ret.flags |= RivianFlags.GEN2.value

    ret.steerActuatorDelay = 0.15
    ret.steerLimitTimer = 0.4
    CarInterfaceBase.configure_torque_tune(candidate, ret.lateralTuning)

    ret.steerControlType = structs.CarParams.SteerControlType.torque
    ret.radarUnavailable = not (
      not ret.flags & RivianFlags.GEN2 and 0x1310 not in fingerprint[1] and 0x131A in fingerprint[1] and
      all(fingerprint[1].get(address) == 8 for address in range(RADAR_START_ADDR, RADAR_START_ADDR + RADAR_MSG_COUNT))
    )

    # TODO is GEN2 the same?
    ret.alphaLongitudinalAvailable = docs or not (ret.flags & RivianFlags.GEN2)
    if alpha_long and ret.alphaLongitudinalAvailable:
      ret.openpilotLongitudinalControl = True
      ret.safetyConfigs[0].safetyParam |= RivianSafetyFlags.LONG_CONTROL.value

    ret.longitudinalActuatorDelay = 0.35
    ret.stopAccel = 0

    return ret
