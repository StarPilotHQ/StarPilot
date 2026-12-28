"""The nav model's own log: one JSON line per event in size-capped files, kept beside the 3D Live View logs.

navmapd writes what the model was fed and what the car did around routed turns, the UI writes each route prompt it
shows and soundd each route chime it plays (Galaxy, Send logs & get help, Individual log files). Files are named for
the UTC time they were started, navmodel-YYYY-MM-DD-HHMMSS.jsonl; a new one starts past MAX_BYTES or after IDLE_GAP_S
without a write, and only the newest MAX_FILES are kept. No coordinates, street names or destinations are written:
words from navigation are kept only when they are on a short list. Callers hand a line to post(), which never waits;
a thread of its own does the disk work, and a line that cannot be queued or written is dropped.
"""
from __future__ import annotations

import fcntl
import json
import math
import os
import queue
import re
import threading
import time
from datetime import UTC, datetime
from pathlib import Path


FILE_NAME = re.compile(r"navmodel-\d{4}-\d{2}-\d{2}-\d{6}(?:-\d)?\.jsonl")
LOCK_NAME = ".navmodel.lock"
MAX_BYTES = 2 << 20
MAX_FILES = 10
IDLE_GAP_S = 10 * 60
MAX_LINE = 2000
NEAR_M = 300.
NEAR_PERIOD_NS = 500_000_000
FAR_PERIOD_NS = 5_000_000_000

_lock = threading.Lock()
_current: Path | None = None
_pending: queue.Queue | None = None
_wanted = [-math.inf, False]
KINDS = frozenset(('turn', 'end of road', 'fork', 'merge', 'on ramp', 'off ramp', 'roundabout', 'rotary', 'roundabout turn',
                   'exit roundabout', 'exit rotary', 'arrive', 'depart', 'continue', 'new name', 'notification'))
SIDES = frozenset(('straight', 'slightright', 'right', 'sharpright', 'uturn', 'sharpleft', 'left', 'slightleft'))
STATUS = re.compile(r"[A-Za-z0-9]{1,24}")
NAV_STATUS = frozenset(('guiding', 'routing', 'noDestination', 'waitingForLocation', 'waitingForPhone', 'arrived', 'needsKey'))
_test_writes = False


def directory() -> Path:
  root = os.environ.get("STARPORT_DIR") or os.environ.get("ANDROID_AUTO_DIR") or "/data/starport"
  return Path(root) / "logs"


def _git_commit() -> str:
  try:
    from openpilot.common.params import Params
    value = Params().get("GitCommit")
    if isinstance(value, bytes):
      value = value.decode(errors="replace")
    return value[:12] if value else ""
  except Exception:
    return ""


def files(folder: Path | None = None) -> list[Path]:
  """The nav model logs in ``folder``, newest first."""
  folder = folder if folder is not None else directory()
  found = []
  try:
    for entry in os.scandir(folder):
      if FILE_NAME.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
        found.append((entry.stat(follow_symlinks=False).st_mtime, entry.name))
  except OSError:
    return []
  return [folder / name for _, name in sorted(found, reverse=True)]


def _usable(target: Path, size: int, now: float) -> bool:
  try:
    info = os.stat(target)
  except OSError:
    return False
  return info.st_size + size <= MAX_BYTES and now - info.st_mtime < IDLE_GAP_S


def _pick(folder: Path, size: int) -> Path:
  now = time.time()
  folder.mkdir(mode=0o700, parents=True, exist_ok=True)
  lock = os.open(folder / LOCK_NAME, os.O_WRONLY | os.O_CREAT, 0o600)
  try:
    fcntl.flock(lock, fcntl.LOCK_EX)
    existing = files(folder)
    if existing and _usable(existing[0], size, now):
      return existing[0]
    stamp = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d-%H%M%S")
    target = next((path for path in (folder / f"navmodel-{stamp}{suffix}.jsonl" for suffix in ("", *(f"-{i}" for i in range(2, 10))))
                   if not path.exists()), folder / f"navmodel-{stamp}-9.jsonl")
    os.close(os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600))
    for old in files(folder)[MAX_FILES:]:
      try:
        old.unlink()
      except OSError:
        pass
    return target
  finally:
    os.close(lock)


def _line(process: str, event: str, values: dict) -> bytes:
  record = {"t": datetime.now(UTC).isoformat(timespec="milliseconds"), "mono_s": round(time.monotonic(), 3),
            "proc": process, "event": event, **values}
  text = json.dumps(record, default=str, separators=(",", ":"))
  if len(text) > MAX_LINE:
    text = json.dumps({key: record[key] for key in ("t", "mono_s", "proc", "event")} | {"truncated": True}, separators=(",", ":"))
  return (text + "\n").encode()


def write(process: str, event: str, **values) -> None:
  if "PYTEST_CURRENT_TEST" in os.environ and "NAV_LOG_PATH" not in os.environ and not _test_writes:
    return
  global _current
  try:
    data = _line(process, event, values)
    with _lock:
      if override := os.environ.get("NAV_LOG_PATH"):
        target = Path(override)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
      else:
        target = _current
        if target is None or not _usable(target, len(data), time.time()):
          target = _current = _pick(directory(), len(data))
      fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
      try:
        os.write(fd, data)
      finally:
        os.close(fd)
  except Exception:
    pass


def wanted(now: float | None = None) -> bool:
  """The nav model inputs setting, read at most twice a minute."""
  now = time.monotonic() if now is None else now
  if now - _wanted[0] >= 30.:
    _wanted[0] = now
    try:
      from openpilot.common.params import Params
      from openpilot.starpilot.navigation.nav_model_feed import enabled
      _wanted[1] = enabled(Params())
    except Exception:
      _wanted[1] = False
  return _wanted[1]


def _commit() -> str:
  value = _git_commit() or ""
  return value if re.fullmatch(r"[0-9a-f]{1,12}", value) else ""


def _drain() -> None:
  while True:
    try:
      process, event, gated, values = _pending.get()
      if gated and not wanted():
        continue
      if event == "start":
        values = values | {"commit": _commit()}
      write(process, event, **values)
    except Exception:
      pass


def post(process: str, event: str, *, gated: bool = False, **values) -> None:
  """Queue a line for the writer thread without waiting. gated: keep it only while the nav model inputs setting is on."""
  global _pending
  try:
    if _pending is None:
      _pending = queue.Queue(maxsize=64)
      threading.Thread(target=_drain, name="navlog", daemon=True).start()
    _pending.put_nowait((process, event, gated, values))
  except Exception:
    pass


def kind_word(value) -> str:
  value = str(value).lower()
  return value if value in KINDS else "other" if value else ""


def side_word(value) -> str:
  value = str(value).replace(" ", "").lower()
  return value if value in SIDES else "other" if value else ""


def status_word(value) -> str:
  """A name from one of our own enums."""
  return value if isinstance(value, str) and STATUS.fullmatch(value) else ""


def nav_word(value) -> str:
  return value if value in NAV_STATUS else "other" if value else ""


def _number(value, digits: int = 2):
  try:
    value = float(value)
  except (TypeError, ValueError):
    return None
  return round(value, digits) if math.isfinite(value) else None


class PromptLog:
  """The UI's side: one line each time the route prompt on screen appears, changes or goes away."""

  def __init__(self, write=None):
    self.write = write if write is not None else (lambda process, event, **values: post(process, event, gated=True, **values))
    self.shown = None

  def update(self, prompt) -> None:
    try:
      shown = None if prompt is None or prompt.signal_side is None else (prompt.cue, prompt.signal_side, bool(prompt.turn_imminent))
      if shown == self.shown:
        return
      self.shown = shown
      if shown is None:
        self.write("ui", "prompt", shown=False)
      else:
        self.write("ui", "prompt", shown=True, cue=status_word(shown[0]), side=side_word(shown[1]), imminent=shown[2],
                   dist_m=_number(prompt.distance_m, 0))
    except Exception:
      pass


class Recorder:
  """navmapd's side: what the model was fed and what the car did, twice a second near a routed turn or a blinker."""

  def __init__(self, write=post, ceiling=None):
    self.write = write
    self.ceiling = ceiling
    self.last_ns = 0
    self.started = False
    self.reset()

  def reset(self) -> None:
    self.sent = self.maps = self.maneuvers = self.drawn = self.frames = self.applied = self.age_ms = 0
    self.draw_sum = self.draw_max = 0.

  def packet(self, map_valid: bool, maneuver_valid: bool, draw_ms: float, drawn: bool = False) -> None:
    self.sent += 1
    self.maps += map_valid
    self.drawn += bool(map_valid and drawn)
    self.maneuvers += maneuver_valid
    self.draw_sum += draw_ms
    self.draw_max = max(self.draw_max, draw_ms)

  def model_frame(self, map_given: bool, age_ms: int) -> None:
    self.frames += 1
    self.applied += map_given
    if map_given:
      self.age_ms = max(self.age_ms, age_ms)

  def tick(self, sm, nav, now_ns: int, model_id: str = "") -> None:
    try:
      if not self.started:
        self.started = True
        self.write("navmapd", "start", model=model_id if re.fullmatch(r"[a-z0-9_]{1,32}", model_id) else "")
      cs = sm["carState"]
      step = nav.instruction if nav is not None else None
      guiding = nav is not None and nav.status == "guiding"
      distance = _number(step.distanceMeters, 0) if guiding else None
      near = (guiding and distance is not None and distance <= NEAR_M) or cs.leftBlinker or cs.rightBlinker
      if now_ns - self.last_ns < (NEAR_PERIOD_NS if near else FAR_PERIOD_NS):
        return
    except Exception:
      self.reset()
      return
    try:
      self.last_ns = now_ns
      cc, model, plan = sm["carControl"], sm["modelV2"], sm["longitudinalPlan"]
      lines = [_number(model.laneLines[i].y[0]) for i in (1, 2)] + [_number(model.laneLineProbs[i]) for i in (1, 2)] if len(model.laneLines) == 4 else None
      values = dict(
        sent=self.sent, maps=self.maps, drawn_maps=self.drawn, maneuvers=self.maneuvers,
        draw_ms=_number(self.draw_sum / self.sent, 1) if self.sent else None, draw_max_ms=_number(self.draw_max, 1) if self.sent else None,
        model_frames=self.frames, model_maps=self.applied, map_age_max_ms=self.age_ms,
        nav=nav_word(nav.status) if nav is not None else "", kind=kind_word(step.maneuverType) if guiding else "",
        side=side_word(step.maneuverModifier) if guiding else "", dist_m=distance,
        v=_number(cs.vEgo), a=_number(cs.aEgo), blinker="L" if cs.leftBlinker else "R" if cs.rightBlinker else "", gas=bool(cs.gasPressed), brake=bool(cs.brakePressed),
        wheel_deg=_number(cs.steeringAngleDeg, 1), torque=_number(cs.steeringTorque, 0), hands=bool(cs.steeringPressed),
        lat=bool(cc.latActive), long=bool(cc.longActive), sent_a=_number(cc.actuators.accel), exp=bool(sm["selfdriveState"].experimentalMode),
        model_a=_number(model.action.desiredAcceleration), model_curv=_number(model.action.desiredCurvature, 5), model_stop=bool(model.action.shouldStop),
        plan_a=_number(plan.aTarget), plan_src=status_word(str(plan.longitudinalPlanSource)), lane_change=status_word(str(model.meta.laneChangeState)), lines=lines)
      if self.ceiling is not None:
        values.update(self.ceiling(sm, now_ns))
      self.write("navmapd", "tick", **values)
    except Exception:
      pass
    finally:
      self.reset()
