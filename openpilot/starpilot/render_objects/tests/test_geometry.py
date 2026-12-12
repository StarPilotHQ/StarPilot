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


def test_distant_vehicle_range_blend_preserves_bearing_and_caps_change():
  cam = geometry.Camera(1344, 760)
  bottom = 380 + cam.f * 1.22 / 50.0
  box = Box(VEHICLE, 0.8, 752, bottom - 20, 776, bottom)
  x, y = cam.place(box)
  assert x == pytest.approx(67.5)
  assert y / x == pytest.approx(92 / cam.f)
  assert cam.place(box._replace(y0=bottom - 60, x1=826))[0] == pytest.approx(40.0)


@pytest.mark.parametrize('distance,width,height,left', [(10, 100, 80, 680), (50, 70, 25, 680), (50, 17, 16, 680),
                                                         (50, 28, 24, 1315)])
def test_vehicle_range_fallback(distance, width, height, left):
  cam = geometry.Camera(1344, 760)
  bottom = 380 + cam.f * 1.22 / distance
  right = left + width
  box = Box(VEHICLE, 0.9, left, bottom - height, right, bottom)
  assert cam.place(box)[0] == pytest.approx(distance)
  assert cam.place(box._replace(cls=PERSON))[0] == pytest.approx(distance)


def test_signal_height_sets_distance_across_box_sizes():
  cam = geometry.Camera(1344, 760)
  v = cam.cy - (5.6 - cam.height_m) * cam.f / 40
  for height in (28, 54):
    head = Box(TRAFFIC_LIGHT, 0.65, 760, v - height / 2, 780, v + height / 2)
    assert cam.display_point(head) == pytest.approx((40, 98 * 40 / cam.f))
  assert cam.display_point(Box(TRAFFIC_LIGHT, 0.8, 760, 410, 780, 460)) is None
  assert cam.display_point(Box(TRAFFIC_LIGHT, 0.4, 760, v - 15, 780, v + 15)) is None


def test_only_complete_broadside_cars_off_the_lane_get_size_correction():
  cam = geometry.Camera(1344, 760)
  box = Box(VEHICLE, 0.8, 935, 375, 1065, 425)
  assert cam.side_view(box, (60, 17)) is not None
  assert cam.side_view(box, (24, 3)) is None
  assert cam.side_view(Box(VEHICLE, 0.8, 0, 375, 130, 425), (35, -16)) is None


def test_crossing_on_a_rise_can_be_ranged_even_without_ground_contact():
  cam = geometry.Camera(1344, 760)
  box = Box(VEHICLE, 0.9, 128, 341, 334, 421)
  x, y = cam.side_view(box, None, stopped=True)
  assert 22.0 < x < 26.0 and y < 0
  assert cam.side_view(box, None) is None
  assert cam.side_view(Box(VEHICLE, 0.9, 128, 341, 226, 421), None, stopped=True) is None
