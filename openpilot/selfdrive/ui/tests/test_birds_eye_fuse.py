import numpy as np
import pytest

from openpilot.selfdrive.ui.onroad import birds_eye_fuse as bef

GRID = np.arange(0.0, 201.0, 2.0)


def _segments(x, y):
  points = np.stack((x, y), axis=1)
  return np.stack((points[:-1], points[1:]), axis=1)


def test_the_map_centre_follows_its_road_past_a_cross_street():
  x = np.arange(-20.0, 260.0, 6.0)
  road = _segments(x, 0.001 * np.maximum(x, 0) ** 2)
  cross = _segments(np.full(5, 95.0), np.linspace(-40, 40, 5))
  xs, ys = bef.map_centre(np.concatenate((road, cross)), 200.0)
  assert xs[-1] >= 150.0
  assert ys == pytest.approx(0.001 * xs ** 2, abs=0.2)


def test_far_lines_follow_the_map_and_near_lines_stay_the_models():
  centre = np.where(GRID > 90.0, 0.02 * (GRID - 90.0) ** 2, 0.0)
  line = centre + 1.8
  road = (GRID, np.full(GRID.shape, 3.0))
  along = bef.extension(GRID, centre, road, 80.0)
  out = bef.blend(GRID, line, centre, along, 80.0, 1.0)
  near = GRID <= 80.0 - bef.BLEND
  assert out[near] == pytest.approx(line[near])
  assert out[GRID >= 80.0] == pytest.approx(1.8)


def test_a_map_road_that_disagrees_is_ignored():
  assert bef.extension(GRID, np.zeros(GRID.shape), (GRID, 0.3 * GRID), 60.0) is None


def test_lines_end_where_the_map_road_does():
  road = (GRID[GRID <= 120.0], np.zeros(np.count_nonzero(GRID <= 120.0)))
  along = bef.extension(GRID, np.zeros(GRID.shape), road, 60.0)
  out = bef.blend(GRID, np.full(GRID.shape, 1.8), np.zeros(GRID.shape), along, 60.0, 1.0)
  assert np.isfinite(out[GRID <= 120.0]).all() and np.isnan(out[GRID > 121.0]).all()


@pytest.mark.parametrize("amount", [0.0, 0.5, 0.95, 1.0])
def test_fused_lines_match_individual_lanes_and_edges(amount):
  centre = GRID * 0.01
  along = np.where(GRID <= 150, centre + 0.5, np.nan)
  lines = [centre + offset for offset in (-5, -2, 2, 5, -7, 7)]
  lines[0][:] = np.nan
  lines[1][GRID > 110] = np.nan
  lines[4][::4] = np.nan
  expected = [bef.blend(GRID, line, centre, along, 65, amount) for line in lines]
  np.testing.assert_array_equal(bef.blend_lines(GRID, lines, centre, along, 65, amount), expected)


def test_dense_and_sparse_paths_select_the_same_road():
  x = np.arange(-10., 300., 10.)
  road = _segments(x, x * 0.025)
  sparse = bef.map_centre(road, 250.)
  dense = bef.map_centre(np.tile(road, (100, 1, 1)), 250.)
  assert sparse is not None
  np.testing.assert_array_equal(dense, sparse)
