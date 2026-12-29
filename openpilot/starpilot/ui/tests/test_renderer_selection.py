import os
import sys
from unittest.mock import patch

from openpilot.starpilot.ui.native import renderer


def select(env: dict[str, str]):
  with patch.object(renderer.Path, "is_file", return_value=True), \
       patch.object(renderer, "_load_extension") as load, \
       patch.dict(os.environ), patch.dict(sys.modules):
    for name in ("raylib_nb", renderer._BACKEND, renderer._ADAPTER):
      sys.modules.pop(name, None)
    for name in ("RAYLIB_BACKEND", renderer.FORCE_ENV):
      os.environ.pop(name, None)
    os.environ.update(env)
    renderer.select_accelerated_backend()
  return load


def test_ui_never_attempts_gpu_import():
  select({}).assert_not_called()


def test_explicit_headless_backend_never_attempts_gpu_import():
  select({"RAYLIB_BACKEND": "headless", renderer.FORCE_ENV: "1"}).assert_not_called()


def test_car_view_forces_the_gpu():
  assert select({renderer.FORCE_ENV: "1"}).call_count == 2
