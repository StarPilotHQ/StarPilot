"""The car view on Raylib's software renderer: no EGL, and the frame placed as the GPU passes place it."""

import subprocess
import sys
import textwrap

import numpy as np
import pytest

from openpilot.starpilot.system.starport import software_readback
from openpilot.starpilot.system.starport.software_readback import MARGIN_COLOR, SoftwareReadback, content_origin


@pytest.mark.parametrize("margins,placement,origin", [
  ((0, 0), (None, None), (0, 0)),
  ((4, 2), (None, None), (2, 1)),
  ((3, 5), (None, None), (1, 3)),  # the odd extra row goes above the content, as in Nv12Converter
  ((0, 231), (0, 0), (0, 0)),
  ((0, 231), (0, 231), (0, 231)),
])
def test_content_starts_where_the_gpu_passes_put_it(margins, placement, origin):
  assert content_origin(*margins, *placement) == origin


SCRIPT = textwrap.dedent("""
  import ctypes, sys
  load = ctypes.CDLL
  def guarded(name, *args, **kwargs):
    if any(gpu in str(name) for gpu in ("libEGL", "libGLESv2", "libgbm")):
      raise AssertionError(f"software rendering opened {name}")
    return load(name, *args, **kwargs)
  ctypes.CDLL = guarded
  import numpy as np
  from openpilot.starpilot.ui.render_target import software_renderer
  if not software_renderer():
    print("skip"); sys.exit(0)
  from openpilot.starpilot.system.starport.headless_egl import HeadlessContext
  from openpilot.starpilot.system.starport import software_readback
  from openpilot.starpilot.ui.raylib import rl
  if sys.argv[1] == "numpy":
    software_readback.cv2 = None
  direct = sys.argv[1] == "direct"
  context = HeadlessContext(40, 24) if direct else HeadlessContext(48, 32)
  assert not rl.is_window_ready(), "never a window: on the comma it would take the screen"
  content = rl.load_render_texture(40, 24)
  readback = software_readback.SoftwareReadback(48, 32, 40, 24, *software_readback.content_origin(8, 8, None, None))
  assert (readback._screen is not None) == direct
  rl.begin_texture_mode(content)
  readback.target()
  rl.clear_background(rl.Color(10, 20, 30, 255))
  rl.draw_rectangle(0, 0, 8, 4, rl.Color(255, 0, 0, 255))
  rl.draw_line(0, 23, 39, 23, rl.Color(0, 255, 0, 255))
  rl.end_texture_mode()
  readback.start([(content.id, 40, 24, 0)])
  open(sys.argv[2], "wb").write(bytes(readback.finish()))
  readback.close()
  rl.unload_render_texture(content)
  context.close()
""")


@pytest.mark.parametrize("converter", ["opencv", "numpy", "direct"])
def test_frame_is_rgba_top_down_inside_its_margins_without_egl(converter, tmp_path):
  if converter != "numpy" and software_readback.cv2 is None:
    pytest.skip("OpenCV unavailable")  # ty: ignore[invalid-argument-type, too-many-positional-arguments]
  # Its own process: the window-less renderer must not share Raylib's state with other tests.
  # Raylib logs to stdout, so the frame goes to a file.
  output = tmp_path / "frame.rgba"
  result = subprocess.run([sys.executable, "-c", SCRIPT, converter, str(output)], capture_output=True, text=True, check=True)
  if not output.exists() and "skip" in result.stdout.splitlines():
    pytest.skip("software renderer unavailable")  # ty: ignore[invalid-argument-type, too-many-positional-arguments]
  frame = np.frombuffer(output.read_bytes(), np.uint8).reshape(32, 48, 4)
  assert tuple(frame[0, 0]) == MARGIN_COLOR and tuple(frame[31, 47]) == MARGIN_COLOR
  assert tuple(frame[4, 4, :3]) == (255, 0, 0), "the content's top-left, at its origin"
  assert tuple(frame[4 + 10, 4 + 20, :3]) == (10, 20, 30)
  assert tuple(frame[4 + 23, 4 + 20, :3]) == (0, 255, 0), "its bottom row; 1-pixel lines draw without a default texture"
  assert tuple(frame[3, 4]) == MARGIN_COLOR and tuple(frame[28, 4]) == MARGIN_COLOR


def test_readback_is_synchronous_and_checks_the_target_size():
  readback = SoftwareReadback(8, 4, 8, 4, 0, 0)
  assert not readback.asynchronous and not readback.ready()
  with pytest.raises(ValueError, match="visible area"):
    readback.start([(1, 4, 4, 0)])
  with pytest.raises(ValueError, match="outside the frame"):
    SoftwareReadback(8, 4, 8, 4, 1, 0)


def test_target_leaves_the_content_target_bound_without_a_readable_screen(monkeypatch):
  readback = SoftwareReadback(8, 4, 8, 4, 0, 0)
  readback._screen = None
  bound = []
  monkeypatch.setattr("openpilot.starpilot.ui.render_target.bind_software_framebuffer", bound.append)
  readback.target()
  assert bound == []
