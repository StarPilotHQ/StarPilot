from concurrent.futures import Future
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from openpilot.starpilot.speed_limits.vision.dsp import DrivingSignNetworks, FallbackNet
from openpilot.starpilot.vision_dsp import BUNDLED_DIRECTORY, driving_directory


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


@pytest.mark.parametrize("during_load", [True, False])
def test_same_input_and_output_selection_on_failure(during_load):
  cpu, worker = Mock(), Mock()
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


def test_install_uses_cpu_while_loading_and_retires_previous_mode(monkeypatch, tmp_path):
  release = Event()
  invocations = []
  def load(key, decoder):
    assert release.wait(3)
    worker = Mock()
    invocations.append((key, worker))
    return worker

  session = DrivingSignNetworks(tmp_path)
  monkeypatch.setattr(session, "_load", load)
  cpu = Mock()
  core = SimpleNamespace(net=SimpleNamespace(net=cpu), classifier_net=Mock(), speed_enabled=True,
                         _stop_face_filter=SimpleNamespace(net=Mock()), _speed_face_filter=SimpleNamespace(net=Mock()))
  try:
    session.install(core)
    core.net.net.setInput("frame")
    assert core.net.net.forward() is cpu.forward.return_value
    release.set()
    for future in session.pending:
      future.result(timeout=3)
    assert core.net.net.forward() is invocations[0][1].forward.return_value
    assert core._speed_face_filter.net is core._stop_face_filter.net
    core.speed_enabled = False
    core.classifier_net = core._speed_face_filter = None
    core.net = SimpleNamespace(net=Mock())
    session.install(core)
    for future in session.pending:
      future.result(timeout=3)
    assert [key for key, _ in invocations] == ["detector", "classifier", "identity", "stop_detector", "identity"]
    for _, retired in invocations[:3]:
      retired.close.assert_called_once()
  finally:
    release.set()
    session.close()
    session.executor.shutdown()


def test_install_rejects_unpinned_manifest_without_losing_cpu(tmp_path):
  assets = tmp_path / "signs"
  assets.mkdir()
  (assets / "manifest.json").write_text("{}")
  session = DrivingSignNetworks(tmp_path)
  cpu = Mock()
  core = SimpleNamespace(speed_enabled=False, net=SimpleNamespace(net=cpu), classifier_net=None,
                         _stop_face_filter=SimpleNamespace(net=Mock()), _speed_face_filter=None)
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
