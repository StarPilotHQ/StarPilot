"""Left-hand traffic: the detector also searches the mirrored left window, where Australian STOP signs often stand."""
import unittest
from types import SimpleNamespace

import numpy as np

from openpilot.starpilot.speed_limits.vision import model
from openpilot.starpilot.speed_limits.vision.stop_signs import decode_stop_signs

WIDTH, HEIGHT = 1928, 1208


def windows_searched(left_hand_traffic: bool | None):
  core = model.VisionModelCore.__new__(model.VisionModelCore)
  if left_hand_traffic is not None:
    core.left_hand_traffic = left_hand_traffic
  core.net = SimpleNamespace()
  calls = []

  def region(frame, origin_x, origin_y, full_width, full_height, minimum):
    calls.append((origin_x, origin_y, origin_x + frame.shape[1], origin_y + frame.shape[0]))
    return []

  core._collect_detector_classifier_proposals_from_region = region
  core._collect_detector_classifier_proposals(np.zeros((HEIGHT, WIDTH, 3), dtype=np.uint8))
  return calls


class TestLeftHandTraffic(unittest.TestCase):
  def test_mirrored_window(self):
    self.assertEqual(model.mirrored_bounds((0.45, 0.0, 1.0, 0.82)), (0.0, 0.0, 0.55, 0.82))

  def test_right_window_only_by_default(self):
    right = (int(WIDTH * 0.45), 0, WIDTH, int(HEIGHT * 0.82))
    self.assertEqual(windows_searched(None), [right])
    self.assertEqual(windows_searched(False), [right])

  def test_left_hand_traffic_also_searches_the_left(self):
    right = (int(WIDTH * 0.45), 0, WIDTH, int(HEIGHT * 0.82))
    left = (0, 0, int(WIDTH * 0.55), int(HEIGHT * 0.82))
    self.assertEqual(windows_searched(True), [right, left])

  def test_a_stop_sign_found_on_the_left_keeps_its_place_in_the_frame(self):
    # a 40x40 sign at x 200-240 of the left window (origin 0) is at x 200-240 of the frame, left of centre
    region_w, region_h = int(WIDTH * 0.55), int(HEIGHT * 0.82)
    ratio = 640 / max(region_w, region_h)
    pad_w, pad_h = (640 - round(region_w * ratio)) / 2, (640 - round(region_h * ratio)) / 2
    predictions = np.zeros((1, 5, 4096), dtype=np.float32)
    predictions[0, :, 0] = [220 * ratio + pad_w, 300 * ratio + pad_h, 40 * ratio, 40 * ratio, 0.9]
    found = decode_stop_signs(predictions, ratio=ratio, pad_width=pad_w, pad_height=pad_h, region_width=region_w,
                              region_height=region_h, origin_x=0, origin_y=0, full_frame_width=WIDTH,
                              full_frame_height=HEIGHT, threshold=0.6)
    self.assertEqual(len(found), 1)
    x1, _, x2, _ = found[0].bbox
    self.assertTrue(195 <= x1 <= 205 and 235 <= x2 <= 245 and x2 < WIDTH / 2)

  def test_the_producers_core_takes_left_hand_traffic(self):
    # route 86 (7.1.2): the producer builds dsp_signs.AcceleratedSignCore with left_hand_traffic, its __init__ refused it,
    # and the core was never built (stopSigns and speed signs 'unavailable' the whole drive). The model loading is stubbed
    # (no OpenCV DNN here); the constructor path is the producer's own.
    from unittest import mock
    from openpilot.starpilot.speed_limits.vision import producer, traffic_signs

    def base_init(core, *, is_metric, speed_enabled=True, left_hand_traffic=False):
      core.is_metric, core.speed_enabled, core.left_hand_traffic = is_metric, speed_enabled, left_hand_traffic

    with mock.patch.object(traffic_signs.TrafficSignModelCore, '__init__', base_init):
      for left in (True, False):
        core = producer.VisionModelCore(is_metric=True, speed_enabled=True, left_hand_traffic=left)
        self.assertEqual(core.left_hand_traffic, left)
        self.assertTrue(core._disabled)  # IsMetric: the DSP is off and the CPU core does the work
      self.assertFalse(producer.VisionModelCore(is_metric=True).left_hand_traffic)


if __name__ == "__main__":
  unittest.main()
