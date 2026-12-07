"""Read the active raylib backend's offscreen render targets."""

import ctypes
from functools import cache

import numpy as np
from raylib_nb._backend import native

from openpilot.starpilot.ui.raylib import rl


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


def load_render_target(target: rl.RenderTexture) -> rl.Image:
  if not getattr(getattr(rl, "cpu", None), "software", False):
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
    rgba = np.frombuffer(image.data, dtype=np.uint8).reshape(height, width, 4)
    # Software framebuffer readback is top-down BGRA. Match the GPU readback.
    rgba[:] = np.take(rgba[::-1], [2, 1, 0, 3], axis=2)
  except BaseException:
    rl.unload_image(image)
    raise
  return image
