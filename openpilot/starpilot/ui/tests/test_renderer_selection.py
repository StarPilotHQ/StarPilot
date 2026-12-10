import os
import sys
from unittest.mock import patch

import pytest

from openpilot.starpilot.ui.native.renderer import high_resolution_panel, select_accelerated_backend


@pytest.mark.parametrize(("status", "modes", "expected"), [
  ("connected", "1080x2160\n", True),
  ("connected", "2160x1080\n", True),
  ("connected", "240x536\n", False),
  ("disconnected", "1080x2160\n", False),
  ("connected", "bad-mode\n", False),
  ("connected", "", False),
])
def test_preferred_internal_display_mode(tmp_path, status, modes, expected):
  connector = tmp_path / "card0-DSI-1"
  connector.mkdir()
  (connector / "status").write_text(status)
  (connector / "modes").write_text(modes)
  assert high_resolution_panel(tmp_path) == expected


def test_external_monitor_does_not_select_the_comma_gpu(tmp_path):
  connector = tmp_path / "card0-HDMI-A-1"
  connector.mkdir()
  (connector / "status").write_text("connected")
  (connector / "modes").write_text("3840x2160")
  assert not high_resolution_panel(tmp_path)


def test_explicit_headless_backend_never_attempts_gpu_import():
  with patch.dict(os.environ, {"RAYLIB_BACKEND": "headless"}), \
       patch("openpilot.starpilot.ui.native.renderer._load_extension") as load:
    select_accelerated_backend()
    load.assert_not_called()


def test_car_view_forces_the_gpu_on_any_panel():
  with patch.dict(os.environ, {"STARPILOT_ACCELERATED_RAYLIB": "1"}), \
       patch("openpilot.starpilot.ui.native.renderer.Path.is_file", return_value=True), \
       patch("openpilot.starpilot.ui.native.renderer.high_resolution_panel", return_value=False), \
       patch("openpilot.starpilot.ui.native.renderer._load_extension") as load, \
       patch.dict(os.environ), patch.dict(sys.modules):
    for name in ("raylib_nb", "raylib_nb._raylib_comma", "openpilot.starpilot.ui.native._raylib_extra"):
      sys.modules.pop(name, None)
    os.environ.pop("RAYLIB_BACKEND", None)
    os.environ.pop("DISABLE_COLOR_CORRECTION", None)
    select_accelerated_backend()
    assert load.call_count == 2
    assert "DISABLE_COLOR_CORRECTION" not in os.environ
