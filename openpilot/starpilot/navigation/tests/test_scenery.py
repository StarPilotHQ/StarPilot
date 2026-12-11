import math

import numpy as np

from openpilot.starpilot.navigation import building_tiles as bt
from openpilot.starpilot.navigation import scenery as sc
from openpilot.starpilot.navigation.road_tiles import EXTENT, TileKey
from openpilot.starpilot.navigation.tests.test_building_tiles import _bytes, _polygon, _tag, _value_message
from openpilot.starpilot.navigation.tests.test_road_tiles import _varint, _zigzag


def _line(points) -> list[int]:
  geometry, x, y = [9, _zigzag(points[0][0]), _zigzag(points[0][1])], points[0][0], points[0][1]
  geometry.append(2 | ((len(points) - 1) << 3))
  for px, py in points[1:]:
    geometry += [_zigzag(px - x), _zigzag(py - y)]
    x, y = px, py
  return geometry


def _layer(name: str, features) -> bytes:
  """features: (geometry type, geometry commands, {property: value})."""
  keys, values, body = [], [], b""
  for kind, geometry, props in features:
    tags = []
    for k, v in props.items():
      keys += [k] if k not in keys else []
      values += [v] if v not in values else []
      tags += [keys.index(k), values.index(v)]
    feature = _bytes(2, b"".join(_varint(t) for t in tags)) + _tag(3, 0) + _varint(kind)
    feature += _bytes(4, b"".join(_varint(g) for g in geometry))
    body += _bytes(2, feature)
  layer = _bytes(1, name.encode()) + body
  layer += b"".join(_bytes(3, k.encode()) for k in keys) + b"".join(_bytes(4, _value_message(v)) for v in values)
  layer += _tag(5, 0) + _varint(EXTENT) + _tag(15, 0) + _varint(2)
  return _bytes(3, layer)


def _point(x, y):
  return [9, _zigzag(x), _zigzag(y)]


PARK = [(100, 100), (1100, 100), (1100, 900), (100, 900)]  # clockwise with y down: an exterior ring


def sample_tile() -> bytes:
  return (
    _layer("landuse", [(3, _polygon([PARK]), {"class": "park"}), (3, _polygon([[(0, 0), (8, 0), (8, 8), (0, 8)]]), {"class": "grass"}),
                       (3, _polygon([[(2000, 2000), (2400, 2000), (2400, 2400), (2000, 2400)]]), {"class": "residential"})])
    + _layer("water", [(3, _polygon([[(3000, 3000), (3600, 3000), (3600, 3600), (3000, 3600)]]), {})])
    + _layer("road", [(2, _line([(0, 2048), (4096, 2048)]), {"class": "street"}),
                      (2, _line([(500, 1000), (500, 1900)]), {"class": "path", "type": "sidewalk"}),
                      (2, _line([(1500, 1980), (1500, 2120)]), {"class": "path", "type": "crossing"}),
                      (2, _line([(0, 3900), (4096, 3900)]), {"class": "major_rail"}),
                      (1, _point(700, 2048), {"class": "stop_sign"})])
    + _layer("structure", [(2, _line([(200, 1000), (900, 1000)]), {"class": "fence", "type": "fence"}),
                           (2, _line([(200, 1100), (900, 1100)]), {"class": "hedge"}),
                           (1, _point(2600, 2048), {"class": "crosswalk"}), (1, _point(1500, 2050), {"class": "crosswalk"}),
                           (1, _point(5000, 2048), {"class": "crosswalk"})])
    + _layer("poi_label", [(1, _point(600, 500), {"class": "food_and_drink", "name": "Corner Cafe", "maki": "cafe"}),
                           (1, _point(650, 520), {"class": "park_like"})])
    + _layer("transit_stop_label", [(1, _point(3000, 2000), {"mode": "bus", "name": ""}),
                                    (1, _point(3010, 2010), {"mode": "bus", "name": "Main at First"}),
                                    (1, _point(3500, 2100), {"mode": "rail", "name": "Station"})])
  )


def _area(tris) -> float:
  u, v = tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]
  return 0.5 * float(np.abs(u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]).sum())


def test_scenery_decodes_from_the_layers_mapbox_sends():
  buildings, controls, scene = bt.decode_mvt_all(sample_tile())
  assert controls == [(bt.STOP_SIGN, 700.0, 2048.0)]
  assert sorted(sc.AREA_NAMES[k] for k in scene.area_kinds) == ["park", "water"], "tiny patches and residential are left out"
  park = scene.triangles[scene.area_kinds[scene.triangle_area] == sc.PARK]
  assert math.isclose(_area(park), 1000 * 800, rel_tol=1e-6)
  assert sorted(sc.LINE_NAMES[k] for k in scene.line_kinds) == ["crossing", "fence", "hedge", "rail", "sidewalk"]
  names = [sc.POINT_NAMES[k] for k in scene.point_kinds]
  assert names.count("place") == 1 and scene.labels[names.index("place")] == "Corner Cafe", "unnamed places are left out"
  assert names.count("bus_stop") == 1 and scene.labels[names.index("bus_stop")] == "Main at First", "a stop's twin merges"
  walks = [a for k, a in zip(scene.point_kinds, scene.point_angles, strict=True) if k == sc.CROSSWALK]
  assert walks == [0, 0], "the buffer's copy is dropped; each crosswalk takes the street's direction"


def test_scenery_round_trips_through_the_stored_tile():
  buildings, controls, scene = bt.decode_mvt_all(sample_tile())
  tile = bt.decode_building_tile(TileKey(15, 1, 2), bt.encode_building_tile(buildings, controls, scene))
  got = tile.scene
  np.testing.assert_array_equal(got.area_kinds, scene.area_kinds)
  np.testing.assert_allclose(got.triangles, np.rint(scene.triangles))
  np.testing.assert_array_equal(got.line_offsets, scene.line_offsets)
  np.testing.assert_allclose(got.line_points, np.rint(scene.line_points))
  assert got.labels == scene.labels and got.point_angles.tolist() == scene.point_angles.tolist()
  assert bt.decode_building_tile(TileKey(15, 1, 2), bt.encode_building_tile(buildings, controls, scene), controls_only=True).scene.labels


def test_triangulation_covers_a_concave_outline_once():
  ring = np.array([(0, 0), (10, 0), (10, 10), (5, 4), (0, 10)], dtype=float)
  for r in (ring, ring[::-1]):
    tris = r[sc.triangulate(r)]
    assert len(tris) == 3 and math.isclose(_area(tris), abs(sc.signed_area(r)))


def test_corrupt_scenery_is_rejected():
  body = sc.encode(bt.decode_mvt_all(sample_tile())[2])
  for bad in (body[:-1], body[:5]):
    try:
      sc.decode(bad)
    except bt.TileFormatError:
      continue
    raise AssertionError("truncated scenery decoded")
