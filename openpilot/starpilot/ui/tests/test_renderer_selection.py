import os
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
