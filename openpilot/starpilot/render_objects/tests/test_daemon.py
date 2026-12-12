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
  assert s.check(_device(cpu=(10, 10, 10, 100, 100, 100, 100, 100)), None) == "", 'only the little cores it runs on count'
  assert s.check(None, SimpleNamespace(frameDropPerc=2.0)) == "frame_drops"


def test_only_little_cores_held_over_95_for_10_s_pause_it():
  now = [0.0]
  s = daemon.Shedder(clock=lambda: now[0])
  busy = _device(cpu=(97, 98, 96, 10))
  assert s.check(_device(cpu=(92, 93, 94, 10)), None) == "", 'the 92% the 3d view keeps them at'
  assert s.check(busy, None) == ""
  now[0] += 9.0
  assert s.check(busy, None) == ""
  assert s.check(_device(cpu=(90, 90, 90, 10)), None) == "", 'a dip starts the hold again'
  now[0] += 1.0
  assert s.check(busy, None) == ""
  now[0] += daemon.CPU_HOLD_S
  assert s.check(busy, None) == "cpu"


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
  assert s.readings(None, None)["model_peak_ms"] == 61.0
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


def test_it_runs_a_few_short_pieces_right_after_driver_monitoring():
  assert daemon.PIECES_PER_FRAME <= 4
  longest = max(p["median_ms"] for p in json.loads(daemon.RECEIPT.read_text())["pieces"])
  # driver monitoring ends about 25 ms into a 50 ms frame; the last piece starts inside the window and ends by 50 ms
  assert daemon.GPU_WINDOW_S * 1000 + longest <= 25.0


def test_objects_are_carried_from_their_frame_to_now_like_the_render_moves_them():
  from openpilot.starpilot.render_objects.memory import ObjectMemory, Remembered
  ego, mem = daemon.EgoMotion(10.0), ObjectMemory()
  mem.objects.append(Remembered(4, 30.0, 2.0, 0.9, 10.0, 10.0, rx=30.0, ry=2.0))
  mem.advance(10.0, 15.0, 0.2)
  for t in (10.1, 10.2, 10.35):
    ego.advance(t, 15.0, 0.2)
    mem.advance(t, 15.0, 0.2)
  x, y = ego.apply(30.0, 2.0)
  assert (x, y) == pytest.approx((mem.objects[0].x, mem.objects[0].y))
  assert x == pytest.approx(30.0 - 15.0 * 0.35, abs=0.3)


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


def test_the_shipped_pieces_match_their_receipt():
  receipt = json.loads(daemon.RECEIPT.read_text())
  pieces = daemon.verified_pieces()
  assert [p.name for p, _ in pieces] == [p["file"] for p in receipt["pieces"]]
  for piece in receipt["pieces"]:
    assert hashlib.sha256((daemon.ASSETS / piece["file"]).read_bytes()).hexdigest() == piece["sha256"]
  assert receipt["classes"] == ["vehicle", "person", "cyclist", "traffic_light", "stop_sign", "hydrant"]
  shipped = {p.name for p in daemon.ASSETS.iterdir()} - {"receipt.json"}
  assert shipped == {p["file"] for p in receipt["pieces"]}, 'no stale artifact left beside the pieces'
  produced = {receipt["input"]}
  for piece in receipt["pieces"]:
    assert set(piece["inputs"]) <= produced, piece["file"]
    produced |= set(piece["outputs"])
  assert {"cls", "reg"} <= produced


def test_a_tampered_piece_is_refused(tmp_path, monkeypatch):
  (tmp_path / "a.pkl").write_bytes(b"one")
  (tmp_path / "b.pkl").write_bytes(b"other")
  good = hashlib.sha256(b"one").hexdigest()
  (tmp_path / "receipt.json").write_text(json.dumps({"pieces": [{"file": "a.pkl", "sha256": good, "inputs": ["x"]},
                                                                {"file": "b.pkl", "sha256": "0" * 64, "inputs": ["y"]}]}))
  monkeypatch.setattr(daemon, 'ASSETS', tmp_path)
  monkeypatch.setattr(daemon, 'RECEIPT', tmp_path / "receipt.json")
  with pytest.raises(ValueError):
    daemon.verified_pieces()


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


def test_pause_readings_name_what_was_measured():
  s = daemon.Shedder()
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.model_sample(frame, 0.020, False)
  for frame in range(daemon.EXEC_BASELINE_SAMPLES, daemon.EXEC_BASELINE_SAMPLES + 10):
    s.model_sample(frame, 0.030, True)
  out = s.readings(_device(thermal="overheated", memory=70, cpu=(30, 60, 90, 0)), SimpleNamespace(frameDropPerc=1.234))
  assert out == {"model_ms": 30.0, "model_peak_ms": 30.0, "model_base_ms": 20.0, "dm_ms": None, "dm_base_ms": None, "thermal": "overheated",
                 "memory_pct": 70, "little_cpu_pct": 60, "frame_drop_pct": 1.23}
  assert daemon.Shedder().readings(None, None) == {"model_ms": None, "model_base_ms": None, "dm_ms": None, "dm_base_ms": None}


def test_run_stats_summarize_a_window():
  stats = daemon.RunStats(0.0, interval=60.0)
  for run_s, objects in ((0.05, 2), (0.06, 5), (0.20, 0)):
    stats.run(run_s, objects, run_s + 0.25)
  stats.stale = 4
  stats.paused_s = 12.4
  assert stats.report(59.0) is None
  assert stats.report(60.0) == {"window_s": 60, "runs": 3, "stale_frames": 4, "paused_s": 12, "objects_max": 5,
                                "objects_mean": 2.3, "run_ms_p50": 60.0, "run_ms_max": 200.0, "age_ms_p50": 310.0, "age_ms_max": 450.0}
  assert stats.runs == [] and stats.started == 60.0
  assert stats.report(120.0)["run_ms_p50"] is None


def test_detector_waits_for_both_clean_baselines():
  s = daemon.Shedder()
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.model_sample(frame, 0.038, False)
    assert not s.ready()
    s.dm_sample(frame, 0.026, False)
  assert s.ready()
  s.model_sample(1000, 0.056, True)
  assert s.check(None, None) == "model_spike"


def test_driver_monitoring_readings_are_bounded_and_do_not_reset_guard():
  s = daemon.Shedder()
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.dm_sample(frame, 0.015, False)
  for frame in range(1000, 1100):
    s.dm_sample(frame, 0.027 if frame % 3 == 0 else 0.015, False)
  assert s.check(None, None) == "dm_slower"
  row = s.readings(None, None)
  assert row["dm_samples"] == 100 and row["dm_over"] == 33
  assert row["dm_p50_ms"] == 15 and row["dm_p95_ms"] == row["dm_peak_ms"] == 27
  assert s.check(None, None) == "dm_slower"
  s.shed("dm_slower")
  assert "dm_samples" not in s.readings(None, None)
