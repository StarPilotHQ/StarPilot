"""The 3D Live View's own log: one JSON line per event from every process behind the view, in one size-capped file.

The renderer, object detector, navtilesd and StarPort all append here, so a drive's 3D view can be read in one place
(Galaxy, Send logs & get help, 3D Live View log; it also rides along in the StarPort logs ZIP). Each write opens,
appends one short line and closes, so writers in different processes never hold the file and a rotation by one is
seen by the next write of every other. Past MAX_BYTES the file becomes view3d.1.jsonl, so at most twice that is kept.
A write that fails is dropped: logging never stops the view.
"""
from __future__ import annotations

import json
import os
import threading
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path

NAME = "view3d.jsonl"
PREVIOUS = "view3d.1.jsonl"
MAX_BYTES = 1 << 20
MAX_LINE = 4000

_lock = threading.Lock()
_process = "ui"


def path() -> Path:
  if override := os.environ.get("VIEW3D_LOG_PATH"):
    return Path(override)
  root = os.environ.get("STARPORT_DIR") or os.environ.get("ANDROID_AUTO_DIR") or "/data/starport"
  return Path(root) / "logs" / NAME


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
  try:
    target = path()
    data = _line(event, values)
    with _lock:
      try:
        fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
      except FileNotFoundError:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
      try:
        if os.fstat(fd).st_size + len(data) > MAX_BYTES:
          os.close(fd)
          fd = -1
          try:
            if os.stat(target).st_size + len(data) > MAX_BYTES:
              os.replace(target, target.with_name(PREVIOUS))
          except OSError:
            pass
          fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        os.write(fd, data)
      finally:
        if fd >= 0:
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
