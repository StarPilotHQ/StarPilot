"""Tesla pre-AP: follow distance from the cruise-stalk distance dial, as in BogPilot/Tinkla.

Dial positions 1..7 map to 0.7 s .. 1.9 s in 0.2 s steps. card publishes the debounced position
in starpilotCarState.preapFollowDial (pedal mode only); 0 means the car is not reporting it.
"""
FOLLOW_MIN_S = 0.7
FOLLOW_STEP_S = 0.2
MAX_AGE_NS = 500_000_000


def follow_seconds(position: int) -> float | None:
  position = int(position)
  return FOLLOW_MIN_S + FOLLOW_STEP_S * (position - 1) if 1 <= position <= 7 else None


def capable(cp) -> bool:
  try:
    from opendbc.car.tesla.preap.pedal_profile import qualified
    return bool(cp.brand == 'tesla' and cp.openpilotLongitudinalControl and qualified(cp))
  except (AttributeError, ImportError, TypeError, ValueError):
    return False


def planner_follow(cp, sm, now_ns: int) -> float | None:
  """The dial's follow time, or None when it is not available or the reading is stale (planner then keeps its profile)."""
  if not capable(cp):
    return None
  try:
    if not (sm.alive['starpilotCarState'] and sm.valid['starpilotCarState']):
      return None
    stamp = int(sm.logMonoTime['starpilotCarState'])
    if not 0 < stamp <= now_ns or now_ns - stamp > MAX_AGE_NS:
      return None
    return follow_seconds(sm['starpilotCarState'].preapFollowDial)
  except (AttributeError, KeyError, TypeError, ValueError):
    return None
