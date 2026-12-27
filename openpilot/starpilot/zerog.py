"""Data-only runtime for ZeroG. The Galaxy installer owns the atomic state file."""
from functools import lru_cache
import json
from pathlib import Path
import re
import stat

ROOT = Path("/data/starpilot/zerog")
MAX_STATE = 256 * 1024
EMPTY = {"sources": [], "installed": [], "active": {}}


def read_state(root):
  path = root / "state.json"
  try:
    info = path.lstat()
  except FileNotFoundError:
    return {"sources": [], "installed": [], "active": {}}
  if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_STATE:
    raise ValueError("Invalid ZeroG state")
  state = json.loads(path.read_bytes())
  if type(state) is not dict or state.keys() != EMPTY.keys():
    raise ValueError("Unknown ZeroG state format")
  return state


@lru_cache(maxsize=2)
def _active(root, identity):
  value = read_state(root)["active"]
  return value if type(value) is dict else {}


def active(root=ROOT):
  try:
    info = (root / "state.json").lstat()
    return _active(root, (info.st_ino, info.st_ctime_ns, info.st_size))
  except (OSError, ValueError, TypeError, RecursionError):
    return {}


def asset(key, root=ROOT):
  digest = active(root).get(key)
  if isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest):
    path = root / (digest + Path(key).suffix)
    try:
      if stat.S_ISREG(path.lstat().st_mode):
        return path
    except OSError:
      pass
  return None


def themed(document, root=ROOT):
  from openpilot.starpilot.ui.onroad_customization import validate_document
  try:
    theme = active(root).get("theme.json")
    if not theme:
      return document
    merged = validate_document({**document, **{k: theme[k] for k in ("palette", "widgetColors", "roadColors") if k in theme}})
    if sticker := asset("sticker.png", root):
      merged["zeroGSticker"] = str(sticker)
    return merged
  except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
    return document
