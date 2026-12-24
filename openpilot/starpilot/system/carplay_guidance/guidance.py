"""Turns the phone's route messages into StarPilot phone guidance and keeps the publication alive while it is true."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
import time
from typing import Any, NamedTuple
import uuid

from openpilot.starpilot.navigation.phone import OBSERVATION_NS, TOTAL_LIMITS, PhoneNavigationPublisher, _read
from openpilot.starpilot.system.carplay_guidance import messages as m
from openpilot.starpilot.system.carplay_guidance.config import GUIDANCE_COMPONENT

SOURCE = 'carPlay'
NO_ROUTE, ARRIVED, REROUTING = 0, 2, 5
MAX_STORED = 128            # several times the storage we declare
MAX_TEXT = 200
MAX_DISTANCE_M = 1_000_000

DETAILS_GRACE_NS = 2_000_000_000    # a step's details normally follow its index within the same second
RENEW_GRACE_NS = 3_000_000_000      # after a reroute, time for the phone to replace the old steps
SPACING_NS = 250_000_000            # joins the burst of messages at a step change into one write
HEARTBEAT_NS = 5_000_000_000        # two may be lost inside the publisher's 15 s lease
MIN_TICK_S = .05

FOLLOW = 'Follow the route'
# Maneuver number: (maneuverType, maneuverModifier, words when there is no road or exit)
MANEUVERS = {
  0: ('', '', FOLLOW),
  1: ('turn', 'left', 'Turn left'),
  2: ('turn', 'right', 'Turn right'),
  3: ('continue', 'straight', 'Continue straight'),
  4: ('turn', 'uturn', 'Make a U-turn'),
  5: ('continue', '', 'Follow the road'),
  6: ('roundabout', '', 'Enter the roundabout'),
  7: ('roundabout', '', 'Exit the roundabout'),
  8: ('off ramp', '', 'Take the exit'),
  9: ('on ramp', '', 'Take the ramp'),
  10: ('arrive', '', 'Arrive'),
  11: ('continue', '', 'Start the route'),
  12: ('arrive', '', 'Arrive at your destination'),
  13: ('fork', 'left', 'Keep left'),
  14: ('fork', 'right', 'Keep right'),
  15: ('', '', 'Board the ferry'),
  16: ('', '', 'Leave the ferry'),
  17: ('', '', 'Change ferries'),
  18: ('turn', 'uturn', 'Start with a U-turn'),
  19: ('roundabout', 'uturn', 'Make a U-turn at the roundabout'),
  20: ('turn', 'left', 'Turn left at the end of the road'),
  21: ('turn', 'right', 'Turn right at the end of the road'),
  22: ('off ramp', 'left', 'Take the exit on the left'),
  23: ('off ramp', 'right', 'Take the exit on the right'),
  24: ('arrive', 'left', 'Your destination is on the left'),
  25: ('arrive', 'right', 'Your destination is on the right'),
  26: ('turn', 'uturn', 'Make a U-turn when possible'),
  27: ('arrive', '', 'Arrive'),
  **{27 + number: ('roundabout', '', f'At the roundabout, take exit {number}') for number in range(1, 20)},
  47: ('turn', 'sharpLeft', 'Turn sharp left'),
  48: ('turn', 'sharpRight', 'Turn sharp right'),
  49: ('turn', 'slightLeft', 'Turn slightly left'),
  50: ('turn', 'slightRight', 'Turn slightly right'),
  51: ('', '', 'Change highway'),
  52: ('fork', 'left', 'Change highway on the left'),
  53: ('fork', 'right', 'Change highway on the right'),
}
UNKNOWN = ('', '', FOLLOW)


class Maneuver(NamedTuple):
  kind: int | None
  road: str
  exit: str
  lanes: int | None


class Hold:
  """Nothing new may be shown yet; what is shown stays."""


HOLD = Hold()


def clean(value: str | None) -> str:
  return ' '.join(''.join(c if c.isprintable() else ' ' for c in value).split())[:MAX_TEXT] if value else ''


def exit_number(value: str) -> str:
  return value[4:].strip() if value.lower().startswith('exit ') else value


def lane_direction(angle: int) -> str | None:
  if not -180 <= angle <= 180:
    return None
  size = abs(angle)
  if size < 20:
    return 'straight'
  if size >= 160:
    return 'uturn'
  side = 'Right' if angle > 0 else 'Left'
  return 'slight' + side if size < 65 else side.lower() if size <= 115 else 'sharp' + side


def decode_lanes(params: m.Parameters) -> list[dict[str, Any]]:
  rows = []
  for order, group in enumerate(params.groups(2)):
    position = group.uint(0)
    good = group.uint(1) in (1, 2)
    directions = list(dict.fromkeys(word for angle in group.array(2, signed=True) or [] if (word := lane_direction(angle))))[:4]
    angle = group.int16(3)
    chosen = (lane_direction(angle) or '') if good and angle is not None else ''
    if chosen and chosen not in directions:
      directions = [*directions[:3], chosen]
    rows.append((order if position is None else position, {'active': good, 'directions': directions, 'activeDirection': chosen}))
  rows.sort(key=lambda row: row[0])
  # Dropping some lanes of a wider road would move the driver's lane in the picture, so show none.
  return [lane for _, lane in rows] if len(rows) <= 8 else []


class RouteTracker:
  """The phone's route state. Pure: messages and times in, publishable fields out."""
  def __init__(self):
    self.app = ''
    self.supported: bool | None = None
    self.state: int | None = None
    self.observed = 0
    self.clear()

  def clear(self) -> None:
    self.maneuvers: OrderedDict[int, Maneuver] = OrderedDict()
    self.lanes: OrderedDict[int, list[dict[str, Any]]] = OrderedDict()
    self.current: int | None = None
    self.current_since = 0
    self.distance: int | None = None
    self.remaining_meters: int | None = None
    self.remaining_seconds: int | None = None
    self.destination = ''
    self.lane_index: int | None = None
    self.lanes_showing = False
    self.renewing = False
    self.renew_until = 0

  def handle(self, message: m.Message, now: int) -> bool:
    """True when this message ends the route that was being guided."""
    params = message.params
    component = params.uint(0)
    if component is not None and component != GUIDANCE_COMPONENT:
      return False
    if message.id == m.ROUTE_UPDATE:
      return self._route(params, now)
    index = params.uint(1)
    if index is None:
      return False
    if self.renewing:
      # The first replacement means every step from before the reroute is out of date.
      self.renewing = False
      self.maneuvers.clear()
      self.lanes.clear()
    if message.id == m.MANEUVER_UPDATE:
      self._maneuver(index, params, now)
    elif message.id == m.LANE_UPDATE:
      _store(self.lanes, index, decode_lanes(params))
      if self.lanes_showing and index == self.lane_index:
        self.observed = now
    return False

  def _route(self, params: m.Parameters, now: int) -> bool:
    ended = False
    app, supported, state = clean(params.text(19)), params.uint(20), params.uint(1)
    if app and app != self.app:
      ended = bool(self.app)
      if ended:
        self.clear()
        self.supported = self.state = None
      self.app = app
    if supported is not None:
      self.supported = supported != 0
    if state is not None:
      if self.state == REROUTING and state != REROUTING:
        self.renew_until = now + RENEW_GRACE_NS
      elif state == REROUTING and self.state != REROUTING:
        self.renewing, self.distance = True, None
      self.state = state
    self.observed = now
    if self.state in (NO_ROUTE, ARRIVED) or self.supported is False:
      self.clear()
      return True
    indices = params.array(13)
    if indices is not None:
      current = indices[0] if indices else None
      if current != self.current:
        self.current, self.current_since, self.distance = current, now, None
    if (distance := params.uint(10)) is not None:
      self.distance = distance
    if (destination := params.text(4)) is not None:
      self.destination = clean(destination)
    if (seconds := params.uint(6)) is not None:
      self.remaining_seconds = seconds
    if (meters := params.uint(7)) is not None:
      self.remaining_meters = meters
    if (lane_index := params.uint(16)) is not None:
      self.lane_index = lane_index
    if (showing := params.uint(18)) is not None:
      self.lanes_showing = showing != 0
    return ended

  def _maneuver(self, index: int, params: m.Parameters, now: int) -> None:
    old = self.maneuvers.get(index, Maneuver(None, '', '', None))
    kind, road, exit_info, lanes = params.uint(3), params.text(4), params.text(13), params.uint(12)
    new = Maneuver(old.kind if kind is None else kind, old.road if road is None else clean(road),
                   old.exit if exit_info is None else exit_number(clean(exit_info)), old.lanes if lanes is None else lanes)
    _store(self.maneuvers, index, new)
    if index == self.current:
      self.observed = now
      if old.kind is not None and new.kind != old.kind:
        self.distance = None

  def next_change(self, now: int) -> int | None:
    """When the view changes without a message."""
    changes = []
    if self.renewing and self.state != REROUTING:
      changes.append(self.renew_until)
    if self.current is not None and self.current not in self.maneuvers:
      changes.append(self.current_since + DETAILS_GRACE_NS)
    return min((at for at in changes if at > now), default=None)

  def view(self, now: int) -> dict[str, Any] | Hold | None:
    if self.state in (NO_ROUTE, ARRIVED) or self.supported is False:
      return None
    if self.state == REROUTING or self.renewing and now < self.renew_until:
      return HOLD
    if self.current is None:
      return None
    maneuver = self.maneuvers.get(self.current)
    if maneuver is None:
      if now < self.current_since + DETAILS_GRACE_NS:
        return HOLD
      maneuver = Maneuver(None, '', '', None)
    kind, modifier, phrase = MANEUVERS.get(maneuver.kind, UNKNOWN) if maneuver.kind is not None else UNKNOWN
    named = [part for part in (maneuver.exit and 'Exit ' + maneuver.exit, maneuver.road) if part]
    instruction = ': '.join(named) or phrase
    fields: dict[str, Any] = {'instruction': instruction, 'maneuverType': kind, 'maneuverModifier': modifier}
    if self.distance is not None and self.distance <= MAX_DISTANCE_M and kind != 'arrive':
      fields['distanceMeters'] = self.distance
    if maneuver.road:
      fields['roadName'] = maneuver.road
    if maneuver.exit:
      fields['exitNumber'] = maneuver.exit
    if self.destination:
      fields['destination'] = self.destination
    for name, value in (('remainingMeters', self.remaining_meters), ('remainingSeconds', self.remaining_seconds)):
      if value is not None and value <= TOTAL_LIMITS[name]:
        fields[name] = value
    if self.lanes_showing and self.lane_index is not None and self.lane_index == maneuver.lanes and (lanes := self.lanes.get(self.lane_index)):
      fields['lanes'] = lanes
    return fields


def _store(table: OrderedDict, key: int, value: Any) -> None:
  table[key] = value
  table.move_to_end(key)
  if len(table) > MAX_STORED:
    table.popitem(last=False)


class GuidanceOutput:
  """Owns the publication: session, sequence, lease renewal, and giving way to another live source."""
  def __init__(self, publisher: PhoneNavigationPublisher | None = None):
    self.publisher = publisher or PhoneNavigationPublisher()
    self.session: str | None = None
    self.sequence = 0
    self.shown: tuple[dict[str, Any], int] | None = None    # fields and observation time
    self.sent = -SPACING_NS
    self.state = 'idle'     # idle, publishing, expired, otherSource, error

  def offer(self, fields: dict[str, Any], observed: int, now: int) -> None:
    if (fields, observed) == self.shown:
      self.renew(now)
    elif now - self.sent >= SPACING_NS:
      if now - observed > OBSERVATION_NS:
        self.shown, self.state = None, 'expired'
        return
      if not self._own(now):
        return
      self.sequence += 1
      if self._write(fields, observed, now, active=True):
        self.shown = dict(fields), observed

  def renew(self, now: int) -> None:
    if self.shown is None or now - self.sent < HEARTBEAT_NS:
      return
    fields, observed = self.shown
    if now - observed > OBSERVATION_NS:
      self.state = 'expired'
      return
    old = _read(self.publisher.path)
    if old is not None and old['session'] != self.session:
      self.shown = self.session = None
      self.state = 'otherSource'
      return
    if not self._write(fields, observed, now, active=True):
      self.shown = None

  def end(self, now: int) -> None:
    if self.session is not None and self.shown is not None:
      old = _read(self.publisher.path)
      if old is not None and old['session'] == self.session:
        self.sequence += 1
        self._write({}, now, now, active=False)
      # The next step must not wait for the spacing after an end.
      self.sent = now - SPACING_NS
    self.shown = None
    self.state = 'idle'

  def _own(self, now: int) -> bool:
    old = _read(self.publisher.path)
    if old is not None and old['session'] != self.session:
      # A source that went inactive between prompts is still guiding, and publishing would retire its session for good.
      if old.get('source') != SOURCE and 0 <= now - old['received'] <= OBSERVATION_NS:
        self.state, self.shown = 'otherSource', None
        return False
      self.session = None
    if self.session is None:
      self.session, self.sequence = uuid.uuid4().hex, 0
    return True

  def _write(self, fields: dict[str, Any], observed: int, now: int, *, active: bool) -> bool:
    self.sent = now
    age = max(0, now - observed) / 1e6
    try:
      accepted = self.publisher.publish({**fields, 'session': self.session, 'sequence': self.sequence, 'active': active,
                                         'source': SOURCE, 'ageMs': age})['accepted']
    except (ValueError, OSError):
      accepted = False
    self.state = 'publishing' if accepted else 'error'
    if not accepted:
      self.session = None
    return accepted


class GuidanceFeed:
  """One link at a time feeds the route. The tunnel takes over from Bluetooth; losing the feeding link ends the route."""
  def __init__(self, publisher: PhoneNavigationPublisher | None = None, clock: Callable[[], int] = time.monotonic_ns,
               observe: Callable[[str, Any], None] = lambda name, value: None):
    self.output = GuidanceOutput(publisher)
    self.clock, self.observe = clock, observe
    self.tracker = RouteTracker()
    self.owner: object | None = None
    self.changed = lambda: None

  def claim(self, owner: object) -> None:
    if owner is not self.owner:
      self._reset()
      self.owner = owner

  def release(self, owner: object) -> None:
    if owner is self.owner:
      self._reset()

  def _reset(self) -> None:
    self.output.end(self.clock())
    self.tracker, self.owner = RouteTracker(), None

  def handle(self, owner: object, message: m.Message) -> None:
    if owner is not self.owner:
      return
    now = self.clock()
    if message.id == m.MANEUVER_UPDATE and (kind := message.params.uint(3)) is not None:
      self.observe('maneuver', kind)
    if self.tracker.handle(message, now):
      self.output.end(now)
    if message.id == m.ROUTE_UPDATE:
      self.observe('source', (self.tracker.app, self.tracker.supported))
    self._flush(now)
    self.changed()

  def tick(self) -> float | None:
    """Publishes what is due; returns the seconds until the next call is needed."""
    if self.owner is None:
      return None
    now = self.clock()
    self._flush(now)
    output, view = self.output, self.tracker.view(now)
    due = [self.tracker.next_change(now)]
    if output.state != 'expired':
      if output.shown is not None:
        due.append(output.sent + HEARTBEAT_NS)
      if isinstance(view, dict) and (view, self.tracker.observed) != output.shown:
        due.append(output.sent + SPACING_NS if output.state == 'publishing' else now + HEARTBEAT_NS)
    times = [at for at in due if at is not None]
    return max(MIN_TICK_S, (min(times) - now) / 1e9) if times else None

  def _flush(self, now: int) -> None:
    view = self.tracker.view(now)
    if view is None:
      self.output.end(now)
    elif isinstance(view, Hold):
      self.output.renew(now)
    else:
      self.output.offer(view, self.tracker.observed, now)
