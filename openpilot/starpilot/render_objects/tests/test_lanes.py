import math
from types import SimpleNamespace

import numpy as np

from openpilot.starpilot.render_objects.lanes import SWITCH_S, LaneFusion, fit_road

GRID = np.linspace(0., 100., 101)


def _scene(lines=(-5.4, -1.8, 1.8, 5.4), probs=(0.6, 0.9, 0.9, 0.6), edges=(-9.0, 9.0), stds=(0.4, 0.4), path=None):
  return SimpleNamespace(valid=True, grid=GRID, lanes=[np.full_like(GRID, y) for y in lines], lane_probs=np.array(probs),
                         edges=[np.full_like(GRID, y) for y in edges], edge_stds=np.array(stds),
                         path=None if path is None else np.full_like(GRID, path))


def test_the_road_is_counted_from_the_model_edges():
  road = fit_road(_scene(edges=(-9.0, 9.0)))
  assert road.source == 'edges' and road.width == 3.6 and (road.left, road.right) == (2, 2) and road.lanes == 5
  road = fit_road(_scene(edges=(-5.6, 5.6)))
  assert road.lanes == 3


def test_unsure_edges_leave_the_lane_count_open_and_a_missing_ego_lane_fits_nothing():
  road = fit_road(_scene(stds=(2.0, 2.0)), map_lanes=3)
  assert road.source == 'map' and road.lanes is None
  assert fit_road(_scene(probs=(0.6, 0.2, 0.9, 0.6))) is None


def test_range_noise_does_not_move_a_car_between_lanes():
  fusion, road = LaneFusion(), fit_road(_scene())
  rng = np.random.default_rng(1)
  for k in range(100):
    y = 3.6 + 0.9 * math.sin(k) + rng.normal(0., 0.3)
    lanes = fusion.update([(7, 25., y, 0., (0., 0.))], road, k * 0.05)
  assert lanes[7].index == 1 and lanes[7].switches == 0


def test_a_real_lane_change_is_followed_after_it_holds():
  fusion, road = LaneFusion(), fit_road(_scene())
  for k in range(20):
    fusion.update([(7, 25., 0.1, 0., (10., 0.))], road, k * 0.05)
  t, changed = 1.0, None
  while t < 3.0:
    lane = fusion.update([(7, 25., 3.6, 0., (10., 0.))], road, t)[7]
    if lane.index == 1 and changed is None:
      changed = t
    t += 0.05
  assert changed is not None and SWITCH_S - 1e-6 <= changed - 1.0 <= SWITCH_S + 0.1


def test_oncoming_traffic_marks_its_lane_for_the_cars_queued_in_it():
  fusion, road = LaneFusion(), fit_road(_scene())
  for k in range(10):
    lanes = fusion.update([(1, 40. - k, -3.6, math.pi, (-8., 0.)), (2, 30., 3.6, 0., (8., 0.))], road, k * 0.05)
  assert lanes[1].oncoming and not lanes[2].oncoming and lanes[2].same
  lanes = fusion.update([(3, 20., -3.5, 0., (0., 0.))], road, 1.0)
  assert lanes[3].oncoming, 'a stopped car in a lane oncoming traffic just used is oncoming too'


def test_placing_keeps_the_first_position_then_holds_it_steady_in_its_lane():
  fusion, road = LaneFusion(), fit_road(_scene())
  lanes = fusion.update([(5, 20., 4.1, 0.2, (9., 0.))], road, 0.)
  y, h = fusion.place(20., 4.1, 0.2, lanes[5])
  assert abs(y - 4.1) < 1e-9 and abs(h) < 0.2, 'drawn where seen, turned toward the lane direction'
  ys = []
  for k in range(1, 40):
    seen = 3.6 + (0.6 if k % 2 else -0.6)
    lanes = fusion.update([(5, 20., seen, 0., (9., 0.))], road, k * 0.05)
    ys.append(fusion.place(20., seen, 0., lanes[5])[0])
  assert max(ys[-10:]) - min(ys[-10:]) < 0.25, 'sightings bouncing 1.2 m across the lane are drawn within a quarter metre'
  _, parked = fusion.place(20., 3.6, 0.3, fusion.update([(6, 20., 3.6, 0.3, (0., 0.))], road, 3.0)[6])
  assert parked == 0.3, 'a still car keeps its own facing'


def test_an_unpainted_street_is_split_from_its_edges_around_the_path():
  weak = (0.6, 0.1, 0.1, 0.6)
  road = fit_road(_scene(probs=weak, edges=(-5.25, 5.25), path=0.))
  assert road.source == 'edges_path' and road.confidence < 1. and road.width == 3.5 and (road.left, road.right) == (1, 1)
  road = fit_road(_scene(probs=weak, edges=(-1.75, 5.25), path=0.), map_lanes=1)
  assert (road.left, road.right) == (0, 1) and abs(road.width - 3.5) < 1e-9
  road = fit_road(_scene(probs=weak, stds=(2., 2.), path=0.3))
  assert road.source == 'path' and road.lanes is None and road.centre_at(20.) == 0.3


def test_a_car_on_an_unpainted_street_keeps_its_lane():
  fusion = LaneFusion()
  road = fit_road(_scene(probs=(0.6, 0.1, 0.1, 0.6), edges=(-5.25, 5.25), path=0.))
  rng = np.random.default_rng(2)
  for k in range(60):
    lanes = fusion.update([(4, 20., -3.5 + rng.normal(0., 0.5), math.pi, (-6., 0.))], road, k * 0.05)
  assert lanes[4].index == -1 and lanes[4].switches == 0 and lanes[4].oncoming


def test_a_car_alongside_keeps_its_lane_and_one_past_the_road_edge_is_left_alone():
  fusion, road = LaneFusion(), fit_road(_scene(edges=(-5.6, 5.6)))
  for k in range(18):
    lanes = fusion.update([(1, 12. - k, 3.6, 0., (0., 0.)), (2, 10., 9.5, 0.4, (0., 0.))], road, k * 0.05)
  assert lanes[1].index == 1 and not lanes[1].offroad, 'still in its lane as it draws alongside'
  assert lanes[2].offroad and fusion.place(10., 9.5, 0.4, lanes[2]) == (9.5, 0.4)


def test_a_frame_without_a_road_fit_keeps_the_last_road_briefly():
  fusion, road = LaneFusion(), fit_road(_scene())
  fusion.update([(1, 20., 3.6, 0., (0., 0.))], road, 0.)
  assert 1 in fusion.update([(1, 20., 3.6, 0., (0., 0.))], None, 0.3)
  assert not fusion.update([(1, 20., 3.6, 0., (0., 0.))], None, 0.9)
