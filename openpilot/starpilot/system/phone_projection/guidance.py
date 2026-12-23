"""Turn-by-turn the projecting phone sends its head unit (the comma), handed to StarPilot as phone guidance.

Android Auto sends the navigation status service: a status, the next step (maneuver, road, lanes) and the
distance to it. These become the same payload a companion app posts, so navigationd, the turn intents and
the car's own cluster use them unchanged, behind the existing "forward phone guidance" setting.

Wire layout is the inverse of StarPort's encoders in ``starport/nav_status.py`` (the comma playing the phone).
The newer state/position messages carry Android ``Maneuver.TYPE_*`` and lanes and are preferred; the older
turn message is used only for its road name, since its event/side numbering is not certain.
"""
from __future__ import annotations

import re
import threading
import time
import uuid
from collections.abc import Callable

from openpilot.starpilot.system.starport.wire import one, parse_fields, signed

NAV_START, NAV_STOP = 0x8001, 0x8002
NAV_STATUS, NAV_TURN, NAV_DISTANCE, NAV_STATE, NAV_POSITION = 0x8003, 0x8004, 0x8005, 0x8006, 0x8007
STATUS_ACTIVE, STATUS_INACTIVE, STATUS_REROUTING = 1, 2, 3
TYPE_ENUM = 1  # StarPort's numbering; image options are sent too, so either reading has what it needs
IMAGE_SIZE, IMAGE_DEPTH = 256, 16
MIN_INTERVAL_MS = 1000

ANDROID_AUTO_SOURCE = 'androidAuto'
KEEP_ALIVE_S = 5.
MAX_SESSIONS = 8  # per phone connection; the handoff refuses everything after 256 retired sessions

# Lane shapes, left to right in the step's lane list.
SHAPE_SIDES = {2: 'left', 3: 'right', 4: 'left', 5: 'right', 6: 'left', 7: 'right', 8: 'left', 9: 'right'}
SIDED_TYPES = ('fork', 'off ramp', 'on ramp', 'merge')


# Google Maps puts the exit before the road with two spaces ("76B  I-15 S"); a route shield has one ("589 W Sahara Ave").
DESCRIPTION_EXIT = re.compile(r'^(?:exit\s+(\d{1,4}[A-Z]?)\b|(\d{1,4}[A-Z]?)\s{2,}\S)', re.IGNORECASE)


def description_exit(description: str) -> str:
  found = DESCRIPTION_EXIT.match(description.strip()) if description else None
  return (found.group(1) or found.group(2)).upper() if found else ''


def _maneuver_table() -> dict[int, tuple[str, str]]:
  table = {1: ('continue', ''), 2: ('continue', ''), 3: ('fork', 'left'), 4: ('fork', 'right'), 11: ('turn', 'uturn'),
           12: ('turn', 'uturn'), 29: ('merge', ''), 36: ('continue', 'straight')}
  for base, modifiers in ((5, ('slightLeft', 'slightRight')), (7, ('left', 'right')), (9, ('sharpLeft', 'sharpRight'))):
    table[base], table[base + 1] = ('turn', modifiers[0]), ('turn', modifiers[1])
  for value in range(13, 21):
    table[value] = ('on ramp', 'left' if value % 2 else 'right')
  for value in range(21, 25):
    table[value] = ('off ramp', 'left' if value % 2 else 'right')
  table.update({25: ('fork', 'left'), 26: ('fork', 'right'), 27: ('merge', 'left'), 28: ('merge', 'right')})
  for value in (30, 31, 32, 33, 34, 35, 43, 44):
    table[value] = ('roundabout', '')
  for value in (39, 40, 41, 42):
    table[value] = ('arrive', '')
  return table


MANEUVERS = _maneuver_table()
PHRASES = {'turn': 'Turn', 'continue': 'Continue', 'on ramp': 'Take the ramp', 'off ramp': 'Take the exit', 'fork': 'Keep',
           'merge': 'Merge', 'roundabout': 'Enter the roundabout', 'arrive': 'Arrive at your destination'}
MODIFIER_WORDS = {'left': 'left', 'right': 'right', 'slightLeft': 'slight left', 'slightRight': 'slight right',
                  'sharpLeft': 'sharp left', 'sharpRight': 'sharp right', 'uturn': 'U-turn'}


def maneuver(value: int) -> tuple[str, str]:
  """Android Maneuver.TYPE_* -> (maneuverType, maneuverModifier) in phone guidance's vocabulary."""
  return MANEUVERS.get(int(value or 0), ('', ''))


def _messages(fields: dict, number: int) -> list[dict]:
  out = []
  for raw in fields.get(number, []):
    if isinstance(raw, bytes):
      try:
        out.append(parse_fields(raw))
      except ValueError:
        pass
  return out


def _text(fields: dict, number: int) -> str:
  value = one(fields, number)
  return value.decode(errors='replace').strip()[:500] if isinstance(value, bytes) else ''


def parse_lanes(step: dict) -> list[dict]:
  """[{'sides': {'left', ...}, 'highlighted': bool}] left to right; a lane is highlighted if any arrow is."""
  lanes = []
  for lane in _messages(step, 3)[:16]:
    directions = _messages(lane, 1)[:8]
    lanes.append({'sides': {SHAPE_SIDES[s] for d in directions if (s := one(d, 1)) in SHAPE_SIDES},
                  'highlighted': any(bool(one(d, 2)) for d in directions)})
  return lanes


def lane_side(lanes: list[dict]) -> str:
  """The side of the road the highlighted lanes sit on, when they are all on one side of the middle."""
  marked = [i for i, lane in enumerate(lanes) if lane['highlighted']]
  if not marked or len(marked) == len(lanes):
    return ''
  middle = (len(lanes) - 1) / 2
  if all(i < middle for i in marked):
    return 'left'
  if all(i > middle for i in marked):
    return 'right'
  return ''


def parse_state(data: bytes) -> dict | None:
  """NavigationState: steps[0].{maneuver.type, road.name, lanes}."""
  steps = _messages(parse_fields(data), 1)
  if not steps:
    return None
  step = steps[0]
  maneuvers, roads = _messages(step, 1), _messages(step, 2)
  kind, modifier = maneuver(one(maneuvers[0], 1, 0) if maneuvers else 0)
  lanes = parse_lanes(step)
  if kind in SIDED_TYPES and not modifier:
    modifier = lane_side(lanes)
  return {'maneuverType': kind, 'maneuverModifier': modifier, 'roadName': _text(roads[0], 1) if roads else '', 'lanes': lanes}


def parse_position(data: bytes) -> dict:
  """NavigationCurrentPosition: step_distance.{distance.meters, time}, destination_distances[0]."""
  fields = parse_fields(data)
  out = {}
  for step in _messages(fields, 1)[:1]:
    for distance in _messages(step, 1)[:1]:
      if one(distance, 1) is not None:
        out['distanceMeters'] = max(0, signed(one(distance, 1)))
  for destination in _messages(fields, 2)[:1]:
    for distance in _messages(destination, 1)[:1]:
      if one(distance, 1) is not None:
        out['remainingMeters'] = max(0, signed(one(distance, 1)))
    if one(destination, 3) is not None:
      out['remainingSeconds'] = max(0, signed(one(destination, 3)))
  return out


def instruction_text(step: dict) -> str:
  road = step.get('roadName', '')
  if road:
    return road
  phrase = PHRASES.get(step.get('maneuverType', ''), 'Continue')
  word = MODIFIER_WORDS.get(step.get('maneuverModifier', ''))
  return f'{phrase} {word}' if word and step.get('maneuverType') in ('turn', 'fork', 'merge') else phrase


class HeadUnitGuidance:
  """One phone connection's guidance, published into the phone-guidance handoff and kept alive while it lasts."""
  def __init__(self, publisher=None, source: str = ANDROID_AUTO_SOURCE, log: Callable[[str], None] = print,
               mono_clock=time.monotonic_ns, timer=threading.Timer):
    if publisher is None:
      from openpilot.starpilot.navigation.phone import PhoneNavigationPublisher
      publisher = PhoneNavigationPublisher()
    self.publisher, self.source, self.log, self.clock, self.timer = publisher, source, log, mono_clock, timer
    self.lock = threading.Lock()
    self.session: str | None = None
    self.sessions = 0
    self.sequence = 0
    self.status = 0
    self.modern = False  # the phone sends the newer state message; the old turn message is then ignored
    self.step: dict = {}
    self.position: dict = {}
    self.published: tuple[dict, int] | None = None  # (fields without ageMs, observed ns)
    self.ticking = False  # one keep-alive timer chain at a time
    self.closed = False
    self.trace = None  # GuidanceLog: what the phone sent, kept for after the drive
    self.held = False  # another live guidance producer has the handoff
    self.unmapped: set[int] = set()  # Android maneuver numbers with no phone-guidance word
    self.legacy_turn: tuple | None = None

  # ---- from the phone -------------------------------------------------------------------------------------
  def _note(self, name: str, /, **fields) -> None:
    if self.trace is not None:
      self.trace.event(name, **fields)

  def _observe(self, kind: int, data: bytes, fields: dict) -> None:
    """What the phone sent, for the drive log; never changes guidance."""
    trace = self.trace
    if trace is None:
      return
    trace.rx(kind)
    trace.proto(kind, data)
    if kind == NAV_STATUS:
      status = signed(one(fields, 1, 0) or 0)
      if status != self.status:
        self._note('status', status=status, previous=self.status)
    elif kind == NAV_STATE:
      steps = _messages(fields, 1)
      step = steps[0] if steps else {}
      maneuvers, roads = _messages(step, 1), _messages(step, 2)
      raw = one(maneuvers[0], 1, 0) if maneuvers else 0
      kind_name, modifier = maneuver(raw)
      if raw and not kind_name:
        self.unmapped.add(int(raw))
      detail = {'androidType': raw, 'maneuverType': kind_name, 'modifier': modifier, 'road': _text(roads[0], 1) if roads else '',
                'lanes': len(_messages(step, 3)), 'steps': len(steps)}
      if (kind_name, modifier, detail['road']) != tuple(self.step.get(k) for k in ('maneuverType', 'maneuverModifier', 'roadName')):
        self._note('state', **detail)
    elif kind == NAV_TURN:
      # The older turn message: field numbering for event/side is not certain, so both are kept raw.
      image = one(fields, 4)
      turn = (_text(fields, 1), one(fields, 2), one(fields, 3), one(fields, 5), one(fields, 6))
      if turn != self.legacy_turn:
        self.legacy_turn = turn
        self._note('turn', road=turn[0], f2=turn[1], f3=turn[2], number=turn[3], angle=turn[4],
                   image=len(image) if isinstance(image, bytes) else 0, modern=self.modern)
    elif kind in (NAV_DISTANCE, NAV_POSITION) and trace.distance_due():
      detail = parse_position(data) if kind == NAV_POSITION else {'distanceMeters': one(fields, 1), 'seconds': one(fields, 2)}
      self._note('distance' if kind == NAV_POSITION else 'turn_distance', **detail)

  def handle(self, kind: int, data: bytes) -> None:
    try:
      fields = parse_fields(data)
      with self.lock:
        if self.closed:
          return
        try:
          self._observe(kind, data, fields)
        except Exception as error:  # the log never costs guidance
          self.log(f"phone guidance: log failed: {type(error).__name__}: {error}")
        if kind == NAV_STATUS:
          self.status = signed(one(fields, 1, 0) or 0)
          if self.status == STATUS_INACTIVE:
            self.step, self.position = {}, {}
            self._end()
          return
        if kind == NAV_STATE:
          state = parse_state(data)
          if state is None:
            return
          self.modern = True
          if (state['maneuverType'], state['maneuverModifier'], state['roadName']) != tuple(
              self.step.get(key) for key in ('maneuverType', 'maneuverModifier', 'roadName')):
            self.position = {}  # a new step: the old distance belongs to the last one
          self.step = state
        elif kind == NAV_TURN and not self.modern:
          road = _text(fields, 1)
          if road != self.step.get('roadName'):
            self.step, self.position = {'maneuverType': '', 'maneuverModifier': '', 'roadName': road, 'lanes': []}, {}
        elif kind == NAV_POSITION:
          self.position = {**self.position, **parse_position(data)}
        elif kind == NAV_DISTANCE and not self.modern:
          if one(fields, 1) is not None:
            self.position = {**self.position, 'distanceMeters': max(0, signed(one(fields, 1)))}
        else:
          return
        if self.status != STATUS_REROUTING and self.step:
          was = self.published is not None
          self._publish()
          if (self.published is not None) != was and self.trace is not None:
            if self.published is not None:
              self.trace.published += 1
            self._note('navigation' if self.published is not None else 'navigation_refused')
    except (ValueError, TypeError) as error:
      self.log(f"phone guidance: unreadable message {kind:#x}: {error}")

  def summary(self) -> dict:
    return {'modern': self.modern, 'unmapped': sorted(self.unmapped), 'sessions': self.sessions}

  # ---- to the handoff ----------------------------------------------------------------------------------------
  def payload(self) -> dict:
    fields = {'source': self.source, 'instruction': instruction_text(self.step),
              'maneuverType': self.step.get('maneuverType', ''), 'maneuverModifier': self.step.get('maneuverModifier', '')}
    if self.step.get('roadName'):
      fields['roadName'] = self.step['roadName']
    for key, limit in (('distanceMeters', 1_000_000), ('remainingMeters', 20_000_000), ('remainingSeconds', 604_800)):
      if key in self.position:
        fields[key] = min(self.position[key], limit)
    if fields['maneuverType'] == 'arrive':
      fields.pop('distanceMeters', None)  # the step distance is the destination's; totals carry it
    return fields

  def _foreign(self, now: int) -> bool:
    from openpilot.starpilot.navigation.phone import OBSERVATION_NS, _read
    old = _read(self.publisher.path)
    # Our own source is never foreign: after the phone reconnects, the last connection's session is replaced at once.
    return bool(old is not None and old['session'] != self.session and old.get('source') != self.source and
                0 <= now - old['received'] <= OBSERVATION_NS)

  def _publish(self) -> None:
    fields = self.payload()
    if self.published is not None and self.published[0] == {**fields, 'session': self.session, 'sequence': self.sequence,
                                                             'active': True}:
      return
    now = self.clock()
    # Another guidance producer that is live keeps the handoff; ours resumes once it goes quiet.
    if self._foreign(now):
      if not self.held:
        self.held = True
        self._note('held_by_other')
      self.published = None
      return
    if self.held:
      self.held = False
      self._note('handoff_free')
    if self.session is None or self._retired():
      if self.sessions >= MAX_SESSIONS:
        return
      self.session, self.sequence, self.sessions = uuid.uuid4().hex, 0, self.sessions + 1
    self.sequence += 1
    fields = {**fields, 'session': self.session, 'sequence': self.sequence, 'active': True}
    if self._send(fields, 0):
      if self.published is None:
        self.log(f"phone guidance: {self.source} publishing")
      self.published = (fields, now)
      if not self.ticking:
        self._schedule()
    else:
      self.published = self.session = None

  def _retired(self) -> bool:
    from openpilot.starpilot.navigation.phone import _read
    old = _read(self.publisher.path)
    return old is not None and old['session'] != self.session

  def _send(self, fields: dict, age_ms: float) -> bool:
    try:
      return bool(self.publisher.publish({**fields, 'ageMs': age_ms})['accepted'])
    except (ValueError, OSError) as error:
      self.log(f"phone guidance: not published: {error}")
      return False

  def _schedule(self) -> None:
    self.ticking = True
    timer = self.timer(KEEP_ALIVE_S, self._keep_alive)
    timer.daemon = True
    timer.start()

  def _keep_alive(self) -> None:
    # Renews the receipt lease only; the observation keeps its time and still expires if the phone goes quiet.
    from openpilot.starpilot.navigation.phone import observation_limit
    with self.lock:
      self.ticking = False
      if self.closed or self.published is None:
        return
      fields, observed = self.published
      age_ms = (self.clock() - observed) / 1e6
      if age_ms * 1e6 > observation_limit(fields) or self._foreign(self.clock()) or self._retired():
        self.published = None
        return
      if not self._send(fields, age_ms):
        self.published = self.session = None
        return
      self._schedule()

  def _end(self) -> None:
    if self.published is None or self.session is None:
      self.published = None
      return
    if not self._retired():
      self.sequence += 1
      self._send({'session': self.session, 'sequence': self.sequence, 'active': False, 'source': self.source,
                  'instruction': ''}, 0)
    self.published = None

  def close(self) -> None:
    with self.lock:
      if not self.closed:
        self._end()
        self.closed = True


CARPLAY_SOURCE = 'carPlay'
ROUTE_GUIDANCE_UPDATE, ROUTE_GUIDANCE_MANEUVER_UPDATE, LANE_GUIDANCE = 0x5201, 0x5202, 0x5204
ROUTE_NONE, ROUTE_ARRIVED, ROUTE_REROUTING = 0, 2, 5


def _carplay_table() -> dict[int, tuple[str, str]]:
  """Apple's iAP2 RouteGuidanceManeuverType -> (maneuverType, maneuverModifier)."""
  table = {1: ('turn', 'left'), 2: ('turn', 'right'), 3: ('continue', 'straight'), 4: ('turn', 'uturn'), 5: ('continue', ''),
           6: ('roundabout', ''), 7: ('roundabout', ''), 8: ('off ramp', ''), 9: ('on ramp', ''), 11: ('continue', ''),
           13: ('fork', 'left'), 14: ('fork', 'right'), 18: ('turn', 'uturn'), 19: ('turn', 'uturn'), 20: ('turn', 'left'),
           21: ('turn', 'right'), 22: ('off ramp', 'left'), 23: ('off ramp', 'right'), 26: ('turn', 'uturn'),
           47: ('turn', 'sharpLeft'), 48: ('turn', 'sharpRight'), 49: ('turn', 'slightLeft'), 50: ('turn', 'slightRight'),
           51: ('fork', ''), 52: ('fork', 'left'), 53: ('fork', 'right')}
  table.update(dict.fromkeys((10, 12, 24, 25, 27), ('arrive', '')))
  table.update(dict.fromkeys(range(28, 47), ('roundabout', '')))
  return table


CARPLAY_MANEUVERS = _carplay_table()


def _iap_params(payload: bytes) -> dict[int, bytes]:
  from openpilot.starpilot.system.carplay.iap2.wire import parse_params
  out: dict[int, bytes] = {}
  for pid, value in parse_params(payload):
    out.setdefault(pid, value)
  return out


def _iap_text(value: bytes | None) -> str:
  return value.split(b'\0', 1)[0].decode(errors='replace').strip()[:500] if value else ''


def _iap_uint(value: bytes | None) -> int | None:
  return int.from_bytes(value, 'big') if value else None


def _lane_direction(angle: bytes) -> str:
  degrees = int.from_bytes(angle, 'big', signed=True)
  if len(angle) != 2 or abs(degrees) > 180:
    return ''
  return ('straight', 'slightRight', 'right', 'sharpRight', 'uturn', 'sharpLeft', 'left', 'slightLeft')[round(degrees / 45) % 8]


def _carplay_lanes(payload: bytes) -> list:
  from openpilot.starpilot.system.carplay.iap2.wire import parse_params
  lanes = {}
  for pid, group in parse_params(payload):
    if pid != 2:
      continue
    fields = _iap_params(group)
    index = _iap_uint(fields.get(0))
    if index is None:
      continue
    directions = [direction for key, value in parse_params(group) if key == 2
                  for offset in range(0, len(value), 2) if (direction := _lane_direction(value[offset:offset + 2]))]
    lanes[index] = {'active': _iap_uint(fields.get(1)) in (1, 2), 'directions': directions[:4],
                    'activeDirection': _lane_direction(fields.get(3, b''))}
  return [lanes[i] for i in sorted(lanes)] if len(lanes) <= 8 else []


class CarPlayGuidance(HeadUnitGuidance):
  """CarPlay route guidance (iAP2 0x5201 route and 0x5202 maneuver updates) as phone guidance."""
  def __init__(self, publisher=None, log: Callable[[str], None] = print, trace=None, **kwargs):
    super().__init__(publisher, source=CARPLAY_SOURCE, log=log, **kwargs)
    self.maneuvers: dict[int, dict] = {}
    self.current: int | None = None
    self.trace = trace  # GuidanceLog: what the iPhone sent, kept for after the drive
    self.route_state: int | None = None
    self.app = ''
    self.supported: bool | None = None
    self.lane_sets: dict[int, list] = {}
    self.lane_index: int | None = None
    self.show_lanes = False

  def _clear_route(self) -> None:
    self.maneuvers.clear()
    self.lane_sets.clear()
    self.current = self.lane_index = None
    self.show_lanes = False
    self.step, self.position = {}, {}
    self._end()

  def payload(self) -> dict:
    fields = super().payload()
    if exit_label := self.step.get('exitNumber'):
      fields['exitNumber'] = exit_label
      label = exit_label if exit_label.lower().startswith('exit ') else f'Exit {exit_label}'
      fields['instruction'] = ' · '.join(filter(None, (label, self.step.get('roadName'))))[:500]
    lane_index = self.step.get('laneIndex')
    if self.show_lanes and (lane_index is None or lane_index == self.lane_index or self.lane_index is None):
      lanes = self.lane_sets.get(lane_index if lane_index is not None else self.lane_index)
      if lanes:
        fields['lanes'] = lanes
    return fields

  def _note(self, name: str, **fields) -> None:
    if self.trace is not None:
      self.trace.event(name, **fields)

  def handle_frame(self, message_id: int, payload: bytes) -> None:
    try:
      params = _iap_params(payload)
      with self.lock:
        if self.closed:
          return
        if message_id == ROUTE_GUIDANCE_UPDATE:
          app = _iap_text(params[19]) if 19 in params else self.app
          if app != self.app:
            if self.app:
              self._clear_route()
            self.app, self.supported = app, None
            self._note('source_support', source=app, supported=None)
          if params.get(20) in (b'\x00', b'\x01'):
            supported = bool(params[20][0])
            if supported != self.supported:
              self.supported = supported
              self._note('source_support', source=app, supported=supported)
              if not supported:
                self._clear_route()
          if 19 in params and self.trace is not None:
            self.trace.source(app)
        if self.supported is False:
          return
        if message_id == LANE_GUIDANCE:
          index = _iap_uint(params.get(1))
          if index is None:
            return
          self.lane_sets[index] = _carplay_lanes(payload)
        elif message_id == ROUTE_GUIDANCE_MANEUVER_UPDATE:
          index, kind = _iap_uint(params.get(1)), _iap_uint(params.get(3))
          if index is None or kind is None:
            return
          maneuver_type, modifier = CARPLAY_MANEUVERS.get(kind, ('', ''))
          self.maneuvers[index] = {'maneuverType': maneuver_type, 'maneuverModifier': modifier,
                                   'roadName': _iap_text(params.get(4)),
                                   'exitNumber': _iap_text(params.get(13)) or description_exit(_iap_text(params.get(2))),
                                   'laneIndex': _iap_uint(params.get(12))}
          self._note('maneuver', index=index, appleType=kind, maneuverType=maneuver_type, modifier=modifier,
                     road=_iap_text(params.get(4)), description=_iap_text(params.get(2)), side=_iap_uint(params.get(8)))
        elif message_id == ROUTE_GUIDANCE_UPDATE:
          state = _iap_uint(params.get(1))
          if 16 in params:
            self.lane_index = _iap_uint(params[16])
          if 18 in params:
            self.show_lanes = params[18] == b'\x01'
          if state is not None and state != self.route_state:
            self.route_state = state
            self._note('route_state', state=state, currentRoad=_iap_text(params.get(3)))
          if state in (ROUTE_NONE, ROUTE_ARRIVED):
            if self.step:
              self._note('route_end', state=state)
            self._clear_route()
            return
          if state is not None:
            self.status = STATUS_REROUTING if state == ROUTE_REROUTING else STATUS_ACTIVE
          changed = False
          current = params.get(13)
          if current is not None and len(current) >= 2:
            index = int.from_bytes(current[:2], 'big')
            if index != self.current:
              if self.current is not None and 16 not in params:
                self.lane_index = None
              self.current, self.position = index, {}
              changed = True
          for pid, key, size in ((10, 'distanceMeters', 4), (7, 'remainingMeters', 4), (6, 'remainingSeconds', 8)):
            value = params.get(pid)
            if value is not None and len(value) >= size:
              self.position[key] = int.from_bytes(value[:size], 'big')
          if self.trace is not None and (changed or self.trace.distance_due()) and self.current is not None:
            if changed:
              self.trace.steps += 1
            self._note('step' if changed else 'distance', index=self.current, known=self.current in self.maneuvers,
                       **self.maneuvers.get(self.current, {}), **self.position)
        else:
          return
        step = self.maneuvers.get(self.current) if self.current is not None else None
        if step is None:
          return
        self.step = step
        if self.status != STATUS_REROUTING:
          was = self.published is not None
          self._publish()
          if (self.published is not None) != was:
            if self.published is not None and self.trace is not None:
              self.trace.published += 1
            self._note('navigation' if self.published is not None else 'navigation_refused')
    except (ValueError, TypeError, OSError) as error:
      self.log(f"phone guidance: unreadable CarPlay message {message_id:#x}: {error}")
