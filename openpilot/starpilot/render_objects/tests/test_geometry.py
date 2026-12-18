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


def test_wide_focals_and_width_scaling():
  assert geometry.Camera(1928, 1208, wide=True).f == 567.
  assert geometry.Camera(1344, 760, wide=True).f == 425.25
  assert geometry.Camera(672, 380, wide=True).f == 425.25 / 2
  assert geometry.Camera(1344, 760).f == 1141.5


@pytest.mark.parametrize("pitch,yaw", [(0., 0.), (0., .08), (.06, -.09)])
def test_wide_straight_ahead_projection(pitch, yaw):
  cam = geometry.Camera(1344, 760, (0., pitch, 0.), wide=True, wide_from_device=(0., 0., yaw))
  u = 672 + 425.25 * math.tan(yaw)
  v = 380 - 425.25 * math.tan(pitch) / math.cos(yaw)
  ray = cam.ray(u, v)
  assert ray / ray[0] == pytest.approx([1., 0., 0.])


@pytest.mark.parametrize("sign", [-1, 1])
def test_wide_overlap_is_measured_about_the_narrow_optical_axis(sign):
  yaw = .06
  cam = geometry.Camera(1344, 760, (0., 0., -.04), wide=True, wide_from_device=(0., 0., yaw))
  half = math.atan(672 / 1141.5)
  for margin, inside in [(2.1, True), (1.9, False)]:
    u = cam.cx + cam.f * math.tan(yaw + sign * (half - math.radians(margin)))
    assert cam.in_narrow_view(Box(PERSON, .9, u - 10., 360., u + 10., 400.)) is inside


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


def test_small_car_on_a_crest_does_not_land_in_the_near_lane():
  cam = geometry.Camera(1344, 760)
  box = Box(VEHICLE, .82, 531., 419., 561., 436.)
  ground = cam.place(box)
  assert ground[0] < 30 and abs(ground[1]) < 4.
  x, y = cam.vehicle_point(box, ground)
  assert 85 < x < 115 and y < -8.


def test_truncated_car_does_not_return_as_a_new_inward_sighting():
  cam = geometry.Camera(1344, 760)
  box = Box(VEHICLE, .89, 0., 370., 75., 510.)
  assert cam.vehicle_point(box, cam.place(box)) is None


@pytest.mark.parametrize("left", [True, False])
def test_close_pacing_car_can_stay_clipped_at_the_side_of_the_camera(left):
  cam = geometry.Camera(1344, 760)
  l, r = (0., 205.) if left else (1139., 1344.)
  box = Box(VEHICLE, .9, l, 290., r, 640.)
  ground = cam.place(box)
  x, y = cam.vehicle_point(box, ground)
  assert x == ground[0] and abs(y) >= abs(ground[1])
  assert (y < 0) == left


@pytest.mark.parametrize("box", [
  Box(VEHICLE, .91, 1118., 347., 1280., 438.),
  Box(VEHICLE, .86, 725., 362., 819., 445.),
])
def test_driveway_bearing_and_range_stay_consistent_at_a_stop(box):
  cam = geometry.Camera(1344, 760, (0., -.025, 0.))
  observed = [cam.locate(box, speed)[0] for speed in (.51, .49, 0., .52)]
  assert all(16. < x < 30. for x, _ in observed)
  assert np.ptp([x for x, _ in observed]) < 1.5
  assert np.ptp([y / x for x, y in observed]) < .06


def test_stopped_cross_traffic_still_uses_side_and_turn_hints():
  cam = geometry.Camera(1344, 760)
  position, side, hint = cam.locate(Box(VEHICLE, .9, 128, 341, 334, 421), 0.)
  assert position is not None and side and hint is None
  _, side, hint = cam.locate(Box(VEHICLE, .9, 425, 330, 515, 395), 0.)
  assert not side and hint is not None


def test_person_on_rise_uses_visible_height_without_rotating_the_camera_ray():
  cam = geometry.Camera(1344, 760)
  person = Box(PERSON, .74, 350., 326., 390., 411.)
  raw_x, raw_y = cam.place(person)
  (x, y), side, hint = cam.locate(person, 0.)
  assert not side and hint is None
  assert 22. < x < 26. and raw_x > 40.
  assert y / x == pytest.approx(raw_y / raw_x)
  clipped = person._replace(y0=0.)
  assert cam.locate(clipped, 0.)[0] == cam.place(clipped)
  short = person._replace(y0=371., y1=452.)
  assert cam.locate(short, 4.)[0] == cam.place(short)


def test_weak_tall_clipped_silhouette_is_not_a_vehicle_next_to_us():
  cam = geometry.Camera(1344, 760)
  assert cam.vehicle_point(Box(VEHICLE, .48, 0., 150., 380., 495.), (8., -4.)) is None
  assert cam.vehicle_point(Box(VEHICLE, .85, 0., 150., 380., 495.), (8., -4.)) is not None


def test_near_broadside_while_creeping_needs_a_straight_approach():
  cam = geometry.Camera(1344, 760)
  car = Box(VEHICLE, .93, 510, 340, 904, 476)
  assert cam.locate(car, 2.8, yaw_rate=.03)[1]
  assert not cam.locate(car, 2.8, yaw_rate=.27)[1]
  assert not cam.locate(car, 2.8)[1]
  assert not cam.locate(car, 10., yaw_rate=.03)[1]


def test_hood_return_spanning_lower_corners_does_not_create_another_car(monkeypatch):
  cam = geometry.Camera(1344, 760)
  hood = Box(VEHICLE, .47, -43., 474., 1450., 790.)
  assert cam.locate(hood, 14.) == (None, False, None)
  observed = []
  monkeypatch.setattr(geometry.Camera, "display_point", lambda self, box, **kw: observed.append(box))
  for other in (hood._replace(x0=450.), hood._replace(x1=950.), hood._replace(y0=145.),
                hood._replace(y1=700.), hood._replace(score=.92), hood._replace(cls=PERSON)):
    cam.locate(other, 14.)
    assert observed[-1] is other


@pytest.mark.parametrize("wide, bounds", [(False, (1187, 702, 1338, 764)), (True, (1056, 303, 1329, 601))])
@pytest.mark.parametrize("mirror", [True, False])
def test_highway_corner_fragments_cannot_steal_a_passing_track(wide, bounds, mirror):
  cam = geometry.Camera(1344, 760, wide=wide)
  x, y, r, b = bounds
  if mirror:
    x, r = 1344 - r, 1344 - x
  fragment = Box(VEHICLE, .54, x, y, r, b)
  assert cam.locate(fragment, 24.) == (None, False, None)
  assert cam.locate(fragment._replace(score=.92), 24.)[0] is not None
  assert cam.locate(fragment, 8.)[0] is not None
  assert cam.locate(fragment._replace(y0=350, y1=510), 24.)[0] is not None


def test_tall_weak_wide_sliver_does_not_duplicate_the_passing_vehicle():
  cam = geometry.Camera(1344, 760, wide=True)
  assert cam.locate(Box(VEHICLE, .37, 1051, -19, 1325, 543), 24.) == (None, False, None)
  assert cam.locate(Box(VEHICLE, .87, 886, 343, 1214, 518), 24.)[0] is not None
  assert cam.locate(Box(VEHICLE, .43, 1064, 334, 1333, 579), 24.)[0] is not None
  assert cam.locate(Box(VEHICLE, .38, 967, 388, 1144, 510), 24.) == (None, False, None)
  assert cam.locate(Box(VEHICLE, .85, 967, 388, 1144, 510), 24.)[0] is not None


def test_wide_fragment_requires_stronger_enclosing_vehicle():
  cam = geometry.Camera(1344, 760, wide=True)
  body = Box(VEHICLE, .84, 864, 349, 1189, 530)
  corner = Box(VEHICLE, .54, 1124, 362, 1211, 493)
  assert cam.passing_fragment(corner, [body, corner])
  assert not cam.passing_fragment(corner, [corner])
  assert not cam.passing_fragment(corner._replace(score=.8), [body])
  assert not cam.passing_fragment(corner._replace(x0=1170), [body])
  assert not cam.passing_fragment(corner._replace(y1=560), [body])
  assert not cam.passing_fragment(corner._replace(cls=PERSON), [body])
