import os
import sys
from unittest.mock import patch

import pytest

from openpilot.common.params import Params
from openpilot.starpilot.ui.native import renderer


def select(env: dict[str, str], device: str | None = None):
  with patch.object(renderer.Path, "is_file", return_value=True), \
       patch.object(renderer, "_load_extension") as load, \
       patch.dict(os.environ), patch.dict(sys.modules), \
       patch.object(renderer, "_wanted", renderer._wanted), patch.object(renderer, "_active", frozenset()):
    for name in ("raylib_nb", renderer._BACKEND, renderer._ADAPTER):
      sys.modules.pop(name, None)
    for name in ("RAYLIB_BACKEND", renderer.FORCE_ENV, renderer.SCREEN_ENV):
      os.environ.pop(name, None)
    os.environ.update(env)
    if device is not None:
      renderer.use_screen_layers(device)
    renderer.select_accelerated_backend()
    load.active = renderer.active_screen_layers()
  return load


def test_ui_never_attempts_gpu_import():
  select({}).assert_not_called()


def test_explicit_headless_backend_never_attempts_gpu_import():
  select({"RAYLIB_BACKEND": "headless", renderer.FORCE_ENV: "1"}).assert_not_called()


def test_car_view_forces_the_gpu():
  assert select({renderer.FORCE_ENV: "1"}).call_count == 2


@pytest.fixture
def params(tmp_path, monkeypatch):
  monkeypatch.setenv("PARAMS_ROOT", str(tmp_path))
  return Params()


@pytest.mark.parametrize("device", ["tici", "tizi"])
def test_the_comma_3_and_3x_use_both_layers_unless_turned_off(params, device):
  load = select({}, device)
  [(_name, path)] = [call.args for call in load.call_args_list]
  assert path.parent.name == "screen" and load.active == {"smaller", "camera"}
  params.put_bool(renderer.SCREEN_KEY, False, block=True)
  select({}, device).assert_not_called()
  params.put_bool(renderer.SCREEN_KEY, True, block=True)
  assert select({}, device).active == {"smaller", "camera"}


def test_the_environment_wins_over_the_toggle(params):
  assert select({renderer.SCREEN_ENV: "camera"}, "tizi").active == {"camera"}
  select({renderer.SCREEN_ENV: ""}, "tizi").assert_not_called()
  select({renderer.SCREEN_ENV: "something else"}, "tizi").assert_not_called()


def test_only_the_comma_3_and_3x_ui_uses_layers(params):
  params.put_bool(renderer.SCREEN_KEY, True, block=True)
  assert renderer.asked_screen_layers("mici") == frozenset()  # StarPort asks too, before it holds back a plane
  select({}, "mici").assert_not_called()
  select({}).assert_not_called()  # another program, which never asked


def test_the_car_view_keeps_its_gpu_backend(params):
  load = select({renderer.FORCE_ENV: "1"}, "tizi")
  assert load.call_count == 2 and load.active == frozenset()


def test_a_backend_that_does_not_load_leaves_agnoss_raylib():
  with patch.object(renderer.Path, "is_file", return_value=True), patch.dict(os.environ), patch.dict(sys.modules), \
       patch.object(renderer, "_load_extension", side_effect=ImportError("no")), \
       patch.object(renderer, "_wanted", frozenset({"camera"})), patch.object(renderer, "_active", frozenset()):
    for name in ("raylib_nb", renderer._BACKEND, renderer._ADAPTER):
      sys.modules.pop(name, None)
    os.environ.pop("RAYLIB_BACKEND", None)
    renderer.select_accelerated_backend()
    assert renderer._BACKEND not in sys.modules and renderer.active_screen_layers() == frozenset()
