"""Select the accelerated backend before importing the shared Raylib API."""

from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import sys


_GPU_PATH = Path(__file__).with_name("accelerated")
_BACKEND = "raylib_nb._raylib_comma"
_ADAPTER = "openpilot.starpilot.ui.native._raylib_extra"
FORCE_ENV = "STARPILOT_ACCELERATED_RAYLIB"  # StarPort's car view renders on the GPU whatever the panel


def high_resolution_panel(drm: Path) -> bool:
  for connector in drm.glob("card*-DSI-*"):
    try:
      if (connector / "status").read_text().strip() != "connected":
        continue
      mode = (connector / "modes").read_text().splitlines()[0]
      width, height = map(int, mode.split("x"))
      if min(width, height) >= 1080:
        return True
    except (OSError, ValueError, IndexError):
      continue
  return False


def _load_extension(name: str, path: Path):
  spec = spec_from_file_location(name, path)
  if spec is None or spec.loader is None:
    raise ImportError(f"No loader for {path}")
  module = module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


def select_accelerated_backend() -> None:
  forced = os.getenv(FORCE_ENV) == "1"
  if ("raylib_nb" in sys.modules or _BACKEND in sys.modules or _ADAPTER in sys.modules
      or os.getenv("RAYLIB_BACKEND", "").strip().lower() not in ("", "comma")
      or not Path("/AGNOS").is_file()
      or not (forced or high_resolution_panel(Path("/sys/class/drm")))):
    return
  try:
    adapter = _load_extension(_ADAPTER, _GPU_PATH / "_raylib_extra.so")
    backend = _load_extension(_BACKEND, _GPU_PATH / "_raylib_comma.abi3.so")
  except (ImportError, OSError) as exc:
    print(f"Raylib acceleration unavailable: {exc}", file=sys.stderr, flush=True)
    return
  sys.modules[_ADAPTER] = adapter
  sys.modules[_BACKEND] = backend
  if not forced:
    # AGNOS's Raylib writes the panel's color calibration into the display hardware, where it persists.
    # This GPU backend would apply it a second time in its shader, which tints the screen yellow.
    os.environ["DISABLE_COLOR_CORRECTION"] = "1"
