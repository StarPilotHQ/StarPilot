"""The software PiP bubble: OpenCV's version matches the per-pixel NumPy one it replaced."""

from types import SimpleNamespace as NS

import numpy as np
import pytest

from openpilot.starpilot.ui import pip_render as pip


def sample_plane(plane, x, y):
  x = np.clip(x - .5, 0, plane.shape[1] - 1)
  y = np.clip(y - .5, 0, plane.shape[0] - 1)
  left, top = x.astype(np.int32), y.astype(np.int32)
  right, bottom = np.minimum(left + 1, plane.shape[1] - 1), np.minimum(top + 1, plane.shape[0] - 1)
  xf, yf = (x - left).astype(np.float32), (y - top).astype(np.float32)
  return (plane[top, left]*(1-xf) + plane[top, right]*xf)*(1-yf) + (plane[bottom, left]*(1-xf) + plane[bottom, right]*xf)*yf


def reference_pip(frame, width, height, shape, crop_x, crop_y, crop_size, invert, gain, saturation, highlight=False):
  stride, frame_height, uv_offset = frame.stride, frame.height, frame.uv_offset
  data = np.frombuffer(frame.data, dtype=np.uint8)
  if not 0 < frame.width <= stride or frame_height <= 0 or stride % 2 or frame_height % 2:
    return None
  if uv_offset < stride * frame_height or data.size < uv_offset + stride * (frame_height // 2):
    return None
  y_plane = data[:stride*frame_height].reshape(frame_height, stride)
  uv = data[uv_offset:uv_offset+stride*(frame_height//2)].reshape(frame_height//2, stride//2, 2)
  u, v, shade, glare, rim, opacity = pip._pip_grid(width, height, shape)
  glare = glare if highlight else np.float32(0)
  x = crop_x + crop_size * (1-u if invert else u)
  y = crop_y + crop_size * v
  y_channel = sample_plane(y_plane, x, y) / 255
  cb = sample_plane(uv[:, :, 0], x/2, y/2) / 255 - .5
  cr = sample_plane(uv[:, :, 1], x/2, y/2) / 255 - .5
  rgb = np.stack((y_channel + 1.402*cr, y_channel - .344*cb - .714*cr, y_channel + 1.772*cb), axis=-1)
  rgb = np.clip(rgb, 0, 1) ** (1 / 1.28)
  preserve = pip._smoothstep(.95, 1, rgb.max(axis=-1))[:, :, None]
  rgb *= (1 - preserve) * (np.asarray(gain, dtype=np.float32) ** (1/1.28)) + preserve
  gray = .299*rgb[:, :, 0] + .587*rgb[:, :, 1] + .114*rgb[:, :, 2]
  rgb = rgb*saturation + gray[:, :, None]*(1-saturation)
  rgb = rgb*shade[:, :, None] + np.asarray(glare)[..., None]
  rgb = rgb*(1-rim[:, :, None]) + np.array([.48,.70,1.], np.float32)*rim[:, :, None]
  out = np.empty((height, width, 4), dtype=np.uint8)
  out[:, :, :3] = np.rint(255*np.clip(rgb, 0, 1)*opacity[:, :, None])
  out[:, :, 3] = np.rint(255*opacity)
  return out


def nv12_frame(width, height, stride, seed=0):
  rng = np.random.default_rng(seed)
  rows = height + height // 2
  data = np.zeros(stride * rows, np.uint8)
  # a camera-like picture: smooth gradients with a little noise (OpenCV interpolates in 1/32 pixel steps, so pure noise
  # would differ more than any real frame does)
  y = np.linspace(0, 255, width, dtype=np.float32)[None, :] * .6 + np.linspace(0, 80, height, dtype=np.float32)[:, None]
  data.reshape(rows, stride)[:height, :width] = (y + rng.normal(0, 4, (height, width))).clip(0, 255).astype(np.uint8)
  cb = 128 + 40 * np.sin(np.linspace(0, 3, width // 2, dtype=np.float32))[None, :] * np.ones((height // 2, 1), np.float32)
  cr = 128 + 30 * np.cos(np.linspace(0, 2, height // 2, dtype=np.float32))[:, None] * np.ones((1, width // 2), np.float32)
  uv = np.stack((cb, cr), -1).reshape(height // 2, width) + rng.normal(0, 2, (height // 2, width))
  data.reshape(rows, stride)[height:, :width] = uv.clip(0, 255).astype(np.uint8)
  return NS(data=data.tobytes(), width=width, height=height, stride=stride, uv_offset=stride * height)


@pytest.mark.parametrize("shape", ["bubble", "curved"])
@pytest.mark.parametrize("invert,gain,saturation", [(False, (1., 1., 1.), 1.), (True, (1.2, .9, .8), .85)])
@pytest.mark.parametrize("highlight", [False, True])
def test_opencv_bubble_matches_the_numpy_one(shape, invert, gain, saturation, highlight):
  pytest.importorskip("cv2")
  frame = nv12_frame(320, 180, 384)
  args = (frame, 120, 96, shape, 40.5, 20.25, 130.0, invert, gain, saturation, highlight)
  ours, theirs = pip._software_pip(*args), reference_pip(*args)
  assert ours.shape == theirs.shape == (96, 120, 4) and ours.dtype == np.uint8
  difference = np.abs(ours.astype(int) - theirs)
  assert difference[..., 3].max() <= 1
  assert difference.max() <= 4 and difference.mean() < .6
  assert (ours[..., :3] <= ours[..., 3:]).all(), "premultiplied"


def test_bad_frames_draw_nothing():
  pytest.importorskip("cv2")
  frame = nv12_frame(320, 180, 384)
  frame.uv_offset = 10
  assert pip._software_pip(frame, 50, 50, "bubble", 0, 0, 100, False, (1., 1., 1.), 1.) is None
