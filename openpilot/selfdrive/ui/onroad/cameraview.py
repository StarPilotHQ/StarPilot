import platform
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from openpilot.starpilot.ui.raylib import rl

from openpilot.cereal.visionipc import VisionStreamType
from msgq.visionipc import VisionIpcClient, VisionBuf
from openpilot.common.swaglog import cloudlog
from openpilot.common.hardware import COMMA_HARDWARE
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.egl import init_egl, create_egl_image, destroy_egl_image, bind_egl_image_to_texture, EGLImage
from openpilot.system.ui.widgets import Widget
from openpilot.selfdrive.ui.ui_state import device, ui_state
from openpilot.starpilot.ui.camera_color import ROAD_COLOR_SHADER, camera_color_curve, road_color_strength

CONNECTION_RETRY_INTERVAL = 0.2  # seconds between connection attempts
ROAD_STREAMS = (VisionStreamType.VISION_STREAM_NARROW_ROAD, VisionStreamType.VISION_STREAM_WIDE_ROAD)

VERSION = """
#version 300 es
precision mediump float;
"""
if platform.system() == "Darwin":
  VERSION = """
    #version 330 core
  """


VERTEX_SHADER = VERSION + """
in vec3 vertexPosition;
in vec2 vertexTexCoord;
in vec3 vertexNormal;
in vec4 vertexColor;
uniform mat4 mvp;
out vec2 fragTexCoord;
out vec4 fragColor;
void main() {
  fragTexCoord = vertexTexCoord;
  fragColor = vertexColor;
  gl_Position = mvp * vec4(vertexPosition, 1.0);
}
"""

FRAME_FRAGMENT_SHADER = """
  #version 300 es
  #extension GL_OES_EGL_image_external_essl3 : enable
  precision mediump float;
  in vec2 fragTexCoord;
  uniform samplerExternalOES texture0;
  out vec4 fragColor;
  uniform float color_strength;
  uniform int road_camera;
  """ + ROAD_COLOR_SHADER + """
  void main() {
    vec4 color = texture(texture0, fragTexCoord);
    if (road_camera == 1) {
      color.rgb = road_color(color.rgb, color_strength);
    } else {
      color.rgb = pow(color.rgb, vec3(1.0/1.28));
    }
    fragColor = vec4(color.rgb, color.a);
  }
  """

TEXTURE_FRAGMENT_SHADER = VERSION + """
  in vec2 fragTexCoord;
  uniform sampler2D texture0;
  uniform sampler2D texture1;
  out vec4 fragColor;
  uniform float color_strength;
  uniform int road_camera;
  """ + ROAD_COLOR_SHADER + """
  void main() {
    float y = texture(texture0, fragTexCoord).r;
    vec2 uv = texture(texture1, fragTexCoord).ra - 0.5;
    vec3 rgb = vec3(y + 1.402*uv.y, y - 0.344*uv.x - 0.714*uv.y, y + 1.772*uv.x);
    if (road_camera == 1) {
      rgb = road_color(rgb, color_strength);
    }
    fragColor = vec4(rgb, 1.0);
  }
  """


FAST_NV12: bool = False
MIN_ZOOM: float = 0.0
VIDEO_SINK: Callable[..., bool] | None = None
_nv12_worker: ThreadPoolExecutor | None = None


def draw_nv12_software(data, uv_offset: int, stride: int, width: int, height: int, dst: rl.Rectangle, flip_x: bool,
                       curve, saturation: int, new_frame: bool) -> None:
  """Convert new StarPort frames in parallel when enabled."""
  global _nv12_worker
  if not FAST_NV12 or not new_frame or height < 8:
    rl.cpu.nv12(data, uv_offset, stride, width, height, dst, flip_x, curve, saturation, new_frame)
    return
  half = height // 4 * 2
  if _nv12_worker is None:
    _nv12_worker = ThreadPoolExecutor(1, thread_name_prefix="nv12")

  def rows(first: int, last: int) -> None:
    start = first * stride
    part = rl.Rectangle(dst.x, dst.y + dst.height * first / height, dst.width, dst.height * (last - first) / height)
    rl.cpu.nv12(data[start:], uv_offset + first // 2 * stride - start, stride, width, last - first, part, flip_x, curve,
                saturation, True)

  top = _nv12_worker.submit(rows, 0, half)
  try:
    rows(half, height)
  finally:
    top.result()


class CameraView(Widget):
  VERTEX_SHADER = VERTEX_SHADER
  FRAGMENT_SHADER = FRAME_FRAGMENT_SHADER
  TEXTURE_FRAGMENT_SHADER = TEXTURE_FRAGMENT_SHADER

  def __init__(self, name: str, stream_type: VisionStreamType):
    super().__init__()
    self._name = name
    self._init_clients(name, stream_type)
    self._stream_type: VisionStreamType = stream_type
    self.available_streams: set[VisionStreamType] | list[VisionStreamType] = set()

    # Target stream for switching
    self._target_client: VisionIpcClient | None = None
    self._target_stream_type: VisionStreamType | None = None
    self._switching: bool = False

    self._texture_needs_update = True
    self.last_connection_attempt: float = 0.0
    self._software_renderer = bool(getattr(getattr(rl, "cpu", None), "software", False))
    self._use_egl = not self._software_renderer and COMMA_HARDWARE and init_egl()
    self.shader = None
    if not self._software_renderer:
      fragment = self.FRAGMENT_SHADER if self._use_egl else self.TEXTURE_FRAGMENT_SHADER
      self.shader = rl.load_shader_from_memory(VERTEX_SHADER, fragment)
      self._texture1_loc = -1 if self._use_egl else rl.get_shader_location(self.shader, "texture1")
      self._init_color_uniforms(stream_type)

    self.frame: VisionBuf | None = None
    self.texture_y: rl.Texture | None = None
    self.texture_uv: rl.Texture | None = None

    # EGL resources
    self.egl_images: dict[int, EGLImage] = {}
    self.egl_texture: rl.Texture | None = None

    self._placeholder_color: rl.Color | None = None

    # Initialize EGL for zero-copy rendering on COMMA_HARDWARE
    if self._use_egl:
      # Create a 1x1 pixel placeholder texture for EGL image binding
      temp_image = rl.gen_image_color(1, 1, rl.BLACK)
      self.egl_texture = rl.load_texture_from_image(temp_image)
      rl.unload_image(temp_image)

    ui_state.add_offroad_transition_callback(self._offroad_transition)

  def _init_clients(self, name: str, stream_type: VisionStreamType):
    # Reuse subscribers: destroying a VisionIpcClient doesn't reclaim its msgq reader slot.
    self._clients = {stream: VisionIpcClient(name, stream, conflate=True) for stream in VisionStreamType}
    self.client = self._clients[stream_type]

  def _init_color_uniforms(self, stream_type: VisionStreamType):
    assert self.shader is not None
    self._color_strength_loc = rl.get_shader_location(self.shader, "color_strength")
    self._color_strength_val = np.zeros(1, dtype=np.float32)
    self._road_camera_loc = rl.get_shader_location(self.shader, "road_camera")
    self._road_camera_val = np.array([int(stream_type in ROAD_STREAMS)], dtype=np.int32)

  def _offroad_transition(self):
    # Discard queued frames from the previous drive without recreating subscribers.
    if ui_state.is_onroad() and self.frame is not None:
      self.frame = None
      for client in self._clients.values():
        client.recv(timeout_ms=0)
      self._target_client = None
      self._target_stream_type = None
      self._switching = False

  def _set_placeholder_color(self, color: rl.Color):
    """Set a placeholder color to be drawn when no frame is available."""
    self._placeholder_color = color

  def switch_stream(self, stream_type: VisionStreamType) -> None:
    if self._stream_type == stream_type:
      return

    if self._switching and self._target_stream_type == stream_type:
      return

    cloudlog.debug(f'Preparing switch from {self._stream_type} to {stream_type}')

    self._target_stream_type = stream_type
    self._target_client = self._clients[stream_type]
    self._switching = True

  @property
  def stream_type(self) -> VisionStreamType:
    return self._stream_type

  def close(self) -> None:
    if self._offroad_transition in ui_state._offroad_transition_callbacks:
      ui_state._offroad_transition_callbacks.remove(self._offroad_transition)
    self._clear_textures()

    # Clean up EGL texture
    if COMMA_HARDWARE and self.egl_texture:
      rl.unload_texture(self.egl_texture)
      self.egl_texture = None

    # Clean up shader
    if self.shader and self.shader.id:
      rl.unload_shader(self.shader)
      self.shader.id = 0

    self.frame = None
    self.available_streams.clear()
    self.client = None
    self._target_client = None
    self._clients.clear()

  def __del__(self):
    self.close()

  def _calc_frame_matrix(self, rect: rl.Rectangle) -> np.ndarray:
    if not self.frame:
      return np.eye(3)

    # Calculate aspect ratios
    widget_aspect_ratio = rect.width / rect.height
    frame_aspect_ratio = self.frame.width / self.frame.height

    # Calculate scaling factors to maintain aspect ratio
    zx = min(frame_aspect_ratio / widget_aspect_ratio, 1.0)
    zy = min(widget_aspect_ratio / frame_aspect_ratio, 1.0)

    return np.array([
      [zx, 0.0, 0.0],
      [0.0, zy, 0.0],
      [0.0, 0.0, 1.0]
    ])

  def _poll_camera(self) -> bool:
    if self._switching:
      self._handle_switch()

    if not self._ensure_connection():
      return False
    client = self.client
    if client is None:
      return False

    buffer = client.recv(timeout_ms=0)
    if buffer:
      self._texture_needs_update = True
      self.frame = buffer
    elif not client.is_connected():
      self.frame = None

    return self.frame is not None

  def _render(self, rect: rl.Rectangle, *, poll_camera: bool = True):
    if (poll_camera and not self._poll_camera()) or self.frame is None:
      self._draw_placeholder(rect)
      return

    transform = self._calc_frame_matrix(rect)
    src_rect = rl.Rectangle(0, 0, float(self.frame.width), float(self.frame.height))
    # Flip cabin camera horizontally
    if self._stream_type == VisionStreamType.VISION_STREAM_CABIN:
      src_rect.width = -src_rect.width

    # Calculate scale
    scale_x = rect.width * transform[0, 0]  # zx
    scale_y = rect.height * transform[1, 1]  # zy

    # Calculate base position (centered)
    x_offset = rect.x + (rect.width - scale_x) / 2
    y_offset = rect.y + (rect.height - scale_y) / 2

    x_offset += transform[0, 2] * rect.width / 2
    y_offset += transform[1, 2] * rect.height / 2

    dst_rect = rl.Rectangle(x_offset, y_offset, scale_x, scale_y)

    self._render_frame(src_rect, dst_rect)

  def _render_frame(self, src_rect: rl.Rectangle, dst_rect: rl.Rectangle) -> None:
    if self._software_renderer:
      frame = self.frame
      if frame is None:
        return
      stride, height = frame.stride, frame.height
      if not 0 < frame.width <= stride or height <= 0 or stride % 2 or height % 2:
        return
      data = frame.data
      if frame.uv_offset < stride * height or len(data) < frame.uv_offset + stride * (height // 2):
        return
      curve, saturation = self._frame_color()
      if VIDEO_SINK is not None and self._stream_type in ROAD_STREAMS and \
          VIDEO_SINK(frame, src_rect, dst_rect, curve, round(saturation * 256), True):
        self._texture_needs_update = False
        return
      rl.cpu.target_raylib()
      draw_nv12_software(data, frame.uv_offset, stride, frame.width, height, dst_rect,
                         src_rect.width < 0, curve, round(saturation * 256), self._texture_needs_update)
      self._texture_needs_update = False
    elif self._use_egl:
      self._render_egl(src_rect, dst_rect)
    else:
      self._render_textures(src_rect, dst_rect)

  def _frame_color(self) -> tuple[np.ndarray, float]:
    if self._stream_type in ROAD_STREAMS:
      return camera_color_curve(road_color_strength(ui_state, retain_saturation=device.retain_camera_saturation))
    return camera_color_curve(None)

  def _draw_placeholder(self, rect: rl.Rectangle):
    if self._placeholder_color:
      rl.draw_rectangle_rec(rect, self._placeholder_color)

  def _render_egl(self, src_rect: rl.Rectangle, dst_rect: rl.Rectangle) -> None:
    """Render using EGL for direct buffer access"""
    if self.frame is None or self.egl_texture is None:
      return

    idx = self.frame.idx
    egl_image = self.egl_images.get(idx)

    # Create EGL image if needed
    if egl_image is None:
      egl_image = create_egl_image(self.frame.width, self.frame.height, self.frame.stride, self.frame.fd, self.frame.uv_offset)
      if egl_image:
        self.egl_images[idx] = egl_image
      else:
        return

    # Update texture dimensions to match current frame
    self.egl_texture.width = self.frame.width
    self.egl_texture.height = self.frame.height

    # Bind the EGL image to our texture
    bind_egl_image_to_texture(self.egl_texture.id, egl_image)

    # Render with shader
    assert self.shader is not None
    rl.begin_shader_mode(self.shader)
    self._update_texture_color_filtering()
    rl.draw_texture_pro(self.egl_texture, src_rect, dst_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)
    rl.end_shader_mode()

  def _render_textures(self, src_rect: rl.Rectangle, dst_rect: rl.Rectangle) -> None:
    """Render using texture copies"""
    if not self.texture_y or not self.texture_uv or self.frame is None:
      return

    # Update textures with new frame data
    if self._texture_needs_update:
      y_size = self.texture_y.width * self.texture_y.height
      uv_size = 2 * self.texture_uv.width * self.texture_uv.height
      uv_offset = self.frame.uv_offset
      data = self.frame.data
      if uv_offset < y_size or len(data) < uv_offset + uv_size:
        return
      y_data = data[:y_size]
      uv_data = data[uv_offset:uv_offset + uv_size]

      rl.update_texture(self.texture_y, y_data)
      rl.update_texture(self.texture_uv, uv_data)
      self._texture_needs_update = False

    # Render with shader
    assert self.shader is not None
    rl.begin_shader_mode(self.shader)
    self._update_texture_color_filtering()
    rl.set_shader_value_texture(self.shader, self._texture1_loc, self.texture_uv)
    rl.draw_texture_pro(self.texture_y, src_rect, dst_rect, rl.Vector2(0, 0), 0.0, rl.WHITE)
    rl.end_shader_mode()

  def _update_texture_color_filtering(self):
    assert self.shader is not None
    retain_saturation = self._stream_type in ROAD_STREAMS and device.retain_camera_saturation
    self._color_strength_val[0] = road_color_strength(ui_state, retain_saturation=retain_saturation)
    self._road_camera_val[0] = int(self._stream_type in ROAD_STREAMS)
    rl.set_shader_value(self.shader, self._color_strength_loc, self._color_strength_val, rl.ShaderUniformDataType.SHADER_UNIFORM_FLOAT)
    rl.set_shader_value(self.shader, self._road_camera_loc, self._road_camera_val, rl.ShaderUniformDataType.SHADER_UNIFORM_INT)

  def _ensure_connection(self) -> bool:
    client = self.client
    if client is None:
      return False
    if not client.is_connected():
      self.frame = None
      self.available_streams.clear()

      # Retry scheduling must advance while recorded presentation is paused.
      current_time = time.monotonic()
      if current_time - self.last_connection_attempt < CONNECTION_RETRY_INTERVAL:
        return False
      self.last_connection_attempt = current_time

      if not client.connect(False) or not client.num_buffers:
        return False

      cloudlog.debug(f"Connected to {self._name} stream: {self._stream_type}, buffers: {client.num_buffers}")
      self._initialize_textures()
      self.available_streams = {VisionStreamType(s) for s in client.available_streams(self._name, block=False)}

    return True

  def _handle_switch(self) -> None:
    """Check if target stream is ready and switch immediately."""
    if not self._target_client or not self._switching:
      return

    # Try to connect target if needed
    if not self._target_client.is_connected():
      if not self._target_client.connect(False) or not self._target_client.num_buffers:
        return

      cloudlog.debug(f"Target stream connected: {self._target_stream_type}")

    # Check if target has frames ready
    target_frame = self._target_client.recv(timeout_ms=0)
    if target_frame:
      self.frame = target_frame  # Update current frame to target frame
      self._complete_switch()

  def _complete_switch(self) -> None:
    """Instantly switch to target stream."""
    cloudlog.debug(f"Switching to {self._target_stream_type}")
    # Switch to target
    assert self._target_client is not None and self._target_stream_type is not None
    self.client = self._target_client
    self._stream_type = self._target_stream_type
    self._texture_needs_update = True

    # Reset state
    self._target_client = None
    self._target_stream_type = None
    self._switching = False

    # Initialize textures for new stream
    self._initialize_textures()

  def _initialize_textures(self):
    self._clear_textures()
    client = self.client
    if not self._software_renderer and not self._use_egl and client is not None:
      width, stride, height = client.width, client.stride, client.height
      if width is None or stride is None or height is None or not 0 < width <= stride or height <= 0 or stride % 2 or height % 2:
        return
      self.texture_y = rl.load_texture_from_image(rl.Image(None, stride, height, 1, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_GRAYSCALE))
      self.texture_uv = rl.load_texture_from_image(rl.Image(None, stride // 2, height // 2, 1, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_GRAY_ALPHA))

  def _clear_textures(self):
    if self.texture_y and self.texture_y.id:
      rl.unload_texture(self.texture_y)
      self.texture_y = None

    if self.texture_uv and self.texture_uv.id:
      rl.unload_texture(self.texture_uv)
      self.texture_uv = None

    # Clean up EGL resources
    for image in self.egl_images.values():
      destroy_egl_image(image)
    self.egl_images.clear()


if __name__ == "__main__":
  gui_app.init_window("camera view")
  road = CameraView("camerad", VisionStreamType.VISION_STREAM_NARROW_ROAD)
  for _ in gui_app.render():
    road.render(rl.Rectangle(0, 0, gui_app.width, gui_app.height))
