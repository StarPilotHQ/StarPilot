from opendbc.car import structs
from opendbc.car.honda.values import CAR, HondaFlags

CLUSTER_KEY = 'HondaCivicCluster'
CLUSTER_WORD = 8192 | 10
CLUSTER_ADDRESSES = (0x6CD5554, 0x6CD5557, 0xF31AA54)


def cluster_supported(cp):
  return (cp is not None and cp.carFingerprint == CAR.HONDA_CIVIC_2022 and cp.brand == 'honda' and
          cp.flags == int(HondaFlags.BOSCH | HondaFlags.BOSCH_RADARLESS | HondaFlags.HYBRID) and
          cp.fingerprintSource == structs.CarParams.FingerprintSource.fw and not cp.fuzzyFingerprint and
          cp.openpilotLongitudinalControl and not cp.pcmCruise and not (cp.notCar or cp.passive or cp.dashcamOnly) and
          len(cp.safetyConfigs) == 1 and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.hondaBosch and
          cp.safetyConfigs[0].safetyParam in (10, CLUSTER_WORD))
