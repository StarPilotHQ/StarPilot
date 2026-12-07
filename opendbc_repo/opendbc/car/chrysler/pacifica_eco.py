"""Optional Pacifica Hybrid stock-ACC gradual setpoint pacing (ACC_Decel cap)."""

PACIFICA_HYBRID_ECO_MIN_MPH = 2
PACIFICA_HYBRID_ECO_MAX_MPH = 7
PACIFICA_HYBRID_ECO_FLAG_SHIFT = 4
PACIFICA_HYBRID_ECO_FLAG_MASK = 0x7 << PACIFICA_HYBRID_ECO_FLAG_SHIFT


def clip_pacifica_hybrid_eco_mph(raw) -> int:
  """Return 0 (disabled) or an integer cap clamped to [2, 7] mph."""
  try:
    value = int(raw)
  except (TypeError, ValueError):
    return 0
  if value <= 0:
    return 0
  return max(PACIFICA_HYBRID_ECO_MIN_MPH, min(PACIFICA_HYBRID_ECO_MAX_MPH, value))


def pacifica_hybrid_eco_supported(cp) -> bool:
  from opendbc.car import structs
  from opendbc.car.chrysler.values import PACIFICA_HYBRID_ECO_CARS, ChryslerSafetyFlags
  if (cp is None or cp.brand != "chrysler" or cp.carFingerprint not in PACIFICA_HYBRID_ECO_CARS or
      not cp.pcmCruise or cp.openpilotLongitudinalControl or cp.passive or cp.dashcamOnly or cp.notCar or
      len(cp.safetyConfigs) != 1 or cp.safetyConfigs[0].safetyModel != structs.CarParams.SafetyModel.chrysler):
    return False
  allowed_bits = int(ChryslerSafetyFlags.AOL_PACIFICA_HYBRID_SET_GUARD | ChryslerSafetyFlags.PACIFICA_HYBRID_ECO)
  return (int(cp.safetyConfigs[0].safetyParam) & ~allowed_bits) == 0


def apply_pacifica_hybrid_eco(cp, max_future_speed_mph: int) -> None:
  from opendbc.car.chrysler.values import ChryslerSafetyFlags
  if not pacifica_hybrid_eco_supported(cp):
    return
  mph = clip_pacifica_hybrid_eco_mph(max_future_speed_mph)
  cp.flags = (int(cp.flags) & ~PACIFICA_HYBRID_ECO_FLAG_MASK) | (mph << PACIFICA_HYBRID_ECO_FLAG_SHIFT)
  if mph > 0:
    cp.safetyConfigs[0].safetyParam |= int(ChryslerSafetyFlags.PACIFICA_HYBRID_ECO)
  else:
    cp.safetyConfigs[0].safetyParam &= ~int(ChryslerSafetyFlags.PACIFICA_HYBRID_ECO)


def pacifica_hybrid_eco_mph(cp) -> int:
  from opendbc.car.chrysler.values import ChryslerSafetyFlags
  if not pacifica_hybrid_eco_supported(cp):
    return 0
  if not (int(cp.safetyConfigs[0].safetyParam) & int(ChryslerSafetyFlags.PACIFICA_HYBRID_ECO)):
    return 0
  raw = (int(cp.flags) & PACIFICA_HYBRID_ECO_FLAG_MASK) >> PACIFICA_HYBRID_ECO_FLAG_SHIFT
  return raw if PACIFICA_HYBRID_ECO_MIN_MPH <= raw <= PACIFICA_HYBRID_ECO_MAX_MPH else 0
