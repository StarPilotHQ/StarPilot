import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from openpilot.starpilot.speed_limits.vision import model, pan96
from openpilot.starpilot.vision_dsp import interleaved_input


class TestProposalDecode(unittest.TestCase):
  def test_dsp_input_order_for_planar_and_interleaved_images(self):
    rng = np.random.default_rng(7)
    for size in (128, 256):
      image = rng.standard_normal((1, 3, size, size), dtype=np.float32)
      packed = image.transpose(0, 2, 3, 1).copy()
      for source in (image, packed.transpose(0, 3, 1, 2), image[:, :, ::-1]):
        actual = interleaved_input(source)
        self.assertTrue(actual.flags.c_contiguous)
        self.assertEqual(actual.tobytes(), source.transpose(0, 2, 3, 1).tobytes())

  @unittest.skipIf(model.cv2 is None, "OpenCV is required for PAN96 preprocessing")
  def test_pan96_normalizes_every_byte_in_rgb_order(self):
    ramp = np.arange(256, dtype=np.uint8).reshape(16, 16)
    image = np.stack((ramp, ramp.T, 255 - ramp), axis=-1)
    tensor, ratio, px, py = pan96.preprocess_nchw(image, (16, 16))
    rgb = image[:, :, ::-1].astype(np.float32) / 255.0
    normalized = (rgb - np.asarray(pan96.IMAGENET_MEAN, np.float32)) / np.asarray(pan96.IMAGENET_STD, np.float32)
    self.assertEqual((ratio, px, py), (1.0, 0, 0))
    self.assertTrue(tensor.flags.c_contiguous)
    np.testing.assert_array_equal(tensor, normalized.transpose(2, 0, 1)[None])

  def test_pan96_interleaved_empty_levels_and_threshold_tie(self):
    heads = []
    for stride in pan96.DETECTOR_STRIDES:
      shape = (1, 256 // stride, 416 // stride, 4)
      heads.extend([np.full(shape, value, np.float32).transpose(0, 3, 1, 2) for value in (-6, 2)])
    self.assertEqual(pan96.decode_detector_outputs(heads, (256, 416), 1, 0, 0, score_thresh=.5), [])
    heads[0][0, 1:3, 10, 20] = 0
    boxes = pan96.decode_detector_outputs(heads, (256, 416), 1, 0, 0, score_thresh=.5)
    self.assertEqual(boxes, [pan96.SignBox(1, .5, (76, 36, 88, 48))])

  @staticmethod
  def decode(predictions, threshold=0.06):
    core = model.VisionModelCore.__new__(model.VisionModelCore)
    core.detector_input_size = 256
    core.last_detector_forward_count = 0
    core.last_detector_forward_duration_s = 0.0
    core.net = SimpleNamespace(setInput=lambda _: None, forward=lambda: predictions)
    backend = SimpleNamespace(dnn=SimpleNamespace(blobFromImage=lambda *a, **kw: None))
    with patch.object(model, 'cv2', backend), patch.object(core, '_letterbox', return_value=(None, 1.0, 0.0, 0.0)):
      result = core._collect_detector_classifier_proposals_from_region(
        np.zeros((1080, 1920, 3), dtype=np.uint8), 10, 20, 1920, 1080, threshold)
    assert core.last_detector_forward_count == 1
    return result

  def test_scores_keep_row_order_supported_classes_and_first_tie(self):
    rows = np.zeros((16, 9), dtype=np.float32)
    rows[:, :4] = [1000, 300, 40, 70]
    rows[:, 4] = 0.01
    rows[0, 4:6] = 0.9
    rows[2, 6] = 0.8
    rows[4, 7] = 0.99  # An unsupported class cannot become a sign proposal.
    rows[6, 5] = 0.7
    expected = [(float(rows[i, 4 + c]), c, (990, 285, 1030, 355)) for i, c in ((0, 0), (2, 2), (6, 1))]
    self.assertEqual(self.decode(rows), expected)
    self.assertEqual(self.decode(rows.T), expected)

  def test_threshold_uses_python_float_precision(self):
    for dtype in (np.float16, np.float32, np.float64):
      with self.subTest(dtype=dtype):
        rows = np.zeros((8, 5), dtype=dtype)
        rows[:, :4] = [1000, 300, 40, 70]
        rows[:, 4] = dtype(0.06)
        score = float(rows[0, 4])
        self.assertEqual(len(self.decode(rows, score)), 8)
        self.assertEqual(self.decode(rows, np.nextafter(score, np.inf)), [])
        self.assertEqual(len(self.decode(rows, np.nextafter(score, -np.inf))), 8)

  def test_nonfinite_scores_preserve_existing_decoder_behavior(self):
    rows = np.zeros((8, 5), dtype=np.float32)
    rows[:, :4] = [1000, 300, 40, 70]
    rows[:, 4] = -np.inf
    rows[1, 4] = np.nan
    rows[5, 4] = np.inf
    result = self.decode(rows)
    self.assertEqual(len(result), 2)
    self.assertTrue(np.isnan(result[0][0]))
    self.assertEqual(result[1][0], np.inf)
    self.assertTrue(all(row[1:] == (0, (990, 285, 1030, 355)) for row in result))

  def test_invalid_rank_has_no_proposals(self):
    self.assertEqual(self.decode(np.zeros((2, 2, 2))), [])
    self.assertEqual(self.decode(np.zeros((1, 5))), [])

  def test_geometry_filters_remain_after_score_admission(self):
    rows = np.zeros((8, 5), dtype=np.float32)
    rows[:, :4] = [1000, 300, 40, 70]
    rows[:, 4] = 0.9
    rows[1, 2] = 5
    rows[2, 3] = 5
    rows[3, 0] = 100
    rows[4, 1] = 1000
    rows[5, 2:4] = 1500
    result = self.decode(rows)
    self.assertEqual(len(result), 3)
    self.assertTrue(all(row[2] == (990, 285, 1030, 355) for row in result))
