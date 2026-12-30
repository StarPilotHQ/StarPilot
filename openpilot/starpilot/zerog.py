"""ZeroG runtime and early boot recovery. Keep this independent of vehicle imports."""
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import stat
import time
import secrets

ROOT = Path("/data/starpilot/zerog")
MAX_STATE = 256 * 1024
EMPTY = {"sources": [], "installed": [], "active": {}}


def safe_mode(root=ROOT):
  return (root / "safe-mode").is_file()


def request_safe_mode(root=ROOT):
  # Independent of Galaxy, the active port, and even a readable state.json.
  root.mkdir(mode=0o700, parents=True, exist_ok=True)
  if root.is_symlink():
    raise ValueError("Invalid ZeroG directory")
  fd = os.open(root / "safe-mode", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
  try:
    os.fsync(fd)
  finally:
    os.close(fd)
  sync_dir(root)


def sync_dir(root):
  fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
  try:
    os.fsync(fd)
  finally:
    os.close(fd)


def read_state(root):
  path = root / "state.json"
  try:
    info = path.lstat()
  except FileNotFoundError:
    return {"sources": [], "installed": [], "active": {}}
  if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_STATE:
    raise ValueError("Invalid ZeroG state")
  state = json.loads(path.read_bytes())
  if type(state) is not dict or not EMPTY.keys() <= state.keys() <= EMPTY.keys() | {"hidden", "native"}:
    raise ValueError("Unknown ZeroG state format")
  if (type(state["active"]) is not dict or type(state.get("native", {})) is not dict or
      any(type(items) is not list or not all(isinstance(v, str) for v in items) for items in (state["sources"], state.get("hidden", []))) or
      type(state["installed"]) is not list or any(type(i) is not dict or type(i.get("enabled")) is not bool or
      not all(isinstance(i.get(k), str) for k in ("id", "source", "name", "kind")) for i in state["installed"])):
    raise ValueError("Damaged ZeroG package list")
  if safe_mode(root):
    for item in state["installed"]:
      item["enabled"] = False
    state["active"] = {}
    state.pop("native", None)
  return state


@lru_cache(maxsize=2)
def _active(root, identity):
  value = read_state(root)["active"]
  return value if type(value) is dict else {}


def active(root=ROOT):
  try:
    if safe_mode(root):
      return {}
    info = (root / "state.json").lstat()
    return _active(root, (info.st_ino, info.st_ctime_ns, info.st_size))
  except (OSError, ValueError, TypeError, RecursionError):
    return {}


def module_settings(module_id, *, source=None, root=ROOT):
  """Read once at module startup. Native ports default to the running slot."""
  try:
    slot = os.environ.get("STARPILOT_ZEROG_SLOT")
    match = None
    for item in read_state(root)["installed"]:
      if item["id"] != module_id or not item["enabled"] or item["kind"] == "Source":
        continue
      if item.get("slot") and item["slot"] != slot:
        continue
      if item["source"] == source or (source is None and slot and item.get("slot") == slot):
        if match is not None:
          return {}  # Two sources provide this ID. Require the explicit source.
        match = dict(item.get("settingValues", {}))
    return match or {}
  except (OSError, ValueError, KeyError, TypeError, RecursionError):
    pass
  return {}


def module_snapshot(module_id, name, *, source=None, root=ROOT):
  """Read at startup, outside the control loop. Missing, ambiguous or incomplete data returns None."""
  from openpilot.starpilot.software import zerog_extensions as ext
  from openpilot.starpilot.software.zerog_snapshots import Snapshots
  try:
    items = ext.active(root, os.environ.get("STARPILOT_ZEROG_SLOT", ""))
    matches = [i for i in items if i["id"] == module_id and (source is None or i["source"] == source)]
    if len(matches) == 1:
      return Snapshots(root, matches[0]).read(name)
  except (OSError, ValueError, KeyError, TypeError, RecursionError):
    pass
  return None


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
    layers = active(root).get("starboard", [])
    if not theme and not layers:
      return document
    merged = {**document, **{k: theme[k] for k in ("palette", "widgetColors", "roadColors") if theme and k in theme}}
    for layer in layers:
      if "palette" in layer:
        merged["palette"] = {**merged["palette"], **layer["palette"]}
      for key in ("roadColors", "widgetColors"):
        if key not in layer:
          continue
        profiles = dict(merged[key])
        for profile, overrides in layer[key].items():
          if key == "widgetColors":
            overrides = {name: {**profiles[profile].get(name, {}), **colors} for name, colors in overrides.items()}
          profiles[profile] = {**profiles[profile], **overrides}
        merged[key] = profiles
    merged = validate_document(merged)
    if sticker := asset("sticker.png", root):
      merged["zeroGSticker"] = str(sticker)
    return merged
  except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
    return document


def start_attempt(root):
  """Arm before importing a port. A power cut or hung display cannot erase this marker."""
  marker = root / "starting"
  try:
    state = None if safe_mode(root) else read_state(root)
  except (ValueError, RecursionError):
    request_safe_mode(root)
    state = None
  if marker.exists():
    # Retire the old attempt even if the package list needs repair. Otherwise
    # leaving Safe Mode after repair sends the next clean boot back into it.
    native = state.get("native", {}) if state else {}
    if state and not (native.get("trial") and native.get("good")):
      request_safe_mode(root)
    marker.unlink()
    sync_dir(root)
  if state is None or safe_mode(root):
    return ""
  if not state["active"] and not any(i.get("slot") and i["enabled"] for i in state["installed"]):
    return ""
  token = secrets.token_hex(16)
  with marker.open("x") as f:
    f.write(token)
    f.flush()
    os.fsync(f.fileno())
  sync_dir(root)
  return token


def boot(root):
  """Select a verified runtime for the launcher, or leave the stock environment alone."""
  from openpilot.starpilot.software.zerog_compat import exclusive

  with exclusive(ValueError):
    token = start_attempt(root)
    if not token:
      if safe_mode(root):
        return ""
      # Retire a previous build and check any enabled package's requirements
      # even if this boot does not need a startup watchdog.
      state = read_state(root)
      meta = state.get("native", {})
      if not (meta.get("good") or meta.get("trial") or any(i["enabled"] for i in state["installed"])):
        return ""

    from openpilot.starpilot.software import zerog_native
    active = zerog_native.activate(root)
    if token and active:
      item = zerog_native.selected(read_state(root))
      if item and item["slot"] == active.name:
        port = item.get("port", {})
        return " ".join((token, active.name, "panda" if port.get("firmware") else "release", "system" if port.get("system") else "overlay"))
    return token


def pending(root, token):
  try:
    return bool(token) and (root / "starting").read_text() == token
  except FileNotFoundError:
    return False


def display_ready(root, token):
  if pending(root, token):
    (root / "starting").unlink()


def watch_start(root, token, timeout=90):
  # Run in the stock Python environment, separately from manager and the normal UI.
  deadline = time.monotonic() + timeout
  while pending(root, token):
    if time.monotonic() >= deadline:
      if (root / "traceback").is_file() and (root / "traceback").read_text() == token:
        return False
      # Do not cover a driving screen. The next boot will recover even without a display.
      params = Path(os.environ.get("PARAMS_ROOT", "/data/params")) / "d"
      for name in ("IsOnroad", "IsEngaged"):
        try:
          if (params / name).read_bytes() == b"1":
            return False
        except FileNotFoundError:
          pass
      return pending(root, token)
    time.sleep(1)
  return False


if __name__ == "__main__":
  import sys
  if sys.argv[1] == "boot":
    if selection := boot(ROOT):
      print(selection)
  elif sys.argv[1] == "watch" and watch_start(ROOT, sys.argv[2]):
    screen = Path(__file__).resolve().parents[1] / "system/ui/text.py"
    os.execv(sys.executable, [sys.executable, str(screen), "StarPilot is taking too long to start. Park before using Safe Mode."])
