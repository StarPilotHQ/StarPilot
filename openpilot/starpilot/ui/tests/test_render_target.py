from unittest import SkipTest

import numpy as np

from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.render_target import load_render_target


def test_software_readback_keeps_colors_orientation_and_current_target():
  if not getattr(getattr(rl, "cpu", None), "software", False):
    raise SkipTest("software renderer unavailable")
  owns_window = not rl.is_window_ready()
  if owns_window:
    rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
    rl.init_window(64, 48, "Raylib framebuffer readback")
  first = rl.load_render_texture(12, 9)
  second = rl.load_render_texture(12, 9)
  try:
    rl.begin_texture_mode(first)
    rl.clear_background(rl.BLANK)
    rl.draw_rectangle(0, 0, 12, 4, rl.RED)
    rl.end_texture_mode()
    rl.begin_texture_mode(second)
    try:
      rl.clear_background(rl.BLUE)
      image = load_render_target(first)
      try:
        rows = np.frombuffer(image.to_bytes(12 * 9 * 4), np.uint8).reshape(9, 12, 4)
        assert tuple(rows[-1, 0]) == (rl.RED.r, rl.RED.g, rl.RED.b, 255)
        assert tuple(rows[0, 0]) == (0, 0, 0, 0)
      finally:
        rl.unload_image(image)
      rl.draw_rectangle(0, 0, 12, 4, rl.GREEN)
    finally:
      rl.end_texture_mode()
    image = load_render_target(second)
    try:
      rows = np.frombuffer(image.to_bytes(12 * 9 * 4), np.uint8).reshape(9, 12, 4)
      assert tuple(rows[-1, 0]) == (rl.GREEN.r, rl.GREEN.g, rl.GREEN.b, 255)
      assert tuple(rows[0, 0]) == (rl.BLUE.r, rl.BLUE.g, rl.BLUE.b, 255)
    finally:
      rl.unload_image(image)
  finally:
    rl.unload_render_texture(first)
    rl.unload_render_texture(second)
    if owns_window:
      rl.close_window()
