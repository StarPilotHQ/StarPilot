import ctypes
import math
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.starpilot.navigation.road_tiles import EXTENT, MOTORWAY, STREET, RoadTile, TileKey, world_xy
from openpilot.starpilot.ui import birds_eye_map as bm

LAT, LON = 36.1, -115.15


def _north_south_tile(lat=LAT, lon=LON):
  """One tile holding a straight street running north-south through (lat, lon)."""
  wx, wy = world_xy(lat, lon)
  key = TileKey(14, int(wx), int(wy))
  px = (wx - key.x) * EXTENT
  points = np.array([(px, 0.0), (px, EXTENT * 0.5), (px, EXTENT - 1.0)], dtype=np.float32)
  return RoadTile(key, {STREET: (points, np.array([0, 3], dtype=np.int32))})


class _Reader:
  def __init__(self, tiles):
    self.tiles, self.wanted, self.jobs = {t.key: t for t in tiles}, (), 0

  def want(self, keys):
    self.wanted = tuple(keys)

  def snapshot(self, keys):
    return {k: self.tiles[k] for k in keys if k in self.tiles}

  def submit(self, job):
    self.jobs += 1
    job()

  def close(self):
    pass


class _Feed:
  def __init__(self, fix):
    self.fix, self.reads = fix, 0

  def read(self):
    self.reads += 1
    return SimpleNamespace(fix=self.fix)


class _Clock:
  def __init__(self, t=100.0):
    self.t = t

  def __call__(self):
    return self.t


def _fix(lat=LAT, lon=LON, bearing=0.0, speed=10.0, at=100.0):
  return SimpleNamespace(latitude=lat, longitude=lon, bearing=bearing, speed=speed, monotonic=at)


def test_to_car_turns_north_and_east_into_forward_and_right():
  assert bm.to_car([(10.0, 0.0)], 0.0, 0.0, 0.0) == pytest.approx(np.array([[10.0, 0.0]]))
  assert bm.to_car([(0.0, 10.0)], 0.0, 0.0, math.pi / 2) == pytest.approx(np.array([[10.0, 0.0]]), abs=1e-9)
  assert bm.to_car([(10.0, 0.0)], 0.0, 0.0, math.pi / 2) == pytest.approx(np.array([[0.0, -10.0]]), abs=1e-9), 'north is left when facing east'
  assert bm.to_car([(5.0, 2.0)], 5.0, 0.0, 0.0, lateral=1.5) == pytest.approx(np.array([[0.0, 3.5]]))
  m = bm.pose_matrix(3.0, -4.0, 0.7, lateral=0.5, turn=0.1)
  assert (np.array([8.0, 1.0, 0.0, 1.0]) @ m.T)[:2] == pytest.approx(bm.to_car([(8.0, 1.0)], 3.0, -4.0, 0.7, 0.5, 0.1)[0])


def test_road_at_finds_the_nearest_forward_line():
  segments = np.array([[(0.0, 3.0), (30.0, 3.0)], [(0.0, -1.0), (30.0, 1.0)], [(12.0, -20.0), (12.0, 20.0)]])
  y, angle = bm.road_at(segments)
  assert y == pytest.approx(-1.0 + 2.0 * 12.0 / 30.0) and angle == pytest.approx(math.atan(2.0 / 30.0))
  assert bm.road_at(segments[2:]) is None, 'a cross street is not the road ahead'
  assert bm.road_at(np.empty((0, 2, 2))) is None


def test_underlay_builds_each_tile_once_off_the_render_path_and_places_its_street_under_the_car():
  clock, reader = _Clock(), _Reader([_north_south_tile()])
  feed = _Feed(_fix(bearing=0.0, speed=0.0))
  underlay = bm.MapUnderlay(reader=reader, feed=feed, clock=clock)
  underlay.decorate = lambda anchor: 'drawn'
  (anchor, pose), = underlay.update()
  assert anchor.drawn == 'drawn' and reader.jobs == 1
  (road_class, line), = anchor.lines
  car = bm.to_car(line, *pose)
  assert road_class == STREET and np.abs(car[:, 1]).max() < 0.5, 'the street runs straight ahead'
  feed.fix = _fix(lat=LAT + 200.0 / 111_000, bearing=0.0, speed=0.0)
  for step in range(1, 4):
    clock.t = 100.0 + step
    (again, moved), = underlay.update()
  assert again is anchor and reader.jobs == 1, 'driving on never rebuilds a tile'
  assert moved[0] - pose[0] == pytest.approx(200.0, abs=2.0)


def test_underlay_reads_gps_at_10_hz_and_dead_reckons_between():
  clock = _Clock()
  feed = _Feed(_fix(bearing=90.0, speed=20.0, at=99.5))
  underlay = bm.MapUnderlay(reader=_Reader([_north_south_tile()]), feed=feed, clock=clock)
  (_, (n0, e0, bearing)), = underlay.update()
  assert bearing == pytest.approx(math.pi / 2)
  clock.t = 100.05
  (_, (n1, e1, _)), = underlay.update()
  assert feed.reads == 1 and e1 - e0 == pytest.approx(1.0, abs=0.01) and n1 == pytest.approx(n0)
  feed.fix = _fix(bearing=200.0, speed=0.3, at=100.2)
  clock.t = 100.2
  assert underlay.update()[0][1][2] == pytest.approx(math.pi / 2), 'a creeping bearing is noise'
  feed.fix = None
  clock.t = 100.4
  assert underlay.update() is None
  assert bm.MapUnderlay(reader=_Reader([]), feed=_Feed(_fix(bearing=None)), clock=_Clock()).update() is None


def test_gyro_turns_the_map_between_late_gps_bearings():
  clock, rate = _Clock(), [0.0]
  feed = _Feed(_fix(bearing=0.0, speed=10.0, at=100.0))
  underlay = bm.MapUnderlay(reader=_Reader([_north_south_tile()]), feed=feed, clock=clock, gyro=lambda: rate[0])
  assert underlay.update()[0][1][2] == pytest.approx(0.0)
  rate[0] = math.radians(20.0)
  for step in range(1, 11):
    clock.t = 100.0 + step * 0.1
    bearing = underlay.update()[0][1][2]
  assert 15.0 < math.degrees(bearing) <= 20.0, 'a right turn swings the heading with the car, not a second late'
  rate[0] = None
  clock.t = 101.1
  assert math.degrees(underlay.update()[0][1][2]) < 20.0, 'without the gyro, the GPS bearing pulls it back'


def test_far_tiles_are_not_placed():
  far = _north_south_tile(lat=LAT + 0.05)
  underlay = bm.MapUnderlay(reader=_Reader([far]), feed=_Feed(_fix(speed=0.0)), clock=_Clock())
  assert underlay.update() == []


def test_map_ops_draw_major_roads_last_and_alignment_eases_onto_the_model_road():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  line = np.array([(-50.0, 4.0), (0.0, 4.0), (60.0, 4.0)])
  anchor = bm.Anchor(0.0, 0.0, 1.0, ((MOTORWAY, line), (STREET, line + 20.0)), bm.segments_of([(MOTORWAY, line)]))
  cells = ber._map_cells(anchor)
  assert cells.layers[-1][0] == MOTORWAY, 'major roads draw last'
  fills = [(c, layer) for c, layer in cells.layers if c < ber.MAP_EDGE_KEY]
  curbs = [c for c, _ in cells.layers if c >= ber.MAP_EDGE_KEY]
  assert sum(len(layer) for _, layer in fills) == len(cells.centres) + 1, 'one strip per cell and class'
  assert sorted(curbs) == sorted(ber.MAP_EDGE_KEY + c for c, _ in fills), 'each class has its curb layer'
  assert cells.layers.index(next(x for x in cells.layers if x[0] < ber.MAP_EDGE_KEY)) == len(curbs), 'curbs under all asphalt'
  assert [key for *_, key in cells.calls] == [c for c, layer in cells.layers for _ in layer], 'flat calls keep the draw order'
  assert len(cells.cell_of) == len(cells.calls)
  view, _ = _renderer_with_scene()
  edge = np.ones_like(view.scene.grid)
  view.scene.edges = [edge * -5.0, edge * 5.0]
  for _ in range(200):
    lateral, turn = view._map_alignment(view.scene, [(anchor, (0.0, 0.0, 0.0))])
  assert lateral == pytest.approx(-4.0, abs=0.05) and abs(turn) < 1e-6


def test_map_lines_are_cut_into_cells_and_each_cells_pieces_join_into_one_strip():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  long_road = ber._densify(np.array([(0.0, 0.0), (450.0, 0.0)]), ber.MAP_CELL / 2)
  pieces = [long_road[lo:hi] for lo, hi in ber._cuts(long_road, ber.MAP_CELL)]
  assert len(pieces) >= 4 and all(np.ptp(p[:, 0]) <= ber.MAP_CELL + 1e-6 for p in pieces)
  assert pieces[0][0, 0] == 0.0 and pieces[-1][-1, 0] == 450.0
  assert all(a[-1].tolist() == b[0].tolist() for a, b in zip(pieces[:-1], pieces[1:], strict=True)), 'no gaps'
  bend = np.array([(x, 0.002 * max(x, 0.0) ** 2) for x in np.arange(-150.0, 150.0, 5.0)])
  cells = ber._map_cells(bm.Anchor(0.0, 0.0, 1.0, ((STREET, bend),), bm.segments_of([(STREET, bend)])))
  ends = [np.frombuffer((ctypes.c_float * (n * 2)).from_address(ptr), dtype=np.float32).reshape(-1, 2)
          for c, layer in cells.layers if c < ber.MAP_EDGE_KEY for _, (_, ptr, n) in layer]
  assert len(ends) >= 2
  tails = {tuple(np.round(v, 3)) for strip in ends for v in (strip[-2], strip[-1])}
  heads = [tuple(np.round(v, 3)) for strip in ends for v in (strip[0], strip[1])]
  assert sum(head in tails for head in heads) == 2 * (len(ends) - 1), 'pieces meet edge to edge on a curve'
  lines = [(STREET, np.array([(10.0, 10.0), (10.0, 60.0)])), (STREET, np.array([(30.0, 10.0), (30.0, 60.0)]))]
  cells = ber._map_cells(bm.Anchor(0.0, 0.0, 1.0, tuple(lines), bm.segments_of(lines)))
  ((_, layer),) = [x for x in cells.layers if x[0] < ber.MAP_EDGE_KEY]
  assert len(layer) == 1 and layer[0][1][2] == 2 * 2 + 2 + 2 * 2, 'two ribbons and a two-vertex bridge in one call'
  assert cells.radii[0] >= np.hypot(25.0, 25.0)


def test_the_route_near_the_car_is_cut_once_and_placed_like_a_tile():
  clock = _Clock()
  feed = _Feed(_fix(bearing=0.0, speed=0.0))
  underlay = bm.MapUnderlay(reader=_Reader([_north_south_tile()]), feed=feed, clock=clock)
  assert underlay.route(((LAT, LON), (LAT + 0.01, LON))) is None, 'nothing before the first fix'
  underlay.update()
  route = tuple((LAT + i * 0.002, LON) for i in range(-20, 21))  # 0.002 deg ~ 222 m: the car sits on it
  (anchor, pose) = underlay.route(route)
  (road_class, line), = anchor.lines
  assert road_class == bm.LINK and np.hypot(*line.T).max() < bm.ROUTE_REACH_M + 250.0, 'only the route near the car'
  car = bm.to_car(line, *pose)
  assert np.abs(car[:, 1]).max() < 1.0 and car[:, 0].min() < 0 < car[:, 0].max(), 'the route runs straight through the car'
  assert underlay.route(route)[0] is anchor, 'kept while the car stays close'
  feed.fix = _fix(lat=LAT + 800.0 / 111_000, bearing=0.0, speed=0.0)
  clock.t += 1.0
  underlay.update()
  assert underlay.route(route)[0] is not anchor, 'cut again once the car has moved on'
  assert underlay.route(()) is None


def test_map_matching_snaps_the_car_onto_its_road():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  far = np.array([(-50.0, 40.0), (60.0, 40.0)])  # 40 m to the side: beyond any GPS error
  near = np.array([(-50.0, 15.0), (60.0, 21.0)])  # 15 m right of the GPS fix and angled 3 degrees
  def placed(*lines):
    anchor = bm.Anchor(0.0, 0.0, 1.0, tuple((MOTORWAY, l) for l in lines), bm.segments_of([(MOTORWAY, l) for l in lines]))
    return [(anchor, (0.0, 0.0, 0.0))]
  view, _ = _renderer_with_scene()
  now = [0.0]
  view.clock = lambda: now[0]
  view.scene.v_ego = 10.0
  view.scene.edges = []
  view._map_alignment(view.scene, placed(far))
  assert not view._map_locked, 'no road near enough: not matched, so not shown'
  lateral, turn = view._map_alignment(view.scene, placed(far, near))
  assert view._map_locked, 'stopped or without a model road it still matches'
  y0 = 15.0 + 50.0 * 6.0 / 110.0
  assert turn == pytest.approx(-math.atan(6.0 / 110.0)) and lateral == pytest.approx(-ber.MAP_LANE_OFFSET - y0), \
    'the first match snaps: the car half a lane right of the road centre, turned to the road'
  edge = np.ones_like(view.scene.grid)
  view.scene.edges = [edge * -5.0, edge * 5.0]
  first = lateral
  for _ in range(round(ber.MAP_JUMP_CONFIRM_S / 0.05) - 1):
    now[0] += 0.05
    lateral, turn = view._map_alignment(view.scene, placed(np.array([(-50.0, 4.0), (60.0, 4.0)])))
    assert lateral == pytest.approx(first) and view._map_doubt, 'a match on another road waits, faded, until it repeats'
  for _ in range(300):
    now[0] += 0.05
    lateral, turn = view._map_alignment(view.scene, placed(np.array([(-50.0, 4.0), (60.0, 4.0)])))
  assert lateral == pytest.approx(-4.0, abs=0.05), 'with a model road, its centre picks the lane'
  view.scene.edges = []
  now[0] += 1.0
  lateral, _ = view._map_alignment(view.scene, placed(np.array([(-50.0, 4.0), (60.0, 4.0)])))
  assert lateral == pytest.approx(-4.0, abs=0.05), 'the edges dropping out keeps the camera match, not the GPS guess'
  now[0] += ber.MAP_CAMERA_HOLD_S
  for _ in range(300):
    lateral, _ = view._map_alignment(view.scene, placed(np.array([(-50.0, 4.0), (60.0, 4.0)])))
  assert lateral == pytest.approx(-ber.MAP_LANE_OFFSET - 4.0, abs=0.05), 'after the hold, the GPS guess again'
  now[0] += ber.MAP_LOCK_LOST_S + 0.1
  view._map_alignment(view.scene, placed(far))
  assert not view._map_locked, 'moving without a match for a while hides it again'


def test_traffic_controls_show_only_on_the_cars_own_road_one_per_intersection():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  from openpilot.starpilot.navigation.building_tiles import STOP_SIGN, TRAFFIC_SIGNALS, YIELD_SIGN
  road = np.array([(-50.0, 0.0), (99.0, 0.0)])         # straight ahead (north, east)
  side = np.array([(40.0, 3.0), (40.0, 60.0)])          # a side street off to the right
  anchor = bm.Anchor(0.0, 0.0, 1.0, ((STREET, road), (STREET, side)), bm.segments_of([(STREET, road), (STREET, side)]))
  controls = np.array([
    (TRAFFIC_SIGNALS, 45.0, 0.5),    # never draw a signal from map data
    (STOP_SIGN, 15.0, 0.5),          # never draw a stop sign from map data
    (STOP_SIGN, 45.0, 0.5),          # skipped stops cannot exhaust the marker budget
    (YIELD_SIGN, 60.0, 0.5),
    (YIELD_SIGN, 75.0, 1.0),         # one yield sign for the intersection
    (YIELD_SIGN, 40.0, 12.0),        # on a side street
    (YIELD_SIGN, 90.0, -1.0),
    (YIELD_SIGN, -10.0, 0.0),        # behind
  ], dtype=np.float32)
  mesh = SimpleNamespace(controls=controls)

  class Underlay:
    def buildings(self):
      return [(mesh, (0.0, 0.0, 0.0))]
  view, _ = _renderer_with_scene()
  view.scene.v_ego = 10.0
  view.scene.edges = []
  view._map_alignment(view.scene, [(anchor, (0.0, 0.0, 0.0))])
  view.map_underlay, view._map_vis, view._map_shift = Underlay(), 1.0, (0.0, 0.0)
  places = view._control_places(view.scene, view.view_config())
  assert [cls for cls, _, _, _ in places] == [YIELD_SIGN, YIELD_SIGN]
  assert places[0][1] == pytest.approx(60.0, abs=0.1) and len(places) == ber.CONTROL_MAX
  view.scene.stop_d = 52.0
  assert view._control_places(view.scene, view.view_config())[0][1] == 60.0, 'the mapped post stays put when the planned stop moves'
  view._map_vis = 0.0
  assert view._control_places(view.scene, view.view_config()) == [], 'not while the map is hidden'


def test_mapd_lane_count_is_per_direction():
  from openpilot.starpilot.ui.onroad_map import lanes_each_way
  assert lanes_each_way(SimpleNamespace(lanes=3, oneWay=True, tileLoaded=True)) == 3
  assert lanes_each_way(SimpleNamespace(lanes=5, oneWay=False, tileLoaded=True)) == 2, 'centre turn lane to neither'
  assert lanes_each_way(SimpleNamespace(lanes=0, oneWay=True, tileLoaded=True)) == 0
  assert lanes_each_way(SimpleNamespace(lanes=4, oneWay=True, tileLoaded=False)) == 0


def test_mapd_lanes_beyond_the_models_are_added_on_the_side_with_room():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  scene = view.scene
  ones = np.ones_like(scene.grid)
  scene.lanes = [ones * y for y in (-5.4, -1.8, 1.8, 5.4)]
  scene.lane_probs = np.array([0.6, 0.95, 0.95, 0.6])
  scene.edges = [ones * -7.0, ones * 14.0]           # room for two more lanes on one side only
  assert ber.BirdsEyeRenderer._map_lane_lines(scene, 3) == [], 'the model already shows three lanes'
  added = ber.BirdsEyeRenderer._map_lane_lines(scene, 5)
  assert [outer for _, outer in added] == [3, 3]
  assert [float(line[0]) for line, _ in added] == pytest.approx([9.0, 12.6])
  added = ber.BirdsEyeRenderer._map_lane_lines(scene, 8)
  assert len(added) == 2, 'never past the road edge, whatever the count says'
  scene.edges = []
  assert ber.BirdsEyeRenderer._map_lane_lines(scene, 5) == [], 'no edges: nowhere to put them'


def test_mapped_signal_is_never_drawn_even_with_a_green_notice(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_data import _nav_view
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import RECT
  from openpilot.starpilot.navigation.building_tiles import TRAFFIC_SIGNALS
  renderer, _ = _nav_view()
  reference = renderer._reference(RECT.height, renderer.config.x_max)
  renderer.scene.should_stop = False
  renderer._map_vis = 1.0
  monkeypatch.setattr(renderer, '_control_places', lambda *_: [(TRAFFIC_SIGNALS, 25.0, 3.0, 1)])
  for name in ('draw_rectangle', 'draw_rectangle_rounded'):
    monkeypatch.setattr(ber.rl, name, lambda *args: None)
  lamps = []
  monkeypatch.setattr(ber.rl, 'draw_circle_v', lambda pos, r, color: lamps.append((color.r, color.g, color.b)))
  renderer._traffic_controls(renderer.scene, RECT, reference.view)
  assert not lamps
  renderer.clock_ns = lambda: 100
  renderer._green_notice_until_ns = 101
  renderer._traffic_controls(renderer.scene, RECT, reference.view)
  assert not lamps
  renderer.clock_ns = lambda: 101
  renderer._traffic_controls(renderer.scene, RECT, reference.view)
  assert not lamps


def test_sparse_navigation_route_crossing_the_car_is_preserved():
  ax, ay = bm.world_xy(LAT, LON)
  anchor = bm.route_anchor(((LAT - 0.05, LON), (LAT + 0.05, LON)), ax, ay)
  (_, line), = anchor.lines
  assert line[0, 0] == pytest.approx(-bm.ROUTE_REACH_M)
  assert line[-1, 0] == pytest.approx(bm.ROUTE_REACH_M)


def test_sign_jitter_is_held_without_delaying_a_new_sign():
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  clock = _Clock()
  view.clock = clock
  assert view._sign_x('A', 140.) == 140.
  clock.t += 0.05
  assert view._sign_x('A', 141.5) == 140.
  assert view._sign_x('B', 155.) == 155.
  clock.t += 0.05
  assert 140. < view._sign_x('A', 148.) < 148.


def test_heading_eases_across_north():
  clock = _Clock()
  feed = _Feed(_fix(bearing=359.0))
  underlay = bm.MapUnderlay(reader=_Reader([_north_south_tile()]), feed=feed, clock=clock)
  underlay.update()
  feed.fix = _fix(bearing=1.0, at=100.2)
  clock.t = 100.2
  bearing = underlay.update()[0][1][2]
  assert 359.0 < math.degrees(bearing) < 360.0


def test_places_and_bus_stops_show_nearest_first_within_reach():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  from openpilot.starpilot.navigation import scenery as sc
  places = np.array([(sc.PLACE, 4, 40.0, 10.0), (sc.BUS_STOP, 0, 20.0, -6.0), (sc.PLACE, 4, 2.0, 5.0),
                     (sc.PLACE, 4, 60.0, 400.0)] + [(sc.PLACE, 4, 80.0 + i, 0.0) for i in range(10)], dtype=np.float32)
  labels = ("Cafe", "Main at First", "Behind", "Far side") + tuple(f"Shop {i}" for i in range(10))
  mesh = SimpleNamespace(controls=np.empty((0, 3), np.float32), scenery=SimpleNamespace(places=places, labels=labels))

  class Underlay:
    def buildings(self):
      return [(mesh, (0.0, 0.0, 0.0))]
  view, _ = _renderer_with_scene()
  view.map_underlay, view._map_vis, view._map_shift = Underlay(), 1.0, (0.0, 0.0)
  found = view._place_list(SimpleNamespace(x_max=200.0))
  assert [p[4] for p in found][:2] == ["Main at First", "Cafe"], "too close, behind or too far to the side are left out"
  assert len(found) == ber.PLACE_SIGNS
  view._map_vis = 0.0
  assert view._place_list(SimpleNamespace(x_max=200.0)) == []


def test_building_reader_logs_unreadable_tiles_and_decode_cost(tmp_path, monkeypatch):
  import time as _time
  from openpilot.starpilot.navigation.building_tiles import tile_path
  from openpilot.starpilot.navigation.road_tiles import TileKey
  from openpilot.starpilot.ui import birds_eye_map
  warnings, events = [], []
  monkeypatch.setattr(birds_eye_map, "_log_warning", lambda *args: warnings.append(args[0] % args[1:]))
  monkeypatch.setattr(birds_eye_map, "_log_event", lambda name, **values: events.append((name, values)))
  path = tile_path(tmp_path, TileKey(15, 1, 2))
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_bytes(b"not a tile")
  reader = birds_eye_map.BuildingReader(tmp_path)
  try:
    reader.want(((15, 1, 2),))
    deadline = _time.monotonic() + 5.0
    while not events and _time.monotonic() < deadline:
      _time.sleep(0.01)
  finally:
    reader.close()
  assert len(warnings) == 1 and warnings[0].startswith("3D view building tile (15, 1, 2) unreadable:")
  assert events == [("birds_eye_building_tiles", {"decoded": 0, "failed": 1, "slowest_ms": 0.0, "held": 0})]


def test_vehicle_motion_softens_small_gps_jumps_and_reacquires_after_gaps():
  clock = _Clock()
  feed = _Feed(_fix(bearing=0.0, speed=0.0))
  underlay = bm.MapUnderlay(reader=_Reader([_north_south_tile()]), feed=feed, clock=clock, gyro=lambda: 0.0)
  underlay.vehicle_speed = 5.0
  anchor, start = underlay.update()[0]
  feed.fix = _fix(lat=LAT + 8.0 / 111_000, bearing=0.0, speed=0.0, at=100.2)
  clock.t = 100.2
  _, pose = underlay.update()[0]
  assert 1.0 < pose[0] - start[0] < 1.6
  assert underlay.place(anchor) == pytest.approx(pose)
  clock.t = 101.0
  assert underlay.update()[0][1][0] - start[0] == pytest.approx(8.0, abs=0.1)


def test_a_far_gps_jump_slides_the_map_over_instead_of_snapping():
  clock = _Clock()
  feed = _Feed(_fix(bearing=0.0, speed=0.0))
  underlay = bm.MapUnderlay(reader=_Reader([_north_south_tile()]), feed=feed, clock=clock, gyro=lambda: 0.0)
  underlay.vehicle_speed = 0.0
  _, start = underlay.update()[0]
  feed.fix = _fix(lat=LAT + 27.0 / 111_000, bearing=0.0, speed=0.0, at=100.05)
  moves, last = [], 0.0
  for step in range(1, 220):
    clock.t = 100.0 + step * 0.05
    feed.fix = _fix(lat=LAT + 27.0 / 111_000, bearing=0.0, speed=0.0, at=clock.t)
    north = underlay.update()[0][1][0] - start[0]
    moves.append(north - last)
    last = north
  assert max(moves) <= bm.GPS_JUMP_SLEW_MPS * 0.05 * 1.05, 'never more than the slew rate in a frame'
  assert last == pytest.approx(27.0, abs=0.2), 'but it gets there'


def test_a_late_fix_does_not_hold_the_car_back():
  clock = _Clock()
  feed = _Feed(_fix(bearing=0.0, speed=10.0))
  underlay = bm.MapUnderlay(reader=_Reader([_north_south_tile()]), feed=feed, clock=clock, gyro=lambda: 0.0)
  underlay.vehicle_speed = 10.0
  _, start = underlay.update()[0]
  norths = []
  for step in range(1, 81):
    clock.t = 100.0 + step * 0.05
    norths.append(underlay.update()[0][1][0] - start[0])
  assert all(0.45 < b - a < 0.55 for a, b in zip(norths, norths[1:], strict=False)), 'no freeze or pull-back while the fix is late'
  assert norths[-1] == pytest.approx(40.0, abs=0.5)
  feed.fix = _fix(lat=LAT + 40.0 / 111_000, bearing=0.0, speed=10.0, at=104.0)
  clock.t = 104.05
  assert underlay.update()[0][1][0] - start[0] == pytest.approx(40.5, abs=0.6), 'the next fix lands where the car already is'


def test_weak_edges_preserve_bearing_and_turn_does_not_snap_to_cross_street():
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  scene = view.scene
  scene.edge_stds = np.array([2., 3.])
  scene.lane_probs = np.full(4, 0.12)
  line = np.array([(-20., -2.), (60., 6.)])
  anchor = bm.Anchor(0., 0., 1., ((MOTORWAY, line),), bm.segments_of([(MOTORWAY, line)]))
  view.clock = lambda: 1.
  shift = view._map_alignment(scene, [(anchor, (0., 0., 0.))])
  assert view._map_locked and shift[1] == 0.
  scene.edge_stds = np.array([0.1, 0.1])
  view.clock = lambda: 1.1
  assert view._map_alignment(scene, [(anchor, (0., 2., 0.03))]) == shift


def test_stationary_seed_needs_two_distinct_moving_courses_then_keeps_gyro():
  from openpilot.starpilot.ui.birds_eye_map import MapUnderlay
  import pytest
  now = 100.
  feed = _Feed(_fix(bearing=0., speed=0.))
  reader = SimpleNamespace(want=lambda keys: None, snapshot=lambda keys: {})
  u = MapUnderlay(reader=reader, feed=feed, clock=lambda: now, gyro=lambda: .18)
  u.vehicle_speed = 0.
  u.update()
  u.vehicle_speed = 2.
  now = 100.2
  feed.fix = _fix(bearing=140., speed=2., at=now)
  u.update()
  now = 100.4
  u.update()
  assert abs(u._bearing) < .2
  now = 100.6
  feed.fix = _fix(bearing=144., speed=2., at=now)
  u.update()
  assert math.degrees(u._bearing) == pytest.approx(144.)
  for i in range(3):
    now += .2
    feed.fix = _fix(bearing=0., speed=2., at=now)
    u.update()
  assert abs(math.degrees(u._bearing) - 144.) < 9.


def test_map_glides_onto_a_new_match_and_ignores_match_noise():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  now = [0.0]
  view.clock = lambda: now[0]
  view.scene.v_ego = 10.0
  edge = np.ones_like(view.scene.grid)
  view.scene.edges = [edge * -5.0, edge * 5.0]
  def align(y):
    anchor = bm.Anchor(0.0, 0.0, 1.0, ((MOTORWAY, np.array([(-50.0, y), (60.0, y)])),),
                       bm.segments_of([(MOTORWAY, np.array([(-50.0, y), (60.0, y)]))]))
    now[0] += 0.05
    return view._map_alignment(view.scene, [(anchor, (0.0, 0.0, 0.0))])
  for _ in range(200):
    lateral, _ = align(4.0)
  assert lateral == pytest.approx(-4.0, abs=0.05)
  assert align(4.03)[0] == lateral, 'match noise leaves the map still'
  steps = [lateral]
  for _ in range(100):
    steps.append(align(8.0)[0])
  assert max(abs(b - a) for a, b in zip(steps, steps[1:], strict=False)) <= ber.MAP_SHIFT_SPEED * 0.05 + 1e-9, 'no snap'
  assert steps[-1] == pytest.approx(-8.0, abs=0.05), 'a real correction is followed all the way'


def test_pose_matrices_match_pose_matrix():
  poses = [(10.0, -5.0, 0.3), (-200.0, 40.0, -2.5), (0.0, 0.0, 0.0)]
  got = bm.pose_matrices(poses, lateral=1.5, turn=0.1)
  for pose, m in zip(poses, got, strict=True):
    np.testing.assert_allclose(m, bm.pose_matrix(*pose, lateral=1.5, turn=0.1), atol=1e-12)


def test_map_follows_an_established_camera_road_quickly_and_survives_a_stall():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  now = [0.0]
  view.clock = lambda: now[0]
  view.scene.v_ego = 10.0
  edge = np.ones_like(view.scene.grid)
  view.scene.edges = [edge * -5.0, edge * 5.0]
  def align(y, dt=0.05):
    line = np.array([(-50.0, y), (60.0, y)])
    anchor = bm.Anchor(0.0, 0.0, 1.0, ((MOTORWAY, line),), bm.segments_of([(MOTORWAY, line)]))
    now[0] += dt
    return view._map_alignment(view.scene, [(anchor, (0.0, 0.0, 0.0))])[0]
  for _ in range(200):
    align(4.0)
  for _ in range(6):
    lateral = align(5.0)
  assert lateral == pytest.approx(-5.0, abs=0.1), 'a 1 m camera correction is followed within 0.3 s'
  before = align(15.0, dt=0.65)
  assert abs(before - lateral) <= ber.MAP_SHIFT_SPEED * 0.25 + 1e-9, 'a stalled frame does not let the map jump'
  view._camera_match_at = now[0]
  view.scene.edges = [edge * 50.0, edge * 60.0]
  held = align(15.0)
  view.scene.edges = [edge * -5.0, edge * 5.0]
  waited = 0.0
  while abs(align(15.0) - held) < 1e-9 and waited < 2.0:
    waited += 0.05
  assert ber.MAP_JUMP_CONFIRM_S - 0.1 <= waited < 2.0, 'a far match is only taken once it repeats'
  assert view._acquiring and abs(align(15.0) - held) <= ber.MAP_SHIFT_SPEED * 0.1 + 1e-9, 'then the map glides onto it'
  for _ in range(400):
    lateral = align(15.0)
  assert not view._acquiring and lateral == pytest.approx(-15.0, abs=0.06), 'acquiring ends once settled'


def test_a_doubtful_map_fades_but_stays_matched():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  now = [0.0]
  view.clock = lambda: now[0]
  view.map_underlay = SimpleNamespace(pose_error_m=0.5, fix_age_ms=100.)
  view._map_locked, view._map_vis = True, 1.0
  target = view._confirm_jump(view._map_shift, 'camera', now[0])
  assert target == (view._map_shift, 'camera') and not view._map_doubt
  view.map_underlay.pose_error_m = 20.
  view._confirm_jump(view._map_shift, 'camera', now[0])
  assert view._map_doubt, 'GPS far from wheel odometry'
  view.map_underlay.pose_error_m, view.map_underlay.fix_age_ms = 0.5, 1500.
  view._confirm_jump(view._map_shift, 'camera', now[0])
  assert view._map_doubt, 'a stale fix'
  assert ber.MAP_DOUBT_VIS < 1.


def test_map_is_matched_to_the_road_as_drawn():
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  view, _ = _renderer_with_scene()
  view.clock = lambda: 1.0
  scene = view.scene
  edges = [np.full_like(scene.grid, -3.0), np.full_like(scene.grid, 3.0)]
  arrays = (scene.grid, *scene.lanes, *edges, scene.lane_probs, scene.lane_stds, scene.edge_stds)
  view._road_shown = arrays, len(scene.lanes), len(edges), len(scene.lane_ystds), 0.95
  scene.edges = [np.full_like(scene.grid, -9.0), np.full_like(scene.grid, 9.0)]
  shown = view._shown_road(scene)
  np.testing.assert_array_equal(shown.edges[1], edges[1])
  view.clock = lambda: 5.0
  assert view._shown_road(scene) is scene, 'an old drawing is not used'


def _lane_feed(monkeypatch, **changes):
  from openpilot.cereal import custom
  from openpilot.starpilot.ui import onroad_map
  from openpilot.starpilot.ui.tests.test_onroad_map import FakeGpsMaster

  boot = [100_000_000_000]
  monkeypatch.setattr(onroad_map, 'boot_time_ns', lambda: boot[0])
  road = custom.MapdOut.new_message(sampleVersion=2, roadStatus='matchedNoLimit', gpsSource='external',
                                    gpsMonoTime=boot[0] - 100_000_000, computedMonoTime=boot[0] - 10_000_000,
                                    sourceGeneration=1, producerSession=1, wayId=42, waySelectionType='current',
                                    tileLoaded=True, lanes=5, directionalLanes=3, turnLanes='left||right', turnLanesAtNextJunction=True)
  for i, branch in enumerate(road.init('navigationBranches', 3)):
    branch.wayId, branch.angleDegrees, branch.distanceMeters = 50 + i, (i - 1) * 90, 65.
    branch.junctionLatitude, branch.junctionLongitude = LAT, LON
  for key, value in changes.items():
    setattr(road, key, value)
  sm = FakeGpsMaster()
  sm.put('gpsLocationExternal', onroad_map.time.monotonic_ns())
  sm.alive = {'mapdOut': True}
  sm.updated['mapdOut'] = sm.valid['mapdOut'] = True
  sm.logMonoTime['mapdOut'] = boot[0]
  sm.messages['mapdOut'] = road
  feed = onroad_map.MapFeed(sm)
  feed.read()
  return feed, boot, road


def test_lane_hints_use_the_same_fresh_match_and_fall_back_to_total(monkeypatch):
  from openpilot.selfdrive.ui.tests.test_birds_eye_data import _nav_view
  feed, boot, road = _lane_feed(monkeypatch, lanes=6, directionalLanes=4, turnLanes='left||none|right')
  view, _ = _nav_view()
  view.map_underlay = bm.MapUnderlay(feed=feed)
  scene = view.scene
  scene.edges[1][:] = 10.
  assert view._map_lanes() == 4
  assert len(view._map_lane_lines(scene, view._map_lanes())) == 1
  assert view.map_underlay.turn_lanes(65.) == ('left', '', '', 'right')
  assert view.map_underlay.turn_lanes(45.) == ()
  boot[0] += 251_000_000
  assert view._map_lanes() == 3
  assert view._map_lane_lines(scene, view._map_lanes()) == []
  assert view.map_underlay.turn_lanes(65.) == ()
  road.gpsMonoTime = road.computedMonoTime = feed.sm.logMonoTime['mapdOut'] = boot[0]
  road.wayId, road.directionalLanes, road.turnLanes = 43, 0, ''
  feed.read()
  assert (feed.lanes(), feed.turn_lanes(65.)) == (3, ())
  feed.sm.valid['mapdOut'] = False
  feed.read()
  assert feed.lanes() == 0


@pytest.mark.parametrize('changes, count', [
  ({'directionalLanes': 0}, 2), ({'directionalLanes': 5}, 2), ({'directionalLanes': 255}, 2),
  ({'tileLoaded': False}, 0), ({'wayId': 0}, 2), ({'roadStatus': 'noMatch'}, 2), ({'waySelectionType': 'extended'}, 2),
  ({'gpsMonoTime': 99_000_000_000}, 2), ({'sampleVersion': 1}, 2), ({'producerSession': 0}, 2),
  ({'turnLanesAtNextJunction': False}, 3), ({'waySelectionType': 'possible'}, 3), ({'turnLanes': 'left|right'}, 3),
  ({'turnLanes': 'left|bogus|right'}, 3), ({'turnLanes': 'right||left'}, 3), ({'turnLanes': 'left|through;right|'}, 3),
  ({'turnLanes': '||'}, 3), ({'navigationBranches': []}, 3), ({'oneWay': True, 'lanes': 3, 'directionalLanes': 2}, 3),
])
def test_lane_hints_reject_missing_or_conflicting_evidence(monkeypatch, changes, count):
  feed, _, _ = _lane_feed(monkeypatch, **changes)
  assert (feed.lanes(), feed.turn_lanes(65.)) == (count, ())


@pytest.mark.parametrize('count, tag, expected', [
  (2, 'left|through', ('left', 'straight')),
  (4, 'left|||right', ('left', '', '', 'right')),
  (0, 'left||right', ()),
])
def test_shared_center_lane_is_excluded_from_both_directions(monkeypatch, count, tag, expected):
  feed, boot, _ = _lane_feed(monkeypatch, wayId=1287386085, lanes=7, directionalLanes=count, turnLanes=tag)
  assert (feed.lanes(), feed.turn_lanes(65.)) == (count or 3, expected)
  boot[0] += 251_000_000
  assert (feed.lanes(), feed.turn_lanes(65.)) == (3, ())


@pytest.mark.parametrize('count, tag', [
  (2, ' ' * 90_000 + 'left|right'),
  (2, ' ' * 61 + 'left|right'),
  (5, (' ' * 64 + '|') * 4 + 'right'),
  (2, b'left|\xff'),
  (2, 'left|\x00right'),
], ids=['oversize', 'long-slot', 'long-tag', 'invalid-utf8', 'nul'])
def test_bad_turn_text_preserves_road_and_speed_evidence(monkeypatch, count, tag):
  feed, _, _ = _lane_feed(monkeypatch, lanes=7, directionalLanes=count, turnLanes=tag,
                          roadName='Main St', roadStatus='matchedLimit', speedLimit=13.)
  assert (feed.road_name(), feed.lanes(), feed.turn_lanes(65.)) == ('Main St', count, ())
  assert (feed._lane_frame.way_id, feed._lane_frame.speed_mps) == (42, 13.)


@pytest.mark.parametrize('key, value', [('junctionLatitude', LAT + .001), ('angleDegrees', 85.), ('distanceMeters', math.nan),
                                        ('wayId', 0), ('angleDegrees', -120.)])
def test_turn_lanes_require_one_matching_junction(monkeypatch, key, value):
  feed, boot, road = _lane_feed(monkeypatch, oneWay=True, lanes=3, directionalLanes=0, turnLanes='left|through|right')
  assert feed.turn_lanes(65.) == ('left', 'straight', 'right')
  setattr(road.navigationBranches[1], key, value)
  boot[0] += 1
  feed.sm.logMonoTime['mapdOut'] = boot[0]
  feed.read()
  assert feed.turn_lanes(65.) == ()


def test_turn_lane_arrows_preserve_slots_and_navigation_priority(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_data import _nav, _nav_view
  feed, _, _ = _lane_feed(monkeypatch)
  view, reference = _nav_view()
  view.map_underlay = bm.MapUnderlay(feed=feed)
  scene = view.scene
  scene.edges = [np.full_like(scene.grid, y) for y in (-5.4, 5.4)]
  view.navigation = _nav(65.)
  monkeypatch.setattr(ber, '_arrow', lambda x, y, heading, bend, length, rgba: [(x, y, bend, rgba[-1])])
  main, left, right = view._nav_arrows(scene, reference)
  assert main[2:] == (ber.nav_bend('right'), 215)
  x = 65. + ber.EGO_FRONT - 30. - ber.NAV_LANE_LENGTH / 2
  assert left == pytest.approx((x, -3.6, ber.nav_bend('left'), 60))
  assert right == pytest.approx((x, 3.6, ber.nav_bend('right'), 60))
  view.navigation = _nav(65., lanes=((False, ('straight',), ''), (True, ('right',), 'right'), (False, ('right',), '')))
  assert [op[-1] for op in view._nav_arrows(scene, reference)] == [215, 60, 215, 60]
  view.navigation = _nav(65., lanes=((True, ('right',), ''),))
  assert view._nav_arrows(scene, reference) == [main]


def test_turn_lane_arrows_require_vision_and_navigation_agreement(monkeypatch):
  from dataclasses import replace
  from openpilot.selfdrive.ui.tests.test_birds_eye_data import _nav, _nav_view
  feed, boot, _ = _lane_feed(monkeypatch, turnLanes='left|none|none')
  view, reference = _nav_view()
  view.map_underlay = bm.MapUnderlay(feed=feed)
  scene = view.scene
  scene.edges = [np.full_like(scene.grid, y) for y in (-5.4, 5.4)]
  nav = _nav(65., 'left')

  def faint(scene, nav):
    view.navigation = nav
    return [op for op in view._nav_arrows(scene, reference) if op[-1].a < 100]

  assert faint(scene, nav)
  for other in (_nav(65.), _nav(45., 'left'), _nav(65., 'left', 'continue'), _nav(65., 'left', arrived=True),
                replace(nav, distance_known=False), None):
    assert not faint(scene, other)
  for weak in (replace(scene, valid=False), replace(scene, lane_probs=[.5, .49, .9, .5]),
               replace(scene, lane_probs=[.5, .9, math.nan, .5]), replace(scene, edge_stds=[.2, .9]),
               replace(scene, edges=[]), replace(scene, lanes=[]), replace(scene, draw_distance=40.),
               replace(scene, lanes=[line * .65 for line in scene.lanes]), replace(scene, edges=[edge * 1.3 for edge in scene.edges]),
               replace(scene, lane_ystds=[np.full_like(scene.grid, 1.5)] * 4)):
    assert not faint(weak, nav)
  boot[0] += 300_000_000
  assert not faint(scene, nav)


def test_lane_hints_drop_on_transport_loss_and_reordered_way(monkeypatch):
  feed, _, road = _lane_feed(monkeypatch)
  assert feed.turn_lanes(65.)
  feed.sm.alive['mapdOut'] = False
  assert (feed.lanes(), feed.turn_lanes(65.)) == (2, ())
  feed.sm.alive['mapdOut'] = True
  feed.sm.logMonoTime['mapdOut'] -= 1
  road.wayId = 71
  feed.read()
  assert (feed.lanes(), feed.turn_lanes(65.)) == (2, ())


def test_directional_lines_require_confident_inner_lines_and_clip_at_edges():
  from openpilot.selfdrive.ui.tests.test_birds_eye_data import _nav_view
  view, _ = _nav_view()
  scene = view.scene
  scene.edges[1][:] = np.where(scene.grid < 30., 11., 9.)
  scene.lane_probs[1:3] = .5
  [(line, outer)] = view._map_lane_lines(scene, 4)
  assert outer == 3 and np.isnan(line[scene.grid >= 30.]).all()
  assert np.isfinite(line[(scene.grid > 0.) & (scene.grid < 30.)]).all()
  for prob in (.49, math.nan):
    scene.lane_probs[1] = prob
    assert not view._map_lane_lines(scene, 4)
  scene.lane_probs[1] = .5
  for width in (2.5, 5.):
    scene.lanes[1][:], scene.lanes[2][:] = -width / 2, width / 2
    assert not view._map_lane_lines(scene, 4)


def test_split_road_is_merged_onto_one_centre_line():
  from openpilot.starpilot.ui.birds_eye_map import MAJOR, STREET, merge_carriageways
  north = np.linspace(0.0, 200.0, 21)
  up = np.stack((north, np.full_like(north, -6.0)), axis=1)
  down = np.stack((north[::-1], np.full_like(north, 6.0)), axis=1)
  cross = np.array([[100.0, -60.0], [100.0, -6.0]])
  far = np.stack((north, np.full_like(north, 300.0)), axis=1)
  out = merge_carriageways([(MAJOR, up), (MAJOR, down), (STREET, cross), (MAJOR, far)])
  middle = lambda line: line[(line[:, 0] > 40) & (line[:, 0] < 160)]
  assert np.all(np.abs(middle(out[0][1])[:, 1]) < 0.5)
  assert np.all(np.abs(middle(out[1][1])[:, 1]) < 0.5)
  assert np.allclose(out[2][1][0], cross[0])
  assert abs(out[2][1][-1][1]) < 0.5
  assert np.allclose(out[3][1][:, 1], 300.0)


def test_one_way_pair_far_apart_is_left_alone():
  from openpilot.starpilot.ui.birds_eye_map import MAJOR, merge_carriageways
  north = np.linspace(0.0, 200.0, 21)
  up = np.stack((north, np.full_like(north, -30.0)), axis=1)
  down = np.stack((north[::-1], np.full_like(north, 30.0)), axis=1)
  out = merge_carriageways([(MAJOR, up), (MAJOR, down)])
  assert np.allclose(out[0][1][:, 1], -30.0) and np.allclose(out[1][1][:, 1], 30.0)


def _l_building():
  from openpilot.starpilot.navigation import building_tiles as bt
  from openpilot.starpilot.navigation.road_tiles import TileKey
  ring = np.array([[0, 0], [60, 0], [60, 20], [20, 20], [20, 60], [0, 60]], dtype=np.float32)
  mesh = bm.building_mesh(bt.BuildingTile(TileKey(15, 9082, 11975), ring, np.array([0, len(ring)]), np.array([7]), np.array([2])))
  return mesh, mesh.bounds[0, 3] / 60.


def test_points_inside_a_concave_footprint_are_found_with_the_map_as_drawn():
  mesh, k = _l_building()
  pose = (0.0, 0.0, 0.0)
  solid, notch, away = (-10 * k, 40 * k), (-40 * k, 40 * k), (5., -5.)
  assert bm.in_buildings([(mesh, pose)], [solid, notch, away]) == [True, False, False]
  assert bm.in_buildings([(mesh, pose)], [(solid[0], solid[1] + 3.)], lateral=3.) == [True], 'the map shift moves the buildings'
  assert bm.in_buildings([], [solid]) == [False]


def test_ego_inside_a_building_fades_the_map_and_hides_its_buildings():
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _renderer_with_scene
  mesh, k = _l_building()
  view, _ = _renderer_with_scene()
  now = [10.0]
  view.clock = lambda: now[0]
  view.map_underlay = SimpleNamespace(buildings=lambda: [(mesh, (-10 * k, 40 * k, 0.0))], pose_error_m=0.5, fix_age_ms=100.)
  view._map_vis, view._map_locked = 1.0, True
  view._check_buildings(now[0])
  assert view._ego_in_building and view._map_doubt is False
  view._confirm_jump(view._map_shift, 'camera', now[0])
  assert view._map_doubt, 'the map is off: it fades'
  view._buildings(None)
  now[0] += ber.BUILDING_HOLD_S + 0.1
  view.map_underlay.buildings = lambda: [(mesh, (500., 500., 0.0))]
  view._check_buildings(now[0])
  view._confirm_jump(view._map_shift, 'camera', now[0])
  assert not view._ego_in_building and not view._map_doubt
