import pytest

from openpilot.starpilot.lateral.auto_lane_change import auto_evidence
from openpilot.starpilot.lateral.tests.test_auto_lane_change import line, model, submaster
from openpilot.starpilot.navigation.lane_change import divided_road, marked_lane
from openpilot.starpilot.navigation.tests.test_notification_map import BOOT, NOW, packet


@pytest.mark.parametrize('field,value', [('tileLoaded', False), ('oneWay', False), ('lanes', 1), ('directionalLanes', 0), ('roadStatus', 'unknown'),
                                         ('waySelectionType', 'predicted'), ('gpsMonoTime', BOOT - 600_000_000)])
def test_multilane_road_match(field, value):
  sm = submaster(NOW)
  assert not divided_road(sm, BOOT)
  sm.values['mapdOut'] = road = packet(oneWay=True, lanes=3, directionalLanes=3).mapdOut
  sm.alive['mapdOut'] = sm.valid['mapdOut'] = True
  sm.logMonoTime['mapdOut'] = BOOT
  assert divided_road(sm, BOOT)
  assert not divided_road(sm, BOOT + 300_000_000)
  setattr(road, field, value)
  assert not divided_road(sm, BOOT)


@pytest.mark.parametrize('side,outer,inner,edge', [(-1, 0, 1, 0), (1, 3, 2, 1)])
def test_adjacent_markings_and_road_edge(side, outer, inner, edge):
  frame = model()
  def available():
    return (auto_evidence(submaster(NOW), frame, side, 3., now_mono_ns=NOW, now_boot_ns=frame.timestampEof,
                          model_valid=True, vehicle_capable=True) and marked_lane(frame, side, 3.))
  assert available()
  for idx in (inner, outer):
    frame.laneLineProbs[idx] = .1
    assert not available()
    frame.laneLineProbs[idx] = .95
  frame.roadEdges[edge].y[8] = side * 2.5
  assert not available()
  frame.roadEdges[edge] = line(side * 3.)
  assert not available()
  frame.roadEdges[edge] = line(side * 10.)
  frame.laneLines[outer] = line(-side * 2.)
  assert not available()
