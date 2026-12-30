"""Read the active raylib backend's offscreen render targets."""

import ctypes
from collections.abc import Callable
from functools import cache

import numpy as np
from openpilot.starpilot.ui.raylib import native, rl


@cache
def _software_readback():
  library = ctypes.CDLL(native.__file__)
  active = library.rlGetActiveFramebuffer
  active.argtypes = []
  active.restype = ctypes.c_uint
  bind = library.rlEnableFramebuffer
  bind.argtypes = [ctypes.c_uint]
  bind.restype = None
  read = library.rlCopyFramebuffer
  read.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
  read.restype = None
  return active, bind, read


def software_readback() -> bool:
  return getattr(getattr(rl, "cpu", None), "software", False)


class _Matrix(ctypes.Structure):
  # Raylib's Matrix declares its fields row by row: m0, m4, m8, m12, m1, ...
  _fields_ = [(f"m{column * 4 + row}", ctypes.c_float) for row in range(4) for column in range(4)]


@cache
def _modelview() -> Callable[[], _Matrix]:
  function = ctypes.CDLL(native.__file__).rlGetMatrixModelview
  function.argtypes = []
  function.restype = _Matrix
  return function


def modelview_transform() -> tuple[float, float, float, float]:
  """Return model-view scale and offset in output pixels."""
  matrix = _modelview()()
  return matrix.m0, matrix.m5, matrix.m12, matrix.m13


def active_software_framebuffer() -> int:
  """The framebuffer Raylib's software renderer draws into: 0 is its screen buffer."""
  return _software_readback()[0]()


def load_native_target(target: rl.RenderTexture) -> rl.Image:
  """Return top-down BGRA on software and bottom-up RGBA on GPU."""
  if not software_readback():
    return rl.load_image_from_texture(target.texture)
  width, height = target.texture.width, target.texture.height
  if not target.id or width <= 0 or height <= 0:
    raise ValueError("Invalid render target")
  image = rl.gen_image_color(width, height, rl.BLANK)
  try:
    active, bind, read = _software_readback()
    rl.rl_draw_render_batch_active()
    previous = active()
    bind(target.id)
    try:
      pixels = ctypes.c_char.from_buffer(image.data)
      read(0, 0, width, height, image.format, ctypes.byref(pixels))
    finally:
      bind(previous)
  except BaseException:
    rl.unload_image(image)
    raise
  return image


def load_render_target(target: rl.RenderTexture) -> rl.Image:
  image = load_native_target(target)
  if not software_readback():
    return image
  try:
    width, height = target.texture.width, target.texture.height
    rgba = np.frombuffer(image.data, dtype=np.uint8).reshape(height, width, 4)
    # Software framebuffer readback is top-down BGRA. Match the GPU readback.
    rgba[:] = np.take(rgba[::-1], [2, 1, 0, 3], axis=2)
  except BaseException:
    rl.unload_image(image)
    raise
  return image
