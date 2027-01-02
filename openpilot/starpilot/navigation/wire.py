import re

VERSION = 2
PHONE_SOURCE_PREFIX = 'phone:'
IPHONE_SOURCE = 'iphoneGoogleMaps'
IPHONE_APPLE_SOURCE = 'iphoneAppleMaps'
IPHONE_SOURCES = (IPHONE_SOURCE, IPHONE_APPLE_SOURCE)
IPHONE_NAVIGATION = tuple(PHONE_SOURCE_PREFIX + source for source in IPHONE_SOURCES)
PHONE_CONTROL_AGE_NS = 25_000_000_000
PHONE_PASSED_SLACK_M = 50.
STEADY_JUMP_M = 150.
STEADY_MAX_GAP_NS = 2_000_000_000


class SteadyDistance:
  """A phone step's shown distance counts down and never climbs back within the same turn; a bigger jump is a reroute."""
  def __init__(self):
    self.key, self.value, self.at = None, None, 0

  def update(self, key, distance, speed, now_ns):
    if key == self.key and self.value is not None and 0 <= now_ns - self.at <= STEADY_MAX_GAP_NS:
      held = max(0., self.value - max(0., speed or 0.) * (now_ns - self.at) * 1e-9)
      if held < distance <= held + STEADY_JUMP_M:
        distance = held
    self.key, self.value, self.at = key, distance, now_ns
    return distance


BRANCH_PHRASES = ((re.compile(r'(?:keep|stay|bear)\s+(?:to\s+the\s+)?(?:left|right)\b|stay\s+on\b'), 'fork'),
                  (re.compile(r'merge\s+(?:onto|into|left|right)\b'), 'merge'))


def maneuver_kind(kind: str, *texts: str) -> str:
  """A route step that says keep left, stay on or merge onto is a fork or merge on the road, never a turn,
  whatever type the map gave it. Road names alone (Bear Creek Rd) never change a turn."""
  if kind != 'turn':
    return kind
  for text in texts:
    lowered = text.strip().lower() if isinstance(text, str) else ''
    for phrase, branch in BRANCH_PHRASES:
      if phrase.match(lowered):
        return branch
  return kind


def is_phone_navigation(state):
  return getattr(state, 'source', '').startswith(PHONE_SOURCE_PREFIX)


def is_iphone_navigation(state):
  return getattr(state, 'source', '') in IPHONE_NAVIGATION


def navigation_state(envelope):
  try:
    state = envelope.navigation
    return state if state.version == VERSION else None
  except Exception:
    return None


def navigation_envelope(value):
  return {'navigation': {**value, 'version': VERSION}}


LEGACY_SOURCE_FORMAT = 'starpilot-navigation-flat-slot0-v1'


def decode_legacy_navigation(raw, *, source_format, event_stamp_ns):
  import math
  from pathlib import Path
  if source_format != LEGACY_SOURCE_FORMAT or not isinstance(raw, bytes) or not 0 < len(raw) <= 1_048_576:
    return None
  try:
    import fastcapnp as capnp
    schema = capnp.load(str(Path(__file__).with_name('legacy_navigation.capnp')))
    with schema.LegacyNavigation.from_bytes(raw) as state:
      if (not state.sessionId or not state.revision or state.status not in
          ('disabled', 'idle', 'unavailable', 'routing', 'guiding', 'arrived', 'error') or
          not 0 < state.frameMonoTime <= event_stamp_ns <= state.frameMonoTime + 3_000_000_000 or
          len(state.route) > 4096):
        return None
      if state.controlValid and (not state.enabled or state.status != 'guiding' or
          not 0 < state.startedMonoTime <= state.locationMonoTime <= state.frameMonoTime):
        return None
      for coordinate in state.route:
        if not (math.isfinite(coordinate.latitude) and math.isfinite(coordinate.longitude) and
                -90 <= coordinate.latitude <= 90 and -180 <= coordinate.longitude <= 180):
          return None
      return state.to_dict()
  except Exception:
    return None
