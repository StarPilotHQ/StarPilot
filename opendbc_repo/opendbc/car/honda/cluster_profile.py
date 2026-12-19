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
  CAR.ACURA_INTEGRA: (_RADARLESS,),
  CAR.HONDA_HRV_3G: (_ALT_BRAKE,),
  CAR.ACURA_ADX: (_ALT_BRAKE,),
}
_INTEGRA_CAMERAS = (b'8S102-3S5-AA10\x00\x00', b'8S102-3S5-A020\x00\x00')
_AUTOMATIC = (structs.CarParams.TransmissionType.automatic, structs.CarParams.TransmissionType.cvt)


def cluster_word(cp):
  return ALT_BRAKE_CLUSTER_WORD if cp.flags == _ALT_BRAKE else CLUSTER_WORD


def _cluster_identity(cp):
  if cp.carFingerprint == CAR.ACURA_INTEGRA:
    return cp.fingerprintSource in (structs.CarParams.FingerprintSource.fixed, structs.CarParams.FingerprintSource.fw) and (
      cp.transmissionType == structs.CarParams.TransmissionType.cvt and any(
        fw.brand == 'honda' and fw.ecu == structs.CarParams.Ecu.fwdRadar and fw.address == 0x18DAB0F1 and
        fw.subAddress == 0 and not fw.logging and fw.fwVersion in _INTEGRA_CAMERAS for fw in cp.carFw
      )
    )
  return cp.fingerprintSource == structs.CarParams.FingerprintSource.fw


def cluster_supported(cp):
  return (cp is not None and cp.brand == 'honda' and cp.flags in _CLUSTER_PROFILES.get(cp.carFingerprint, ()) and
          cp.transmissionType in _AUTOMATIC and
          not cp.fuzzyFingerprint and _cluster_identity(cp) and
          cp.openpilotLongitudinalControl and not cp.pcmCruise and not (cp.notCar or cp.passive or cp.dashcamOnly) and
          len(cp.safetyConfigs) == 1 and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.hondaBosch and
          cp.safetyConfigs[0].safetyParam in (cluster_word(cp) & 15, cluster_word(cp)))
