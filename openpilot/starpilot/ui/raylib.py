"""Native Raylib API shared by StarPilot and upstream widgets."""
from openpilot.starpilot.ui.native.renderer import select_accelerated_backend

select_accelerated_backend()

import raylib_nb as rl  # noqa: E402
from raylib_nb._backend import native  # noqa: E402
from openpilot.starpilot.ui.native import _raylib_extra  # noqa: E402

native_library_path = native.__file__
if native_library_path is None:
  raise RuntimeError("The active Raylib backend has no native library path")

_raylib_extra.install(rl, native_library_path)
