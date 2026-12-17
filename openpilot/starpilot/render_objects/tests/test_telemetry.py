import json

from openpilot.starpilot.render_objects import channel, telemetry


def test_fps_is_the_publish_rate_over_the_window():
  now = [100.]
  t = telemetry.Telemetry(clock=lambda: now[0])
  for _ in range(11):
    t.published("gpu", run_ms=20.)
    now[0] += .1
  assert t.snapshot(3)["fps"] == 10.
  now[0] += 10.
  assert t.snapshot()["fps"] == 0.


def test_phone_snapshot_carries_round_trip_and_counts():
  t = telemetry.Telemetry(clock=lambda: 1.)
  t.published("phone")
  t.phone({"phone_rtt_ms": 21.26, "phone_lost": 2, "phone_replies": 90})
  assert t.snapshot(4) == {"src": "phone", "fps": 0., "n": 4, "why": "", "rtt": 21.3, "lost": 2, "rep": 90}


def test_gpu_snapshot_names_the_model_and_pause_reason():
  t = telemetry.Telemetry(clock=lambda: 1.)
  t.set_model(json.dumps({"source": "student1774.onnx"}).encode())
  t.set_model(b"not json")
  t.published("gpu", run_ms=23.04)
  t.why = "model_spike"
  assert t.snapshot() == {"src": "gpu", "fps": 0., "n": 0, "why": "model_spike", "run": 23.0, "model": "student1774"}
  t.published("gpu")
  assert t.snapshot()["why"] == ""


def test_channel_round_trip_and_bad_stats(tmp_path, monkeypatch):
  path = str(tmp_path / "objects")
  now = 1_000_000_000
  stats = {"src": "phone", "fps": 12.5, "n": 3, "why": "", "rtt": 20.1, "lost": 1, "rep": 50}
  channel.publish([], stamp_ns=now, frame_id=7, stats=stats, path=path)
  frame = channel.Reader(path, clock=lambda: now).latest()
  assert frame.stats == {"src": "phone", "fps": 12.5, "n": 3, "why": "", "rtt": 20.1, "lost": 1, "rep": 50}
  for bad in ({"src": "elsewhere"}, {"src": "gpu", "fps": -1, "run": float("nan"), "extra": [1]}, "text", 5, ["gpu"]):
    assert telemetry.clean(bad) in (None, {"src": "gpu"})
  channel.publish([], stamp_ns=now, frame_id=8, path=path)
  assert channel.Reader(path, clock=lambda: now).latest().stats is None


def test_lines_are_short_and_readable():
  assert telemetry.lines({"src": "phone", "fps": 14.6, "n": 5, "rtt": 21.2, "lost": 1, "rep": 99}) == [
    "Detector: Phone  15 fps  5 seen", "Round trip 21 ms  replies 99  lost 1"]
  assert telemetry.lines({"src": "gpu", "fps": 10., "n": 0, "run": 23., "model": "student1774", "why": "model_spike"}) == [
    "Detector: Comma GPU  10 fps  0 seen", "Run 23 ms", "Model student1774", "Paused: model spike"]
