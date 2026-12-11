from opendbc.car import structs
from opendbc.car.subaru.sng import STOP_AND_GO
from opendbc.car.subaru.values import CAR, SubaruSafetyFlags


def closed_course_available(cp) -> bool:
  return bool(cp is not None and cp.brand == 'subaru' and cp.carFingerprint == CAR.SUBARU_CROSSTREK_2018 and
              cp.fingerprintSource == structs.CarParams.FingerprintSource.fw and not cp.fuzzyFingerprint and
              cp.pcmCruise and not cp.openpilotLongitudinalControl and not cp.passive and not cp.dashcamOnly and
              not cp.notCar and len(cp.safetyConfigs) == 1 and
              cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.subaru and
              cp.safetyConfigs[0].safetyParam in (SubaruSafetyFlags.EARLY_GLOBAL_TORQUE,
                                                  SubaruSafetyFlags.EARLY_GLOBAL_TORQUE | STOP_AND_GO))


def prepare_closed_course(cp, requested: bool):
  if requested and closed_course_available(cp):
    cp.alphaLongitudinalAvailable = True
    cp.openpilotLongitudinalControl = True
    cp.autoResumeSng = False
    cp.safetyConfigs[0].safetyParam = int(SubaruSafetyFlags.EARLY_GLOBAL_TORQUE | SubaruSafetyFlags.LONG)
  return cp
