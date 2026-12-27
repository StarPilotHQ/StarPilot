"""Tesla pre-AP: the cruise-stalk distance dial selects the driving personality.

Dial positions 1-2 = Aggressive, 3-5 = Standard, 6-7 = Relaxed; selfdrived applies it, so the planner and the UI follow
that personality like any other source. card publishes the debounced position in starpilotCarState.preapFollowDial
(pedal mode only); 0 means the car is not reporting it.
"""
from openpilot.cereal import log

_Personality = log.LongitudinalPersonality
_AGGRESSIVE, _STANDARD, _RELAXED = int(_Personality.aggressive), int(_Personality.standard), int(_Personality.relaxed)
DIAL_PERSONALITY = {1: _AGGRESSIVE, 2: _AGGRESSIVE, 3: _STANDARD, 4: _STANDARD, 5: _STANDARD, 6: _RELAXED, 7: _RELAXED}


def dial_personality(position) -> int | None:
  return DIAL_PERSONALITY.get(int(position))


def capable(cp) -> bool:
  try:
    from opendbc.car.tesla.preap.pedal_profile import qualified
    return bool(cp.brand == 'tesla' and cp.openpilotLongitudinalControl and qualified(cp))
  except (AttributeError, ImportError, TypeError, ValueError):
    return False
