"""A periodic summary of the 3D view for the rlog and the 3D Live View log: what each frame cost and what the view showed.

Frame times are CPU time on the render thread (GL work the driver queues is not in them). Only counters and one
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


class ViewStats:
  def __init__(self, interval: float = INTERVAL_S, clock=time.monotonic):
    self.interval, self.clock = interval, clock
    self.reset(clock())

  def reset(self, now: float) -> None:
    self.started = now
    self.ms: deque[float] = deque(maxlen=MAX_SAMPLES)
    self.frames = self.slow = 0
    self.map_fix = self.map_locked = self.map_fused = self.with_objects = self.scene_valid = self.car_fresh = 0
    self.tiles_max = self.buildings_max = self.objects_max = self.leads_max = 0

  def frame(self, ms: float, *, map_fix: bool, map_locked: bool, map_fused: bool, tiles: int, buildings: int,
            objects: int, scene_valid: bool = True, car_fresh: bool = True, leads: int = 0) -> dict | None:
    """Count one frame; every interval returns the window's summary and starts a new one."""
    self.frames += 1
    self.ms.append(ms)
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
    self.reset(now)
    return report
