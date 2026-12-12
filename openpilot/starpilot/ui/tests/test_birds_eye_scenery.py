import numpy as np

from openpilot.starpilot.navigation import building_tiles as bt
from openpilot.starpilot.navigation import scenery as sc
from openpilot.starpilot.navigation.road_tiles import TileKey
from openpilot.starpilot.navigation.tests.test_scenery import sample_tile
from openpilot.starpilot.ui import birds_eye_scenery as bes
from openpilot.starpilot.ui.birds_eye_map import building_mesh


def _mesh():
  buildings, controls, scene = bt.decode_mvt_all(sample_tile())
  return building_mesh(bt.decode_building_tile(TileKey(15, 9082, 11975), bt.encode_building_tile(buildings, controls, scene)))


def test_tile_scenery_splits_into_ground_marks_solids_and_places():
  extras = _mesh().scenery
  for positions, colors in (extras.ground, extras.solids):
    assert len(positions) and len(positions) % 3 == 0 and len(colors) == len(positions)
  assert (extras.ground[0][:, 2] == 0).all() and not len(extras.marks[0])
  assert extras.solids[0][:, 2].max() == bes.SOLID_STYLE[sc.HEDGE][0]
  assert (extras.ground[0][:, 0] <= 0).all() and (extras.ground[0][:, 1] >= -3).all(), "north/east of the top-left corner"
  assert extras.labels == ("Corner Cafe", "Main at First")
  assert extras.places[:, 0].tolist() == [sc.PLACE, sc.BUS_STOP]


def test_no_crosswalk_stripes_from_points_or_lines():
  scene = sc.Scene(point_kinds=np.array([sc.CROSSWALK], np.uint8), point_classes=np.zeros(1, np.uint8),
                   point_angles=np.array([0], np.uint8), points=np.array([[2048, 2048]], np.float32), labels=("",))
  marks = bes.scenery_mesh(scene, 1000.0).marks[0]
  assert not len(marks)
  crossing = sc.Scene(line_kinds=np.array([sc.CROSSING], np.uint8), line_points=np.array([[2048, 2000], [2048, 2100]], np.float32),
                      line_offsets=np.array([0, 2], np.int32), point_kinds=scene.point_kinds, point_classes=scene.point_classes,
                      point_angles=scene.point_angles, points=scene.points, labels=scene.labels)
  assert not len(bes.scenery_mesh(crossing, 1000.0).marks[0])


def test_ribbons_and_walls_have_their_width_and_both_faces():
  line = np.array([[0.0, 0.0], [10.0, 0.0]])
  band = bes.ribbon(line, 2.0)
  assert np.isclose(np.ptp(band[:, 1]), 2.0) and np.isclose(np.ptp(band[:, 0]), 12.0)
  faces = bes.wall(line, 1.2).reshape(-1, 3, 3)
  normals = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
  assert len(faces) == 4 and (normals[:, 1] > 0).sum() == 2 and (normals[:, 1] < 0).sum() == 2


def test_concave_roof_and_closed_ring():
  points = np.array([[0, 0], [60, 0], [60, 20], [20, 20], [20, 60], [0, 60]], dtype=np.float32)

  def mesh(ring):
    return building_mesh(bt.BuildingTile(TileKey(15, 9082, 11975), ring, np.array([0, len(ring)]), np.array([7]), np.array([2])))

  result = mesh(points)
  closed = mesh(np.vstack((points, points[0])))
  np.testing.assert_array_equal(result.positions, closed.positions)
  np.testing.assert_array_equal(result.colors, closed.colors)
  triangles = result.positions.reshape(-1, 3, 3)
  roofs = triangles[(triangles[:, :, 2] == 7).all(axis=1), :, :2]
  assert len(roofs) == 4 and len(triangles) == 16
  area = np.abs(np.linalg.det(roofs[:, 1:] - roofs[:, :1])).sum() / 2
  assert np.isclose(area, np.prod(np.ptp(points, axis=0)) * (5 / 9) * (np.ptp(roofs[:, :, 0]) / 60) ** 2)
