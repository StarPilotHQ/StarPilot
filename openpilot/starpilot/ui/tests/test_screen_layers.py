"""The road camera on a display layer under the comma's UI: where it goes, and when the CPU draws it instead."""

import ctypes
import errno
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from openpilot.starpilot.ui.native import screen_layers

CURVE = np.clip(np.arange(1280) - 512, 0, 255).astype(np.uint8)
PANEL, SMALL = (2160, 1080), (1440, 720)
ROAD = SimpleNamespace(x=0, y=0, width=1928, height=1208)
CONTENT = SimpleNamespace(x=30, y=30, width=2100, height=1020)
# The road is drawn larger than the panel, as the UI zooms it, and the scissor cuts it to the content.
DRAWN = SimpleNamespace(x=-110.5, y=-201.3, width=2376, height=1488.8)


class Function:
  """A ctypes function: callable, and takes argtypes."""

  def __init__(self, call):
    self.call = call

  def __call__(self, *args):
    return self.call(*args)


class Display:
  def __init__(self, drawn):
    self.drawn, self.error, self.requests = drawn, 0, []
    self.CommaDrawCamera, self.CommaDisplayState = Function(self._draw), Function(self._state)

  def _draw(self, pointer):
    request = ctypes.cast(pointer, ctypes.POINTER(screen_layers._CameraFrame)).contents
    self.requests.append({"frame": request.frame, "source": list(request.source), "target": list(request.target),
                          "mirrored": request.mirrored, "fd": request.fd, "size": request.size})
    return self.error

  def _state(self, state):
    scale = self.drawn[0] / PANEL[0]
    state[:] = [*PANEL, *self.drawn, bool(self.requests) and not self.error, self.error,
                *(int(v * scale) for v in (CONTENT.x, CONTENT.y, CONTENT.width, CONTENT.height))]


def frame():
  return SimpleNamespace(fd=7, data=np.full(2048 * 1216 * 3 // 2, 128, np.uint8), width=1928, height=1208, stride=2048, uv_offset=2048 * 1216)


@pytest.fixture(params=[PANEL, SMALL])
def setup(request, monkeypatch):
  width, height = request.param
  screen = np.full((height, width, 4), 255, np.uint8)
  monkeypatch.setattr(screen_layers, "rl", SimpleNamespace(cpu=SimpleNamespace(screen=lambda: screen), rl_draw_render_batch_active=lambda: None))
  monkeypatch.setattr(screen_layers, "active_screen_layers", lambda: frozenset({"camera"}))
  monkeypatch.setattr(screen_layers, "active_software_framebuffer", lambda: 0)
  scale = width / PANEL[0]
  monkeypatch.setattr(screen_layers, "modelview_transform", lambda: (scale, scale, 0.0, 0.0))
  display = Display((width, height))
  return screen_layers.ScreenLayers(display), display, screen


def test_the_struct_is_the_size_the_library_expects():
  assert ctypes.sizeof(screen_layers._CameraFrame) == 216


def test_the_camera_is_sharp_and_shows_through_the_ui_only_inside_the_content(setup):
  layers, display, screen = setup
  assert layers.draw_camera(frame(), ROAD, DRAWN, CURVE, 256, True)
  [request] = display.requests
  # In the panel's own pixels however small the UI is drawn, within a pixel or two of the scissor.
  assert np.abs(np.subtract(request["target"], [30, 30, 2100, 1020])).max() <= 4
  assert not any(value % 2 for value in request["source"])
  x, y, w, h = request["source"]
  assert np.abs(np.subtract([x, y, w, h], [114.0, 187.7, 1704.0, 827.6])).max() <= 4
  scale = screen.shape[1] / PANEL[0]
  left, right, top, bottom = (int(v * scale) for v in (30, 2130, 30, 1050))
  clear = (screen == 0).all(axis=2)[::-1]  # rows are bottom up
  assert clear[top:bottom, left:right].all() and clear.sum() == (bottom - top) * (right - left)


def test_a_repeated_frame_is_not_rotated_again(setup):
  layers, display, _screen = setup
  first, second = frame(), frame()
  for picture in (first, first, second):
    layers.draw_camera(picture, ROAD, DRAWN, CURVE, 256, True)
  numbers = [request["frame"] for request in display.requests]
  assert numbers[0] == numbers[1] != numbers[2]


def test_a_refused_layer_leaves_the_camera_to_the_cpu_for_good(setup):
  layers, display, screen = setup
  display.error = -errno.EINVAL
  assert not layers.draw_camera(frame(), ROAD, DRAWN, CURVE, 256, True)
  assert (screen == 255).all() and layers.state()["camera_layer_error"] == "EINVAL"
  display.error = 0
  assert not layers.draw_camera(frame(), ROAD, DRAWN, CURVE, 256, True) and len(display.requests) == 1


def test_a_screen_that_is_still_turning_on_is_tried_again(setup):
  layers, display, _screen = setup
  display.error = -errno.EAGAIN
  assert not layers.draw_camera(frame(), ROAD, DRAWN, CURVE, 256, True)
  display.error = 0
  assert layers.draw_camera(frame(), ROAD, DRAWN, CURVE, 256, True)


def test_drawing_into_a_texture_stays_on_the_cpu(setup, monkeypatch):
  layers, display, _screen = setup
  monkeypatch.setattr(screen_layers, "active_software_framebuffer", lambda: 3)
  assert not layers.draw_camera(frame(), ROAD, DRAWN, CURVE, 256, True) and not display.requests


def test_colors_follow_the_scene_every_few_seconds(setup, monkeypatch):
  layers, _display, _screen = setup
  now, fits = [0.0], []
  layers.clock = lambda: now[0]
  fit = screen_layers.fit_csc
  monkeypatch.setattr(screen_layers, "fit_csc", lambda *args: fits.append(1) or fit(*args))
  for now[0] in (0.0, 0.5, 1.0, screen_layers.REFIT_S + 0.1):
    layers.draw_camera(frame(), ROAD, DRAWN, CURVE, 256, True)
  assert len(fits) == 2


def test_the_developer_toggle_is_the_3xs_and_saves_only_while_parked(tmp_path, monkeypatch):
  from openpilot.selfdrive.ui.layouts.settings import developer
  monkeypatch.setenv("PARAMS_ROOT", str(tmp_path))
  ui = SimpleNamespace(is_offroad=lambda: True, add_offroad_transition_callback=lambda _callback: None)
  monkeypatch.setattr(developer, "ui_state", ui)
  monkeypatch.setattr(developer, "toggle_item", lambda _title, initial_state, **_kwargs: MagicMock(state=initial_state))
  monkeypatch.setattr(developer, "Scroller", MagicMock())
  monkeypatch.setattr(developer, "button_item", MagicMock())
  monkeypatch.setattr(developer, "ssh_key_item", MagicMock())
  for device, shown in (("mici", False), ("tici", True), ("tizi", True)):
    monkeypatch.setattr(developer, "HARDWARE", SimpleNamespace(get_device_type=lambda device=device: device))
    layout = developer.DeveloperLayout()
    layout._screen_layers_toggle.set_visible.assert_called_once_with(shown)
    assert layout._screen_layers_toggle.state is True  # on until it is turned off
  for parked, state, saved in ((True, False, False), (False, True, False), (True, True, True)):
    ui.is_offroad = lambda parked=parked: parked
    layout._on_screen_layers(state)
    assert layout._params.get_bool(developer.SCREEN_KEY) is saved
    layout._screen_layers_toggle.action_item.set_state.assert_called_with(saved)
