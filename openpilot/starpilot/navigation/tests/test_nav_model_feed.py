import gzip
import sqlite3
from contextlib import closing
from types import SimpleNamespace as NS

import numpy as np
import pytest

from openpilot.selfdrive.navigation.renderer import MapRenderer
from openpilot.selfdrive.navigation.route import METERS_PER_DEGREE
from openpilot.selfdrive.navigation.tests.test_navigation import road_tile
from openpilot.starpilot.navigation import nav_model_feed as feed
from openpilot.starpilot.navigation.nav_maps import SQLiteArchive
from openpilot.starpilot.navigation.navmapd import MapFeed

NOW = 10_000_000_000
CENTER = np.array([180 / 32768, -180 / 32768])
ROUTE = CENTER + np.array([[0, -80], [0, 60], [80, 60]]) / METERS_PER_DEGREE


def step(kind='', modifier='', distance=0.):
  return NS(maneuverType=kind, maneuverModifier=modifier, distanceMeters=distance)


def nav_state(instruction=None, following=None, *, source='', status='guiding', route=ROUTE, stamp=NOW, control=True):
  return NS(enabled=True, status=status, source=source, controlValid=control, frameMonoTime=stamp, locationMonoTime=stamp,
            route=[NS(longitude=lon, latitude=lat) for lon, lat in route],
            instruction=instruction or step('turn', 'right', 140.), nextManeuver=following or step('arrive', '', 400.))


@pytest.fixture
def renderer(tmp_path):
  path = tmp_path / 'tiles.sqlite'
  with closing(sqlite3.connect(path)) as db:
    db.execute('CREATE TABLE t(z,x,y,d)')
    db.execute('INSERT INTO t VALUES(15,16384,16384,?)', (gzip.compress(road_tile()),))
    db.commit()
  with closing(SQLiteArchive(path)) as tiles:
    yield MapRenderer(tiles)


@pytest.mark.parametrize(('kind', 'modifier', 'expected'), [
  ('turn', 'right', 10), ('turn', 'left', 15), ('turn', 'slightRight', 9), ('turn', 'slight left', 16),
  ('turn', 'sharpLeft', 14), ('turn', 'sharp right', 11), ('turn', 'uturn', 13), ('continue', 'straight', 8),
  ('new name', '', 8), ('end of road', 'left', 15), ('fork', 'slightLeft', 24), ('fork', 'right', 23),
  ('on ramp', 'slightRight', 18), ('off ramp', 'right', 20), ('off ramp', 'slightLeft', 21),
  ('roundabout', 'left', 26), ('exit rotary', 'right', 27), ('depart', '', 1), ('arrive', 'left', 6),
  ('merge', 'slightLeft', None), ('', '', None),
])
def test_valhalla_type(kind, modifier, expected):
  assert feed.valhalla_type(kind, modifier) == expected


def test_maneuver_vector():
  vector = feed.maneuver_vector(nav_state(), 10., NOW + 500_000_000)
  assert vector.dtype == np.float32 and vector.shape == (47,)
  assert vector[10] == 1 and vector[:46].sum() == 1
  assert vector[-1] == pytest.approx(1.35)

  skipped = feed.maneuver_vector(nav_state(step('merge', 'slightLeft', 50.), step('off ramp', 'right', 900.)), 0., NOW)
  assert skipped[20] == 1 and skipped[-1] == pytest.approx(9.)
  passed = feed.maneuver_vector(nav_state(step('turn', 'left', 4.), step('turn', 'right', 300.)), 10., NOW + 1_000_000_000)
  assert passed[10] == 1 and passed[15] == 0 and passed[-1] == pytest.approx(2.9)
  assert not feed.maneuver_vector(nav_state(step('depart'), step('arrive', '', 30.)), 5., NOW).any()
  far = feed.maneuver_vector(nav_state(step('off ramp', 'right', 42_000.)), 30., NOW)
  assert far[20] == 1 and far[-1] == pytest.approx(feed.MAX_DISTANCE_M / 100)
  assert feed.maneuver_vector(nav_state(step('off ramp', 'right', 1_999.)), 0., NOW)[-1] == pytest.approx(19.99)

  assert feed.maneuver_vector(nav_state(), 10., NOW + feed.NAV_AGE_NS) is not None
  assert feed.maneuver_vector(nav_state(), 10., NOW + feed.NAV_AGE_NS + 1) is None
  assert feed.NAV_AGE_NS + feed.MAP_AGE_NS <= feed.MANEUVER_AGE_NS
  assert feed.maneuver_vector(nav_state(), 10., NOW - 1) is None
  assert feed.maneuver_vector(nav_state(), float('nan'), NOW) is None


def test_packet_round_trip():
  image = np.arange(feed.SIZE * feed.SIZE, dtype=np.uint32).astype(np.uint8).reshape(feed.SIZE, feed.SIZE)
  vector = np.linspace(0, 1, 47, dtype=np.float32)
  packet = feed.encode(NOW, image, vector)
  assert len(packet) == feed.PACKET_SIZE
  got_image, got_vector = feed.decode(packet, NOW + feed.MAP_AGE_NS)
  np.testing.assert_array_equal(got_image, image)
  np.testing.assert_array_equal(got_vector, vector)

  assert feed.decode(packet, NOW + feed.MAP_AGE_NS + 1) == (None, None)
  assert feed.decode(packet, NOW - 1) == (None, None)
  assert feed.decode(packet[:-1], NOW) == (None, None)
  assert feed.decode(None, NOW) == (None, None)
  only_vector = feed.decode(feed.encode(NOW, None, vector), NOW)
  assert only_vector[0] is None and only_vector[1] is not None
  only_map = feed.decode(feed.encode(NOW, image, None), NOW)
  assert only_map[0] is not None and only_map[1] is None
  vector[3] = np.inf
  assert feed.decode(feed.encode(NOW, image, vector), NOW)[1] is None


class Sock:
  def __init__(self, *packets):
    self.packets = list(packets)

  def receive(self, non_blocking=False):
    return self.packets.pop(0) if self.packets else None


def test_model_feed_fill():
  image = np.full((feed.SIZE, feed.SIZE), 128, dtype=np.uint8)
  vector = feed.maneuver_vector(nav_state(), 0., NOW)
  model = NS(npy={'nav_map': np.zeros((1, 1, 256, 256), np.float32), 'navigation': np.zeros((1, 47), np.float32)})
  inputs = feed.ModelFeed(Sock(feed.encode(NOW, image, vector)))

  filled, desire = {}, np.ones(8, np.float32)
  inputs.fill(model, filled, desire, NOW + 1)
  model.npy['nav_map'][:] = filled['nav_map']
  model.npy['navigation'][:] = filled['navigation']
  assert (model.npy['nav_map'] == 128).all() and model.npy['navigation'][0, 10] == 1
  assert inputs.map_given
  np.testing.assert_array_equal(desire, [1, 0, 0, 1, 1, 0, 0, 1])

  held, desire = {}, np.ones(8, np.float32)
  inputs.fill(model, held, desire, NOW + feed.MAP_AGE_NS)
  assert held['nav_map'] is not None and not desire[1]
  stale, desire = {}, np.ones(8, np.float32)
  inputs.fill(model, stale, desire, NOW + feed.MAP_AGE_NS + 1)
  assert stale == {'nav_map': 0., 'navigation': 0.} and desire.all()
  assert not inputs.map_given

  no_map, desire = {}, np.ones(8, np.float32)
  feed.ModelFeed(Sock(feed.encode(NOW, None, vector))).fill(model, no_map, desire, NOW)
  assert no_map['nav_map'] == 0. and no_map['navigation'][10] == 1 and desire.all()

  other, desire = {}, np.ones(8, np.float32)
  unread = Sock(feed.encode(NOW, image, vector))
  feed.ModelFeed(unread).fill(NS(npy={'desire': None}), other, desire, NOW)
  assert other == {} and desire.all() and len(unread.packets) == 1
  feed.ModelFeed(Sock(feed.encode(NOW, image, vector))).fill(NS(), other, desire, NOW)
  assert other == {} and desire.all()


def test_model_feed_open(monkeypatch):
  model = NS(npy={'nav_map': None, 'navigation': None})
  params = NS(get_bool=lambda key: key == feed.PARAM)
  from openpilot.cereal import messaging
  monkeypatch.setattr(messaging, 'sub_sock', lambda endpoint, conflate: (endpoint, conflate))
  monkeypatch.setattr(messaging, 'pub_sock', lambda endpoint: endpoint)
  opened = feed.ModelFeed.open(params, model)
  assert opened.sock == (feed.ENDPOINT, True) and opened.applied == feed.APPLIED
  assert feed.ModelFeed.open(NS(get_bool=lambda key: False), model) is None
  assert feed.ModelFeed.open(params, NS(npy={'desire': None})) is None
  assert feed.ModelFeed.open(params, NS()) is None


class Notes:
  def __init__(self):
    self.sent = []

  def send(self, data):
    self.sent.append(data)

  def receive(self, non_blocking=False):
    return self.sent.pop(0) if self.sent else None


def test_model_feed_reports_each_frame_to_the_planner():
  image = np.full((feed.SIZE, feed.SIZE), 128, dtype=np.uint8)
  vector = feed.maneuver_vector(nav_state(), 0., NOW)
  model = NS(npy={'nav_map': None, 'navigation': None})
  notes = Notes()
  plan = feed.PlanFeed(notes)
  inputs = feed.ModelFeed(Sock(feed.encode(NOW, image, vector)), notes)
  assert not plan.live(NOW)

  inputs.fill(model, {}, np.ones(8, np.float32), NOW + 40_000_001)
  assert feed.APPLIED_HEADER.unpack(notes.sent[0]) == (NOW + 40_000_001, True, True, 40)
  assert plan.live(NOW + 40_000_001) and plan.live(NOW + 40_000_001 + feed.APPLIED_AGE_NS)
  assert not plan.live(NOW + 40_000_002 + feed.APPLIED_AGE_NS) and not plan.live(NOW)

  inputs.fill(model, {}, np.ones(8, np.float32), NOW + feed.MAP_AGE_NS)
  assert plan.live(NOW + feed.MAP_AGE_NS)
  inputs.fill(model, {}, np.ones(8, np.float32), NOW + feed.MAP_AGE_NS + 1)
  assert not plan.live(NOW + feed.MAP_AGE_NS + 1)

  feed.ModelFeed(Sock(feed.encode(NOW, image, None)), notes).fill(model, {}, np.ones(8, np.float32), NOW)
  assert plan.live(NOW)
  feed.ModelFeed(Sock(feed.encode(NOW, None, vector)), notes).fill(model, {}, np.ones(8, np.float32), NOW)
  assert not plan.live(NOW)

  feed.ModelFeed(Sock(feed.encode(NOW, image, vector)), notes).fill(NS(npy={'desire': None}), {}, np.ones(8, np.float32), NOW)
  assert notes.sent == []

  class Broken:
    def send(self, data):
      raise OSError

  filled = {}
  feed.ModelFeed(Sock(feed.encode(NOW, image, vector)), Broken()).fill(model, filled, np.ones(8, np.float32), NOW)
  assert filled['nav_map'] is image or (filled['nav_map'] == 128).all()


def test_a_steering_only_model_keeps_the_rule_turn_speed():
  from openpilot.starpilot.models.nav_models import NAV_MODELS, STEERING_ONLY
  image, vector = np.full((feed.SIZE, feed.SIZE), 128, np.uint8), np.zeros(feed.COMMANDS + 1, np.float32)
  assert STEERING_ONLY < NAV_MODELS
  for model_id in NAV_MODELS:
    notes = Notes()
    plan = feed.PlanFeed(notes)
    model = NS(model_id=model_id, npy={'nav_map': np.zeros((1, 1, feed.SIZE, feed.SIZE)), 'navigation': None})
    inputs = feed.ModelFeed(Sock(feed.encode(NOW, image, vector)), notes)
    inputs.fill(model, {}, np.ones(8, np.float32), NOW)
    assert inputs.map_given and plan.live(NOW) is (model_id not in STEERING_ONLY)


def test_plan_feed_drops_guidance_on_bad_input():
  class Failing:
    def __init__(self, *notes):
      self.notes = list(notes)

    def receive(self, non_blocking=False):
      note = self.notes.pop(0)
      if isinstance(note, Exception):
        raise note
      return note

  good = feed.APPLIED_HEADER.pack(NOW, True, True, 40)
  plan = feed.PlanFeed(Failing(good, OSError(), None, good, b'short', None))
  assert plan.live(NOW)
  assert not plan.live(NOW)
  assert not plan.live(NOW)
  assert plan.live(NOW)
  assert not plan.live(NOW)
  assert not plan.live(NOW)


def test_plan_feed_rejects_a_note_of_another_format():
  import struct
  current, legacy = feed.APPLIED_HEADER.pack(NOW, True, True, 40), struct.pack('<Q?H', NOW, True, 40)
  plan = feed.PlanFeed(Sock(current, legacy))
  assert plan.live(NOW) and not plan.live(NOW) and not plan.live(NOW)


def test_plan_feed_open(monkeypatch):
  from openpilot.cereal import messaging
  monkeypatch.setattr(messaging, 'sub_sock', lambda endpoint, conflate: (endpoint, conflate))
  assert feed.PlanFeed.open(NS(get_bool=lambda key: key == feed.PARAM)).sock == (feed.APPLIED, True)
  assert feed.PlanFeed.open(NS(get_bool=lambda key: False)) is None


@pytest.mark.parametrize('live,experimental,expected', [(True, True, True), (True, False, False), (False, True, False)])
def test_planner_passes_guidance_only_in_experimental_mode(monkeypatch, live, experimental, expected):
  from opendbc.car.honda.interface import CarInterface
  from opendbc.car.honda.values import CAR
  from openpilot.common.constants import CV
  from openpilot.selfdrive.controls.lib import longitudinal_planner
  from openpilot.starpilot.longitudinal.tests.test_downhill_coast import DRIVE, Frame
  from openpilot.starpilot.longitudinal.tests.test_downhill_coast import NOW as PLAN_NOW
  seen = []
  monkeypatch.setattr(longitudinal_planner, 'navigation_ceiling', lambda *args, **kwargs: seen.append(kwargs['model_guided']))
  frame = Frame()
  frame['selfdriveState'].experimentalMode = experimental
  planner = longitudinal_planner.LongitudinalPlanner(CarInterface.get_non_essential_params(CAR.HONDA_CIVIC),
                                                     init_v=float(frame['carState'].vEgo), init_a=.7,
                                                     downhill_surplus_mps=5 * CV.MPH_TO_MS)
  assert planner.navigation_model_guided is False
  planner.navigation_model_guided = live
  planner.update(frame, now_ns=PLAN_NOW, drive_id=DRIVE)
  assert seen == [expected, expected]


def test_map_picture(renderer):
  maps = MapFeed(renderer)
  maps.update_route(nav_state())
  fix = (NOW, tuple(CENTER + [3 / METERS_PER_DEGREE, 0]), 10., 0.)
  image = maps.picture(fix, NOW + 1_000_000_000)
  expected, valid = renderer.render(*maps.tracker.pose(80. + 10.), ROUTE)
  assert valid and image.shape == (256, 256) and image.dtype == np.uint8
  np.testing.assert_array_equal(image, expected)
  assert image[192 - 20, 128] == 128 and image[192 - 50, 128 + 40] == 128

  assert maps.picture(fix, NOW + 2_000_000_001) is None
  assert maps.picture(fix, NOW - 1) is None
  assert maps.picture((NOW, fix[1], None, 0.), NOW) is None
  assert maps.picture(None, NOW) is None
  far = (NOW, tuple(CENTER + [40 / METERS_PER_DEGREE, 0]), 10., 0.)
  assert maps.picture(far, NOW) is None


def test_map_needs_tiles(renderer):
  maps = MapFeed(renderer)
  away = ROUTE + [.5, 0]
  maps.update_route(nav_state(route=away))
  assert maps.picture((NOW, tuple(away[0]), 5., 0.), NOW) is None


def test_route_sources(renderer):
  maps = MapFeed(renderer)
  maps.update_route(nav_state())
  assert maps.tracker is not None
  tracker = maps.tracker
  maps.update_route(nav_state())
  assert maps.tracker is tracker
  maps.update_route(nav_state(source='phone:iphoneGoogleMaps'))
  assert maps.tracker is not None
  for state in (nav_state(status='routing'), nav_state(route=ROUTE[:1]), None):
    maps.update_route(state)
    assert maps.tracker is None
    maps.update_route(nav_state())
    assert maps.tracker is not None


def test_packet_gates_maneuver(renderer):
  maps = MapFeed(renderer)
  fix = (NOW, tuple(CENTER), 10., 0.)
  image, vector = feed.decode(maps.packet(nav_state(), fix, NOW), NOW)
  assert image is not None and vector[10] == 1
  assert feed.decode(maps.packet(nav_state(control=False), fix, NOW), NOW) == (None, None)
  image, vector = feed.decode(MapFeed(renderer, command=False).packet(nav_state(), fix, NOW), NOW)
  assert image is not None and vector is None
  assert feed.decode(maps.packet(nav_state(), fix, NOW + feed.NAV_AGE_NS + 1), NOW + feed.NAV_AGE_NS + 1) == (None, None)
  held = maps.packet(nav_state(), fix, NOW + feed.NAV_AGE_NS)
  assert feed.decode(held, NOW + feed.MANEUVER_AGE_NS)[0] is not None and feed.decode(held, NOW + feed.MANEUVER_AGE_NS + 1) == (None, None)
  image, vector = feed.decode(maps.packet(nav_state(source='phone:iphoneGoogleMaps'), fix, NOW), NOW)
  assert image is not None and vector[10] == 1
  assert feed.decode(maps.packet(nav_state(source='phone:iphoneGoogleMaps', control=False), fix, NOW), NOW) == (None, None)
  assert feed.decode(maps.packet(nav_state(), None, NOW), NOW) == (None, None)


def test_parked_setting_and_process_on_any_car(tmp_path, monkeypatch):
  from dataclasses import replace
  from opendbc.car.toyota.interface import CarInterface
  from opendbc.car.toyota.values import CAR
  from openpilot.common.params import Params
  from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
  from openpilot.starpilot.ui.feature_settings_state import row_change
  from openpilot.system.manager.process_config import managed_processes

  params = Params(str(tmp_path))
  assert params.get_default_value(feed.PARAM) is False and not feed.enabled(params)
  cp = CarInterface.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  cp.openpilotLongitudinalControl = True
  owner = FeatureSettingsOwner(params, lambda group: True, vehicle_fingerprint=lambda: cp.carFingerprint, vehicle_params=lambda: cp)
  def row(parked):
    state = owner.snapshot('vehicle', parked=parked, system_long=True, lateral_context=True, metric=True)
    return next((r for r in state.rows if r.key == feed.PARAM), None)

  run = managed_processes['navmapd'].should_run
  params.put_bool('ChestnutActive', True, block=True)
  assert not run(True, params, cp)
  assert not row(False).available
  request = row_change(row(True))
  assert request.value == 'On' and not owner.apply(request)
  assert owner.apply(replace(request, confirmation=True)) and feed.enabled(params)
  assert run(True, params, cp) and not run(False, params, cp)
  params.put_bool('ChestnutActive', False, block=True)
  assert not run(True, params, cp)
  params.put_bool('ChestnutActive', True, block=True)
  request = replace(row_change(row(True)), confirmation=True)
  cp = CarInterface.get_non_essential_params(CAR.TOYOTA_CAMRY_TSS2)
  assert row(True).available and not owner.apply(request) and run(True, params, cp)


def test_draws_only_for_a_loaded_nav_model(monkeypatch):
  from openpilot.starpilot.navigation import navmapd
  from openpilot.system.manager.process_health import ANCILLARY_PROCESSES
  for load, expected in ((None, False), (NS(model_id='springbock'), False), (NS(model_id='n16-nav'), True)):
    monkeypatch.setattr(navmapd, 'read_receipt', lambda load=load: load)
    assert navmapd.nav_model_loaded() is expected
  assert 'navmapd' in ANCILLARY_PROCESSES


def test_small_nav_needs_no_chestnut(monkeypatch):
  from openpilot.common.params import Params
  from openpilot.starpilot.models import receipt
  from openpilot.system.manager.process_config import nav_model
  params = Params()
  params.put_bool(feed.PARAM, True, block=True)
  params.put_bool('ChestnutActive', False, block=True)
  for model_id, expected in (('small-nav', True), ('spz_polaris_nav1', True), ('ch3', False)):
    monkeypatch.setattr(receipt, 'read_receipt', lambda model_id=model_id: NS(model_id=model_id))
    assert nav_model(True, params, None) is expected
  monkeypatch.setattr(receipt, 'read_receipt', lambda: NS(model_id='small-nav'))
  assert not nav_model(False, params, None)
  params.put_bool(feed.PARAM, False, block=True)
  assert not nav_model(True, params, None)
