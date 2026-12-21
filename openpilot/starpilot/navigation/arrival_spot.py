"""Where the car left the road the last times it parked at a destination, so the next route there ends at that spot.

A route ends where the map pins a place, often mid-street some way from the driveway. When a drive ends at a place
that was navigated to, the point where the car left the route's last road is saved against that place, on this
device only. A later route there is cut short, or carried straight on, to end at that point. Lots are left alone:
nothing is saved when the car parked further than PARKED_M from where it left the road.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
import fcntl
import json
import math
import os
from pathlib import Path
import tempfile

import numpy as np

from openpilot.selfdrive.navigation.route import METERS_PER_DEGREE, local_meters, nearest_segment

REACH_M = 150.       # only the last stretch of a route is looked at or moved
EXTEND_M = 80.       # ...and a route is carried on at most this far past its end
END_CHORD_M = 15.    # the road's direction at the route's end is taken over this much of it
ON_ROAD_M = 10.      # the car is still on the road this close to the route's line
FOLLOWED_M = 15.     # it must have followed the road this far before leaving it, not crossed it
PARKED_M = 60.       # parked further than this from where it left the road is a lot, not a driveway
SIDE_M = 12.         # a saved spot belongs to a route's last road when it is this close to its line
MIN_MOVE_M = 5.      # a spot this close to the route's end changes nothing
SAME_PLACE_M = 40.   # pins this close together are the same place
AGREE_M = 12.        # spots this close together are the same driveway
MAX_PLACES = 32
KEPT_SPOTS = 5
MAX_FILE = 16 * 1024
LOCK_NAME = '.spots-lock'


def distance(a, b) -> float:
  return float(np.hypot(*local_meters(b, a)))


@dataclass(frozen=True)
class Placed:
  along: float   # meters down the route; more than its length is past its end
  side: float    # meters from the line
  spot: tuple[float, float]


class LastRoad:
  """The last stretch of a route's line, and the straight continuation past its end."""

  def __init__(self, route):
    self.length = route.cumulative[-1]
    self.first = max(0, bisect_right(route.cumulative, self.length - REACH_M) - 1)
    self.cumulative = route.cumulative[self.first:]
    self.end = route.points[-1]
    self.line = local_meters(route.points[self.first:], self.end)
    back = len(self.line) - 2
    while back > 0 and np.linalg.norm(self.line[back]) < END_CHORD_M:
      back -= 1
    reach = float(np.linalg.norm(self.line[back]))
    self.heading = -self.line[back] / reach if reach > 1. else None

  def _coordinates(self, local) -> tuple[float, float]:
    return (self.end[0] + float(local[0]) / (METERS_PER_DEGREE * math.cos(math.radians(self.end[1]))),
            self.end[1] + float(local[1]) / METERS_PER_DEGREE)

  def place(self, point) -> Placed | None:
    if self.heading is None:
      return None
    local = local_meters(point, self.end)
    segment, fraction, side = nearest_segment(self.line[:-1], self.line[1:], local)
    ahead = float(local @ self.heading)
    if segment == len(self.line) - 2 and fraction >= 1. and ahead > 0.:
      if ahead > EXTEND_M:
        return None
      return Placed(self.length + ahead, abs(float(local[0] * self.heading[1] - local[1] * self.heading[0])),
                    self._coordinates(self.heading * ahead))
    along = self.cumulative[segment] + fraction * (self.cumulative[segment + 1] - self.cumulative[segment])
    if along < self.length - REACH_M:
      return None
    return Placed(along, side, self._coordinates(self.line[segment] + fraction * (self.line[segment + 1] - self.line[segment])))


def left_road_at(route, trail) -> Placed | None:
  """Where the car, having followed the route's last road, left it for good and parked close by."""
  if len(trail) < 2:
    return None
  road = LastRoad(route)
  placed = [road.place(point) for point in trail]
  on_road = [index for index, row in enumerate(placed) if row is not None and row.side <= ON_ROAD_M]
  if not on_road:
    return None
  last = on_road[-1]
  travelled = 0.
  for earlier in range(last - 1, -1, -1):
    travelled += distance(trail[earlier], trail[earlier + 1])
    if travelled >= FOLLOWED_M + ON_ROAD_M:
      break
  else:
    return None
  before = placed[earlier]
  if before is None or before.side > ON_ROAD_M or placed[last].along - before.along < FOLLOWED_M * .6:
    return None
  if distance(trail[-1], placed[last].spot) > PARKED_M:
    return None
  return placed[last]


def ending_at_spot(route, spot):
  """The route moved to end at a saved spot on its last road; None when the spot is not on that road or changes nothing."""
  placed = LastRoad(route).place(spot)
  if placed is None or placed.side > SIDE_M or abs(placed.along - route.cumulative[-1]) < MIN_MOVE_M:
    return None
  return route.ending(placed.along, placed.spot)


def _point(value) -> tuple[float, float]:
  if (not isinstance(value, (list, tuple)) or len(value) != 2 or any(type(v) not in (int, float) or not math.isfinite(v) for v in value) or
      not -180 <= value[0] <= 180 or not -90 <= value[1] <= 90):
    raise ValueError
  return float(value[0]), float(value[1])


class ArrivalSpots:
  """The saved spots, newest place and newest spot first, in one small file under the navigation folder."""

  def __init__(self, root):
    self.root = Path(root)
    self.path = self.root / 'arrival-spots.json'

  def _read(self) -> list[dict]:
    try:
      with self.path.open('rb') as source:
        raw = source.read(MAX_FILE + 1)
      value = json.loads(raw)
      if len(raw) > MAX_FILE or value.get('version') != 1 or not isinstance(value.get('places'), list):
        return []
      return [{'pin': _point(row['pin']), 'spots': [_point(spot) for spot in row['spots'][:KEPT_SPOTS]]}
              for row in value['places'][:MAX_PLACES] if row['spots']]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
      return []

  def spot(self, pin) -> tuple[float, float] | None:
    """The spot to end at for this place: the newest one seen twice, else the newest."""
    for row in self._read():
      if distance(row['pin'], pin) <= SAME_PLACE_M:
        spots = row['spots']
        for index, spot in enumerate(spots):
          if any(distance(spot, other) <= AGREE_M for at, other in enumerate(spots) if at != index):
            return spot
        return spots[0]
    return None

  def save(self, pin, spot, allowed=lambda: True) -> None:
    """allowed is asked once the file is held, so a save cannot land after the setting was turned off and the file cleared."""
    temporary = None
    try:
      pin, spot = _point(pin), _point(spot)
      self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
      with (self.root / LOCK_NAME).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not allowed():
          return
        places = self._read()
        known = next((row for row in places if distance(row['pin'], pin) <= SAME_PLACE_M), None)
        spots = [spot, *(known['spots'] if known is not None else ())][:KEPT_SPOTS]
        places = [{'pin': known['pin'] if known is not None else pin, 'spots': spots},
                  *(row for row in places if row is not known)][:MAX_PLACES]
        fd, temporary = tempfile.mkstemp(dir=self.root, prefix='.spots-')
        with os.fdopen(fd, 'w') as out:
          json.dump({'version': 1, 'places': places}, out, allow_nan=False, separators=(',', ':'))
          out.flush()
          os.fsync(out.fileno())
        os.replace(temporary, self.path)
    except Exception:
      pass
    finally:
      if temporary is not None:
        Path(temporary).unlink(missing_ok=True)

  def clear(self) -> None:
    try:
      self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
      with (self.root / LOCK_NAME).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        self.path.unlink(missing_ok=True)
    except OSError:
      pass
