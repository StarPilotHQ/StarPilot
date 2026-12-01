from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from openpilot.selfdrive.ui.mici.onroad import cameraview


@pytest.fixture
def view(monkeypatch):
  clock = SimpleNamespace(now=50.0)
  monkeypatch.setattr(cameraview.time, "monotonic", lambda: clock.now)
  monkeypatch.setattr(cameraview, "ui_state", SimpleNamespace(started=True, replay_clock=None))
  camera = cameraview.CameraView.__new__(cameraview.CameraView)
  camera.close = Mock()
  camera.client = Mock()
  camera.client.is_connected.return_value = True
  camera.client.recv.return_value = "buffer"
  camera.frame = None
  camera._switching = False
  camera._texture_needs_update = False
  camera._painted_at = clock.now
  return camera, clock


def test_waits_for_next_camera_frame(view):
  camera, _ = view
  assert camera._wait_for_frame()
  camera.client.recv.assert_called_once_with(timeout_ms=cameraview.PACE_TIMEOUT_MS)
  assert camera.frame == "buffer" and camera._texture_needs_update


def test_camera_timeout_still_draws(view):
  camera, _ = view
  camera.frame = "old"
  camera.client.recv.return_value = None
  assert camera._wait_for_frame()
  assert camera.frame == "old" and not camera._texture_needs_update


@pytest.mark.parametrize("setup", [
  lambda c, clock: setattr(clock, "now", clock.now + 1.0),
  lambda c, clock: setattr(c, "_switching", True),
  lambda c, clock: c.client.is_connected.configure_mock(return_value=False),
  lambda c, clock: setattr(c, "client", None),
  lambda c, clock: setattr(cameraview.ui_state, "started", False),
])
def test_no_wait_when_camera_not_on_screen_or_unavailable(view, setup):
  camera, clock = view
  client = camera.client
  setup(camera, clock)
  assert not camera._wait_for_frame()
  if client is not None:
    client.recv.assert_not_called()


def test_paint_registers_pacer_only_on_four(view, monkeypatch):
  camera, clock = view
  camera._poll_camera = Mock(return_value=False)
  camera._draw_placeholder = Mock()
  set_pacer = Mock()
  monkeypatch.setattr(cameraview.gui_app, "set_frame_pacer", set_pacer)
  rect = cameraview.rl.Rectangle(0, 0, 10, 10)

  monkeypatch.setattr(cameraview, "FRAME_PACED", False)
  cameraview.CameraView._render(camera, rect)
  set_pacer.assert_not_called()

  monkeypatch.setattr(cameraview, "FRAME_PACED", True)
  clock.now += 5
  cameraview.CameraView._render(camera, rect, poll_camera=False)
  set_pacer.assert_not_called()
  cameraview.CameraView._render(camera, rect)
  set_pacer.assert_called_once_with(camera._wait_for_frame)
  assert camera._painted_at == clock.now
