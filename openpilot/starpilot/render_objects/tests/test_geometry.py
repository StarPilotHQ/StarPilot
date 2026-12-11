import math

import numpy as np
import pytest

from openpilot.starpilot.render_objects.detect import Box
from openpilot.starpilot.render_objects.classes import HYDRANT, PERSON, STOP_SIGN, TRAFFIC_LIGHT, VEHICLE
from openpilot.starpilot.render_objects import geometry


def test_a_point_below_the_horizon_lands_on_the_road_ahead():
  cam = geometry.Camera(1344, 760)
  f = cam.f
  x, y = cam.on_ground(672, 380 + f * 1.22 / 20.0)
  assert x == pytest.approx(20.0) and y == pytest.approx(0.0, abs=1e-9)
  assert cam.on_ground(672, 379) is None, 'above the horizon never reaches the road'


def test_right_of_centre_is_right_positive_like_the_render():
  cam = geometry.Camera(1344, 760)
  x, y = cam.on_ground(672 + 100, 380 + cam.f * 1.22 / 20.0)
  assert y == pytest.approx(x * 100 / cam.f) and y > 0


def test_a_pitched_down_camera_sees_the_road_closer():
  level = geometry.Camera(1344, 760)
  pitched = geometry.Camera(1344, 760, rpy=(0.0, 0.03, 0.0))
  v = 380 + level.f * 1.22 / 20.0
  assert pitched.on_ground(672, v)[0] < level.on_ground(672, v)[0]


def test_calibration_rotation_matches_openpilot():
  orient = pytest.importorskip('openpilot.common.transformations.orientation')
  rpy = (0.01, -0.02, 0.015)
  assert np.allclose(geometry.calib_from_device(rpy), orient.rot_from_euler(list(rpy)).T, atol=1e-9)


def test_lights_and_signs_are_ranged_by_their_size():
  cam = geometry.Camera(1344, 760)
  pixels = cam.f * 1.05 / 30.0
  x, y = cam.place(Box(TRAFFIC_LIGHT, 0.9, 662, 100, 682, 100 + pixels))
  assert x == pytest.approx(30.0, rel=0.02) and abs(y) < 1.0
  sign = cam.f * 0.76 / 15.0
  x, _ = cam.place(Box(STOP_SIGN, 0.9, 900, 300, 900 + sign, 300 + sign))
  assert x == pytest.approx(15.0, rel=0.05)


def test_ground_objects_use_the_bottom_edge_and_far_or_behind_ones_are_dropped():
  cam = geometry.Camera(1344, 760)
  bottom = 380 + cam.f * 1.22 / 25.0
  for cls in (VEHICLE, PERSON, HYDRANT):
    x, _ = cam.place(Box(cls, 0.8, 600, bottom - 80, 740, bottom))
    assert x == pytest.approx(25.0)
  assert cam.place(Box(VEHICLE, 0.8, 600, 300, 700, 381)) is None, 'beyond 120 m'
  assert cam.place(Box(PERSON, 0.8, 600, 300, 700, 370)) is None
  assert math.isclose(geometry.focal_length(1928, 1208), 2648.0)
