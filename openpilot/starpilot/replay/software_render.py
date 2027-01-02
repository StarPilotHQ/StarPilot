"""Raylib's CPU renderer without a window, and its frames as top-down RGBA."""
import time

import cv2
import numpy as np

from openpilot.starpilot.system.starport.headless_egl import HeadlessContext


class SoftwareContext(HeadlessContext):
  _white = None

  def _initialize(self, width: int, height: int):
    from openpilot.starpilot.ui.raylib import rl
    self.rl = rl
    rl.rlgl_init(width, height)
    self._rlgl_ready = True
    rl.rl_set_framebuffer_width(width)
    rl.rl_set_framebuffer_height(height)
    # The CPU renderer has no default texture, and shapes need a white one.
    image = rl.gen_image_color(1, 1, rl.WHITE)
    try:
      self._white = rl.load_texture_from_image(image)
    finally:
      rl.unload_image(image)
    rl.set_shapes_texture(self._white, rl.Rectangle(0, 0, 1, 1))
    started = time.monotonic()
    self.frame_time = self._fps_frame_time = 1 / 30
    self._last_frame: float | None = None
    vars(rl).update(get_time=lambda: time.monotonic() - started,
                    get_frame_time=lambda: self.frame_time,
                    get_fps=lambda: max(1, round(1 / self._fps_frame_time)))

  def close(self) -> None:
    if self._white is not None:
      self.rl.unload_texture(self._white)
      self._white = None
    super().close()


class SoftwareReadback:
  def __init__(self, width: int, height: int):
    self.frame = np.empty((height, width, 4), np.uint8)
    self.pending = False

  def start(self, target) -> None:
    from openpilot.starpilot.ui.raylib import rl
    from openpilot.starpilot.ui.render_target import load_native_target
    if self.pending:
      raise RuntimeError('Previous frame was not finished')
    image = load_native_target(target)
    try:
      cv2.cvtColor(np.frombuffer(image.data, np.uint8).reshape(self.frame.shape), cv2.COLOR_BGRA2RGBA, dst=self.frame)
    finally:
      rl.unload_image(image)
    self.frame[..., 3] = 255  # blending leaves partial alpha behind
    self.pending = True

  def finish(self) -> memoryview:
    if not self.pending:
      raise RuntimeError('No frame to finish')
    return memoryview(self.frame).cast('B')

  def release(self) -> None:
    self.pending = False
