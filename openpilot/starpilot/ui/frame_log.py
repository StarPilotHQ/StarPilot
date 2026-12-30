"""Screen speed log: one JSON line per window of drawn frames, listed in Galaxy with the StarPort logs."""

import json
import math
import os
import queue
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

FILE_NAME = "ui_frames.jsonl"
OLD_NAME = "ui_frames.1.jsonl"
MAX_BYTES = 768 << 10
WINDOW_S = 10.0


def log_directory() -> Path:
  return Path(os.environ.get("STARPORT_DIR") or "/data/starport") / "logs"


def spread(values: list[float]) -> list[float]:
  """The median, 95th percentile and maximum."""
  ordered = sorted(values)
  return [round(ordered[min(len(ordered) - 1, math.ceil(len(ordered) * share) - 1)], 1) for share in (0.5, 0.95, 1.0)]


def cpu_mhz() -> dict[str, int]:
  speeds = {}
  for core in (0, 4, 7):
    try:
      speeds[str(core)] = int(Path(f"/sys/devices/system/cpu/cpu{core}/cpufreq/scaling_cur_freq").read_text()) // 1000
    except (OSError, ValueError):
      pass
  return speeds


class FrameLog:
  def __init__(self, header: dict, folder: Path | None = None, clock=time.monotonic, screen: Callable[[], dict] | None = None):
    self.header, self.clock, self.screen = header, clock, screen
    self.folder = folder if folder is not None else log_directory()
    self.lines: queue.Queue = queue.Queue(maxsize=32)
    self.key = None
    self.last: float | None = None
    self.opened = 0.0
    self.samples: dict[str, list[float]] = {}
    self.lines.put_nowait(None)
    threading.Thread(target=self._write_lines, name="framelog", daemon=True).start()

  def frame(self, app, sm, *, onroad: bool, alert: bool) -> None:
    """Call once per drawn frame, before it is presented."""
    now = self.clock()
    key = (onroad, alert, app._paced_fps)
    if key != self.key or now - self.opened >= WINDOW_S:
      self._close(sm)
      self.key, self.opened = key, now
    if self.last is not None:
      self._add("frame_ms", (now - self.last) * 1000)
      # The app's timing is for the frame before this one, which is the one that just reached the screen.
      if timing := app.frame_timing:
        self._add("draw_ms", timing.draw_wall_ms)
        self._add("draw_cpu_ms", timing.draw_cpu_ms)
        self._add("present_ms", timing.present_wall_ms)
        self._add("present_cpu_ms", timing.present_cpu_ms)
      for name, (wall_ms, _) in app._frame_phases.items():
        self._add(f"{name}_ms", wall_ms)
    self.last = now

  def screen_off(self, sm) -> None:
    self._close(sm)
    self.key = self.last = None

  def _add(self, name: str, value: float) -> None:
    self.samples.setdefault(name, []).append(value)

  def _close(self, sm) -> None:
    samples, self.samples = self.samples, {}
    frames = samples.get("frame_ms")
    if not frames or self.key is None:
      return
    onroad, alert, paced_fps = self.key
    record = {"event": "frames", "onroad": onroad, "alert": alert, "paced_fps": paced_fps, "frames": len(frames),
              "fps": round(len(frames) * 1000 / max(sum(frames), 0.001), 1), **{name: spread(values) for name, values in samples.items()}}
    if self.screen is not None:
      record["screen"] = self.screen()  # what the display engine does for the screen, which changes while driving
    try:
      device = sm["deviceState"]
      record |= {"cpu_percent": list(device.cpuUsagePercent), "cpu_temp_c": round(max(device.cpuTempC, default=0.0), 1),
                 "memory_percent": device.memoryUsagePercent}
      if onroad:
        record["model_dropped_percent"] = round(sm["modelV2"].frameDropPerc, 1)
    except Exception:
      pass  # a missing message leaves its fields out
    try:
      self.lines.put_nowait(record)
    except queue.Full:
      pass

  def _write_lines(self) -> None:
    while True:
      record = self.lines.get()
      try:
        self.write(record)
      except Exception:
        pass  # logging never disturbs the screen

  def write(self, record: dict | None) -> None:
    """Append a record; None starts a run with its header."""
    path = self.folder / FILE_NAME
    self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size >= MAX_BYTES:
      os.replace(path, self.folder / OLD_NAME)
    if record is None or not path.exists():
      self._append(path, {"event": "start", **self.header})
    if record is not None:
      self._append(path, record | {"cpu_mhz": cpu_mhz()})

  @staticmethod
  def _append(path: Path, record: dict) -> None:
    line = json.dumps({"t": datetime.now(UTC).isoformat(timespec="seconds"), **record}, default=str, separators=(",", ":"))
    with path.open("a") as output:
      output.write(line + "\n")
