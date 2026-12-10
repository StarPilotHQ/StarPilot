"""Streaming survives a slow Wi-Fi check, and the log bundle carries the device's side of a failure."""

import io
import json
import threading
import time
import zipfile

from openpilot.starpilot.system.starport import compat_report, system_snapshot
from openpilot.starpilot.system.starport.network import NetworkError, NetworkLease
from openpilot.starpilot.system.starport.supervisor import LinkWatch, _where


class Recorder:
  def __init__(self):
    self.events = []

  def __call__(self, name, **values):
    self.events.append({"event": name, **values})

  def named(self, name):
    return [event for event in self.events if event["event"] == name]


def wait_until(condition, timeout=2.0):
  deadline = time.monotonic() + timeout
  while time.monotonic() < deadline:
    if condition():
      return True
    time.sleep(0.01)
  return False


class SlowLease:
  """NetworkManager not answering: jeepney's Future.result raises a bare TimeoutError."""
  def __init__(self):
    self.calls = 0

  def still_connected(self):
    self.calls += 1
    raise TimeoutError()


class DroppedLease:
  lost = "Lost the car's Wi-Fi network"

  def still_connected(self):
    return False

  def signal(self):
    return 41


class SilentSignalLease(DroppedLease):
  def signal(self):
    raise NetworkError("NetworkManager unavailable")


def test_link_check_timeout_is_logged_with_its_location_but_does_not_end_the_session():
  log = Recorder()
  lease = SlowLease()
  watch = LinkWatch(lease, log, interval=0.01).start()
  try:
    assert wait_until(lambda: lease.calls >= 3)
  finally:
    watch.stop()
  assert watch.lost == ""
  failure = log.named("link_check_failed")[0]
  assert failure["kind"] == "TimeoutError" and failure["error"] == "TimeoutError"
  assert failure["where"][-1].startswith("test_link_and_snapshot.py:")


def test_a_definite_disconnect_is_still_reported():
  log = Recorder()
  watch = LinkWatch(DroppedLease(), log, interval=0.01).start()
  assert wait_until(lambda: watch.lost)
  watch.stop()
  assert watch.lost == "Lost the car's Wi-Fi network"
  assert log.named("link_lost")[0]["wifi_signal"] == 41


def test_an_unreadable_signal_is_blank_and_does_not_stop_the_watch():
  log = Recorder()
  watch = LinkWatch(SilentSignalLease(), log, interval=0.01).start()
  assert wait_until(lambda: watch.lost)
  watch.stop()
  assert log.named("link_lost")[0]["wifi_signal"] is None


def test_report_shows_signal_and_a_drop_while_the_car_showed_its_own_screen():
  events = [{"event": "session_start", "receiver": "car"}, {"event": "attempt_start", "mono_s": 1.0},
            {"event": "wifi_joined", "interface": "wlan0", "freq": 5180, "signal": 30, "mono_s": 2.0},
            {"event": "stats", "wifi_signal": 24, "mono_s": 30.0},
            {"event": "video_focus", "focused": False, "mono_s": 40.0},
            {"event": "attempt_failed", "stage": "streaming", "error": "Projecting: reset", "mono_s": 58.5}]
  wifi = compat_report.summarize(events)["wifi"]
  assert wifi["signal_at_join"] == 30 and wifi["signal_min"] == 24
  assert wifi["dropped_on_car_screen_after_s"] == 18.5


def test_report_does_not_blame_the_car_screen_when_projection_was_showing():
  events = [{"event": "attempt_start", "mono_s": 1.0}, {"event": "video_focus", "focused": False, "mono_s": 5.0},
            {"event": "video_focus", "focused": True, "mono_s": 9.0},
            {"event": "attempt_failed", "stage": "streaming", "error": "Projecting: reset", "mono_s": 20.0}]
  assert "dropped_on_car_screen_after_s" not in compat_report.summarize(events)["wifi"]


def test_real_lease_preserves_unknown_dbus_state_and_serializes_release(monkeypatch):
  lease = NetworkLease(Recorder())
  lease.active_path = "/active/test"
  entered, resume = threading.Event(), threading.Event()

  def failing_get(*_):
    entered.set()
    assert resume.wait(2)
    raise NetworkError("NetworkManager unavailable")

  monkeypatch.setattr(lease, "_get", failing_get)
  log = Recorder()
  watch = LinkWatch(lease, log).start()
  try:
    assert entered.wait(2)
    # Cleanup cannot close the router underneath an in-flight check.
    acquired = lease._lock.acquire(blocking=False)
    if acquired:
      lease._lock.release()
    assert not acquired
    resume.set()
    assert wait_until(lambda: log.named("link_check_failed"))
    assert watch.lost == ""
  finally:
    resume.set()
    watch.stop()
    watch._thread.join(2)


def test_where_names_the_innermost_frames():
  def inner():
    raise TimeoutError()
  try:
    inner()
  except TimeoutError as error:
    where = _where(error)
  assert where[-1].endswith(" inner") and where[-1].startswith("test_link_and_snapshot.py:")


def test_redact_masks_hardware_addresses_to_their_last_byte():
  text = b'dev_B0_D8_88_7D_AD_EC bssid B2:d8:88:7D:AE:EA mac 00-11-22-33-44-55 at 16:27:56.158 id deadbeefcafe'
  masked = system_snapshot.redact(text).decode()
  assert "dev_xx_xx_xx_xx_xx_EC" in masked and "xx:xx:xx:xx:xx:EA" in masked and "xx-xx-xx-xx-xx-55" in masked
  assert "B0_D8" not in masked and "16:27:56.158" in masked and "deadbeefcafe" in masked


def test_window_starts_before_the_oldest_session_and_at_most_a_day_back():
  from datetime import datetime
  now = 1_800_000_000.0
  oldest = "2027-01-15T08:00:00+00:00"
  start = datetime.fromisoformat(oldest).timestamp()
  assert system_snapshot.window_start([oldest, "", "bad"], now=start + 3600) == start - system_snapshot.WINDOW_MARGIN_SECONDS
  assert system_snapshot.window_start([oldest], now=start + 5 * 86400) == start + 4 * 86400
  assert system_snapshot.window_start([], now=now) == now - system_snapshot.DEFAULT_WINDOW_SECONDS


def test_collect_runs_commands_together_under_one_deadline():
  started = time.monotonic()
  files = system_snapshot.collect(0.0, deadline=1.0, command_set={
    "fast.txt": ["sh", "-c", "echo peer AA:BB:CC:DD:EE:01"],
    "hung.txt": ["sh", "-c", "echo partial; sleep 30"],
    "slow.txt": ["sh", "-c", "sleep 0.5; echo done"],
    "missing.txt": ["/nonexistent/aa-tool"],
  })
  assert time.monotonic() - started < 4.0
  assert files["fast.txt"] == b"peer xx:xx:xx:xx:xx:01\n"
  assert files["slow.txt"] == b"done\n"
  manifest = json.loads(files["manifest.json"])["commands"]
  assert manifest["fast.txt"]["exit"] == 0
  assert "timed out" in manifest["hung.txt"]["error"]
  assert manifest["missing.txt"]["error"]
  assert "proc.txt" in files


def test_collect_keeps_only_a_bounded_tail_while_draining(monkeypatch):
  monkeypatch.setattr(system_snapshot, "OUTPUT_LIMIT", 1024)
  files = system_snapshot.collect(0.0, deadline=2.0, command_set={
    "large.log": ["sh", "-c", "head -c 1048576 /dev/zero; printf tail"],
  })
  assert len(files["large.log"]) == 1024
  assert files["large.log"].endswith(b"tail")
  manifest = json.loads(files["manifest.json"])["commands"]["large.log"]
  assert manifest["truncated_bytes"] == 1048576 + 4 - 1024
  assert manifest["exit"] == 0


def test_bundle_adds_the_snapshot_and_masks_addresses_in_session_logs(tmp_path):
  logs = tmp_path / "logs"
  logs.mkdir()
  (logs / "session-000001-20261008-122756.jsonl").write_text("".join(json.dumps(event) + "\n" for event in (
    {"t": "2026-10-08T16:27:56.158+00:00", "event": "session_start", "receiver": "Boobli", "trigger": "onroad"},
    {"t": "2026-10-08T16:27:56.414+00:00", "event": "hfp_connected", "device": "dev_B0_D8_88_7D_AD_EC"},
    {"t": "2026-10-08T16:28:18.521+00:00", "event": "attempt_failed", "stage": "streaming", "error": "peer B0:D8:88:7D:AD:EC failed",
     "kind": "TimeoutError", "where": ["supervisor.py:1067 _stream", "network.py:112 _get"]},
    {"t": "2026-10-08T16:28:18.600+00:00", "event": "stream_stall", "ms": 8000, "focused": False, "pending": 0},
  )))
  (logs / "car_ui.log").write_text("peer B0:D8:88:7D:AD:EC failed")
  windows = []

  def snapshot(since):
    windows.append(since)
    return {"journal_network.log": b"wlan0: associated\n", "manifest.json": b"{}"}

  with zipfile.ZipFile(io.BytesIO(compat_report.bundle(logs, tmp_path / "config.json", snapshot=snapshot))) as archive:
    assert archive.read("system/journal_network.log") == b"wlan0: associated\n"
    session = archive.read("logs/session-000001-20261008-122756.jsonl").decode()
    report = archive.read("REPORT.txt").decode()
    assert all(b"B0:D8:88:7D:AD:EC" not in archive.read(name) for name in archive.namelist())
  assert "B0_D8" not in session and "dev_xx_xx_xx_xx_xx_EC" in session
  assert "[at network.py:112 _get]" in report and "stream stall x1 (max 8000 ms)" in report
  from datetime import datetime
  assert windows == [datetime.fromisoformat("2026-10-08T16:27:56.158+00:00").timestamp() - system_snapshot.WINDOW_MARGIN_SECONDS] \
    or windows[0] >= datetime.now().timestamp() - system_snapshot.MAX_WINDOW_SECONDS - 5


def test_snapshot_that_does_not_fit_is_left_out(tmp_path, monkeypatch):
  monkeypatch.setattr(compat_report, "MAX_BUNDLE_BYTES", 4096)
  data = compat_report.bundle(tmp_path, tmp_path / "config.json", snapshot=lambda since: {"big.log": b"x" * 8192})
  with zipfile.ZipFile(io.BytesIO(data)) as archive:
    assert "system/big.log" not in archive.namelist()
