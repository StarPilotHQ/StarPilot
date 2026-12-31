"""Same-frame adjacent width for automatic lane changes."""

import bisect
import math
from enum import Enum, auto
from statistics import median

from openpilot.selfdrive.modeld.constants import ModelConstants


MIN_MARKING_PROB = 0.7


class LaneEvidence(Enum):
  UNAVAILABLE = auto()
  WIDTH_DIP = auto()
  AVAILABLE = auto()
  TRACKING = auto()
  MARKING_DIP = auto()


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


def adjacent_lane_evidence(model, direction: int, minimum_width_m: float, *, tracking=False) -> LaneEvidence:
  """Compare median adjacent width with the saved minimum."""
  try:
    if not math.isfinite(minimum_width_m) or not 0 <= minimum_width_m <= 4.572 or direction not in (-1, 1):
      return LaneEvidence.UNAVAILABLE
    inner, outer, edge = ((1, 0, 0) if direction == -1 else (2, 3, 1))
    if (len(model.laneLines) != 4 or len(model.roadEdges) != 2 or len(model.laneLineProbs) != 4 or
        len(model.laneLineStds) != 4 or len(model.roadEdgeStds) != 2):
      return LaneEvidence.UNAVAILABLE
    if (not all(math.isfinite(value) and 0 <= value <= 1 for value in model.laneLineProbs) or
        not all(math.isfinite(value) and value >= 0 for value in list(model.laneLineStds) + list(model.roadEdgeStds))):
      return LaneEvidence.UNAVAILABLE
    outer_prob = model.laneLineProbs[outer]
    if model.laneLineProbs[inner] < MIN_MARKING_PROB or outer_prob < .2:
      return LaneEvidence.UNAVAILABLE
    inner_points = _points(model.laneLines[inner])
    outer_points = _points(model.laneLines[outer])
    edge_points = _points(model.roadEdges[edge])
    if inner_points is None or outer_points is None or edge_points is None:
      return LaneEvidence.UNAVAILABLE
    xs, ys = inner_points
    lane_distances = [direction * (_at(outer_points, x) - y) for x, y in zip(xs, ys, strict=True)]
    edge_distances = [direction * (_at(edge_points, x) - y) for x, y in zip(xs, ys, strict=True)]
    if not all(math.isfinite(value) for value in lane_distances + edge_distances):
      return LaneEvidence.UNAVAILABLE
    width = median(lane_distances)
    room = median(edge_distances)
    # A zero width preference still requires a marked lane inside the road edge.
    if width <= 0 or room < width or any(not 0 < lane_distances[i] <= edge_distances[i] for i in (0, 8, 12)):
      return LaneEvidence.UNAVAILABLE
    if outer_prob < MIN_MARKING_PROB:
      # Uncertain markings never authorize a change.
      minimum = max(3., minimum_width_m)
      # Between lanes the road edge is farther away than at a curb. Brief dips in
      # the outer stripe can keep an established countdown, never start a change.
      if (tracking and model.laneLineStds[outer] <= .35 and
          width >= minimum and all(minimum <= lane_distances[i] <= 4.572 and abs(lane_distances[i] - width) <= .3 and
                                   edge_distances[i] - lane_distances[i] > 1.5 for i in (0, 8, 12))):
        return LaneEvidence.MARKING_DIP
      if (model.laneLineProbs[inner] < .9 or model.laneLineStds[outer] > .25 or width < minimum or
          not all(minimum <= lane_distances[i] <= 4.572 and 0. < edge_distances[i] - lane_distances[i] <= 1.5 and
                  abs(lane_distances[i] - width) <= .3 for i in (0, 8, 12))):
        return LaneEvidence.UNAVAILABLE
      return LaneEvidence.TRACKING if outer_prob >= .5 else LaneEvidence.MARKING_DIP
    return LaneEvidence.AVAILABLE if width >= minimum_width_m else LaneEvidence.WIDTH_DIP
  except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
    return LaneEvidence.UNAVAILABLE
