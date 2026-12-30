"""Read the active raylib backend's offscreen render targets."""

import ctypes
from collections.abc import Callable
from functools import cache

import numpy as np
from openpilot.starpilot.ui.raylib import native, rl

# Straight-alpha color over the target, while alpha accumulates as coverage: what a transparent cache stores.
_SRC_ALPHA, _ONE_MINUS_SRC_ALPHA, _ONE, _FUNC_ADD = 0x0302, 0x0303, 1, 0x8006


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
  return bool(getattr(getattr(rl, "cpu", None), "software", False))


software_renderer = software_readback


class _Matrix(ctypes.Structure):
  # Raylib's Matrix declares its fields row by row: m0, m4, m8, m12, m1, ...
  _fields_ = [(f"m{column * 4 + row}", ctypes.c_float) for row in range(4) for column in range(4)]


@cache
def _modelview() -> Callable[[], _Matrix]:
  function = ctypes.CDLL(native.__file__).rlGetMatrixModelview
  function.argtypes = []
  function.restype = _Matrix
  return function


@cache
def _load_identity() -> Callable[[], None]:
  function = ctypes.CDLL(native.__file__).rlLoadIdentity
  function.argtypes = []
  function.restype = None
  return function


def load_identity() -> None:
  """Reset the current matrix to draw in output pixels."""
  _load_identity()()


def modelview_transform() -> tuple[float, float, float, float]:
  """Return model-view scale and offset in output pixels."""
  matrix = _modelview()()
  return matrix.m0, matrix.m5, matrix.m12, matrix.m13


HEADLESS_STARTED: bool = False


def matrix_ready() -> bool:
  """Raylib's matrices can be read: a window is open, or the headless software renderer was started."""
  return rl.is_window_ready() or HEADLESS_STARTED


def modelview_scale() -> tuple[float, float]:
  """Output pixels per drawing unit along x and y under the current matrix."""
  scale_x, scale_y, _, _ = modelview_transform()
  return abs(scale_x), abs(scale_y)


def active_software_framebuffer() -> int:
  """The framebuffer Raylib's software renderer draws into: 0 is its screen buffer."""
  return _software_readback()[0]()


def bind_software_framebuffer(framebuffer: int) -> None:
  _software_readback()[1](framebuffer)


def copy_software_framebuffer(framebuffer: int, width: int, height: int, address: int) -> None:
  """Copy a software framebuffer to memory: rows top-down, pixels BGRA. The bound framebuffer is kept."""
  active, bind, read = _software_readback()
  rl.rl_draw_render_batch_active()
  previous = active()
  bind(framebuffer)
  try:
    read(0, 0, width, height, int(rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8), address)
  finally:
    bind(previous)


def load_native_target(target: rl.RenderTexture) -> rl.Image:
  """Return top-down BGRA on software and bottom-up RGBA on GPU."""
  if not software_readback():
    return rl.load_image_from_texture(target.texture)
  width, height = target.texture.width, target.texture.height
  if not target.id or width <= 0 or height <= 0:
    raise ValueError("Invalid render target")
  image = rl.gen_image_color(width, height, rl.BLANK)
  try:
    pixels = ctypes.c_char.from_buffer(image.data)
    copy_software_framebuffer(target.id, width, height, ctypes.addressof(pixels))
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


def _measure_coverage(premultiplied: np.ndarray, over_white: np.ndarray) -> None:
  """Set the alpha of a drawing over transparent from the same drawing over white, only where it drew."""
  # Opaque white looks untouched over white, and faint color can round to nothing over transparent.
  drawn = (premultiplied.view(np.uint32)[:, :, 0] != 0) | (over_white.view(np.uint32)[:, :, 0] != 0xFFFFFFFF)
  rows = np.flatnonzero(drawn.any(axis=1))
  if not rows.size:
    return
  cols = np.flatnonzero(drawn[rows[0]:rows[-1] + 1].any(axis=0))
  area = np.s_[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
  color = [premultiplied[area][:, :, channel].astype(np.int16) for channel in range(3)]
  white = [over_white[area][:, :, channel] - color[channel] for channel in range(3)]
  # Blending rounds, so the channel that shows the most white is the closest.
  coverage = 255 - np.maximum(np.maximum(white[0], white[1]), white[2])
  # Premultiplied color never exceeds its coverage.
  premultiplied[area][:, :, 3] = np.minimum(np.maximum(coverage, np.maximum(np.maximum(color[0], color[1]), color[2])), 255)


def load_transparent_render(target: rl.RenderTexture, draw: Callable[[], None], *,
                            read: Callable[[rl.RenderTexture], rl.Image] = load_render_target) -> rl.Image:
  """Read back stable drawing as premultiplied color and coverage."""
  def render(background: rl.Color) -> rl.Image:
    rl.begin_texture_mode(target)
    try:
      rl.clear_background(background)
      rl.rl_set_blend_factors_separate(_SRC_ALPHA, _ONE_MINUS_SRC_ALPHA, _ONE, _ONE_MINUS_SRC_ALPHA, _FUNC_ADD, _FUNC_ADD)
      rl.begin_blend_mode(rl.BlendMode.BLEND_CUSTOM_SEPARATE)
      try:
        draw()
      finally:
        rl.end_blend_mode()
    finally:
      rl.end_texture_mode()
    return read(target)

  if not software_renderer():
    return render(rl.BLANK)
  # Both passes must draw the same frame, so animations read one clock.
  get_time, get_frame_time = rl.get_time, rl.get_frame_time
  now, frame_time = get_time(), get_frame_time()
  rl.get_time, rl.get_frame_time = (lambda: now), (lambda: frame_time)
  try:
    image = render(rl.BLANK)
    measured = False
    try:
      over_white = render(rl.WHITE)
      try:
        width, height = target.texture.width, target.texture.height
        _measure_coverage(np.frombuffer(image.data, dtype=np.uint8, count=width * height * 4).reshape(height, width, 4),
                          np.frombuffer(over_white.data, dtype=np.uint8, count=width * height * 4).reshape(height, width, 4))
        measured = True
      finally:
        rl.unload_image(over_white)
    finally:
      if not measured:
        rl.unload_image(image)
  finally:
    rl.get_time, rl.get_frame_time = get_time, get_frame_time
  return image
