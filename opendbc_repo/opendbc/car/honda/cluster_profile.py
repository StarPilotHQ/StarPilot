from opendbc.car import structs
from opendbc.car.honda.values import CAR, HondaFlags

CLUSTER_KEY = 'HondaCivicCluster'
CLUSTER_WORD = 8192 | 10
ALT_BRAKE_CLUSTER_WORD = 8192 | 11
CLUSTER_ADDRESSES = (0x6CD5554, 0x6CD5557, 0xF31AA54)

_RADARLESS = int(HondaFlags.BOSCH | HondaFlags.BOSCH_RADARLESS)
_HYBRID = _RADARLESS | int(HondaFlags.HYBRID)
_ALT_BRAKE = _RADARLESS | int(HondaFlags.BOSCH_ALT_BRAKE)
_CLUSTER_PROFILES = {
  CAR.HONDA_CIVIC_2022: (_RADARLESS, _HYBRID),
  CAR.HONDA_PRELUDE_6G: (_HYBRID,),
  CAR.HONDA_HRV_3G: (_ALT_BRAKE,),
  CAR.ACURA_ADX: (_ALT_BRAKE,),
}
_AUTOMATIC = (structs.CarParams.TransmissionType.automatic, structs.CarParams.TransmissionType.cvt)


def cluster_word(cp):
  return ALT_BRAKE_CLUSTER_WORD if cp.flags == _ALT_BRAKE else CLUSTER_WORD


def cluster_supported(cp):
  return (cp is not None and cp.brand == 'honda' and cp.flags in _CLUSTER_PROFILES.get(cp.carFingerprint, ()) and
          cp.transmissionType in _AUTOMATIC and
          cp.fingerprintSource == structs.CarParams.FingerprintSource.fw and not cp.fuzzyFingerprint and
          cp.openpilotLongitudinalControl and not cp.pcmCruise and not (cp.notCar or cp.passive or cp.dashcamOnly) and
          len(cp.safetyConfigs) == 1 and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.hondaBosch and
          cp.safetyConfigs[0].safetyParam in (cluster_word(cp) & 15, cluster_word(cp)))
