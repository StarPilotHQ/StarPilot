from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest

from openpilot.starpilot.speed_limits.vision import dsp_signs
from openpilot.starpilot.speed_limits.vision.dsp_signs import AcceleratedSignCore, DspSignCore, ProjectedDetector, SelectiveSignals, Startup
from openpilot.starpilot.speed_limits.vision.model import Detection, DetectorProposal
from openpilot.starpilot.speed_limits.vision.stop_signs import CapturedSignDetectorOutputs, CapturedStopDetectorOutputs
from openpilot.starpilot.speed_limits.vision.traffic_signs import TrafficSignModelCore


def make_core(startup):
  core = AcceleratedSignCore.__new__(AcceleratedSignCore)
  core.is_metric = False
  core.speed_enabled = True
  core._disabled = False
  core._coexistence = False
  core._startup = startup
  core._stop_ready_callback = Mock()
  return core


def test_pending_worker_preserves_cpu_inference():
  startup = Mock(future=Future())
  core = make_core(startup)
  frame = object()
  expected = Detection(45, 0.95)
  with patch.object(TrafficSignModelCore, 'infer', return_value=expected) as infer:
    assert core.infer(frame) == expected
  infer.assert_called_once_with(frame)
  startup.close.assert_not_called()
  assert not core.last_inference_used_dsp


def test_worker_failure_after_stop_uses_cpu_without_publishing_stop_twice():
  startup = Mock(future=Future())
  backend = Mock()
  startup.future.set_result(backend)
  core = make_core(startup)
  original = core._stop_ready_callback
  stops = (object(),)

  def fail(_, stop_ready, **kwargs):
    stop_ready(stops)
    raise TimeoutError('DSP test deadline')

  backend.infer.side_effect = fail
  frame = object()
  expected = Detection(45, 0.95)

  def cpu(_):
    assert core._stop_ready_callback is None
    return expected

  with patch.object(TrafficSignModelCore, 'infer', side_effect=cpu) as infer:
    assert core.infer(frame) == expected
  infer.assert_called_once_with(frame)
  original.assert_called_once_with(stops)
  startup.close.assert_called_once()
  assert core._stop_ready_callback is original
  assert core._disabled
  assert not core.last_inference_used_dsp


def test_successful_pass_exposes_dsp_for_producer_cooldown():
  startup = Mock(future=Future())
  startup.future.set_result(Mock(infer=Mock(return_value=(None, ()))))
  core = make_core(startup)
  assert core.infer(object()) is None
  assert core.last_inference_used_dsp


def test_stacked_plate_retry_must_read_the_upper_plate():
  backend = SelectiveSignals.__new__(SelectiveSignals)
  backend._joint = Mock(spec=TrafficSignModelCore, last_speed_proposals=[(.8, 0, (100, 100, 160, 237))])
  backend._plate_contrast = SimpleNamespace(apply=lambda values: values)
  expected = Detection(30, .9)
  reader = backend._speed_cpu = Mock()
  reader.infer.return_value = expected
  reader._is_yellow_advisory.return_value = False
  image = np.zeros((300, 250, 3), dtype=np.uint8)
  reader.latest_detector_proposal = DetectorProposal(.7, 0, (99, 104, 161, 189), 30)
  assert backend._recover_stacked_plate(image, []) == expected
  reader.latest_detector_proposal = DetectorProposal(.7, 0, (99, 167, 161, 237), 30)
  assert backend._recover_stacked_plate(image, []) is None
  assert backend._recover_stacked_plate(image, [((100, 100, 160, 237), .9)]) is None
  assert reader.infer.call_count == 2


def test_startup_retirement_closes_worker_created_after_exit():
  startup = Startup.__new__(Startup)
  startup.future = Future()
  startup._executor = Mock()
  worker = Mock()
  startup.close()
  startup.future.set_result(worker)
  worker.close.assert_called_once()
  startup._executor.shutdown.assert_called_once_with(wait=False, cancel_futures=True)


def test_dsp_cores_bind_dsp_networks_without_loading_opencv_models():
  joint, reader, face = object(), object(), object()
  with patch('cv2.dnn.readNetFromONNX', side_effect=AssertionError('OpenCV model loaded')) as load:
    speed = DspSignCore(joint, reader, face)
    stop = DspSignCore(joint, None, face, speed_enabled=False)
    verify = ProjectedDetector(joint, reader, face)
  load.assert_not_called()

  assert type(speed.net) is CapturedSignDetectorOutputs and speed.net.net is joint
  assert speed.classifier_net is reader and speed.classifier_logits_layer == 'digit_scores'
  assert speed._speed_face_filter is not None and speed._stop_face_filter is not None
  assert speed._speed_face_filter.net is face and speed._stop_face_filter.net is face

  assert type(stop.net) is CapturedStopDetectorOutputs and stop.net.net is joint
  assert stop.classifier_net is None and stop.classifier_logits_layer is None
  assert stop._speed_face_filter is None and stop._stop_face_filter is not None
  assert stop._stop_face_filter.net is face

  assert verify.net is joint and verify.classifier_net is reader
  assert verify.classifier_logits_layer == 'digit_scores' and verify._speed_face_filter.net is face


@pytest.mark.parametrize('model,expected', [
  ('comma tici', True), ('comma tizi', True), ('comma mici', True), ('comma tici2', False), ('unknown', False),
])
def test_supported_devices(model, expected, monkeypatch):
  files = {'/VERSION': '20.8.3\n', '/sys/firmware/devicetree/base/model': model + '\x00'}

  def fake(p):
    return SimpleNamespace(is_file=lambda: p == '/AGNOS', read_text=lambda: files[p])

  monkeypatch.delenv('STARPILOT_SIGNS_DSP', raising=False)
  with patch.object(dsp_signs, 'Path', side_effect=fake):
    assert dsp_signs.supported(False) is expected
    assert not dsp_signs.supported(True)
