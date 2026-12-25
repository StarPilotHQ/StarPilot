"""Drive smoothness tracker, 7-day weekly driving summary store, and Parked 10s auto-countdown."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
import json
import os
from pathlib import Path
import time

METERS_PER_MILE = 1609.344
MIN_RECAP_MILES = 0.2
PARKED_RECAP_SECONDS = 10.0
HARD_BRAKE_ACCEL_MPS2 = -3.2
HARD_BRAKE_COOLDOWN_S = 4.0
PARKED_SPEED_MPS = 0.2
TRACE_MAX_SAMPLES = 48
DEFAULT_SUMMARY_PATH = Path.home() / ".kiapilot" / "weekly_summary.json"


@dataclass
class DriveRecap:
  miles: float
  duration_s: float
  engaged_pct: int
  score: int
  best_score: int
  hard_brakes: int
  speed_trace: list[tuple[float, bool]]  # (normalized_speed 0..1, is_hard_brake)


@dataclass
class DaySummary:
  day_iso: str
  label: str  # M, T, W, T, F, S, Today
  miles: float
  engaged_miles: float
  avg_score: int
  is_today: bool = False


@dataclass
class WeeklySummary:
  days: list[DaySummary]
  total_miles: float
  engaged_pct: int
  avg_score: int


class KiaPilotDriveTracker:
  """Tracks active drive telemetry, persists 7-day weekly driving summaries, and manages Park -> Recap -> Home."""

  def __init__(self, storage_path: Path | None = None, *, clock=time.monotonic, today_fn=date.today):
    self.storage_path = Path(storage_path or DEFAULT_SUMMARY_PATH)
    self._clock = clock
    self._today_fn = today_fn
    self._history: dict[str, dict] = self._load_history()
    self._best_score: int = int(self._history.get("_meta", {}).get("best_score", 95))

    # Active drive accumulators
    self._driving = False
    self._drive_start_s: float | None = None
    self._last_sample_s: float | None = None
    self._distance_m = 0.0
    self._engaged_m = 0.0
    self._hard_brakes = 0
    self._last_hard_brake_s = float("-inf")
    self._speed_trace: list[tuple[float, bool]] = []
    self._last_trace_s = float("-inf")
    self._traffic_jam_start_s: float | None = None

    # Parked recap / 10s countdown state
    self.last_recap: DriveRecap | None = None
    self._recap_until_s: float | None = None
    self._parked_mode: str = "home"  # "recap" or "home"

  def _load_history(self) -> dict[str, dict]:
    try:
      if self.storage_path.exists():
        data = json.loads(self.storage_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
          return data
    except (OSError, ValueError):
      pass
    return {}

  def _save_history(self) -> None:
    try:
      self.storage_path.parent.mkdir(parents=True, exist_ok=True)
      tmp = self.storage_path.with_suffix(".tmp")
      tmp.write_text(json.dumps(self._history, indent=2, sort_keys=True), encoding="utf-8")
      os.replace(tmp, self.storage_path)
    except OSError:
      pass

  @property
  def traffic_jam_minutes(self) -> int:
    if self._traffic_jam_start_s is None:
      return 0
    elapsed = self._clock() - self._traffic_jam_start_s
    return int(elapsed // 60) if elapsed >= 120.0 else 0

  def update(self, *, is_parked: bool, v_ego: float, a_ego: float, engaged: bool) -> str:
    """Update tracker with live carState sample. Returns active view: 'onroad', 'recap', or 'home'."""
    now = self._clock()
    speed = max(0.0, float(v_ego))

    if not is_parked:
      # Shifting out of Park immediately ends any recap countdown and begins/continues a drive.
      self._recap_until_s = None
      self._parked_mode = "home"
      if not self._driving:
        self._driving = True
        self._drive_start_s = now
        self._last_sample_s = now
        self._distance_m = 0.0
        self._engaged_m = 0.0
        self._hard_brakes = 0
        self._last_hard_brake_s = float("-inf")
        self._speed_trace = []
        self._last_trace_s = float("-inf")
        self._traffic_jam_start_s = None
      else:
        dt = max(0.0, min(2.0, now - (self._last_sample_s or now)))
        self._last_sample_s = now
        step_m = speed * dt
        self._distance_m += step_m
        if engaged:
          self._engaged_m += step_m

        is_hb = False
        if a_ego <= HARD_BRAKE_ACCEL_MPS2 and speed > 1.5 and (now - self._last_hard_brake_s) >= HARD_BRAKE_COOLDOWN_S:
          self._hard_brakes += 1
          self._last_hard_brake_s = now
          is_hb = True

        # Traffic jam timer: sustained low speed (< 12 mph / ~5.4 m/s) while not parked.
        if speed < 5.4:
          if self._traffic_jam_start_s is None:
            self._traffic_jam_start_s = now
        elif speed > 8.5:
          self._traffic_jam_start_s = None

        if is_hb or (now - self._last_trace_s) >= 5.0:
          self._last_trace_s = now
          norm_v = min(1.0, speed / 33.5)  # ~75 mph full scale
          self._speed_trace.append((norm_v, is_hb))
          if len(self._speed_trace) > TRACE_MAX_SAMPLES:
            self._speed_trace = self._speed_trace[-TRACE_MAX_SAMPLES:]
      return "onroad"

    # Parked state!
    self._traffic_jam_start_s = None
    if self._driving:
      self._finish_drive(now)
    if self._parked_mode == "recap":
      if self._recap_until_s is not None and now >= self._recap_until_s:
        self._parked_mode = "home"
        self._recap_until_s = None
        return "home"
      return "recap"
    return "home"

  def _finish_drive(self, now: float) -> None:
    self._driving = False
    miles = self._distance_m / METERS_PER_MILE
    duration_s = max(0.0, now - (self._drive_start_s or now))
    if miles < MIN_RECAP_MILES:
      self._parked_mode = "home"
      self._recap_until_s = None
      return

    engaged_pct = round(100.0 * self._engaged_m / max(1.0, self._distance_m))
    # Smoothness score starts at 100, penalizes hard brakes cleanly.
    score = max(50, min(100, 98 - self._hard_brakes * 4 + (2 if engaged_pct >= 80 else 0)))
    if score > self._best_score:
      self._best_score = score
      self._history["_meta"] = {"best_score": self._best_score}

    self.last_recap = DriveRecap(
      miles=round(miles, 1),
      duration_s=duration_s,
      engaged_pct=engaged_pct,
      score=score,
      best_score=self._best_score,
      hard_brakes=self._hard_brakes,
      speed_trace=list(self._speed_trace),
    )

    today_key = self._today_fn().isoformat()
    row = self._history.get(today_key, {"miles": 0.0, "engaged_miles": 0.0, "score_sum": 0.0, "drives": 0})
    row["miles"] = round(float(row.get("miles", 0.0)) + miles, 2)
    row["engaged_miles"] = round(float(row.get("engaged_miles", 0.0)) + (self._engaged_m / METERS_PER_MILE), 2)
    row["score_sum"] = float(row.get("score_sum", 0.0)) + score
    row["drives"] = int(row.get("drives", 0)) + 1
    self._history[today_key] = row
    self._prune_old_days()
    self._save_history()

    self._parked_mode = "recap"
    self._recap_until_s = now + PARKED_RECAP_SECONDS

  def _prune_old_days(self) -> None:
    cutoff = (self._today_fn() - timedelta(days=14)).isoformat()
    for key in list(self._history.keys()):
      if key != "_meta" and key < cutoff:
        del self._history[key]

  def dismiss_recap(self) -> None:
    """Jump immediately from Parked Recap to EV6 Home (e.g. tapping the countdown pill)."""
    self._parked_mode = "home"
    self._recap_until_s = None

  def recap_seconds_remaining(self) -> float:
    if self._parked_mode != "recap" or self._recap_until_s is None:
      return 0.0
    return max(0.0, self._recap_until_s - self._clock())

  def weekly_summary(self) -> WeeklySummary:
    """Return the rolling 7-day driving summary (oldest -> Today)."""
    today = self._today_fn()
    weekday_letters = ("M", "T", "W", "T", "F", "S", "S")
    days: list[DaySummary] = []
    total_miles = 0.0
    total_engaged = 0.0
    total_score = 0.0
    total_drives = 0

    for offset in range(6, -1, -1):
      d = today - timedelta(days=offset)
      iso = d.isoformat()
      row = self._history.get(iso, {})
      miles = float(row.get("miles", 0.0))
      eng_miles = float(row.get("engaged_miles", 0.0))
      drives = int(row.get("drives", 0))
      avg_s = round(float(row.get("score_sum", 0.0)) / drives) if drives > 0 else 0
      total_miles += miles
      total_engaged += eng_miles
      total_score += float(row.get("score_sum", 0.0))
      total_drives += drives
      is_today = (offset == 0)
      days.append(DaySummary(
        day_iso=iso,
        label="Today" if is_today else weekday_letters[d.weekday()],
        miles=round(miles, 1),
        engaged_miles=round(eng_miles, 1),
        avg_score=avg_s,
        is_today=is_today,
      ))

    engaged_pct = round(100.0 * total_engaged / total_miles) if total_miles > 0.01 else 0
    avg_score = round(total_score / total_drives) if total_drives > 0 else 0
    return WeeklySummary(
      days=days,
      total_miles=round(total_miles, 1),
      engaged_pct=engaged_pct,
      avg_score=avg_score,
    )
