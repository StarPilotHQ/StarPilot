import os
import subprocess
import sys
from unittest import SkipTest

import numpy as np
import pytest

from openpilot.common.basedir import BASEDIR
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.render_target import _measure_coverage, load_render_target, load_transparent_render


def test_software_readback_keeps_colors_orientation_and_current_target():
  if getattr(getattr(rl, "cpu", None), "software", False):
    check_software_readback()
  elif os.getenv("STARPILOT_TEST_SOFTWARE_EGL") == "1":
    # Mesa tests overlay the older GLES wheel. Use the installed CPU wheel for this test.
    environment = {**os.environ, "PYTHONPATH": BASEDIR}
    subprocess.run([sys.executable, "-m", "openpilot.starpilot.ui.tests.test_render_target"],
                   cwd=BASEDIR, env=environment, check=True, timeout=30)
  else:
    raise SkipTest("software renderer unavailable")


def check_software_readback():
  assert getattr(getattr(rl, "cpu", None), "software", False)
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


def test_transparent_render_keeps_each_pixels_coverage():
  owns_window = not rl.is_window_ready()
  if owns_window:
    rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
    rl.init_window(64, 48, "Raylib transparent readback")
  target = rl.load_render_texture(16, 4)

  def draw():
    rl.draw_rectangle(0, 0, 4, 4, rl.Color(255, 255, 255, 255))   # opaque
    rl.draw_rectangle(4, 0, 4, 4, rl.Color(16, 25, 31, 128))      # one 50% layer
    rl.draw_rectangle(8, 0, 4, 4, rl.Color(255, 0, 0, 128))       # two stacked 50% layers cover 75%
    rl.draw_rectangle(8, 0, 4, 4, rl.Color(255, 0, 0, 128))
  try:
    image = load_transparent_render(target, draw)
    try:
      rows = np.frombuffer(image.to_bytes(16 * 4 * 4), np.uint8).reshape(4, 16, 4)
      # The software renderer's blending rounds; a GPU stores coverage exactly.
      assert [int(rows[2, x, 3]) for x in (1, 5, 9, 13)] == pytest.approx([255, 128, 191, 0], abs=2)
      assert tuple(rows[2, 1, :3]) == (255, 255, 255)
      assert rows[2, 9, 0] >= rows[2, 9, 3] - 2, "color stays premultiplied by the coverage"
    finally:
      rl.unload_image(image)
  finally:
    rl.unload_render_texture(target)
    if owns_window:
      rl.close_window()


def test_coverage_is_measured_wherever_either_pass_drew():
  over_black, over_white = np.zeros((6, 8, 4), np.uint8), np.full((6, 8, 4), 255, np.uint8)
  _measure_coverage(over_black, over_white)
  assert not over_black.any(), "nothing drawn stays transparent"
  over_black[1, 2] = (255, 255, 255, 255)  # opaque white leaves the white pass untouched
  over_white[4, 6] = (247, 247, 247, 247)  # faint black rounds to nothing over transparent
  _measure_coverage(over_black, over_white)
  assert tuple(over_black[1, 2]) == (255, 255, 255, 255)
  assert tuple(over_black[4, 6]) == (0, 0, 0, 8)
  assert np.count_nonzero(over_black[:, :, 3]) == 2


if __name__ == "__main__":
  check_software_readback()
