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


def test_heat_memory_busy_cores_and_frame_drops_pause_it(monkeypatch):
  monkeypatch.setattr(daemon, "_detector_cores", lambda: (4, 5))
  s = daemon.Shedder()
  assert s.check(_device(), SimpleNamespace(frameDropPerc=0.0)) == ""
  assert s.check(_device(thermal="overheated"), None) == "thermal"
  assert s.check(_device(memory=90), None) == "memory"
  assert s.check(_device(cpu=(100, 100, 100, 100, 10, 10, 100, 100)), None) == "", 'only the cores it runs on count'
  assert s.check(None, SimpleNamespace(frameDropPerc=2.0)) == "frame_drops"


def test_its_own_cores_held_over_95_for_10_s_pause_it(monkeypatch):
  monkeypatch.setattr(daemon, "_detector_cores", lambda: (1, 2))
  now = [0.0]
  s = daemon.Shedder(clock=lambda: now[0])
  busy = _device(cpu=(10, 98, 96, 10))
  assert s.check(_device(cpu=(99, 93, 94, 10)), None) == "", 'the 92% the 3d view keeps them at'
  assert s.check(busy, None) == ""
  now[0] += 9.0
  assert s.check(busy, None) == ""
  assert s.check(_device(cpu=(99, 90, 90, 10)), None) == "", 'a dip starts the hold again'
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


def test_single_driving_model_peaks_do_not_pause_it():
  now = [0.0]
  s = daemon.Shedder(clock=lambda: now[0])
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.model_sample(frame, 0.0388, inferring=False)
  for frame in range(1000, 1100):
    s.model_sample(frame, 0.0395, inferring=True)
  for frame in range(1100, 1501):
    s.model_sample(frame, 0.0609 if frame in (1100, 1300, 1500) else 0.0395, inferring=True)
  assert s.check(None, None) == "", 'the 12-15 drive: one 54-61 ms frame every two minutes, mean 39.5 vs 38.8'
  assert s.readings(None, None)["model_peak_ms"] == 60.9


def test_clustered_or_large_driving_model_spikes_pause_it_briefly_and_never_end_the_drive():
  now = [0.0]
  s = daemon.Shedder(clock=lambda: now[0])
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.model_sample(frame, 0.038, inferring=False)
  frame = 1000
  for _ in range(daemon.SPIKE_COUNT):
    s.model_sample(frame, 0.055, inferring=True)
    frame += 10
  assert s.check(None, None) == "model_spike"
  waits = []
  for _ in range(5):
    s.shed("model_spike")
    waits.append(s.pause_s)
    assert s.paused() and not s.off_for_drive
    assert s.check(None, None) == "", 'a pause starts a fresh window'
    now[0] += s.pause_s + 1
    assert not s.paused()
  assert waits == [10, 20, 40, 60, 60]
  s.model_sample(frame + 1000, 0.038 + daemon.EXEC_HARD_S + 0.001, inferring=True)
  assert s.check(None, None) == "model_spike", 'one frame far over the baseline still pauses it at once'


def test_late_monitoring_wins_over_a_model_spike():
  s = daemon.Shedder()
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.model_sample(frame, 0.038, inferring=False)
    s.dm_sample(frame, 0.015, inferring=False)
  s.model_sample(1000, 0.038 + daemon.EXEC_HARD_S + 0.001, inferring=True)
  s.dm_sample(1000, daemon.DM_LATE_S + 0.001, inferring=True)
  assert s.check(None, None) == "dm_late"


def test_spikes_far_apart_age_out_of_the_window():
  s = daemon.Shedder()
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.model_sample(frame, 0.038, inferring=False)
  frame = 1000
  for i in range(daemon.SPIKE_COUNT * 3):
    s.model_sample(frame, 0.055 if i % 3 == 0 else 0.039, inferring=True)
    frame += 1
    for _ in range(daemon.SPIKE_FRAMES // 2):
      s.model_sample(frame, 0.039, inferring=True)
      frame += 1
  assert s.check(None, None) == ""


def test_spikes_with_the_detector_off_are_counted():
  s = daemon.Shedder()
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.model_sample(frame, 0.038, inferring=False)
  s.model_sample(500, 0.0565, inferring=False)
  s.model_sample(500, 0.0565, inferring=False)
  s.model_sample(501, 0.040, inferring=False)
  assert s.check(None, None) == ""
  assert s.readings(None, None)["model_spikes_detector_off"] == 1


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


def test_pauses_back_off_and_only_repeated_late_monitoring_ends_the_drive():
  now = [0.0]
  s = daemon.Shedder(clock=lambda: now[0])
  waits = []
  for reason in ("cpu", "dm_slower", "thermal", "cpu", "memory"):
    s.shed(reason)
    waits.append(s.pause_s)
    assert s.paused() and not s.off_for_drive
    now[0] += s.pause_s + 1
    assert not s.paused()
  assert waits == [30, 60, 120, 240, 300]
  now[0] += daemon.SHED_WINDOW_S + 1
  s.shed("dm_late")
  assert s.pause_s == daemon.SHED_S, 'old pauses age out'
  now[0] += 40
  s.shed("dm_late")
  now[0] += 70
  assert not s.off_for_drive
  s.shed("dm_late")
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
  if receipt.get("output") == "packed":
    assert receipt["shape"] == [1, 5040, 16]
    assert receipt["pieces"][-1]["outputs"] == ["packed"]
    assert "packed" in produced
    assert hashlib.sha256((daemon.ROOT / "starpilot/assets/render_encoder/nv12_area.so").read_bytes()).hexdigest() == receipt["encoder_sha256"]
  else:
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
    "openpilot/starpilot/system/starport/view.py",
  }, users


def test_pause_readings_name_what_was_measured(monkeypatch):
  monkeypatch.setattr(daemon, "_detector_cores", lambda: (1, 2))
  s = daemon.Shedder()
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.model_sample(frame, 0.020, False)
  for frame in range(daemon.EXEC_BASELINE_SAMPLES, daemon.EXEC_BASELINE_SAMPLES + 10):
    s.model_sample(frame, 0.030, True)
  out = s.readings(_device(thermal="overheated", memory=70, cpu=(30, 60, 90, 0)), SimpleNamespace(frameDropPerc=1.234))
  assert out == {"model_ms": 30.0, "model_peak_ms": 30.0, "model_base_ms": 20.0, "dm_ms": None, "dm_base_ms": None, "thermal": "overheated",
                 "memory_pct": 70, "little_cpu_pct": 60, "detector_cpu_pct": 75, "frame_drop_pct": 1.23}
  assert daemon.Shedder().readings(None, None) == {"model_ms": None, "model_base_ms": None, "dm_ms": None, "dm_base_ms": None}


def test_run_stats_summarize_a_window():
  stats = daemon.RunStats(0.0, interval=60.0)
  for run_s, objects in ((0.05, 2), (0.06, 5), (0.20, 0)):
    stats.run(run_s, objects, run_s + 0.25)
  stats.stale = 4
  stats.paused_s = 12.4
  assert stats.report(59.0) is None
  assert stats.report(60.0) == {"window_s": 60, "runs": 3, "stale_frames": 4, "phone_frames": 0, "paused_s": 12, "objects_max": 5,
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
  s.model_sample(1000, 0.038 + daemon.EXEC_HARD_S + 0.001, True)
  assert s.check(None, None) == "model_spike"


def test_driver_monitoring_readings_are_bounded_and_do_not_reset_guard():
  s = daemon.Shedder()
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.dm_sample(frame, 0.015, False)
  for frame in range(1000, 1100):
    s.dm_sample(frame, 0.027 if frame % 3 == 0 else 0.015, True)
  assert s.check(None, None) == "", 'a slow third with the usual frames unchanged'
  for frame in range(1100, 1200):
    s.dm_sample(frame, 0.027 if frame % 3 == 0 else 0.018, True)
  assert s.check(None, None) == "dm_slower"
  row = s.readings(None, None)
  assert row["dm_samples"] == 100 and row["dm_over"] == 100
  assert row["dm_p50_ms"] == 18 and row["dm_p95_ms"] == row["dm_peak_ms"] == 27
  assert s.check(None, None) == "dm_slower"
  s.shed("dm_slower")
  assert "dm_samples" not in s.readings(None, None)


@pytest.mark.parametrize("viewing", [None, False, True])
@pytest.mark.parametrize("ready", [False, True])
@pytest.mark.parametrize("pending", [None, object()])
@pytest.mark.parametrize("dm_done", [False, True])
def test_display_poll(viewing, ready, pending, dm_done):
  delay = daemon._poll_timeout(pending, dm_done, viewing, ready)
  if not viewing or not ready or (pending is not None and not dm_done):
    assert delay == 20
  else:
    assert delay == 0


def test_display_packet_tamper(tmp_path, monkeypatch):
  import shutil
  assets = tmp_path / "assets"
  shutil.copytree(daemon.ASSETS, assets)
  monkeypatch.setattr(daemon, "ASSETS", assets)
  monkeypatch.setattr(daemon, "RECEIPT", assets / "receipt.json")
  path, _ = daemon.verified_pieces()[-1]
  path.write_bytes(b"changed")
  with pytest.raises(ValueError, match="artifact"):
    daemon.verified_pieces()


def test_camera_snapshot_keeps_owned_planes_and_drops_recycled_buffers():
  from types import SimpleNamespace
  data = bytearray(range(24))
  packet = SimpleNamespace(data=data, frame_id=7)
  waits = []
  def recv(timeout):
    waits.append(timeout)
    return packet
  client = SimpleNamespace(recv=recv, frame_id=7, timestamp_eof=123,
                           width=4, height=2, stride=8, uv_offset=16)
  y, uv, frame, eof = daemon._frame(client, immediate=True)
  data[:] = bytes(24)
  assert frame == 7 and eof == 123
  assert y.tolist() == [[0,1,2,3],[8,9,10,11]]
  assert uv.tolist() == [[[16,17],[18,19]]]
  packet.frame_id = 8
  assert daemon._frame(client) is None
  class Reused:
    frame_id = property(lambda self: next(ids))
  ids = iter([7,8])
  packet = Reused()
  packet.data = data
  assert daemon._frame(client, immediate=True) is None
  packet = None
  assert daemon._frame(client, immediate=True) is None
  assert waits == [0,100,0,0]


def test_one_refresh_only_when_old_with_slack(monkeypatch):
  from types import SimpleNamespace
  now = 100_000_000
  monkeypatch.setattr(daemon.time, "monotonic_ns", lambda: now)
  for age, slack, mode, expected in [(49,9,"fresh",2),(48,10,"skip",1),(60,8,"skip",1),
                                      (65,12,"timeout",1),(65,12,"disconnect",None),
                                      (65,12,"older",None),(65,12,"recycled",None)]:
    waits = []
    packet = SimpleNamespace(data=bytes(6),frame_id=1)
    def recv(ms):
      waits.append(ms)
      if ms == 0:
        return packet
      if mode in ("fresh","older"):
        client.frame_id = 2
        client.timestamp_eof += 40_000_000 if mode == "fresh" else -1
        return SimpleNamespace(data=bytes(6),frame_id=2)
      if mode == "recycled":
        packet.frame_id = 99
      return None
    client = SimpleNamespace(recv=recv,frame_id=1,timestamp_eof=now-age*1_000_000,
                             width=2,height=2,stride=2,uv_offset=4,is_connected=lambda: mode!="disconnect")
    probe = [None, 0.]
    got = daemon._frame(client,immediate=True,deadline_ns=now+slack*1_000_000, probe=probe)
    assert (probe[0] is None) == (mode == "skip")
    if mode == "fresh":
      assert probe[1] == 40.
    assert waits == ([0] if mode=="skip" else [0,2])
    assert (got[2] if got else None) == expected


def test_bounded_camera_stats_survive_log_and_window(tmp_path, monkeypatch):
  import json
  from types import SimpleNamespace
  from openpilot.starpilot.ui import view3d_log
  from openpilot.starpilot.render_objects.timings import CAP
  target = tmp_path / "view3d.jsonl"
  monkeypatch.setenv("VIEW3D_LOG_PATH", str(target))
  stats = daemon.RunStats(0.)
  p = stats.pipeline
  for i in range(2 * CAP):
    probe = [2.123, 49.99] if i % 2 else [None, 0.]
    p.pickup(1_200_000, 100_000_000, (None, None, 999, 78_000_000), probe)
    p.launch(probe, not i % 2)
    p.slot(.021, 2, .029)
    p.monitor_gap(-.003 if i == 0 else .009, 3, 5)
    p.start_slot(1., 1.027, 1.021, 1.034, 1.033, 2)
    p.result(1., 1.025, 1.027, .003, .045, 1.15, 1.155, 1.16, True)
    stats.run(.045, 5, .16)
  shed = daemon.Shedder()
  for watch in (shed.dm, shed.model):
    watch.recent.append(.027)
    watch.baseline = .016
    watch.peak = .027
  readings = shed.readings(SimpleNamespace(cpuUsagePercent=[60]*8, memoryUsagePercent=42, thermalStatus="green"),
                            SimpleNamespace(frameDropPerc=1.2))
  report = stats.report(30.)
  common = dict(**daemon.MonitorPairs().summary(), **readings, off_for_drive=False)
  view3d_log.write("detector_stats", **common, **report)
  view3d_log.write("detector_paused", **common, reason="model_spike", loaded=True,
                   view_active=True, pauses_10min=1, **p.summary())
  data = target.read_bytes().splitlines()
  assert len(data) == 2
  for line in data:
    assert len(line)+1 < view3d_log.MAX_LINE
    row = json.loads(line)
    assert row["camera_poll"] == dict(sampled=CAP, missing=0, waited=CAP//2, refreshed=CAP//2,
      launches=CAP, waited_launches=CAP//2, waited_missed=CAP//2, direct_missed=0)
    assert row["camera_ms_p50_p95_max"]["age_at_poll"] == [22.]*3
    assert row["camera_ms_p50_p95_max"]["gain"] == [50.]*3
    assert "dm_limit_ms" in row and "detector_ms_p50_p95_max" in row
  stats.pipeline.pickup(500_000, 123, None, [None, 0.])
  assert stats.report(60.)["camera_poll"]["missing"] == 1
  assert "camera_poll" not in stats.report(90.)


@pytest.mark.parametrize('piece', [0, 2, 5])
def test_expired_job_releases_runner_without_more_work(piece):
  stats = daemon.RunStats(1.)
  runner = SimpleNamespace(next=piece, pieces=range(5))
  deadline = 1. + daemon.channel.MAX_CAPTURE_AGE_S
  assert not daemon._expired_pending(runner, stats, 1., deadline)
  assert runner.next == piece
  assert daemon._expired_pending(runner, stats, 1., deadline + .001)
  assert runner.next == 5
  report = stats.report(61.)
  assert report['stale_pending'] == report['stale_frames'] == 1
  assert report['runs'] == report['stale_input'] == report['stale_result'] == 0


@pytest.mark.parametrize('delay, expected', [((1.01,), False), ((.97, 1.01), False), ((.97, 1.), True)])
def test_publish_checks_after_profile_work(monkeypatch, delay, expected):
  readings = iter(delay)
  events = []
  monkeypatch.setattr(daemon, 'time', SimpleNamespace(monotonic=lambda: next(readings)))
  monkeypatch.setattr(daemon, 'silhouettes', lambda *args: events.append('profiles'))
  monkeypatch.setattr(daemon.channel, 'publish', lambda seen, **kw: events.append(kw))
  assert daemon._publish_fresh([], SimpleNamespace(start=0., clock=.8), 3, None, [], None) is expected
  assert len(events) == (len(delay) - 1) + int(expected)
  if expected:
    assert events[-1]['stamp_ns'] == 800000000 and events[-1]['age_s'] == .8


@pytest.mark.parametrize('changed', ['none', 'packet', 'client', 'time', 'stale'])
def test_pack_checks_ownership_and_timestamp(changed):
  import numpy as np
  data = np.arange(12, dtype=np.uint8)
  buf = SimpleNamespace(frame_id=9, data=data)
  client = SimpleNamespace(width=2, height=2, stride=4, uv_offset=8, frame_id=9, num_buffers=18, recv=lambda _: buf,
                           timestamp_eof=1 if changed == 'stale' else daemon.time.monotonic_ns())
  seen = []
  def encode(y, uv, host):
    assert np.shares_memory(y, data) and np.shares_memory(uv, data)
    assert y.tolist() == [[0, 1], [4, 5]] and uv.tolist() == [[[8, 9]]]
    seen.append(True)
    if changed == 'packet':
      buf.frame_id += 1
    elif changed == 'client':
      client.frame_id += 1
    elif changed == 'time':
      client.timestamp_eof += 1
  result = daemon._frame(client, immediate=True, pack=SimpleNamespace(encoder=SimpleNamespace(encode=encode), host=None))
  assert bool(seen) == (changed != 'stale')
  if changed in ('none', 'stale'):
    assert result[:4] == (2, 2, 9, client.timestamp_eof)
    assert (result[-1] is None) == (changed == 'stale')
  else:
    assert result is None


@pytest.mark.parametrize('count', [None, 1, 4, 17, 18])
@pytest.mark.parametrize('stamp', ['fresh', 'missing', 'future'])
def test_short_ring_or_uncertain_age_retains_snapshot(count, stamp):
  import numpy as np
  data = np.arange(12, dtype=np.uint8)
  buf = SimpleNamespace(frame_id=5, data=data)
  now = daemon.time.monotonic_ns()
  eof = {'fresh': now, 'future': now + 1_000_000_000, 'missing': 0}[stamp]
  client = SimpleNamespace(width=2, height=2, stride=4, uv_offset=8, frame_id=5, recv=lambda _: buf,
                           timestamp_eof=eof, num_buffers=count)
  def encode(y, uv, host):
    if count == 18 and stamp == 'fresh':
      assert np.shares_memory(y, data) and np.shares_memory(uv, data)
    else:
      data[:] = 99
      assert y.tolist() == [[0, 1], [4, 5]] and uv.tolist() == [[[8, 9]]]
  result = daemon._frame(client, immediate=True, pack=SimpleNamespace(encoder=SimpleNamespace(encode=encode), host=None))
  assert result and result[4] is not None


def test_monitor_gap_keeps_worst_across_report_and_resets():
  stats = daemon.RunStats(0.)
  p = stats.pipeline
  assert 'dm_gap_est' not in p.summary()
  for gap in (-.003, .001, .005, .002, .008):
    p.slot(.019, 2)
    p.monitor_gap(gap, 3, 5)
  assert stats.report(61.)['dm_gap_est'] == dict(slots=5, negative=1, under5=3, min_ms=-3., first_piece=3, pieces=2)
  assert 'dm_gap_est' not in stats.pipeline.summary()


@pytest.mark.parametrize("index", range(5))
def test_expiry_before_capture_keeps_current_piece_for_next_window(monkeypatch, index):
  calls = []
  runner = object.__new__(daemon.Runner)
  runner.submission = daemon._Submission()
  runner.next = index
  runner.values = {}
  runner._device = SimpleNamespace(synchronize=lambda: calls.append('sync'))
  def invoke(*, output_buffers):
    runner.submission.check()
    calls.append(output_buffers['part'])
  runner.pieces = [(invoke, [], {'part': i}) for i in range(5)]
  monkeypatch.setattr(daemon, 'time', SimpleNamespace(monotonic_ns=lambda: 100))
  runner.submission.deadline_ns = 99
  with pytest.raises(daemon._SlotExpired):
    runner.step()
  assert not calls and runner.busy and runner.next == index
  runner.submission.deadline_ns = 101
  assert runner.step() == (index == 4)
  assert calls == [index, 'sync'] and runner.next == index + 1


def test_packed_upload_synchronizes_and_preserves_byte_order():
  calls = []
  def buffer(device):
    dev = SimpleNamespace(synchronize=lambda: calls.append(device))
    buf = SimpleNamespace(device=device, allocator=SimpleNamespace(dev=dev), is_allocated=lambda: True,
                          nbytes=6*192*320, copy_from=lambda other: calls.append('fallback'))
    buf.host = memoryview(bytearray(buf.nbytes))
    buf.get_storage = lambda: buf
    return buf
  dest, src = buffer('QCOM'), buffer('NPY')
  for step in [1, 77]:
    src.host[:] = bytes((i * step) % 256 for i in range(src.nbytes))
    assert daemon._upload(dest, src)
    assert calls == ['QCOM', 'NPY'] and dest.host == src.host
    calls.clear()
  for attr, value in [('host', None), ('device', 'CPU'), ('nbytes', 128), ('is_allocated', lambda: False)]:
    b = buffer('QCOM')
    setattr(b, attr, value)
    assert not daemon._upload(b, src)
    assert calls == ['fallback']
    calls.clear()
  def fail():
    raise RuntimeError("synchronization failed")
  src.allocator.dev.synchronize = fail
  src.host[0] = 77
  with pytest.raises(RuntimeError, match='synchronization failed'):
    daemon._upload(dest, src)
  assert dest.host[0] != 77 and calls == ['QCOM']


def test_unbound_piece_rechecks_each_deadline(monkeypatch):
  import sys
  from types import ModuleType
  from unittest.mock import Mock
  import pytest
  from openpilot.starpilot.render_objects import daemon
  tg = ModuleType('tinygrad')
  tg.Tensor = object
  engine = ModuleType('tinygrad.engine')
  engine.jit = object()
  monkeypatch.setitem(sys.modules, 'tinygrad', tg)
  monkeypatch.setitem(sys.modules, 'tinygrad.engine', engine)
  call = Mock()
  slot = daemon._Submission()
  invoke = daemon._bind_piece(call, {}, {}, slot)
  assert daemon._bind_piece(call, {}, {}) is call
  monkeypatch.setattr(daemon.time, 'monotonic_ns', lambda: 100)
  slot.deadline_ns = 99
  with pytest.raises(daemon._SlotExpired):
    invoke(output_buffers={}, images=42)
  call.assert_not_called()
  slot.deadline_ns = 101
  invoke(output_buffers={}, images=42)
  call.assert_called_once_with(output_buffers={}, images=42)


def test_stage_collection_scope_preserves_caller_on_success_expiry_and_fault():
  import gc
  from types import SimpleNamespace
  import pytest
  from openpilot.starpilot.render_objects import daemon

  original = gc.isenabled()
  try:
    for enabled in (True, False):
      for failure in (None, 'expired', 'submit', 'sync'):
        calls = []
        def run(**kwargs):
          assert not gc.isenabled()
          if failure == 'expired':
            raise daemon._SlotExpired()
          calls.append('submit')
          if failure == 'submit':
            raise RuntimeError('submit')

        def synchronize():
          assert not gc.isenabled()
          calls.append('sync')
          if failure == 'sync':
            raise RuntimeError('sync')

        runner = object.__new__(daemon.Runner)
        runner.pieces = [(run, [], {})]
        runner._device = SimpleNamespace(synchronize=synchronize)
        runner.next = 0
        (gc.enable if enabled else gc.disable)()
        if failure is None:
          assert runner.step()
        else:
          with pytest.raises(daemon._SlotExpired if failure == 'expired' else RuntimeError):
            runner.step()
        assert gc.isenabled() is enabled
        assert calls == ([] if failure == 'expired' else ['submit'] if failure == 'submit' else ['submit', 'sync'])
        assert runner.next == int(failure is None)
  finally:
    (gc.enable if original else gc.disable)()


@pytest.mark.parametrize("seen,valid,big,stamp,age,expected", [
  (False, True, True, 100, 0, 0), (True, False, True, 100, 0, 0),
  (True, True, False, 100, 0, 0), (True, True, True, 0, 0, 0),
  (True, True, True, 100, -1, 0), (True, True, True, 100, 75_000_000, 0),
  (True, True, True, 100, 74_999_999, 75_000_099), (True, True, True, 100, 0, 75_000_099)])
def test_drive_confirmation(seen, valid, big, stamp, age, expected):
  class Messages(dict):
    pass
  sm = Messages(drivingModelData=SimpleNamespace(big=big))
  sm.seen = {"drivingModelData": seen}
  sm.valid = {"drivingModelData": valid}
  sm.logMonoTime = {"drivingModelData": stamp}
  assert daemon._driving_deadline(sm, stamp + age) == expected


def test_no_display_publication_after_drive_confirmation_expires(monkeypatch):
  monkeypatch.setattr(daemon, "time", SimpleNamespace(monotonic=lambda: .2, monotonic_ns=lambda: 200000000))
  monkeypatch.setattr(daemon, "silhouettes", lambda *_: [])
  monkeypatch.setattr(daemon.channel, "publish", lambda *_a, **_kw: pytest.fail("late publication"))
  assert not daemon._publish_fresh([], SimpleNamespace(start=0., clock=.1), 2, None, [], None, drive_deadline=199999999)
  stats = daemon.RunStats(0., interval=1.)
  stats.drive_holds += 2
  assert stats.report(1.)["drive_unconfirmed_slots"] == 2
  assert "drive_unconfirmed_slots" not in stats.report(2.)


@pytest.mark.parametrize("key,limit", [("drivingModelData", 75_000_000), ("driverStateV2", 100_000_000), ("deviceState", 1_000_000_000)])
def test_detector_needs_current_health(key, limit):
  class Services(dict):
    pass
  now = 2_000_000_000
  sm = Services(drivingModelData=SimpleNamespace(big=True), driverStateV2=None, deviceState=None)
  sm.seen = dict.fromkeys(sm, True)
  sm.valid = dict.fromkeys(sm, True)
  sm.logMonoTime = dict.fromkeys(sm, now)
  assert daemon._health_deadline(sm, now) == (now + 74_999_999, "")
  reason = "driving" if key == "drivingModelData" else key
  for stamp in (0, now + 1, now - limit):
    sm.logMonoTime[key] = stamp
    assert daemon._health_deadline(sm, now) == (0, reason)
  sm.logMonoTime[key] = now - limit + 1
  assert daemon._health_deadline(sm, now) == (now, "")
  for flags in (sm.seen, sm.valid):
    flags[key] = False
    assert daemon._health_deadline(sm, now) == (0, reason)
    flags[key] = True
  sm["drivingModelData"].big = False
  assert daemon._health_deadline(sm, now) == (0, "driving")


def test_missing_health_counts_reset_without_altering_other_holds():
  stats = daemon.RunStats(0., interval=1.)
  stats.health_holds = {"driverStateV2": 5, "deviceState": 2}
  stats.drive_holds = 3
  report = stats.report(1.)
  assert report["health_holds"] == {"driverStateV2": 5, "deviceState": 2}
  assert report["drive_unconfirmed_slots"] == 3
  assert "health_holds" not in stats.report(2.)


@pytest.mark.parametrize("expiry", ["before", "fence", "fallback", "boundary"])
def test_packed_input_upload_honours_slot_through_synchronization(monkeypatch, expiry):
  ticks = [101 if expiry == "before" else 100]
  calls = []
  def sync():
    calls.append("sync")
    if expiry == "fence":
      ticks[0] += 1
  def buffer(device):
    b = SimpleNamespace(device=device, allocator=SimpleNamespace(dev=SimpleNamespace(synchronize=sync)),
                        nbytes=6*192*320, host=memoryview(bytearray(6*192*320)),
                        copy_from=lambda _: calls.append("copy"), is_allocated=lambda: True)
    b.get_storage = lambda: b
    return b
  dest, src = buffer("QCOM"), buffer("NPY")
  src.host[0] = 42
  runner = object.__new__(daemon.Runner)
  runner.student, runner.next = True, 5
  runner.name, runner.values = "images", {"images": SimpleNamespace(_buffer=lambda: dest)}
  runner._host_buffer = src
  slot = daemon._Submission()
  slot.deadline_ns = 100
  monkeypatch.setattr(daemon, 'time', SimpleNamespace(monotonic_ns=lambda: ticks[0]))
  if expiry == "fallback":
    def unavailable():
      ticks[0] += 1
      return False
    dest.is_allocated = unavailable
  if expiry != "boundary":
    with pytest.raises(daemon._SlotExpired):
      runner.start(slot)
    assert runner.next == 5 and dest.host[0] == 0
    assert calls == (["sync", "sync"] if expiry == "fence" else [])
    dest.is_allocated = lambda: True
    slot.deadline_ns = 200
  runner.start(slot)
  assert runner.next == 0 and dest.host[0] == 42


def _car_dm(s, frames, inferring, extra=0.0, early_every=3):
  for frame in frames:
    early = frame % early_every == 0
    s.dm_sample(frame, (0.027 if early else 0.0155) + extra, inferring, early)


def test_driver_monitoring_slowed_by_the_driving_model_alone_does_not_pause_it():
  s = daemon.Shedder()
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.model_sample(frame, 0.038, False)
    s.dm_sample(frame, 0.0154, False, False)
  _car_dm(s, range(1000, 1300), False)
  assert s.check(None, None) == "", 'the detector is not running'
  _car_dm(s, range(2000, 2300), True)
  assert s.check(None, None) == "", 'the same phase mix with the detector running'
  _car_dm(s, range(3000, 3300), True, extra=0.003)
  assert s.check(None, None) == "dm_slower"


def test_driver_monitoring_frames_near_the_driving_model_are_compared_with_their_own_baseline():
  s = daemon.Shedder()
  _car_dm(s, range(0, 400), False)
  assert s.dm_early.baseline == pytest.approx(0.027) and s.dm.baseline == pytest.approx(0.0155)
  for frame in range(1000, 1200):
    s.dm_sample(frame, 0.0155, True, False if frame % 3 else None)
  assert s.check(None, None) == ""
  for frame in range(2000, 2300):
    s.dm_sample(frame, 0.034 if frame % 2 else 0.0155, True, frame % 2 == 1)
  assert s.check(None, None) == "dm_slower"


def test_driver_monitoring_near_its_frame_period_pauses_it_whatever_the_phase():
  s = daemon.Shedder()
  _car_dm(s, range(0, 200), False)
  for frame in range(1000, 1060):
    s.dm_sample(frame, 0.031, True, None)
  assert s.check(None, None) == "dm_late"
  s.shed("dm_late")
  s.dm_sample(2000, 0.046, True, None)
  assert s.check(None, None) == "", 'still inside its 50 ms period'
  assert s.readings(None, None)["dm_all_peak_ms"] == 46.0
  s.dm_sample(2001, 0.051, True, None)
  assert s.check(None, None) == "dm_late"


def test_driver_monitoring_always_near_the_driving_model_still_gets_a_baseline():
  s = daemon.Shedder()
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.model_sample(frame, 0.038, False)
    s.dm_sample(frame, 0.0155, False, True)
  assert s.ready()
  for frame in range(1000, 1100):
    s.dm_sample(frame, 0.021, True, True)
  assert s.check(None, None) == "dm_slower"


def test_a_car_like_tail_in_clear_phase_frames_does_not_pause_it():
  s = daemon.Shedder()
  for frame in range(daemon.EXEC_BASELINE_SAMPLES):
    s.model_sample(frame, 0.038, False)
    s.dm_sample(frame, 0.0152, False, False)
  for frame in range(1000, 1050):
    s.dm_sample(frame, 0.0267 if frame % 5 == 0 else 0.0155, True, False)
  assert s.check(None, None) == "", 'the car at 15:20 with the detector loaded: 11 of 50 slow, median unchanged'


def test_detector_prefers_online_big_cores():
  from openpilot.starpilot.render_objects import daemon
  assert daemon._detector_cores(lambda c: True) == (4, 6)
  assert daemon._detector_cores(lambda c: c == 6) == (6,)
  assert daemon._detector_cores(lambda c: False) == (1, 2)
  assert 0 not in daemon.FALLBACK_CORES and 7 not in daemon.DETECTOR_CORES


def test_phone_vehicle_counts_separate_overlap_geometry_and_publication(monkeypatch):
  stats = daemon.RunStats(0., interval=1.)
  boxes = [SimpleNamespace(cls=cls, score=score) for cls, score in [(0, .9), (0, .8), (0, .5), (1, .8)]]
  monkeypatch.setattr(daemon.student, "decode", lambda *args: boxes)
  monkeypatch.setattr(daemon, "_yaw_rate", lambda sm: None)
  sent = []
  def publish(seen, *args, **kw):
    sent.append(seen)
    return len(sent) == 1

  monkeypatch.setattr(daemon, "_publish_fresh", publish)
  camera = SimpleNamespace(wide=True, in_narrow_view=lambda box: box is boxes[0],
                           locate=lambda box, *args, **kw: (None if box is boxes[1] else (15., 3.), False, None))
  ego = SimpleNamespace(advance=lambda *args: None, apply=lambda x, y: (x, y))
  for frame in (1, 2):
    daemon._finish(SimpleNamespace(student=True), (None, frame, 760, camera, ego), SimpleNamespace(seen={"carState": False}),
                   None, None, 0, cars=stats.phone_cars[True])
  report = stats.report(1.)
  assert report["phone_wide_cars"] == dict(frames=2, decoded=6, overlap=2, unplaced=2, placed=2, weak=2, published=1, frames_with_cars=1)
  assert "phone_narrow_cars" not in report and "phone_wide_cars" not in stats.report(2.)
  assert [[o.cls for o in frame] for frame in sent] == [[0, 1], [0, 1]]
