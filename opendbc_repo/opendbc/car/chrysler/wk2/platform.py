"""Shared WK2 2019-21 geometry and alpha-long behavior (not curb/torque ceilings)."""

from dataclasses import dataclass

# OEM: Stellantis EM / Jeep AT MY19. Width is mirrors folded; mirrors-on measured.
LANE_WIDTH_M = 3.1
BODY_WIDTH_M = 1.943
MIRROR_WIDTH_M = 2.154
LENGTH_M = 4.828
WHEELBASE_M = 2.915
# Existing openpilot effective ratio for this fingerprint. OEM rack is 18.69:1;
# do not swap without a lateral retune.
STEER_RATIO = 16.7
LINE_MARGIN_M = 0.15
WEAK_LINE_PROB = 0.3
LANE_CENTERING_STRENGTH = 1.0
LANE_CHANGE_DELAY_S = 0.4

# Accel and torque *feedforward* from Nov 28 stock-ACC logs on the EU CRD.
# Variant modules own the torque *ceiling* only.
ACCEL_MIN = -3.5
ACCEL_MAX = 2.0
TORQUE_MIN = -52.0
STANDSTILL_DECEL = -2.0
LONG_STEP = 1
STOCK_BRAKE_FLOOR = -1.0
BRAKE_ENTER = -0.1
BRAKE_EXIT = 0.1
TORQUE_SPEED_BP = (0., 11., 17.)
TORQUE_BASE_V = (55., 71., 124.)
TORQUE_GAIN_V = (100., 130., 165.)


@dataclass(frozen=True)
class Wk2Profile:
  name: str
  curb_kg: float
  torque_max: float


@dataclass(frozen=True)
class Wk2LongLimits:
  accel_min: float
  accel_max: float
  torque_min: float
  torque_max: float
  long_step: int
  torque_speed_bp: tuple[float, ...]
  torque_base_v: tuple[float, ...]
  torque_gain_v: tuple[float, ...]


def long_limits_from_profile(profile: Wk2Profile) -> Wk2LongLimits:
  return Wk2LongLimits(
    ACCEL_MIN, ACCEL_MAX, TORQUE_MIN, profile.torque_max, LONG_STEP,
    TORQUE_SPEED_BP, TORQUE_BASE_V, TORQUE_GAIN_V,
  )


def line_anchor_m() -> float:
  half_mirror = MIRROR_WIDTH_M / 2.0
  near = half_mirror + LINE_MARGIN_M
  far = LANE_WIDTH_M - half_mirror - LINE_MARGIN_M
  return min(max(LANE_WIDTH_M / 2.0, near), far)


def min_line_clearance_m() -> float:
  return MIRROR_WIDTH_M / 2.0 + LINE_MARGIN_M


def _fp_in_wk2(cp) -> bool:
  try:
    from opendbc.car.chrysler.wk2 import FINGERPRINTS
    return cp is not None and cp.carFingerprint in FINGERPRINTS
  except (AttributeError, TypeError, ValueError):
    return False


def line_center(cp):
  if not _fp_in_wk2(cp):
    return None
  return line_anchor_m(), min_line_clearance_m()


def body_dimensions(cp):
  if not _fp_in_wk2(cp):
    return None
  return (MIRROR_WIDTH_M, LENGTH_M)


def ignore_standstill(cp) -> bool:
  try:
    return bool(_fp_in_wk2(cp) and cp.openpilotLongitudinalControl)
  except (AttributeError, TypeError, ValueError):
    return False


def initial_cruise_set_allowed(cp) -> bool:
  return ignore_standstill(cp)
