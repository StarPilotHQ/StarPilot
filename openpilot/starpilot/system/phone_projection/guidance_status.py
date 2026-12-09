from __future__ import annotations

import json
import os
import time
from pathlib import Path

STATUS_PATH = Path("/tmp/starpilot-carplay-guidance.json")


def write_status(state: str, message: str, phone: str, app: str = "", supported: bool | None = None, path: Path = STATUS_PATH) -> None:
  value = {"state": state, "message": message, "phone": phone, "app": app, "supported": supported, "updated": time.monotonic()}
  temporary = path.with_name(path.name + ".tmp")
  try:
    temporary.write_text(json.dumps(value))
    os.replace(temporary, path)
  except OSError:
    pass


def read_status(path: Path = STATUS_PATH, clock=time.monotonic) -> dict | None:
  try:
    value = json.loads(path.read_text())
    if not 0 <= clock() - float(value["updated"]) <= 30:
      return None
    return {key: value.get(key) for key in ("state", "message", "phone", "app", "supported")}
  except (OSError, ValueError, KeyError, TypeError):
    return None
