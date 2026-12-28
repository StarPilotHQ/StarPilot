from __future__ import annotations

from bisect import bisect_left, bisect_right
import copy
from dataclasses import dataclass, replace
import math

import numpy as np

from openpilot.starpilot.navigation.owner import ValidationError, response_json
from openpilot.starpilot.navigation.wire import maneuver_kind

EARTH_RADIUS = 6371007.2
MAX_POINTS = 20000
PREVIEW_POINTS = 512
PREVIEW_TOLERANCE_M = 1.0
HEADING_CHECK_MPS = 8.          # pointing away from the route counts as off it only at road speed, not on ramps or in lots
SLOW_MPS = 5.
SLOW_OFF_ROUTE_M = 75.          # slower than SLOW_MPS, the car must be this far from the line to be off it
SHORTEST_LAST_STEP_M = 10.      # a moved end leaves the last driven step at least this long


def point(value) -> tuple[float, float]:
  if (not isinstance(value, (list, tuple)) or len(value) < 2 or
      any(type(v) not in (int, float) or not math.isfinite(v) for v in value[:2]) or
      not -180 <= value[0] <= 180 or not -90 <= value[1] <= 90):
    raise ValidationError('The route contains invalid coordinates')
  return float(value[0]), float(value[1])


def distance(a, b) -> float:
  lat1, lat2 = math.radians(a[1]), math.radians(b[1])
  h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(math.radians(b[0] - a[0]) / 2) ** 2
  return 2 * EARTH_RADIUS * math.asin(math.sqrt(min(1., max(0., h))))


def project(a, b, p) -> tuple[float, float]:
  latitude_scale = EARTH_RADIUS * math.pi / 180
  longitude_scale = latitude_scale * math.cos(math.radians((a[1] + b[1] + p[1]) / 3))
  x, y = (b[0] - a[0]) * longitude_scale, (b[1] - a[1]) * latitude_scale
  px, py = (p[0] - a[0]) * longitude_scale, (p[1] - a[1]) * latitude_scale
  fraction = min(1., max(0., (px * x + py * y) / (x * x + y * y))) if x * x + y * y > 1e-6 else 0.
  return fraction, math.hypot(px - fraction * x, py - fraction * y)


def number(value, maximum=1e8) -> float:
  if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= maximum:
    raise ValidationError('The route contains invalid distances')
  return float(value)


def modifier(value) -> str:
  return str(value).replace('slight left', 'slightLeft').replace('slight right', 'slightRight').replace(
    'sharp left', 'sharpLeft').replace('sharp right', 'sharpRight')


def simplify(points, limit: int = PREVIEW_POINTS, tolerance: float = PREVIEW_TOLERANCE_M) -> list[int]:
  """Indices of the points that best keep the line's shape (Douglas-Peucker ranking): corners survive, straight runs thin out."""
  count = len(points)
  if count <= 2:
    return list(range(count))
  xy = np.asarray(points, np.float64)[:, :2]
  scale = EARTH_RADIUS * math.pi / 180
  xy = np.column_stack(((xy[:, 0] - xy[0, 0]) * scale * math.cos(math.radians(float(xy[:, 1].mean()))), (xy[:, 1] - xy[0, 1]) * scale))
  importance = np.zeros(count)
  importance[0] = importance[-1] = math.inf
  stack = [(0, count - 1)]
  while stack:
    first, last = stack.pop()
    if last - first < 2:
      continue
    a, b = xy[first], xy[last]
    inner = xy[first + 1:last]
    direction = b - a
    length = math.hypot(*direction)
    if length < 1e-9:
      deviation = np.hypot(*(inner - a).T)
    else:
      fraction = np.clip((inner - a) @ direction / length ** 2, 0., 1.)
      deviation = np.hypot(*(inner - (a + fraction[:, None] * direction)).T)
    index = int(np.argmax(deviation))
    if deviation[index] <= tolerance:
      continue
    split = first + 1 + index
    importance[split] = deviation[index]
    stack.append((first, split))
    stack.append((split, last))
  ranked = np.flatnonzero(importance > tolerance)
  if len(ranked) > limit:
    ranked = np.sort(np.argsort(-importance, kind='stable')[:limit])
  return [int(i) for i in ranked]


@dataclass(frozen=True)
class Step:
  start: float
  end: float
  duration: float
  text: str
  maneuver_type: str
  modifier: str
  lanes: tuple = ()


MAX_LANES = 8


def lane_guidance(banners) -> tuple:
  """The first banner's lane arrows as ((active, directions, active_direction), ...); empty unless a lane is usable."""
  for banner in banners:
    sub = banner.get('sub') if isinstance(banner, dict) else None
    components = sub.get('components') if isinstance(sub, dict) else None
    lanes = []
    for component in components if isinstance(components, list) else ():
      if not isinstance(component, dict) or component.get('type') != 'lane':
        continue
      directions = component.get('directions')
      directions = tuple(str(row)[:24] for row in directions[:4]) if isinstance(directions, list) else ()
      lanes.append((component.get('active') is True, directions, str(component.get('active_direction') or '')[:24]))
    if 0 < len(lanes) <= MAX_LANES and any(lane[0] for lane in lanes):
      return tuple(lanes)
  return ()


@dataclass(frozen=True)
class Progress:
  instruction: dict
  next_maneuver: dict
  off_route: bool
  arrived: bool
  separation: float = 0.
  step: int = 0


class NavigationRoute:
  def __init__(self, data: dict):
    try:
      coordinates = data['geometry']['coordinates']
      if not 2 <= len(coordinates) <= MAX_POINTS:
        raise ValidationError('The route is too long')
      self.points = [point(row) for row in coordinates]
      self.cumulative = [0.]
      for a, b in zip(self.points, self.points[1:], strict=False):
        self.cumulative.append(self.cumulative[-1] + distance(a, b))
      steps = data['legs'][0]['steps']
      if not 1 <= len(steps) <= 2048:
        raise ValidationError('The route has too many instructions')
      self.steps = []
      offset = 0.
      for index, step in enumerate(steps):
        end = offset + number(step['distance'])
        maneuver = steps[min(index + 1, len(steps) - 1)]['maneuver']
        banners = step.get('bannerInstructions', [])
        primary = banners[0].get('primary', {}) if banners else {}
        text = str(primary.get('text') or maneuver.get('instruction', ''))[:256]
        self.steps.append(Step(offset, end, number(step['duration']), text,
                               maneuver_kind(str(primary.get('type') or maneuver['type'])[:40], text, str(maneuver.get('instruction', ''))),
                               modifier(primary.get('modifier') or maneuver.get('modifier', 'none'))[:40],
                               lane_guidance(banners)))
        offset = end
      self.total_distance = number(data['distance'])
      self.total_duration = number(data['duration'])
      if self.total_distance < 1 or offset < 1:
        raise ValidationError('The route is empty')
      self.starts = [step.start for step in self.steps]
      blocks = []
      for i in range(0, len(self.points) - 1, 64):
        xs, ys = zip(*self.points[i:i + 65], strict=True)
        min_y, max_y = min(ys), max(ys)
        blocks.append((i, min(i + 64, len(self.points) - 1), min(xs), max(xs), min_y, max_y, max(abs(min_y), abs(max_y))))
      self._blocks = tuple(blocks)
      self._preview = [{'longitude': self.points[i][0], 'latitude': self.points[i][1]} for i in simplify(self.points)]
    except (KeyError, TypeError, IndexError, AttributeError):
      raise ValidationError('The map service returned an incomplete route') from None

  def preview(self) -> list[dict]:
    return self._preview

  def ending(self, along: float, end) -> NavigationRoute | None:
    """This route with its line ending at ``end``, ``along`` meters down it; further than its length carries it on.
    Only the last driven step changes length. None when the new end would fall before that step."""
    driven = [index for index, step in enumerate(self.steps) if step.end > step.start]
    scale = self.steps[-1].end / max(self.cumulative[-1], 1.)
    if not driven or not math.isfinite(along) or along * scale < self.steps[driven[-1]].start + SHORTEST_LAST_STEP_M:
      return None
    last = driven[-1]
    route = copy.copy(self)
    route.__dict__.pop('alternatives', None)
    route.points = self.points[:max(1, bisect_left(self.cumulative, along - 1.))] + [point(end)]
    route.cumulative = [0.]
    for a, b in zip(route.points, route.points[1:], strict=False):
      route.cumulative.append(route.cumulative[-1] + distance(a, b))
    finish = self.steps[-1].end + (route.cumulative[-1] - self.cumulative[-1]) * scale
    step = self.steps[last]
    if finish < step.start + SHORTEST_LAST_STEP_M:
      return None
    duration = step.duration * (finish - step.start) / (step.end - step.start)
    route.steps = [*self.steps[:last], replace(step, end=finish, duration=duration),
                   *(replace(row, start=finish, end=finish) for row in self.steps[last + 1:])]
    route.starts = [row.start for row in route.steps]
    route.total_distance = max(1., self.total_distance + finish - self.steps[-1].end)
    route.total_duration = max(0., self.total_duration + duration - step.duration)
    route._preview = [{'longitude': route.points[i][0], 'latitude': route.points[i][1]} for i in simplify(route.points)]
    return route

  def progress(self, position, speed: float | None, bearing: float | None = None) -> Progress:
    px, py = float(position[0]), float(position[1])
    abs_py = abs(py)
    lat_scale = EARTH_RADIUS * math.pi / 180
    blocks, points = self._blocks, self.points
    # Lower-bound squared distance per 64-segment box; scan the nearest first to tighten pruning.
    bounds = []
    for _, _, min_x, max_x, min_y, max_y, max_abs_lat in blocks:
      dx = min_x - px if px < min_x else (px - max_x if px > max_x else 0.)
      dy = (min_y - py if py < min_y else (py - max_y if py > max_y else 0.)) * lat_scale
      max_lat = max_abs_lat if max_abs_lat >= abs_py else abs_py
      # 1e-14 keeps rounding near the poles from raising the bound.
      dx_m = dx * lat_scale * max(0., math.cos(math.radians(max_lat)) - 1e-14) if dx and max_lat < 90. else 0.
      bounds.append(dx_m * dx_m + dy * dy)
    nearest = min(range(len(bounds)), key=bounds.__getitem__)
    separation, best_frac, segment, limit2 = float('inf'), 0., 0, float('inf')
    for bi in (nearest, *(i for i in range(len(blocks)) if i != nearest)):
      if bounds[bi] <= limit2:
        for index in range(blocks[bi][0], blocks[bi][1]):
          fraction, dist = project(points[index], points[index + 1], position)
          if dist < separation or (dist == separation and index < segment):
            separation, best_frac, segment = dist, fraction, index
            # Rounding slack, so a tied block is never skipped.
            lim = separation * (1. + 1e-9) + 1e-6
            limit2 = lim * lim
    along = self.cumulative[segment] + best_frac * (self.cumulative[segment + 1] - self.cumulative[segment])
    # Directions step lengths and geometry lengths can differ slightly.
    along *= self.steps[-1].end / max(self.cumulative[-1], 1.)
    index = min(len(self.steps) - 1, max(0, bisect_right(self.starts, along + .001) - 1))
    step = self.steps[index]
    remaining = max(0., step.end - along)
    duration = step.duration * min(1., remaining / max(step.end - step.start, 1.))
    duration += sum(row.duration for row in self.steps[index + 1:])
    instruction = {'text': step.text, 'maneuverType': step.maneuver_type, 'maneuverModifier': step.modifier,
                       'distanceMeters': remaining, 'remainingDistanceMeters': max(0., self.steps[-1].end - along),
                       'remainingDurationSeconds': duration,
                       'lanes': [{'active': a, 'directions': list(d), 'activeDirection': ad} for a, d, ad in step.lanes]}
    upcoming = self.steps[min(index + 1, len(self.steps) - 1)]
    next_maneuver = {'maneuverType': upcoming.maneuver_type, 'maneuverModifier': upcoming.modifier,
                         'distanceMeters': max(0., upcoming.end - along)}
    known_speed = speed is not None and math.isfinite(speed)
    threshold_speed = speed if known_speed else 0.
    speeds, distances = (0., 5., 10., 20., 40.), (40., 50., 60., 80., 100.)
    bucket = min(3, max(0, bisect_right(speeds, threshold_speed) - 1))
    fraction = min(1., max(0., (threshold_speed - speeds[bucket]) / (speeds[bucket + 1] - speeds[bucket])))
    threshold = distances[bucket] + fraction * (distances[bucket + 1] - distances[bucket])
    if threshold_speed < SLOW_MPS:
      threshold = max(threshold, SLOW_OFF_ROUTE_M)
    misaligned = False
    if bearing is not None and known_speed and speed >= HEADING_CHECK_MPS:
      a, b = self.points[segment], self.points[segment + 1]
      lat1, lat2, delta = math.radians(a[1]), math.radians(b[1]), math.radians(b[0] - a[0])
      direction = math.degrees(math.atan2(math.sin(delta) * math.cos(lat2),
                              math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(delta)))
      misaligned = abs((direction - bearing + 180) % 360 - 180) > 75
    arrived = known_speed and speed < 2 and distance(position, self.points[-1]) < 40 and instruction['remainingDistanceMeters'] < 40
    return Progress(instruction, next_maneuver, separation > threshold or misaligned, arrived, separation, index)


class MapboxRouteEngine:
  def __init__(self, session, budget=None):
    self.session = session
    self.budget = budget  # MonthlyBudget for directions; None in tests

  def fetch(self, token: str, position, destination: dict, bearing: float | None = None,
            exclusions: tuple[str, ...] = ()) -> NavigationRoute:
    if self.budget is not None:
      self.budget.spend(enforce=False)  # upstream routing: counted for Setup, never refused
    url = ('https://api.mapbox.com/directions/v5/mapbox/driving-traffic/' +
           f'{position[0]},{position[1]};{destination["longitude"]},{destination["latitude"]}')
    params = {'access_token': token, 'geometries': 'geojson', 'steps': 'true', 'overview': 'full', 'banner_instructions': 'true', 'alternatives': 'true'}
    if exclusions:
      params['exclude'] = ','.join(exclusions)
    if bearing is not None:
      params['bearings'] = f'{int(bearing % 360)},90;'
    data = response_json(self.session, url, params)
    if data.get('code') != 'Ok' or not data.get('routes'):
      raise ValidationError('No driving route was found')
    routes = [NavigationRoute(row) for row in data['routes'][:3]]
    routes[0].alternatives = routes
    return routes[0]
