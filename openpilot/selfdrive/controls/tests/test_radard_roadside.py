from types import SimpleNamespace as NS

import numpy as np
import pytest

from openpilot.selfdrive.controls.radard import KalmanParams, Track, get_lead, model_path, road_edges

XS = np.linspace(0., 80., 33)
RIGHT_TURN = (XS, .0037 * XS ** 2)
V_EGO = 10.3


def track(identifier, d, y, speed):
  item = Track(identifier, speed, KalmanParams(.05))
  item.update(d, y, speed - V_EGO, speed)
  return item


def lead(tracks, path=RIGHT_TURN, speed=7.5, edges=None):
  model = NS(x=[42.4] * 6, y=[9.] * 6, v=[speed] * 6, a=[0.] * 6, xStd=[3.] * 6, yStd=[1.] * 6, vStd=[2.] * 6, aStd=[1.] * 6)
  return get_lead(V_EGO, True, {item.identifier: item for item in tracks}, model, V_EGO, .65, low_speed_override=False, match_path=path, edges=edges)


def test_moving_car_is_not_matched_to_a_roadside_sign():
  found = lead([track(631, 33.3, -8.4, .1)])
  assert found['present'] and not found['radar'] and found['vLead'] == pytest.approx(7.5)


def test_moving_radar_track_still_wins():
  assert lead([track(631, 33.3, -8.4, .1), track(628, 41., -9., 7.4)])['radarTrackId'] == 628


@pytest.mark.parametrize('item, path, speed', [
  (track(1, 33.3, -4.5, .1), RIGHT_TURN, 7.5),
  (track(1, 33.3, -8.4, .1), RIGHT_TURN, 2.),
  (track(1, 33.3, -8.4, .1), None, 7.5),
  (track(1, 33.3, -8.4, .1), (XS[:5], RIGHT_TURN[1][:5]), 7.5),
  (track(1, 33.3, -8.4, 2.), RIGHT_TURN, 7.5),
])
def test_stopped_cars_that_may_matter_keep_their_radar_match(item, path, speed):
  assert lead([item], path, speed)['radar']


@pytest.mark.parametrize('y, edge, matched', [(-6.5, 5., False), (-6.5, 6., True), (-6., 4., True)])
def test_object_past_the_road_edge_needs_less_path_room(y, edge, matched):
  edges = XS, np.full_like(XS, -4.), np.full_like(XS, edge)
  assert lead([track(1, 33.3, y, .1)], edges=edges)['radar'] == matched


def test_an_unsure_road_edge_is_not_used():
  model = NS(roadEdges=[NS(x=XS.tolist(), y=[y] * len(XS)) for y in (-4., 5.)], roadEdgeStds=[2., .3])
  assert not lead([track(1, 33.3, -6.5, .1)], edges=road_edges(model))['radar']
  model.roadEdgeStds = [.3, 2.]
  assert lead([track(1, 33.3, -6.5, .1)], edges=road_edges(model))['radar']


def test_a_plan_that_curls_back_counts_until_it_turns():
  position = NS(x=[0., 20., 36., 34.], y=[0., 1., 6., 9.])
  assert model_path(NS(position=position)) is None
  x, y = model_path(NS(position=position), until_turned=True)
  assert x.tolist() == [0., 20., 36.] and y.tolist() == [0., 1., 6.]
