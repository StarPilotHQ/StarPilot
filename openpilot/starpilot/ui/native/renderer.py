"""Select StarPort's GPU backend before importing the shared Raylib API."""

from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import sys


_GPU_PATH = Path(__file__).with_name("accelerated")
_BACKEND = "raylib_nb._raylib_comma"
_ADAPTER = "openpilot.starpilot.ui.native._raylib_extra"
FORCE_ENV = "STARPILOT_ACCELERATED_RAYLIB"  # set by StarPort's car view; everything else renders on the CPU


def _load_extension(name: str, path: Path):
  spec = spec_from_file_location(name, path)
  if spec is None or spec.loader is None:
    raise ImportError(f"No loader for {path}")
  module = module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


def select_accelerated_backend() -> None:
  if (os.getenv(FORCE_ENV) != "1" or "raylib_nb" in sys.modules or _BACKEND in sys.modules or _ADAPTER in sys.modules
      or os.getenv("RAYLIB_BACKEND", "").strip().lower() not in ("", "comma")
      or not Path("/AGNOS").is_file()):
    return
  try:
    adapter = _load_extension(_ADAPTER, _GPU_PATH / "_raylib_extra.so")
    backend = _load_extension(_BACKEND, _GPU_PATH / "_raylib_comma.abi3.so")
  except (ImportError, OSError) as exc:
    print(f"Raylib acceleration unavailable: {exc}", file=sys.stderr, flush=True)
    return
  sys.modules[_ADAPTER] = adapter
  sys.modules[_BACKEND] = backend
