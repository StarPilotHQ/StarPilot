"""Select StarPort's GPU backend or the comma screen's display layers before importing the shared Raylib API."""

from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import sys


_GPU_PATH = Path(__file__).with_name("accelerated")
_SCREEN_PATH = Path(__file__).with_name("screen")
_BACKEND = "raylib_nb._raylib_comma"
_ADAPTER = "openpilot.starpilot.ui.native._raylib_extra"
FORCE_ENV = "STARPILOT_ACCELERATED_RAYLIB"  # set by StarPort's car view; everything else renders on the CPU

# What the display engine does for the comma 3 and 3X screen: "smaller" draws at SCREEN_SCALE and has it enlarged, "camera"
# puts the road camera on a plane under the UI. The Developer toggle has both or neither; SCREEN_ENV picks them by name.
SCREEN_ENV = "STARPILOT_SCREEN_LAYERS"
SCREEN_KEY = "ScreenLayers"
SCREEN_LAYERS = ("smaller", "camera")
SCREEN_DEVICES = ("tici", "tizi")
SCREEN_SCALE = 2 / 3  # 1440x720 on the 2160x1080 panel

_wanted: frozenset[str] = frozenset()
_active: frozenset[str] = frozenset()


def asked_screen_layers(device_type: str) -> frozenset[str]:
  if device_type not in SCREEN_DEVICES:
    return frozenset()
  names = os.getenv(SCREEN_ENV)
  if names is None:
    from openpilot.common.params import Params
    return frozenset(SCREEN_LAYERS if Params().get(SCREEN_KEY, return_default=True) else ())
  return frozenset(names.replace(",", " ").split()).intersection(SCREEN_LAYERS)


def use_screen_layers(device_type: str) -> None:
  """The comma's own UI calls this before Raylib is imported. Other processes keep AGNOS's Raylib."""
  global _wanted
  _wanted = asked_screen_layers(device_type)


def active_screen_layers() -> frozenset[str]:
  """The layers asked for, once the backend that has them is loaded."""
  return _active


def _load_extension(name: str, path: Path):
  spec = spec_from_file_location(name, path)
  if spec is None or spec.loader is None:
    raise ImportError(f"No loader for {path}")
  module = module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


def select_accelerated_backend() -> None:
  global _active
  gpu = os.getenv(FORCE_ENV) == "1"
  if (not (gpu or _wanted) or "raylib_nb" in sys.modules or _BACKEND in sys.modules or _ADAPTER in sys.modules
      or os.getenv("RAYLIB_BACKEND", "").strip().lower() not in ("", "comma")
      or not Path("/AGNOS").is_file()):
    return
  try:
    adapter = _load_extension(_ADAPTER, _GPU_PATH / "_raylib_extra.so") if gpu else None
    backend = _load_extension(_BACKEND, (_GPU_PATH if gpu else _SCREEN_PATH) / "_raylib_comma.abi3.so")
  except (ImportError, OSError) as exc:
    print(f"Raylib acceleration unavailable: {exc}", file=sys.stderr, flush=True)
    return
  if adapter is not None:
    sys.modules[_ADAPTER] = adapter
  else:
    _active = _wanted
  sys.modules[_BACKEND] = backend
