import math

import pytest

from openpilot.starpilot.render_objects import memory as mem
from openpilot.starpilot.render_objects.channel import Seen
from openpilot.starpilot.render_objects.classes import CYCLIST, HYDRANT, PERSON, STOP_SIGN, TRAFFIC_LIGHT, VEHICLE

DT = 0.05


class Drive:
  def __init__(self):
    self.m = mem.ObjectMemory()
    self.t = 100.0
    self.frame = 0

  def step(self, v, seen=(), yaw=0.0, seconds=DT):
    self.t += seconds
    self.m.advance(self.t, v, yaw)
    if seen is not None:
      self.frame += 1
      self.m.observe(self.t, self.frame, list(seen))
    return self.m.visible(self.t)


def test_a_fixed_object_slides_past_at_the_car_speed_and_fades_thirty_metres_behind():
  d = Drive()
  for _ in range(3):
    shown = d.step(20.0, [Seen(HYDRANT, 0.9, 40.0, 4.0)])
  x0 = d.m.objects[0].x
  for _ in range(20):
    shown = d.step(20.0, None)
  assert shown[0].x == pytest.approx(x0 - 20.0 * 20 * DT, abs=0.01) and shown[0].y == pytest.approx(4.0, abs=0.05)
  while d.m.objects and d.m.objects[0].x > -mem.BEHIND_M:
    shown = d.step(20.0, None)
    assert shown and shown[0].alpha == 1.0, 'kept until it is passed, though the camera lost it long ago'
  for _ in range(int(mem.FADE_S / DT) + 2):
    shown = d.step(20.0, None)
  assert shown == [] and d.m.objects == []


def test_stopped_nothing_moves_and_only_what_is_still_seen_stays():
  d = Drive()
  for _ in range(3):
    d.step(0.0, [Seen(VEHICLE, 0.9, 8.0, 0.0), Seen(VEHICLE, 0.9, 16.0, 3.5)])
  start = {(o.x, o.y) for o in d.m.objects}
  for i in range(int(10 / DT)):
    shown = d.step(0.0, [Seen(VEHICLE, 0.9, 8.0, 0.0)])
    if i * DT < mem.UNSEEN_STOPPED_S - 1:
      assert len(shown) == 2
  assert len(shown) == 1 and shown[0].x == pytest.approx(8.0)
  assert {(o.x, o.y) for o in d.m.objects} <= start


def test_a_redetection_updates_the_remembered_object():
  d = Drive()
  d.step(10.0, [Seen(STOP_SIGN, 0.8, 30.0, 5.0)])
  d.step(10.0, [Seen(STOP_SIGN, 0.8, 30.0 - 0.5 + 0.8, 5.3)])
  assert len(d.m.objects) == 1 and d.m.objects[0].sightings == 2
  d.step(10.0, [Seen(STOP_SIGN, 0.8, 10.0, -5.0)])
  assert len(d.m.objects) == 2, 'a different sign elsewhere is a new object'


def test_a_walker_keeps_walking_briefly_out_of_view_then_freezes():
  d = Drive()
  for i in range(20):
    d.step(0.0, [Seen(PERSON, 0.8, 12.0, -3.0 + 1.5 * DT * i)])
  o = d.m.objects[0]
  assert o.vy == pytest.approx(1.5, rel=0.25) and o.moving
  o.vx, o.vy = 0.0, 2.0  # a jogger
  y0 = o.y
  for _ in range(int(3.0 / DT)):
    d.step(0.0, None)
  assert o.y - y0 == pytest.approx(2.0 * mem.EXTRAPOLATE_S, abs=0.2)


def test_a_right_turn_swings_objects_to_the_left():
  d = Drive()
  d.step(0.0, [Seen(HYDRANT, 0.9, 20.0, 0.0)])
  d.step(0.0, [Seen(HYDRANT, 0.9, 20.0, 0.0)])
  d.step(5.0, None, yaw=math.radians(30), seconds=0.5)
  o = d.m.objects[0]
  assert o.y < -4.0 and o.x < 20.0


def test_one_frame_boxes_wait_for_a_second_sighting_even_when_sure():
  d = Drive()
  assert d.step(10.0, [Seen(CYCLIST, 0.4, 20.0, 2.0)]) == []
  assert len(d.step(10.0, [Seen(CYCLIST, 0.45, 19.6, 2.0)])) == 1
  d2 = Drive()
  assert not d2.step(10.0, [Seen(VEHICLE, 0.99, 20.0, 2.0)])


def test_a_box_the_camera_stops_seeing_while_driving_fades():
  d = Drive()
  d.step(10.0, [Seen(VEHICLE, 0.9, 50.0, 0.0)])
  d.step(10.0, [Seen(VEHICLE, 0.9, 49.5, 0.0)])
  for _ in range(int(mem.IN_VIEW_UNSEEN_S / DT) + int(mem.FADE_S / DT) + 4):
    shown = d.step(10.0, [])
  assert shown == []


def test_a_shed_detector_fades_everything():
  d = Drive()
  d.step(0.0, [Seen(VEHICLE, 0.9, 10.0, 0.0)])
  d.m.observe(d.t, 99, [], shed=True)
  for _ in range(int(mem.FADE_S / DT) + 2):
    shown = d.step(0.0, None)
  assert shown == []


def test_the_memory_is_capped():
  d = Drive()
  d.step(0.0, [Seen(HYDRANT, 0.9, 10.0, -45.0 + 3 * i) for i in range(30)])
  d.step(0.0, [Seen(HYDRANT, 0.9, 40.0, -90.0 + 6 * i) for i in range(30)])
  assert len(d.m.objects) == mem.MAX_OBJECTS


def _drive_with(v, positions, seconds=5.0, every=0.5):
  d = Drive()
  t = 0.0
  while t < seconds:
    for _ in range(int(every / DT) - 1):
      d.step(v, None)
    shown = d.step(v, [Seen(VEHICLE, 0.9, *p(t)) for p in positions])
    t += every
  return d, shown


def test_a_car_keeping_pace_on_the_highway_stays_one_car():
  d, shown = _drive_with(31.0, [lambda t: (25.0, -3.6)])
  assert len(d.m.objects) == 1 and len(shown) == 1
  assert shown[0].x == pytest.approx(25.0, abs=1.5) and shown[0].moving


def test_an_oncoming_car_stays_one_car():
  d, shown = _drive_with(20.0, [lambda t: (90.0 - 40.0 * t, -3.6)], seconds=2.0)
  assert len([o for o in d.m.objects if o.fade_from is None]) == 1


def test_two_cars_in_one_lane_stay_two():
  d, shown = _drive_with(31.0, [lambda t: (20.0, 0.0), lambda t: (35.0, 0.0)])
  assert len(shown) == 2


def test_a_noisy_range_does_not_double_a_traffic_light():
  d = Drive()
  for x in (26.0, 28.5, 23.5, 28.0, 24.0):
    for _ in range(9):
      d.step(0.0, None)
    shown = d.step(0.0, [Seen(TRAFFIC_LIGHT, 0.8, x, -5.6)])
  assert len(shown) == 1


def test_two_copies_of_one_thing_merge():
  m = mem.ObjectMemory()
  m.objects = [mem.Remembered(HYDRANT, 20.0, 7.0, 0.7, 1.0, 5.0, sightings=4), mem.Remembered(HYDRANT, 21.5, 7.2, 0.8, 4.0, 6.0, sightings=2)]
  m.observe(6.0, 1, [])
  (o,) = m.objects
  assert o.sightings == 6 and o.last_seen == 6.0 and o.x == 21.5 and o.score == 0.8


def test_parked_cars_bumper_to_bumper_stay_apart():
  d, shown = _drive_with(8.0, [lambda t, x=x: (x - 8.0 * t, -5.6) for x in (30.0, 36.0, 42.0, 48.0, 54.0)], seconds=1.5)
  assert len(shown) == 5


def test_a_split_moving_car_merges_but_side_by_side_cars_do_not():
  m = mem.ObjectMemory()
  m.objects = [mem.Remembered(VEHICLE, 50.0, 1.0, 0.9, 1.0, 5.0, vx=30.8, sightings=12),
               mem.Remembered(VEHICLE, 50.0, -1.2, 0.9, 1.0, 5.5, vx=30.7, sightings=13),
               mem.Remembered(VEHICLE, 20.0, 3.6, 0.9, 1.0, 5.5, vx=30.0, sightings=9),
               mem.Remembered(VEHICLE, 20.5, 0.0, 0.9, 1.0, 5.5, vx=30.0, sightings=9)]
  m.observe(5.5, 1, [])
  assert sorted((round(o.x), round(o.y)) for o in m.objects) == [(20, 0), (20, 4), (50, -1)]


def test_a_new_sighting_glides_the_drawn_object_instead_of_jumping():
  d = Drive()
  for _ in range(3):
    d.step(0.0, [Seen(STOP_SIGN, 0.9, 30.0, 2.0)])
  before = d.step(0.0, None)[0].y
  steps = [d.step(0.0, [Seen(STOP_SIGN, 0.9, 30.0, 3.0)])[0].y]
  for _ in range(int(0.5 / DT)):
    steps.append(d.step(0.0, None)[0].y)
  assert steps[0] == pytest.approx(before, abs=0.2), 'no jump on the frame the detection lands'
  assert max(abs(b - a) for a, b in zip([before] + steps, steps, strict=False)) < 0.2
  assert steps[-1] == pytest.approx(d.m.objects[0].y, abs=0.02)


@pytest.mark.parametrize("position", [(25.0, 0.0), (1.0, 3.6)])
def test_car_keeps_pace_through_short_gap(position):
  d, _ = _drive_with(20.0, [lambda t: position])
  for _ in range(round(2.5 / DT)):
    shown = d.step(20.0, [])
  assert len(shown) == 1 and shown[0].x == pytest.approx(position[0], abs=2)
  for _ in range(round(2.0 / DT)):
    shown = d.step(20.0, [])
  assert not shown


def test_duplicate_boxes_in_one_frame_do_not_confirm():
  d = Drive()
  assert not d.step(10.0, [Seen(STOP_SIGN, 0.9, x, 3.0) for x in (55.0, 55.5)])


@pytest.mark.parametrize("speed,other", [(25.0, 25.0), (20.0, 26.0)])
def test_delayed_vehicle_uses_capture_interval_for_motion(speed, other):
  m = mem.ObjectMemory()
  for i in range(49):
    now = i / 20
    x = 20.0 + (other - speed) * now
    m.advance(now, speed, 0.0)
    if i % 12 == 0:
      age = (0.72, 0.39, 0.59, 0.65, 0.43)[i // 12]
      m.observe(now, i, [Seen(VEHICLE, 0.9, x - other * age, 3.5)], age_s=age)
    if i >= 12:
      shown, = m.visible(now)
      assert shown.x == pytest.approx(x, abs=0.1)


def test_two_delayed_cars_do_not_swap_over_small_lateral_noise():
  m = mem.ObjectMemory()
  for i in range(13):
    m.advance(i / 20, 27.0, 0.0)
    if i in (0, 12):
      age = 0.72 if i == 0 else 0.39
      cars = [Seen(VEHICLE, 0.9, x - 27.0 * age, y) for x, y in [(28.0, 3.49 if i == 0 else 3.54), (43.0, 3.50)]]
      m.observe(i / 20, i, cars, age_s=age)
  assert sorted(o.x for o in m.visible(0.6)) == pytest.approx([28.0, 43.0])


def test_stale_first_sighting_does_not_supply_velocity():
  m = mem.ObjectMemory()
  m.advance(0, 20.0, 0.0)
  m.observe(0, 1, [Seen(VEHICLE, 0.9, 25.0, 0.0)])
  for i in range(1, 31):
    m.advance(i / 20, 20.0, 0.0)
  m.observe(1.5, 2, [Seen(VEHICLE, 0.9, 25.0, 0.0)])
  assert not m.visible(1.5)
  assert all(o.vx == 0.0 for o in m.objects)


def test_adjacent_car_does_not_confirm_a_missing_car():
  m = mem.ObjectMemory()
  m.advance(0.0, 25.0, 0.0)
  m.observe(0.0, 1, [Seen(VEHICLE, 0.9, 22.0, 0.0)], age_s=0.6)
  for i in range(1, 13):
    m.advance(i / 20, 25.0, 0.0)
  m.observe(0.6, 2, [Seen(VEHICLE, 0.9, 22.0, 3.6)], age_s=0.6)
  assert not m.visible(0.6)


def test_distant_range_jump_does_not_create_a_fast_approaching_car():
  m = mem.ObjectMemory()
  m.advance(0.0, 8.0, 0.0)
  m.observe(0.0, 1, [Seen(VEHICLE, 0.9, 90.0, -2.8)], age_s=0.6)
  for i in range(1, 13):
    m.advance(i / 20, 8.0, 0.0)
  m.observe(0.6, 2, [Seen(VEHICLE, 0.9, 69.8, -2.3)], age_s=0.6)
  assert not m.visible(0.6)


def test_weak_car_fades_after_misses_and_can_be_reacquired():
  m = mem.ObjectMemory()
  for i in range(49):
    t = i / 20
    m.advance(t, 8.0, 0.0)
    if i % 12 == 0:
      m.observe(t, i, [Seen(VEHICLE, 0.9, 40.0 - t * 8, 3.5)] if i in (0, 12, 48) else [])
    shown = m.visible(t)
    if i == 32:
      assert 0 < shown[0].alpha < 1
    if 40 <= i < 48:
      assert not shown
  assert len(shown) == 1 and shown[0].alpha == 1


def test_distant_vehicle_prefers_the_closest_range_at_city_speed():
  m = mem.ObjectMemory()
  m.advance(0.0, 8.0, 0.0)
  m.observe(0.0, 1, [Seen(VEHICLE, 0.9, 44.0, 3.5), Seen(VEHICLE, 0.9, 52.0, 3.5)])
  for i in range(1, 13):
    m.advance(i / 20, 8.0, 0.0)
  m.observe(0.6, 2, [Seen(VEHICLE, 0.9, 47.2, 3.5)])
  shown, = m.visible(0.6)
  assert shown.x == pytest.approx(47.2)
  assert not shown.moving


@pytest.mark.parametrize("step", [4, 12])
def test_stopped_vehicle_holds_ground_through_range_noise(step):
  m = mem.ObjectMemory()
  positions = []
  for i in range(121):
    t = i / 20
    m.advance(t, 0.0, 0.0)
    if i % step == 0:
      noise = 0.8 if (i // step) % 2 else -0.8
      m.observe(t, i, [Seen(VEHICLE, 0.9, 32.0 + noise, 3.5 + noise * 0.1)], age_s=step / 20)
    if i >= step:
      car, = m.visible(t)
      assert not car.moving
      positions.append(car.x)
  assert max(positions) - min(positions) < 0.35


def test_stopped_vehicle_follows_ego_then_pulls_away():
  m = mem.ObjectMemory()
  for i in range(81):
    t = i / 20
    m.advance(t, 3.0, 0.0)
    if i % 4 == 0:
      x = 30.0 - 3.0 * t + 4.0 * max(0.0, t - 2.2)
      m.observe(t, i, [Seen(VEHICLE, 0.9, x, 3.5)], age_s=0.2)
    shown = m.visible(t)
    if 4 <= i <= 40:
      assert len(shown) == 1 and not shown[0].moving
      assert shown[0].x == pytest.approx(30.0 - 3.0 * t, abs=0.05)
  car, = shown
  assert car.moving and car.x == pytest.approx(26.0, abs=1.0)


def test_broadside_requires_confirmation_and_does_not_lock_crossing_traffic():
  m = mem.ObjectMemory()
  for i in range(8):
    t = 0.2 * i
    m.advance(t, 0.0, 0.0)
    m.observe(t, i, [Seen(VEHICLE, 0.85, 32., 12. - max(i - 2, 0) * 1.2, True)])
    cars = m.visible(t)
    if i == 0:
      assert not cars
    if i == 2:
      assert len(cars) == 1 and cars[0].side
  assert len(cars) == 1 and cars[0].moving and not cars[0].side


def test_weak_stationary_background_cannot_start_a_car_but_can_follow_one():
  m = mem.ObjectMemory()
  for i in range(9):
    t = i * 0.6
    m.advance(t, 0., 0.)
    m.observe(t, i, [Seen(VEHICLE, 0.8 if i == 5 else 0.41, 32., -5.)])
    assert len(m.visible(t)) == int(i >= 6)


def test_distant_stale_car_at_a_light_fades_after_missed_updates():
  m = mem.ObjectMemory()
  for i in range(8):
    t = i * 0.6
    m.advance(t, 0., 0.)
    m.observe(t, i, [Seen(VEHICLE, 0.8, 26., 4.)] if i < 4 else [])
    if i in (3, 4):
      assert len(m.visible(t)) == 1
    if i >= 6:
      assert m.visible(t) == []

  m.advance(4.8, 0., 0.)
  m.observe(4.8, 8, [Seen(VEHICLE, 0.38, 26., 4.)])
  assert m.visible(4.8) == []


def test_signal_fades_after_actual_misses_while_stopped():
  m = mem.ObjectMemory()
  for i in range(7):
    t = i * 0.6
    m.advance(t, 0., 0.)
    m.observe(t, i, [Seen(TRAFFIC_LIGHT, 0.8, 35., 2.)] if i < 3 else [])
    if i in (2, 3):
      assert len(m.visible(t)) == 1
    if i >= 5:
      assert not m.visible(t)


@pytest.mark.parametrize("direction", [-1, 1])
def test_crossing_car_advances_through_short_occlusion(direction):
  m = mem.ObjectMemory()
  points = []
  for i in range(45):
    t = i * 0.05
    m.advance(t, 0., 0.)
    if i % 4 == 0:
      y = direction * (12. * (t - 0.2) - 8.)
      m.observe(t, i, [Seen(VEHICLE, 0.9, 24., y, True)] if i <= 20 and i != 12 else [], age_s=0.2)
    shown = m.visible(t)
    if 4 <= i <= 20:
      car, = shown
      assert car.crossing == direction
      points.append(direction * car.y)
  assert all(0.3 < b - a < 0.9 for a, b in zip(points, points[1:], strict=False))
  assert not shown


def test_height_hint_only_continues_confirmed_crossing():
  m = mem.ObjectMemory()
  for i in range(76):
    t = i * 0.05
    m.advance(t, 0., 0.)
    if i % 4 == 0:
      seen = [Seen(VEHICLE, 0.8, 33., -12., hint=True)]
      if i <= 16:
        seen.append(Seen(VEHICLE, 0.9, 32., 10. - t * 4., True))
      elif i <= 48:
        seen.append(Seen(VEHICLE, 0.8, 32. + 5. * (t - 0.8), 6.6, hint=True))
      m.observe(t, i, seen, age_s=0.2)
    shown = m.visible(t)
    if 12 <= i <= 48:
      car, = shown
      assert car.y > 0 and car.alpha > 0.9
    if i == 48:
      assert car.x > 37 and -0.25 < car.crossing < 0
  assert not shown


@pytest.mark.parametrize("side", [-1, 1])
def test_oncoming_car_exiting_stopped_camera_does_not_coast_inward(side):
  m = mem.ObjectMemory()
  points = []
  for i in range(45):
    t = i * 0.05
    m.advance(t, 0., 0.)
    if i % 4 == 0:
      seen = [Seen(VEHICLE, 0.9, 14. - 8. * t, side * (4.8 - 2.0 * t))] if i <= 20 else []
      m.observe(t, i, seen, age_s=0.2)
    shown = m.visible(t)
    if i >= 20 and shown:
      points.append(side * shown[0].y)
  assert len(points) >= 6 and min(points) >= 2.5
  assert not shown


def test_faint_light_requires_repeat_and_independent_recent_head():
  d = Drive()
  weak = Seen(TRAFFIC_LIGHT, 0.42, 32., 3.)
  strong = Seen(TRAFFIC_LIGHT, 0.8, 30., -5.)
  for _ in range(6):
    assert not d.step(0., [weak], seconds=0.2)
  d = Drive()
  for _ in range(3):
    assert len(d.step(0., [weak, strong], seconds=0.2)) <= 1
  assert len(d.step(0., [weak, strong], seconds=0.2)) == 2
  for _ in range(3):
    shown = d.step(0., [weak], seconds=0.2)
  assert all(o.y < 0 for o in shown)


def test_missed_roadside_tracks_do_not_accumulate_during_a_drive():
  d = Drive()
  for i in range(24):
    shown = d.step(6., [Seen(VEHICLE, 0.85, 50. - (i % 2) * 1.2, 8. + 4. * (i // 2))], seconds=0.2)
    assert len(shown) <= 2
  for _ in range(3):
    shown = d.step(6., [], seconds=0.2)
  assert not shown


def test_faded_roadside_car_cannot_return_on_ego_motion_alone():
  d = Drive()
  for i in range(3):
    shown = d.step(8., [Seen(VEHICLE, 0.86, 36. - i * 1.6, 3.)], seconds=0.2)
  assert len(shown) == 1
  d.step(8., [], seconds=0.2)
  assert d.step(8., None, seconds=0.2)
  assert 0.0 < d.step(8., [], seconds=0.2)[0].alpha < 1.0
  for _ in range(12):
    assert not d.step(8., [], seconds=0.2)


def test_two_weak_sightings_cannot_launch_an_approaching_car():
  d = Drive()
  d.step(4., [Seen(VEHICLE, .46, 31., 4.)], seconds=.2)
  assert not d.step(4., [Seen(VEHICLE, .37, 27., 4.)], seconds=.2)
  assert not d.step(4., [], seconds=.2)
  d = Drive()
  for i in range(3):
    shown = d.step(4., [Seen(VEHICLE, .53, 31. - i * 0.8, 4.)], seconds=.2)
  assert len(shown) == 1 and not shown[0].moving


def test_three_faint_boxes_while_turning_cannot_drive_at_us():
  d = Drive()
  for i in range(3):
    shown = d.step(4., [Seen(VEHICLE, .4, 30. - i * 4., 0.)], seconds=.2)
    assert not shown
  assert not d.step(4., [], seconds=.2)


def test_a_shared_box_does_not_claim_the_adjacent_oncoming_car():
  d = Drive()
  for k in range(4):
    shown = d.step(12., [Seen(VEHICLE, .9, 43. - 5. * k, -8.), Seen(VEHICLE, .9, 45. - 5. * k, -11.)], seconds=.2)
  assert len(shown) == 2 and all(o.vx < -5. for o in shown)
  by_id = {o.track_id: o.y for o in shown}
  d.step(12., [Seen(VEHICLE, .7, 23., -8.), Seen(VEHICLE, .55, 24., -8.2), Seen(VEHICLE, .8, 25., -11.)], seconds=.2)
  assert len(d.m.objects) == 2
  shown = d.step(12., [Seen(VEHICLE, .8, 19., -8.9, side=True), Seen(VEHICLE, .8, 20., -11.)], seconds=.2)
  assert len(shown) == 2
  far = min(d.m.objects, key=lambda o: o.y)
  assert far.ry == pytest.approx(-11.)
  assert far.track_id == min(by_id, key=by_id.get)


def test_yaw_compensated_closing_motion_can_be_confirmed_outside_our_lane():
  m = mem.ObjectMemory()
  for frame, point in enumerate([(16., 7.7), (14., 5.4)]):
    now = 1. + frame * .2
    m.advance(now, 4., .35)
    m.observe(now, frame, [Seen(VEHICLE, .9, *point)], yaw_rate=.35)
  shown = m.visible(now)
  assert len(shown) == 1
  assert shown[0].vx < -4. and shown[0].vy < -2.


def test_braking_past_a_driveway_does_not_rotate_a_parked_car():
  d = Drive()
  x = 26.
  for v, side in [(1., False)] * 6 + [(.4, True), (.1, True)] + [(0., True)] * 5 + [(.6, False), (1., False)] * 3:
    x -= .2 * v
    shown = d.step(v, [Seen(VEHICLE, .9, x, 10., side=side)], seconds=.2)
    if d.frame >= 2:
      assert len(shown) == 1 and not shown[0].side and not shown[0].crossing


def test_turning_away_does_not_snap_to_straight_when_the_box_narrows():
  d = Drive()
  for x, y in [(23., -5.), (23., -4.), (24., -3.), (25., -2.)]:
    shown = d.step(0., [Seen(VEHICLE, .93, x, y, side=True)], seconds=.2)
  assert len(shown) == 1 and shown[0].crossing > .9
  track = shown[0].track_id
  for x, y in [(26., -1.), (27.5, -.3)]:
    shown = d.step(0., [Seen(VEHICLE, .93, x, y)], seconds=.2)
    assert len(shown) == 1 and shown[0].track_id == track and shown[0].crossing > .4


def test_crossing_increases_range_as_its_path_curves_away():
  d = Drive()
  identity = None
  samples = [(20., -6.), (20., -5.), (21., -4.), (22., -3.), (23.5, -2.), (25., -1.), (26., 0.),
             (27., .8), (29., 1.4), (31., 2.), (33., 2.4), (35., 2.8)]
  for i, (x, y) in enumerate(samples):
    shown = d.step(0., [Seen(VEHICLE, .91, x, y, side=i < 7)], seconds=.20)
    if i > 0:
      assert len(shown) == 1
      identity = identity or shown[0].track_id
      assert shown[0].track_id == identity
  assert shown[0].x > 30. and shown[0].vx > 3. and abs(shown[0].crossing) < .5


def test_stopped_expired_mover_cannot_steal_the_next_vehicle():
  d = Drive()
  for x in (19., 20.5, 22., 23.5):
    shown = d.step(0., [Seen(VEHICLE, .91, x, .2)], seconds=.2)
  old = shown[0]
  assert old.moving
  for _ in range(9):
    shown = d.step(0., [], seconds=.2)
  assert not shown
  x = d.m.objects[0].x if d.m.objects else 35.
  shown = d.step(0., [Seen(VEHICLE, .92, x, .2)], seconds=.2)
  assert not shown
  shown = d.step(0., [Seen(VEHICLE, .92, x, .2)], seconds=.2)
  assert len(shown) == 1 and shown[0].track_id != old.track_id


@pytest.mark.parametrize("side", (-1., 1.))
def test_turn_toward_stopped_camera_keeps_the_same_track(side):
  d = Drive()
  identity = None
  for i in range(13):
    x, y = 20. - i, side * (9. - .5 * i)
    shown = d.step(0., [Seen(VEHICLE, .9, x, y, side=i < 2)], seconds=.20)
    if i:
      assert len(shown) == 1
      car = shown[0]
      identity = identity or car.track_id
      assert car.track_id == identity and car.y * side > 2.
  assert car.vx < -3. and car.crossing * side < -1.5


def test_walking_in_step_preserves_two_people_even_during_an_occlusion():
  d = Drive()
  tracks = set()
  for i in range(14):
    y = -2. + .2 * i
    pair = [Seen(PERSON, .71, 20., y), Seen(PERSON, .63, 20.1, y + .75)]
    shown = d.step(0., pair[:1] if i == 6 else pair, seconds=.2)
    if i > 0:
      assert len(shown) == 2
      tracks = tracks or {o.track_id for o in shown}
      assert {o.track_id for o in shown} == tracks


def test_one_walker_keeps_the_same_bearing_despite_height_noise():
  d = Drive()
  identity = None
  for i, x in enumerate((22., 26., 20., 24., 21., 25., 20., 24.)):
    ray = -.4 + i * .013
    shown = d.step(0., [Seen(PERSON, .7, x, ray * x)], seconds=.2)
    if i:
      assert len(shown) == 1
      person = shown[0]
      identity = identity or person.track_id
      assert person.track_id == identity and abs(person.vx) <= 2.5
      assert abs(person.y / person.x - ray) < .03
  for _ in range(6):
    shown = d.step(0., [], seconds=.2)
  assert not shown
  assert not d.step(0., [Seen(PERSON, .8, 22., -6.)], seconds=.2)


@pytest.mark.parametrize("sign", [-1, 1])
def test_crossing_while_approaching_keeps_a_single_bearing_track(sign):
  d = Drive()
  rows = []
  for i, depth in enumerate((60., 54., 58., 50., 45., 48., 47., 43.)):
    y = sign * (-11. + 2.4 * i) * depth / (60. - 1.6 * i)
    rows.extend(d.step(8., [Seen(VEHICLE, .79, depth, y, side=True)], seconds=.2))
  assert len(rows) == 7
  assert len({o.track_id for o in rows}) == 1
  assert all(o.crossing == sign and abs(o.vx) < 2. for o in rows)
  assert all(b.y * sign > a.y * sign for a, b in zip(rows, rows[1:]))


def test_bearing_stationary_after_ego_motion_does_not_start_a_crossing():
  d = Drive()
  for i in range(5):
    seen = d.step(8., [Seen(VEHICLE, .9, 40. - 1.6 * i, 10., side=True)], seconds=.2)
    assert all(not o.crossing for o in seen)


def test_lamp_is_local_to_the_head_and_needs_two_fresh_frames(tmp_path):
  from openpilot.starpilot.render_objects import channel
  path = str(tmp_path / 'objects')
  m = mem.ObjectMemory()
  for i, color in enumerate((1, 1, 2, 2, 0, 0, 1, 1)):
    t = 2. + i * .2
    m.advance(t, 0., 0.)
    observed = [Seen(TRAFFIC_LIGHT, .9, 30., 2., lamp=color), Seen(TRAFFIC_LIGHT, .9, 30., -7.)]
    channel.publish(observed, stamp_ns=int(t * 1e9), frame_id=i, age_s=.2, path=path)
    frame = channel.Reader(path=path, clock=lambda: int(t * 1e9)).latest()
    assert list(frame.objects) == observed
    m.observe(t, i, frame.objects, age_s=frame.age_s)
    if i > 1:
      signals = sorted(m.visible(t), key=lambda o: o.y)
      assert [o.lamp for o in signals] == [0, color if i in (3, 7) else 0]
  assert all(o.lamp == 0 for o in m.visible(t + .28))


def test_dark_ambiguous_and_small_lenses_are_unlit():
  import numpy as np
  from openpilot.starpilot.render_objects.detect import lamp_evidence
  pixels = np.zeros((16, 8, 3), dtype=np.float32)
  assert lamp_evidence(pixels) == 0
  pixels[3:5, 3:6, 2] = 245.
  assert lamp_evidence(pixels) == 1
  pixels[11:13, 3:6, :2] = 232.
  assert lamp_evidence(pixels) == 0
  pixels[:6] = 0.
  assert lamp_evidence(pixels) == 2
  assert lamp_evidence(pixels[::-1]) == 0
  assert lamp_evidence(pixels[::2]) == 0


@pytest.mark.parametrize("speed,x,y,vx,turn,short", [
  (26., 21., 3.3, 17., 0., True),
  (26., 21., 3.3, 26., 0., False),
  (26., 10., 4., 17., 0., False),
  (26., 21., 3.3, -12., 0., False),
  (26., 21., 2.5, 17., .22, False),
  (11., 21., 3.3, 7., 0., False),
])
def test_missed_slower_vehicle_in_the_image(speed, x, y, vx, turn, short):
  memory = mem.ObjectMemory()
  memory.advance(1., speed, 0.)
  car = mem.Remembered(VEHICLE, x, y, .8, 0., .3, vx=vx, sightings=6, rx=x, ry=y)
  memory.objects.append(car)
  memory.observe(1., 2, [], yaw_rate=turn)
  assert car.fade_on_miss is short
  assert not car.short_coast
  assert car in memory.objects
  memory.observe(1.75, 3, [Seen(VEHICLE, .9, x, y)], yaw_rate=turn)
  assert memory.objects == [car]
  assert not car.fade_on_miss and car.last_seen == 1.75


@pytest.mark.parametrize("speed,vy,x,fade", [(0.,3.5,11.,True),(0.,-3.5,11.,True),(0.,0.,11.,False),
                                           (3.,3.5,11.,False),(0.,3.5,22.,False)])
def test_near_lateral_miss_while_stopped(speed,vy,x,fade):
  memory = mem.ObjectMemory()
  memory.advance(1.,speed,0.)
  car = mem.Remembered(VEHICLE,x,0.,.9,0.,.5,vx=3.,vy=vy,sightings=6,rx=x,ry=0.)
  memory.objects.append(car)
  memory.observe(1.,1,[],shed=True)
  assert not car.missed_lateral
  memory.observe(1.,2,[])
  assert car.missed_lateral is fade
  if fade:
    assert memory.visible(1.)[0].alpha == pytest.approx(.5)
    assert not memory.visible(1.16)
    assert car in memory.objects
    memory.observe(1.17,3,[Seen(VEHICLE,.9,x,0.)])
    assert not car.missed_lateral and memory.visible(1.17)

def test_merged_lateral_track_uses_newest_miss_state():
  memory = mem.ObjectMemory()
  old = mem.Remembered(VEHICLE,11.,1.,.9,0.,.2,vy=3.5,sightings=5,rx=11.,ry=1.,missed_lateral=True)
  fresh = mem.Remembered(VEHICLE,11.,1.,.9,0.,.6,vy=3.5,sightings=2,rx=11.,ry=1.)
  memory.objects.extend([old,fresh])
  memory._merge()
  assert memory.objects == [old] and old.last_seen == .6 and not old.missed_lateral


@pytest.mark.parametrize('speed,vx,vy,y,crossing,reject', [
  (31., -3., -5., 1.7, 0., True),
  (31., -3., 5., -1.7, 0., True),
  (31., -3., -5., 3.4, 0., False),  # smaller lateral correction
  (31., -24., -5., 1.7, 0., False),  # oncoming
  (31., 28., -5., 1.7, 0., False),  # pacing
  (12., -3., -5., 1.7, 0., False),
  (31., -3., -5., 1.7, 1., False),
])
def test_highway_drift_does_not_claim_an_adjacent_car(speed, vx, vy, y, crossing, reject):
  m = mem.ObjectMemory()
  m.advance(100., speed, 0.)
  side = math.copysign(1., y)
  o = mem.Remembered(VEHICLE, 35., side * 3., .7, 99., 99.65, vx=vx, vy=vy,
                     sightings=6, rx=37., ry=side * 4.9, crossing=crossing)
  distance = m._distance(o, Seen(VEHICLE, .9, 34., y), 100., 0., 0.)
  assert math.isinf(distance) == reject


def test_an_unseen_car_with_no_motion_of_its_own_fades_instead_of_sliding_back_at_our_speed():
  d = Drive()
  for k in range(2):
    shown = d.step(20.0, [Seen(VEHICLE, 0.9, 45.0 - 20.0 * DT * k, 0.5)])
  assert shown and not shown[0].moving
  xs = []
  for _ in range(int((mem.UNSURE_STILL_S + mem.UNSURE_STILL_FADE_S) / DT) + 2):
    shown = d.step(20.0, None)
    xs.append([(o.x, o.alpha) for o in shown])
  assert xs[-1] == [], 'gone well before it could slide back into the car it was'
  slow = Drive()
  for k in range(2):
    slow.step(5.0, [Seen(VEHICLE, 0.9, 45.0 - 5.0 * DT * k, 0.5)])
  for _ in range(int((mem.UNSURE_STILL_S + mem.UNSURE_STILL_FADE_S) / DT) + 2):
    shown = slow.step(5.0, None)
  assert shown and shown[0].alpha == 1.0, 'in town a car standing ahead is held as before'
