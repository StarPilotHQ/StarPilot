import os
import subprocess
import sys
from contextlib import contextmanager
from unittest import SkipTest

import numpy as np

from openpilot.common.basedir import BASEDIR
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.render_target import load_render_target


@contextmanager
def software_context():
  """Software Raylib on macOS needs a shapes texture, but no native window."""
  if rl.is_window_ready():
    yield rl
    return
  if sys.platform != "darwin":
    rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
    rl.init_window(64, 48, "Raylib framebuffer readback")
    try:
      yield rl
    finally:
      rl.close_window()
    return

  rl.rlgl_init(64, 64)
  rl.rl_set_framebuffer_width(64)
  rl.rl_set_framebuffer_height(64)
  white = rl.gen_image_color(4, 4, rl.WHITE)
  texture = rl.load_texture_from_image(white)
  rl.unload_image(white)
  try:
    rl.set_shapes_texture(texture, rl.Rectangle(1, 1, 2, 2))
    yield rl
  finally:
    rl.unload_texture(texture)
    rl.rlgl_close()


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
  with software_context():
    _check_targets()


def _check_targets():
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


if __name__ == "__main__":
  check_software_readback()
