from types import SimpleNamespace

import pytest

from openpilot.selfdrive.ui.onroad import birds_eye_math as bem
from openpilot.selfdrive.ui.onroad.birds_eye_objects import ObjectLayer
from openpilot.selfdrive.ui.tests.test_birds_eye_math import RECT, _renderer_with_scene
from openpilot.starpilot.render_objects.channel import Frame, Seen
from openpilot.starpilot.render_objects.classes import CYCLIST, HYDRANT, PERSON, STOP_SIGN, TRAFFIC_LIGHT, VEHICLE
from openpilot.starpilot.render_objects.memory import Shown


class _Reader:
  def __init__(self):
    self.frame = None

  def latest(self):
    return self.frame


def _layer():
  t = [0.0]
  reader = _Reader()
  layer = ObjectLayer(reader=reader, gyro=None, clock=lambda: t[0])
  return layer, reader, t


def test_no_detector_costs_nothing_and_shows_nothing():
  layer, _, _ = _layer()
  assert layer.update(10.0, True) == [] and layer.memory.objects == []


def test_objects_appear_move_with_the_car_and_clear_when_the_drive_ends():
  layer, reader, t = _layer()
  for frame in (1, 2):
    t[0] += 0.25
    reader.frame = Frame(0, frame, False, (Seen(VEHICLE, 0.9, 20.0, 3.5),))
    shown = layer.update(0.0, True)
  assert len(shown) == 1 and shown[0].x == pytest.approx(20.0)
  reader.frame = None
  t[0] += 0.25
  assert layer.update(8.0, True)[0].x == pytest.approx(18.0)
  assert layer.update(8.0, False) == [] and layer.memory.objects == []


def test_a_broken_feed_turns_the_layer_off_without_raising():
  class Broken:
    def latest(self):
      raise OSError("gone")
  layer = ObjectLayer(reader=Broken(), gyro=None)
  assert layer.update(10.0, True) == [] and layer.failed
  assert layer.update(10.0, True) == []


def test_detected_cars_draw_beside_but_never_on_top_of_a_lead():
  view, _ = _renderer_with_scene()  # a radar lead 30 m ahead in the lane
  view.objects.shown = [Shown(VEHICLE, 30.0 + 0.5, 0.2, 1.0, False), Shown(VEHICLE, 22.0, 3.6, 0.5, False),
                        Shown(VEHICLE, 30.0 + 5.0, -0.6, 1.0, False),  # the camera ranges it 6 m long: still the lead
                        Shown(PERSON, 15.0, -4.0, 1.0, False)]
  pv = bem.view_params(RECT, view.config)
  cars = view._object_car_poses(view.scene, pv, view._lead_poses(view.scene, pv))
  assert len(cars) == 1
  alpha, (x, y, _) = cars[0]
  assert alpha == 0.5 and x == pytest.approx(22.0 + 2.3) and y == pytest.approx(3.6)


def test_markers_draw_each_kind_and_skip_what_the_map_already_shows(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_renderer as ber
  view, _ = _renderer_with_scene()
  calls = []
  for name in ('draw_rectangle', 'draw_rectangle_rounded', 'draw_circle_v', 'draw_poly', 'draw_ring'):
    monkeypatch.setattr(ber.rl, name, lambda *a, _n=name: calls.append(_n))
  pv = bem.view_params(RECT, view.config)
  for cls in (PERSON, CYCLIST, HYDRANT, STOP_SIGN, TRAFFIC_LIGHT):
    calls.clear()
    view.objects.shown = [Shown(cls, 25.0, 2.0, 1.0, False)]
    view._object_markers(RECT, pv)
    assert calls, cls
    if cls == CYCLIST:
      assert calls.count('draw_ring') == 2
    if cls == STOP_SIGN:
      assert calls.count('draw_poly') == 2
  calls.clear()
  view._control_xy = [(27.0, 3.0)]
  view.objects.shown = [Shown(STOP_SIGN, 25.0, 2.0, 1.0, False)]
  view._object_markers(RECT, pv)
  assert calls == []
  view.objects.shown = [Shown(PERSON, pv.x_max + 50, 0.0, 1.0, False)]
  view._object_markers(RECT, pv)
  assert calls == []


def test_poll_feeds_the_layer_with_the_car_speed(monkeypatch):
  from openpilot.selfdrive.ui.tests.test_birds_eye_math import _SM, _model
  from openpilot.selfdrive.ui.onroad.birds_eye_renderer import BirdsEyeRenderer
  view = BirdsEyeRenderer(text=SimpleNamespace(measure=lambda text, size: (10.0, 10.0), draw=lambda *a: None))
  seen = []
  monkeypatch.setattr(view.objects, 'update', lambda v, active: seen.append((v, active)))
  radar = SimpleNamespace(leadOne=SimpleNamespace(present=False, dRel=0, yRel=0, vRel=0), leadTwo=SimpleNamespace(present=False, dRel=0, yRel=0, vRel=0))
  services = {'modelV2': _model(), 'radarState': radar,
              'carState': SimpleNamespace(steeringAngleDeg=0.0, leftBlinker=False, rightBlinker=False, vEgo=12.0),
              'selfdriveState': SimpleNamespace(enabled=True, experimentalMode=False), 'longitudinalPlan': SimpleNamespace(allowThrottle=True)}
  view.poll(_SM(services, frame=12, updated=True), started_frame=10)
  assert seen == [(12.0, True)]
