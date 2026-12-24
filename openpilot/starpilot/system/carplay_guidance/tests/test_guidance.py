import json
import struct

import pytest

from openpilot.starpilot.navigation.phone import LEASE_NS, OBSERVATION_NS, PhoneNavigationPublisher, read_phone_navigation, validate_payload
from openpilot.starpilot.system.carplay_guidance import messages as m
from openpilot.starpilot.system.carplay_guidance.config import GUIDANCE_COMPONENT
from openpilot.starpilot.system.carplay_guidance.guidance import FOLLOW, MANEUVERS, GuidanceFeed, lane_direction

S = 1_000_000_000


class Rig:
  def __init__(self, tmp_path):
    self.now = 1000 * S
    self.path = tmp_path / 'navigation.json'
    self.publisher = PhoneNavigationPublisher(self.path, lambda: self.now)
    self.seen = []
    self.link = object()
    self.feed = self.make()

  def make(self):
    feed = GuidanceFeed(self.publisher, lambda: self.now, lambda name, value: self.seen.append((name, value)))
    feed.claim(self.link)
    return feed

  def send(self, number, *items):
    message, = m.MessageReader().feed(m.encode(number, [(0, m.u16(GUIDANCE_COMPONENT)), *items]))
    self.feed.handle(self.link, message)

  def route(self, state=None, step=None, distance=None, app=None, supported=None, lanes=None, showing=None, extra=()):
    items = list(extra)
    for number, value, encode in ((1, state, m.u8), (13, step, lambda value: m.u16_array(value if isinstance(value, list) else [value])),
                                  (10, distance, m.u32), (19, app, m.text), (20, supported, m.u8), (16, lanes, m.u16), (18, showing, m.u8)):
      if value is not None:
        items.append((number, encode(value)))
    self.send(m.ROUTE_UPDATE, *items)

  def step(self, index, kind=1, road='', exit_info=None, lanes=None):
    items = [(1, m.u16(index)), (3, m.u8(kind)), (4, m.text(road))]
    if exit_info is not None:
      items.append((13, m.text(exit_info)))
    if lanes is not None:
      items.append((12, m.u16(lanes)))
    self.send(m.MANEUVER_UPDATE, *items)

  def lanes(self, index, *rows):
    self.send(m.LANE_UPDATE, (1, m.u16(index)), *((2, m.parameters([(0, m.u16(position)), (1, m.u8(status)),
                                                                   (2, struct.pack(f'>{len(angles)}h', *angles)), (3, struct.pack('>h', chosen))]))
                                                  for position, status, angles, chosen in rows))

  def wait(self, seconds):
    """Runs the clock the way the daemon does."""
    end = self.now + int(seconds * S)
    while (delay := self.feed.tick()) is not None and self.now + int(delay * S) <= end:
      self.now += int(delay * S)
    self.now = end
    self.feed.tick()

  @property
  def file(self):
    return json.loads(self.path.read_text()) if self.path.exists() else None

  @property
  def live(self):
    return read_phone_navigation(self.now, self.path)


@pytest.fixture
def rig(tmp_path):
  return Rig(tmp_path)


def test_a_drive(rig):
  rig.step(1, 1, 'Main Street')
  assert rig.file is None
  rig.route(1, [1, 2], 400, 'Maps', 1, extra=[(4, m.text('Home')), (6, struct.pack('>Q', 600)), (7, m.u32(9000))])
  live = rig.live
  assert (live['instruction'], live['maneuverType'], live['maneuverModifier'], live['distanceMeters']) == ('Main Street', 'turn', 'left', 400)
  assert (live['source'], live['remainingSeconds'], live['remainingMeters'], live['destination'], live['sequence']) == ('carPlay', 600, 9000, 'Home', 1)
  rig.now += S
  rig.route(distance=380)
  assert rig.live['distanceMeters'] == 380 and rig.live['sequence'] == 2
  session = rig.live['session']
  rig.now += S
  rig.route(2)
  assert rig.live is None and rig.file['active'] is False
  rig.step(1, 2, 'Second Street')
  rig.route(1, 1, 50)
  assert rig.live['instruction'] == 'Second Street' and rig.live['session'] == session and rig.live['sequence'] == 4
  assert ('maneuver', 1) in rig.seen and ('source', ('Maps', True)) in rig.seen


def test_every_maneuver_number_is_publishable_and_never_empty():
  assert set(MANEUVERS) == set(range(54))
  for number, (kind, modifier, phrase) in MANEUVERS.items():
    validate_payload({'session': 's', 'sequence': 1, 'active': True, 'ageMs': 0, 'instruction': phrase, 'maneuverType': kind, 'maneuverModifier': modifier})
    for side in ('left', 'right'):
      # A side is claimed exactly when Apple's name for the number has one.
      assert (side in modifier.lower()) == (side in phrase.lower()), number
  assert all(MANEUVERS[number][0] == 'roundabout' for number in (6, 7, 19, *range(28, 47)))
  assert all(MANEUVERS[number][0] == 'arrive' for number in (10, 12, 24, 25, 27))
  assert [MANEUVERS[number][:2] for number in (13, 14, 15, 16, 17)] == [('fork', 'left'), ('fork', 'right')] + [('', '')] * 3


@pytest.mark.parametrize('kind,road,exit_info,expected', [
  (22, 'I-15 South', 'Exit 12A', 'Exit 12A: I-15 South'), (23, 'I-15 South', '12A', 'Exit 12A: I-15 South'), (8, '', '7', 'Exit 7'),
  (1, 'Main\nStreet\x07', None, 'Main Street'), (30, '', None, 'At the roundabout, take exit 3'), (15, '', None, 'Board the ferry'), (200, '', None, FOLLOW)])
def test_instruction_text(rig, kind, road, exit_info, expected):
  rig.step(1, kind, road, exit_info)
  rig.route(1, 1, 10)
  assert rig.live['instruction'] == expected
  if exit_info:
    assert rig.live['exitNumber'] == exit_info.removeprefix('Exit ')
  if kind == 200:
    assert rig.live['maneuverType'] == rig.live['maneuverModifier'] == ''


def test_old_distance_is_never_shown_with_a_new_step(rig):
  rig.step(1, 1, 'A')
  rig.step(2, 2, 'B')
  rig.route(1, 1, 30)
  rig.now += S
  rig.route(step=2)
  assert rig.live['instruction'] == 'B' and 'distanceMeters' not in rig.live
  rig.now += S
  rig.route(distance=900)
  assert rig.live['distanceMeters'] == 900
  rig.now += S
  rig.step(2, 1, 'C')
  assert rig.live['maneuverModifier'] == 'left' and 'distanceMeters' not in rig.live


def test_step_before_its_details(rig):
  rig.step(1, 1, 'A')
  rig.route(1, 1, 30)
  rig.now += S
  rig.route(step=9, distance=700)
  assert rig.live['instruction'] == 'A' and rig.live['distanceMeters'] == 30 and rig.live['sequence'] == 1
  rig.now += S // 2
  rig.step(9, 2, 'B')
  assert rig.live['instruction'] == 'B' and rig.live['distanceMeters'] == 700
  rig.now += S
  rig.route(step=10)
  rig.wait(3)
  assert rig.live['instruction'] == FOLLOW and rig.live['maneuverType'] == ''


def test_arrival_and_limits(rig):
  rig.step(1, 25, 'Home Street')
  rig.route(1, 1, 80, extra=[(7, m.u32(80)), (6, struct.pack('>Q', 2 ** 63))])
  live = rig.live
  assert live['maneuverType'] == 'arrive' and 'distanceMeters' not in live and live['remainingMeters'] == 80 and 'remainingSeconds' not in live
  rig.step(1, 1, 'x' * 900)
  rig.now += S
  rig.route(distance=2 ** 32 - 1)
  assert 'distanceMeters' not in rig.live and 0 < len(rig.live['instruction']) <= 500


def test_heartbeat_keeps_true_age_then_expires(rig):
  rig.step(1, 1, 'A')
  rig.route(1, 1, 30)
  observed = rig.file['observed']
  for _ in range(8):
    rig.wait(10)
    assert rig.live is not None and rig.live['sequence'] == 1 and rig.live['observed'] == observed
  rig.wait(11)
  assert rig.live is None
  received = rig.file['received']
  rig.wait(60)
  assert rig.file['received'] == received and rig.feed.output.state == 'expired'
  rig.route(distance=30)
  assert rig.live is not None and rig.live['sequence'] == 2


def test_heartbeats_are_few(rig):
  rig.step(1, 1, 'A')
  rig.route(1, 1, 30)
  calls = 0
  end = rig.now + 60 * S
  while rig.now < end:
    rig.now += int(rig.feed.tick() * S)
    calls += 1
  assert calls <= 14


def test_bursts_become_one_write_and_nothing_is_lost(rig):
  rig.step(1, 1, 'A')
  rig.route(1, 1, 1000)
  for distance in range(999, 900, -1):
    rig.now += S // 1000
    rig.route(distance=distance)
  assert rig.live['sequence'] == 1
  rig.wait(.3)
  assert rig.live['distanceMeters'] == 901 and rig.live['sequence'] == 2


def test_source_changes_and_unsupported_source(rig):
  rig.step(1, 1, 'A')
  rig.route(1, 1, 30, 'Maps', 1)
  rig.route(1, app='Waze', supported=1)
  assert rig.live is None and rig.file['active'] is False
  rig.step(1, 2, 'W')
  rig.route(1, 1, 60)
  assert rig.live['instruction'] == 'W'
  rig.route(supported=0)
  assert rig.live is None
  rig.now += S
  rig.step(1, 2, 'W')
  rig.route(1, 1, 60)
  assert rig.live is None


def test_rerouting_holds_new_steps(rig):
  rig.step(1, 1, 'A')
  rig.step(2, 2, 'B')
  rig.route(1, 1, 30)
  rig.now += S
  rig.route(5, 2, 500)
  assert rig.live['instruction'] == 'A' and rig.live['sequence'] == 1
  rig.now += S
  rig.route(1)
  assert rig.live['instruction'] == 'A'     # step 2 may still be from the old route
  rig.now += S
  rig.step(2, 1, 'New')
  assert rig.live['instruction'] == 'New' and rig.live['maneuverModifier'] == 'left' and rig.live['distanceMeters'] == 500


def test_reroute_that_changes_nothing_resumes(rig):
  rig.step(1, 1, 'A')
  rig.route(1, 1, 30)
  rig.route(5)
  rig.now += S
  rig.route(1, distance=20)
  rig.wait(4)
  assert rig.live['instruction'] == 'A' and rig.live['distanceMeters'] == 20


def test_lanes(rig):
  assert [lane_direction(angle) for angle in (0, 45, -45, 90, -90, 135, -135, 180, 181, -200)] == \
         ['straight', 'slightRight', 'slightLeft', 'right', 'left', 'sharpRight', 'sharpLeft', 'uturn', None, None]
  rig.step(1, 2, 'A', lanes=7)
  rig.lanes(7, (1, 1, [0, 90], 90), (0, 0, [-90, 0], 500), (2, 2, [180, 90, 0, -90, -45, 45], 45))
  rig.route(1, 1, 30, lanes=7, showing=1)
  assert rig.live['lanes'] == [{'active': False, 'directions': ['left', 'straight'], 'activeDirection': ''},
                               {'active': True, 'directions': ['straight', 'right'], 'activeDirection': 'right'},
                               {'active': True, 'directions': ['uturn', 'right', 'straight', 'slightRight'], 'activeDirection': 'slightRight'}]
  for change in ({'showing': 0}, {'showing': 1, 'lanes': 8}):
    rig.now += S
    rig.route(**change)
    assert 'lanes' not in rig.live
  rig.now += S
  rig.lanes(7, *((position, 1, [0], 0) for position in range(9)))
  rig.route(lanes=7)
  assert 'lanes' not in rig.live


def test_another_live_source_is_left_alone(rig):
  other = {'session': 'app', 'sequence': 1, 'active': True, 'ageMs': 0, 'instruction': 'Other', 'source': 'googleMaps'}
  rig.publisher.publish(other)
  rig.step(1, 1, 'A')
  rig.route(1, 1, 30)
  assert rig.live['source'] == 'googleMaps' and rig.feed.output.state == 'otherSource'
  rig.publisher.publish({**other, 'sequence': 2, 'active': False, 'instruction': ''})
  rig.wait(30)
  rig.route(distance=20)
  assert rig.file['session'] == 'app'     # quiet between prompts, still guiding
  rig.wait(OBSERVATION_NS / S - 25)
  rig.route(distance=10)
  rig.wait(.3)
  assert rig.live['source'] == 'carPlay' and rig.live['distanceMeters'] == 10


def test_being_replaced_needs_a_new_session(rig):
  rig.step(1, 1, 'A')
  rig.route(1, 1, 30)
  old = rig.live['session']
  rig.now += S
  rig.publisher.publish({'session': 'app', 'sequence': 1, 'active': True, 'ageMs': 0, 'instruction': 'Other', 'source': 'googleMaps'})
  rig.route(distance=25)
  rig.route(0)
  assert rig.live['session'] == 'app'
  rig.now += OBSERVATION_NS + S
  rig.route(1, 1)
  rig.step(1, 1, 'A')
  assert rig.live['source'] == 'carPlay' and rig.live['session'] != old


def test_restart_takes_over_its_own_leftover(rig):
  rig.step(1, 1, 'A')
  rig.route(1, 1, 30)
  rig.feed = rig.make()
  rig.step(1, 1, 'B')
  rig.route(1, 1, 20)
  assert rig.live['instruction'] == 'B'


def test_losing_the_link_ends_the_route_and_only_the_owner_feeds(rig):
  rig.step(1, 1, 'A')
  rig.route(1, 1, 30)
  rig.feed.release(object())
  assert rig.live is not None
  tunnel, radio = object(), rig.link
  rig.feed.claim(tunnel)
  assert rig.live is None
  rig.step(1, 1, 'A')
  rig.route(1, 1, 30)
  assert rig.live is None
  rig.link = tunnel
  rig.now += S
  rig.step(1, 1, 'T')
  rig.route(1, 1, 30)
  rig.feed.release(radio)
  assert rig.live['instruction'] == 'T'
  rig.feed.release(tunnel)
  assert rig.live is None and rig.feed.tick() is None


def test_odd_messages_do_not_break_the_route(rig):
  rig.step(1, 1, 'A')
  rig.route(1, 1, 30)
  rig.now += S
  for number, items in ((m.ROUTE_UPDATE, [(13, b'\1')]), (m.ROUTE_UPDATE, [(10, b'abc'), (1, b'')]), (m.MANEUVER_UPDATE, [(3, b'\1')]),
                        (m.LANE_UPDATE, [(1, b'\0\1')])):
    rig.send(number, *items)
  message, = m.MessageReader().feed(m.encode(m.ROUTE_UPDATE, [(0, m.u16(999)), (1, m.u8(0))]))
  rig.feed.handle(rig.link, message)
  assert rig.live['instruction'] == 'A'
  for index in range(1000):
    rig.step(index + 5, 1, 'x')
  assert len(rig.feed.tracker.maneuvers) <= 128


def test_storage_failure_recovers(rig, monkeypatch):
  def broken(payload):
    raise OSError('full')

  rig.step(1, 1, 'A')
  with monkeypatch.context() as patch:
    patch.setattr(rig.publisher, 'publish', broken)
    rig.route(1, 1, 30)
    assert rig.feed.output.state == 'error' and rig.file is None
  rig.wait(LEASE_NS / S)
  assert rig.live is not None
