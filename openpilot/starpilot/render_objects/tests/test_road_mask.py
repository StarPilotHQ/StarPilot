from types import SimpleNamespace

import numpy as np

from openpilot.starpilot.render_objects import road_mask
from openpilot.starpilot.render_objects.lanes import fit_road
from openpilot.starpilot.render_objects.road_mask import DRIVABLE, LINE, UNSEEN, RecordedMasks, RoadMask, edges_at

XS, YS = RecordedMasks.XS, RecordedMasks.YS


def _mask(left, right, stamp=0):
  codes = np.zeros((len(XS), len(YS)), np.uint8)
  codes[:, (YS >= left) & (YS <= right)] = DRIVABLE
  codes[:, np.abs(YS - 1.75) < 0.1] |= LINE
  return RoadMask(XS, YS, codes, stamp)


def test_the_pavement_band_around_the_car_gives_the_edges():
  left, right = edges_at(_mask(-5.3, 8.6), 12., 0.)
  assert abs(left + 5.3) < 0.06 and abs(right - 8.6) < 0.06, 'painted lines inside the pavement do not split it'
  assert edges_at(_mask(2., 8.), 12., 0.) is None, 'the car is not on that pavement'
  assert edges_at(_mask(-12., 12.), 12., 0.) is None, 'pavement running off the mask has no seen edge'
  unseen = _mask(-5., 5.)
  unseen.codes[:] = UNSEEN
  assert edges_at(unseen, 12., 0.) is None


def test_the_mask_bounds_an_unpainted_street_when_the_model_edges_are_unsure():
  grid = np.linspace(0., 100., 101)
  scene = SimpleNamespace(valid=True, grid=grid, lanes=[np.full_like(grid, y) for y in (-5.4, -1.8, 1.8, 5.4)],
                          lane_probs=np.array([.1, .1, .1, .1]), edges=[np.full_like(grid, y) for y in (-9., 9.)],
                          edge_stds=np.array([2., 2.]), path=np.zeros_like(grid))
  assert fit_road(scene).source == 'path'
  road = fit_road(scene, mask=_mask(-5.25, 5.25))
  assert road.source == 'mask_path' and (road.left, road.right) == (1, 1) and abs(road.width - 3.5) < 0.05


def test_recorded_masks_play_back_and_the_source_is_off_by_default(tmp_path):
  path = tmp_path / 'masks.npz'
  np.savez_compressed(path, a=np.stack([_mask(-3., 3.).codes, _mask(-6., 6.).codes]))
  now = [0]
  recorded = RecordedMasks(str(path), clock=lambda: now[0])
  first = recorded.latest()
  now[0] = 100_000_000
  second = recorded.latest()
  assert edges_at(first, 12., 0.)[1] < edges_at(second, 12., 0.)[1] and second.stamp_ns == now[0]
  assert road_mask.fresh(second, now[0] + 200_000_000) and not road_mask.fresh(second, now[0] + 400_000_000)
  assert road_mask.source({}) is None
  assert isinstance(road_mask.source({'STARPILOT_ROAD_MASK': f'recorded:{path}'}), RecordedMasks)
  assert road_mask.source({'STARPILOT_ROAD_MASK': 'recorded:/no/such/file.npz'}) is None
