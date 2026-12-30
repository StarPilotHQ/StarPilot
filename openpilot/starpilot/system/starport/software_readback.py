"""Car frames from Raylib's software renderer, read straight from memory.

The software renderer has no GPU, so there is nothing to read back asynchronously and
no shader to convert to NV12: the encoder converts the RGBA frame itself
(``hw/rgba_to_nv12.h``). This copies the visible content target into the car's
frame, places it inside the margins exactly as the GPU passes do, and turns the
renderer's BGRA into the RGBA the encoder reads. When the content fills the renderer's own
screen buffer, the frame is drawn there instead and read straight from its memory.
"""

from __future__ import annotations

import ctypes

import numpy as np

MARGIN_COLOR = (6, 6, 15, 255)  # the GPU passes' padding (gpu_nv12)

try:
  import cv2
except ImportError:  # the comma's venv ships OpenCV; the numpy path is ~15x slower there
  cv2 = None


def content_origin(margin_w: int, margin_h: int, content_left: int | None, content_top: int | None) -> tuple[int, int]:
  """Where the visible area starts in the frame; an odd extra margin row goes above it, as in Nv12Converter."""
  return (margin_w // 2 if content_left is None else content_left,
          margin_h - margin_h // 2 if content_top is None else content_top)


def _screen_buffer(width: int, height: int) -> np.ndarray | None:
  """Raylib's software screen buffer as an array, if it is exactly the content's size."""
  try:
    from openpilot.starpilot.ui.raylib import rl
    screen = getattr(getattr(rl, "cpu", None), "screen", None)
  except ImportError:
    screen = None
  if screen is not None:  # Raylib post116 (AGNOS 20.8.3) hands out the buffer itself
    try:
      buffer = screen()
    except RuntimeError:
      return None
    return buffer if buffer.shape == (height, width, 4) and buffer.dtype == np.uint8 else None
  try:
    from raylib_nb._backend import native
    color_buffer = ctypes.CDLL(native.__file__).swGetColorBuffer
  except (AttributeError, ImportError, OSError):
    return None
  color_buffer.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
  color_buffer.restype = ctypes.c_void_p
  w, h = ctypes.c_int(), ctypes.c_int()
  address = color_buffer(ctypes.byref(w), ctypes.byref(h))
  if not address or (w.value, h.value) != (width, height):
    return None
  return np.ctypeslib.as_array((ctypes.c_uint8 * (width * height * 4)).from_address(address)).reshape(height, width, 4)


class SoftwareReadback:
  """FrameReadback's interface for the software renderer. Always synchronous."""

  asynchronous = False

  def __init__(self, width: int, height: int, content_width: int, content_height: int, left: int, top: int):
    if not (0 <= left <= width - content_width and 0 <= top <= height - content_height):
      raise ValueError("Content lies outside the frame")
    self.size = width * height * 4
    self._frame = np.empty((height, width, 4), np.uint8)
    self._frame[:] = MARGIN_COLOR
    self._visible = self._frame[top:top + content_height, left:left + content_width]
    self._content = np.empty((content_height, content_width, 4), np.uint8)
    self.pixels = memoryview(self._frame.reshape(-1))
    self.pending = False
    self.converter = "opencv" if cv2 is not None else "numpy"
    self._screen = _screen_buffer(content_width, content_height) if cv2 is not None else None

  @property
  def direct(self) -> bool:
    """The content is drawn straight into Raylib's screen buffer and read from there."""
    return self._screen is not None

  def target(self) -> None:
    """Called inside the content target's texture mode: draw to the screen buffer instead, when it can be read directly."""
    if self._screen is not None:
      from openpilot.starpilot.ui.render_target import bind_software_framebuffer
      bind_software_framebuffer(0)

  def start(self, regions: list[tuple[int, int, int, int]]) -> None:
    """``regions`` holds the one content target, as (framebuffer, width, height, unused offset)."""
    from openpilot.starpilot.ui.render_target import copy_software_framebuffer
    if self.pending:
      raise RuntimeError("Previous frame was not finished")
    height, width = self._content.shape[:2]
    [(framebuffer, region_width, region_height, _)] = regions
    if (region_width, region_height) != (width, height):
      raise ValueError("Content target does not match the visible area")
    if self._screen is not None:
      assert cv2 is not None
      cv2.flip(self._screen, 0, dst=self._visible)  # the screen buffer is RGBA, bottom row first
      self.pending = True
      return
    copy_software_framebuffer(framebuffer, width, height, self._content.ctypes.data)
    # Alpha passes through: the encoder reads only RGB.
    if cv2 is not None:
      cv2.cvtColor(self._content, cv2.COLOR_BGRA2RGBA, dst=self._visible)
    else:
      self._visible[..., 0] = self._content[..., 2]
      self._visible[..., 1] = self._content[..., 1]
      self._visible[..., 2] = self._content[..., 0]
    self.pending = True

  def ready(self) -> bool:
    return self.pending

  def gpu_finish(self) -> None:
    pass

  def finish(self) -> memoryview:
    if not self.pending:
      raise RuntimeError("No frame to finish")
    return self.pixels

  def release(self) -> None:
    self.pending = False

  def fall_back_to_sync(self) -> None:
    self.release()

  def close(self) -> None:
    self.release()
