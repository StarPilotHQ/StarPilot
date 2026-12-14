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

def test_sampled_draw(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_stats as m
  wall, cpu = Clock(), Clock()
  stats = ViewStats(interval=10, clock=wall)
  monkeypatch.setattr(m.time, "perf_counter", wall)
  monkeypatch.setattr(m.time, "thread_time", cpu)
  reads = iter([0, 5_000_000, 5_000_000, 12_000_000])
  monkeypatch.setattr(m, "_queue_ns", lambda: next(reads))
  for _ in range(8):
    stats.start_draw()
    wall.now += .020
    cpu.now += .008
    stats.mark("road")
    wall.now += .002
    cpu.now += .001
    stats.mark("flush")
    report = _frame(stats, 22)
    assert report is None
  wall.now += 10
  report = _frame(stats, 2)
  assert report["draw_stage_cpu_mean_ms"] == {"road": 8., "flush": 1.}
  assert report["draw_sched_samples"] == 2
  assert report["draw_sched_mean_ms"] == {"wall": 22., "cpu": 9., "runqueue": 6.}
  wall.now += 11
  assert "draw_sched_samples" not in _frame(stats, 1)


def test_missing_schedstat(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_stats as m
  def denied(*args, **kwargs):
    raise PermissionError
  monkeypatch.setattr(m, "open", denied, raising=False)
  stats = ViewStats(interval=0)
  stats.start_draw()
  stats.mark("flush")
  report = _frame(stats, 1)
  assert "draw_sched_samples" not in report and "draw_cpu_mean_ms" in report

def test_sampling_cadence_without_frame_reports(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_stats as m
  calls = []
  monkeypatch.setattr(m, "_queue_ns", lambda: calls.append(1))
  stats = ViewStats()
  for _ in range(70):
    stats.start_draw()
    stats.mark("flush")
  assert len(calls) == 10


def test_input_phases_do_not_change_draw_timings(monkeypatch):
  from openpilot.selfdrive.ui.onroad import birds_eye_stats as m
  from types import SimpleNamespace
  stats = ViewStats(interval=0)
  wall = iter((1., 1.002, 1.007, 1.010))
  cpu = iter((0., .001, .004, .006))
  monkeypatch.setattr(m, "time", SimpleNamespace(perf_counter=wall.__next__, thread_time=cpu.__next__))
  stats.mark_input("ignored")
  stats.begin_input()
  for stage in ("messages", "scene", "objects"):
    stats.mark_input(stage)
  report = _frame(stats, 41.)
  assert report["frame_ms_mean"] == 41. and "draw_mean_ms" not in report
  assert report["input_wall_mean_ms"] == {"messages": 2., "scene": 5., "objects": 3.}
  assert report["input_cpu_mean_ms"] == {"messages": 1., "scene": 3., "objects": 2.}
  assert "input_wall_mean_ms" not in _frame(stats, 40.)


def test_geometry_builds_are_nested_and_reset(monkeypatch):
  from types import SimpleNamespace
  from openpilot.selfdrive.ui.onroad import birds_eye_stats as m
  stats = ViewStats(interval=0)
  wall = iter((1., 1.001, 1.008, 1.010, 1.013, 1.020))
  cpu = iter((0., .001, .004, .005, .006, .010))
  monkeypatch.setattr(m, "time", SimpleNamespace(perf_counter=wall.__next__, thread_time=cpu.__next__))
  stats.last = stats.last_cpu = 0.
  stats.mark('setup')
  sentinel = object()
  for _ in range(2):
    assert stats.build('road', lambda: sentinel) is sentinel
  stats.mark('road')
  report = _frame(stats, 30.)
  assert report['geometry_builds'] == {'road': {'count': 2, 'wall_mean_ms': 5., 'cpu_mean_ms': 2.}}
  assert report['draw_mean_ms']['road'] == 20.
  assert report['draw_stage_cpu_mean_ms']['road'] == 10.
  assert 'geometry_builds' not in _frame(stats, 20.)


def test_pacing_keeps_the_previous_render_across_windows():
  stats = ViewStats(interval=0)
  assert 'render_interval_samples' not in _frame(stats, 8., render_start=1.)
  gap = _frame(stats, 88., render_start=1.100)
  assert gap['render_interval_ms_p50_p95_max'] == [100.] * 3
  assert gap['outside_view_ms_p50_p95_max'] == [92.] * 3
  assert gap['outside_view_over_50ms'] == 1 and gap['prior_view_over_50ms'] == 0
  work = _frame(stats, 8., render_start=1.200)
  assert work['outside_view_ms_p50_p95_max'] == [12.] * 3
  assert work['prior_view_over_50ms'] == 1 and work['outside_view_over_50ms'] == 0
  assert work['render_interval_samples'] == 1
  assert _frame(stats, 20., render_start=1.250)['render_intervals_over_50ms'] == 0
  assert 'render_interval_samples' not in _frame(stats, 8., render_start=1.)


def test_pacing_bounded_and_missing_timestamp_breaks_the_pair():
  from openpilot.selfdrive.ui.onroad.birds_eye_stats import MAX_SAMPLES
  stats = ViewStats(interval=1e9)
  for i in range(MAX_SAMPLES + 50):
    _frame(stats, 5., render_start=i * .032)
  stats.interval = 0
  report = _frame(stats, 10.)
  assert report['render_interval_samples'] == MAX_SAMPLES
  assert report['outside_view_ms_p50_p95_max'] == [27.] * 3
  assert 'render_interval_samples' not in _frame(stats, 8., render_start=500.)


def test_map_alignment_source_is_reported_as_a_share_of_frames():
  from openpilot.selfdrive.ui.onroad.birds_eye_stats import ViewStats
  clock = [0.0]
  stats = ViewStats(interval=1.0, clock=lambda: clock[0])
  for source in ('camera', 'camera', 'gps'):
    stats.count(source)
  for _ in range(3):
    stats.frame(10.0, map_fix=True, map_locked=True, map_fused=False, tiles=1, buildings=0, objects=0)
  clock[0] = 1.5
  report = stats.frame(10.0, map_fix=True, map_locked=True, map_fused=False, tiles=1, buildings=0, objects=0)
  assert report["map_align_pct"] == {"camera": 50.0, "gps": 25.0}

