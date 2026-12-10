from concurrent.futures import Future
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from openpilot.starpilot.speed_limits.vision.dsp import CONFIRM_SCORE, CPU_HOLD_FRAMES, DrivingSignNetworks, FallbackNet
from openpilot.starpilot.vision_dsp import BUNDLED_DIRECTORY, driving_directory, registered_features


@pytest.mark.parametrize("keys, expected", [([], ()), ([b"OtherKey"], ()), ([b"SignReaderOnDSP"], ("SIGNS",))])
def test_controls_require_installed_native_registry(keys, expected, monkeypatch):
  # An environment override must not expose a control whose reads/writes would fail.
  monkeypatch.setenv("STARPILOT_SIGNS_DSP", "1")
  params = SimpleNamespace(all_keys=lambda: keys)
  assert registered_features(params) == expected


def test_opt_in_and_staged_directory(monkeypatch, tmp_path):
  monkeypatch.setenv("STARPILOT_DRIVING_DSP_DIR", str(tmp_path))
  monkeypatch.delenv("STARPILOT_SIGNS_DSP", raising=False)
  params = SimpleNamespace(get_bool=lambda key: False)
  assert driving_directory("SIGNS", params) is None
  monkeypatch.setenv("STARPILOT_SIGNS_DSP", "1")
  assert driving_directory("SIGNS") == tmp_path


def test_developer_toggles_select_bundled_models(monkeypatch):
  for name in ("STARPILOT_DRIVING_DSP_DIR", "STARPILOT_SIGNS_DSP"):
    monkeypatch.delenv(name, raising=False)
  params = SimpleNamespace(get_bool=lambda key: key == "SignReaderOnDSP")
  assert driving_directory("SIGNS", params) == BUNDLED_DIRECTORY
  assert (BUNDLED_DIRECTORY / "vision_runner").is_file()


def scores(peak=0.0):
  output = np.zeros((1, 5, 8), dtype=np.float32)
  output[0, 4, 3] = peak
  return output


def net_mock(peak=0.0):
  net = Mock()
  net.forward.return_value = scores(peak)
  return net


@pytest.mark.parametrize("during_load", [True, False])
def test_same_input_and_output_selection_on_failure(during_load):
  cpu, worker = net_mock(), Mock()
  session = DrivingSignNetworks(Path("/unused"))
  future = Future()
  net = FallbackNet(cpu, future, session)
  blob = np.zeros((1, 3, 2, 2), dtype=np.float32)
  net.setInput(blob)
  outputs = ["stop/output0"]
  assert net.forward(outputs) is cpu.forward.return_value
  if during_load:
    future.set_exception(OSError("load failed"))
  else:
    future.set_result(worker)
    worker.forward.side_effect = TimeoutError("worker timed out")
  assert net.forward(outputs) is cpu.forward.return_value
  assert session.failed
  assert cpu.setInput.call_args.args[0] is blob
  cpu.forward.assert_called_with(outputs)
  assert net.forward(outputs) is cpu.forward.return_value
  assert worker.forward.call_count == int(not during_load)
  session.executor.shutdown()


class FakeCore:
  def __init__(self, net, speed_enabled=True):
    self.net = SimpleNamespace(net=net)
    self.speed_enabled = speed_enabled
    self.latest_detector_proposal = None
    self._stop_ready_callback = None
    self.reads = []

  def infer(self, frame):
    self.net.net.setInput(frame)
    self.net.net.forward()
    return self.reads.pop(0) if self.reads else None


def ready(worker):
  future = Future()
  future.set_result(worker)
  return future


def test_install_uses_cpu_while_loading_and_retires_previous_mode(monkeypatch, tmp_path):
  release = Event()
  invocations = []
  def load(key, decoder):
    assert release.wait(3)
    worker = Mock()
    worker.forward.return_value = np.zeros((1, 5, 4), dtype=np.float32)
    invocations.append((key, decoder, worker))
    return worker

  session = DrivingSignNetworks(tmp_path)
  monkeypatch.setattr(session, "_load", load)
  cpu = net_mock()
  core = FakeCore(cpu)
  try:
    session.install(core)
    core.net.net.setInput("frame")
    assert core.net.net.forward() is cpu.forward.return_value
    release.set()
    for future in session.pending:
      future.result(timeout=3)
    assert core.net.net.forward() is invocations[0][2].forward.return_value
    core.speed_enabled = False
    session.install(core)
    assert core.net.net.cpu is cpu
    for future in session.pending:
      future.result(timeout=3)
    assert [(key, decoder) for key, decoder, _ in invocations] == [("detector", "decoder"), ("stop_detector", "stop_decoder")]
    invocations[0][2].close.assert_called_once()
  finally:
    release.set()
    session.close()
    session.executor.shutdown()


@pytest.mark.parametrize("peak", [0.49, 0.5])
def test_possible_signs_rerun_the_region_and_rest_of_frame_on_cpu(peak):
  session = DrivingSignNetworks(Path("/unused"))
  cpu, worker = net_mock(), Mock()
  worker.forward.return_value = [scores(peak), np.zeros((1, 1, 4), dtype=np.float32)]
  net = FallbackNet(cpu, ready(worker), session)
  net.begin_frame()
  net.setInput("region 1")
  first = net.forward(["output0", "tiny/scores"])
  net.setInput("region 2")
  net.forward(["output0", "tiny/scores"])
  if peak < CONFIRM_SCORE:
    assert first is worker.forward.return_value and net.used_dsp and worker.forward.call_count == 2
    cpu.forward.assert_not_called()
  else:
    assert first is cpu.forward.return_value and worker.forward.call_count == 1
    assert [c.args[0] for c in cpu.setInput.call_args_list] == ["region 1", "region 2"]
  session.executor.shutdown()


def test_speed_read_from_dsp_frame_is_repeated_on_cpu(tmp_path, monkeypatch):
  session = DrivingSignNetworks(tmp_path)
  worker = Mock()
  worker.forward.return_value = np.zeros((1, 5, 4), dtype=np.float32)
  monkeypatch.setattr(session, "_load", lambda key, decoder: worker)
  cpu = net_mock()
  core = FakeCore(cpu)
  callback = Mock()
  core._stop_ready_callback = callback
  core.latest_detector_proposal = "before"
  try:
    session.install(core)
    session.pending[0].result(timeout=3)
    core.reads = ["dsp read", "cpu read"]
    assert core.infer("frame") == "cpu read"
    assert worker.forward.call_count == 1 and cpu.forward.call_count == 1
    assert core._stop_ready_callback is callback
  finally:
    session.close()
    session.executor.shutdown()


def test_cpu_holds_while_a_sign_is_in_view_then_returns_to_dsp(tmp_path, monkeypatch):
  session = DrivingSignNetworks(tmp_path)
  worker, cpu = Mock(), Mock()
  worker.forward.side_effect = [scores(0.6), scores(0.0)]
  cpu.forward.side_effect = [scores(0.6), scores(0.6)] + [scores(0.0)] * CPU_HOLD_FRAMES
  monkeypatch.setattr(session, "_load", lambda key, decoder: worker)
  core = FakeCore(cpu)
  try:
    session.install(core)
    session.pending[0].result(timeout=3)
    for _ in range(2 + CPU_HOLD_FRAMES):
      core.infer("frame")
    assert worker.forward.call_count == 1 and cpu.forward.call_count == 2 + CPU_HOLD_FRAMES
    core.infer("frame")
    assert worker.forward.call_count == 2 and cpu.forward.call_count == 2 + CPU_HOLD_FRAMES
  finally:
    session.close()
    session.executor.shutdown()


def test_install_rejects_unpinned_manifest_without_losing_cpu(tmp_path):
  assets = tmp_path / "signs"
  assets.mkdir()
  (assets / "manifest.json").write_text("{}")
  session = DrivingSignNetworks(tmp_path)
  cpu = net_mock()
  core = FakeCore(cpu, speed_enabled=False)
  try:
    session.install(core)
    with pytest.raises(ValueError, match="manifest"):
      session.pending[0].result(timeout=2)
    core.net.net.setInput("current image")
    assert core.net.net.forward("boxes") is cpu.forward.return_value
    assert session.failed
    cpu.setInput.assert_called_once_with("current image")
  finally:
    session.close()
    session.executor.shutdown()
