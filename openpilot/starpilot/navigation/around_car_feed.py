"""Follows the car along StarPilot's route and draws the map around it for models that take one."""
import math
import time
from collections import deque
from functools import lru_cache

import numpy as np

from openpilot.selfdrive.navigation.renderer import EARTH_CIRCUMFERENCE, decode_roads, mercator
from openpilot.selfdrive.navigation.route import METERS_PER_DEGREE, RouteTracker, local_meters, nearest_segment
from openpilot.starpilot.navigation import around_car, nav_model_feed as feed

GPS_DELAY = 0.14  # seconds from the moment a receiver's fix measures to its message
COURSE_SPEED = 1.5  # m/s, slower than this the first GPS course is noise
COURSE_UPDATE_SPEED = 3.0  # m/s, below this a known course turned with the car is better
STANDSTILL_SPEED = 0.1  # m/s, the yaw rate is noise below it
OFF_ROUTE_M = 30.0
OFF_ROUTE_ANGLE = 90.0
BESIDE_ROUTE_M = 6.0  # a fix is drawn at most this far to the side of the route: a receiver can sit a road away
SAME_CHANGE_M = 40.0
FRESH_FIX_NS = 2_000_000_000

# Mapbox step wording as the groups the model was trained on; the side is -1 left, 1 right.
ROUNDABOUTS = ('roundabout', 'rotary', 'roundabout turn')
TURNS = ('turn', 'end of road', 'new name', 'continue')


def road_change(kind: str, modifier: str) -> tuple[str, int] | None:
  kind, modifier = kind.strip().lower(), modifier.replace(' ', '').lower()
  side = 1 if 'right' in modifier else -1 if 'left' in modifier else 0
  if kind == 'arrive':
    return 'arrive', 0
  if kind in ROUNDABOUTS:
    return 'roundabout', 0
  if kind == 'merge':
    return 'merge', 0 if modifier.startswith('sharp') else side
  if kind == 'on ramp':
    return 'ramp', side
  if kind == 'off ramp':
    return ('ramp', 0) if modifier == 'straight' else ('exit', side or 1)
  if kind == 'fork':
    return ('keep', side) if side else None
  if kind in TURNS:
    if modifier == 'uturn':
      return 'uturn', -1
    if side:
      return ('slight' if modifier.startswith('slight') else 'turn'), side
  return None


class Motion:
  """What the wheels and the gyro say the car did since a GPS fix."""

  def __init__(self, clock=time.monotonic):
    self.clock = clock
    self.history: deque[tuple[float, float, float]] = deque([(clock(), 0.0, 0.0)], maxlen=100)
    self.north: float | None = None
    self.last_fix = 0.0

  def update(self, v_ego: float, yaw_rate: float) -> None:
    """yaw_rate: degrees per second to the right"""
    now = self.clock()
    last, driven, turned = self.history[-1]
    step = min(now - last, 0.5)
    self.history.append((now, driven + max(v_ego, 0.0) * step, turned + (yaw_rate * step if abs(v_ego) > STANDSTILL_SPEED else 0.0)))

  def at(self, stamp: float) -> tuple[float, float]:
    times, driven, turned = zip(*self.history, strict=True)
    return float(np.interp(stamp, times, driven)), float(np.interp(stamp, times, turned))

  def fix(self, stamp: float, speed: float, bearing: float | None) -> None:
    if bearing is not None and stamp != self.last_fix and speed > (COURSE_SPEED if self.north is None else COURSE_UPDATE_SPEED):
      self.north = bearing - self.at(stamp)[1]
    self.last_fix = stamp

  @property
  def course(self) -> float | None:
    return None if self.north is None else (self.north + self.history[-1][2]) % 360


class Roads:
  def __init__(self, renderer):
    self.renderer = renderer
    self.tile = lru_cache(maxsize=64)(self.load)

  def load(self, x: int, y: int):
    data = self.renderer.archive.get(self.renderer.zoom, x, y)
    if data is None:
      return None
    roads = [(road.points, level) for road in decode_roads(data) if (level := around_car.road_level(road.detail))]
    points = np.concatenate([np.empty((0, 2)), *(points for points, _ in roads)])
    starts = np.cumsum([0, *(len(points) for points, _ in roads)])
    return (points + np.array([x, y])) / (1 << self.renderer.zoom), starts, np.array([level for _, level in roads], dtype=np.uint8)

  def around(self, longitude: float, latitude: float) -> around_car.Roads | None:
    """The roads in east/north meters from a point, or None without any."""
    count = 1 << self.renderer.zoom
    here = mercator(np.array([[longitude, latitude]]))[0]
    radius = around_car.ROADS_RADIUS / (EARTH_CIRCUMFERENCE * math.cos(math.radians(latitude)))
    (x0, y0), (x1, y1) = np.floor((here - radius) * count).astype(int), np.floor((here + radius) * count).astype(int)
    tiles = [tile for x in range(x0, x1 + 1) for y in range(max(y0, 0), min(y1, count - 1) + 1)
             if (tile := self.tile(x % count, y)) is not None and len(tile[2])]
    if not tiles:
      return None
    points, starts, levels = zip(*tiles, strict=True)
    offsets = np.cumsum([0, *(len(p) for p in points)])
    delta = np.concatenate(points) - here
    delta[:, 0] = (delta[:, 0] + 0.5) % 1.0 - 0.5
    delta *= np.array([1, -1]) * EARTH_CIRCUMFERENCE * math.cos(math.radians(latitude))
    joined = [s[:-1] + o for s, o in zip(starts, offsets[:-1], strict=True)]
    return delta, np.r_[np.concatenate(joined), offsets[-1]], np.concatenate(levels)


class AroundCar:
  """One route at a time: the car's place on it, the road changes ahead and just passed, and the drawing."""

  def __init__(self, renderer):
    self.roads = Roads(renderer)
    self.route: list = []
    self.reset([])

  def reset(self, route: list) -> None:
    self.route = route
    self.tracker = RouteTracker(np.asarray(route)) if len(route) >= 2 else None
    self.place = around_car.RoutePlace(self.tracker) if self.tracker is not None else None
    self.changes: list[around_car.RoadChange] = []

  def update_changes(self, nav, s: float, speed: float, now_ns: int) -> None:
    """The next two instructions as places on the route, with the ones the car passed kept: their road is still marked."""
    stamp = nav.locationMonoTime or nav.frameMonoTime
    since = max(0.0, speed) * max(0, now_ns - stamp) * 1e-9
    ahead = []
    for step in (nav.instruction, nav.nextManeuver):
      change = road_change(step.maneuverType, step.maneuverModifier)
      if change is not None and math.isfinite(step.distanceMeters) and step.distanceMeters > 0:
        ahead.append((min(s + step.distanceMeters - since, self.tracker.distance[-1]), *change))
    passed = [old for old in self.changes if old[0] <= s + SAME_CHANGE_M and
              not any(old[1:] == new[1:] and abs(old[0] - new[0]) <= SAME_CHANGE_M for new in ahead)]
    self.changes = sorted(passed[-2:] + ahead, key=lambda change: change[0])

  def draw(self, nav, fix, motion: Motion, now_ns: int, delay: float = GPS_DELAY) -> tuple[np.ndarray, np.ndarray] | None:
    guiding = nav is not None and nav.enabled and nav.status == 'guiding' and nav.controlValid
    route = [(p.longitude, p.latitude) for p in nav.route] if guiding else []
    if route != self.route:
      self.reset(route)
    if self.tracker is None or self.place is None or fix is None:
      return None
    stamp, gps, speed, bearing = fix
    if speed is None or not 0 <= now_ns - stamp <= FRESH_FIX_NS or not 0 <= now_ns - nav.frameMonoTime <= feed.NAV_AGE_NS:
      return None
    measured = stamp * 1e-9 - delay
    motion.fix(measured, speed, bearing)
    course = motion.course
    if course is None:
      return None

    driven = motion.history[-1][1]
    moved = max(0.0, driven - motion.at(measured)[0])
    heading = np.array([np.sin(np.radians(course)), np.cos(np.radians(course))])
    scale = np.array([METERS_PER_DEGREE * np.cos(np.radians(gps[1])), METERS_PER_DEGREE])
    longitude, latitude = np.asarray(gps, dtype=np.float64) + moved * heading / scale
    s = self.place.update(longitude, latitude, course, driven)
    distance = self.tracker.distance
    if s >= distance[-1]:
      return None
    self.update_changes(nav, s, speed, now_ns)

    first, last = np.searchsorted(distance, [s - 100, s + around_car.CHANGES_AHEAD + 100])
    window = slice(max(int(first) - 1, 0), int(last) + 1)
    line = local_meters(self.tracker.route[window], [longitude, latitude])
    segment, along, beside = nearest_segment(line[:-1], line[1:], np.zeros(2))
    if beside > OFF_ROUTE_M or speed > COURSE_UPDATE_SPEED and self.against(s, course):
      return None
    car = np.zeros(2)
    if beside > BESIDE_ROUTE_M:
      nearest = line[segment] + along * (line[segment + 1] - line[segment])
      car = nearest * (1 - BESIDE_ROUTE_M / beside)
      longitude, latitude = np.array([longitude, latitude]) + car / scale
      line = line - car
    roads = self.roads.around(float(longitude), float(latitude))
    if roads is None:
      return None
    metres = around_car.path_distance(line)
    start, end = distance[window][[0, -1]]
    changes = [(float(np.interp(at, distance[window], metres)), group, side) for at, group, side in self.changes if start <= at <= end]
    picture, numbers = around_car.model_map(np.zeros(2), course, roads, line, float(np.interp(s, distance[window], metres)), changes)
    return (picture, numbers) if picture[0].any() and picture[1].any() else None

  def against(self, s: float, course: float) -> bool:
    ends = np.clip([s - 10, s + 10], 0, self.tracker.distance[-1])
    east, north = (np.diff(np.interp(ends, self.tracker.distance, self.tracker.path[:, axis]))[0] for axis in (0, 1))
    return bool(around_car.angle_between(np.degrees(np.arctan2(east, north)), course) > OFF_ROUTE_ANGLE)
