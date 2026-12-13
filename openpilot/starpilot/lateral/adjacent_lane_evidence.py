"""Same-frame adjacent width for automatic lane changes."""

import bisect
import math
from statistics import median

from openpilot.selfdrive.modeld.constants import ModelConstants


def _points(line):
  xs, ys = list(line.x), list(line.y)
  if (len(xs) != ModelConstants.IDX_N or len(ys) != ModelConstants.IDX_N or
      not all(math.isfinite(value) for value in xs + ys) or
      any(b <= a for a, b in zip(xs, xs[1:], strict=False))):
    return None
  return xs, ys


def _at(points, x):
  xs, ys = points
  if x <= xs[0]:
    return ys[0]
  if x >= xs[-1]:
    return ys[-1]
  index = bisect.bisect_left(xs, x)
  ratio = (x - xs[index - 1]) / (xs[index] - xs[index - 1])
  return ys[index - 1] + ratio * (ys[index] - ys[index - 1])


def adjacent_lane_available(model, direction: int, minimum_width_m: float, *, hysteresis_m: float = 0.0) -> bool:
  """Compare median adjacent width with the saved minimum."""
  try:
    if (not math.isfinite(minimum_width_m) or not 0 <= minimum_width_m <= 4.572 or
        not math.isfinite(hysteresis_m) or not 0.0 <= hysteresis_m <= 0.25 or direction not in (-1, 1)):
      return False
    inner, outer, edge = ((1, 0, 0) if direction == -1 else (2, 3, 1))
    if (len(model.laneLines) != 4 or len(model.roadEdges) != 2 or len(model.laneLineProbs) != 4 or
        len(model.laneLineStds) != 4 or len(model.roadEdgeStds) != 2):
      return False
    if (not all(math.isfinite(value) and 0 <= value <= 1 for value in model.laneLineProbs) or
        not all(math.isfinite(value) and value >= 0 for value in list(model.laneLineStds) + list(model.roadEdgeStds))):
      return False
    inner_points = _points(model.laneLines[inner])
    outer_points = _points(model.laneLines[outer])
    edge_points = _points(model.roadEdges[edge])
    if inner_points is None or outer_points is None or edge_points is None:
      return False
    xs, ys = inner_points
    # Signed outward distance from ego's side lane line: direction=-1 (left) uses -y, direction=+1 (right) uses +y.
    # Evaluate over the near/mid maneuver horizon (x <= 40 m) instead of all 0..192 m (whose median sits at 48 m)
    # so far-field bends, intersections, or outer-line taper do not block open city/suburban lane changes (Issue #25b).
    # Smoothly blend from edge_width (prob <= 0.45) to min(lane_width, edge_width) (prob >= 0.70) instead of a
    # discontinuous 0.50 cliff so marginal city outer-line probabilities do not flicker available/unavailable (Issue #28).
    raw_lane_distances = [direction * (_at(outer_points, x) - y) for x, y in zip(xs, ys, strict=True)]
    raw_edge_distances = [direction * (_at(edge_points, x) - y) for x, y in zip(xs, ys, strict=True)]
    if not all(math.isfinite(value) for value in raw_lane_distances + raw_edge_distances):
      return False
    near_idx = [i for i, x in enumerate(xs) if x <= 40.0]
    if len(near_idx) >= 3:
      lane_samples = [raw_lane_distances[i] for i in near_idx]
      edge_samples = [raw_edge_distances[i] for i in near_idx]
    else:
      lane_samples = raw_lane_distances
      edge_samples = raw_edge_distances
    lane_width = max(0.0, median(lane_samples))
    edge_width = max(0.0, median(edge_samples))
    outer_prob = float(model.laneLineProbs[outer])
    if outer_prob <= 0.45:
      width = edge_width
    elif outer_prob >= 0.70:
      width = min(lane_width, edge_width)
    else:
      w_blend = (outer_prob - 0.45) / 0.25
      width = edge_width + w_blend * (min(lane_width, edge_width) - edge_width)
    return width >= max(0.0, minimum_width_m - hysteresis_m)
  except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
    return False
