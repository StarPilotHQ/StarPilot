import math
import random

import numpy as np
import pytest

from openpilot.starpilot.navigation import route_engine
from openpilot.starpilot.navigation.route_engine import NavigationRoute, project


def _make_route(coords):
  return NavigationRoute({
    'distance': 10000., 'duration': 600., 'geometry': {'coordinates': coords},
    'legs': [{'steps': [
      {'distance': 5000., 'duration': 300., 'maneuver': {'type': 'depart', 'instruction': 'A'}},
      {'distance': 5000., 'duration': 300., 'maneuver': {'type': 'arrive', 'instruction': 'B'}},
    ]}],
  })


def _brute_progress(route, position):
  best_sep, best_along = float('inf'), 0.
  for index, (a, b) in enumerate(zip(route.points, route.points[1:], strict=False)):
    frac, sep = project(a, b, position)
    if sep < best_sep:
      best_sep = sep
      best_along = route.cumulative[index] + frac * (route.cumulative[index + 1] - route.cumulative[index])
  scaled = best_along * route.steps[-1].end / max(route.cumulative[-1], 1.)
  return best_sep, max(0., route.steps[-1].end - scaled)


def test_route_progress_prunes_distant_blocks_and_matches_brute_force(monkeypatch):
  long_coords = [[-122.4 + i * 0.0005, 37.7 + 0.0002 * i] for i in range(2000)]
  long_route = _make_route(long_coords)
  orig = route_engine.project
  calls = 0

  def counted(a, b, p):
    nonlocal calls
    calls += 1
    return orig(a, b, p)

  monkeypatch.setattr(route_engine, 'project', counted)
  long_route.progress(long_coords[1000], 15., 60.)
  assert calls == 64

  # Query (0.005, 0) sits inside the last block's box (zero lower bound) so that block scans first,
  # while segment 0 lies strictly below y=0 and ties the last segment; earliest index must win.
  tie_coords = (
    [[0.005, -0.002], [0.005, -0.001]]
    + [[10., -0.002]] * 126
    + [[1., -0.01], [1., 0.01], [0.005, 0.002], [0.005, 0.001]]
  )
  tie_route = _make_route(tie_coords)
  q_tie = (0.005, 0.)
  assert orig(tie_coords[0], tie_coords[1], q_tie)[1] == orig(tie_coords[-2], tie_coords[-1], q_tie)[1]
  got_tie = tie_route.progress(q_tie, 10., 90.)
  assert (got_tie.separation, got_tie.instruction['remainingDistanceMeters']) == _brute_progress(tie_route, q_tie)
  assert got_tie.instruction['remainingDistanceMeters'] > 9000.

  # Near-pole upward rounding of (y + y + y) / 3.0 must not falsely prune a block even at huge longitude.
  y = 89.9999999999001
  y2 = math.nextafter(y, 90.0)
  polar_route = _make_route([[0., y], [1.001, y]] * 32 + [[1., y], [0., y2]] + [[0., y2]] * 63)
  got_polar = polar_route.progress((1e10, y), 10., 0.)
  assert (got_polar.separation, got_polar.instruction['remainingDistanceMeters']) == _brute_progress(polar_route, (1e10, y))

  # Edge cases: block boundary (65 pts), 360-deg cancellation, poles, out-of-range lat, 3-tuple, ndarray, -0.0, NaN, inf.
  rng = random.Random(7)
  span_coords = [[-180., 0.], [180., 0.]] + [[180. - i * 1e-4, 0.] for i in range(140)]
  pole_coords = (
    [[-180., 89.9999999999], [180., 89.9999999999], [0., -90.], [0., 90.]]
    + [[rng.uniform(-180, 180), rng.uniform(-90, 90)] for _ in range(140)]
  )
  queries = (
    (180. + 1e-13, 0.), (0., 90.), (0., -90.), (180., 200.), (0., 0., 5.), (-0.0, -0.0),
    np.array([0.005, 0.0]), np.array([1e308, 0.0]),
    (float('nan'), 0.), (0., float('nan')), (10., float('nan')),
    (float('inf'), 0.), (1e308, 0.), (1e308, 90.),
  )
  for sample in (_make_route([[i * 0.001, 0.] for i in range(65)]), _make_route(span_coords), _make_route(pole_coords)):
    for q in queries:
      got = sample.progress(q, 10., 45.)
      assert (got.separation, got.instruction['remainingDistanceMeters']) == _brute_progress(sample, q)
      assert math.isfinite(got.separation) or got.separation == float('inf')
    with pytest.raises(ValueError, match='math domain error'):
      sample.progress((0., float('inf')), 10., 45.)
