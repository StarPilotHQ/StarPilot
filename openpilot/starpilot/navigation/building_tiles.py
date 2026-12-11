"""Building footprints and heights, traffic controls (stop signs, traffic lights, yield signs) and the scenery
around them (navigation.scenery), for the 3D drive render.

Mapbox Streets carries buildings (an outline and a height each) only from zoom 15, so they are fetched per z15
tile, separately from the z14 road-line tiles, and only while the 3D drive render is on. This
module keeps each tile's building layer as a small compact file; ``navtilesd`` owns the downloads and the
render reads the files.

Pure functions plus the on-disk store: no network, GPU or process state.
"""

from __future__ import annotations

import math
import os
import struct
import zlib
from dataclasses import dataclass, field as dataclass_field
from pathlib import Path

import numpy as np

from openpilot.starpilot.navigation import scenery
from openpilot.starpilot.navigation.road_tiles import EXTENT, MAX_DOWNLOAD_BYTES, TileFormatError, TileKey, _fields, \
  _packed, tiles_in_radius

BUILDING_ZOOM = 15
BUILDING_RADIUS_M = 450.0       # tiles touching this radius around the car are fetched
DEFAULT_HEIGHT = 4.0            # m, a building the map gives no height
MAX_HEIGHT = 250.0
MIN_AREA = 4.0                  # tile units^2 (z15: ~0.06 m^2 per unit^2); slivers are dropped
MAX_STORED_BYTES = 1024 * 1024
STORE_MAX_BYTES = 64 * 1024 * 1024

MAGIC = b"SPBT"
VERSION = 3               # 3 adds the scenery after the controls; 2 (controls) and 1 (buildings only) still read
_HEADER = struct.Struct("<4sBI")
_CONTROLS = struct.Struct("<I")

STOP_SIGN, TRAFFIC_SIGNALS, YIELD_SIGN = range(3)
CONTROL_CLASSES = {"stop_sign": STOP_SIGN, "traffic_signals": TRAFFIC_SIGNALS, "yield_sign": YIELD_SIGN}


def buildings_root() -> Path:
  from openpilot.starpilot.navigation.offline_roads import roads_root
  return roads_root().parent / "buildings"


def tile_path(root: Path, key: TileKey) -> Path:
  return root / str(key.z) / str(key.x) / f"{key.y}.bt"


def wanted_tiles(latitude: float, longitude: float, radius_m: float = BUILDING_RADIUS_M) -> list[TileKey]:
  """z15 tiles around the car, nearest first."""
  return tiles_in_radius(latitude, longitude, radius_m, BUILDING_ZOOM)


def _rings(geometry: list[int]) -> list[np.ndarray]:
  """Closed rings from MVT polygon geometry (MoveTo, LineTo, ClosePath; zigzag deltas)."""
  rings, current = [], []
  x = y = i = 0
  while i < len(geometry):
    command, count = geometry[i] & 7, geometry[i] >> 3
    i += 1
    if command == 7:
      if len(current) >= 3:
        rings.append(np.asarray(current, dtype=np.float64))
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
        current = [(x, y)]
      else:
        current.append((x, y))
  return rings


def signed_area(ring: np.ndarray) -> float:
  """Shoelace area in tile units (y down): positive for an MVT exterior ring."""
  x, y = ring[:, 0], ring[:, 1]
  return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(np.roll(x, -1), y))


def _value(data) -> object:
  for field, wire, item in _fields(bytes(data)):
    if field == 1 and wire == 2:
      return bytes(item).decode("utf-8", "replace")
    if field == 2 and wire == 5:
      return struct.unpack("<f", bytes(item))[0]
    if field == 3 and wire == 1:
      return struct.unpack("<d", bytes(item))[0]
    if field in (4, 5) and wire == 0:
      return item
    if field == 6 and wire == 0:
      return (item >> 1) ^ -(item & 1)
    if field == 7 and wire == 0:
      return bool(item)
  return None


def _number(value, default: float) -> float:
  try:
    number = float(value)
  except (TypeError, ValueError):
    return default
  return number if math.isfinite(number) else default


def decode_mvt_buildings(data: bytes) -> list[tuple[np.ndarray, float, float]]:
  """(exterior ring (N, 2) in 0..EXTENT tile units, height m, base m) for each building of a vector tile."""
  return decode_mvt_details(data)[0]


def decode_mvt_details(data: bytes) -> tuple[list[tuple[np.ndarray, float, float]], list[tuple[int, float, float]]]:
  """(buildings, controls) of a vector tile: buildings as in decode_mvt_buildings, controls as (class, x, y) in tile
  units for the road layer's stop signs, traffic signals and yield signs."""
  buildings, controls, _ = decode_mvt_all(data, with_scenery=False)
  return buildings, controls


def decode_mvt_all(data: bytes, with_scenery: bool = True):
  """(buildings, controls, scenery.Scene or None) of a vector tile."""
  if data[:2] == b"\x1f\x8b":
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
      data = inflater.decompress(data, 4 * MAX_DOWNLOAD_BYTES)
    except zlib.error as error:
      raise TileFormatError("corrupt gzip tile") from error
    if inflater.unconsumed_tail:
      raise TileFormatError("vector tile too large")
  out, controls = [], []
  gathered = scenery._Building() if with_scenery else None
  wanted = ("building", "road") + (scenery.LAYERS if with_scenery else ())
  for field, wire, layer in _fields(data):
    if field != 3 or wire != 2:
      continue
    layer = bytes(layer)
    name, keys, values, features, extent = "", [], [], [], EXTENT
    for lf, lw, value in _fields(layer):
      if lf == 1 and lw == 2:
        name = bytes(value).decode("utf-8", "replace")
        if name not in wanted:
          break
      elif lf == 2 and lw == 2:
        features.append(value)
      elif lf == 3 and lw == 2:
        keys.append(bytes(value).decode("utf-8", "replace"))
      elif lf == 4 and lw == 2:
        values.append(_value(value))
      elif lf == 5 and lw == 0:
        extent = value
    if name not in wanted or extent <= 0:
      continue
    scale = EXTENT / extent
    if gathered is not None and name != "building":
      scenery.collect(name, features, keys, values, scale, gathered)
    if name == "road":
      controls += _controls(features, keys, values, scale)
      continue
    if name != "building":
      continue
    for feature in features:
      tags, kind, geometry = [], 0, []
      for ff, fw, value in _fields(bytes(feature)):
        if ff == 2 and fw == 2:
          tags = _packed(value)
        elif ff == 3 and fw == 0:
          kind = value
        elif ff == 4 and fw == 2:
          geometry = _packed(value)
      if kind != 3:
        continue
      props = {keys[tags[k]]: values[tags[k + 1]] for k in range(0, len(tags) - 1, 2)
               if tags[k] < len(keys) and tags[k + 1] < len(values)}
      if str(props.get("underground", "false")).lower() == "true" or str(props.get("extrude", "true")).lower() == "false":
        continue
      height = min(MAX_HEIGHT, max(1.0, _number(props.get("height"), DEFAULT_HEIGHT)))
      base = min(height - 0.5, max(0.0, _number(props.get("min_height"), 0.0)))
      for ring in _rings(geometry):
        if signed_area(ring) * scale * scale >= MIN_AREA:  # exterior rings only; holes are not drawn
          out.append((ring * scale if scale != 1.0 else ring, float(height), float(base)))
  return out, controls, (scenery.finish(gathered) if gathered is not None else None)


def _controls(features, keys, values, scale: float) -> list[tuple[int, float, float]]:
  out = []
  for feature in features:
    tags, kind, geometry = [], 0, []
    for ff, fw, value in _fields(bytes(feature)):
      if ff == 2 and fw == 2:
        tags = _packed(value)
      elif ff == 3 and fw == 0:
        kind = value
      elif ff == 4 and fw == 2:
        geometry = _packed(value)
    if kind != 1 or len(geometry) < 3 or geometry[0] & 7 != 1:
      continue
    props = {keys[tags[k]]: values[tags[k + 1]] for k in range(0, len(tags) - 1, 2)
             if tags[k] < len(keys) and tags[k + 1] < len(values)}
    cls = CONTROL_CLASSES.get(str(props.get("class", "")))
    if cls is None:
      continue
    x = (geometry[1] >> 1) ^ -(geometry[1] & 1)
    y = (geometry[2] >> 1) ^ -(geometry[2] & 1)
    if 0 <= x < EXTENT / scale and 0 <= y < EXTENT / scale:  # the buffer's copies belong to the neighbour tile
      out.append((cls, x * scale, y * scale))
  return out


def encode_building_tile(buildings, controls=(), scene: scenery.Scene | None = None) -> bytes:
  """Heights and bases in decimetres, ring lengths, delta-coded int32 points, then the controls (count, then class
  and int16 x, y each), then the scenery (scenery.encode); zlib-compressed."""
  rings = [np.clip(np.rint(ring), -32767, 32767).astype(np.int32) for ring, _, _ in buildings]
  keep = [i for i, ring in enumerate(rings) if 3 <= len(ring) <= 65535]
  heights = np.array([round(buildings[i][1] * 10) for i in keep], dtype="<u2")
  bases = np.array([round(buildings[i][2] * 10) for i in keep], dtype="<u2")
  lengths = np.array([len(rings[i]) for i in keep], dtype="<u2")
  coords = np.concatenate([rings[i] for i in keep]) if keep else np.empty((0, 2), dtype=np.int32)
  deltas = coords.copy()
  deltas[1:] -= coords[:-1]
  body = heights.tobytes() + bases.tobytes() + lengths.tobytes() + deltas.astype("<i4").tobytes()
  table = np.array([(c, round(x), round(y)) for c, x, y in controls], dtype=np.int32).reshape(-1, 3)
  body += _CONTROLS.pack(len(table)) + table[:, 0].astype("<u1").tobytes()
  body += np.clip(table[:, 1:], -32767, 32767).astype("<i2").tobytes()
  body += scenery.encode(scene if scene is not None else scenery.Scene())
  return _HEADER.pack(MAGIC, VERSION, len(keep)) + zlib.compress(body, 6)


@dataclass(frozen=True)
class BuildingTile:
  key: TileKey
  points: np.ndarray    # float32 (N, 2) tile units
  offsets: np.ndarray   # int32 (B + 1,) ring starts
  heights: np.ndarray   # float32 (B,) m
  bases: np.ndarray     # float32 (B,) m
  control_classes: np.ndarray = dataclass_field(default_factory=lambda: np.empty(0, dtype=np.uint8))           # (C,) STOP_SIGN / TRAFFIC_SIGNALS / YIELD_SIGN
  control_points: np.ndarray = dataclass_field(default_factory=lambda: np.empty((0, 2), dtype=np.float32))     # (C, 2) tile units
  scene: scenery.Scene = dataclass_field(default_factory=scenery.Scene)


def decode_building_tile(key: TileKey, raw: bytes, *, controls_only: bool = False) -> BuildingTile:
  if len(raw) < _HEADER.size or len(raw) > MAX_STORED_BYTES:
    raise TileFormatError("bad building tile size")
  magic, version, count = _HEADER.unpack_from(raw)
  if magic != MAGIC or not 1 <= version <= VERSION:
    raise TileFormatError("not a building tile")
  inflater = zlib.decompressobj()
  try:
    body = inflater.decompress(raw[_HEADER.size:], 32 * MAX_STORED_BYTES)
  except zlib.error as error:
    raise TileFormatError("corrupt building tile") from error
  if not inflater.eof or inflater.unused_data or inflater.unconsumed_tail:
    raise TileFormatError("truncated or padded building tile")
  if len(body) < count * 6:
    raise TileFormatError("truncated building tile")
  lengths = np.frombuffer(body, dtype="<u2", count=count, offset=count * 4).astype(np.int32)
  total = int(lengths.sum())
  end = count * 6 + total * 8
  if len(body) < end or (count and int(lengths.min()) < 3):
    raise TileFormatError("bad building tile lengths")
  classes, points = np.empty(0, dtype=np.uint8), np.empty((0, 2), dtype=np.float32)
  if version >= 2:
    if len(body) < end + _CONTROLS.size:
      raise TileFormatError("truncated building tile controls")
    (n,) = _CONTROLS.unpack_from(body, end)
    end += _CONTROLS.size
    if len(body) < end + n * 5 or (version == 2 and len(body) != end + n * 5):
      raise TileFormatError("bad building tile controls")
    classes = np.frombuffer(body, dtype="<u1", count=n, offset=end).copy()
    points = np.frombuffer(body, dtype="<i2", count=n * 2, offset=end + n).reshape(n, 2).astype(np.float32)
    if (classes >= len(CONTROL_CLASSES)).any():
      raise TileFormatError("bad building tile control class")
  elif len(body) != end:
    raise TileFormatError("bad building tile lengths")
  scene = scenery.Scene()
  if version >= 3:
    scene, scene_end = scenery.decode(body, end + len(classes) * 5)
    if scene_end != len(body):
      raise TileFormatError("bad building tile scenery")
  if controls_only:
    return BuildingTile(key, np.empty((0, 2), np.float32), np.zeros(1, np.int32), np.empty(0, np.float32),
                        np.empty(0, np.float32), classes, points, scene)
  heights = np.frombuffer(body, dtype="<u2", count=count, offset=0).astype(np.float32) / 10
  bases = np.frombuffer(body, dtype="<u2", count=count, offset=count * 2).astype(np.float32) / 10
  deltas = np.frombuffer(body, dtype="<i4", count=total * 2, offset=count * 6).reshape(total, 2)
  offsets = np.zeros(count + 1, dtype=np.int32)
  np.cumsum(lengths, out=offsets[1:])
  return BuildingTile(key, np.cumsum(deltas, axis=0).astype(np.float32), offsets, heights, bases, classes, points, scene)


def current(path: Path) -> bool:
  """True when a stored tile exists in this VERSION (an older one is fetched again, for what it lacks)."""
  try:
    with path.open("rb") as f:
      head = f.read(_HEADER.size)
  except OSError:
    return False
  return len(head) == _HEADER.size and head[:4] == MAGIC and head[4] == VERSION


def write_tile(root: Path, key: TileKey, data: bytes) -> bool:
  """Atomically store one tile. False when the disk refuses it."""
  path = tile_path(root, key)
  try:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)
    return True
  except OSError:
    return False


def store_size(root: Path) -> int:
  try:
    return sum(p.stat().st_size for p in root.glob("*/*/*.bt"))
  except OSError:
    return 0


def trim(root: Path, max_bytes: int = STORE_MAX_BYTES) -> int:
  """Delete the least recently written tiles past max_bytes. Returns the bytes left."""
  try:
    files = [(p.stat().st_mtime, p.stat().st_size, p) for p in root.glob("*/*/*.bt")]
  except OSError:
    return 0
  total = sum(size for _, size, _ in files)
  for _, size, path in sorted(files):
    if total <= max_bytes:
      break
    try:
      path.unlink()
      total -= size
    except OSError:
      pass
  return total
