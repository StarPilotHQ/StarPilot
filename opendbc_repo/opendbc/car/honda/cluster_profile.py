from opendbc.car import structs
from opendbc.car.honda.values import CAR, HondaFlags

CLUSTER_KEY = 'HondaCivicCluster'
CLUSTER_WORD = 8192 | 10
CLUSTER_ADDRESSES = (0x6CD5554, 0x6CD5557, 0xF31AA54)

_RADARLESS = int(HondaFlags.BOSCH | HondaFlags.BOSCH_RADARLESS)
_HYBRID = _RADARLESS | int(HondaFlags.HYBRID)
_CLUSTER_PROFILES = {
  CAR.HONDA_CIVIC_2022: (_RADARLESS, _HYBRID),
  CAR.HONDA_PRELUDE_6G: (_HYBRID,),
}
_AUTOMATIC = (structs.CarParams.TransmissionType.automatic, structs.CarParams.TransmissionType.cvt)


def cluster_supported(cp):
  return (cp is not None and cp.brand == 'honda' and cp.flags in _CLUSTER_PROFILES.get(cp.carFingerprint, ()) and
          cp.transmissionType in _AUTOMATIC and
          cp.fingerprintSource == structs.CarParams.FingerprintSource.fw and not cp.fuzzyFingerprint and
          cp.openpilotLongitudinalControl and not cp.pcmCruise and not (cp.notCar or cp.passive or cp.dashcamOnly) and
          len(cp.safetyConfigs) == 1 and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.hondaBosch and
          cp.safetyConfigs[0].safetyParam in (10, CLUSTER_WORD))
