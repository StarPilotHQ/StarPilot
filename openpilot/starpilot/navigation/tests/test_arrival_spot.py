from concurrent.futures import Future
import json
import stat
from types import SimpleNamespace

import pytest

from openpilot.starpilot.navigation import arrival_spot
from openpilot.starpilot.navigation.arrival_spot import ArrivalSpots, distance, ending_at_spot, left_road_at
from openpilot.starpilot.navigation.owner import NavigationOwner
from openpilot.starpilot.navigation.route_engine import NavigationRoute
from openpilot.starpilot.navigation.runtime import RouteRuntime

M = 1 / 111_195.  # degrees per meter at the equator
END = .01         # the route runs east along the equator and ends 1112 m out


def route_data(turn_at=None):
  steps = [{'distance': 1112., 'duration': 100., 'maneuver': {'type': 'depart', 'instruction': 'Head east'}},
           {'distance': 0., 'duration': 0., 'maneuver': {'type': 'arrive', 'modifier': 'left', 'instruction': 'You have arrived'}}]
  if turn_at is not None:
    steps = [{'distance': turn_at, 'duration': 80., 'maneuver': {'type': 'depart', 'instruction': 'Head east'}},
             {'distance': 1112. - turn_at, 'duration': 20., 'maneuver': {'type': 'turn', 'modifier': 'right', 'instruction': 'Turn right'}}, steps[1]]
  return {'distance': 1112., 'duration': 100., 'geometry': {'coordinates': [[0., 0.], [.005, 0.], [END, 0.]]}, 'legs': [{'steps': steps}]}


@pytest.fixture
def route():
  return NavigationRoute(route_data())


def drive(*legs, start=(END - 200 * M, -3 * M), step=4.):
  """A trail from start through each (east meters, north meters) leg, a point every few meters."""
  trail, here = [start], start
  for east, north in legs:
    count = max(1, int(max(abs(east), abs(north)) / step))
    for index in range(1, count + 1):
      trail.append((here[0] + east * M * index / count, here[1] + north * M * index / count))
    here = trail[-1]
  return trail


def test_a_left_into_a_driveway_before_the_pin_is_where_the_car_left_the_road(route):
  left = left_road_at(route, drive((170, 0), (0, 25)))
  assert left.along == pytest.approx(route.cumulative[-1] - 30, abs=5)
  assert left.spot[1] == pytest.approx(0., abs=1e-7) and left.spot[0] == pytest.approx(END - 30 * M, abs=5 * M)


def test_a_driveway_past_the_pin_is_found_on_the_road_carried_straight_on(route):
  left = left_road_at(route, drive((225, 0), (0, -20)))
  assert left.along == pytest.approx(route.cumulative[-1] + 25, abs=5)
  assert left.spot[0] == pytest.approx(END + 25 * M, abs=5 * M)


def test_parking_at_the_kerb_is_the_spot_itself(route):
  left = left_road_at(route, drive((180, 0), (8, -2)))
  assert left.along == pytest.approx(route.cumulative[-1] - 12, abs=2)


@pytest.mark.parametrize('trail', [
  drive((170, 0), (0, 40), (90, 0)),                       # on through a lot, parked far from the road
  drive((0, 60), start=(END - 40 * M, -30 * M)),           # crossed the road, never followed it
  drive((100, 0), start=(END + 90 * M, 0.)),               # only ever beyond where a route may be carried on
  drive((50, 0), start=(END - 400 * M, -3 * M)),           # still short of the last stretch
  drive((2, 0)),
])
def test_nothing_is_learned_from_a_lot_a_crossing_or_another_road(route, trail):
  assert left_road_at(route, trail) is None


def test_route_ends_at_a_spot_before_or_past_its_end():
  data = route_data()
  # Shortening removes a vertex; extending adds a segment beyond the fetched end.
  data['geometry']['coordinates'].insert(-1, [END - 15 * M, 0.])
  route = NavigationRoute(data)
  short = ending_at_spot(route, (END - 30 * M, 0.))
  assert short.cumulative[-1] == pytest.approx(1082, abs=1) and short.total_distance == pytest.approx(1082, abs=1)
  assert short.points[-1][0] == pytest.approx(END - 30 * M) and short.preview()[-1]['longitude'] == pytest.approx(END - 30 * M)
  progress = short.progress((END - 130 * M, 0.), 5., 90.)
  assert progress.instruction['maneuverType'] == 'arrive' and progress.instruction['maneuverModifier'] == 'left'
  assert progress.instruction['distanceMeters'] == pytest.approx(100, abs=1)
  assert progress.instruction['remainingDistanceMeters'] == pytest.approx(100, abs=1)
  assert short.progress((END - 30 * M, 0.), 0.).arrived
  assert short.total_duration == pytest.approx(100 * 1082 / 1112, abs=.1)

  longer = ending_at_spot(route, (END + 40 * M, 3 * M))
  assert longer.cumulative[-1] == pytest.approx(1152, abs=1) and longer.points[-1][1] == pytest.approx(0., abs=1e-9)
  assert longer.progress((END, 0.), 5., 90.).instruction['distanceMeters'] == pytest.approx(40, abs=1)
  assert longer.progress(longer.points[-1], 0.).arrived
  assert route.cumulative[-1] == pytest.approx(1112, abs=1) and len(route.points) == 4, 'the fetched route is untouched'


@pytest.mark.parametrize('spot', [
  (END - 2 * M, 0.),         # the route already ends there
  (END - 30 * M, 20 * M),    # off to the side: another road
  (END + 120 * M, 0.),       # too far on
  (END - 300 * M, 0.),       # before the last stretch
])
def test_a_spot_that_is_not_on_the_last_road_leaves_the_route_alone(route, spot):
  assert ending_at_spot(route, spot) is None


def test_the_end_never_moves_back_past_the_last_turn():
  turning = NavigationRoute(route_data(turn_at=1072.))
  assert ending_at_spot(turning, (END - 60 * M, 0.)) is None
  assert ending_at_spot(turning, (END - 35 * M, 0.)) is None, 'nor to within a few meters of it'
  moved = ending_at_spot(turning, (END - 20 * M, 0.))
  assert [round(step.end) for step in moved.steps] == [1072, 1092, 1092] and moved.steps[1].maneuver_type == 'arrive'


def test_spots_are_kept_per_place_and_the_newest_seen_twice_wins(tmp_path):
  spots = ArrivalSpots(tmp_path)
  home, work = (END, 0.), (.5, .5)
  assert spots.spot(home) is None
  spots.save(home, (END - 30 * M, 0.))
  assert spots.spot((END + 20 * M, 0.)) == pytest.approx((END - 30 * M, 0.)), 'a pin a few meters away is the same place'
  assert spots.spot(work) is None
  spots.save(home, (END + 50 * M, 0.))
  assert spots.spot(home) == pytest.approx((END + 50 * M, 0.)), 'with no two alike, the newest'
  spots.save(home, (END - 26 * M, 0.))
  spots.save(work, (.5001, .5))
  assert spots.spot(home) == pytest.approx((END - 26 * M, 0.))
  spots.save(home, (END + 80 * M, 0.))
  assert spots.spot(home) == pytest.approx((END - 26 * M, 0.)), 'one odd night does not move the driveway'
  saved = json.loads(spots.path.read_text())
  assert [len(row['spots']) for row in saved['places']] == [4, 1]
  assert stat.S_IMODE(spots.path.stat().st_mode) == 0o600
  spots.clear()
  assert spots.spot(home) is None and not spots.path.exists()


def test_only_so_many_places_are_kept_and_a_bad_file_is_ignored(tmp_path, monkeypatch):
  monkeypatch.setattr(arrival_spot, 'MAX_PLACES', 3)
  spots = ArrivalSpots(tmp_path)
  for index in range(5):
    spots.save((index * .1, 0.), (index * .1, 0.))
  assert spots.spot((0., 0.)) is None and spots.spot((.4, 0.)) is not None
  assert len(json.loads(spots.path.read_text())['places']) == 3
  for text in ('', '[]', '{"version":1,"places":[{"pin":[0,0],"spots":[[200,0]]}]}', '{"version":2,"places":[]}'):
    spots.path.write_text(text)
    assert spots.spot((.4, 0.)) is None
  spots.save((.4, 0.), (.4, 0.))
  assert spots.spot((.4, 0.)) == (.4, 0.)


class Executor:
  def __init__(self):
    self.jobs = []

  def submit(self, *args):
    self.jobs.append(Future())
    return self.jobs[-1]


def configured(tmp_path):
  owner = NavigationOwner(tmp_path, runtime_source=lambda: None)
  settings = owner.configure({'enabled': True, 'token': 'pk.test'}, '0', True)
  owner.select({'name': 'Home', 'longitude': END, 'latitude': 0.}, settings['revision'], True)
  return owner


def trip(owner, trail, *, drive_id, start_s, off=True):
  """One drive along a trail with a route to the destination; returns the runtime and the last guiding frame."""
  executor = Executor()
  runtime = RouteRuntime(owner, engine=SimpleNamespace(fetch=None), executor=executor)
  def at(t, coordinates, speed=8., drive=drive_id):
    fix = None if coordinates is None else (int(t * 1e9) - 1_000_000, coordinates, speed, 90.)
    return runtime.update(int(t * 1e9), fix, drive)
  t = float(start_s)
  at(t, (END - 600 * M, -3 * M))
  executor.jobs[0].set_result(NavigationRoute(route_data()))
  guiding = None
  for point in trail:
    t += .5
    frame = at(t, point)
    guiding = frame if frame['status'] == 'guiding' else guiding
  if off:
    for wait in (1, 3, 7):
      at(t + wait, None, drive=0)
  return runtime, guiding


def test_a_drive_that_ends_in_the_driveway_moves_the_next_route_there(tmp_path):
  owner = configured(tmp_path)
  trail = drive((170, 0), (0, 25))
  _runtime, guiding = trip(owner, trail, drive_id=1_000_000_000, start_s=10)
  assert guiding['route'][-1]['longitude'] == pytest.approx(END), 'the first visit drives to the pin'
  saved = ArrivalSpots(tmp_path).spot((END, 0.))
  assert saved[0] == pytest.approx(END - 30 * M, abs=5 * M)

  owner.select({'name': 'Home', 'longitude': END, 'latitude': 0.}, owner.read()['revision'], True)
  runtime, guiding = trip(owner, trail[:20], drive_id=500_000_000_000, start_s=600, off=False)
  assert guiding['route'][-1]['longitude'] == pytest.approx(saved[0])
  assert guiding['instruction']['maneuverType'] == 'arrive'
  assert guiding['instruction']['distanceMeters'] == pytest.approx(distance(trail[19], saved), abs=4)
  assert runtime.route.total_distance == pytest.approx(1112 - 30, abs=6)


def test_nothing_is_saved_without_the_car_switching_off_or_once_it_drives_away(tmp_path):
  owner = configured(tmp_path)
  trip(owner, drive((170, 0), (0, 25)), drive_id=1_000_000_000, start_s=10, off=False)
  assert ArrivalSpots(tmp_path).spot((END, 0.)) is None
  trip(owner, drive((170, 0), (0, 25), (0, -25), (700, 0)), drive_id=2_000_000_000, start_s=300)
  assert ArrivalSpots(tmp_path).spot((END, 0.)) is None, 'it pulled in, came back out and parked somewhere else'


def test_switching_it_off_forgets_the_spots_and_stops_using_them(tmp_path):
  owner = configured(tmp_path)
  assert owner.snapshot()['arrivalSpots'] is True
  trail = drive((170, 0), (0, 25))
  trip(owner, trail, drive_id=1_000_000_000, start_s=10)
  assert ArrivalSpots(tmp_path).path.exists()
  with pytest.raises(ValueError):
    owner.configure({'arrivalSpots': 'no'}, owner.read()['revision'], True)
  assert owner.configure({'arrivalSpots': False}, owner.read()['revision'], True)['arrivalSpots'] is False
  assert not ArrivalSpots(tmp_path).path.exists()
  owner.select({'name': 'Home', 'longitude': END, 'latitude': 0.}, owner.read()['revision'], True)
  _runtime, guiding = trip(owner, trail, drive_id=500_000_000_000, start_s=600)
  assert guiding['route'][-1]['longitude'] == pytest.approx(END)
  assert not ArrivalSpots(tmp_path).path.exists(), 'and nothing new is saved while it is off'


def test_settings_saved_before_this_existed_read_as_on(tmp_path):
  owner = configured(tmp_path)
  document = json.loads(owner.path.read_text())
  del document['arrivalSpots']
  owner.path.write_text(json.dumps(document))
  assert owner.read()['arrivalSpots'] is True


def test_a_car_that_drove_on_without_a_fix_before_switching_off_saves_nothing(tmp_path):
  owner = configured(tmp_path)
  runtime, _guiding = trip(owner, drive((170, 0)), drive_id=1_000_000_000, start_s=10, off=False)
  for t in (150, 160, 170, 176):
    runtime.update(t * 1_000_000_000, None, 1_000_000_000 if t < 170 else 0)
  assert ArrivalSpots(tmp_path).spot((END, 0.)) is None, 'the last fix was on the road two minutes before it parked'


def test_turning_it_off_mid_route_fetches_the_route_to_the_pin_again(tmp_path):
  owner = configured(tmp_path)
  ArrivalSpots(tmp_path).save((END, 0.), (END - 30 * M, 0.))
  executor = Executor()
  runtime = RouteRuntime(owner, engine=SimpleNamespace(fetch=None), executor=executor)
  def at(t):
    return runtime.update(t * 1_000_000_000, (t * 1_000_000_000 - 1_000_000, (END - 600 * M, 0.), 8., 90.), 1_000_000_000)
  at(10)
  executor.jobs[0].set_result(NavigationRoute(route_data()))
  assert at(11)['route'][-1]['longitude'] == pytest.approx(END - 30 * M)
  owner.configure({'arrivalSpots': False}, owner.read()['revision'], True)
  assert at(12)['status'] == 'routing' and len(executor.jobs) == 2
  executor.jobs[1].set_result(NavigationRoute(route_data()))
  assert at(13)['route'][-1]['longitude'] == pytest.approx(END)


def test_a_save_that_loses_the_race_with_switching_off_writes_nothing(tmp_path):
  spots = ArrivalSpots(tmp_path)
  spots.save((END, 0.), (END, 0.), lambda: False)
  assert not spots.path.exists()
  spots.save((END, 0.), (END, 0.), lambda: 1 / 0)
  assert not spots.path.exists()
  spots.save((END, 0.), (END, 0.), lambda: True)
  assert spots.spot((END, 0.)) == (END, 0.)
