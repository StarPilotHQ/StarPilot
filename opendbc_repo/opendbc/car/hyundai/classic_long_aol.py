from opendbc.car import structs
from opendbc.car.hyundai import escc
from opendbc.car.hyundai.values import CAR, HyundaiFlags, HyundaiSafetyFlags, is_blended
from opendbc.car.hyundai.classic_scc_aol import CLASSIC_SCC_IDS, stock_word

AOL_MARKER = 0x0400
AOL_EXPERIENCE = 32
_EXCLUDED = int(HyundaiFlags.LEGACY | HyundaiFlags.UNSUPPORTED_LONGITUDINAL | HyundaiFlags.ALT_LIMITS_2 | HyundaiFlags.CAMERA_SCC | HyundaiFlags.FCEV)
_DYNAMIC_FLAGS = int(HyundaiFlags.HAS_LDA_BUTTON | HyundaiFlags.USE_FCA | HyundaiFlags.SEND_LFA)
_IDENTITY_MASK = int(
  HyundaiFlags.CANFD
  | HyundaiFlags.NON_SCC
  | HyundaiFlags.FCEV
  | HyundaiFlags.LEGACY
  | HyundaiFlags.EV
  | HyundaiFlags.HYBRID
  | HyundaiFlags.ALT_LIMITS
  | HyundaiFlags.ALT_LIMITS_2
  | HyundaiFlags.CAMERA_SCC
)
CLASSIC_LONG_IDS = frozenset(identity for identity in CLASSIC_SCC_IDS if not int(identity.config.flags) & _EXCLUDED)
REFRESH_LONG_IDS = frozenset((CAR.HYUNDAI_ELANTRA_2024, CAR.HYUNDAI_ELANTRA_HEV_2024))
REFRESH_LONG_AOL_WORDS = frozenset((0x840C, 0x840E, 0x8C0C, 0x8C0E))
LONG_AOL_WORDS = REFRESH_LONG_AOL_WORDS | frozenset(AOL_MARKER | 4 | gas | limits | lda for gas in (0, 1, 2) for limits in (0, 64) for lda in (0, 2048))

ESCC_AOL_WORDS = frozenset(word | escc.MARKER for word in LONG_AOL_WORDS - REFRESH_LONG_AOL_WORDS)
LONG_AOL_WORDS |= ESCC_AOL_WORDS


def ordinary_word(cp):
  from opendbc.car.hyundai.legacy_long_aol import CARS, ordinary_word as legacy_word
  if cp.carFingerprint in CARS:
    return legacy_word(cp)
  word = stock_word(cp) | int(HyundaiSafetyFlags.LONG)
  if cp.carFingerprint in CLASSIC_LONG_IDS and len(cp.safetyConfigs) == 1:
    word |= cp.safetyConfigs[0].safetyParam & escc.MARKER
  return word


def aol_word(cp):
  from opendbc.car.hyundai.legacy_long_aol import CARS, aol_word as legacy_word
  if cp.carFingerprint in CARS:
    return legacy_word(cp)
  return ordinary_word(cp) | AOL_MARKER | (int(HyundaiSafetyFlags.HAS_LDA_BUTTON) if int(cp.flags) & int(HyundaiFlags.HAS_LDA_BUTTON) else 0)


def qualified(cp, *, marked_only=False):
  if not cp.openpilotLongitudinalControl or cp.pcmCruise:
    return False
  from opendbc.car.hyundai.legacy_long_aol import CARS, qualified as legacy_qualified
  if cp.carFingerprint in CARS:
    return legacy_qualified(cp, marked_only=marked_only)
  if cp.brand != 'hyundai' or cp.carFingerprint not in CLASSIC_LONG_IDS | REFRESH_LONG_IDS:
    return False
  declared = int(CAR[cp.carFingerprint].config.flags)
  allowed = declared | _DYNAMIC_FLAGS
  if (
    int(cp.flags) & _IDENTITY_MASK != declared & _IDENTITY_MASK
    or int(cp.flags) & ~allowed
    or is_blended(cp)
    or cp.passive
    or cp.notCar
    or cp.dashcamOnly
    or cp.steerControlType != structs.CarParams.SteerControlType.torque
    or not cp.alphaLongitudinalAvailable
    or cp.alternativeExperience not in (0, AOL_EXPERIENCE)
    or len(cp.safetyConfigs) != 1
  ):
    return False
  safety = cp.safetyConfigs[0]
  accepted = (aol_word(cp),) if marked_only else (ordinary_word(cp), aol_word(cp))
  return safety.safetyModel == structs.CarParams.SafetyModel.hyundai and int(safety.safetyParam) in accepted


def native_accepts(cp, model, param):
  return (
    qualified(cp, marked_only=True)
    and cp.alternativeExperience == AOL_EXPERIENCE
    and model == int(cp.safetyConfigs[0].safetyModel.raw)
    and param == aol_word(cp)
  )


def independent_buttons_qualified(cp, *, marked_only=True):
  return bool(cp.carFingerprint in CLASSIC_LONG_IDS | REFRESH_LONG_IDS and qualified(cp, marked_only=marked_only) and
              cp.alternativeExperience in ((AOL_EXPERIENCE,) if marked_only else (0, AOL_EXPERIENCE)) and
              (aol_word(cp) & ~escc.MARKER) in REFRESH_LONG_AOL_WORDS | {0xC04, 0xC05, 0xC06, 0xC44, 0xC45, 0xC46})
