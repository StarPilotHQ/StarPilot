"""The road network under the 3D drive render: StarPilot's road-line tiles, placed by GPS.

Each tile's lines are built once, in metres north and east of its corner, and placed every frame by a pose, so the
map glides with the car without being rebuilt. Tiles come from disk only; navtilesd downloads them.
"""

from dataclasses import dataclass, field as dataclass_field
import math
from pathlib import Path
import pickle
import threading
import time

import numpy as np

from openpilot.starpilot.navigation.road_tiles import DATA_ZOOM, EXTENT, LINK, MAJOR, MINOR, MOTORWAY, STREET, lat_lon, \
  meters_per_tile, tiles_in_radius, world_xy

RADIUS_M = 400.0          # tiles touching this radius around the car are loaded
NEAR_M = 300.0            # tiles this close to the car are drawn
MAX_DEAD_RECKON_S = 1.5
GPS_JUMP_SLEW_MPS = 8.0  # m/s: a GPS fix far from wheel odometry pulls the map over, never snaps it
FEED_PERIOD_S = 0.1       # GPS is read at 10 Hz; frames between reads dead-reckon from the last fix
KEYS_PERIOD_S = 0.5
MIN_BEARING_SPEED = 1.5   # m/s: slower than this the GPS bearing is noise, so the last good one is kept
GPS_BEARING_TAU_S = 0.55
GYRO_BEARING_TAU_S = 2.5  # with the gyro turning the heading, GPS bearing (late in turns) only corrects slow drift
GYRO_MAX_AGE_NS = 300_000_000
TILE_CACHE = 12           # decoded tiles kept: the ring around the car plus a few just left behind
WIDTHS = {MOTORWAY: 11.0, MAJOR: 8.0, STREET: 6.5, LINK: 5.0, MINOR: 4.0}  # m
PAIR_CLASSES = (MAJOR, STREET)  # a road split around islands and medians is drawn as one road of steady width
PAIR_MAX_M = 20.0         # m: carriageways closer than this, running opposite ways, are one road
PAIR_COS = math.cos(math.radians(60.0))
PAIR_STEP_M = 4.0
PAIR_CELL_M = 40.0        # m: grid used to find nearby carriageways
PAIR_EASE_M = 24.0        # m over which a carriageway is eased onto the shared centre line
PAIR_TAPER_M = 15.0       # m over which a street joining a moved carriageway follows it
ALIGN_X = 12.0            # m ahead: where the map's road is matched to the model's
ALIGN_MAX_Y = 12.0
ALIGN_MAX_ANGLE = math.radians(25.0)
ROUTE_REACH_M = 1500.0    # the route this far around the car is drawn
ROUTE_REBUILD_M = 600.0   # rebuilt once the car is this far from where it was last cut
BUILDING_DRAW_M = 400.0   # building tiles touching this radius around the car are drawn
BUILDING_WALL = (52, 58, 67)     # muted, so the road, path and cars stay the brightest things on screen
BUILDING_ROOF = (77, 85, 96)
BUILDING_LIGHT = (-0.5, -0.6, 0.62)  # (north, east, up) toward the light: walls facing it are brighter


@dataclass(eq=False)
class Anchor:
  x: float                # world tile units of the frame's origin (a tile's top-left corner)
  y: float
  meters: float           # metres per tile here
  lines: tuple            # (road class, (N, 2) metres north/east of the origin)
  segments: np.ndarray    # (M, 2, 2) every line's segments, for alignment
  drawn: object = None    # the renderer's draw data, built with the geometry off the render thread


def local_lines(tiles, ax: float, ay: float, meters: float, radius: float = math.inf) -> list:
  """(road class, (N, 2) north/east metres) for each tile line with a point within `radius` of the origin."""
  out = []
  for tile in tiles:
    for road_class, (points, offsets) in tile.lines.items():
      north = (ay - (tile.key.y + points[:, 1] / EXTENT)) * meters
      east = (tile.key.x + points[:, 0] / EXTENT - ax) * meters
      local = np.stack((north, east), axis=1)
      near = np.maximum(np.abs(north), np.abs(east)) < radius
      for lo, hi in zip(offsets[:-1], offsets[1:], strict=True):
        if hi - lo >= 2 and near[lo:hi].any():
          out.append((int(road_class), local[lo:hi]))
  return out


def _densified(line: np.ndarray, step: float) -> np.ndarray:
  delta = np.diff(line, axis=0)
  counts = np.maximum(1, np.ceil(np.linalg.norm(delta, axis=1) / step).astype(np.int64))
  if not counts.size or counts.max() == 1:
    return line
  seg = np.repeat(np.arange(len(delta)), counts)
  frac = (np.arange(len(seg)) - np.repeat(np.cumsum(counts) - counts, counts) + 1) / np.repeat(counts, counts)
  return np.concatenate((line[:1], line[seg] + frac[:, None] * delta[seg]))


def _codes(points: np.ndarray) -> np.ndarray:
  grid = np.round(points * 4.0).astype(np.int64)
  return (grid[:, 0] << 32) ^ (grid[:, 1] & 0xFFFFFFFF)


def _directions(line: np.ndarray) -> np.ndarray:
  d = np.gradient(line, axis=0)
  return d / np.maximum(np.linalg.norm(d, axis=1, keepdims=True), 1e-9)


def _arc(line: np.ndarray) -> np.ndarray:
  return np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(line, axis=0), axis=1))))


def _tidy(line: np.ndarray, moved: np.ndarray) -> np.ndarray:
  """A moved line without the stubs, folds and sharp jogs the move can leave. Unmoved points stay put."""
  keep = [0]
  for k in range(1, len(line) - 1):
    step = line[k] - line[keep[-1]]
    if step @ step < 1.0:
      continue
    if len(keep) > 1 and step @ (line[keep[-1]] - line[keep[-2]]) <= 0.0:
      continue
    keep.append(k)
  keep.append(len(line) - 1)
  out = line[keep].copy()
  free = moved[keep][1:-1, None]
  for _ in range(3):
    if len(out) > 2:
      out[1:-1] += free * 0.5 * (0.5 * (out[:-2] + out[2:]) - out[1:-1])
  return out


def merge_carriageways(lines) -> list:
  """Opposite carriageways of one road, split around islands and medians, moved onto their shared centre line so
  the road is drawn at one steady width. Streets joining a moved carriageway follow it."""
  lines = [(cls, np.asarray(line, dtype=np.float64)) for cls, line in lines]
  shifts: dict[int, np.ndarray] = {}
  for cls in PAIR_CLASSES:
    ids = [i for i, (c, line) in enumerate(lines) if c == cls and len(line) >= 2]
    if len(ids) < 2:
      continue
    for i in ids:
      lines[i] = (cls, _densified(lines[i][1], PAIR_STEP_M))
    a = np.concatenate([lines[i][1][:-1] for i in ids])
    b = np.concatenate([lines[i][1][1:] for i in ids])
    owner = np.concatenate([np.full(len(lines[i][1]) - 1, i) for i in ids])
    ab = b - a
    length2 = np.maximum((ab ** 2).sum(axis=1), 1e-9)
    unit = ab / np.sqrt(length2)[:, None]
    cells = np.floor((a + b) * (0.5 / PAIR_CELL_M)).astype(np.int64)
    order = np.lexsort((cells[:, 1], cells[:, 0]))
    keys, starts = np.unique(cells[order], axis=0, return_index=True)
    bucket = {tuple(k): order[lo:hi] for k, lo, hi in zip(keys.tolist(), starts, np.append(starts[1:], len(order)), strict=True)}
    for i in ids:
      line = lines[i][1]
      d = _directions(line)
      gap = np.full(len(line), np.inf)
      toward = np.zeros_like(line)
      for start in range(0, len(line), 16):
        p, pd = line[start:start + 16], d[start:start + 16]
        lo = np.floor((p.min(axis=0) - PAIR_MAX_M) / PAIR_CELL_M).astype(int) - 1
        hi = np.floor((p.max(axis=0) + PAIR_MAX_M) / PAIR_CELL_M).astype(int) + 1
        found = [bucket[(x, y)] for x in range(lo[0], hi[0] + 1) for y in range(lo[1], hi[1] + 1) if (x, y) in bucket]
        if not found:
          continue
        inside = np.concatenate(found)
        inside = inside[(owner[inside] != i) & ((unit[inside] @ pd.mean(axis=0)) < -0.5)]
        if not len(inside):
          continue
        sa, sab, su = a[inside], ab[inside], unit[inside]
        t = np.clip(((p[:, None, :] - sa[None]) * sab[None]).sum(axis=2) / length2[inside][None], 0.0, 1.0)
        foot = sa[None] + t[..., None] * sab[None]
        dist = np.linalg.norm(foot - p[:, None, :], axis=2)
        dist[(pd @ su.T) > -PAIR_COS] = np.inf
        k = dist.argmin(axis=1)
        rows = np.arange(len(p))
        gap[start:start + 16] = dist[rows, k]
        toward[start:start + 16] = foot[rows, k] - p
      paired = gap < PAIR_MAX_M
      if not paired.any():
        continue
      normal = np.stack((-d[:, 1], d[:, 0]), axis=1)
      raw = np.where(paired[:, None], 0.5 * (toward * normal).sum(axis=1, keepdims=True) * normal, 0.0)
      arc = _arc(line)
      spacing = max(float(arc[-1]) / max(len(line) - 1, 1), 1e-3)
      half = max(1, int(round(PAIR_EASE_M / spacing)))
      kernel = np.exp(-0.5 * (np.arange(-half, half + 1) * spacing / (PAIR_EASE_M / 2)) ** 2)
      kernel /= kernel.sum()
      smooth = np.stack([np.convolve(np.pad(raw[:, c], half, mode='edge'), kernel, mode='valid') for c in (0, 1)], axis=1)
      ends = np.clip(np.minimum(arc, arc[-1] - arc) / PAIR_EASE_M, 0.0, 1.0)[:, None]
      shifts[i] = ends * smooth + (1.0 - ends) * raw
  if not shifts:
    return lines
  codes = np.concatenate([_codes(lines[i][1]) for i in shifts])
  deltas = np.concatenate(list(shifts.values()))
  codes, first = np.unique(codes, return_index=True)
  deltas = deltas[first]
  out = []
  for i, (cls, line) in enumerate(lines):
    if i in shifts:
      out.append((cls, _tidy(line + shifts[i], np.linalg.norm(shifts[i], axis=1) > 0.05)))
      continue
    mine = _codes(line)
    at = np.minimum(np.searchsorted(codes, mine), len(codes) - 1)
    hits = np.flatnonzero(codes[at] == mine)
    if not len(hits):
      out.append((cls, line))
      continue
    arc = _arc(line)
    w = np.clip(1.0 - np.abs(arc[:, None] - arc[hits][None]) / PAIR_TAPER_M, 0.0, 1.0)
    k = w.argmax(axis=1)
    rows = np.arange(len(line))
    delta = deltas[at[hits]][k] * w[rows, k][:, None]
    out.append((cls, _tidy(line + delta, np.linalg.norm(delta, axis=1) > 0.05)))
  return out


def tile_anchor(tile) -> Anchor:
  """One tile's lines in metres from its top-left corner."""
  latitude, _ = lat_lon(tile.key.x + 0.5, tile.key.y + 0.5, tile.key.z)
  meters = meters_per_tile(latitude, tile.key.z)
  lines = merge_carriageways(local_lines([tile], tile.key.x, tile.key.y, meters))
  return Anchor(float(tile.key.x), float(tile.key.y), meters, tuple(lines), segments_of(lines))


def route_anchor(route, ax: float, ay: float, reach: float = ROUTE_REACH_M) -> Anchor:
  """The route's runs within `reach` of world tile point (ax, ay), in metres north and east of it."""
  points = np.asarray(route, dtype=np.float64).reshape(-1, 2)
  n = float(1 << DATA_ZOOM)
  sin_lat = np.sin(np.radians(np.clip(points[:, 0], -85.05112878, 85.05112878)))
  wx = (points[:, 1] + 180.0) / 360.0 * n
  wy = (0.5 - np.log((1.0 + sin_lat) / (1.0 - sin_lat)) / (4.0 * math.pi)) * n
  meters = meters_per_tile(lat_lon(ax, ay)[0])
  local = np.column_stack(((ay - wy) * meters, (wx - ax) * meters))
  # Clip segments, including long highway spans with both route points outside the local square.
  start = local[:-1]
  delta = np.diff(local, axis=0)
  safe = np.where(delta != 0, delta, 1.0)
  t0, t1 = (-reach - start) / safe, (reach - start) / safe
  lo = np.maximum(0.0, np.where(delta != 0, np.minimum(t0, t1), -np.inf).max(axis=1))
  hi = np.minimum(1.0, np.where(delta != 0, np.maximum(t0, t1), np.inf).min(axis=1))
  hits = np.flatnonzero((lo < hi) & np.all((delta != 0) | (np.abs(start) <= reach), axis=1))
  lines = []
  run = []
  for i in hits:
    first, last = start[i] + lo[i] * delta[i], start[i] + hi[i] * delta[i]
    if run and not np.allclose(run[-1], first, rtol=0, atol=1e-6):
      lines.append((LINK, np.asarray(run)))
      run = []
    if not run:
      run.append(first)
    run.append(last)
  if run:
    lines.append((LINK, np.asarray(run)))
  return Anchor(ax, ay, meters, tuple(lines), segments_of(lines))


def segments_of(lines) -> np.ndarray:
  parts = [np.stack((line[:-1], line[1:]), axis=1) for _, line in lines]
  return np.concatenate(parts) if parts else np.empty((0, 2, 2))


def to_car(points, north: float, east: float, bearing: float, lateral: float = 0.0, turn: float = 0.0) -> np.ndarray:
  """North/east metres -> the car frame (x forward, y right), turned by `turn` and shifted `lateral` right."""
  m = pose_matrix(north, east, bearing, lateral, turn)
  p = np.asarray(points, dtype=np.float64)
  return p @ m[:2, :2].T + m[:2, 3]


def pose_matrix(north: float, east: float, bearing: float, lateral: float = 0.0, turn: float = 0.0) -> np.ndarray:
  """4x4 column-vector transform of to_car, for the GPU (z kept)."""
  theta = turn - bearing
  c, s = math.cos(theta), math.sin(theta)
  m = np.eye(4)
  m[:2, :2] = ((c, -s), (s, c))
  m[0, 3] = -(c * north - s * east)
  m[1, 3] = -(s * north + c * east) + lateral
  return m


def pose_matrices(poses, lateral: float = 0.0, turn: float = 0.0) -> np.ndarray:
  """pose_matrix of each (north, east, bearing), as one (K, 4, 4) array."""
  north, east, bearing = np.asarray(poses, dtype=np.float64).reshape(-1, 3).T
  theta = turn - bearing
  c, s = np.cos(theta), np.sin(theta)
  m = np.zeros((len(theta), 4, 4))
  m[:, 0, 0], m[:, 0, 1], m[:, 1, 0], m[:, 1, 1] = c, -s, s, c
  m[:, 2, 2] = m[:, 3, 3] = 1.0
  m[:, 0, 3] = -(c * north - s * east)
  m[:, 1, 3] = -(s * north + c * east) + lateral
  return m


def _inside(ring: np.ndarray, n: float, e: float) -> bool:
  inside = False
  j = len(ring) - 1
  for i in range(len(ring)):
    ni, ei = ring[i]
    nj, ej = ring[j]
    if (ei > e) != (ej > e) and n < (nj - ni) * (e - ei) / (ej - ei) + ni:
      inside = not inside
    j = i
  return inside


def in_buildings(meshes, points, lateral: float = 0.0, turn: float = 0.0) -> list[bool]:
  """Whether each car-frame (x, y) point lies inside a drawn building footprint, with the map placed as drawn."""
  out = [False] * len(points)
  if not len(points):
    return out
  query = np.asarray(points, dtype=np.float64).reshape(-1, 2)
  for mesh, pose in meshes:
    bounds = getattr(mesh, 'bounds', None)
    if bounds is None or not len(bounds):
      continue
    m = pose_matrix(*pose, lateral=lateral, turn=turn)
    rotation, shift = m[:2, :2], m[:2, 3]
    local = (query - shift) @ rotation  # car frame back to (north, east) in the tile's frame
    for k, (n, e) in enumerate(local):
      if out[k]:
        continue
      hits = np.nonzero((bounds[:, 0] <= n) & (n <= bounds[:, 2]) & (bounds[:, 1] <= e) & (e <= bounds[:, 3]))[0]
      out[k] = any(_inside(mesh.footprints[b], n, e) for b in hits)
  return out


def road_at(segments: np.ndarray, x: float = ALIGN_X, max_y: float = ALIGN_MAX_Y, max_angle: float = ALIGN_MAX_ANGLE):
  """(y, heading) where the nearest roughly forward map line crosses x ahead, from car-frame segments, or None."""
  if not len(segments):
    return None
  p0, p1 = segments[:, 0], segments[:, 1]
  dx, dy = p1[:, 0] - p0[:, 0], p1[:, 1] - p0[:, 1]
  with np.errstate(divide='ignore', invalid='ignore'):
    t = (x - p0[:, 0]) / dx
    y = p0[:, 1] + t * dy
    angle = np.arctan(dy / dx)
  ok = (np.abs(dx) > 1e-6) & (t >= 0) & (t <= 1) & (np.abs(y) < max_y) & (np.abs(angle) < max_angle)
  if not ok.any():
    return None
  i = np.flatnonzero(ok)[np.argmin(np.abs(y[ok]))]
  return float(y[i]), float(angle[i])


def _ear_clip(points: list[tuple[float, float]]) -> list[tuple[int, int, int]]:
  """Triangles (vertex indices) of a simple polygon given counter-clockwise (north/east plane, east as x)."""
  n = len(points)
  if n < 3:
    return []
  # Avoid NumPy scalar indexing inside the quadratic ear search.
  vertices = points
  idx = list(range(n))
  out = []
  def cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
  guard = 0
  while len(idx) > 3 and guard < 4 * n:
    guard += 1
    clipped = False
    for k in range(len(idx)):
      i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % len(idx)]
      a, b, c = vertices[i0], vertices[i1], vertices[i2]
      if cross(a, b, c) <= 1e-9:
        continue
      xmin, xmax = min(a[0], b[0], c[0]), max(a[0], b[0], c[0])
      ymin, ymax = min(a[1], b[1], c[1]), max(a[1], b[1], c[1])
      for j in idx:
        if j in (i0, i1, i2):
          continue
        point = vertices[j]
        if not (xmin <= point[0] <= xmax and ymin <= point[1] <= ymax):
          continue
        if cross(a, b, point) >= 0 and cross(b, c, point) >= 0 and cross(c, a, point) >= 0:
          break
      else:
        out.append((i0, i1, i2))
        del idx[k]
        clipped = True
        break
    if not clipped:
      break
  if len(idx) == 3:
    out.append(tuple(idx))
  elif len(idx) > 3:  # not simple: fall back to a fan over what is left
    out += [(idx[0], idx[k], idx[k + 1]) for k in range(1, len(idx) - 1)]
  return out


@dataclass(eq=False)
class BuildingMesh:
  key: tuple                  # (z, x, y) of its z15 tile
  frame: Anchor               # the tile's frame: positions are metres north/east of its top-left corner
  positions: np.ndarray       # float32 (V, 3): north, east, up
  colors: np.ndarray          # uint8 (V, 4)
  gpu: object = None          # the renderer's uploaded buffers
  controls: np.ndarray = dataclass_field(default_factory=lambda: np.empty((0, 3), dtype=np.float32))
  # (C, 3): class (building_tiles.STOP_SIGN / TRAFFIC_SIGNALS / YIELD_SIGN), north, east in the frame of positions
  scenery: object = None      # birds_eye_scenery.SceneryMesh, in the frame of positions
  scenery_gpu: dict = dataclass_field(default_factory=dict)  # the renderer's uploaded buffers per scenery list
  footprints: tuple = ()      # (north, east) ring of each building, in the frame of positions
  bounds: np.ndarray = dataclass_field(default_factory=lambda: np.empty((0, 4), dtype=np.float32))  # (B, 4) n0, e0, n1, e1


def building_mesh(tile) -> BuildingMesh:
  """Walls and a flat roof for each footprint of a BuildingTile, shaded by a fixed light, as a triangle list."""
  scale = 2 ** (tile.key.z - DATA_ZOOM)
  frame_x, frame_y = tile.key.x / scale, tile.key.y / scale
  meters = meters_per_tile(lat_lon(frame_x + 0.5 / scale, frame_y + 0.5 / scale)[0])
  size = meters / scale
  light = np.asarray(BUILDING_LIGHT, dtype=np.float64)
  light /= np.linalg.norm(light)
  positions, colors, rings = [], [], []
  ln, le, lu = light.tolist()
  roof = tuple(c * (0.85 + 0.15 * lu) for c in BUILDING_ROOF) + (255,)
  # Convert once per tile. Most footprints have only four sides.
  points = tile.points.tolist()
  for b in range(len(tile.heights)):
    ring = points[tile.offsets[b]:tile.offsets[b + 1]]
    if len(ring) >= 4 and all(abs(x - y) <= 1e-8 + 1e-5 * abs(y) for x, y in zip(ring[0], ring[-1])):
      ring.pop()
    if len(ring) < 3:
      continue
    # Reverse clockwise exterior rings for the counter-clockwise ear clipper in (east, north).
    flat = [(x / EXTENT * size, -y / EXTENT * size) for x, y in reversed(ring)]
    top, base = float(tile.heights[b]), float(tile.bases[b])
    rings.append(np.array([(n, e) for e, n in flat], dtype=np.float32))
    upper = [(n, e, top) for e, n in flat]
    for i, (e, n) in enumerate(flat):
      j = (i + 1) % len(flat)
      e1, n1 = flat[j]
      de, dn = e1 - e, n1 - n
      length = math.hypot(de, dn)
      if length <= 0.05:
        continue
      # Outward normal in (north, east) is (-de, dn) divided by edge length.
      shade = 0.62 + 0.38 * max(0.0, min(1.0, -de / length * ln + dn / length * le))
      rgba = tuple(c * shade for c in BUILDING_WALL) + (255,)
      lower = (n, e, base)
      positions.extend((lower, (n1, e1, base), upper[j], lower, upper[j], upper[i]))
      colors.extend([rgba] * 6)
    for i0, i1, i2 in _ear_clip(flat):
      positions.extend((upper[i0], upper[i1], upper[i2]))
      colors.extend([roof] * 3)
  frame = Anchor(frame_x, frame_y, meters, (), np.empty((0, 2, 2)))
  points = getattr(tile, 'control_points', np.empty((0, 2)))
  controls = np.column_stack((getattr(tile, 'control_classes', np.empty(0)), -points[:, 1] / EXTENT * size,
                              points[:, 0] / EXTENT * size)).astype(np.float32).reshape(-1, 3)
  scene = getattr(tile, 'scene', None)
  extras = None
  if scene is not None:
    from openpilot.starpilot.ui.birds_eye_scenery import scenery_mesh
    extras = scenery_mesh(scene, size)
  return BuildingMesh((tile.key.z, tile.key.x, tile.key.y), frame,
                      np.asarray(positions, dtype=np.float32).reshape(-1, 3), np.asarray(colors, dtype=np.uint8).reshape(-1, 4),
                      controls=controls, scenery=extras, footprints=tuple(rings),
                      bounds=np.array([(*r.min(axis=0), *r.max(axis=0)) for r in rings], dtype=np.float32).reshape(-1, 4))


def _log_warning(*args) -> None:
  try:
    from openpilot.common.swaglog import cloudlog
    from openpilot.starpilot.ui import view3d_log
    cloudlog.warning(*args)
    view3d_log.write("tile_error", message=args[0] % args[1:])
  except Exception:
    pass


def _log_event(name: str, **values) -> None:
  try:
    from openpilot.common.swaglog import cloudlog
    from openpilot.starpilot.ui import view3d_log
    cloudlog.event(name, **values)
    view3d_log.write(name, **values)
  except Exception:
    pass


class BuildingReader:
  """Building tiles from disk around the car, decoded and meshed on a worker thread."""

  def __init__(self, root: Path | None = None):
    if root is None:
      from openpilot.starpilot.navigation.building_tiles import buildings_root
      root = buildings_root()
    self.root = root
    self._lock = threading.Condition()
    self._wanted: tuple = ()
    self._tried: dict = {}           # key -> file mtime (or -1 missing) when last read
    self.meshes: dict = {}
    self._stopped = False
    self._mesher = None
    self._thread = threading.Thread(target=self._run, name='birds-eye-buildings', daemon=True)
    self._thread.start()

  def want(self, keys: tuple) -> None:
    with self._lock:
      if keys != self._wanted:
        self._wanted = keys
        self._lock.notify()

  def _mesh(self, key: tuple, path: Path):
    from openpilot.starpilot.ui import building_mesher
    if self._mesher is None:
      self._mesher, self._mesher_failures = building_mesher.Mesher(), 0
    if self._mesher_failures < 3:
      try:
        return self._mesher(key, path)
      except (OSError, EOFError, pickle.UnpicklingError):
        self._mesher_failures += 1
    return building_mesher.mesh(key, str(path))

  def _run(self) -> None:
    from openpilot.starpilot.navigation.building_tiles import tile_path
    from openpilot.starpilot.navigation.road_tiles import TileKey
    try:
      self._loop(tile_path, TileKey)
    finally:
      if self._mesher is not None:
        self._mesher.close()

  def _loop(self, tile_path, TileKey) -> None:
    while True:
      with self._lock:
        self._lock.wait(timeout=2.0)  # files arrive from navtilesd: look again every couple of seconds
        if self._stopped:
          return
        wanted = self._wanted
      decoded, failed, slowest = 0, 0, 0.0
      for key in wanted:
        path = tile_path(self.root, TileKey(*key))
        try:
          mtime = path.stat().st_mtime
        except OSError:
          mtime = -1.0
        if self._tried.get(key) == mtime:
          continue
        self._tried[key] = mtime
        if mtime < 0:
          continue
        started = time.perf_counter()
        try:
          mesh = self._mesh(key, path)
        except Exception as error:
          failed += 1
          _log_warning("3D view building tile %s unreadable: %s: %s", key, type(error).__name__, error)
          continue
        decoded += 1
        slowest = max(slowest, time.perf_counter() - started)
        with self._lock:
          self.meshes[key] = mesh
      if decoded or failed:
        _log_event("birds_eye_building_tiles", decoded=decoded, failed=failed, slowest_ms=round(slowest * 1000, 1),
                   held=len(self.meshes))
      with self._lock:
        self._tried = {key: stamp for key, stamp in self._tried.items() if key in self._wanted}
        for key in [k for k in self.meshes if k not in self._wanted]:
          self.meshes.pop(key)

  def snapshot(self) -> list:
    with self._lock:
      return list(self.meshes.values())

  def close(self) -> None:
    with self._lock:
      self._stopped = True
      self._lock.notify()


class MapUnderlay:
  """The tiles near the car, each with its pose; its tile reader and GPS feed start on first use.

  Each tile's geometry (and the renderer's draw data, via `decorate`) is built once, on the tile reader's thread,
  so driving never rebuilds anything on the render thread."""

  def __init__(self, reader=None, feed=None, clock=time.monotonic, gyro=None):
    self._reader, self._feed, self.clock = reader, feed, clock
    self._gyro = gyro
    self.vehicle_speed = None
    self._fix_seen = None
    self._fix_bearing: float | None = None
    self.decorate = None
    self.geometry: dict = {}
    self._bearing_at = -math.inf
    self._course_known = False
    self._course_sample = None
    self._bearing: float | None = None
    self._fix = None
    self._read_at = -math.inf
    self._keys: tuple = ()
    self._keys_at = -math.inf
    self._building = False
    self._car: tuple | None = None   # (world x, world y, metres ahead north, metres ahead east, bearing) this frame
    self._route: tuple = ((), None)  # (route, its Anchor)
    self.building_reader: BuildingReader | None = None

  def place(self, anchor):
    """(north, east, bearing) of the car in an anchor's frame this frame, or None before a fix."""
    if self._car is None:
      return None
    wx, wy, ahead_north, ahead_east, b = self._car
    return (anchor.y - wy) * anchor.meters + ahead_north, (wx - anchor.x) * anchor.meters + ahead_east, b

  def route(self, route):
    """(anchor, pose) of the route near the car, cut once and re-cut as the car moves on, or None."""
    if not route or self._car is None:
      return None
    held, anchor = self._route
    pose = self.place(anchor) if anchor is not None and held is route else None
    if pose is None or math.hypot(pose[0], pose[1]) > ROUTE_REBUILD_M:
      anchor = route_anchor(route, self._car[0], self._car[1])
      self._route = route, anchor
      pose = self.place(anchor)
    return (anchor, pose) if anchor.lines else None

  def update(self):
    """[(anchor, (north, east, bearing))] for the built tiles near the car, or None without a usable fix."""
    if self._reader is None:
      from openpilot.starpilot.ui.onroad_map import TileReader
      self._reader = TileReader(cache=TILE_CACHE)
    if self._feed is None:
      from openpilot.starpilot.ui.onroad_map import MapFeed
      self._feed = MapFeed()
    now = self.clock()
    if now - self._read_at >= FEED_PERIOD_S:
      self._read_at, self._fix = now, self._feed.read().fix
    fix = self._fix
    self.pose_error_m = None
    self.fix_age_ms = max(0.0, now - fix.monotonic) * 1000 if fix is not None else None
    if fix is None:
      self._car = None
      return None
    speed = fix.speed if math.isfinite(fix.speed) else 0.0
    dt = max(0.0, now - self._bearing_at)
    yaw_rate = self._yaw_rate()
    if yaw_rate is not None and self._bearing is not None:
      self._bearing += yaw_rate * min(dt, 0.5)
    if fix.bearing is not None and math.isfinite(fix.bearing) and (speed >= MIN_BEARING_SPEED or self._bearing is None):
      target = math.radians(fix.bearing)
      delta = math.remainder(target - (self._bearing or 0.0), math.tau)
      # A stationary startup course is a placeholder. Two distinct moving fixes
      # must agree after subtracting the intervening gyro turn before reseeding it.
      if not self._course_known and speed >= MIN_BEARING_SPEED:
        if self._bearing is None or abs(delta) < .45:
          self._course_known = True
        elif self._course_sample is not None:
          stamp, previous = self._course_sample
          if 0. < fix.monotonic - stamp <= 1.5 and abs(math.remainder(delta - previous, math.tau)) < .28:
            self._bearing = target
            self._car = None
            self._course_known = True
            delta = 0.
        if self._course_sample is None or self._course_sample[0] != fix.monotonic:
          self._course_sample = fix.monotonic, delta
      if self.vehicle_speed is not None and self._bearing is not None and yaw_rate is not None and abs(yaw_rate) > 0.06:
        delta = max(-0.1, min(0.1, delta))
      tau = GYRO_BEARING_TAU_S if yaw_rate is not None else GPS_BEARING_TAU_S
      self._bearing = target if self._bearing is None else self._bearing + delta * -math.expm1(-dt / tau)
    self._bearing_at = now
    if self._bearing is not None and fix is not self._fix_seen:
      self._fix_seen, self._fix_bearing = fix, self._bearing
    if self._bearing is None:
      self._car = None
      return None
    reader = self._reader
    if now - self._keys_at >= KEYS_PERIOD_S:
      self._keys_at, self._keys = now, tuple(tiles_in_radius(fix.latitude, fix.longitude, RADIUS_M))
      reader.want(self._keys)
      self.geometry = {key: anchor for key, anchor in self.geometry.items() if key in self._keys}
      missing = [tile for key, tile in reader.snapshot(self._keys).items() if key not in self.geometry]
      if missing and not self._building:
        self._building = True
        reader.submit(lambda: self._build(missing))
    b = self._bearing
    stale = now - fix.monotonic > MAX_DEAD_RECKON_S
    ahead = speed * min(max(now - fix.monotonic, 0.0), MAX_DEAD_RECKON_S)
    if yaw_rate is not None and self._fix_bearing is not None:
      b = self._fix_bearing + math.remainder(self._bearing - self._fix_bearing, math.tau) / 2  # along the arc since the fix
    wx, wy = world_xy(fix.latitude, fix.longitude)
    heading = self._bearing
    north_step, east_step = ahead * math.cos(b), ahead * math.sin(b)
    if (self._car is not None and self.vehicle_speed is not None and math.isfinite(self.vehicle_speed)
        and 0.0 < dt <= 0.25 and yaw_rate is not None):
      px, py, pn, pe, previous_heading = self._car
      scale = meters_per_tile(fix.latitude)
      mid = previous_heading + math.remainder(heading - previous_heading, math.tau) * 0.5
      distance = max(0.0, self.vehicle_speed) * dt
      north = (wy - py) * scale + pn + distance * math.cos(mid)
      east = (px - wx) * scale + pe + distance * math.sin(mid)
      error = math.hypot(north_step - north, east_step - east)
      self.pose_error_m = error
      if stale:
        north_step, east_step = north, east
      elif 0.0 < error < 15.0:
        weight = min(-math.expm1(-dt / 0.6), 2.4 * dt / error)
        north_step = north + weight * (north_step - north)
        east_step = east + weight * (east_step - east)
      elif error >= 15.0:
        weight = min(1.0, GPS_JUMP_SLEW_MPS * dt / error)
        north_step = north + weight * (north_step - north)
        east_step = east + weight * (east_step - east)
    self._car = (wx, wy, north_step, east_step, heading)
    placed = []
    for anchor in list(self.geometry.values()):
      north = (anchor.y - wy) * anchor.meters + north_step
      east = (wx - anchor.x) * anchor.meters + east_step
      # Distance from the car to the tile's square: north in [-meters, 0], east in [0, meters].
      gap = math.hypot(max(north, 0.0, -anchor.meters - north), max(-east, 0.0, east - anchor.meters))
      if gap < NEAR_M:
        placed.append((anchor, (north, east, heading)))
    return placed

  def _yaw_rate(self) -> float | None:
    """The car's turn rate in rad/s, clockwise from above like a bearing (deviceMotion), or None when stale or absent."""
    gyro = self._gyro
    if gyro is None:
      return None
    try:
      return gyro()
    except Exception:
      self._gyro = None
      return None

  def _build(self, tiles) -> None:
    try:
      for tile in tiles:
        anchor = tile_anchor(tile)
        if self.decorate is not None:
          anchor.drawn = self.decorate(anchor)
        self.geometry[tile.key] = anchor
    finally:
      self._building = False

  def road_name(self) -> str:
    """The name of the road mapd has the car on (MapFeed.road_name), '' when unknown."""
    name = getattr(self._feed, 'road_name', None)
    return str(name()) if name is not None else ''

  def lanes(self) -> int:
    """mapd's lane count in the car's direction (MapFeed.lanes), 0 when unknown."""
    lanes = getattr(self._feed, 'lanes', None)
    return int(lanes()) if lanes is not None else 0

  def turn_lanes(self, distance: float) -> tuple[str, ...]:
    turns = getattr(self._feed, 'turn_lanes', None)
    return turns(distance) if turns is not None else ()

  def buildings(self) -> list:
    """[(BuildingMesh, (north, east, bearing))] for the building tiles around the car."""
    if self._car is None:
      return []
    if self.building_reader is None:
      self.building_reader = BuildingReader()
    from openpilot.starpilot.navigation.building_tiles import wanted_tiles
    latitude, longitude = lat_lon(self._car[0], self._car[1])
    keys = tuple((k.z, k.x, k.y) for k in wanted_tiles(latitude, longitude, BUILDING_DRAW_M))
    self.building_reader.want(keys)
    return [(mesh, self.place(mesh.frame)) for mesh in self.building_reader.snapshot()]

  def close(self) -> None:
    if self._reader is not None:
      self._reader.close()
    if self.building_reader is not None:
      self.building_reader.close()


def new_underlay():
  """A MapUnderlay, or None where map tiles cannot be read."""
  try:
    return MapUnderlay(gyro=pose_yaw_rate())
  except Exception:
    return None


def pose_yaw_rate():
  """A reader of deviceMotion's yaw rate (device frame z points down, so positive turns right like a bearing), or None."""
  try:
    from openpilot.cereal import messaging
    sm = messaging.SubMaster(['deviceMotion'])
  except Exception:
    return None

  def read() -> float | None:
    sm.update(0)
    if sm.recv_frame['deviceMotion'] == 0 or not sm.valid['deviceMotion']:
      return None
    if time.monotonic_ns() - sm.logMonoTime['deviceMotion'] > GYRO_MAX_AGE_NS:
      return None
    rate = sm['deviceMotion'].angularVelocityDevice
    return float(rate.z) if rate.valid and math.isfinite(rate.z) else None
  return read
