"""Adapt forwarded phone guidance to the existing navigation instruction schema."""
import functools
import math
import re
from collections import deque
from typing import NamedTuple

ROAD_WORDS = {'n': 'north', 's': 'south', 'e': 'east', 'w': 'west', 'st': 'street', 'rd': 'road', 'blvd': 'boulevard',
              'ave': 'avenue', 'av': 'avenue', 'ln': 'lane', 'dr': 'drive', 'hwy': 'highway', 'pkwy': 'parkway', 'ct': 'court',
              'pl': 'place', 'cir': 'circle', 'ter': 'terrace', 'trl': 'trail', 'fwy': 'freeway', 'expy': 'expressway', 'sq': 'square',
              'jr': 'junior', 'sr': 'senior', 'mt': 'mount', 'ft': 'fort'}
CARDINALS = frozenset(('north', 'south', 'east', 'west'))
CONFIRMED = ('mapAligned', 'mapInferred')
VERIFIABLE = ('', 'turn', 'continue', 'off ramp', 'on ramp', 'fork')
SIDES = ('left', 'right', 'sharpLeft', 'sharpRight', 'slightLeft', 'slightRight')
JUNCTION_SPAN_M = 40.           # same-side branches this close together are one junction (divided roads)
HOLD_NS = 20_000_000_000        # a confirmed junction outlives mapd losing the road just before it
HOLD_PASSED_M = 50.
HOLD_KEEPS = ('mapUnavailable', 'mapNoNearbyJunction', 'mapUnverifiable')   # statuses that do not contradict a hold
ODOMETER_GAP_NS = 3_000_000_000
STOPPED_MPS = 0.5               # a stop at a light does not use up a hold
RAMP_LINK_M = 150.              # driven on a ramp road before it counts as the ramp, not a glance past an exit
FREEWAY = ('motorway', 'trunk')


@functools.lru_cache(maxsize=256)
def road_key(name):
  """'S Valley View Blvd' and 'South Valley View Boulevard' are the same road; 'E St' and 'W St' are not."""
  tokens = [ROAD_WORDS.get(token, token) for token in re.findall(r'[a-z0-9]+', name.lower())]
  core = tuple(token for token in tokens if token not in CARDINALS)
  return (core, frozenset(tokens) & CARDINALS) if core else (tuple(tokens), frozenset())


def same_road(name, roads):
  core, cardinals = road_key(name)
  return bool(core) and any(core == other and (not cardinals or not others or cardinals == others) for other, others in roads)


@functools.lru_cache(maxsize=64)
def instruction_roads(text):
  text = re.sub(r'^(?:at|onto|towards?)\s+', '', text.strip(), flags=re.IGNORECASE)
  return frozenset(key for part in re.split(r'\s+/\s+|\s+towards?\s+', text) if (key := road_key(part))[0])


class Resolution(NamedTuple):
  status: str
  kind: str = ''
  side: str = ''
  distance: float = 0.            # metres to the matched junction at anchor_ns
  anchor_ns: int = 0              # CLOCK_MONOTONIC time of the GPS fix that measured it
  reason: str = ''                # diagnostic detail; never grants control

  @property
  def control(self):
    return self.status in CONFIRMED


def notification_instruction(phone, *, now_ns):
  """Use available notification fields without requiring a route or vehicle fix."""
  from openpilot.starpilot.navigation.phone import LEASE_NS, observation_limit
  if phone is None:
    return None, 'noNotification'
  if not phone['active']:
    return None, 'inactiveNotification'
  if not 0 < phone['observed'] <= now_ns <= phone['observed'] + observation_limit(phone):
    return None, 'staleObservation'
  if not 0 < phone['received'] <= now_ns <= phone['received'] + LEASE_NS:
    return None, 'expiredLease'
  return {'text': phone['instruction'], 'maneuverType': phone.get('maneuverType', ''),
          'maneuverModifier': phone.get('maneuverModifier', ''),
          'distanceMeters': phone.get('distanceMeters') or 0,
          **({'lanes': phone['lanes']} if phone.get('lanes') else {}),
          'remainingDistanceMeters': phone.get('remainingMeters') or 0,
          'remainingDurationSeconds': phone.get('remainingSeconds') or 0}, 'notificationGuidance'


MATCHED = ('matched_limit_unqualified', 'matched_no_limit_unqualified')


def current_frame(frame, now_boot_ns):
  """A mapd frame computed just now from a current GPS fix, whatever road it matched: the producer is live.
  Never junction evidence by itself."""
  from openpilot.starpilot.speed_limits.map_source import COMPUTED_MAX_AGE_NS, EVENT_MAX_AGE_NS, GPS_MAX_AGE_NS
  return (frame.version == 2 and frame.source in GPS_MAX_AGE_NS and
          0 < frame.gps_mono_ns <= frame.computed_mono_ns <= frame.event_mono_ns <= now_boot_ns and
          now_boot_ns - frame.event_mono_ns <= EVENT_MAX_AGE_NS and
          now_boot_ns - frame.computed_mono_ns <= COMPUTED_MAX_AGE_NS and
          now_boot_ns - frame.gps_mono_ns <= GPS_MAX_AGE_NS[frame.source])


def navigation_frame(frame, now_boot_ns):
  """mapd's neutral output, which may carry navigation-only junctions: from a road picked on an ambiguous fix
  ('unknown'), or the mapped roads straight ahead of a car on unmapped ground ('noMatch')."""
  return (frame.status in ('unknown', 'noMatch') and not frame.event_valid and frame.way_id == 0 and
          frame.speed_mps == 0 and current_frame(frame, now_boot_ns))


class LocalMapCorroborator:
  """Optional geometry evidence from mapd's matched road; never route authority."""
  def __init__(self):
    from openpilot.starpilot.speed_limits.map_source import MapTracker
    self.tracker = MapTracker()
    self.frame = None
    self.branches = ()
    self.navigation_only = False
    self.current_roads = ()
    self.approach = False
    self.last_event_ns = 0
    self.failure_logged = False
    self.updated_boot_ns = 0
    self.fresh = False
    self.held = None
    self.step = None    # (session, sequence, junction metres, anchor ns, passed) for an iPhone step
    self.leg = None     # [session, sequence, ramp metres, last ns, last road class, left the named road, passed]
    self.display_turn = None
    self.merge_anchor_ns = None
    self.ramp_entry_ns = None
    self.current_class = ''
    self.drive = 0
    self.speed = 0.
    self.speed_ns = 0
    self.odometer = deque(maxlen=128)   # (monotonic ns, metres) at each resolve
    self.map_reason = 'noMapFrame'

  def reset(self):
    self.tracker.reset()
    self.odometer.clear()
    self.display_turn = None
    self.frame, self.branches, self.last_event_ns, self.held, self.step, self.leg = None, (), 0, None, None, None
    self.map_reason = 'noMapFrame'

  def update(self, road, *, valid, event_boot_ns, received, alive, now_boot_ns):
    from openpilot.starpilot.speed_limits.map_source import copy_frame
    self.updated_boot_ns, self.fresh = now_boot_ns, False
    try:
      frame = copy_frame(road, event_valid=valid, event_boot_ns=event_boot_ns) if received else None
      navigation_only = frame is not None and navigation_frame(frame, now_boot_ns)
      evidence = self.tracker.step(frame, received=received, now_boot_ns=now_boot_ns, transport_alive=alive,
                                   navigation_only=navigation_only)
      accepted = self.tracker.diagnostic(now_boot_ns=now_boot_ns).frame
      navigation_admitted = self.tracker.admitted_frame is frame and navigation_only
      if not alive:
        self.frame, self.branches = None, ()
        self.map_reason = 'mapTransportDead'
      elif frame is not None and frame.event_mono_ns > self.last_event_ns:
        self.last_event_ns = frame.event_mono_ns
        # mapd unsure of the road for a moment ('unknown' on a valid way) is still a live producer: a hold may ride it out.
        self.fresh = (accepted is frame or navigation_admitted or
                      (self.tracker.same_producer(frame) and current_frame(frame, now_boot_ns)))
        self.frame, self.branches = None, ()
        self.map_reason = 'mapFrameRejected:' + evidence.kind
        # A matched road (speed-limit grade), or mapd's navigation-only junctions (its 'noMatch' is the tracker's loss).
        if accepted is frame and evidence.kind in MATCHED:
          self._take(road, frame, navigation_only=False)
        elif navigation_admitted and (accepted is None or evidence.kind == 'loss'):
          self._take(road, frame, navigation_only=True)
      if self.frame is not None and not (navigation_frame(self.frame, now_boot_ns) if self.navigation_only else
                                         accepted is self.frame):
        self.frame, self.branches = None, ()
        self.map_reason = 'mapFrameExpiredOrReplaced'
    except Exception:
      # Cereal's lazy readers can raise KjException. Bad optional map evidence
      # must neither retain old confirmation nor interrupt phone/Mapbox output.
      if not self.failure_logged:
        from openpilot.common.swaglog import cloudlog
        cloudlog.exception('notification navigation: mapdOut unreadable; map corroboration off')
        self.failure_logged = True
      self.tracker.reset()
      self.frame, self.branches, self.last_event_ns, self.held = None, (), 0, None
      self.map_reason = 'mapFrameUnreadable'

  def _take(self, road, frame, *, navigation_only):
    rows = road.navigationBranches
    if len(rows) > 32:
      self.map_reason = 'tooManyBranches'
      return
    branches = []
    for row in rows:
      junction = float(row.junctionLatitude), float(row.junctionLongitude)
      distance, angle, way_id = float(row.distanceMeters), float(row.angleDegrees), int(row.wayId)
      if (not all(math.isfinite(v) for v in (*junction, distance, angle)) or
          not -90 <= junction[0] <= 90 or not -180 <= junction[1] <= 180 or
          not 0 <= distance <= 1500 or not -180 <= angle <= 180 or way_id <= 0):
        self.map_reason = 'invalidBranchGeometry'
        return
      branches.append((junction, distance, angle, str(row.highwayClass), way_id, str(row.roadName), str(row.exitNumber)))
    self.frame, self.branches, self.navigation_only = frame, tuple(branches), navigation_only
    refs = tuple(ref.strip() for ref in str(road.wayRef).split(';') if ref.strip())
    self.current_roads = tuple(name for name in (str(road.roadName), str(road.wayName), *refs) if name)
    self.current_class = '' if navigation_only else str(road.highwayClass)
    self.approach = frame.status == 'noMatch'
    self.map_reason = ('noRoadMatched' if self.approach else 'noJunctionBranches') if not branches else ''

  def status(self, phone):
    return self.resolve(phone).status

  def resolve(self, phone, *, speed=None, now_ns=None):
    """Find the junction the phone means. Phone distances are rounded and seconds old; the junction's is neither."""
    kind, side = phone.get('maneuverType', ''), phone.get('maneuverModifier', '')
    distance = phone.get('distanceMeters')
    key = (phone.get('session'), phone.get('source'), phone.get('instruction', ''), phone.get('roadName', ''), kind, side)
    now_ns = phone['observed'] if now_ns is None else now_ns
    self._drive(speed, now_ns)
    until_passed = distance is None and phone.get('untilPassed') is True
    if until_passed:
      passed_junction = self._step_passed(phone, now_ns)
      if self._leg_passed(phone, kind, now_ns) or passed_junction:
        return Resolution('mapUnverifiable', reason='stepPassed')
    driven = 0. if phone['observed'] >= now_ns else self._driven_since(phone['observed'])
    passed = False
    if distance is not None and driven is not None:
      from openpilot.starpilot.navigation.wire import PHONE_PASSED_SLACK_M
      passed = driven > distance + PHONE_PASSED_SLACK_M
      distance = max(0., distance - driven)
    result = self._match(phone, kind, side, distance)
    if until_passed and result.control and not self._step_consistent(phone, result, now_ns):
      result = Resolution('mapUnverifiable', reason='stepJunctionMoved')
    # Without the distance driven since the phone's reading, or well past it, any match may be the next junction.
    # A step without a phone distance is measured from the map alone, so the time since the phone's prompt does not matter.
    if result.control and not until_passed and (driven is None or passed):
      result = Resolution('mapUnverifiable', reason='distanceDrivenUnknown' if driven is None else 'phoneJunctionPassed')
    if result.control:
      result = result._replace(anchor_ns=now_ns - max(0, self.updated_boot_ns - self.frame.gps_mono_ns))
      self.held = key, result, now_ns
      self._note_step(phone, result, until_passed)
      return result
    if self.held is not None:
      held_key, held, since = self.held
      # A live mapd drops the road (or the junction falls behind) in the last metres of an approach it already
      # confirmed. Carry the junction forward by the distance driven while the phone still agrees with it.
      moved = 0. if held.anchor_ns >= now_ns else self._driven_since(held.anchor_ns)
      # An iPhone step has no phone distance to check against, so its junction rides out mapd stalls on the odometer.
      if ((self.fresh or until_passed) and moved is not None and
          (until_passed or driven is not None and not passed and distance is not None) and
          held_key == key and result.status in HOLD_KEEPS and 0 <= now_ns - since <= HOLD_NS):
        left = held.distance - moved
        if left >= -HOLD_PASSED_M and (until_passed or abs(left - distance) <= max(80., distance * .3)):
          if self.speed < STOPPED_MPS:
            since = min(now_ns, since + max(0, now_ns - held.anchor_ns))
          self.held = key, held._replace(distance=left, anchor_ns=now_ns), since
          carried = held._replace(distance=max(0., left), anchor_ns=now_ns)
          self._note_step(phone, self.held[1], until_passed)
          return carried
      self.held = None
    return result

  def _note_step(self, phone, result, until_passed):
    if until_passed:
      self.step = phone.get('session'), phone.get('sequence'), result.distance, result.anchor_ns, False

  def _leg_passed(self, phone, kind, now_ns):
    """True once the road itself shows the step done: a ramp driven onto the freeway or off it, or the named road reached."""
    ident = phone.get('session'), phone.get('sequence')
    if self.leg is None or self.leg[:2] != list(ident):
      self.merge_anchor_ns = None
      self.ramp_entry_ns = None
      self.leg = [*ident, 0., now_ns, '', False, False]
    leg = self.leg
    if leg[6]:
      return True
    elapsed, leg[3] = now_ns - leg[3], now_ns
    if leg[4].endswith('Link') and 0 < elapsed <= ODOMETER_GAP_NS:
      leg[2] += self.speed * elapsed * 1e-9
    road_class = self.current_class if self.frame is not None else ''
    if kind == 'merge':
      # iOS can announce a merge after mapd already places us on the destination freeway.
      roads = instruction_roads(phone.get('roadName', ''))
      if road_class in FREEWAY and any(same_road(name, roads) for name in self.current_roads):
        moved = self._driven_since(self.merge_anchor_ns) if self.merge_anchor_ns is not None else None
        if moved is None:
          self.merge_anchor_ns = now_ns
        elif moved >= RAMP_LINK_M:
          leg[6] = True
          return True
      else:
        self.merge_anchor_ns = None
    if kind == 'on ramp' and phone.get('maneuverModifier') in SIDES:
      # A sided entry instruction is done on the ramp itself. Require a witnessed transition
      # and sustained travel on a freeway link; an isolated link fix is insufficient.
      if road_class in ('motorwayLink', 'trunkLink'):
        if self.ramp_entry_ns is None and leg[4] and not leg[4].endswith('Link'):
          self.ramp_entry_ns = now_ns
        if self.ramp_entry_ns is not None:
          moved = self._driven_since(self.ramp_entry_ns)
          if moved is not None and moved >= RAMP_LINK_M:
            leg[6] = True
            return True
      else:
        self.ramp_entry_ns = None
    if road_class in ('', 'unknown'):
      return False
    leg[4] = road_class
    if road_class.endswith('Link'):
      return False
    if leg[2] >= RAMP_LINK_M and (kind == 'off ramp' or kind == 'on ramp' and road_class in FREEWAY):
      leg[6] = True
      return True
    if leg[2] < RAMP_LINK_M:
      leg[2] = 0.
    # A matched step ends at its junction instead, so turn assist runs through the turn.
    if self.step is not None and list(self.step[:2]) == leg[:2]:
      return False
    roads = instruction_roads(phone.get('roadName', ''))
    on_road = bool(roads) and any(same_road(name, roads) for name in self.current_roads)
    leg[5] = leg[5] or not on_road
    leg[6] = on_road and leg[5]
    return leg[6]

  def _step_consistent(self, phone, result, now_ns):
    # Once matched, a step stays on that junction; a jump means another junction with the same name.
    if self.step is None or self.step[:2] != (phone.get('session'), phone.get('sequence')):
      return True
    moved = 0. if self.step[3] >= now_ns else self._driven_since(self.step[3])
    if moved is None:
      return True
    expected = self.step[2] - moved
    return abs(result.distance - expected) <= max(60., abs(expected) * .3)

  def _step_passed(self, phone, now_ns):
    """True once the comma drove past the junction this step was last matched to; stays true for that step."""
    from openpilot.starpilot.navigation.wire import PHONE_PASSED_SLACK_M
    if self.step is None or self.step[:2] != (phone.get('session'), phone.get('sequence')):
      return False
    if not self.step[4]:
      moved = 0. if self.step[3] >= now_ns else self._driven_since(self.step[3])
      if moved is None or moved <= self.step[2] + PHONE_PASSED_SLACK_M:
        return False
      self.step = (*self.step[:4], True)
    return True

  def driven_since(self, stamp_ns, *, speed, now_ns):
    self._drive(speed, now_ns)
    return 0. if stamp_ns >= now_ns else self._driven_since(stamp_ns)

  def _drive(self, speed, now_ns):
    known = speed is not None and math.isfinite(speed)
    then, metres = self.odometer[-1] if self.odometer else (now_ns, 0.)
    if known:
      self.speed_ns = now_ns
    if not 0 <= now_ns - then <= ODOMETER_GAP_NS or not 0 <= now_ns - self.speed_ns <= ODOMETER_GAP_NS:
      self.odometer.clear()
      then, metres = now_ns, 0.
    if not known and not self.odometer:
      return
    # A missed speed reading coasts on the last one for up to ODOMETER_GAP_NS, then the odometer restarts.
    self.speed = max(0., speed) if known else self.speed
    self.odometer.append((now_ns, metres + self.speed * (now_ns - then) * 1e-9))

  def _driven_since(self, stamp_ns):
    """Metres driven since a moment, from the speed seen at each call; a stop at a light counts as none.
    None when the odometer does not reach back that far."""
    if not self.odometer:
      return None
    now_ns, total = self.odometer[-1]
    after_ns, after = now_ns, total
    for at_ns, metres in reversed(self.odometer):
      if at_ns <= stamp_ns:
        span = after_ns - at_ns
        return total - (metres + (after - metres) * (stamp_ns - at_ns) / span if span > 0 else metres)
      after_ns, after = at_ns, metres
    # Shortly before the odometer started (its first call): assume the speed then was the speed now.
    if after_ns - stamp_ns > ODOMETER_GAP_NS:
      return None
    return total - after + self.speed * (after_ns - stamp_ns) * 1e-9

  def _match(self, phone, kind, side, distance):
    if not self.branches:
      return Resolution('mapUnavailable', reason=self.map_reason)
    if distance is None and phone.get('untilPassed') is True and kind in VERIFIABLE:
      return self._match_named(phone, kind, side)
    # Stored local tiles do not retain roundabout exit identity or merge topology.
    if distance is None or kind not in VERIFIABLE:
      return Resolution('mapUnverifiable', reason='phoneDistanceUnknown' if distance is None else 'unsupportedManeuver')
    roads = instruction_roads(phone.get('roadName') or ('' if kind else phone.get('instruction', '')))
    if not kind and not roads:
      return Resolution('mapUnverifiable', reason='phoneRoadUnknown')
    tolerance = max(60., min(200., distance * .3))
    nearby = [row for row in self.branches if abs(row[1] - distance) <= tolerance]
    if not nearby:
      return Resolution('mapNoNearbyJunction', reason='junctionDistanceMismatch')
    reason = ''
    if self.approach:
      # Both ways of each crossing are offered: the name (never a "toward" road) confirms the junction, the phone its side.
      text = re.split(r'\btowards?\b', phone.get('roadName') or phone.get('instruction', ''), flags=re.IGNORECASE)[0].strip()
      if kind != 'turn' or side not in SIDES or not text:
        return Resolution('mapUnverifiable', reason='approachNeedsNamedSidedTurn')
      roads = instruction_roads(text)
      fits = [row for row in nearby if same_road(row[5], roads) and self._direction(kind, side, row)]
      if not fits:
        return Resolution('mapUnverifiable', reason='noNamedApproachRoad')
      status, reason = 'mapInferred', 'approachBranch'
    elif not kind:
      # Arrow-only guidance names just the road: a turn onto it here is evidence of the turn, not of its side.
      fits = [row for row in nearby if 45 <= abs(row[2]) <= 150 and same_road(row[5], roads)]
      if not fits:
        return Resolution('mapUnverifiable', reason='noNamedTurnBranch')
      kind, status = 'turn', 'mapInferred'
    else:
      if kind == 'fork' and len({row[4] for row in nearby}) < 2:
        return Resolution('mapUnverifiable', reason='forkBranchesMissing')
      fits = [row for row in nearby if self._direction(kind, side, row)]
      named = [row for row in fits if same_road(row[5], roads)]
      fits, status = named or fits, 'mapAligned'
      if not fits and kind == 'turn' and side in ('left', 'right', 'sharpLeft', 'sharpRight'):
        # A divided road may list only its other carriageway: the named road confirms the junction, the phone its side.
        fits, status = [row for row in nearby if 45 <= abs(row[2]) <= 150 and same_road(row[5], roads)], 'mapInferred'
      if not fits:
        return Resolution('mapDifferentDirection', reason='maneuverDirectionMismatch')
    if max(row[1] for row in fits) - min(row[1] for row in fits) > JUNCTION_SPAN_M:
      return Resolution('mapAmbiguous', reason='multipleJunctionsMatch')
    return Resolution(status, kind, side, min(fits, key=lambda row: abs(row[1] - distance))[1], reason=reason)

  def street_card_complete(self, phone, fix):
    """Display-only turn completion from moving GPS bearings and consecutive fixes on the named road."""
    side = phone.get('maneuverModifier')
    if phone.get('maneuverType') != 'turn' or side not in ('left', 'right'):
      return False
    identity = phone['session'], phone['sequence']
    if self.display_turn is None or self.display_turn['id'] != identity:
      self.display_turn = {'id': identity, 'approach': None, 'entry': None, 'last': 0, 'done': False}
    turn = self.display_turn
    if turn['done']:
      return True
    if fix is None or self.frame is None or self.navigation_only or not self.current_class or not self.current_roads:
      turn['entry'] = None
      return False
    stamp, _, speed, heading = fix
    if speed is None or speed < 1.5 or heading is None:
      turn['entry'] = None
      return False
    if stamp <= turn['last']:
      return False
    if stamp - turn['last'] > ODOMETER_GAP_NS:
      turn['entry'] = None
      turn['approach'] = None
    turn['last'] = stamp
    roads = instruction_roads(phone.get('roadName', ''))
    if not any(same_road(name, roads) for name in self.current_roads):
      # Freeze the approach bearing close to the junction, before the car starts rotating.
      if turn['approach'] is None or self.step is None or self.step[:2] != identity or self.step[2] > 45:
        turn['approach'] = heading
      turn['entry'] = None
      return False
    if turn['approach'] is None:
      return False
    delta = (heading - turn['approach'] + 540) % 360 - 180
    if not 35 <= (delta if side == 'right' else -delta) <= 155:
      turn['entry'] = None
      return False
    if turn['entry'] is None:
      turn['entry'] = stamp
    turn['done'] = stamp - turn['entry'] >= 2_000_000_000
    return turn['done']

  def exit_display_distance(self, number):
    """Only explicit exit labels on a matched freeway's ramp branches identify an exit by number."""
    if not number or self.frame is None or self.current_class not in FREEWAY:
      return None
    distances = [row[1] for row in self.branches if row[3].endswith('Link') and
                 (row[6].casefold() == number.casefold() if len(row) > 6 and row[6] else
                  row[5].strip().casefold() == f'exit {number}'.casefold())]
    if distances and max(distances) - min(distances) <= JUNCTION_SPAN_M:
      return min(distances)
    return None

  def _match_named(self, phone, kind, side):
    """An iPhone step names its road but gives no distance: the one junction ahead where that road leaves on that side."""
    roads = instruction_roads(re.split(r'\btowards?\b', phone.get('roadName', ''), flags=re.IGNORECASE)[0].strip())
    if not roads or not kind:
      return Resolution('mapUnverifiable', reason='phoneRoadUnknown')
    # Already on the named road: its branches ahead are that road continuing, not the turn.
    if any(same_road(name, roads) for name in self.current_roads):
      return Resolution('mapUnverifiable', reason='alreadyOnRoad')
    named = [row for row in self.branches if same_road(row[5], roads)]
    if self.approach:
      if kind != 'turn' or side not in SIDES:
        return Resolution('mapUnverifiable', reason='approachNeedsNamedSidedTurn')
      fits, status = [row for row in named if self._direction(kind, side, row)], 'mapInferred'
    else:
      # With no distance to cross-check, the side must agree too.
      fits, status = [row for row in named if self._direction(kind, side, row)], 'mapAligned'
    if not fits:
      return Resolution('mapUnverifiable', reason='noNamedBranchAhead')
    if max(row[1] for row in fits) - min(row[1] for row in fits) > JUNCTION_SPAN_M:
      return Resolution('mapAmbiguous', reason='multipleJunctionsMatch')
    return Resolution(status, kind, side, min(row[1] for row in fits))

  @staticmethod
  def _direction(kind, side, row):
    angle, road_class = row[2], row[3]
    if kind in ('off ramp', 'on ramp') and not road_class.endswith('Link'):
      return False
    if kind == 'fork' and abs(angle) > 75:
      return False
    if not side and kind in ('off ramp', 'on ramp'):
      return True
    if side == 'left':
      return -170 < angle <= -12
    if side == 'right':
      return 12 <= angle < 170
    if side == 'slightLeft':
      return -80 <= angle <= -5
    if side == 'slightRight':
      return 5 <= angle <= 80
    if side == 'sharpLeft':
      return -175 <= angle <= -70
    if side == 'sharpRight':
      return 70 <= angle <= 175
    if side == 'uturn':
      return abs(angle) >= 150
    if side == 'straight' or kind == 'continue':
      return abs(angle) <= 35
    return abs(angle) >= 20 if not side else False
