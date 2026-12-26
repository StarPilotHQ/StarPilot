"""WK2 2019-21 Grand Cherokee fingerprints and profiles.

One profile per distinct measurable spec set (curb mass, torque ceiling, …).
Multiple fingerprints may share one profile when those numbers match.

Edit the profile file for the set you mean to change. Edit platform.py only for
geometry / alpha-long behavior that should apply to every WK2 fingerprint.
Add a new fingerprint when engine FW (or another reliable ID) uniquely selects
it; reuse an existing profile if the numbers match.
"""

from opendbc.car.chrysler.values import CAR
from opendbc.car.chrysler.wk2.platform import (  # noqa: F401
  ACCEL_MAX, ACCEL_MIN, BODY_WIDTH_M, BRAKE_ENTER, BRAKE_EXIT, LANE_CENTERING_STRENGTH,
  LANE_CHANGE_DELAY_S, LANE_WIDTH_M, LENGTH_M, LINE_MARGIN_M, LONG_STEP, MIRROR_WIDTH_M,
  STANDSTILL_DECEL, STEER_RATIO, STOCK_BRAKE_FLOOR, TORQUE_BASE_V, TORQUE_GAIN_V,
  TORQUE_MIN, TORQUE_SPEED_BP, WEAK_LINE_PROB, WHEELBASE_M, Wk2LongLimits, Wk2Profile,
  body_dimensions, ignore_standstill, initial_cruise_set_allowed, line_anchor_m,
  line_center, long_limits_from_profile, min_line_clearance_m,
)
from opendbc.car.chrysler.wk2 import eu_crd_overland_air as _eu_crd
from opendbc.car.chrysler.wk2 import us_36_gas as _us_36

FINGERPRINTS = frozenset({
  CAR.JEEP_GRAND_CHEROKEE_2019,
  CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD,
})

PROFILE_BY_FP = {
  CAR.JEEP_GRAND_CHEROKEE_2019: _us_36.PROFILE,
  CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD: _eu_crd.PROFILE,
}


def applies(cp) -> bool:
  try:
    return cp is not None and cp.carFingerprint in FINGERPRINTS
  except (AttributeError, TypeError, ValueError):
    return False


def profile_for(cp) -> Wk2Profile | None:
  if not applies(cp):
    return None
  return PROFILE_BY_FP[cp.carFingerprint]


def long_limits_for(cp) -> Wk2LongLimits | None:
  profile = profile_for(cp)
  if profile is None:
    return None
  return long_limits_from_profile(profile)
