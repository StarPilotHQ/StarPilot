"""Content-addressed restore points. Keep original inputs, never duplicate a built system slot."""
import hashlib
import json
import re
import time

LIMIT = 5


def entries(root, *, named=None):
  from openpilot.starpilot.zerog import MAX_STATE
  folder = root / "history"
  if not folder.is_dir() or folder.is_symlink():
    return
  for path in sorted(folder.glob("*.json"), reverse=True):
    if (path.is_symlink() or not re.fullmatch(r"\d{19}-[0-9a-f]{64}(?:-[A-Za-z0-9 _-]{1,40})?\.json", path.name)
        or named is not None and bool(path.stem[85:]) != named):
      continue
    try:
      if not path.is_file() or path.stat().st_size > MAX_STATE:
        continue
      raw = path.read_bytes()
      if hashlib.sha256(raw).hexdigest() != path.stem[20:84]:
        continue
      packages = json.loads(raw)
      if type(packages) is list and all(isinstance(p, dict) and {"id", "name", "version", "enabled", "source", "assets"} <= p.keys() for p in packages):
        yield path, packages
    except (OSError, ValueError, RecursionError):
      continue


def remember(root, raw, allowed, *, pending=False, name=""):
  from openpilot.starpilot.galaxy.zerog import save, sync_dir, require
  folder = root / "history"
  folder.mkdir(mode=0o700, exist_ok=True)
  require(not folder.is_symlink(), "Check restore point storage.")
  # A corrected clock must not replace an earlier checkpoint or prune the new one.
  latest = next(entries(root), None)
  stamp = max(time.time_ns(), int(latest[0].stem[:19]) + 1 if latest else 0)
  if name:
    require(type(name) is str and name.strip() and re.fullmatch("[A-Za-z0-9 _-]{1,40}", name), "Use up to 40 letters, digits, spaces or dashes.")
    saved = [path.stem[85:].casefold() for path, _ in entries(root, named=True)]
    require(name.casefold() not in saved and len(saved) < 8, "Choose a unique name. Keep up to eight named setups.")
  suffix = "-" + name if name else ""
  point = folder / f"{stamp:019d}-{hashlib.sha256(raw).hexdigest()}{suffix}.json"
  save(point, raw, allowed)
  sync_dir(folder)
  if not pending:
    prune(root)
  return point


def prune(root):
  from openpilot.starpilot.zerog import sync_dir
  expired = list(entries(root, named=False))[LIMIT:]
  if expired:
    for path, _ in expired:
      path.unlink(missing_ok=True)
    sync_dir(root / "history")


def summaries(root):
  return [{"key": path.stem, "name": path.stem[85:], "time": int(path.stem[:19]) // 1000000,
           "packages": [{k: p[k] for k in ("name", "version", "enabled", "source", "id", "manifest") if k in p} for p in items],
           "firmware": any(p["enabled"] and p.get("port", {}).get("firmware") for p in items)} for path, items in entries(root)]


def restore(root, key, sources, vehicle):
  from openpilot.starpilot.galaxy.zerog import Invalid, require, native, check_inputs, check_packages, clear_inferred_provider
  for path, packages in entries(root):
    if key != path.stem:
      continue
    check_packages(packages)
    for item in packages:
      require(item["source"] in sources, "Add the original source again before restoring its modules.")
      if item.get("slot"):
        native.approval(item)
        if isinstance(sources, dict):
          clear_inferred_provider(item, sources[item["source"]])
      for value in item["assets"].values():
        if isinstance(value, str):
          require(re.fullmatch("[0-9a-f]{64}", value) and any(
            not p.is_symlink() and p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == value for p in root.glob(value + ".*")),
            "A saved asset is missing or changed.")
      if item["enabled"]:
        require(not item.get("vehicles") or vehicle() in item["vehicles"], "This restore point needs a different vehicle.")
        require(native.provider_ready(item), native.PROVIDER_MESSAGE)
        check_inputs(item)
    return packages
  raise Invalid("Restore point missing or changed. Reload ZeroG.")
