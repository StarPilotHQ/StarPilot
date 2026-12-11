import struct

import numpy as np
import pytest

from openpilot.starpilot.navigation import building_tiles as bt, scenery
from openpilot.starpilot.navigation.road_tiles import EXTENT, TileFormatError, TileKey
from openpilot.starpilot.navigation.tests.test_road_tiles import _field, _varint, _zigzag


def _bytes(number, payload):
  return _field(number, 2, payload)


def _tag(number, wire):
  return _varint(number << 3 | wire)


def _value_message(value) -> bytes:
  if isinstance(value, str):
    return _bytes(1, value.encode())
  if isinstance(value, float):
    return _tag(3, 1) + struct.pack("<d", value)
  return _tag(5, 0) + _varint(value)


def _polygon(rings) -> list[int]:
  geometry, x, y = [], 0, 0
  for ring in rings:
    dx, dy = ring[0][0] - x, ring[0][1] - y
    geometry += [(1 & 7) | (1 << 3), _zigzag(dx), _zigzag(dy)]
    x, y = ring[0]
    geometry.append((2 & 7) | ((len(ring) - 1) << 3))
    for px, py in ring[1:]:
      geometry += [_zigzag(px - x), _zigzag(py - y)]
      x, y = px, py
    geometry.append((7 & 7) | (1 << 3))
  return geometry


def building_mvt(buildings, points=()) -> bytes:
  """A vector tile with a 'building' layer (each building is (rings, {property: value})) and a 'road' layer of
  (x, y, {property: value}) points."""
  keys, values, features = [], [], b""
  for rings, props in buildings:
    tags = []
    for k, v in props.items():
      if k not in keys:
        keys.append(k)
      if v not in values:
        values.append(v)
      tags += [keys.index(k), values.index(v)]
    feature = _bytes(2, b"".join(_varint(t) for t in tags)) + _tag(3, 0) + _varint(3)
    feature += _bytes(4, b"".join(_varint(g) for g in _polygon(rings)))
    features += _bytes(2, feature)
  layer = _bytes(1, b"building") + features
  layer += b"".join(_bytes(3, k.encode()) for k in keys) + b"".join(_bytes(4, _value_message(v)) for v in values)
  layer += _tag(5, 0) + _varint(EXTENT) + _tag(15, 0) + _varint(2)
  return _bytes(3, layer) + (_point_layer(points) if points else b"")


def _point_layer(points) -> bytes:
  keys, values, features = [], [], b""
  for x, y, props in points:
    tags = []
    for k, v in props.items():
      keys += [k] if k not in keys else []
      values += [v] if v not in values else []
      tags += [keys.index(k), values.index(v)]
    feature = _bytes(2, b"".join(_varint(t) for t in tags)) + _tag(3, 0) + _varint(1)
    feature += _bytes(4, b"".join(_varint(g) for g in (9, _zigzag(x), _zigzag(y))))
    features += _bytes(2, feature)
  layer = _bytes(1, b"road") + features
  layer += b"".join(_bytes(3, k.encode()) for k in keys) + b"".join(_bytes(4, _value_message(v)) for v in values)
  layer += _tag(5, 0) + _varint(EXTENT) + _tag(15, 0) + _varint(2)
  return _bytes(3, layer)


# Clockwise with y down: an MVT exterior ring. The hole runs the other way.
HOUSE = [(100, 100), (300, 100), (300, 300), (100, 300)]
HOLE = [(150, 150), (150, 250), (250, 250), (250, 150)]
L_SHAPE = [(1000, 1000), (1400, 1000), (1400, 1200), (1200, 1200), (1200, 1400), (1000, 1400)]


def test_buildings_decode_with_heights_and_keep_only_exterior_rings():
  data = building_mvt([
    ([HOUSE, HOLE], {"height": 7.5, "min_height": 0, "extrude": "true", "underground": "false"}),
    ([L_SHAPE], {"extrude": "true"}),                                       # no height: the default
    ([HOUSE], {"height": 12.0, "underground": "true"}),                     # underground: skipped
    ([HOUSE], {"height": 30.0, "extrude": "false"}),                        # part of another building: skipped
  ])
  buildings = bt.decode_mvt_buildings(data)
  assert len(buildings) == 2, "the hole is not a building, and hidden parts are skipped"
  (ring, height, base), (l_ring, l_height, _) = buildings
  assert ring.tolist() == [list(p) for p in HOUSE] and height == 7.5 and base == 0.0
  assert len(l_ring) == 6 and l_height == bt.DEFAULT_HEIGHT


def test_building_tile_round_trips_in_decimetres_and_rejects_corrupt_files():
  buildings = [(np.array(HOUSE, dtype=float), 7.53, 0.0), (np.array(L_SHAPE, dtype=float), 21.7, 3.0)]
  data = bt.encode_building_tile(buildings)
  tile = bt.decode_building_tile(TileKey(15, 1, 2), data)
  assert tile.offsets.tolist() == [0, 4, 10]
  assert tile.points[4:10].tolist() == [list(p) for p in L_SHAPE]
  assert tile.heights.tolist() == pytest.approx([7.5, 21.7]) and tile.bases.tolist() == pytest.approx([0.0, 3.0])
  for broken in (data[:-3], b"SPRT" + data[4:], data[:9]):
    with pytest.raises(TileFormatError):
      bt.decode_building_tile(TileKey(15, 1, 2), broken)
  empty = bt.decode_building_tile(TileKey(15, 1, 2), bt.encode_building_tile([]))
  assert len(empty.heights) == 0


def test_store_writes_atomically_and_trims_oldest_first(tmp_path):
  import os
  for i in range(4):
    assert bt.write_tile(tmp_path, TileKey(15, i, 0), b"x" * 100)
    os.utime(bt.tile_path(tmp_path, TileKey(15, i, 0)), (1000 + i, 1000 + i))
  bt.trim(tmp_path, max_bytes=250)
  assert [bt.tile_path(tmp_path, TileKey(15, i, 0)).is_file() for i in range(4)] == [False, False, True, True]
  assert not list(tmp_path.glob("**/*.tmp"))


def test_mesh_has_walls_and_a_roof_shaded_by_side():
  from openpilot.starpilot.ui.birds_eye_map import BUILDING_ROOF, building_mesh
  data = bt.encode_building_tile([(np.array(HOUSE, dtype=float), 6.0, 0.0), (np.array(L_SHAPE, dtype=float), 10.0, 0.0)])
  mesh = building_mesh(bt.decode_building_tile(TileKey(15, 5889, 12834), data))
  # House: 4 walls x 2 triangles + a 2-triangle roof. L: 6 walls x 2 + a 4-triangle roof.
  assert len(mesh.positions) == 3 * (8 + 2 + 12 + 4)
  z = mesh.positions[:, 2]
  assert set(np.round(z, 3)) == {0.0, 6.0, 10.0}
  roof = np.all(mesh.positions.reshape(-1, 3, 3)[:, :, 2] == mesh.positions.reshape(-1, 3, 3)[:, :1, 2], axis=1)
  assert roof.sum() == 2 + 4, "only the roofs are flat: the house's 2 triangles and the L's 4"
  walls = mesh.colors[:24 * 3:6, :3].astype(int).sum(axis=1)
  assert len(set(walls.tolist())) > 1, "walls facing the light are brighter than the others"
  assert (mesh.colors[:, :3].max(axis=1) <= max(BUILDING_ROOF)).all(), "muted: nothing brighter than the roofs"
  north, east = mesh.positions[:, 0], mesh.positions[:, 1]
  assert (north <= 0).all() and (east >= 0).all(), "metres south/east of the tile's top-left corner"


def test_stop_signs_lights_and_yields_decode_store_and_reach_the_mesh():
  data = building_mvt([([HOUSE], {"height": 6.0})], points=[
    (500, 600, {"class": "stop_sign", "type": "stop_sign"}),
    (700, 800, {"class": "traffic_signals", "type": "traffic_signals"}),
    (900, 100, {"class": "yield_sign", "type": "yield_sign"}),
    (50, 50, {"class": "turning_circle", "type": "turning_circle"}),        # not a traffic control
    (EXTENT + 20, 100, {"class": "stop_sign", "type": "stop_sign"}),        # the neighbour tile's, in the buffer
  ])
  buildings, controls = bt.decode_mvt_details(data)
  assert len(buildings) == 1
  assert controls == [(bt.STOP_SIGN, 500, 600), (bt.TRAFFIC_SIGNALS, 700, 800), (bt.YIELD_SIGN, 900, 100)]
  data = bt.encode_building_tile(buildings, controls)
  key = TileKey(15, 5889, 12834)
  tile = bt.decode_building_tile(key, data)
  markers = bt.decode_building_tile(key, data, controls_only=True)
  assert not markers.points.size and not markers.heights.size
  np.testing.assert_array_equal(markers.control_points, tile.control_points)
  np.testing.assert_array_equal(markers.control_classes, tile.control_classes)
  assert tile.control_classes.tolist() == [0, 1, 2] and tile.control_points.tolist() == [[500, 600], [700, 800], [900, 100]]
  from openpilot.starpilot.ui.birds_eye_map import building_mesh
  mesh = building_mesh(tile)
  assert mesh.controls[:, 0].tolist() == [0, 1, 2]
  assert (mesh.controls[:, 1] < 0).all() and (mesh.controls[:, 2] > 0).all(), "north/east of the tile's top-left corner"


def test_version_1_building_tiles_still_read_with_no_controls():
  data = bt.encode_building_tile([(np.array(HOUSE, dtype=float), 7.5, 0.0)])
  magic, _, count = bt._HEADER.unpack_from(data)
  import zlib
  body = zlib.decompress(data[bt._HEADER.size:])
  tail = bt._CONTROLS.size + len(scenery.encode(scenery.Scene()))
  old = bt._HEADER.pack(magic, 1, count) + zlib.compress(body[:-tail])
  tile = bt.decode_building_tile(TileKey(15, 1, 2), old)
  assert len(tile.heights) == 1 and len(tile.control_classes) == 0


def test_version_2_building_tiles_still_read_with_no_scenery():
  data = bt.encode_building_tile([(np.array(HOUSE, dtype=float), 7.5, 0.0)], [(bt.STOP_SIGN, 10.0, 20.0)])
  magic, _, count = bt._HEADER.unpack_from(data)
  import zlib
  body = zlib.decompress(data[bt._HEADER.size:])
  old = bt._HEADER.pack(magic, 2, count) + zlib.compress(body[:-len(scenery.encode(scenery.Scene()))])
  tile = bt.decode_building_tile(TileKey(15, 1, 2), old)
  assert len(tile.heights) == 1 and tile.control_classes.tolist() == [bt.STOP_SIGN] and not len(tile.scene.triangles)


def test_only_tiles_in_this_version_count_as_stored(tmp_path):
  path = tmp_path / "t.bt"
  assert not bt.current(path)
  data = bt.encode_building_tile([])
  path.write_bytes(data)
  assert bt.current(path)
  magic, _, count = bt._HEADER.unpack_from(data)
  path.write_bytes(bt._HEADER.pack(magic, 2, count) + data[bt._HEADER.size:])
  assert not bt.current(path), "an older tile is fetched again for the scenery it lacks"
