"""WK2 alpha long: stock ACC owns SET. StarPilot mirrors DAS_4; SLC may only lower a ceiling."""

from opendbc.car.chrysler.values import WK2_2019

# Speedometer / wheel-speed ratio observed on this EU WK2. Invalid ratios must lower the planner target.
RATIO_MIN = 0.95
RATIO_MAX = 1.15


def selected(cp) -> bool:
  try:
    return bool(
      cp is not None
      and cp.brand == 'chrysler'
      and cp.carFingerprint in WK2_2019
      and cp.openpilotLongitudinalControl
      and not cp.pcmCruise
    )
  except (AttributeError, TypeError, ValueError):
    return False


def planner_target_mps(v_cruise_mps: float, v_ego: float, v_ego_cluster: float) -> float:
  """Convert a cluster-unit set speed into planner (wheel-speed) space.

  Stock SET is speedometer kph. The planner compares against wheel-speed vEgo, which reads ~8.7% low
  on this Jeep. An invalid or missing ratio lowers the target; it never falls back to 1.0.
  """
  if v_cruise_mps <= 0.0:
    return v_cruise_mps
  if v_ego <= 0.5 or v_ego_cluster <= 0.5:
    return v_cruise_mps / RATIO_MAX
  ratio = v_ego_cluster / v_ego
  if not (RATIO_MIN <= ratio <= RATIO_MAX):
    return v_cruise_mps / RATIO_MAX
  return v_cruise_mps * (v_ego / v_ego_cluster)
