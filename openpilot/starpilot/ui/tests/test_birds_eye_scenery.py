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
  for positions, colors in (extras.ground, extras.marks, extras.solids):
    assert len(positions) and len(positions) % 3 == 0 and len(colors) == len(positions)
  assert (extras.ground[0][:, 2] == 0).all() and (extras.marks[0][:, 2] == 0).all()
  assert extras.solids[0][:, 2].max() == bes.SOLID_STYLE[sc.HEDGE][0]
  assert (extras.ground[0][:, 0] <= 0).all() and (extras.ground[0][:, 1] >= -3).all(), "north/east of the top-left corner"
  assert extras.labels == ("Corner Cafe", "Main at First")
  assert extras.places[:, 0].tolist() == [sc.PLACE, sc.BUS_STOP]


def test_crosswalk_points_stripe_across_their_road_unless_a_crossing_is_mapped():
  scene = sc.Scene(point_kinds=np.array([sc.CROSSWALK], np.uint8), point_classes=np.zeros(1, np.uint8),
                   point_angles=np.array([0], np.uint8), points=np.array([[2048, 2048]], np.float32), labels=("",))
  marks = bes.scenery_mesh(scene, 1000.0).marks[0]
  bars = marks.reshape(-1, 6, 3)
  assert len(bars) == int(bes.CROSSWALK_SPAN / bes.STRIPE_STEP)
  centres = bars.mean(axis=1)
  assert np.ptp(centres[:, 1]) < 1e-3 and np.ptp(centres[:, 0]) > 5, "an east-west road is crossed north to south"
  assert np.ptp(bars[0][:, 1]) == bes.STRIPE_LENGTH, "each bar runs along the road"
  crossing = sc.Scene(line_kinds=np.array([sc.CROSSING], np.uint8), line_points=np.array([[2048, 2000], [2048, 2100]], np.float32),
                      line_offsets=np.array([0, 2], np.int32), point_kinds=scene.point_kinds, point_classes=scene.point_classes,
                      point_angles=scene.point_angles, points=scene.points, labels=scene.labels)
  assert len(bes.scenery_mesh(crossing, 1000.0).marks[0]) == 6 * int(100 / 4096 * 1000 / bes.STRIPE_STEP), "drawn once"


def test_ribbons_and_walls_have_their_width_and_both_faces():
  line = np.array([[0.0, 0.0], [10.0, 0.0]])
  band = bes.ribbon(line, 2.0)
  assert np.isclose(np.ptp(band[:, 1]), 2.0) and np.isclose(np.ptp(band[:, 0]), 12.0)
  faces = bes.wall(line, 1.2).reshape(-1, 3, 3)
  normals = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
  assert len(faces) == 4 and (normals[:, 1] > 0).sum() == 2 and (normals[:, 1] < 0).sum() == 2
