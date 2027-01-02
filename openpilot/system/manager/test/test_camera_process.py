from unittest.mock import Mock, patch

import pytest

from openpilot.starpilot.galaxy import camera_request
from openpilot.starpilot.sentry_mode.preferences import Preferences
from openpilot.system.manager import process, process_config

ROAD, CABIN = {"DISABLE_ROAD": "1"}, {"DISABLE_DRIVER": "1"}


class Child:
  def __init__(self, name, target, args):
    self.name, self.args, self.pid, self.exitcode = name, args, 123, None

  def start(self):
    self.log.append(("start", self.name, self.args[3] if len(self.args) > 3 else None))


@pytest.fixture
def manager():
  log, off = [], [ROAD]
  Child.log = log

  def join(child, timeout):
    log.append(("dead", child.name))
    child.exitcode = 0

  def run(*started):
    return started[0]

  def camera(name, should_run):
    return process.CameraProcess(name, ".", ["unused"], should_run, lambda started, *_: {} if started else off[0])

  procs = {p.name: p for p in (process.NativeProcess("encoderd", ".", ["unused"], run), camera("stream_encoderd", lambda started, *_: not started),
                               camera("camerad", lambda *_: True), process.PythonProcess("modeld", "unused", run))}
  with patch.object(process, "Process", Child), patch.object(process, "join_process", join), patch.object(process.os, "kill"), \
       patch.object(process.os, "getpgid", return_value=0), patch.object(process, "cloudlog"):
    yield procs, log, off, lambda started: process.ensure_running(procs.values(), started, Mock(), None)


@pytest.mark.parametrize("already_stopping", [False, True])
def test_reduced_cameras_are_gone_before_anything_starts_onroad(manager, already_stopping):
  procs, log, _, step = manager
  step(False)
  assert ("start", "camerad", ROAD) in log
  if already_stopping:
    procs["camerad"].stop(block=False)
  log.clear()
  step(True)
  assert log[0] == ("dead", "camerad")
  assert ("start", "camerad", {}) in log and {entry[1] for entry in log[1:]} == {"encoderd", "camerad", "modeld"}


def test_both_camera_processes_restart_only_when_the_set_changes(manager):
  _, log, off, step = manager
  step(False)
  log.clear()
  step(False)
  assert not log
  for wanted in ({}, ROAD, ROAD | CABIN):
    off[0] = wanted
    step(False)
    assert log == [("dead", "stream_encoderd"), ("dead", "camerad"), ("start", "stream_encoderd", wanted), ("start", "camerad", wanted)]
    log.clear()


def test_only_parked_sentry_video_turns_cameras_off():
  wanted = set()
  with patch.object(process_config, "driverview", side_effect=lambda started, *_: started) as view, \
       patch.object(process_config, "sentry_requested", return_value=True) as lease, \
       patch.object(process_config, "camera_wanted", side_effect=lambda camera: camera in wanted), \
       patch.object(process_config, "read_preferences") as read:
    def off(started=False):
      return process_config.cameras_off(started, Mock(), None)

    read.return_value.preferences = Preferences(True, live=True, cabin=True)
    assert off() == ROAD and off(True) == {}
    read.return_value.preferences = Preferences(True, live=True)
    assert off() == ROAD | CABIN
    wanted.add("cabin")
    assert off() == ROAD
    wanted.add("narrow")
    assert off() == {}
    wanted.clear()
    read.return_value.valid = False
    assert off() == {}
    read.return_value.valid = True
    lease.return_value = False
    assert off() == {}
    lease.return_value = True
    view.side_effect = lambda *_: True
    assert off() == {}


def test_camera_requests_expire(tmp_path):
  path = tmp_path / "private" / "camera"
  assert not camera_request.camera_wanted("narrow", path=path)
  camera_request.request_camera("wide", clock=lambda: 100, path=path)
  assert not path.exists()
  camera_request.request_camera("narrow", clock=lambda: 100, path=path)
  assert camera_request.camera_wanted("narrow", clock=lambda: 101, path=path)
  assert not camera_request.camera_wanted("narrow", clock=lambda: 100 + camera_request.CAMERA_TTL_NS, path=path)


def test_launcher_passes_the_set_only_to_the_child():
  with patch.dict(process.os.environ, clear=False), patch.object(process.os, "chdir"), patch.object(process.os, "execvp") as run:
    process.nativelauncher(["./camerad"], ".", "camerad", ROAD)
    assert process.os.environ["DISABLE_ROAD"] == "1"
    run.assert_called_once_with("./camerad", ["./camerad"])
  assert "DISABLE_ROAD" not in process.os.environ
