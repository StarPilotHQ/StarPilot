from openpilot.selfdrive.ui.onroad.birds_eye_stats import ViewStats


class Clock:
  def __init__(self):
    self.now = 100.0

  def __call__(self):
    return self.now


def _frame(stats, ms, **kw):
  values = {"map_fix": True, "map_locked": True, "map_fused": False, "tiles": 3, "buildings": 2, "objects": 0}
  values.update(kw)
  return stats.frame(ms, **values)


def test_reports_once_a_window_then_starts_over():
  clock = Clock()
  stats = ViewStats(interval=60.0, clock=clock)
  for i in range(99):
    clock.now += 0.5
    assert _frame(stats, 10.0 + i % 3, objects=2 if i % 2 else 0, map_fused=i < 50) is None
  clock.now = 160.0
  report = _frame(stats, 80.0, map_fix=False, map_locked=False, tiles=7, buildings=9, objects=4)
  assert report["frames"] == 100 and report["fps"] == round(100 / 60, 1)
  assert report["frame_ms_p50"] == 11.0 and report["frame_ms_max"] == 80.0 and report["slow_frames"] == 1
  assert report["map_fix_pct"] == 99.0 and report["map_locked_pct"] == 99.0 and report["map_fused_pct"] == 50.0
  assert report["tiles_max"] == 7 and report["buildings_max"] == 9 and report["objects_max"] == 4
  assert report["objects_pct"] == 50.0
  clock.now += 1.0
  assert _frame(stats, 5.0) is None and stats.frames == 1 and stats.slow == 0


def test_frame_list_is_bounded():
  clock = Clock()
  stats = ViewStats(interval=1e9, clock=clock)
  for _ in range(10_000):
    _frame(stats, 1.0)
  assert len(stats.ms) == 4096 and stats.frames == 10_000


def test_draw_timings_and_map_errors_reset_each_window(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_stats
  clock = Clock()
  stats = ViewStats(interval=1.0, clock=clock)
  monkeypatch.setattr(birds_eye_stats.time, "perf_counter", clock)
  for cost in (0.01, 0.02):
    stats.start_draw()
    clock.now += cost
    stats.mark("map")
    stats.maximum("pose_error_max_m", cost * 100)
  clock.now += 1
  report = _frame(stats, 25)
  assert report["draw_mean_ms"] == {"map": 15} and report["draw_max_ms"] == {"map": 20}
  assert report["pose_error_max_m"] == 2
  clock.now += 1
  report = _frame(stats, 25)
  assert "draw_mean_ms" not in report and "pose_error_max_m" not in report
