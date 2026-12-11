"""The ground around the buildings, for the 3D drive render: what a z15 Mapbox Streets tile carries besides
buildings and traffic controls.

Areas (parks, grass, woods, water, parking...) are triangulated here, once per downloaded tile, so the render never
triangulates. Lines (sidewalks, paths, rail, fences, hedges, streams, crossings) stay polylines. Points are places
with a name, bus stops and crosswalks (with the direction of the road they cross).

Pure functions: no network, GPU or process state. Coordinates are tile units (0..EXTENT, y down).
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

import numpy as np

from openpilot.starpilot.navigation.road_tiles import EXTENT, TileFormatError, _fields, _packed

PARK, GRASS, PITCH, WOOD, SAND, PARKING, WETLAND, WATER, SITE = range(9)
AREA_NAMES = ("park", "grass", "pitch", "wood", "sand", "parking", "wetland", "water", "site")
_AREA_OF = {
  "park": PARK, "cemetery": PARK, "golf_course": PARK, "grass": GRASS, "agriculture": GRASS, "pitch": PITCH,
  "wood": WOOD, "scrub": WOOD, "sand": SAND, "parking": PARKING, "wetland": WETLAND, "wetland_noveg": WETLAND,
  "school": SITE, "hospital": SITE,
}

SIDEWALK, FOOTPATH, CYCLEWAY, CROSSING, RAIL, FENCE, WALL, HEDGE, STREAM, STEPS = range(10)
LINE_NAMES = ("sidewalk", "footpath", "cycleway", "crossing", "rail", "fence", "wall", "hedge", "stream", "steps")
_PATH_TYPE = {"sidewalk": SIDEWALK, "crossing": CROSSING, "cycleway": CYCLEWAY, "steps": STEPS}
_MOTOR_ROADS = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary",
                "secondary_link", "tertiary", "tertiary_link", "street", "street_limited", "service"}

PLACE, BUS_STOP, CROSSWALK, RAIL_CROSSING = range(4)
POINT_NAMES = ("place", "bus_stop", "crosswalk", "rail_crossing")
PLACE_CLASSES = ("arts_and_entertainment", "building", "commercial_services", "education", "food_and_drink",
                 "food_and_drink_stores", "general", "historic", "industrial", "landmark", "lodging", "medical",
                 "motorist", "park_like", "place_like", "public_facilities", "religion", "sport_and_leisure",
                 "store_like", "visitor_amenities")
_PLACE_CLASS = {name: i for i, name in enumerate(PLACE_CLASSES)}
NO_ANGLE = 255

SIMPLIFY = 4.0            # tile units (about 1 m at z15): area outlines are this close to the map's
MAX_RING = 400            # points kept per area outline
MIN_AREA = 400.0          # tile units^2 (about 25 m^2): smaller patches are dropped
MAX_LABEL = 40            # bytes of a place name
CROSSWALK_REACH = 80.0    # tile units: the road a crosswalk point crosses is looked for this close
MAX_ITEMS = 20000
STOP_MERGE = 120.0        # tile units (about 30 m): bus stops closer than this are one stop

_COUNTS = struct.Struct("<III")


@dataclass(frozen=True)
class Scene:
  area_kinds: np.ndarray = field(default_factory=lambda: np.empty(0, np.uint8))           # (A,)
  triangles: np.ndarray = field(default_factory=lambda: np.empty((0, 3, 2), np.float32))  # (T, 3, 2) tile units
  triangle_area: np.ndarray = field(default_factory=lambda: np.empty(0, np.int32))        # (T,) index into area_kinds
  line_kinds: np.ndarray = field(default_factory=lambda: np.empty(0, np.uint8))           # (L,)
  line_points: np.ndarray = field(default_factory=lambda: np.empty((0, 2), np.float32))   # (P, 2)
  line_offsets: np.ndarray = field(default_factory=lambda: np.zeros(1, np.int32))         # (L + 1,)
  point_kinds: np.ndarray = field(default_factory=lambda: np.empty(0, np.uint8))          # (N,)
  point_classes: np.ndarray = field(default_factory=lambda: np.empty(0, np.uint8))        # (N,) PLACE_CLASSES index
  point_angles: np.ndarray = field(default_factory=lambda: np.empty(0, np.uint8))         # (N,) degrees 0..179, or NO_ANGLE
  points: np.ndarray = field(default_factory=lambda: np.empty((0, 2), np.float32))        # (N, 2)
  labels: tuple = ()                                                                       # (N,) str

  def line(self, i: int) -> np.ndarray:
    return self.line_points[self.line_offsets[i]:self.line_offsets[i + 1]]


@dataclass
class _Building:
  areas: list = field(default_factory=list)    # (kind, ring)
  lines: list = field(default_factory=list)    # (kind, line)
  points: list = field(default_factory=list)   # (kind, class, x, y, label)
  crosswalks: list = field(default_factory=list)
  roads: list = field(default_factory=list)    # motor road lines, for the crosswalks' direction


def _geometry(geometry: list[int], closed: bool) -> list[np.ndarray]:
  """Parts (rings when closed, else lines) from MVT geometry commands (zigzag deltas)."""
  parts, current = [], []
  x = y = i = 0
  while i < len(geometry):
    command, count = geometry[i] & 7, geometry[i] >> 3
    i += 1
    if command == 7:
      if closed and len(current) >= 3:
        parts.append(np.asarray(current, dtype=np.float64))
      current = []
      continue
    if command not in (1, 2) or i + 2 * count > len(geometry):
      raise TileFormatError("bad geometry command")
    for _ in range(count):
      dx, dy = geometry[i], geometry[i + 1]
      i += 2
      x += (dx >> 1) ^ -(dx & 1)
      y += (dy >> 1) ^ -(dy & 1)
      if command == 1:
        if not closed and len(current) >= 2:
          parts.append(np.asarray(current, dtype=np.float64))
        current = [(x, y)]
      else:
        current.append((x, y))
  if not closed and len(current) >= 2:
    parts.append(np.asarray(current, dtype=np.float64))
  return parts


def signed_area(ring: np.ndarray) -> float:
  """Shoelace area in tile units (y down): positive for an MVT exterior ring."""
  x, y = ring[:, 0], ring[:, 1]
  return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(np.roll(x, -1), y))


def simplify(points: np.ndarray, tolerance: float = SIMPLIFY) -> np.ndarray:
  """Douglas-Peucker on an open polyline (iterative)."""
  n = len(points)
  if n <= 2:
    return points
  keep = np.zeros(n, dtype=bool)
  keep[0] = keep[-1] = True
  stack = [(0, n - 1)]
  while stack:
    lo, hi = stack.pop()
    if hi - lo < 2:
      continue
    a, b = points[lo], points[hi]
    ab = b - a
    length = math.hypot(*ab)
    seg = points[lo + 1:hi]
    if length < 1e-9:
      d = np.hypot(*(seg - a).T)
    else:
      d = np.abs(ab[0] * (seg[:, 1] - a[1]) - ab[1] * (seg[:, 0] - a[0])) / length
    k = int(np.argmax(d))
    if d[k] > tolerance:
      mid = lo + 1 + k
      keep[mid] = True
      stack += [(lo, mid), (mid, hi)]
  return points[keep]


def _ring_points(ring: np.ndarray) -> np.ndarray:
  if len(ring) >= 2 and np.allclose(ring[0], ring[-1]):
    ring = ring[:-1]
  closed = np.vstack((ring, ring[:1]))
  out = simplify(closed)[:-1]
  if len(out) > MAX_RING:
    out = out[np.linspace(0, len(out) - 1, MAX_RING).astype(int)]
  return out


def triangulate(ring: np.ndarray) -> np.ndarray:
  """(T, 3) vertex indices of a simple polygon by ear clipping; either winding. Self-touching outlines degrade to a
  fan over what is left rather than failing."""
  n = len(ring)
  if n < 3:
    return np.empty((0, 3), dtype=np.int32)
  pts = np.asarray(ring, dtype=np.float64)
  if signed_area(pts) < 0:  # work counter-clockwise in a y-down frame's terms: positive shoelace
    order = list(range(n - 1, -1, -1))
  else:
    order = list(range(n))
  idx = order
  out = []
  stall = 0
  k = 0
  while len(idx) > 3 and stall < len(idx):
    m = len(idx)
    i0, i1, i2 = idx[(k - 1) % m], idx[k % m], idx[(k + 1) % m]
    a, b, c = pts[i0], pts[i1], pts[i2]
    cross = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    ear = cross > 1e-9
    if ear:
      others = np.asarray([j for j in idx if j not in (i0, i1, i2)], dtype=np.int64)
      if len(others):
        p = pts[others]
        d1 = (b[0] - a[0]) * (p[:, 1] - a[1]) - (b[1] - a[1]) * (p[:, 0] - a[0])
        d2 = (c[0] - b[0]) * (p[:, 1] - b[1]) - (c[1] - b[1]) * (p[:, 0] - b[0])
        d3 = (a[0] - c[0]) * (p[:, 1] - c[1]) - (a[1] - c[1]) * (p[:, 0] - c[0])
        ear = not np.any((d1 >= 0) & (d2 >= 0) & (d3 >= 0))
    if ear:
      out.append((i0, i1, i2))
      del idx[k % m]
      stall = 0
      k = max(k - 1, 0)
    else:
      k += 1
      stall += 1
  if len(idx) == 3:
    out.append(tuple(idx))
  elif len(idx) > 3:
    out += [(idx[0], idx[j], idx[j + 1]) for j in range(1, len(idx) - 1)]
  return np.asarray(out, dtype=np.int32).reshape(-1, 3)


def _props(tags, keys, values) -> dict:
  return {keys[tags[k]]: values[tags[k + 1]] for k in range(0, len(tags) - 1, 2)
          if tags[k] < len(keys) and tags[k + 1] < len(values)}


def _features(features):
  for feature in features:
    tags, kind, geometry = [], 0, []
    for ff, fw, value in _fields(bytes(feature)):
      if ff == 2 and fw == 2:
        tags = _packed(value)
      elif ff == 3 and fw == 0:
        kind = value
      elif ff == 4 and fw == 2:
        geometry = _packed(value)
    yield tags, kind, geometry


def _inside(x: float, y: float, scale: float) -> bool:
  return 0 <= x < EXTENT / scale and 0 <= y < EXTENT / scale  # the buffer's copies belong to the neighbour tile


def collect(name: str, features, keys, values, scale: float, into: _Building) -> None:
  """Gather one decoded MVT layer's scenery into `into` (tile units, already scaled to EXTENT)."""
  for tags, kind, geometry in _features(features):
    props = _props(tags, keys, values)
    cls = str(props.get("class", ""))
    typ = str(props.get("type", ""))
    if name in ("landuse", "landuse_overlay", "water") and kind == 3:
      area = WATER if name == "water" else _AREA_OF.get(cls)
      if area is None:
        continue
      for ring in _geometry(geometry, closed=True):
        if signed_area(ring) * scale * scale >= MIN_AREA:  # exterior rings: holes are not cut
          into.areas.append((area, ring * scale))
    elif name == "road" and kind == 2:
      line = None
      if cls in ("path", "pedestrian"):
        line = _PATH_TYPE.get(typ, FOOTPATH)
      elif cls in ("major_rail", "minor_rail", "service_rail"):
        line = RAIL
      elif cls in _MOTOR_ROADS:
        into.roads += [part * scale for part in _geometry(geometry, closed=False)]
        continue
      if line is not None:
        into.lines += [(line, part * scale) for part in _geometry(geometry, closed=False)]
    elif name == "road" and kind == 1 and cls == "level_crossing" and len(geometry) >= 3:
      x, y = (geometry[1] >> 1) ^ -(geometry[1] & 1), (geometry[2] >> 1) ^ -(geometry[2] & 1)
      if _inside(x, y, scale):
        into.points.append((RAIL_CROSSING, 0, x * scale, y * scale, ""))
    elif name == "structure":
      if kind == 2 and cls in ("fence", "hedge"):
        line = HEDGE if cls == "hedge" else WALL if "wall" in typ else FENCE
        into.lines += [(line, part * scale) for part in _geometry(geometry, closed=False)]
      elif kind == 1 and cls == "crosswalk" and len(geometry) >= 3:
        x, y = (geometry[1] >> 1) ^ -(geometry[1] & 1), (geometry[2] >> 1) ^ -(geometry[2] & 1)
        if _inside(x, y, scale):
          into.crosswalks.append((x * scale, y * scale))
    elif name == "waterway" and kind == 2 and cls in ("stream", "stream_intermittent", "ditch", "drain"):
      into.lines += [(STREAM, part * scale) for part in _geometry(geometry, closed=False)]
    elif name in ("poi_label", "transit_stop_label") and kind == 1 and len(geometry) >= 3:
      x, y = (geometry[1] >> 1) ^ -(geometry[1] & 1), (geometry[2] >> 1) ^ -(geometry[2] & 1)
      if not _inside(x, y, scale):
        continue
      label = str(props.get("name", "") or "").strip()
      if name == "transit_stop_label":
        mode = str(props.get("mode", ""))
        if mode == "bus" or str(props.get("maki", "")) == "bus":
          into.points.append((BUS_STOP, 0, x * scale, y * scale, label))
      elif label:
        into.points.append((PLACE, _PLACE_CLASS.get(cls, _PLACE_CLASS["general"]), x * scale, y * scale, label))


LAYERS = ("landuse", "landuse_overlay", "water", "road", "structure", "waterway", "poi_label", "transit_stop_label")


def _road_angle(x: float, y: float, roads) -> int:
  """Degrees (0..179, tile frame) of the motor road nearest a point, or NO_ANGLE when none is close."""
  best, angle = CROSSWALK_REACH, NO_ANGLE
  for line in roads:
    a, b = line[:-1], line[1:]
    ab = b - a
    length2 = np.maximum((ab ** 2).sum(axis=1), 1e-9)
    t = np.clip(((x - a[:, 0]) * ab[:, 0] + (y - a[:, 1]) * ab[:, 1]) / length2, 0.0, 1.0)
    d = np.hypot(a[:, 0] + t * ab[:, 0] - x, a[:, 1] + t * ab[:, 1] - y)
    k = int(np.argmin(d))
    if d[k] < best:
      best = float(d[k])
      angle = int(round(math.degrees(math.atan2(ab[k, 1], ab[k, 0])))) % 180
  return angle


def finish(gathered: _Building) -> Scene:
  """Triangulate the areas, give each crosswalk its road's direction and pack everything as a Scene."""
  kinds, tris, owner = [], [], []
  for kind, ring in gathered.areas[:MAX_ITEMS]:
    pts = _ring_points(ring)
    if len(pts) < 3:
      continue
    t = triangulate(pts)
    if not len(t):
      continue
    owner.append(np.full(len(t), len(kinds), dtype=np.int32))
    kinds.append(kind)
    tris.append(pts[t])
  line_kinds, line_parts = [], []
  for kind, line in gathered.lines[:MAX_ITEMS]:
    pts = simplify(line, 1.0)
    if len(pts) >= 2:
      line_kinds.append(kind)
      line_parts.append(pts)
  points = []
  for p in sorted(gathered.points[:MAX_ITEMS], key=lambda p: not p[4]):  # named first: a stop's twin is dropped
    if p[0] == BUS_STOP and any(q[0] == BUS_STOP and math.hypot(p[2] - q[2], p[3] - q[3]) < STOP_MERGE for q in points):
      continue
    points.append(p)
  angles = [NO_ANGLE] * len(points)
  for x, y in gathered.crosswalks[:MAX_ITEMS]:
    points.append((CROSSWALK, 0, x, y, ""))
    angles.append(_road_angle(x, y, gathered.roads))
  offsets = np.zeros(len(line_parts) + 1, dtype=np.int32)
  if line_parts:
    np.cumsum([len(p) for p in line_parts], out=offsets[1:])
  return Scene(
    np.asarray(kinds, dtype=np.uint8),
    np.concatenate(tris).astype(np.float32) if tris else np.empty((0, 3, 2), np.float32),
    np.concatenate(owner) if owner else np.empty(0, np.int32),
    np.asarray(line_kinds, dtype=np.uint8),
    np.concatenate(line_parts).astype(np.float32) if line_parts else np.empty((0, 2), np.float32),
    offsets,
    np.asarray([p[0] for p in points], dtype=np.uint8),
    np.asarray([p[1] for p in points], dtype=np.uint8),
    np.asarray(angles, dtype=np.uint8),
    np.asarray([(p[2], p[3]) for p in points], dtype=np.float32).reshape(-1, 2),
    tuple(p[4] for p in points),
  )


def _i16(a: np.ndarray) -> bytes:
  return np.clip(np.rint(a), -32767, 32767).astype("<i2").tobytes()


def encode(scene: Scene) -> bytes:
  """Counts (areas, triangles, lines), area kinds, triangle owners and corners, line kinds, lengths and points, then
  the points (count, kinds, classes, angles, xy, label lengths, labels). Little-endian; int16 coordinates."""
  n_lines = len(scene.line_kinds)
  lengths = np.diff(scene.line_offsets).astype("<u2") if n_lines else np.empty(0, "<u2")
  body = _COUNTS.pack(len(scene.area_kinds), len(scene.triangles), n_lines)
  body += scene.area_kinds.astype("<u1").tobytes() + scene.triangle_area.astype("<u2").tobytes()
  body += _i16(scene.triangles.reshape(-1, 2))
  body += scene.line_kinds.astype("<u1").tobytes() + lengths.tobytes() + _i16(scene.line_points)
  labels = [label.encode("utf-8")[:MAX_LABEL] for label in scene.labels]
  body += struct.pack("<I", len(scene.point_kinds))
  body += scene.point_kinds.astype("<u1").tobytes() + scene.point_classes.astype("<u1").tobytes()
  body += scene.point_angles.astype("<u1").tobytes() + _i16(scene.points)
  body += np.asarray([len(b) for b in labels], dtype="<u1").tobytes() + b"".join(labels)
  return body


def decode(body: bytes, offset: int = 0) -> tuple[Scene, int]:
  """The Scene encoded at `offset`, and where it ends."""
  def take(n: int) -> memoryview:
    nonlocal offset
    if offset + n > len(body):
      raise TileFormatError("truncated scenery")
    out = memoryview(body)[offset:offset + n]
    offset += n
    return out
  n_areas, n_tris, n_lines = _COUNTS.unpack(take(_COUNTS.size))
  if max(n_areas, n_tris, n_lines) > 4 * MAX_ITEMS * MAX_RING:
    raise TileFormatError("bad scenery counts")
  area_kinds = np.frombuffer(take(n_areas), dtype="<u1").copy()
  owner = np.frombuffer(take(n_tris * 2), dtype="<u2").astype(np.int32)
  tris = np.frombuffer(take(n_tris * 12), dtype="<i2").reshape(n_tris, 3, 2).astype(np.float32)
  line_kinds = np.frombuffer(take(n_lines), dtype="<u1").copy()
  lengths = np.frombuffer(take(n_lines * 2), dtype="<u2").astype(np.int32)
  offsets = np.zeros(n_lines + 1, dtype=np.int32)
  np.cumsum(lengths, out=offsets[1:])
  line_points = np.frombuffer(take(int(offsets[-1]) * 4), dtype="<i2").reshape(-1, 2).astype(np.float32)
  (n_points,) = struct.unpack("<I", take(4))
  if n_points > 4 * MAX_ITEMS:
    raise TileFormatError("bad scenery point count")
  kinds = np.frombuffer(take(n_points), dtype="<u1").copy()
  classes = np.frombuffer(take(n_points), dtype="<u1").copy()
  angles = np.frombuffer(take(n_points), dtype="<u1").copy()
  points = np.frombuffer(take(n_points * 4), dtype="<i2").reshape(-1, 2).astype(np.float32)
  sizes = np.frombuffer(take(n_points), dtype="<u1")
  labels = tuple(bytes(take(int(s))).decode("utf-8", "replace") for s in sizes)
  if ((area_kinds >= len(AREA_NAMES)).any() or (owner >= max(n_areas, 1)).any() or (line_kinds >= len(LINE_NAMES)).any()
      or (kinds >= len(POINT_NAMES)).any() or (lengths < 2).any()):
    raise TileFormatError("bad scenery values")
  return Scene(area_kinds, tris, owner, line_kinds, line_points, offsets, kinds, classes, angles, points, labels), offset
