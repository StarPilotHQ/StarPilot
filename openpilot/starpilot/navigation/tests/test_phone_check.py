import json

import numpy as np
import pytest

from openpilot.starpilot.navigation.offline_roads import TileStore
from openpilot.starpilot.navigation.phone_check import PhoneRouteCheck
from openpilot.starpilot.navigation.road_tiles import EXTENT, STREET, encode_road_tile, tiles_in_radius, world_xy
from openpilot.starpilot.navigation.route_engine import NavigationRoute

TURN = (.01, 0.)
ROUTE = {'distance': 2226., 'duration': 200., 'geometry': {'coordinates': [[0., 0.], [.01, 0.], [.01, .01]]}, 'legs': [{'steps': [
  {'distance': 1113., 'duration': 100., 'maneuver': {'type': 'depart', 'instruction': 'Head east', 'modifier': 'none'}},
  {'distance': 1113., 'duration': 100., 'maneuver': {'type': 'turn', 'instruction': 'Turn left', 'modifier': 'left'}},
  {'distance': 0., 'duration': 0., 'maneuver': {'type': 'arrive', 'instruction': 'You have arrived', 'modifier': 'none'}}]}]}


def write_roads(root, roads, center=TURN):
  store = TileStore(root, min_free_bytes=0)
  for key in tiles_in_radius(center[1], center[0], 200.):
    lines = []
    for road in roads:
      xy = np.array([world_xy(lat, lon) for lon, lat in road])
      lines.append((xy - (key.x, key.y)) * EXTENT)
    assert store.write('cache', key, encode_road_tile({STREET: lines} if lines else {}))
  return store


def check(tmp_path, store, route=ROUTE):
  checker = PhoneRouteCheck(tmp_path / 'log', store)
  checker.start('trip1', NavigationRoute(route), route)
  return checker


EAST_WEST = [(-.001, 0.), (.02, 0.)]
NORTH = [(.01, 0.), (.01, .02)]


def test_turn_onto_a_mapped_road_is_allowed(tmp_path):
  checker = check(tmp_path, write_roads(tmp_path / 'roads', [EAST_WEST, NORTH]))
  assert checker.verdict(0) == ('agree', 'road where the route turns')
  assert checker.allows(0, 300., 1400.)


def test_turn_against_the_instructed_side_blocks_control(tmp_path):
  route = json.loads(json.dumps(ROUTE))
  route['legs'][0]['steps'][1]['maneuver'].update(instruction='Turn right', modifier='right')
  checker = check(tmp_path, write_roads(tmp_path / 'roads', [EAST_WEST, NORTH]), route)
  assert checker.verdict(0) == ('conflict', 'route turns the other way')
  assert not checker.allows(0, 300., 1400.)


def test_turn_with_no_road_where_the_route_goes_blocks_control(tmp_path):
  checker = check(tmp_path, write_roads(tmp_path / 'roads', [EAST_WEST]))
  assert checker.verdict(0) == ('conflict', 'no road where the route turns')
  assert not checker.allows(0, 300., 1400.)
  rows = [json.loads(line) for line in (tmp_path / 'log' / 'phone-trips.jsonl').read_text().splitlines()]
  assert [row['event'] for row in rows] == ['adopt', 'verdict', 'blocked']
  assert len(list((tmp_path / 'log' / 'trips').glob('*.json'))) == 1


def test_turn_far_from_any_road_blocks_control(tmp_path):
  checker = check(tmp_path, write_roads(tmp_path / 'roads', [[(.0105, .005), (.02, .005)]]))
  assert checker.verdict(0) == ('conflict', 'no road at the maneuver')


def test_missing_map_keeps_phone_routes_driving(tmp_path):
  checker = check(tmp_path, TileStore(tmp_path / 'empty', min_free_bytes=0))
  assert checker.verdict(0)[0] == 'unknown'
  assert checker.allows(0, 300., 1400.)


def test_far_turns_are_not_checked_yet(tmp_path):
  checker = check(tmp_path, write_roads(tmp_path / 'roads', [EAST_WEST]))
  assert checker.allows(0, 2500., 3600.)
  assert not checker.verdicts


@pytest.mark.parametrize('stopped', ['cleared', 'off route'])
def test_stop_forgets_the_trip(tmp_path, stopped):
  checker = check(tmp_path, write_roads(tmp_path / 'roads', [EAST_WEST]))
  checker.stop(stopped)
  assert checker.allows(0, 300., 1400.)


def test_phone_route_turn_without_a_mapped_road_shows_but_does_not_drive(tmp_path):
  from types import SimpleNamespace
  from openpilot.starpilot.navigation.runtime import RouteRuntime
  from openpilot.starpilot.navigation.tests.test_route_runtime import Executor, configured
  owner, executor = configured(tmp_path), Executor()
  owner.select({'name': 'Destination', 'longitude': .01, 'latitude': .01}, owner.read()['revision'], True)
  runtime = RouteRuntime(owner, engine=SimpleNamespace(fetch=None), executor=executor)
  runtime.phone_check._store = write_roads(tmp_path / 'roads', [EAST_WEST])
  def at(t, coordinates):
    return runtime.update(t * 1_000_000_000, (t * 1_000_000_000 - 1_000_000, coordinates, 15., 90.), 1_000_000_000)
  at(10, (.001, 0.))
  executor.jobs[0].set_exception(OSError('offline'))
  owner.phone_trip({'version': 1, 'route': ROUTE}, {'name': 'Destination', 'longitude': .01, 'latitude': .01}, owner.read()['revision'], True)
  result = at(12, (.008, 0.))
  assert result['status'] == 'guiding' and result['instruction']['maneuverType'] == 'turn' and not result['controlValid']
  runtime.phone_check._store = write_roads(tmp_path / 'roads2', [EAST_WEST, NORTH])
  runtime.phone_check.verdicts.clear()
  assert at(14, (.0085, 0.))['controlValid']


def test_turn_against_the_instructed_side_blocks_control_without_a_map(tmp_path):
  route = json.loads(json.dumps(ROUTE))
  route['legs'][0]['steps'][1]['maneuver'].update(instruction='Turn right', modifier='right')
  checker = check(tmp_path, TileStore(tmp_path / 'empty', min_free_bytes=0), route)
  assert checker.verdict(0) == ('conflict', 'route turns the other way')
  assert not checker.allows(0, 300., 1400.)


def test_a_map_that_cannot_be_read_keeps_phone_routes_driving(tmp_path, monkeypatch):
  checker = check(tmp_path, write_roads(tmp_path / 'roads', [EAST_WEST, NORTH]))
  monkeypatch.setattr(checker, '_roads', lambda *args: 1 / 0)
  assert checker.verdict(0) == ('unknown', 'check failed')
  assert checker.allows(0, 300., 1400.)
