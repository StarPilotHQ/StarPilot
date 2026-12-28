"""iPhone routes: confirm each turn against the offline road map before it can slow the car or start a turn."""
from __future__ import annotations

from bisect import bisect_right
import json
import math
import os
from pathlib import Path
import time

import numpy as np

from openpilot.starpilot.navigation.offline_roads import TileStore
from openpilot.starpilot.navigation.road_tiles import EXTENT, TileFormatError, decode_road_tile, meters_per_tile, tiles_in_radius, world_xy

NEAR_M = 30.
REACH_M = (12., 45.)
ARM_M = 30.
MATCH_DEG = 35.
MIN_BEND_DEG = 25.
SAMPLE_M = 4.
CHECK_AHEAD_M = 2000.
TURNS = ('left', 'right', 'sharpLeft', 'sharpRight')
MAX_TRIPS = 20
MAX_LOG_BYTES = 1 << 20


def _gap(a: float, b: float) -> float:
  return abs((a - b + 180.) % 360. - 180.)


def _heading(east: float, north: float) -> float:
  return math.degrees(math.atan2(east, north)) % 360.


def checked(maneuver_type: str, modifier: str) -> bool:
  return ((maneuver_type == 'turn' and (modifier in TURNS or modifier == 'uturn')) or
          'roundabout' in maneuver_type or 'rotary' in maneuver_type)


class PhoneRouteCheck:
  def __init__(self, log_root: Path, store: TileStore | None = None):
    self.log_root = Path(log_root)
    self._store = store
    self.trip: str | None = None
    self.route = None
    self.verdicts: dict[int, tuple[str, str]] = {}
    self.blocked: set[int] = set()

  @property
  def store(self) -> TileStore:
    if self._store is None:
      self._store = TileStore()
    return self._store

  def start(self, trip: str, route, raw: dict) -> None:
    self.trip, self.route, self.verdicts, self.blocked = trip, route, {}, set()
    self._save_trip(trip, raw)
    self.log('adopt', steps=len(route.steps), meters=round(route.total_distance))

  def stop(self, reason: str) -> None:
    if self.trip is not None:
      self.log(reason)
    self.trip, self.route, self.verdicts, self.blocked = None, None, {}, set()

  def allows(self, step: int, ahead_m: float, next_ahead_m: float) -> bool:
    if self.route is None:
      return True
    allowed = True
    for index, ahead in ((step, ahead_m), (step + 1, next_ahead_m)):
      if 0 <= index < len(self.route.steps) and math.isfinite(ahead) and ahead <= CHECK_AHEAD_M:
        verdict, reason = self.verdict(index)
        if verdict == 'conflict':
          allowed = False
          if index not in self.blocked:
            self.blocked.add(index)
            self.log('blocked', step=index, reason=reason)
    return allowed

  def verdict(self, index: int) -> tuple[str, str]:
    if index not in self.verdicts:
      step = self.route.steps[index]
      if not checked(step.maneuver_type, step.modifier):
        result = ('agree', 'not a driving maneuver')
      else:
        try:
          result = self._check(index)
          point = self._at(self.route.steps[index].end)
          self.log('verdict', step=index, type=step.maneuver_type, modifier=step.modifier, verdict=result[0], reason=result[1],
                   longitude=round(point[0], 6), latitude=round(point[1], 6))
        except Exception:
          result = ('unknown', 'check failed')
      self.verdicts[index] = result
    return self.verdicts[index]

  def _at(self, step_along: float) -> tuple[float, float]:
    route = self.route
    along = step_along * route.cumulative[-1] / max(route.steps[-1].end, 1.)
    along = min(max(along, 0.), route.cumulative[-1])
    index = min(len(route.points) - 2, max(0, bisect_right(route.cumulative, along) - 1))
    span = route.cumulative[index + 1] - route.cumulative[index]
    fraction = 0. if span <= 0 else (along - route.cumulative[index]) / span
    a, b = route.points[index], route.points[index + 1]
    return a[0] + (b[0] - a[0]) * fraction, a[1] + (b[1] - a[1]) * fraction

  def _check(self, index: int) -> tuple[str, str]:
    route, step = self.route, self.route.steps[index]
    scale = route.cumulative[-1] / max(route.steps[-1].end, 1.)
    longitude, latitude = self._at(step.end)
    before = self._at(step.end - ARM_M / max(scale, 1e-6))
    after = self._at(step.end + ARM_M / max(scale, 1e-6))
    east = 111320. * math.cos(math.radians(latitude))

    def local(p):
      return (p[0] - longitude) * east, (p[1] - latitude) * 110540.

    incoming = _heading(*(-v for v in local(before)))
    outgoing = _heading(*local(after))
    bend = (outgoing - incoming + 180.) % 360. - 180.
    if (step.maneuver_type == 'turn' and step.modifier != 'uturn' and abs(bend) >= MIN_BEND_DEG and
        (bend < 0) != ('left' in step.modifier.lower())):
      return 'conflict', 'route turns the other way'
    roads = self._roads(latitude, longitude)
    if roads is None:
      return 'unknown', 'no offline map here'
    nearest, headings = roads
    if nearest > NEAR_M:
      return 'conflict', 'no road at the maneuver'
    if step.maneuver_type != 'turn' or step.modifier == 'uturn':
      return 'agree', 'road at the maneuver'
    if _gap(incoming, outgoing) < MIN_BEND_DEG:
      return 'conflict', 'route does not bend at the turn'
    if not any(_gap(h, outgoing) <= MATCH_DEG for h in headings):
      return 'conflict', 'no road where the route turns'
    return 'agree', 'road where the route turns'

  def _roads(self, latitude: float, longitude: float):
    cx, cy = world_xy(latitude, longitude)
    meters = meters_per_tile(latitude)
    nearest, headings = math.inf, []
    for key in tiles_in_radius(latitude, longitude, REACH_M[1] + 10.):
      raw = self.store.read(key)
      if raw is None:
        return None
      try:
        tile = decode_road_tile(key, raw)
      except TileFormatError:
        return None
      for points, offsets in tile.lines.values():
        if len(points) < 2:
          continue
        xy = np.empty_like(points, dtype=np.float64)
        xy[:, 0] = (key.x + points[:, 0] / EXTENT - cx) * meters
        xy[:, 1] = -(key.y + points[:, 1] / EXTENT - cy) * meters
        valid = np.ones(len(xy) - 1, dtype=bool)
        valid[offsets[1:-1] - 1] = False
        a, b = xy[:-1][valid], xy[1:][valid]
        d = b - a
        length2 = np.maximum((d * d).sum(axis=1), 1e-9)
        t = np.clip(-(a * d).sum(axis=1) / length2, 0., 1.)
        closest = np.hypot(*(a + d * t[:, None]).T)
        near = closest <= REACH_M[1]
        if not near.any():
          continue
        nearest = min(nearest, float(closest.min()))
        for start, delta in zip(a[near], d[near], strict=True):
          count = max(1, int(math.ceil(math.hypot(*delta) / SAMPLE_M)))
          samples = start + delta * (np.arange(count + 1)[:, None] / count)
          radius = np.hypot(samples[:, 0], samples[:, 1])
          ring = samples[(radius >= REACH_M[0]) & (radius <= REACH_M[1])]
          headings.extend(_heading(e, n) for e, n in ring)
    return nearest, headings

  def log(self, event: str, **fields) -> None:
    try:
      self.log_root.mkdir(parents=True, exist_ok=True)
      path = self.log_root / 'phone-trips.jsonl'
      if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
        os.replace(path, path.with_suffix('.jsonl.1'))
      row = {'wall': round(time.time(), 3), 'mono': time.monotonic_ns(), 'trip': self.trip, 'event': event, **fields}  # noqa: TID251
      with path.open('a') as out:
        out.write(json.dumps(row, allow_nan=False, separators=(',', ':')) + '\n')
    except (OSError, ValueError):
      pass

  def _save_trip(self, trip: str, raw: dict) -> None:
    try:
      directory = self.log_root / 'trips'
      directory.mkdir(parents=True, exist_ok=True)
      name = time.strftime('%Y%m%d-%H%M%S') + '-' + trip[:12] + '.json'
      (directory / name).write_text(json.dumps(raw, allow_nan=False, separators=(',', ':')))
      for old in sorted(directory.glob('*.json'))[:-MAX_TRIPS]:
        old.unlink()
    except (OSError, ValueError):
      pass
