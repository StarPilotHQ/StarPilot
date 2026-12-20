"""A route line for the model's map, drawn from one turn instruction and the junction the road map has for it.

A navigation app on the phone gives a turn and a distance, not a route. Once the road map has confirmed that junction
(the instruction arrives with controlValid), the line runs from the car to the junction and out along the branch on
the instructed side, so a model that takes a route map sees the turn the way it does on a real route. Nothing is drawn
unless exactly one junction ahead fits the instruction; guidance with a route of its own never comes here.
"""
from __future__ import annotations

import math
from collections import deque

import numpy as np

from openpilot.selfdrive.navigation.route import HEADING_HALF_WINDOW, RouteTracker

RANGE_M = 150.      # the map shows about this far ahead
BACK_M = 80.        # line drawn behind the car
TAIL_M = 100.       # line drawn out of the junction
APPROACH_M = 150.   # line drawn into the junction once the car is past it
PAST_M = 60.        # keep drawing this far past the junction
MATCH_M = 15.       # a junction's distance must agree with the instruction's this closely
SAME_M = 15.        # branches this close together are one junction
FREEZE_M = 30.      # inside this the approach heading no longer follows the car
REACHED_M = 12.
NEXT_STEP_M = 30.   # a finished step that shows this much distance again is the next one
SHORT_M, LONG_M = 30., 40.  # how far the instruction's distance may fall short of, or exceed, the straight line to the junction
OFF_LINE_M = 25.    # past the junction and this far from the drawn branch: the turn was not taken
MAX_BRANCHES = 64
MIN_TURN_DEG, MAX_TURN_DEG = 30., 150.
SAME_TURN_DEG = 20.
TRAIL_GAP_M = 30.
TRAIL_STEP_M = 5.
TURN_KINDS = ('turn', 'end of road')
METERS_PER_DEGREE = 111_320.


def move(point, bearing: float, distance: float) -> tuple[float, float]:
  lon, lat = point
  angle = math.radians(bearing)
  return (lon + distance * math.sin(angle) / (METERS_PER_DEGREE * math.cos(math.radians(lat))),
          lat + distance * math.cos(angle) / METERS_PER_DEGREE)


def offset(a, b) -> tuple[float, float]:
  """East and north meters from a to b."""
  return (b[0] - a[0]) * METERS_PER_DEGREE * math.cos(math.radians(a[1])), (b[1] - a[1]) * METERS_PER_DEGREE


def distance(a, b) -> float:
  return math.hypot(*offset(a, b))


def bearing(a, b) -> float:
  east, north = offset(a, b)
  return math.degrees(math.atan2(east, north)) % 360


def side_of(instruction) -> int:
  """-1 left, 1 right, 0 for anything that is not a plain turn to one side."""
  if str(instruction.maneuverType).lower() not in TURN_KINDS:
    return 0
  modifier = str(instruction.maneuverModifier).lower()
  if 'uturn' in modifier or 'u-turn' in modifier:
    return 0
  return -1 if 'left' in modifier else (1 if 'right' in modifier else 0)


def find_junction(branches, side: int, ahead_m: float, here=None):
  """((lon, lat), turn angle) of the one junction ahead with a branch to this side at this distance, else None."""
  fits = []
  for index, branch in enumerate(branches):
    if index >= MAX_BRANCHES:
      break
    try:
      angle, away = float(branch.angleDegrees), float(branch.distanceMeters)
      point = (float(branch.junctionLongitude), float(branch.junctionLatitude))
    except (AttributeError, TypeError, ValueError):
      continue
    if (not all(map(math.isfinite, (angle, away, *point))) or angle * side <= 0 or not MIN_TURN_DEG <= abs(angle) <= MAX_TURN_DEG or
        abs(away - ahead_m) > MATCH_M or not -180 <= point[0] <= 180 or not -85 <= point[1] <= 85 or point == (0., 0.)):
      continue
    # the straight line to a junction cannot be longer than the road to it
    if here is not None and distance(here, point) > away + MATCH_M:
      continue
    fits.append((abs(away - ahead_m), point, angle))
  # one junction, and one road leaving it to this side
  if not fits or any(distance(fits[0][1], point) > SAME_M or abs(angle - fits[0][2]) > SAME_TURN_DEG for _, point, angle in fits):
    return None
  _, point, angle = min(fits, key=lambda row: row[0])
  return point, angle


class DrawnRoute:
  def __init__(self):
    self.trail: deque[tuple[float, float]] = deque(maxlen=64)
    self.reset()

  def reset(self) -> None:
    self.key = None
    self.junction = None
    self.angle = 0.
    self.approach = None
    self.reached = False

  def _behind(self, here, fallback: float) -> tuple[float, float]:
    """Where the car was a heading window ago, from its own trail."""
    travelled, last = 0., here
    for point in reversed(self.trail):
      travelled += distance(point, last)
      last = point
      if travelled >= HEADING_HALF_WINDOW:
        return point
    return move(here, fallback, -HEADING_HALF_WINDOW)

  def update(self, nav, here, speed: float, heading: float | None, branches, now_ns: int):
    """(longitude, latitude, bearing, line) for the renderer, or None when there is nothing safe to draw."""
    if self.trail and distance(self.trail[-1], here) > TRAIL_GAP_M:
      self.trail.clear()
    if not self.trail or distance(self.trail[-1], here) >= TRAIL_STEP_M:
      self.trail.append(here)
    step = nav.instruction
    side = side_of(step)
    key = (nav.sessionId, str(step.maneuverType), str(step.maneuverModifier), side)
    if key != self.key:
      self.reset()
      self.key = key
    stamp = nav.locationMonoTime or nav.frameMonoTime
    if not side or not 0 < stamp <= now_ns or not math.isfinite(speed) or not math.isfinite(step.distanceMeters):
      self.reset()
      return None
    ahead = step.distanceMeters - max(0., speed) * (now_ns - stamp) * 1e-9
    if self.reached and self.junction is None and ahead > NEXT_STEP_M:
      self.reached = False  # the same kind of turn again, further on
    if not all(map(math.isfinite, here)) or not -85 <= here[1] <= 85:
      self.reset()
      return None
    if self.junction is None:
      if self.reached:
        return None
      found = find_junction(branches, side, ahead, here) if ahead >= 0 and branches is not None else None
      if found is None:
        return None
      self.junction, self.angle = found
    away = distance(here, self.junction)
    if not self.reached and not -SHORT_M <= ahead - away <= LONG_M:
      self.reset()  # the instruction is no longer about this junction
      self.key = key
      return None
    if away > RANGE_M + MATCH_M and not self.reached:
      return None
    if not self.reached and self.approach is not None:
      east, north = offset(self.junction, here)
      along = east * math.sin(math.radians(self.approach)) + north * math.cos(math.radians(self.approach))
      if away <= REACHED_M or along > 0.:
        self.reached = True
    if not self.reached and (self.approach is None or away > FREEZE_M):
      self.approach = bearing(here, self.junction)
    if self.approach is None:
      return None
    leaving = (self.approach + self.angle) % 360
    if self.reached:
      if away > PAST_M:
        self.reset()
        self.key = key  # this step is done; wait for the next one
        self.reached = True
        return None
      line = np.array([move(self.junction, self.approach, -APPROACH_M), self.junction, move(self.junction, leaving, TAIL_M)])
      tracker = RouteTracker(line)
      at = tracker.project(*here)
      on_line = tuple(float(np.interp(at, tracker.distance, line[:, axis])) for axis in (0, 1))
      if away > REACHED_M and distance(here, on_line) > OFF_LINE_M:
        self.reset()
        self.key = key
        self.reached = True
        return None
    else:
      line = np.array([move(here, self.approach, -BACK_M), here, self.junction, move(self.junction, leaving, TAIL_M)])
      tracker, at = RouteTracker(line), BACK_M
    front = tuple(float(np.interp(at + HEADING_HALF_WINDOW, tracker.distance, line[:, axis])) for axis in (0, 1))
    back = self._behind(here, heading if heading is not None else self.approach)
    return here[0], here[1], bearing(back, front), line
