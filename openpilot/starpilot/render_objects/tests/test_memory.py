import math

import pytest

from openpilot.starpilot.render_objects import memory as mem
from openpilot.starpilot.render_objects.channel import Seen
from openpilot.starpilot.render_objects.classes import CYCLIST, HYDRANT, PERSON, STOP_SIGN, VEHICLE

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
  x0 = shown[0].x
  for _ in range(20):
    shown = d.step(20.0, None)
  assert shown[0].x == pytest.approx(x0 - 20.0 * 20 * DT) and shown[0].y == pytest.approx(4.0, abs=0.05)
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
  assert o.vy == pytest.approx(1.5, rel=0.25) and o.moving is False
  o.vx, o.vy = 0.0, 2.0  # a jogger, above the static speed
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


def test_one_frame_boxes_wait_for_a_second_sighting_unless_sure():
  d = Drive()
  assert d.step(10.0, [Seen(CYCLIST, 0.4, 20.0, 2.0)]) == []
  assert len(d.step(10.0, [Seen(CYCLIST, 0.45, 19.6, 2.0)])) == 1
  d2 = Drive()
  assert len(d2.step(10.0, [Seen(VEHICLE, 0.7, 20.0, 2.0)])) == 1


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
  d.step(0.0, [Seen(HYDRANT, 0.9, 10.0 + 3 * i, 0.0) for i in range(30)])
  d.step(0.0, [Seen(HYDRANT, 0.9, 10.0 + 3 * i, 30.0) for i in range(30)])
  assert len(d.m.objects) == mem.MAX_OBJECTS
