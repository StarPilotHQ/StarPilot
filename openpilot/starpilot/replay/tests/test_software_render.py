import subprocess
import sys
from unittest import SkipTest

# Its own process: the context replaces Raylib's clock and renders without a window.
SCRIPT = """
import sys
import numpy as np
from openpilot.starpilot.ui.raylib import rl
if not getattr(getattr(rl, 'cpu', None), 'software', False):
  sys.exit(77)
from openpilot.starpilot.ui.camera_color import camera_color_curve
from openpilot.starpilot.replay.software_render import SoftwareContext, SoftwareReadback

context, readback = SoftwareContext(80, 40), SoftwareReadback(80, 40)
target = rl.load_render_texture(80, 40)
camera = np.full(32 * 16 * 3 // 2, 128, np.uint8)
camera[:32 * 16] = 235
curve = camera_color_curve(None)[0]
for _ in range(2):
  context.begin_frame(1.0)
  rl.begin_texture_mode(target)
  rl.clear_background(rl.BLACK)
  rl.rl_push_matrix()
  rl.rl_scalef(0.5, 0.5, 1)
  rl.draw_rectangle(0, 0, 40, 20, rl.RED)
  rl.draw_rectangle(120, 60, 40, 20, rl.Color(0, 0, 255, 128))
  rl.cpu.target_raylib()
  rl.cpu.polygon(np.array([[120, 0], [160, 0], [160, 20], [120, 20]], np.float32), np.array([0xff00ff00], np.uint32))
  rl.cpu.nv12(camera, 32 * 16, 32, 32, 16, rl.Rectangle(0, 60, 40, 20), False, curve, 256, True)
  rl.rl_pop_matrix()
  rl.end_texture_mode()
  readback.start(target)
  assert readback.pending
  frame = np.frombuffer(readback.finish(), np.uint8).reshape(40, 80, 4)
  assert (frame[..., 3] == 255).all()
  assert frame[2, 2, :3].tolist() == [230, 41, 55]
  assert frame[2, 70, 0] == 0 and frame[2, 70, 1] == 255
  assert frame[37, 70, 0] == 0 and 120 < frame[37, 70, 2] < 136
  assert (frame[35, 10, :3] > 200).all()
  assert not frame[20, 40, :3].any() and not frame[2, 30, :3].any() and not frame[25, 10, :3].any()
  readback.release()
rl.unload_render_texture(target)
context.close()
"""


def test_frames_are_top_down_rgba_at_the_drawn_scale():
  result = subprocess.run([sys.executable, '-c', SCRIPT], capture_output=True, text=True, timeout=60)
  if result.returncode == 77:
    raise SkipTest('Raylib has no CPU renderer here')
  assert result.returncode == 0, result.stderr
