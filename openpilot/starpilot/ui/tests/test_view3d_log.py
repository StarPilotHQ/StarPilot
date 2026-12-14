import json
import os
import time
from types import SimpleNamespace
from datetime import UTC, datetime

import pytest

from openpilot.starpilot.ui import view3d_log


def _lines(path):
  return [json.loads(line) for line in path.read_text().splitlines()]


def test_writes_one_json_line_per_event_and_creates_the_folder(tmp_path, monkeypatch):
  target = tmp_path / "logs" / "view3d.jsonl"
  monkeypatch.setenv("VIEW3D_LOG_PATH", str(target))
  view3d_log.set_process("render_objectsd")
  try:
    view3d_log.write("detector_paused", reason="thermal", readings={"memory_pct": 40})
  finally:
    view3d_log.set_process("ui")
  [line] = _lines(target)
  assert line["event"] == "detector_paused" and line["reason"] == "thermal" and line["readings"] == {"memory_pct": 40}
  assert line["proc"] == "render_objectsd" and {"t", "mono_s", "pid"} <= set(line)


@pytest.fixture
def logs(tmp_path, monkeypatch):
  monkeypatch.setenv("STARPORT_DIR", str(tmp_path))
  monkeypatch.setenv("VIEW3D_LOG_PATH", "")
  monkeypatch.setattr(view3d_log, "_current", None)
  clock = [datetime(2026, 12, 14, 9, 35, 12, tzinfo=UTC).timestamp()]
  monkeypatch.setattr(view3d_log, "time", SimpleNamespace(time=lambda: clock[0], monotonic=time.monotonic))
  return tmp_path / "logs", clock


def _write(clock, event, **values):
  view3d_log.write(event, **values)
  for path in view3d_log.files():
    os.utime(path, (clock[0], clock[0]))
    break


def test_files_are_named_for_their_utc_start_and_rotate_past_the_cap(logs, monkeypatch):
  folder, clock = logs
  monkeypatch.setattr(view3d_log, "MAX_BYTES", 600)
  for i in range(20):
    _write(clock, "view_stats", i=i)
    clock[0] += 1
  names = [path.name for path in view3d_log.files()]
  assert names[-1] == "view3d-2026-12-14-093512.jsonl"
  assert len(names) == len(set(names)) > 2
  assert all(view3d_log.FILE_NAME.fullmatch(name) and name.startswith("view3d-2026-12-14-0935") for name in names)
  assert all(path.stat().st_size <= 600 for path in view3d_log.files())
  seen = [line["i"] for path in reversed(view3d_log.files()) for line in _lines(path)]
  assert seen == list(range(20)), "every line kept once, in order"


def test_a_pause_starts_a_new_file_and_only_the_newest_are_kept(logs, monkeypatch):
  folder, clock = logs
  monkeypatch.setattr(view3d_log, "MAX_FILES", 3)
  (folder).mkdir()
  (folder / "view3d.jsonl").write_text('{"event":"old"}\n')
  os.utime(folder / "view3d.jsonl", (clock[0] - 60, clock[0] - 60))
  for drive in range(4):
    _write(clock, "view_start", drive=drive)
    clock[0] += 30
    _write(clock, "view_stats", drive=drive)
    clock[0] += view3d_log.IDLE_GAP_S + 1
  files = view3d_log.files()
  assert [path.name for path in files] == ["view3d-2026-12-14-100645.jsonl", "view3d-2026-12-14-095614.jsonl",
                                           "view3d-2026-12-14-094543.jsonl"]
  assert [[line["drive"] for line in _lines(path)] for path in files] == [[3, 3], [2, 2], [1, 1]]


def test_processes_share_the_current_file(logs, monkeypatch):
  folder, clock = logs
  _write(clock, "view_start")
  monkeypatch.setattr(view3d_log, "_current", None)
  view3d_log.set_process("render_objectsd")
  try:
    _write(clock, "detector_paused")
  finally:
    view3d_log.set_process("ui")
  [only] = view3d_log.files()
  assert [line["proc"] for line in _lines(only)] == ["ui", "render_objectsd"]


def test_long_lines_are_cut_and_exceptions_carry_the_traceback(tmp_path, monkeypatch):
  target = tmp_path / "view3d.jsonl"
  monkeypatch.setenv("VIEW3D_LOG_PATH", str(target))
  view3d_log.write("big", blob="x" * 10_000)
  try:
    raise ValueError("bad tile")
  except ValueError:
    view3d_log.exception("view_error", what="decode")
  big, error = _lines(target)
  assert len(big["truncated"]) == view3d_log.MAX_LINE
  assert error["what"] == "decode" and "ValueError: bad tile" in error["error"]


def test_a_failed_write_is_dropped(tmp_path, monkeypatch):
  blocker = tmp_path / "file"
  blocker.write_text("")
  monkeypatch.setenv("VIEW3D_LOG_PATH", str(blocker / "view3d.jsonl"))
  view3d_log.write("view_stats")


def test_tests_never_write_the_real_log(monkeypatch):
  monkeypatch.delenv("VIEW3D_LOG_PATH", raising=False)
  calls = []
  monkeypatch.setattr(view3d_log.os, "open", lambda *a, **k: calls.append(a))
  view3d_log.write("view_stats")
  assert calls == []
