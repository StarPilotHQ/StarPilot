"""The comma's screen with help from the display engine: the road camera on a plane under the UI, and what's in use.

The patched Raylib in screen/ does the display's side; see its README. The camera is off its plane in any frame that
doesn't draw it here, so settings, the driver camera and offroad screens need nothing."""

import ctypes as C
import errno
import time

import numpy as np

from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.ui.native.renderer import active_screen_layers
from openpilot.starpilot.ui.raylib import native, rl
from openpilot.starpilot.ui.render_target import active_software_framebuffer, modelview_transform
from openpilot.starpilot.ui.video_plane import REFIT_S, Rect, VideoPlacement, csc_blob, even_source, fit_csc, frame_samples, video_placement


class _CameraFrame(C.Structure):  # CommaCameraFrame in screen/raylib.patch
  _fields_ = [("fd", C.c_int), ("size", C.c_uint32), ("width", C.c_int32), ("height", C.c_int32), ("stride", C.c_int32),
              ("uv_offset", C.c_int32), ("frame", C.c_uint64), ("source", C.c_int32 * 4), ("target", C.c_int32 * 4),
              ("mirrored", C.c_int32), ("csc", C.c_uint8 * 144)]


class ScreenLayers:
  def __init__(self, library, clock=time.monotonic):
    self.library, self.clock = library, clock
    self.camera = "camera" in active_screen_layers()
    self._state = (C.c_int * 10)()
    self._pictures = 0
    self._frame: object | None = None  # the last one shown; a new picture is a new object
    self._conversions: dict[tuple, tuple] = {}
    library.CommaDrawCamera.argtypes = [C.POINTER(_CameraFrame)]
    library.CommaDrawCamera.restype = C.c_int
    library.CommaDisplayState.argtypes = [C.c_int * 10]
    library.CommaDisplayState.restype = None

  def _read(self) -> list[int]:
    self.library.CommaDisplayState(self._state)
    return list(self._state)

  def state(self) -> dict:
    """For the screen speed log."""
    panel_width, panel_height, width, height, shown, error = self._read()[:6]
    state: dict = {"panel": [panel_width, panel_height], "drawn": [width, height], "camera_layer": bool(shown)}
    if error:
      state["camera_layer_error"] = errno.errorcode.get(-error, str(error))
    return state

  def _conversion(self, frame, curve: np.ndarray, saturation: int, adapt: bool) -> C.Array:
    """The plane's colors for a camera look, refit to the scene now and then when adapt."""
    key, now = (id(curve), saturation, adapt), self.clock()
    cached = self._conversions.get(key)
    if cached is None or (adapt and now - cached[0] >= REFIT_S):
      samples = frame_samples(frame.data, frame.stride, frame.uv_offset, frame.width, frame.height) if adapt else None
      if len(self._conversions) > 8:
        self._conversions.clear()
      cached = self._conversions[key] = now, csc_blob(*fit_csc(curve, saturation, samples)), curve  # curve keeps its id
    return cached[1]

  def draw_camera(self, frame, src, dst, curve: np.ndarray, saturation: int, adapt: bool) -> bool:
    """Show a frame Raylib would draw from src into dst on the plane instead. False leaves it to the CPU."""
    if not self.camera or getattr(frame, "fd", -1) < 0 or active_software_framebuffer() != 0:
      return False
    scale_x, scale_y, offset_x, offset_y = modelview_transform()
    if scale_x <= 0 or abs(scale_x - scale_y) > 1e-4:
      return False
    panel_width, panel_height, width, height, _, _, *scissor = self._read()
    placement = video_placement(frame.width, frame.height, Rect(src.x, src.y, src.width, src.height), Rect(dst.x, dst.y, dst.width, dst.height),
                                None, scale_x, offset_x, offset_y, width, height, Rect(*scissor))
    if placement is None:
      return True
    hole = placement.pixels
    grow_x, grow_y = panel_width / width, panel_height / height
    on_panel = Rect(hole.x * grow_x, hole.y * grow_y, hole.width * grow_x, hole.height * grow_y)
    source, target = even_source(VideoPlacement(placement.source, on_panel, placement.mirror), frame.width, frame.height, panel_width, panel_height)
    if min(source.width, source.height, target.width, target.height) < 2:
      return False

    if frame is not self._frame:
      self._pictures, self._frame = self._pictures + 1, frame
    request = _CameraFrame(frame.fd, len(frame.data), frame.width, frame.height, frame.stride, frame.uv_offset, self._pictures,
                           (C.c_int32 * 4)(*map(int, (source.x, source.y, source.width, source.height))),
                           (C.c_int32 * 4)(*map(int, (target.x, target.y, target.width, target.height))), placement.mirror)
    C.memmove(request.csc, self._conversion(frame, curve, saturation, adapt), C.sizeof(request.csc))
    error = self.library.CommaDrawCamera(C.byref(request))
    if error:
      self._frame = None
      if error != -errno.EAGAIN:
        self.camera = False
        cloudlog.error(f"screen camera layer off: {errno.errorcode.get(-error, error)}")
      return False
    # The UI is transparent where the camera shows. What was drawn before the camera is under it, as on the CPU.
    x, y, w, h = (int(v) for v in (hole.x, hole.y, hole.width, hole.height))
    rl.cpu.screen()[height - y - h:height - y, x:x + w] = 0
    return True


def install() -> ScreenLayers | None:
  """Put the road camera on its plane when that was asked for. None without the patched Raylib."""
  if not active_screen_layers():
    return None
  layers = ScreenLayers(C.CDLL(native.__file__))
  if layers.camera:
    from openpilot.selfdrive.ui.onroad import cameraview
    cameraview.VIDEO_SINK = layers.draw_camera
  return layers
