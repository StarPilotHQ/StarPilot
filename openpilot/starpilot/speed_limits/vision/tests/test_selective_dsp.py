from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import pytest

from openpilot.starpilot.speed_limits.vision import dsp_signs, pan96
from openpilot.starpilot.speed_limits.vision.dsp_networks import DigitReader, FaceVerifier, JointDetector
from openpilot.starpilot.speed_limits.vision.dsp_signs import AcceleratedSignCore, DspSignCore, FrameNetworkCache, ProjectedDetector, SelectiveSignals, Startup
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


def _make_dsp_backend(joint, face, *, with_contest=True):
  reader = DigitReader(_CountingWorker({'digit_scores': (1, 19), 'advisory': (1, 1)}))
  backend = SelectiveSignals.__new__(SelectiveSignals)
  backend._pan = None
  backend._joint = DspSignCore(joint, reader, face)
  backend._joint.last_pan_candidate_confidence = 0.0
  backend._stop_screen = DspSignCore(joint, None, face, speed_enabled=False)
  backend._speed_cpu = ProjectedDetector(joint, reader, face)
  backend._speed_readers = (reader,) if with_contest else ()
  backend._cache_reader_frame = True
  backend._cache_cv_facts = True
  backend._cache_classifier_crops = True
  backend._selective_ensemble = True
  backend._use_full_votes = True
  return backend


class _CountingWorker:
  def __init__(self, outputs, *, fail=None):
    self.outputs = outputs
    self.fail = fail
    self.calls = 0
    self.image = None

  def setInput(self, image):
    self.image = image

  def forward(self, requested=None):
    self.calls += 1
    if self.fail is not None:
      raise self.fail
    assert self.image is not None and requested is not None
    bias = float(self.image.reshape(-1)[0])
    tensors = {}
    for index, (name, shape) in enumerate(self.outputs.items()):
      if name == 'output0' and shape == (1, 2):
        tensors[name] = np.array([[1.25 + bias, -2.5 + bias]], dtype=np.float32)
      elif name == 'marker_speed_logit':
        tensors[name] = np.full(shape, 3.75 + bias, dtype=np.float32)
      elif name == 'tiny':
        tensors[name] = np.full(shape, 0.25, dtype=np.float32)
      elif 'logit' in name or name == 'stop_rejection':
        tensors[name] = np.full(shape, -10.0, dtype=np.float32)
      else:
        tensors[name] = np.full(shape, 0.5 + index + bias, dtype=np.float32)
    return [tensors[name] for name in requested]


_JOINT_OUTPUTS = {
  'speed_distance': (1, 4, 1344),
  'speed_logits': (1, 1, 1344),
  'stop_distance': (1, 4, 4096),
  'stop_logits': (1, 1, 4096),
  'stop_rejection': (1, 1, 64, 64),
  'tiny': (1, 1, 32, 32),
}


@pytest.mark.parametrize('needs_cpu,with_contest', [(False, True), (True, True), (True, False)])
def test_infer_shares_dsp_worker_cache_across_stop_screen_joint_and_verifier(needs_cpu, with_contest):
  joint_worker = _CountingWorker(_JOINT_OUTPUTS)
  face_worker = _CountingWorker({'output0': (1, 2), 'marker_speed_logit': (1, 1), 'header_speed_logit': (1, 1)})
  joint = JointDetector(joint_worker)
  face = FaceVerifier(face_worker)
  backend = _make_dsp_backend(joint, face, with_contest=with_contest)
  frame = np.full((360, 640, 3), 64, dtype=np.uint8)
  published = []

  ref_joint = JointDetector(_CountingWorker(_JOINT_OUTPUTS))
  ref_backend = _make_dsp_backend(ref_joint, FaceVerifier(face_worker), with_contest=with_contest)
  ref_backend._stop_screen.infer(frame)
  ref_backend._joint.infer(frame)

  with (
    patch.object(pan96, 'frame_boxes', return_value=()),
    patch.object(pan96, 'read', return_value=(None, None, (), needs_cpu, None)),
  ):
    result, stops = backend.infer(frame, published.append, coexistence=False)
    assert joint_worker.calls == 1
    assert result is None and stops == () and published == [()]
    assert backend.infer(frame, published.append, coexistence=False) == (None, ())
    assert joint_worker.calls == 2  # never reused across frames

  assert joint.worker is joint_worker and face.worker is face_worker
  assert isinstance(backend._joint.net, CapturedSignDetectorOutputs)
  assert isinstance(ref_backend._joint.net, CapturedSignDetectorOutputs)
  np.testing.assert_array_equal(backend._joint.net.speed, ref_backend._joint.net.speed)
  np.testing.assert_array_equal(backend._joint.net.stops, ref_backend._joint.net.stops)
  np.testing.assert_array_equal(backend._joint.net.tiny_scores, ref_backend._joint.net.tiny_scores)


def test_infer_shares_face_worker_cache_and_separates_distinct_requests():
  joint_worker = _CountingWorker(_JOINT_OUTPUTS)
  face_worker = _CountingWorker({'output0': (1, 2), 'marker_speed_logit': (1, 1), 'header_speed_logit': (1, 1)})
  face = FaceVerifier(face_worker)
  backend = _make_dsp_backend(JointDetector(joint_worker), face)
  crop_a = np.full((1, 3, 64, 64), 0.1, dtype=np.float32)
  crop_b = np.full((1, 3, 64, 64), 0.2, dtype=np.float32)

  def fake_read(_pan, _joint, _image, **_kw):
    assert isinstance(backend._joint.net, CapturedSignDetectorOutputs)
    assert isinstance(backend._joint.net.net, JointDetector) and isinstance(backend._speed_cpu.net, JointDetector)
    assert backend._joint._speed_face_filter is not None and backend._joint._speed_face_filter.net is face
    face.setInput(crop_a)
    (stop_logit,) = face.forward(['stop_face_logit'])
    face.setInput(crop_a)
    (speed_logit,) = face.forward(['speed_face_logit'])
    assert face_worker.calls == 1
    assert stop_logit.item() == pytest.approx(-2.4, abs=1e-6)
    assert speed_logit.item() == pytest.approx(1.35, abs=1e-6)
    face.setInput(crop_a)
    (marker_logit,) = face.forward(['marker_speed_logit'])
    assert face_worker.calls == 2 and marker_logit.item() == pytest.approx(3.85, abs=1e-6)
    face.setInput(crop_b)
    (speed_b,) = face.forward(['speed_face_logit'])
    assert face_worker.calls == 3 and speed_b.item() == pytest.approx(1.45, abs=1e-6)
    return None, None, (), False, None

  with patch.object(pan96, 'frame_boxes', return_value=()), patch.object(pan96, 'read', side_effect=fake_read):
    backend.infer(np.full((360, 640, 3), 64, dtype=np.uint8), lambda _stops: None, coexistence=False)
  assert face.worker is face_worker


def test_infer_restores_workers_on_error_and_preserves_plain_mock_nets():
  joint_worker = _CountingWorker(_JOINT_OUTPUTS, fail=TimeoutError('dsp boom'))
  face_worker = _CountingWorker({'output0': (1, 2), 'marker_speed_logit': (1, 1), 'header_speed_logit': (1, 1)})
  joint = JointDetector(joint_worker)
  face = FaceVerifier(face_worker)
  backend = _make_dsp_backend(joint, face)
  with pytest.raises(TimeoutError, match='dsp boom'):
    backend.infer(np.full((360, 640, 3), 64, dtype=np.uint8), lambda _stops: None, coexistence=False)
  assert joint.worker is joint_worker and face.worker is face_worker

  plain = Mock(name='plain_detector')
  spec_only = Mock(spec=JointDetector)
  holder = backend._joint.net
  assert isinstance(holder, CapturedSignDetectorOutputs)
  holder.net = plain
  backend._speed_cpu.net = plain
  assert isinstance(backend._stop_screen.net, CapturedStopDetectorOutputs)
  stop_holder = backend._stop_screen.net
  stop_holder.net = spec_only
  stop_face = backend._stop_screen._stop_face_filter
  assert stop_face is not None
  separate_face = Mock(name='separate_face')
  stop_face.net = separate_face
  joint_stop_face = backend._joint._stop_face_filter
  assert joint_stop_face is not None
  separate_joint_stop = Mock(name='separate_joint_stop')
  joint_stop_face.net = separate_joint_stop
  seen = []
  def capture(*_a, **_kw):
    seen.extend((holder.net, backend._speed_cpu.net, stop_holder.net, stop_face.net, joint_stop_face.net))
    return None, ()
  with patch.object(backend, '_infer_all', side_effect=capture):
    backend.infer(np.zeros((16, 16, 3), dtype=np.uint8), lambda _stops: None, coexistence=False)
  assert isinstance(seen[0], FrameNetworkCache) and seen[0] is seen[1] and seen[0].network is plain
  assert isinstance(seen[2], FrameNetworkCache) and seen[2].network is spec_only
  assert isinstance(seen[3], FrameNetworkCache) and seen[3].network is separate_face
  assert isinstance(seen[4], FrameNetworkCache) and seen[4].network is separate_joint_stop
  assert holder.net is plain and backend._speed_cpu.net is plain and 'worker' not in plain.__dict__
  assert stop_holder.net is spec_only and stop_face.net is separate_face and joint_stop_face.net is separate_joint_stop
  with pytest.raises(AttributeError):
    _ = FrameNetworkCache.__new__(FrameNetworkCache).outputs
  with pytest.raises(AttributeError):
    _ = FrameNetworkCache(SimpleNamespace(__deepcopy__=lambda _memo: 'bad')).__deepcopy__
