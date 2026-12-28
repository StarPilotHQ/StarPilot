"""Same-frame adjacent width for automatic lane changes."""

import bisect
import math
from enum import Enum, auto
from statistics import median

from openpilot.selfdrive.modeld.constants import ModelConstants


UNSEEN_LINE_PROB = 0.5
UNSEEN_LINE_ROOM_M = 2.5


class LaneEvidence(Enum):
  UNAVAILABLE = auto()
  WIDTH_DIP = auto()
  AVAILABLE = auto()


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


def adjacent_lane_evidence(model, direction: int, minimum_width_m: float) -> LaneEvidence:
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
    inner_points = _points(model.laneLines[inner])
    outer_points = _points(model.laneLines[outer])
    edge_points = _points(model.roadEdges[edge])
    if inner_points is None or outer_points is None or edge_points is None:
      return LaneEvidence.UNAVAILABLE
    xs, ys = inner_points
    lane_distances = [abs(y - _at(outer_points, x)) for x, y in zip(xs, ys, strict=True)]
    edge_distances = [abs(y - _at(edge_points, x)) for x, y in zip(xs, ys, strict=True)]
    if not all(math.isfinite(value) for value in lane_distances + edge_distances):
      return LaneEvidence.UNAVAILABLE
    width = median(lane_distances)
    room = median(edge_distances)
    if room < width:
      return LaneEvidence.AVAILABLE if minimum_width_m == 0 else LaneEvidence.UNAVAILABLE
    # An unseen far line is a guess, so the pavement up to the road edge has to fit the car.
    if minimum_width_m > 0 and model.laneLineProbs[outer] < UNSEEN_LINE_PROB and room < UNSEEN_LINE_ROOM_M:
      return LaneEvidence.UNAVAILABLE
    if width >= minimum_width_m:
      return LaneEvidence.AVAILABLE
    return LaneEvidence.WIDTH_DIP if width > 0 else LaneEvidence.UNAVAILABLE
  except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
    return LaneEvidence.UNAVAILABLE
