"""A periodic summary of the 3D view for the rlog and the 3D Live View log: what each frame cost and what the view showed.

Frame times are elapsed time on the render thread (GL work the driver queues is not in them). Only counters and one
bounded list per window, so it costs nothing next to the frame itself.
"""
from __future__ import annotations

import time
from collections import deque

INTERVAL_S = 10.0
SLOW_MS = 50.0
MAX_SAMPLES = 4096


def _pct(count: int, total: int) -> float:
  return round(100.0 * count / total, 1) if total else 0.0


def _queue_ns() -> int | None:
  """Time this thread has spent runnable but waiting for a CPU, when Linux exposes it."""
  try:
    with open("/proc/thread-self/schedstat", "rb", buffering=0) as status:
      value = int(status.read(128).split()[1])
    return value if value >= 0 else None
  except (OSError, ValueError, IndexError):
    return None


class ViewStats:
  def __init__(self, interval: float = INTERVAL_S, clock=time.monotonic):
    self.interval, self.clock = interval, clock
    self.draw_index = 0
    self.previous_render = None
    self.reset(clock())

  def reset(self, now: float) -> None:
    self.started = now
    self.input_start = None
    self.inputs = {}
    self.frame_total = 0.
    self.cadence = deque(maxlen=MAX_SAMPLES)
    self.long_intervals = self.long_work = self.long_gap = 0
    self.parts: dict[str, list[float]] = {}
    self.last = self.cpu_start = None
    self.stage_cpu = {}
    self.builds = {}
    self.last_cpu = self.queue_start = self.wall_start = None
    self.queue_count = self.queue_sum = self.sample_cpu = self.sample_wall = 0
    self.cpu_sum = self.cpu_count = 0
    self.maxima: dict[str, float] = {}
    self.align: dict[str, int] = {}
    self.ms: deque[float] = deque(maxlen=MAX_SAMPLES)
    self.frames = self.slow = 0
    self.map_fix = self.map_locked = self.map_fused = self.with_objects = self.scene_valid = self.car_fresh = 0
    self.tiles_max = self.buildings_max = self.objects_max = self.leads_max = 0

  def begin_input(self) -> None:
    self.input_start = time.perf_counter(), time.thread_time()

  def mark_input(self, stage: str) -> None:
    if self.input_start is None:
      return
    wall, cpu = self.input_start
    self.begin_input()
    values = self.inputs.setdefault(stage, [0., 0., 0])
    values[0] += (self.input_start[0] - wall) * 1000
    values[1] += (self.input_start[1] - cpu) * 1000
    values[2] += 1

  def start_draw(self) -> None:
    self.queue_start = _queue_ns() if self.draw_index % 7 == 0 else None
    self.draw_index += 1
    self.wall_start = self.last = time.perf_counter()
    self.last_cpu = self.cpu_start = time.thread_time()

  def mark(self, stage: str) -> None:
    """Wall time between draw calls. Queued GPU work may finish later."""
    now = time.perf_counter()
    cpu = time.thread_time()
    if self.last is not None and self.last_cpu is not None:
      self.stage_cpu[stage] = self.stage_cpu.get(stage, 0.) + (cpu - self.last_cpu) * 1000
      values = self.parts.setdefault(stage, [0.0, 0.0, 0])
      elapsed = (now - self.last) * 1000
      values[0] += elapsed
      values[1] = max(values[1], elapsed)
      values[2] += 1
    if stage == 'flush' and self.cpu_start is not None:
      cpu_ms = (cpu - self.cpu_start) * 1000
      self.maximum('draw_cpu_max_ms', cpu_ms)
      self.cpu_count += 1
      self.cpu_sum += cpu_ms
      if self.queue_start is not None:
        end = _queue_ns()
        if end is not None and end >= self.queue_start:
          self.queue_count += 1
          self.queue_sum += (end - self.queue_start) / 1e6
          self.sample_cpu += cpu_ms
          self.sample_wall += (now - self.wall_start) * 1000
        self.queue_start = None
    self.last_cpu = cpu
    self.last = now

  def build(self, name, make):
    """Measure geometry generation inside the existing road and path stages."""
    wall, cpu = time.perf_counter(), time.thread_time()
    result = make()
    elapsed, used = time.perf_counter() - wall, time.thread_time() - cpu
    values = self.builds.setdefault(name, [0, 0., 0.])
    values[0] += 1
    values[1] += elapsed * 1000
    values[2] += used * 1000
    return result

  def count(self, source: str) -> None:
    """One locked frame's map alignment source: camera, held, gps, turn, exit, lot, aisle or none."""
    self.align[source] = self.align.get(source, 0) + 1

  def maximum(self, key: str, value: float) -> None:
    self.maxima[key] = max(self.maxima.get(key, 0.0), value)

  def frame(self, ms: float, *, map_fix: bool, map_locked: bool, map_fused: bool, tiles: int, buildings: int,
            objects: int, render_start: float | None = None, scene_valid: bool = True, car_fresh: bool = True, leads: int = 0) -> dict | None:
    """Count one frame; every interval returns the window's summary and starts a new one."""
    # Start-to-start includes work outside this view. These are CPU timestamps, not display presents.
    if render_start is not None and self.previous_render is not None:
      start, work = self.previous_render
      interval = round((render_start - start) * 1000., 3)
      if interval > 0:
        gap = max(0., interval - work)
        self.cadence.append((interval, gap))
        self.long_intervals += interval > SLOW_MS
        self.long_work += work > SLOW_MS
        self.long_gap += gap > SLOW_MS
    self.previous_render = (render_start, ms) if render_start is not None else None
    self.frames += 1
    self.ms.append(ms)
    self.frame_total += ms
    self.slow += ms > SLOW_MS
    self.map_fix += map_fix
    self.map_locked += map_locked
    self.map_fused += map_fused
    self.with_objects += objects > 0
    self.scene_valid += scene_valid
    self.car_fresh += car_fresh
    self.leads_max = max(self.leads_max, leads)
    self.tiles_max = max(self.tiles_max, tiles)
    self.buildings_max = max(self.buildings_max, buildings)
    self.objects_max = max(self.objects_max, objects)
    now = self.clock()
    elapsed = now - self.started
    if elapsed < self.interval:
      return None
    ordered = sorted(self.ms)
    n = self.frames
    report = {
      "frames": n, "fps": round(n / elapsed, 1),
      "frame_ms_p50": round(ordered[len(ordered) // 2], 1), "frame_ms_p95": round(ordered[int(len(ordered) * 0.95)], 1),
      "frame_ms_max": round(ordered[-1], 1), "slow_frames": self.slow,
      "map_fix_pct": _pct(self.map_fix, n), "map_locked_pct": _pct(self.map_locked, n),
      "map_fused_pct": _pct(self.map_fused, n), "objects_pct": _pct(self.with_objects, n),
      "tiles_max": self.tiles_max, "buildings_max": self.buildings_max, "objects_max": self.objects_max,
      "model_road_pct": _pct(self.scene_valid, n), "car_fresh_pct": _pct(self.car_fresh, n), "leads_max": self.leads_max,
    }
    report["frame_ms_mean"] = round(self.frame_total / n, 2)
    if self.align:
      report["map_align_pct"] = {k: _pct(v, n) for k, v in sorted(self.align.items())}
    if self.cadence:
      def summary(samples):
        seq = sorted(samples)
        return [round(seq[i], 1) for i in (len(seq) // 2, int(len(seq) * .95), -1)]
      intervals, gaps = zip(*self.cadence)
      report["render_interval_ms_p50_p95_max"] = summary(intervals)
      report["outside_view_ms_p50_p95_max"] = summary(gaps)
      report["render_intervals_over_50ms"] = self.long_intervals
      report["prior_view_over_50ms"] = self.long_work
      report["outside_view_over_50ms"] = self.long_gap
      report["render_interval_samples"] = len(intervals)
    if self.inputs:
      report["input_wall_mean_ms"] = {k: round(v[0] / v[2], 2) for k, v in self.inputs.items()}
      report["input_cpu_mean_ms"] = {k: round(v[1] / v[2], 2) for k, v in self.inputs.items()}
    if self.cpu_count:
      report['draw_cpu_mean_ms'] = round(self.cpu_sum / self.cpu_count, 2)
    if self.queue_count:
      report["draw_sched_samples"] = self.queue_count
      report["draw_sched_mean_ms"] = {key: round(value / self.queue_count, 2)
                                      for key, value in (("wall", self.sample_wall), ("cpu", self.sample_cpu),
                                                         ("runqueue", self.queue_sum))}
    if self.builds:
      report['geometry_builds'] = {key: {'count': nbuild, 'wall_mean_ms': round(wall / nbuild, 2),
                                         'cpu_mean_ms': round(cpu / nbuild, 2)}
                                   for key, (nbuild, wall, cpu) in self.builds.items()}
    if self.parts:
      report["draw_stage_cpu_mean_ms"] = {k: round(self.stage_cpu[k] / v[2], 2) for k, v in self.parts.items()}
      report["draw_mean_ms"] = {k: round(total / count, 2) for k, (total, _, count) in self.parts.items()}
      report["draw_max_ms"] = {k: round(peak, 2) for k, (_, peak, _) in self.parts.items()}
    report.update({k: round(v, 2) for k, v in self.maxima.items()})
    self.reset(now)
    return report
