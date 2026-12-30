import json
from types import SimpleNamespace

from openpilot.starpilot.ui import frame_log
from openpilot.starpilot.ui.frame_log import FILE_NAME, OLD_NAME, FrameLog, spread

TIMING = SimpleNamespace(draw_wall_ms=40.0, draw_cpu_ms=38.0, present_wall_ms=10.0, present_cpu_ms=4.0)
SM = {
  "deviceState": SimpleNamespace(cpuUsagePercent=[50, 60], cpuTempC=[61.0, 70.5], memoryUsagePercent=40),
  "modelV2": SimpleNamespace(frameDropPerc=0.25),
}


class Quiet(FrameLog):
  """Writes only when the test asks."""

  def _write_lines(self):
    pass

  def flush(self):
    while not self.lines.empty():
      self.write(self.lines.get())
    return [json.loads(line) for line in (self.folder / FILE_NAME).read_text().splitlines()]


def recorder(folder):
  now = [100.0]
  app = SimpleNamespace(_paced_fps=None, _frame_phases={"model": (12.0, 11.0)}, frame_timing=TIMING)
  return Quiet({"cpu_drawing": True, "commit": b"abc"}, folder, clock=lambda: now[0]), app, now


def drive(log, app, now, frames, step=0.1, *, onroad=True, alert=False):
  for _ in range(frames):
    log.frame(app, SM, onroad=onroad, alert=alert)
    now[0] += step


def test_median_95th_and_maximum():
  assert spread([float(value) for value in range(1, 101)]) == [50.0, 95.0, 100.0]
  assert spread([7.0]) == [7.0, 7.0, 7.0]


def test_a_window_reports_speed_and_where_the_time_went(tmp_path):
  log, app, now = recorder(tmp_path / "logs")
  drive(log, app, now, 102)
  start, window = log.flush()
  assert start["event"] == "start" and start["cpu_drawing"] is True
  assert window["fps"] == 10.0 and window["onroad"] and not window["alert"]
  assert window["frame_ms"] == [100.0, 100.0, 100.0]
  assert window["draw_ms"][0] == 40.0 and window["present_cpu_ms"][0] == 4.0 and window["model_ms"][0] == 12.0
  assert window["cpu_temp_c"] == 70.5 and window["model_dropped_percent"] == 0.2


def test_paced_alert_and_offroad_frames_get_their_own_windows(tmp_path):
  log, app, now = recorder(tmp_path)
  drive(log, app, now, 20)
  drive(log, app, now, 20, alert=True)
  app._paced_fps = 10
  drive(log, app, now, 20)
  drive(log, app, now, 20, onroad=False)
  log.screen_off(SM)
  windows = [(line["onroad"], line["alert"], line["paced_fps"]) for line in log.flush() if line["event"] == "frames"]
  assert windows == [(True, False, None), (True, True, None), (True, False, 10), (False, False, 10)]


def test_time_with_the_screen_off_is_not_a_slow_frame(tmp_path):
  log, app, now = recorder(tmp_path)
  drive(log, app, now, 20)
  log.screen_off(SM)
  now[0] += 60
  drive(log, app, now, 20)
  log.screen_off(SM)
  assert [line["frame_ms"][2] for line in log.flush() if line["event"] == "frames"] == [100.0, 100.0]


def test_a_full_file_is_kept_once_and_the_next_starts_with_the_header(tmp_path, monkeypatch):
  monkeypatch.setattr(frame_log, "MAX_BYTES", 200)
  log, app, now = recorder(tmp_path)
  drive(log, app, now, 302)
  lines = log.flush()
  assert lines[0]["event"] == "start" and lines[-1]["event"] == "frames"
  assert (tmp_path / OLD_NAME).is_file()


def test_missing_messages_and_an_unwritable_folder_do_not_reach_the_ui(tmp_path):
  (tmp_path / "file").write_text("")
  log = FrameLog({}, tmp_path / "file" / "logs")
  app = SimpleNamespace(_paced_fps=None, _frame_phases={}, frame_timing=None)
  for _ in range(3):
    log.frame(app, {}, onroad=True, alert=False)
  for _ in range(100):
    log.screen_off({})
    log.frame(app, {}, onroad=True, alert=False)
    log.frame(app, {}, onroad=True, alert=False)
  assert not (tmp_path / "file" / "logs").exists()


def test_a_window_says_what_the_display_did_for_the_screen(tmp_path):
  log, app, now = recorder(tmp_path)
  states = [{"camera_layer": True}, {"camera_layer": False}]
  log.screen = lambda: states.pop(0)
  drive(log, app, now, 20)
  drive(log, app, now, 20, alert=True)
  log.screen_off(SM)
  _start, first, second = log.flush()
  assert first["screen"] == {"camera_layer": True} and second["screen"] == {"camera_layer": False}
