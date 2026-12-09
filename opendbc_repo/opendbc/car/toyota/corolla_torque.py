from opendbc.car import structs
from opendbc.car.toyota.values import CAR, CarControllerParams, ToyotaFlags
from opendbc.safety import ALTERNATIVE_EXPERIENCE

COROLLA_STEER_MAX = 1800


def supported(cp):
  return bool(cp is not None and cp.brand == 'toyota' and cp.carFingerprint == CAR.TOYOTA_COROLLA_TSS2 and
              cp.steerControlType == structs.CarParams.SteerControlType.torque and
              not (cp.dashcamOnly or cp.passive or cp.notCar or cp.secOcRequired) and
              not cp.flags & (ToyotaFlags.HYBRID | ToyotaFlags.GAS_INTERCEPTOR | ToyotaFlags.ANGLE_CONTROL | ToyotaFlags.SECOC) and
              len(cp.safetyConfigs) == 1 and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.toyota and
              cp.safetyConfigs[0].safetyParam == 73)


def configured(cp):
  return supported(cp) and bool(cp.alternativeExperience & ALTERNATIVE_EXPERIENCE.TOYOTA_COROLLA_TORQUE)


def prepare(cp):
  permission = ALTERNATIVE_EXPERIENCE.TOYOTA_COROLLA_TORQUE
  cp.alternativeExperience &= ~permission
  if supported(cp):
    cp.alternativeExperience |= permission


def steer_max(cp):
  return COROLLA_STEER_MAX if configured(cp) else CarControllerParams.STEER_MAX


def steer_scale(cp):
  return steer_max(cp) / CarControllerParams.STEER_MAX
