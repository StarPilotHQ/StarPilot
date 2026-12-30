"""Cache stable widgets for the software car renderer."""

from __future__ import annotations

import math
from collections.abc import Callable, Hashable

import numpy as np

from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.render_target import bind_software_framebuffer, load_identity, modelview_transform

ENABLED: bool = False
STABLE_FRAMES = 2
MAX_PIXELS = 250_000
_SRC_ALPHA, _ONE_MINUS_SRC_ALPHA, _ONE, _FUNC_ADD = 0x0302, 0x0303, 1, 0x8006

_pending: list[tuple[Retained, tuple, Callable[[], None]]] = []


class Retained:
  def __init__(self):
    self._seen: tuple[tuple, int] | None = None
    self._cache: tuple[tuple, np.ndarray] | None = None
    self._build_failed = False

  def clear(self) -> None:
    if self._seen is not None:
      _pending[:] = [entry for entry in _pending if entry[0] is not self]
    self._seen = self._cache = None
    self._build_failed = False

  def draw(self, key: Hashable, bounds: tuple[float, float, float, float], draw: Callable[[], None]) -> None:
    """Draw stable content within bounds, using a cached image when available."""
    if not ENABLED:
      draw()
      return
    scale_x, scale_y, offset_x, offset_y = modelview_transform()
    x, y, width, height = bounds
    left, top = math.floor(x * scale_x + offset_x), math.floor(y * scale_y + offset_y)
    pixels_wide = math.ceil((x + width) * scale_x + offset_x) - left
    pixels_high = math.ceil((y + height) * scale_y + offset_y) - top
    full_key = ((key, bounds), left, top, pixels_wide, pixels_high, scale_x, scale_y, offset_x, offset_y)
    if self._cache is not None and self._cache[0] == full_key:
      rl.rl_push_matrix()
      try:
        load_identity()
        rl.cpu.target_raylib()
        rl.cpu.blit(self._cache[1], pixels_wide, pixels_high, 4 * pixels_wide, False, rl.Rectangle(0, 0, pixels_wide, pixels_high),
                    rl.Rectangle(left, top, pixels_wide, pixels_high), rl.Vector2(0, 0), 0., rl.WHITE, False)
      finally:
        rl.rl_pop_matrix()
      return
    draw()
    count = self._seen[1] + 1 if self._seen is not None and self._seen[0] == full_key else 1
    self._seen = full_key, count
    if count == STABLE_FRAMES and scale_x > 0 and scale_y > 0 and 0 < pixels_wide * pixels_high <= MAX_PIXELS:
      _pending.append((self, full_key, draw))

  def _build(self, target, full_key: tuple, draw: Callable[[], None]) -> None:
    _, left, top, width, height, scale_x, scale_y, offset_x, offset_y = full_key
    screen = rl.cpu.screen()
    screen_height, screen_width = screen.shape[:2]
    if left < 0 or top < 0 or left + width > screen_width or top + height > screen_height:
      return  # partly off screen: keeps drawing itself
    rows, columns = slice(screen_height - top - height, screen_height - top), slice(left, left + width)  # bottom row first

    def render(background: int) -> np.ndarray:
      rl.begin_texture_mode(target)
      try:
        bind_software_framebuffer(0)
        screen[rows, columns] = background
        rl.rl_set_blend_factors_separate(_SRC_ALPHA, _ONE_MINUS_SRC_ALPHA, _ONE, _ONE_MINUS_SRC_ALPHA, _FUNC_ADD, _FUNC_ADD)
        rl.begin_blend_mode(rl.BlendMode.BLEND_CUSTOM_SEPARATE)
        rl.rl_push_matrix()
        try:
          rl.rl_translatef(offset_x, offset_y, 0)
          rl.rl_scalef(scale_x, scale_y, 1)
          draw()
        finally:
          rl.rl_pop_matrix()
          rl.end_blend_mode()
        rl.rl_draw_render_batch_active()
        return screen[rows, columns][::-1].copy()
      finally:
        rl.end_texture_mode()

    # The same drawing over clear and over white: what white shows through is what the drawing leaves uncovered.
    premultiplied = render(0)
    shown = render(255)[..., :3].astype(np.int16)
    coverage = 255 - (shown - premultiplied[..., :3]).max(axis=2)
    premultiplied[..., 3] = np.clip(coverage, premultiplied[..., :3].max(axis=2), 255)
    self._cache = full_key, premultiplied  # premultiplied, rows top-down: what rl.cpu.blit takes


def prepare(target) -> None:
  """Build pending widget caches between frames."""
  while _pending:
    retained, full_key, draw = _pending.pop()
    if retained._seen is None or retained._seen[0] != full_key:
      continue
    try:
      retained._build(target, full_key, draw)
      retained._build_failed = False
    except (OSError, ValueError, RuntimeError):
      if not retained._build_failed:
        cloudlog.exception("Could not cache a projection widget")
      retained._seen = None
      retained._build_failed = True
