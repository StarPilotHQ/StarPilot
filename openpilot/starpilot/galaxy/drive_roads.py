"""Road centre lines, stop signs, traffic lights and yield signs near the car from stored road tiles, in local meters."""

import math

import numpy as np

from openpilot.starpilot.navigation.road_tiles import DATA_ZOOM, EXTENT, MINOR, TileFormatError, decode_road_tile, meters_per_tile, tiles_in_radius, world_xy

MAX_RADIUS_M = 1500
MIN_RADIUS_M = 200
MAX_TILES = 16
MAX_POINTS = 2500
MINOR_REACH_M = 400.0
MIN_STEP_M = {0: 8.0, 1: 6.0, 2: 4.0, 3: 4.0, 4: 6.0}
MAX_CONTROLS, CONTROL_REACH_M = 200, 500.0  # the phone asks again after 300 m, so nearer signs are enough
CONTROL_NAMES = ('stop', 'light', 'yield')  # road_tiles STOP_SIGN, TRAFFIC_SIGNALS, YIELD_SIGN


def parse_query(query):
  """{'latitude': [...], 'longitude': [...], 'radius': [...]} from parse_qs -> (lat, lon, radius) or ValueError."""
  if set(query) != {'latitude', 'longitude', 'radius'} or any(len(v) != 1 for v in query.values()):
    raise ValueError('Invalid road request')
  latitude, longitude, radius = float(query['latitude'][0]), float(query['longitude'][0]), int(query['radius'][0])
  if not (math.isfinite(latitude) and math.isfinite(longitude) and -85 <= latitude <= 85 and -180 <= longitude <= 180):
    raise ValueError('Invalid road request')
  if not MIN_RADIUS_M <= radius <= MAX_RADIUS_M:
    raise ValueError('Invalid road request')
  return latitude, longitude, radius


def _thin(line, step):
  keep = [0]
  for i in range(1, len(line) - 1):
    if math.hypot(*(line[i] - line[keep[-1]])) >= step:
      keep.append(i)
  keep.append(len(line) - 1)
  return line[keep]


class DriveRoads:
  def __init__(self, store=None):
    self.store = store

  def nearby(self, latitude, longitude, radius):
    if self.store is None:
      from openpilot.starpilot.navigation.offline_roads import TileStore
      self.store = TileStore()
    cx, cy = world_xy(latitude, longitude, DATA_ZOOM)
    per_tile = meters_per_tile(latitude, DATA_ZOOM)
    reach = radius * 1.15
    roads, controls, points, found = [], [], 0, 0
    # Nearest tiles first, so the point budget always covers where the car is.
    keys = sorted(tiles_in_radius(latitude, longitude, radius, DATA_ZOOM), key=lambda k: (k.x + 0.5 - cx) ** 2 + (k.y + 0.5 - cy) ** 2)
    for key in keys[:MAX_TILES]:
      raw = self.store.read(key)
      if raw is None:
        continue
      try:
        tile = decode_road_tile(key, raw)
      except TileFormatError:
        continue
      found += 1
      for cls, x, y in tile.controls.tolist():
        east, north = (key.x + x / EXTENT - cx) * per_tile, -(key.y + y / EXTENT - cy) * per_tile
        if len(controls) < MAX_CONTROLS and math.hypot(east, north) <= min(reach, CONTROL_REACH_M):
          controls.append({'k': CONTROL_NAMES[int(cls)], 'e': round(east, 1), 'n': round(north, 1)})
      for road_class in sorted(tile.lines):
        coords, offsets = tile.lines[road_class]
        local = np.empty_like(coords, dtype=np.float64)
        local[:, 0] = (key.x + coords[:, 0] / EXTENT - cx) * per_tile
        local[:, 1] = -(key.y + coords[:, 1] / EXTENT - cy) * per_tile
        for start, end in zip(offsets[:-1], offsets[1:], strict=True):
          line = local[start:end]
          # Service roads and alleys only matter close by; they are most of the lines in a city.
          if len(line) < 2 or float(np.min(np.hypot(line[:, 0], line[:, 1]))) > (MINOR_REACH_M if road_class == MINOR else reach):
            continue
          line = _thin(line, MIN_STEP_M.get(int(road_class), 6.0))
          if points + len(line) > MAX_POINTS:
            return self._result(latitude, longitude, roads, controls, found, truncated=True)
          points += len(line)
          roads.append({'c': int(road_class), 'p': [round(float(v), 1) for v in line.reshape(-1)]})
    return self._result(latitude, longitude, roads, controls, found, truncated=False)

  @staticmethod
  def _result(latitude, longitude, roads, controls, found, truncated):
    return {'origin': {'latitude': latitude, 'longitude': longitude}, 'roads': roads, 'controls': controls, 'tiles': found,
            'truncated': truncated}
