import ctypes
import struct
from dataclasses import astuple

import numpy as np

from openpilot.starpilot.ui import video_plane as vp


def test_csc_blob_packs_coefficients_and_ten_bit_biases():
  blob = vp.csc_blob(np.eye(3), (-16, 0, 300))
  values = struct.unpack("<9q3I3I6I6I", blob.raw)
  assert values[:9] == (1 << 32, 0, 0, 0, 1 << 32, 0, 0, 0, 1 << 32)
  assert values[9:12] == (0, 0xfe00, 0xfe00)  # the chroma's -128, in 10-bit units
  assert values[12:15] == (-64 & 0xffff, 0, 511)  # clamped to what 10 bits hold
  assert values[15:] == (0, 0x3ff) * 6


def test_camera_conversion_fits_the_scene_it_samples():
  curve = np.clip(np.rint(255 * (np.clip((np.arange(1280) - 512) / 255, 0, 1) ** 0.8)), 0, 255).astype(np.uint8)
  rng = np.random.default_rng(0)
  y, u, v = rng.integers(40, 120, 3000), rng.integers(118, 138, 3000), rng.integers(118, 138, 3000)  # a dim road
  matrix, offsets = vp.fit_csc(curve, 256, (y, u, v))
  fitted = np.clip(np.stack([y, u - 128, v - 128], -1) @ matrix.T + offsets, 0, 255)
  assert np.abs(fitted - vp._rcpu_rgb(y, u, v, curve, 256)).mean() < 3


def test_frame_samples_read_luma_and_its_chroma_pair():
  width, height, stride = 64, 32, 80
  frame = np.zeros(stride * height * 3 // 2, np.uint8)
  frame[:stride * height].reshape(height, stride)[:, :width] = 100
  chroma = frame[stride * height:].reshape(height // 2, stride)
  chroma[:, 0:width:2], chroma[:, 1:width:2] = 90, 170
  y, u, v = vp.frame_samples(frame, stride, stride * height, width, height, count=100)
  assert len(y) > 50 and set(y) == {100} and set(u) == {90} and set(v) == {170}


def test_video_placement_clips_to_scissor_and_content():
  placement = vp.video_placement(1000, 500, vp.Rect(0, 0, 1000, 500), vp.Rect(-100, 0, 1000, 500), None, 1.0, 0, 0, 640, 480,
                                 vp.Rect(0, 20, 640, 400))
  assert placement is not None
  assert placement.pixels == vp.Rect(0, 20, 640, 400)
  assert np.allclose(astuple(placement.source), (100, 20, 640, 400))
  assert not placement.mirror


def test_video_placement_mirrors_from_the_far_side():
  placement = vp.video_placement(1000, 500, vp.Rect(0, 0, -1000, 500), vp.Rect(0, 0, 1000, 500), None, 0.5, 0, 0, 250, 250)
  assert placement is not None and placement.mirror
  assert placement.pixels == vp.Rect(0, 0, 250, 250)
  assert placement.source.x == 500.0 and placement.source.width == 500.0  # the left half on screen is the frame's right half


def test_video_placement_off_screen_is_none():
  assert vp.video_placement(100, 100, vp.Rect(0, 0, 100, 100), vp.Rect(700, 0, 100, 100), None, 1.0, 0, 0, 640, 480) is None


def test_csc_blob_outlives_its_python_reference():
  blob = vp.csc_blob(np.eye(3), (0, 0, 0))
  assert ctypes.sizeof(blob) == struct.calcsize("<9q3I3I6I6I")


def test_even_source_grows_outward_and_keeps_one_pixel_per_pixel():
  placement = vp.VideoPlacement(vp.Rect(397.0, 3.0, 619.0, 677.0), vp.Rect(620, 20, 619, 677), False)
  source, target = vp.even_source(placement, 1344, 760, 1280, 720)
  assert (source.x, source.y, source.width, source.height) == (396.0, 2.0, 620.0, 678.0)
  assert (target.x, target.y, target.width, target.height) == (619.0, 19.0, 620.0, 678.0)


def test_even_source_shrinks_at_the_output_edge():
  placement = vp.VideoPlacement(vp.Rect(1.0, 0.0, 99.0, 100.0), vp.Rect(0, 0, 99, 100), False)
  source, target = vp.even_source(placement, 200, 200, 640, 480)
  assert source.x == 2.0 and source.width == 98.0 and target.x == 0.0
