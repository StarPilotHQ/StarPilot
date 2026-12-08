import json
import math

from openpilot.starpilot.ui import desk_mode
from openpilot.starpilot.ui.desk_mode import DeskMode, screen_angle, wants_flip
from openpilot.starpilot.ui.onroad_customization import default_document, validate_document


G = 9.81


def tilt(deg):
  r = math.radians(deg)
  return [G * math.sin(r), 0.0, G * math.cos(r)]


class Clock:
  def __init__(self):
    self.t = 0.0

  def __call__(self):
    return self.t


def test_screen_angle():
  assert abs(screen_angle(tilt(90)) - 90) < 1e-6
  assert abs(screen_angle(tilt(0))) < 1e-6
  assert abs(screen_angle(tilt(-60)) + 60) < 1e-6
  assert screen_angle([0.0, 0.0, 0.0]) is None
  assert screen_angle([float("nan"), 0.0, 9.8]) is None
  assert screen_angle(None) is None


def test_hysteresis():
  assert not wants_flip(82, False)
  assert wants_flip(79, False)
  assert wants_flip(82, True)
  assert not wants_flip(86, True)


def run(desk, clock, sample, seconds, onroad=False, enabled=True):
  state = None
  for _ in range(int(seconds * 20)):
    clock.t += 0.05
    sample_value[0] = sample
    state = desk.update(enabled, onroad)
  return state


sample_value = [None]


def make():
  clock = Clock()
  return DeskMode(read=lambda: sample_value[0], clock=clock), clock


def test_flips_after_hold_and_back():
  desk, clock = make()
  assert run(desk, clock, tilt(90), 2) is False
  assert run(desk, clock, tilt(40), 0.5) is False
  assert run(desk, clock, tilt(40), 1) is True
  assert run(desk, clock, tilt(83), 2) is True
  assert run(desk, clock, tilt(89), 2) is False


def test_onroad_and_disabled_never_flip():
  desk, clock = make()
  assert run(desk, clock, tilt(-80), 3) is True
  assert desk.update(True, True) is False
  assert run(desk, clock, tilt(-80), 3, onroad=True) is False
  assert run(desk, clock, tilt(-80), 3, enabled=False) is False


def test_stale_sensor_unflips():
  desk, clock = make()
  assert run(desk, clock, tilt(-80), 3) is True
  assert run(desk, clock, None, 1) is True
  assert run(desk, clock, None, 3) is False


def test_document_field():
  document = default_document()
  assert 'deskMode' not in validate_document(document)
  document['deskMode'] = True
  assert validate_document(document)['deskMode'] is True
  document['deskMode'] = 1
  try:
    validate_document(document)
    raise AssertionError('accepted non-bool desk mode')
  except ValueError:
    pass


class Params:
  def __init__(self, path):
    self.path = path

  def get_param_path(self, key):
    return str(self.path / key)


def test_saved_enabled(tmp_path):
  params = Params(tmp_path)
  assert desk_mode.saved_enabled(params) is False
  (tmp_path / "OnroadCustomizations").write_text(json.dumps({"deskMode": True}))
  assert desk_mode.saved_enabled(params) is True
  (tmp_path / "OnroadCustomizations").write_text(json.dumps({"deskMode": 1}))
  assert desk_mode.saved_enabled(params) is False
  (tmp_path / "OnroadCustomizations").write_text("{")
  assert desk_mode.saved_enabled(params) is False
