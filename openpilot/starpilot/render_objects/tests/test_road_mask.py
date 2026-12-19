from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.starpilot.render_objects import road_mask
from openpilot.starpilot.render_objects.geometry import Camera
from openpilot.starpilot.render_objects.lanes import fit_road
from openpilot.starpilot.render_objects.road_mask import DRIVABLE, LINE, UNSEEN, PhoneGrid, RecordedMasks, RoadMask, edges_at, phone_letterbox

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


def test_recorded_masks_play_back_and_the_phone_is_the_default_source(tmp_path):
  path = tmp_path / 'masks.npz'
  np.savez_compressed(path, a=np.stack([_mask(-3., 3.).codes, _mask(-6., 6.).codes]))
  now = [0]
  recorded = RecordedMasks(str(path), clock=lambda: now[0])
  first = recorded.latest()
  now[0] = 100_000_000
  second = recorded.latest()
  assert edges_at(first, 12., 0.)[1] < edges_at(second, 12., 0.)[1] and second.stamp_ns == now[0]
  assert road_mask.fresh(second, now[0] + 500_000_000) and not road_mask.fresh(second, now[0] + 700_000_000)
  assert isinstance(road_mask.source({}), road_mask.PublishedMasks)
  assert isinstance(road_mask.source({'STARPILOT_ROAD_MASK': f'recorded:{path}'}), RecordedMasks)
  assert road_mask.source({'STARPILOT_ROAD_MASK': 'recorded:/no/such/file.npz'}) is None


def _phone_output(camera, size, left, right, line_y):
  """A letterboxed phone output for a road from left to right: padding reads as road, so a missed un-letterbox shows."""
  scale, pad_x, pad_y = phone_letterbox(camera.width, camera.height, size)
  r, c = np.mgrid[0:size, 0:size] + 0.5
  u, v = (c - pad_x) / scale, (r - pad_y) / scale
  inside = (u >= 0) & (u < camera.width) & (v >= 0) & (v < camera.height)
  rays = np.einsum('ij,rcj->rci', camera.rotation, np.stack(((u - camera.cx) / camera.f, (v - camera.cy) / camera.f,
                                                             np.ones_like(u)), -1))
  down = rays[..., 2] > 1e-3
  y = np.where(down, camera.height_m / np.where(down, rays[..., 2], 1.) * rays[..., 1], np.inf)
  road = np.where(inside, down & (y >= left) & (y <= right), True)
  line = np.where(inside, down & (np.abs(y - line_y) < 0.12), True)
  def as_output(on):
    return np.stack((np.where(on, -2., 3.), np.where(on, 1., -1.)))[None].astype(np.float32)
  return as_output(road), as_output(line)


@pytest.mark.parametrize('size', [320, 640])
def test_a_letterboxed_phone_mask_lands_on_the_camera_frame(size):
  camera = Camera(1344, 760, (0., 0.02, 0.))
  scale, pad_x, pad_y = phone_letterbox(1344, 760, size)
  assert pad_x == 0 and pad_y == round((size - 760 * scale) / 2 - 0.1) > 0
  drive, lines = _phone_output(camera, size, -1.8, 5.2, 1.75)
  mask = PhoneGrid(camera, size).mask(drive, lines, 7, 0.8)
  assert mask.stamp_ns == 7 and mask.confidence == 0.8
  tol = 0.15 if size == 640 else 0.25
  for x in (10., 15., 20.):
    left, right = edges_at(mask, x, 0.)
    assert abs(left + 1.8) < tol and abs(right - 5.2) < tol, (x, left, right)
  marked = mask.ys[(mask.codes != UNSEEN).all(axis=0) & ((mask.codes & LINE) > 0).any(axis=0)]
  assert len(marked) and np.all(np.abs(marked - 1.75) < tol + 0.12)
  assert (mask.codes[:, np.abs(mask.ys) > 9.5] == UNSEEN).any(), 'cells outside the camera view are unseen'


def test_a_phone_output_of_the_wrong_shape_is_dropped():
  grid = PhoneGrid(Camera(1344, 760), 320)
  good = np.zeros((1, 2, 320, 320), np.float32)
  assert grid.mask(np.zeros((1, 2, 640, 640), np.float32), good, 0) is None
  assert grid.mask(good, good.ravel(), 0) is not None
  with pytest.raises(ValueError):
    PhoneGrid(Camera(1344, 760), 416)
