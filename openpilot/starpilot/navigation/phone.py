"""Short-lived notification guidance. Only navigationd publishes the selected source."""
import json
import math
import re
from pathlib import Path
import tempfile
import threading
import time

from openpilot.starpilot.gps.phone import _read_handoff
from openpilot.starpilot.navigation.wire import IPHONE_SOURCE, IPHONE_SOURCES, PHONE_SOURCE_PREFIX

OBSERVATION_NS = 90_000_000_000
LEASE_NS = 15_000_000_000
STEP_NS = 600_000_000_000   # an iPhone step the map confirmed lasts until its junction is passed, at most this long
UNMATCHED_STEP_NS = 300_000_000_000   # an iPhone step the map cannot place (ramps, exits) shows until the next prompt, at most this long
MAX_RETIRED_SESSIONS = 256
FIELDS = {'session', 'sequence', 'active', 'ageMs', 'instruction', 'maneuverType', 'maneuverModifier', 'distanceMeters',
          'roadName', 'exitNumber', 'destination', 'source', 'remainingMeters', 'remainingSeconds', 'untilPassed', 'ancsLink', 'lanes'}
TOTAL_LIMITS = {'remainingMeters': 20_000_000, 'remainingSeconds': 604_800}
TYPES = {'', 'turn', 'continue', 'on ramp', 'off ramp', 'fork', 'merge', 'roundabout', 'arrive'}
MODIFIERS = {'', 'left', 'right', 'straight', 'slightLeft', 'slightRight', 'sharpLeft', 'sharpRight', 'uturn'}


def observation_limit(value):
  # iPhone notification steps carry no distance, so they hold until the map sees the junction passed.
  return STEP_NS if value.get('untilPassed') is True else OBSERVATION_NS


def boot_offset_ns():
  # monotonic excludes suspend: a changed offset invalidates a pre-suspend lease.
  return time.clock_gettime_ns(getattr(time, 'CLOCK_BOOTTIME', time.CLOCK_MONOTONIC)) - time.monotonic_ns()


def handoff_path():
  shm = Path('/dev/shm')
  return (shm if shm.is_dir() else Path(tempfile.gettempdir())) / 'starpilot_phone_navigation.json'


VERDICT_NS = 15_000_000_000


LINKS_PATH = Path('/dev/shm/starpilot_ancs_links.json')


def iphone_links(now_ns, path=LINKS_PATH):
  """Tokens of the iPhones sharing notifications over Bluetooth right now."""
  try:
    lease = _read_handoff(path)
    return tuple(lease['links']) if 0 <= now_ns - lease['stamp'] <= 6_000_000_000 else ()
  except (TypeError, KeyError):
    return ()


def iphone_link_alive(phone, now_ns, path=LINKS_PATH):
  return bool(phone and phone.get('ancsLink') and phone['ancsLink'] in iphone_links(now_ns, path))


def verdict_path():
  return handoff_path().with_name('starpilot_phone_navigation_verdict.json')


def write_verdict(reason, map_status, map_reason, now_ns, path=None):
  # What navigationd made of the phone's guidance, for the phone's own status screen.
  path = path or verdict_path()
  try:
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps({'reason': reason, 'mapStatus': map_status, 'mapReason': map_reason,
                                     'at': now_ns, 'bootOffset': boot_offset_ns()}))
    temporary.replace(path)
  except OSError:
    pass


def read_verdict(now_ns, path=None):
  try:
    value = json.loads((path or verdict_path()).read_text())
    if (abs(value['bootOffset'] - boot_offset_ns()) <= 1_000_000_000 and 0 < value['at'] <= now_ns <= value['at'] + VERDICT_NS and
        all(isinstance(value[key], str) and len(value[key]) <= 64 for key in ('reason', 'mapStatus', 'mapReason'))):
      return {key: value[key] for key in ('reason', 'mapStatus', 'mapReason')}
  except (OSError, ValueError, KeyError, TypeError):
    pass
  return None


def _read(path):
  try:
    value = _read_handoff(path)
    if (isinstance(value, dict) and isinstance(value.get('session'), str) and type(value.get('sequence')) is int and
        type(value.get('active')) is bool and all(type(value.get(key)) is int for key in ('observed', 'received', 'bootOffset'))):
      retired = value.get('retiredSessions', [])
      if (not isinstance(retired, list) or len(retired) > MAX_RETIRED_SESSIONS or
          any(not isinstance(item, str) or not 1 <= len(item) <= 64 for item in retired)):
        return None
      validate_payload({key: value[key] for key in FIELDS if key in value})
      return value
    return None
  except (OSError, ValueError):
    return None


def validate_payload(payload):
  if not isinstance(payload, dict) or set(payload) - FIELDS:
    raise ValueError('Unexpected navigation fields')
  if 'ancsLink' in payload and (not isinstance(payload['ancsLink'], str) or not re.fullmatch('[0-9a-f]{32}', payload['ancsLink'])):
    raise ValueError('Invalid iPhone subscription')
  source = payload.get('source', 'googleMaps')
  if not isinstance(source, str) or re.fullmatch(r'[a-z][a-zA-Z0-9]{0,31}', source) is None:
    raise ValueError('Invalid navigation source')
  session, sequence, active = (payload.get(key) for key in ('session', 'sequence', 'active'))
  if (not isinstance(session, str) or not 1 <= len(session) <= 64 or
      type(sequence) is not int or not 0 <= sequence < 2 ** 53 or type(active) is not bool):
    raise ValueError('Invalid navigation session')
  if any(key in payload and (not isinstance(payload[key], str) or len(payload[key]) > 500) for key in ('roadName', 'exitNumber', 'destination')):
    raise ValueError('Invalid road or exit')
  lanes = payload.get('lanes', [])
  if (not isinstance(lanes, list) or len(lanes) > 8 or
      any(not isinstance(lane, dict) or set(lane) != {'active', 'directions', 'activeDirection'} or type(lane['active']) is not bool or
          not isinstance(lane['directions'], list) or len(lane['directions']) > 4 or
          any(not isinstance(d, str) or d not in MODIFIERS for d in [*lane['directions'], lane['activeDirection']]) for lane in lanes)):
    raise ValueError('Invalid navigation lanes')
  if type(payload.get('untilPassed', False)) is not bool:
    raise ValueError('Invalid navigation step')
  age = payload.get('ageMs')
  if type(age) not in (int, float) or not math.isfinite(age) or not 0 <= age <= observation_limit(payload) / 1e6:
    raise ValueError('Navigation observation expired')
  text = payload.get('instruction', '')
  kind, modifier = payload.get('maneuverType', ''), payload.get('maneuverModifier', '')
  distance = payload.get('distanceMeters')
  if (not isinstance(text, str) or len(text) > 500 or (active and not text.strip()) or
      not isinstance(kind, str) or kind not in TYPES or not isinstance(modifier, str) or modifier not in MODIFIERS or
      (distance is not None and (type(distance) not in (int, float) or not math.isfinite(distance) or not 0 <= distance <= 1_000_000))):
    raise ValueError('Invalid navigation instruction')
  for key, limit in TOTAL_LIMITS.items():
    value = payload.get(key)
    if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= limit):
      raise ValueError('Invalid navigation totals')
  return session, sequence, age


class PhoneNavigationPublisher:
  def __init__(self, path=None, mono_clock=time.monotonic_ns):
    self.path = path or handoff_path()
    self.clock = mono_clock
    self.lock = threading.Lock()

  def publish(self, payload):
    session, sequence, age = validate_payload(payload)
    with self.lock:
      now = self.clock()
      observed = now - int(age * 1e6)
      old = _read(self.path)
      retired = old.get('retiredSessions', []) if old else []
      if session in retired:
        return {'ok': True, 'accepted': False}
      if old and old.get('session') != session:
        # Never forget a retired producer; at the boot-scoped limit, keep the current session only.
        if len(retired) >= MAX_RETIRED_SESSIONS:
          return {'ok': True, 'accepted': False}
        retired = [*retired, old['session']]
      if old and old.get('session') == session:
        if sequence < old['sequence'] or (sequence == old['sequence'] and payload.get('active') != old['active']):
          return {'ok': True, 'accepted': False}
        if sequence == old['sequence']:
          # A heartbeat may update age/transport receipt, never the maneuver.
          if any(payload.get(key) != old.get(key) for key in FIELDS - {'ageMs'}):
            return {'ok': True, 'accepted': False}
          # A retry/heartbeat cannot make the original observation younger.
          observed = min(observed, old['observed'])
      value = {**payload, 'observed': observed, 'received': now, 'bootOffset': boot_offset_ns(), 'retiredSessions': retired}
      temporary = self.path.with_name(self.path.name + '.tmp')
      temporary.write_text(json.dumps(value, allow_nan=False))
      temporary.replace(self.path)
    return {'ok': True, 'accepted': True}


def read_phone_navigation(now_ns, path=None):
  value = _read(path or handoff_path())
  try:
    if (abs(value['bootOffset'] - boot_offset_ns()) <= 1_000_000_000 and value['active'] and
        0 < value['observed'] <= now_ns <= value['observed'] + observation_limit(value) and
        0 < value['received'] <= now_ns <= value['received'] + LEASE_NS):
      return value
  except (TypeError, KeyError):
    pass
  return None


HOLD_NS = 2_500_000_000


class GuidanceHold:
  """Keeps the last guidance through the short gap while the phone replaces its notification."""
  def __init__(self):
    self.value, self.until = None, 0

  def update(self, phone, now_ns):
    if phone is not None:
      self.value, self.until = phone, now_ns + HOLD_NS
    elif self.value is not None and not now_ns <= min(self.until, self.value['observed'] + observation_limit(self.value)):
      self.value = None
    return self.value


LOGGED_FIELDS = tuple(sorted(FIELDS - {'ageMs', 'destination', 'ancsLink'}))   # no destination or iPhone link identity


class GuidanceLog:
  """What the phone sent, once per update (not per heartbeat), for the drive log."""
  def __init__(self):
    self.key = None

  def update(self, phone):
    key = None if phone is None else (phone['session'], phone['sequence'], phone['active'], phone['observed'])
    if key == self.key:
      return None
    self.key = key
    if phone is None:
      return {'active': False}
    return {**{field: phone[field] for field in LOGGED_FIELDS if field in phone},
            'observed': phone['observed'], 'received': phone['received']}


def phone_navigation_status(now_ns=None, path=None):
  now_ns = time.monotonic_ns() if now_ns is None else now_ns
  value = _read(path or handoff_path())
  if value is None:
    return None
  usable = read_phone_navigation(now_ns, path) is not None
  return {'state': 'receiving' if usable else 'ended' if not value['active'] else 'expired',
          'source': value.get('source', 'googleMaps'), 'receivedAgeMs': max(0, (now_ns - value['received']) / 1e6),
          'observationAgeMs': max(0, (now_ns - value['observed']) / 1e6),
          'instruction': value.get('instruction', '') if usable else '',
          'maneuverType': value.get('maneuverType', '') if usable else '',
          'maneuverModifier': value.get('maneuverModifier', '') if usable else '',
          'distanceMeters': value.get('distanceMeters') if usable else None,
          'remainingMeters': value.get('remainingMeters') if usable else None,
          'remainingSeconds': value.get('remainingSeconds') if usable else None}


ROUTE_CONFLICT_NS = 3_000_000_000   # the phone must disagree this long before it counts as a conflict
ROUTE_CHECK_M = (60., 450.)         # judged while the route's turn is this far ahead; nearer, the last verdict stands
ROUTE_TURNS = ('left', 'right', 'sharpLeft', 'sharpRight', 'uturn')


def _side(modifier):
  lower = (modifier or '').lower()
  return 'left' if lower.endswith('left') else 'right' if lower.endswith('right') else ''


class RouteAgreement:
  """Whether the phone app's live guidance still expects the comma route's next turn. Reported only; control is unchanged."""
  def __init__(self):
    self.key, self.since, self.conflict = None, 0, False

  def judge(self, route, phone, *, driven, now_ns):
    instruction = route.get('instruction') or {}
    key = (route.get('sessionId'), route.get('revision'), instruction.get('text'), instruction.get('maneuverType'),
           instruction.get('maneuverModifier'))
    if key != self.key:
      self.key, self.since, self.conflict = key, 0, False
    verdict = self._compare(route, instruction, phone, driven, now_ns)
    if verdict == 'conflict':
      self.since = self.since or now_ns
      self.conflict = self.conflict or now_ns - self.since >= ROUTE_CONFLICT_NS
    elif verdict != 'hold':
      self.since, self.conflict = 0, False
    return 'routeConflict' if self.conflict else 'routeAgreed' if verdict == 'agree' else 'mapboxPriority'

  @staticmethod
  def _compare(route, instruction, phone, driven, now_ns):
    from openpilot.starpilot.navigation.wire import PHONE_CONTROL_AGE_NS, PHONE_PASSED_SLACK_M
    ahead, reported = instruction.get('distanceMeters'), None if phone is None else phone.get('distanceMeters')
    if (route.get('status') != 'guiding' or not route.get('controlValid') or instruction.get('maneuverType') != 'turn' or
        instruction.get('maneuverModifier') not in ROUTE_TURNS or type(ahead) not in (int, float) or not math.isfinite(ahead) or
        phone is None or not phone['active'] or reported is None or driven is None or
        not 0 < phone['observed'] <= now_ns <= phone['observed'] + PHONE_CONTROL_AGE_NS or
        driven > reported + PHONE_PASSED_SLACK_M):
      return 'unknown'
    if not ROUTE_CHECK_M[0] <= ahead <= ROUTE_CHECK_M[1]:
      return 'hold'
    reported = max(0., reported - driven)
    tolerance = max(120., ahead * .4)
    if reported > ahead + tolerance:
      return 'conflict'
    if reported < ahead - tolerance:
      return 'hold'   # the phone announces an earlier step the route does not have
    sides = _side(instruction.get('maneuverModifier')), _side(phone.get('maneuverModifier'))
    return 'conflict' if all(sides) and sides[0] != sides[1] else 'agree'


NO_ROUTE = ('disabled', 'needsKey', 'noDestination')


class IphoneReminder:
  """Asks for the "leave Google Maps" card until this drive's first phone directions; each screen times its own showing."""
  def __init__(self, links=iphone_links):
    self.links, self.received = links, 0

  def update(self, value, phone, *, now_ns, drive_id, phone_enabled, official_active):
    if drive_id and phone is not None and phone['observed'] >= drive_id:
      self.received = drive_id
    if (not drive_id or self.received == drive_id or not phone_enabled or official_active or value['status'] not in NO_ROUTE or
        not self.links(now_ns)):
      return value
    source = PHONE_SOURCE_PREFIX + IPHONE_SOURCE
    return {**value, 'sessionId': source + ':reminder', 'source': source, 'frameMonoTime': now_ns, 'startedMonoTime': drive_id,
            'observationMonoTime': now_ns, 'controlValid': False, 'phoneCardState': 'reminder'}


def select_navigation(mapbox, phone, *, now_ns, drive_id, official_active=False, phone_enabled=True,
                      diagnostics=None, local_map=None, speed=None, agreement=None, fix=None):
  def rejected(reason):
    if diagnostics is not None:
      diagnostics['reason'] = reason
    if (reason == 'passedManeuver' and drive_id > 0 and drive_id <= phone['observed'] and
        phone.get('source') in IPHONE_SOURCES and iphone_link_alive(phone, now_ns)):
      source = PHONE_SOURCE_PREFIX + phone['source']
      return {**mapbox, 'enabled': True, 'sessionId': source + ':' + phone['session'], 'revision': str(phone['sequence']),
              'source': source, 'status': 'waitingForPhone', 'frameMonoTime': now_ns, 'startedMonoTime': drive_id,
              'observationMonoTime': phone['observed'], 'controlValid': False, 'phoneCardState': 'waiting'}
    return mapbox
  # Keep ownership while Mapbox is calculating/rerouting or waiting for GPS.
  if not phone_enabled:
    return rejected('disabled')
  if official_active or mapbox['status'] not in NO_ROUTE:
    if agreement is None or official_active:
      return rejected('mapboxPriority')
    driven = None
    if phone is not None and local_map is not None:
      driven = local_map.driven_since(phone['observed'], speed=speed, now_ns=now_ns)
    return rejected(agreement.judge(mapbox, phone, driven=driven, now_ns=now_ns))
  from openpilot.starpilot.navigation.notification import notification_instruction
  instruction, reason = notification_instruction(phone, now_ns=now_ns)
  if diagnostics is not None:
    diagnostics['reason'] = reason
  if instruction is None:
    return mapbox
  from openpilot.starpilot.navigation.notification import Resolution
  resolved = local_map.resolve(phone, speed=speed, now_ns=now_ns) if local_map is not None else Resolution('mapUnavailable')
  until_passed = phone.get('untilPassed') is True
  if until_passed and resolved.reason == 'stepPassed':
    return rejected('passedManeuver')
  if until_passed and not resolved.control and now_ns > phone['observed'] + UNMATCHED_STEP_NS:
    return rejected('staleObservation')
  if diagnostics is not None:
    diagnostics['mapStatus'] = resolved.status
    diagnostics['mapReason'] = resolved.reason
    diagnostics['detail'] = (phone.get('maneuverType', ''), phone.get('maneuverModifier', ''), phone.get('distanceMeters'),
                             resolved.kind, resolved.side, round(resolved.distance))
  from openpilot.starpilot.navigation.wire import PHONE_CONTROL_AGE_NS
  # Control needs a fresh observation and a map-confirmed junction, and runs on that junction's distance and fix time.
  controlled = bool(resolved.control and drive_id > 0 and drive_id <= resolved.anchor_ns <= now_ns and
                    drive_id <= phone['observed'] <= now_ns <= phone['observed'] + (STEP_NS if until_passed else PHONE_CONTROL_AGE_NS))
  observed = phone['observed']
  exit_distance = None
  if until_passed and local_map is not None and not controlled and phone.get('maneuverType') == 'off ramp':
    exit_distance = local_map.exit_display_distance(phone.get('exitNumber'))
  if exit_distance is not None:
    instruction = {**instruction, 'distanceMeters': exit_distance}
  if controlled:
    observed = resolved.anchor_ns
    instruction = {**instruction, 'maneuverType': resolved.kind, 'maneuverModifier': resolved.side,
                   'distanceMeters': resolved.distance}
  elif local_map is not None and phone.get('distanceMeters') is not None:
    # Unconfirmed guidance still counts down between the phone's updates, and ends once the turn is well behind.
    from openpilot.starpilot.navigation.wire import PHONE_PASSED_SLACK_M
    driven = local_map.driven_since(observed, speed=speed, now_ns=now_ns)
    if driven is not None and driven > instruction['distanceMeters'] + PHONE_PASSED_SLACK_M:
      return rejected('passedManeuver')
    if driven is not None:
      instruction = {**instruction, 'distanceMeters': max(0., instruction['distanceMeters'] - driven)}
  completed = (phone.get('source') in IPHONE_SOURCES and until_passed and local_map is not None and
               local_map.street_card_complete(phone, fix))
  source = PHONE_SOURCE_PREFIX + phone.get('source', 'googleMaps')
  return {**mapbox, 'sessionId': source + ':' + phone['session'], 'revision': str(phone['sequence']),
          'enabled': True, 'status': 'guiding', 'source': source, 'frameMonoTime': now_ns,
          'startedMonoTime': drive_id, 'locationMonoTime': observed if controlled else 0, 'observationMonoTime': observed,
          'distanceKnown': controlled or exit_distance is not None or phone.get('distanceMeters') is not None,
          'totalsKnown': phone.get('remainingMeters') is not None and phone.get('remainingSeconds') is not None,
          'destinationName': '', 'route': [], 'nextManeuver': {}, 'controlValid': controlled,
          **({'phoneCardState': 'waiting' if iphone_link_alive(phone, now_ns) else 'completed'} if completed else {}), 'instruction': instruction}
