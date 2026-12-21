"""Write this Jeep's Galaxy defaults once, when the fingerprint is stored.

Lane-centering strength and the lane-change delay are user settings. They are
migrated only while they still hold the generic defaults (1.5 and 1.0 s), so a
later Galaxy edit is left alone. Longitudinal mode stays on the stable default:
end-to-end experimental longitudinal plus the personality profiles. This port
only actuates that plan on DAS_3. The follow-policy pack is written once while
the saved profiles are still the generic native/eco document.
"""

from dataclasses import replace

from opendbc.car.chrysler.wk2 import LANE_CENTERING_STRENGTH, LANE_CHANGE_DELAY_S, applies
from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy, read_saved, to_value
from openpilot.starpilot.longitudinal.profile_document import (
  PERSONALITY_PROFILES_PARAM, follow_policy_pack_document, follow_policy_pack_needed,
)

_GENERIC_STRENGTH = 1.5
_GENERIC_DELAY_S = 1.0


def apply_saved_defaults(params, cp) -> None:
  if not applies(cp):
    return
  try:
    _migrate_strength(params)
    _migrate_lane_change(params)
    _migrate_follow_policy(params)
  except (OSError, TypeError, ValueError, AttributeError):
    return


def _migrate_strength(params) -> bool:
  # Typed params: FLOAT reads back as a float (None when unset) and must be written as one.
  current = params.get("LaneCenteringStrength")
  if current is not None and abs(float(current) - _GENERIC_STRENGTH) > 1e-6:
    return False
  params.put("LaneCenteringStrength", float(LANE_CENTERING_STRENGTH))
  return True


def _migrate_lane_change(params) -> bool:
  saved = read_saved(params)
  if not saved.readable or not saved.valid:
    return False
  if saved.raw is not None and saved.policy.auto_delay_s != _GENERIC_DELAY_S:
    return False
  policy = replace(saved.policy if saved.raw is not None else LaneChangePolicy(), auto_delay_s=LANE_CHANGE_DELAY_S)
  params.put("LaneChangePreferences", to_value(policy))
  return True


def _migrate_follow_policy(params) -> bool:
  raw = params.get(PERSONALITY_PROFILES_PARAM)
  if not follow_policy_pack_needed(raw):
    return False
  params.put(PERSONALITY_PROFILES_PARAM, follow_policy_pack_document())
  params.put_bool("CustomPersonalities", True)
  return True
