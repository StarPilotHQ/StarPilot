"""Training-geometry parity, binary logits, pinned artifacts and DSP failures."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np
import pytest

from openpilot.starpilot.spot_monitor import inference
from openpilot.starpilot.spot_monitor.policy import decode_annotation, polygon_pixels


class Worker:
  def __init__(self, raw):
    self.raw, self.batch, self.closed = raw, None, False
    self.output = np.asarray([[0, 3], [3, 0]], dtype=np.float32)

  def infer(self, batch):
    self.batch = batch.copy()
    return self.output

  def close(self):
    self.closed = True


@pytest.fixture
def model(tmp_path, monkeypatch):
  raw = b'reviewed DLC fixture'
  monkeypatch.setattr(inference, 'MODEL_SIZE_BYTES', len(raw))
  monkeypatch.setattr(inference, 'MODEL_SHA256', hashlib.sha256(raw).hexdigest())
  path = tmp_path / 'model.dlc'
  path.write_bytes(raw)
  result = inference.VASMInference(path, worker_factory=Worker)
  assert result.load()
  yield result
  result.close()


def annotation(both=True, width=640, height=480):
  return decode_annotation(json.dumps({'version': 1, 'width': width, 'height': height,
    'poly_left': [[13, 11], [width - 11, 15], [width - 15, height - 17], [15, height - 13]],
    'poly_right': [[12, 12], [width - 12, 12], [width - 12, height - 12], [12, height - 12]] if both else []}))


@pytest.mark.parametrize('side', ['left', 'right'])
@pytest.mark.parametrize('width,height', [(640, 480), (64, 48)])
def test_nv12_roi_matches_full_frame_training_preprocessing(side, width, height):
  rng = np.random.default_rng(6)
  frame = rng.integers(0, 256, size=(height * 3 // 2, width), dtype=np.uint8)
  regions = annotation(width=width, height=height)
  # Independent reference: full-frame color conversion, training roi_crop,
  # canonical left flip, rectangular letterbox, then RGB normalization.
  rgb = cv2.cvtColor(frame, cv2.COLOR_YUV2RGB_NV12)
  points = np.asarray(polygon_pixels(regions, side, width, height), dtype=np.int32)
  x, y, w, h = cv2.boundingRect(points)
  mask = np.zeros((h, w), dtype=np.uint8)
  cv2.fillPoly(mask, [points - (x, y)], 255)
  crop = cv2.bitwise_and(rgb[y:y+h, x:x+w], rgb[y:y+h, x:x+w], mask=mask)
  if side == 'left':
    crop = cv2.flip(crop, 1)
  scale = min(192 / w, 128 / h)
  nw, nh = round(w * scale), round(h * scale)
  resized = cv2.resize(crop, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
  expected = np.zeros((128, 192, 3), dtype=np.uint8)
  ox, oy = (192-nw)//2, (128-nh)//2
  expected[oy:oy+nh, ox:ox+nw] = resized
  expected = (expected.astype(np.float32)/255 - inference.MEAN)/inference.STD
  actual = inference.prepare_nv12(frame, width=width, height=height, annotation=regions, side=side, cv2_module=cv2)
  np.testing.assert_array_equal(actual, expected)


def test_one_pass_preparation_gives_the_opencv_bytes(monkeypatch, tmp_path):
  native = inference._native_prepare()
  if native is None:
    library = tmp_path / 'libvasm_prep.so'
    source = Path(inference.__file__).with_name('vasm_prep.cc')
    # OpenCV's macOS wheel uses the portable vertical accumulation.
    flags = ['-U__aarch64__'] if sys.platform == 'darwin' else []
    subprocess.run(['c++', '-std=c++17', '-O3', '-fPIC', '-shared', *flags, str(source), '-o', str(library)], check=True)
    with monkeypatch.context() as patch:
      patch.setattr(inference, 'NATIVE_PATH', library)
      native = inference._native_prepare.__wrapped__()
  assert native is not None
  # Drawn regions with odd corners, shrinks of both table shapes, and a narrow region; images with and without detail.
  rng = np.random.default_rng(11)
  width, height = 1928, 1208
  regions = decode_annotation(json.dumps({'version': 1, 'width': width, 'height': height,
    'poly_left': [[524, 546], [141, 728], [114, 667], [215, 499], [377, 366], [543, 316], [611, 318]],
    'poly_right': [[1825, 729], [1626, 643], [1472, 584], [1404, 385], [1486, 372], [1605, 407], [1705, 520], [1805, 643]]}))
  narrow = decode_annotation(json.dumps({'version': 1, 'width': width, 'height': height,
    'poly_left': [[301, 101], [358, 140], [330, 803]], 'poly_right': [[1601, 200], [1830, 211], [1790, 377], [1615, 330]]}))
  frames = [rng.integers(0, 256, (height * 3 // 2, width), np.uint8),
            cv2.GaussianBlur(rng.integers(0, 256, (height * 3 // 2, width), np.uint8), (0, 0), 3),
            np.full((height * 3 // 2, width), 77, np.uint8)]
  for regions_ in (regions, narrow):
    for side in ('left', 'right'):
      geometry = inference._geometry(regions_, side, width, height, cv2)
      assert geometry is not None and geometry.native is not None
      for frame in frames:
        monkeypatch.setattr(inference, '_native_prepare', lambda: native)
        fast = inference.prepare_nv12(frame, width=width, height=height, annotation=regions_, side=side, cv2_module=cv2)
        monkeypatch.setattr(inference, '_native_prepare', lambda: None)
        slow = inference.prepare_nv12(frame, width=width, height=height, annotation=regions_, side=side, cv2_module=cv2)
        np.testing.assert_array_equal(fast, slow)


def test_whole_block_shrinks_stay_with_opencv():
  # cv::resize averages whole blocks with its own arithmetic when both ratios are integers.
  assert inference._native_tables(256, 384, 128, 192, False) is None
  assert inference._native_tables(257, 384, 128, 192, False) is not None


def test_both_sides_binary_softmax_and_verified_bytes_pinned(model, monkeypatch):
  worker = model.net
  frame = np.random.default_rng(2).integers(0, 256, size=(720, 640), dtype=np.uint8)
  scores = model.infer_nv12(frame, width=640, height=480, annotation=annotation())
  assert scores == pytest.approx({'left': 0.95257413, 'right': 0.04742587})
  assert worker.batch.shape == (2, 128, 192, 3) and worker.batch.dtype == np.uint8
  # The reused batch holds each side's image; through the worker's table it is exactly the standalone prepare.
  for i, side in enumerate(('left', 'right')):
    expected = inference.prepare_nv12(frame, width=640, height=480, annotation=annotation(), side=side, cv2_module=cv2)
    normalized = inference.NORMALIZE[0][worker.batch[i], np.arange(3)]
    np.testing.assert_array_equal(normalized, expected)
  assert model.loaded_sha256 == inference.MODEL_SHA256
  model.model_path.write_bytes(b'tampered')
  def reopened(_):
    raise AssertionError('reopened model during inference')
  monkeypatch.setattr(inference, '_verified_model_bytes', reopened)
  assert model.infer_nv12(frame, width=640, height=480, annotation=annotation()) == scores


def test_one_side_is_duplicated_and_other_not_published(model):
  scores = model.infer_nv12(np.full((720, 640), 128, dtype=np.uint8), width=640, height=480, annotation=annotation(False))
  assert set(scores) == {'left'}
  np.testing.assert_array_equal(model.net.batch[0], model.net.batch[1])


@pytest.mark.parametrize('output', [np.zeros((2, 3)), np.full((2, 2), np.nan), np.full((2, 2), np.inf)])
def test_bad_dsp_output_closes_worker_and_fails_closed(model, output):
  worker = model.net
  worker.output = output
  assert model.infer_nv12(np.full((720, 640), 128, dtype=np.uint8), width=640, height=480, annotation=annotation()) is None
  assert worker.closed and model.net is None and model.loaded_sha256 is None


def test_load_rejects_changed_asset_and_never_creates_cpu_network(model):
  old = model.net
  model.model_path.write_bytes(b'tampered')
  assert not model.load()
  assert old.closed and model.net is None


def test_bundled_dlc_identity():
  assert hashlib.sha256(inference.DEFAULT_MODEL_PATH.read_bytes()).hexdigest() == inference.MODEL_SHA256
  assert inference.DEFAULT_MODEL_PATH.stat().st_size == inference.MODEL_SIZE_BYTES
