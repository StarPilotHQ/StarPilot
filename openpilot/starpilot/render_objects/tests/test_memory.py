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
