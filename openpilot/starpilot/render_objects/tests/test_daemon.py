import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from openpilot.starpilot.render_objects import daemon

ROOT = Path(__file__).resolve().parents[4]


def _device(thermal="ok", memory=40, cpu=(20, 20, 20, 20)):
  return SimpleNamespace(thermalStatus=thermal, memoryUsagePercent=memory, cpuUsagePercent=list(cpu))


def test_heat_memory_busy_cores_and_frame_drops_pause_it():
  s = daemon.Shedder()
  assert s.check(_device(), SimpleNamespace(frameDropPerc=0.0)) == ""
  assert s.check(_device(thermal="overheated"), None) == "thermal"
  assert s.check(_device(memory=90), None) == "memory"
  assert s.check(_device(cpu=(90, 95, 90, 10)), None) == "cpu"
  assert s.check(_device(cpu=(10, 10, 10, 100, 100, 100, 100, 100)), None) == "", 'only the little cores it runs on count'
  assert s.check(None, SimpleNamespace(frameDropPerc=2.0)) == "frame_drops"


def test_a_slower_driving_model_pauses_it():
  s = daemon.Shedder()
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.model_sample(frame, 0.038, inferring=False)
  assert s.baseline == pytest.approx(0.038)
  for frame in range(1000, 1000 + daemon.EXEC_WINDOW):
    s.model_sample(frame, 0.039, inferring=True)
  assert not s.model_slowed(), '1 ms is within the noise'
  for frame in range(2000, 2000 + daemon.EXEC_WINDOW):
    s.model_sample(frame, 0.046, inferring=True)
  assert s.check(None, None) == "model_slower"


def test_one_slow_driving_model_frame_turns_it_off_for_the_drive():
  s = daemon.Shedder()
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.model_sample(frame, 0.038, inferring=False)
  for frame in range(1000, 1100):
    s.model_sample(frame, 0.039, inferring=True)
  s.model_sample(1100, 0.047, inferring=True)
  assert s.check(None, None) == "", 'the 47 ms peaks seen while driving without it'
  s.model_sample(2000, 0.061, inferring=True)
  assert s.check(None, None) == "model_spike"
  s.shed("model_spike")
  assert s.off_for_drive and s.paused()


def test_a_slower_driver_monitoring_model_pauses_it():
  s = daemon.Shedder()
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.dm_sample(frame, 0.024, inferring=False)
  for frame in range(1000, 1000 + daemon.EXEC_WINDOW):
    s.dm_sample(frame, 0.025, inferring=True)
  assert s.check(None, None) == ""
  for frame in range(2000, 2000 + daemon.EXEC_WINDOW):
    s.dm_sample(frame, 0.031, inferring=True)
  assert s.check(None, None) == "dm_slower"
  s.shed("dm_slower")
  assert s.check(None, None) == "", 'a pause starts a fresh window'


def test_three_pauses_in_ten_minutes_turn_it_off_for_the_drive():
  now = [0.0]
  s = daemon.Shedder(clock=lambda: now[0])
  s.shed("cpu")
  assert s.paused() and not s.off_for_drive
  now[0] += daemon.SHED_S + 1
  assert not s.paused()
  now[0] += daemon.SHED_WINDOW_S
  s.shed("cpu")
  now[0] += 40
  s.shed("cpu")
  assert not s.off_for_drive, 'the first pause is outside the window'
  now[0] += 40
  s.shed("thermal")
  assert s.off_for_drive and s.paused()


def test_it_runs_at_most_twice_a_second_and_a_third_busy():
  assert daemon.interval(0.05) == daemon.MIN_INTERVAL_S == 0.5
  assert daemon.interval(0.3) == pytest.approx(0.9)


def test_it_needs_the_setting_and_the_chestnut(monkeypatch):
  from openpilot.starpilot.ui import render_objects as setting
  monkeypatch.setattr(setting, 'saved', lambda params: True)
  assert daemon.allowed(SimpleNamespace(get_bool=lambda key: key == "ChestnutActive"))
  assert not daemon.allowed(SimpleNamespace(get_bool=lambda key: False))
  monkeypatch.setattr(setting, 'saved', lambda params: False)
  assert not daemon.allowed(SimpleNamespace(get_bool=lambda key: True))


def test_the_detector_asks_for_the_lowest_gpu_priority():
  assert daemon.GPU_PRIORITY == 15
  assert 'os.environ["QCOM_PRIORITY"] = str(GPU_PRIORITY)' in Path(daemon.__file__).read_text()


def test_the_shipped_artifact_matches_its_receipt():
  receipt = json.loads(daemon.RECEIPT.read_text())
  assert daemon.verified_model().name == receipt["artifact"]
  assert hashlib.sha256((daemon.ASSETS / receipt["artifact"]).read_bytes()).hexdigest() == receipt["artifact_sha256"]
  assert receipt["classes"] == ["vehicle", "person", "cyclist", "traffic_light", "stop_sign", "hydrant"]


def test_a_tampered_artifact_is_refused(tmp_path, monkeypatch):
  (tmp_path / "x.pkl").write_bytes(b"other")
  (tmp_path / "receipt.json").write_text(json.dumps({"artifact": "x.pkl", "artifact_sha256": "0" * 64}))
  monkeypatch.setattr(daemon, 'ASSETS', tmp_path)
  monkeypatch.setattr(daemon, 'RECEIPT', tmp_path / "receipt.json")
  with pytest.raises(ValueError):
    daemon.verified_model()


def test_nothing_that_drives_the_car_reads_the_detector():
  out = subprocess.run(["git", "grep", "-l", "-e", "render_objects", "--", "*.py"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
  users = {p for p in out.split() if "/tests/" not in p and not p.startswith("openpilot/starpilot/render_objects/")}
  assert users <= {
    "openpilot/system/manager/process_config.py",
    "openpilot/selfdrive/ui/onroad/birds_eye_objects.py",
    "openpilot/selfdrive/ui/onroad/birds_eye_renderer.py",
    "openpilot/starpilot/ui/appearance_owner.py",
    "openpilot/starpilot/ui/onroad_customization.py",
    "openpilot/starpilot/ui/render_objects.py",
    "openpilot/starpilot/galaxy/settings.py",
  }, users
