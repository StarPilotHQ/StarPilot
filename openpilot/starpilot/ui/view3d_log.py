"""The 3D Live View's own log: one JSON line per event from every process behind the view, in one size-capped file.

The renderer, object detector, navtilesd and StarPort all append here, so a drive's 3D view can be read in one place
(Galaxy, Send logs & get help, Individual log files; the newest also ride along in the StarPort logs ZIP). Each write
opens, appends one short line and closes, so writers in different processes never hold the file. Every file is named
for the UTC time it was started, view3d-YYYY-MM-DD-HHMMSS.jsonl. A new one starts past MAX_BYTES or after IDLE_GAP_S
with no writes (a new drive), and only the newest MAX_FILES are kept. A write that fails is dropped: logging never
stops the view.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import threading
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path

FILE_NAME = re.compile(r"view3d(?:-\d{4}-\d{2}-\d{2}-\d{6}(?:-\d)?|\.1)?\.jsonl")
LOCK_NAME = ".view3d.lock"
MAX_BYTES = 1 << 20
MAX_FILES = 10
IDLE_GAP_S = 10 * 60
MAX_LINE = 4000

_lock = threading.Lock()
_process = "ui"
_current: Path | None = None


def directory() -> Path:
  root = os.environ.get("STARPORT_DIR") or os.environ.get("ANDROID_AUTO_DIR") or "/data/starport"
  return Path(root) / "logs"


def files(folder: Path | None = None) -> list[Path]:
  """The 3D view logs in ``folder``, newest first."""
  folder = folder if folder is not None else directory()
  found = []
  try:
    for entry in os.scandir(folder):
      if FILE_NAME.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
        found.append((entry.stat(follow_symlinks=False).st_mtime, entry.name))
  except OSError:
    return []
  return [folder / name for _, name in sorted(found, reverse=True)]


def _new_name(folder: Path, now: float) -> Path:
  stamp = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d-%H%M%S")
  for suffix in ("", *(f"-{i}" for i in range(2, 10))):
    candidate = folder / f"view3d-{stamp}{suffix}.jsonl"
    if not candidate.exists():
      return candidate
  return candidate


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
    if existing and existing[0].name.startswith("view3d-") and _usable(existing[0], size, now):
      return existing[0]
    target = _new_name(folder, now)
    os.close(os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600))
    for old in files(folder)[MAX_FILES:]:
      try:
        old.unlink()
      except OSError:
        pass
    return target
  finally:
    os.close(lock)


def set_process(name: str) -> None:
  global _process
  _process = name


def _line(event: str, values: dict) -> bytes:
  record = {"t": datetime.now(UTC).isoformat(timespec="milliseconds"), "mono_s": round(time.monotonic(), 3),
            "proc": _process, "pid": os.getpid(), "event": event, **values}
  text = json.dumps(record, default=str, separators=(",", ":"))
  if len(text) > MAX_LINE:
    text = json.dumps({k: record[k] for k in ("t", "mono_s", "proc", "pid", "event")} | {"truncated": text[:MAX_LINE]},
                      separators=(",", ":"))
  return (text + "\n").encode()


def versions() -> dict:
  """Branch, commit and version of the running build, for a start line."""
  try:
    from openpilot.common.params import Params
    params = Params()
    out = {}
    for key, name in (("GitBranch", "branch"), ("GitCommit", "commit"), ("Version", "version")):
      value = params.get(key)
      if isinstance(value, bytes):
        value = value.decode(errors="replace")
      out[name] = value[:12] if name == "commit" and value else value
    return out
  except Exception:
    return {}


def write(event: str, **values) -> None:
  if "PYTEST_CURRENT_TEST" in os.environ and "VIEW3D_LOG_PATH" not in os.environ:
    return
  global _current
  try:
    data = _line(event, values)
    with _lock:
      if override := os.environ.get("VIEW3D_LOG_PATH"):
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


def exception(event: str, **values) -> None:
  """write() with the current exception's type, message and the last frames of its traceback."""
  try:
    values["error"] = traceback.format_exc(limit=8)[-2500:]
  except Exception:
    pass
  write(event, **values)
