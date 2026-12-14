from concurrent.futures import Future
from unittest.mock import Mock, patch

from openpilot.starpilot.speed_limits.vision.dsp_signs import AcceleratedSignCore, Startup
from openpilot.starpilot.speed_limits.vision.model import Detection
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


def test_startup_retirement_closes_worker_created_after_exit():
  startup = Startup.__new__(Startup)
  startup.future = Future()
  startup._executor = Mock()
  worker = Mock()
  startup.close()
  startup.future.set_result(worker)
  worker.close.assert_called_once()
  startup._executor.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
