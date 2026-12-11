import json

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


def test_rotates_past_the_cap_keeping_one_previous_file(tmp_path, monkeypatch):
  target = tmp_path / "view3d.jsonl"
  monkeypatch.setenv("VIEW3D_LOG_PATH", str(target))
  monkeypatch.setattr(view3d_log, "MAX_BYTES", 600)
  for i in range(20):
    view3d_log.write("view_stats", i=i)
  previous = tmp_path / "view3d.1.jsonl"
  assert target.stat().st_size <= 600 and previous.stat().st_size <= 600
  seen = [line["i"] for line in _lines(previous) + _lines(target)]
  assert seen == list(range(seen[0], 20)), "newest lines kept in order"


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
