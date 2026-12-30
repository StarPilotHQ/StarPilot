"""Onroad PiP GPU owner: current cabin frame and independent side-camera placement."""

from __future__ import annotations
import numpy as np

from functools import lru_cache
import time
from typing import TYPE_CHECKING

from openpilot.starpilot.ui.raylib import rl

try:
  from openpilot.starpilot.ui.native._ribbon import sample_plane, shade_pip
except ImportError:
  sample_plane = shade_pip = None

try:
  from openpilot.starpilot.ui.native._ribbon import sample_camera
except ImportError:
  sample_camera = None

from openpilot.common.hardware import COMMA_HARDWARE
from openpilot.starpilot.ui.camera_availability import CameraAvailability
from openpilot.starpilot.ui.pip_shaders import COMPACT_CORNER_FRACTION, PIP_CURVED_FRAGMENT_SHADER, PIP_FRAGMENT_SHADER, PIP_VERTEX_SHADER
from openpilot.starpilot.ui.pip_sidecam import Mask, PiPStream, Rect, Signals, bubble_rect, selected_sides
from openpilot.system.ui.lib.egl import EGLImage, bind_egl_image_to_texture, create_egl_image, destroy_egl_image, init_egl

if TYPE_CHECKING:
  from openpilot.starpilot.replay.render import ReplayCameraStream


def _external_shader(fragment: str) -> str:
  """Retain the frozen mask/crop, sampling CameraView's AGNOS EGL RGB image."""
  first, rest = fragment.split("\n", 1)
  result = first + "\n#extension GL_OES_EGL_image_external_essl3 : enable\n" + rest
  result = result.replace("uniform sampler2D texture0;", "uniform samplerExternalOES texture0;")
  result = result.replace("uniform sampler2D texture1;", "")
  yuv = """float y = texture(texture0, uv).r;
  vec2 c = texture(texture1, uv).ra - 0.5;
  vec3 rgb = vec3(y + 1.402 * c.y, y - 0.344 * c.x - 0.714 * c.y, y + 1.772 * c.x);"""
  assert yuv in result
  return result.replace(yuv, "vec3 rgb = pow(texture(texture0, uv).rgb, vec3(1.0/1.28));")


# Gray-world white balance for the cabin camera's magenta cast.
WB_STRENGTH = 1.0
WB_GAIN_MIN, WB_GAIN_MAX = 0.6, 1.6
WB_SAMPLES = 16          # 16x16 grid of NV12 samples per crop
WB_INTERVAL = 0.25       # seconds between samples per side
WB_SMOOTHING = 0.35      # EMA weight of a new sample
NEUTRAL_GAIN = (1.0, 1.0, 1.0)
WB_SATURATION = 0.75
WB_PARAM = "CabinWhiteBalance"
WB_PARAM_INTERVAL = 1.0


def crop_white_balance(frame, crop) -> tuple[float, float, float] | None:
  """Pre-gamma RGB gains that neutralize the crop's average color, or None if unreadable."""
  try:
    width, height, stride, uv_offset = int(frame.width), int(frame.height), int(frame.stride), int(frame.uv_offset)
    raw = np.frombuffer(frame.data, dtype=np.uint8)
  except (AttributeError, TypeError, ValueError):
    return None
  if width <= 0 or height <= 0 or stride < width or uv_offset < stride * height or len(raw) < uv_offset + stride * (height // 2):
    return None
  steps = (np.arange(WB_SAMPLES) + 0.5) / WB_SAMPLES * crop.size
  xs = np.clip((crop.x + steps).astype(np.int64) // 2, 0, width // 2 - 1)
  ys = np.clip((crop.y + steps).astype(np.int64) // 2, 0, height // 2 - 1)
  luma = raw[(ys[:, None] * 2) * stride + xs[None, :] * 2].astype(np.float32).mean() / 255.0
  uv_index = uv_offset + ys[:, None] * stride + xs[None, :] * 2
  u = raw[uv_index].astype(np.float32).mean() / 255.0 - 0.5
  v = raw[uv_index + 1].astype(np.float32).mean() / 255.0 - 0.5
  if luma < 0.02:
    return None
  mean_rgb = np.array([luma + 1.402 * v, luma - 0.344 * u - 0.714 * v, luma + 1.772 * u])
  gains = luma / np.maximum(mean_rgb, 1e-3)
  gains = np.clip(1.0 + WB_STRENGTH * (gains - 1.0), WB_GAIN_MIN, WB_GAIN_MAX)
  return float(gains[0]), float(gains[1]), float(gains[2])


class _WhiteBalance:
  """Per-side smoothed gains, resampled a few times a second from the CPU-visible frame."""

  def __init__(self):
    self.gains: dict[str, np.ndarray] = {}
    self._sampled_at: dict[str, float] = {}

  def reset(self, side: str | None = None) -> None:
    if side is None:
      self.gains.clear()
      self._sampled_at.clear()
    else:
      self.gains.pop(side, None)
      self._sampled_at.pop(side, None)

  def update(self, side: str, frame, crop, now: float) -> tuple[float, float, float]:
    last = self._sampled_at.get(side)
    if last is None or now - last >= WB_INTERVAL or now < last:
      self._sampled_at[side] = now
      sample = crop_white_balance(frame, crop)
      if sample is not None:
        target = np.array(sample, dtype=np.float32)
        current = self.gains.get(side)
        self.gains[side] = target if current is None else current + WB_SMOOTHING * (target - current)
    gains = self.gains.get(side)
    return NEUTRAL_GAIN if gains is None else (float(gains[0]), float(gains[1]), float(gains[2]))


class _WhiteBalanceSwitch:
  """The saved Galaxy choice, re-read about once a second."""

  def __init__(self):
    self._enabled = True
    self._read_at: float | None = None
    self._params = None

  def enabled(self, now: float) -> bool:
    if self._read_at is None or now - self._read_at >= WB_PARAM_INTERVAL or now < self._read_at:
      self._read_at = now
      if self._params is None:
        from openpilot.common.params import Params
        self._params = Params()
      self._enabled = self._params.get_bool(WB_PARAM)
    return self._enabled



def _smoothstep(low, high, value):
  pos = np.clip((value - low) / (high - low), 0, 1)
  return pos * pos * (3 - 2 * pos)


@lru_cache(maxsize=12)
def _pip_grid(width, height, shape):
  u = (np.arange(width, dtype=np.float32)[None, :] + .5) / width
  v = (np.arange(height, dtype=np.float32)[:, None] + .5) / height
  x, y = 2 * u - 1, 2 * v - 1
  if shape == 'bubble':
    radius = np.hypot(x, y)
    aa = 2 / min(width, height)
    depth = np.sqrt(np.maximum(0, 1 - x*x - y*y))
    u, v = u + .016*x*(1-depth), v + .016*y*(1-depth)
    shade = 1 - .15 * _smoothstep(.22, .98, radius)
    highlight = (1 - _smoothstep(0, .22, (x+.28)**2 + (y+.34)**2)) * depth * .12
    rim = _smoothstep(.60, .99, radius)
    opacity = (1 - _smoothstep(1-aa, 1+aa, radius)) * (1 - .12*rim)
    return np.clip(u, .001, .999), np.clip(v, .001, .999), shade, highlight, .10*rim, opacity
  radius = COMPACT_CORNER_FRACTION * min(width, height)
  # Only the rounded corners need a Euclidean distance. Everywhere else the
  # signed distance is the larger of the two distances to a straight edge.
  dx = np.abs(np.arange(width, dtype=np.float32) + .5 - width/2) - width/2
  dy = np.abs(np.arange(height, dtype=np.float32) + .5 - height/2) - height/2
  corner = int(radius + .5)
  arc = np.hypot(dx[:corner] + radius, dy[:corner, None] + radius) - radius

  def edges(curve):
    pixels = np.minimum(curve(dx), curve(dy)[:, None])
    if corner:
      patch = curve(arc)
      pixels[:corner, :corner] = patch
      pixels[:corner, -corner:] = patch[:, ::-1]
      pixels[-corner:, :corner] = patch[::-1]
      pixels[-corner:, -corner:] = patch[::-1, ::-1]
    return pixels

  v = v + .035*(1-x*x)*(1-y*y)
  if width >= height:
    v = .5 + (v-.5)*height/width
  else:
    u = .5 + (u-.5)*width/height
  shade = edges(lambda d: 1 - .14 * _smoothstep(-radius, 0, d))
  rim = edges(lambda d: .06 * _smoothstep(radius*.55, radius, radius-d))
  return np.clip(u, .001, .999), np.clip(v, .001, .999), shade, np.float32(0), rim, edges(lambda d: 1 - _smoothstep(-1, 1, d))


def _sampling_taps(x, y, width, height):
  x = np.clip(x - .5, 0, width - 1)
  y = np.clip(y - .5, 0, height - 1)
  left, top = x.astype(np.int32), y.astype(np.int32)
  right, bottom = np.minimum(left + 1, width - 1), np.minimum(top + 1, height - 1)
  xf, yf = np.subtract(x, left, dtype=np.float32), np.subtract(y, top, dtype=np.float32)
  return left, top, right, bottom, xf, yf


@lru_cache(maxsize=4)
def _pip_sampling(width, height, shape, crop_x, crop_y, crop_size, invert, stride, frame_height):
  u, v, _, _, _, _ = _pip_grid(width, height, shape)
  x = crop_x + crop_size * (1-u if invert else u)
  y = crop_y + crop_size * v
  return (_sampling_taps(x, y, stride, frame_height),
          _sampling_taps(x/2, y/2, stride//2, frame_height//2))


def _sample_plane(plane, taps):
  if sample_plane is not None:
    return sample_plane(plane, *taps)
  left, top, right, bottom, xf, yf = taps
  return (plane[top, left]*(1-xf) + plane[top, right]*xf)*(1-yf) + (plane[bottom, left]*(1-xf) + plane[bottom, right]*xf)*yf


@lru_cache(maxsize=1)
def _pip_gamma():
  return np.linspace(0, 1, 16385, dtype=np.float32) ** (1 / 1.28)


def _curved_pip(frame, width, height, shape, crop_x, crop_y, crop_size, invert, gain, saturation, highlight=False):
  """The comma 4's rounded camera panel, sampled and shaded in native code when it is built."""
  stride, frame_height, uv_offset = frame.stride, frame.height, frame.uv_offset
  data = np.frombuffer(frame.data, dtype=np.uint8)
  if not 0 < frame.width <= stride or frame_height <= 0 or stride % 2 or frame_height % 2:
    return None
  if uv_offset < stride * frame_height or data.size < uv_offset + stride * (frame_height // 2):
    return None
  y_plane = data[:stride*frame_height].reshape(frame_height, stride)
  uv = data[uv_offset:uv_offset+stride*(frame_height//2)].reshape(frame_height//2, stride//2, 2)
  _, _, shade, glare, rim, opacity = _pip_grid(width, height, shape)
  glare = glare if highlight else np.float32(0)
  luma_taps, chroma_taps = _pip_sampling(width, height, shape, crop_x, crop_y, crop_size, invert, stride, frame_height)
  if shape == "curved" and sample_camera is not None:
    y_channel, = sample_camera(y_plane, *luma_taps, False)
    cb, cr = sample_camera(uv.reshape(frame_height//2, stride), *chroma_taps, True)
  else:
    y_channel = _sample_plane(y_plane, luma_taps)
    cb = _sample_plane(uv[:, :, 0], chroma_taps)
    cr = _sample_plane(uv[:, :, 1], chroma_taps)
  if shade_pip is not None:
    return shade_pip(y_channel, cb, cr, shade, np.broadcast_to(glare, shade.shape), rim, opacity, _pip_gamma(), gain, saturation)
  y_channel = y_channel / 255
  cb = cb / 255 - .5
  cr = cr / 255 - .5
  rgb = np.stack((y_channel + 1.402*cr, y_channel - .344*cb - .714*cr, y_channel + 1.772*cb), axis=-1)
  rgb = np.clip(rgb, 0, 1) ** (1 / 1.28)
  preserve = _smoothstep(.95, 1, rgb.max(axis=-1))[:, :, None]
  rgb *= (1 - preserve) * (np.asarray(gain, dtype=np.float32) ** (1/1.28)) + preserve
  gray = .299*rgb[:, :, 0] + .587*rgb[:, :, 1] + .114*rgb[:, :, 2]
  rgb = rgb*saturation + gray[:, :, None]*(1-saturation)
  rgb = rgb*shade[:, :, None] + np.asarray(glare)[..., None]
  rgb = rgb*(1-rim[:, :, None]) + np.array([.48,.70,1.], np.float32)*rim[:, :, None]
  out = np.empty((height, width, 4), dtype=np.uint8)
  out[:, :, :3] = np.rint(255*np.clip(rgb, 0, 1)*opacity[:, :, None])
  out[:, :, 3] = np.rint(255*opacity)
  return out


RIM_COLOR = (.48, .70, 1.)
_GAMMA = ((np.arange(256, dtype=np.float32) / 255) ** (1 / 1.28)).astype(np.float32)
_PRESERVE = _smoothstep(.95, 1, _GAMMA).astype(np.float32)        # by the brightest channel, before the gain
_PRESERVE_FROM = int(np.flatnonzero(_PRESERVE > 0)[0])


@lru_cache(maxsize=12)
def _pip_look(width, height, shape, highlight=False):
  """Per pixel, for the software bubble: rgb * scale + offset (shade, glass highlight and rim at once), then 255 * opacity."""
  _, _, shade, glare, rim, opacity = _pip_grid(width, height, shape)
  glare = glare if highlight else np.float32(0)
  shade = np.broadcast_to(np.asarray(shade, np.float32) * (1 - rim), (height, width))
  offset = np.asarray(glare, np.float32)[..., None] * (1 - rim[..., None]) + np.array(RIM_COLOR, np.float32) * rim[..., None]
  scale3 = np.ascontiguousarray(np.repeat(shade[..., None], 3, 2), np.float32)
  offset = np.ascontiguousarray(np.broadcast_to(offset, (height, width, 3)), np.float32)
  opacity3 = np.ascontiguousarray(np.repeat((255 * opacity)[..., None], 3, 2), np.float32)
  return scale3, offset, opacity3, np.rint(255 * opacity).astype(np.uint8)


@lru_cache(maxsize=8)
def _pip_maps(width, height, shape, crop_x, crop_y, crop_size, invert):
  """OpenCV remap tables (luma, then chroma) for this crop: bilinear taps at pixel centers, as the shader samples."""
  import cv2
  u, v, *_ = _pip_grid(width, height, shape)
  x = np.broadcast_to(crop_x + crop_size * (1 - u if invert else u), (height, width)).astype(np.float32)
  y = np.broadcast_to(crop_y + crop_size * v, (height, width)).astype(np.float32)
  luma = cv2.convertMaps(x - .5, y - .5, cv2.CV_16SC2)
  chroma = cv2.convertMaps(x / 2 - .5, y / 2 - .5, cv2.CV_16SC2)
  return luma, chroma


def _software_pip(frame, width, height, shape, crop_x, crop_y, crop_size, invert, gain, saturation, highlight=False):
  """The bubble's premultiplied RGBA from an NV12 camera frame: the PiP shader's look, with OpenCV doing the per-pixel work."""
  if shape == "curved":
    return _curved_pip(frame, width, height, shape, crop_x, crop_y, crop_size, invert, gain, saturation, highlight)
  import cv2
  stride, frame_height, uv_offset = frame.stride, frame.height, frame.uv_offset
  data = np.frombuffer(frame.data, dtype=np.uint8)
  if not 0 < frame.width <= stride or frame_height <= 0 or stride % 2 or frame_height % 2:
    return None
  if uv_offset < stride * frame_height or data.size < uv_offset + stride * (frame_height // 2):
    return None
  y_plane = data[:stride*frame_height].reshape(frame_height, stride)
  uv = data[uv_offset:uv_offset+stride*(frame_height//2)].reshape(frame_height//2, stride//2, 2)
  (luma_map, luma_fraction), (chroma_map, chroma_fraction) = _pip_maps(width, height, shape, float(crop_x), float(crop_y),
                                                                       float(crop_size), bool(invert))
  luma = cv2.remap(y_plane, luma_map, luma_fraction, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
  chroma = cv2.remap(uv, chroma_map, chroma_fraction, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
  # Full-range BT.601 (OpenCV's YCrCb is the same matrix), then the shader's 1/1.28 gamma as a table to floats in 0..1.
  cb, cr = cv2.split(chroma)
  rgb8 = cv2.cvtColor(cv2.merge((luma, cr, cb)), cv2.COLOR_YCrCb2RGB)
  rgb = cv2.LUT(rgb8, _GAMMA)
  gains = np.asarray(gain, dtype=np.float32) ** (1/1.28)
  if not np.allclose(gains, 1):
    # Near-white pixels keep their color: per channel, rgb * (gain + preserve * (1 - gain)).
    r, g, b = cv2.split(rgb8)
    brightest = cv2.max(cv2.max(r, g), b)
    if int(brightest.max()) >= _PRESERVE_FROM:
      preserve = cv2.LUT(brightest, _PRESERVE)
      rgb = cv2.multiply(rgb, cv2.merge([preserve * (1 - gain) + gain for gain in gains.tolist()]))
    else:
      rgb = cv2.multiply(rgb, (*gains.tolist(), 0.))  # ty: ignore[no-matching-overload]  # OpenCV takes a scalar tuple
  if saturation != 1.0:
    weights = np.array((.299, .587, .114), np.float32)
    rgb = cv2.transform(rgb, saturation * np.eye(3, dtype=np.float32) + (1 - saturation) * np.tile(weights, (3, 1)))
  scale3, offset, opacity3, alpha = _pip_look(width, height, shape, bool(highlight))
  rgb = cv2.add(cv2.multiply(rgb, scale3), offset)
  np.clip(rgb, 0, 1, out=rgb)
  colors = cv2.multiply(rgb, opacity3, dtype=cv2.CV_8U)
  return cv2.merge((colors, alpha))



class PiPRenderer:
  """One renderer; close it on onroad exit or when the owning shell closes."""

  def __init__(self, shape: str, stream: PiPStream | ReplayCameraStream | None = None, *, frame_availability=None):
    if shape not in ("bubble", "curved"):
      raise ValueError("unknown PiP shape")
    self.frame_availability = frame_availability if frame_availability is not None else CameraAvailability()
    self.shape = shape
    self.stream = stream or PiPStream()
    self.shader: rl.Shader | None = None
    self.texture_y: rl.Texture | None = None
    self.texture_uv: rl.Texture | None = None
    self.egl_texture: rl.Texture | None = None
    self.egl_images: dict[int, EGLImage] = {}
    self._size: tuple[int, int, int] | None = None
    self._last_frame_id: int | None = None
    self._stream_generation: int | None = None
    self._active_sides: set[str] = set()
    self._activated_at: dict[str, float] = {}
    self._white_balance = _WhiteBalance()
    self._white_balance_switch = _WhiteBalanceSwitch()
    self._software_frames = {}

  def _shader(self) -> rl.Shader:
    if self.shader is None:
      if COMMA_HARDWARE and not init_egl():
        raise RuntimeError("PiP EGL unavailable")
      fragment = PIP_FRAGMENT_SHADER if self.shape == "bubble" else PIP_CURVED_FRAGMENT_SHADER
      if COMMA_HARDWARE:
        fragment = _external_shader(fragment)
      self.shader = rl.load_shader_from_memory(PIP_VERTEX_SHADER, fragment)
      if not self.shader.id:
        raise RuntimeError("PiP shader unavailable")
    return self.shader

  def _clear_images(self) -> None:
    for image in self.egl_images.values():
      destroy_egl_image(image)
    self.egl_images.clear()
    for name in ("texture_y", "texture_uv", "egl_texture"):
      texture = getattr(self, name)
      if texture is not None and texture.id:
        rl.unload_texture(texture)
      setattr(self, name, None)
    self._size = None
    self._last_frame_id = None

  def close(self) -> None:
    self.deactivate()
    self.frame_availability.close()
    if self.shader is not None and self.shader.id:
      rl.unload_shader(self.shader)
      self.shader.id = 0
    self.shader = None

  def deactivate(self) -> None:
    # EGL images retain duplicated DMA-BUF fds. Destroy them before releasing
    # the VisionIPC client that supplied the old buffer session.
    self._clear_images()
    self.stream.set_active(False)
    self._stream_generation = None
    self._active_sides.clear()
    self._activated_at.clear()
    self._software_frames.clear()
    self._white_balance.reset()

  def _texture(self, frame) -> rl.Texture | None:
    size = (int(frame.width), int(frame.height), int(frame.stride))
    if (size[0] <= 0 or size[1] <= 0 or size[2] < size[0] or
        size[0] % 2 or size[1] % 2 or size[2] % 2):
      return None
    if self._size != size:
      self._clear_images()
      self._size = size
      if COMMA_HARDWARE:
        image = rl.gen_image_color(1, 1, rl.BLACK)
        try:
          self.egl_texture = rl.load_texture_from_image(image)
        finally:
          rl.unload_image(image)
      else:
        self.texture_y = rl.load_texture_from_image(rl.Image(None, size[2], size[1], 1,
                                                              rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_GRAYSCALE))
        self.texture_uv = rl.load_texture_from_image(rl.Image(None, size[2] // 2, size[1] // 2, 1,
                                                               rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_GRAY_ALPHA))
    if COMMA_HARDWARE:
      if self.egl_texture is None or not self.egl_texture.id:
        return None
      idx = int(frame.idx)
      if idx not in self.egl_images:
        image = create_egl_image(size[0], size[1], size[2], frame.fd, frame.uv_offset)
        if image is None:
          return None
        self.egl_images[idx] = image
      self.egl_texture.width, self.egl_texture.height = size[0], size[1]
      bind_egl_image_to_texture(self.egl_texture.id, self.egl_images[idx])
      return self.egl_texture
    if self.texture_y is None or self.texture_uv is None or not self.texture_y.id or not self.texture_uv.id:
      return None
    if self._last_frame_id != frame.frame_id:
      data = frame.data
      uv_offset = int(frame.uv_offset)
      if uv_offset < size[2] * size[1] or len(data) < uv_offset + size[2] * (size[1] // 2):
        return None
      y = data[:size[2] * size[1]]
      uv = data[uv_offset:uv_offset + size[2] * (size[1] // 2)]
      rl.update_texture(self.texture_y, y)
      rl.update_texture(self.texture_uv, uv)
      self._last_frame_id = frame.frame_id
    return self.texture_y

  def render(self, content: rl.Rectangle, mask: Mask | None, signals: Signals, *, enabled: bool,
             on_blinker: bool, on_bsm: bool, invert: bool, highlight: bool = False,
             now: float | None = None, placements: dict[str, Rect] | None = None, submit=None) -> str:
    if not enabled or mask is None or (placements is not None and not placements):
      self.deactivate()
      return "inactive"
    sides = selected_sides(mask, signals, started=True, enabled=enabled,
                           on_blinker=on_blinker, on_bsm=on_bsm)
    if placements is not None:
      sides = tuple(side for side in sides if side in placements)
    observed_now = time.monotonic() if now is None else now
    # While a bubble can still appear, keep the cabin stream connected and current even
    # when none is shown, so a blinker or blind-spot warning draws on the very next frame.
    self.stream.set_active(True)
    frame = self.stream.poll(observed_now)
    if self._stream_generation != self.stream.generation:
      self._clear_images()
      self._stream_generation = self.stream.generation
      self.stream.release_retired()
    if not sides:
      self._active_sides.clear()
      self._activated_at.clear()
      return "inactive"
    for side in set(sides) - self._active_sides:
      self._activated_at[side] = observed_now
      self._white_balance.reset(side)  # lighting may have changed since this side was last shown
    self._active_sides = set(sides)
    if frame is None:
      self._clear_images()
      return "no_frame"
    self.frame_availability.observe()
    mask = mask.for_frame(frame.width, frame.height)
    if mask is None:
      self._clear_images()
      return "wrong_frame_size"
    software = bool(getattr(getattr(rl, 'cpu', None), 'software', False))
    shader = texture = None
    if not software:
      try:
        shader = self._shader()
        texture = self._texture(frame)
      except (OSError, RuntimeError, ValueError):
        self._clear_images()
        return "graphics_unavailable"
      if texture is None:
        return "graphics_unavailable"
    chosen = sides if self.shape == "bubble" else (max(sides, key=lambda side: self._activated_at[side]),)
    for side in chosen:
      crop = mask.crop(side)
      if crop is None:
        continue
      rect = bubble_rect(Rect(content.x, content.y, content.width, content.height), side) if self.shape == "bubble" else \
        Rect(content.x, content.y, content.width, content.height)
      if placements is not None:
        rect = placements[side]
      warning = (signals.vasm_left or signals.left_blindspot) if side == "left" else (signals.vasm_right or signals.right_blindspot)
      balanced = self._white_balance_switch.enabled(observed_now)
      gain = self._white_balance.update(side, frame, crop, observed_now) if balanced else NEUTRAL_GAIN
      saturation = WB_SATURATION if balanced else 1.0
      pixels = None
      if software and self.shape == "curved":
        # The panel covers the road, so it needs its pixels before the road is skipped.
        pixels = self._software_pixels(frame, rect, crop, invert, gain, saturation, side, highlight)
        if pixels is None:
          return "no_frame"

      def draw(rect=rect, crop=crop, warning=warning, gain=gain, saturation=saturation, pixels=pixels, side=side):
        if pixels is not None:
          self._draw_pixels(pixels, rect, warning, side)
        elif software:
          self._draw_software(frame, rect, crop, invert, warning, gain, saturation, side, highlight)
        else:
          assert shader is not None and texture is not None
          self._draw(shader, texture, frame, rect, crop.x, crop.y, crop.size, invert, warning=warning, gain=gain,
                     saturation=saturation, highlight=highlight)
      if submit is None:
        draw()
      else:
        submit(f"pip_{side}", draw)
    return "rendered"

  def _bubble_key(self, frame, rect, crop, invert, gain, saturation, highlight=False) -> tuple | None:
    """The software bubble's (width, height, cache key), or None when it has no pixels."""
    # Built at output size (the car screen draws the layout scaled), so no pixel is computed only to be scaled away.
    from openpilot.starpilot.ui.render_target import matrix_ready, modelview_scale
    # The car view runs headless (no window) on the software renderer, where the matrix still holds the draw scale.
    scale_x, scale_y = modelview_scale() if matrix_ready() else (1., 1.)
    width, height = round(rect.width * (scale_x or 1)), round(rect.height * (scale_y or 1))
    if width <= 0 or height <= 0:
      return None
    return width, height, (self._stream_generation, frame.frame_id, width, height, crop.x, crop.y, crop.size, invert, gain, saturation, highlight)

  def _draw_software(self, frame, rect, crop, invert, warning, gain, saturation, side, highlight=False):
    sized = self._bubble_key(frame, rect, crop, invert, gain, saturation, highlight)
    if sized is None:
      return
    width, height, key = sized
    cached = self._software_frames.get(side)
    if cached is None or cached[0] != key:
      pixels = _software_pip(frame, width, height, self.shape, crop.x, crop.y, crop.size, invert, gain, saturation, highlight)
      if pixels is None:
        return
      cached = self._software_frames[side] = (key, pixels)
    self._draw_pixels(cached[1], rect, warning, side)

  def _software_pixels(self, frame, rect, crop, invert, gain, saturation, side, highlight):
    width, height = round(rect.width), round(rect.height)
    if width <= 0 or height <= 0:
      return
    key = (self._stream_generation, frame.frame_id, width, height, crop.x, crop.y, crop.size, invert, gain, saturation, highlight)
    cached = self._software_frames.get(side)
    if cached is None or cached[0] != key:
      pixels = _software_pip(frame, width, height, self.shape, crop.x, crop.y, crop.size, invert, gain, saturation, highlight)
      if pixels is None:
        return
      # Premultiplied corners resolve to black on the full-screen panel.
      pixels[:, :, 3] = 255
      self._software_frames[side] = (key, pixels)
      return pixels
    return cached[1]

  def _draw_pixels(self, pixels, rect, warning, side):
    height, width = pixels.shape[:2]
    target = rl.Rectangle(rect.x, rect.y, rect.width, rect.height)
    sink = getattr(self, 'projection_sink', None)
    if sink is None or not sink(f"pip_{side}", pixels, target):
      rl.cpu.target_raylib()
      rl.cpu.blit(pixels, width, height, 4*width, False, rl.Rectangle(0, 0, width, height), target, rl.Vector2(0, 0), 0., rl.WHITE, False)
    self._draw_outline(rect, target, warning)

  def _draw(self, shader: rl.Shader, texture: rl.Texture, frame, rect: Rect,
            crop_x: float, crop_y: float, crop_size: float, invert: bool, *, warning: bool = False,
            gain: tuple[float, float, float] = NEUTRAL_GAIN, saturation: float = WB_SATURATION,
            highlight: bool = False) -> None:
    texture_width = frame.width if COMMA_HARDWARE else frame.stride
    crop_min = rl.Vector2(crop_x / texture_width, crop_y / frame.height)
    crop_extent = rl.Vector2(crop_size / texture_width, crop_size / frame.height)
    # The crop shader expects fragment coordinates spanning 0..1. For copied
    # NV12 textures, the padded stride is the texture width, not frame.width.
    source = rl.Rectangle(0, 0, float(texture_width), float(frame.height))
    target = rl.Rectangle(rect.x, rect.y, rect.width, rect.height)
    rl.begin_shader_mode(shader)
    try:
      rl.set_shader_value(shader, rl.get_shader_location(shader, "uCropMin"), crop_min,
                          rl.ShaderUniformDataType.SHADER_UNIFORM_VEC2)
      rl.set_shader_value(shader, rl.get_shader_location(shader, "uCropSize"), crop_extent,
                          rl.ShaderUniformDataType.SHADER_UNIFORM_VEC2)
      flip = np.array([1 if invert else 0], dtype=np.int32)
      rl.set_shader_value(shader, rl.get_shader_location(shader, "uFlipX"), flip,
                          rl.ShaderUniformDataType.SHADER_UNIFORM_INT)
      # The comma samples gamma-adjusted RGB, so the gain is raised to 1/1.28.
      shader_gain = np.power(np.array(gain, dtype=np.float32), 1.0 / 1.28) if COMMA_HARDWARE else np.array(gain, dtype=np.float32)
      rl.set_shader_value(shader, rl.get_shader_location(shader, "uGain"), shader_gain,
                          rl.ShaderUniformDataType.SHADER_UNIFORM_VEC3)
      rl.set_shader_value(shader, rl.get_shader_location(shader, "uSaturation"), np.array([saturation], dtype=np.float32),
                          rl.ShaderUniformDataType.SHADER_UNIFORM_FLOAT)
      if self.shape == "bubble":
        rl.set_shader_value(shader, rl.get_shader_location(shader, "uHighlight"), np.array([1.0 if highlight else 0.0], dtype=np.float32),
                            rl.ShaderUniformDataType.SHADER_UNIFORM_FLOAT)
      if self.shape == "curved":
        panel = rl.Vector2(rect.width, rect.height)
        rl.set_shader_value(shader, rl.get_shader_location(shader, "uRectSize"), panel,
                            rl.ShaderUniformDataType.SHADER_UNIFORM_VEC2)
      if not COMMA_HARDWARE and self.texture_uv is not None:
        rl.set_shader_value_texture(shader, rl.get_shader_location(shader, "texture1"), self.texture_uv)
      rl.draw_texture_pro(texture, source, target, rl.Vector2(0, 0), 0.0, rl.WHITE)
    finally:
      rl.end_shader_mode()
    self._draw_outline(rect, target, warning)

  def _draw_outline(self, rect, target, warning):
    if self.shape == "bubble":
      radius = rect.width / 2
      rl.draw_ring(rl.Vector2(rect.x + radius, rect.y + radius), max(0, radius - 3), radius,
                   0, 360, 64, rl.Color(255, 60, 60, 255) if warning else rl.Color(94, 229, 238, 255))
    elif warning:
      rl.draw_rectangle_rounded_lines_ex(target, 2 * COMPACT_CORNER_FRACTION, 16, 4, rl.Color(255, 60, 60, 255))
