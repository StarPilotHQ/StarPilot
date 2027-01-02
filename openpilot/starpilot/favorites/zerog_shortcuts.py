"""Offer only explicitly declared driving shortcuts from the current confirmed ZeroG slot."""
import hashlib
import os
import time
from functools import partial

from openpilot.starpilot.favorites.state import FavoriteAction

PREFIX = "zerog:"


def _send(path, command, drive, authorized):
  from openpilot.starpilot.software import zerog_services as services
  now = time.monotonic()
  previous = services.read(path).get("time")
  if type(previous) in (int, float) and 0 <= now - previous <= services.SHORTCUT_LIFETIME:
    return False
  if not authorized():
    return False
  services.write(path, services.encode({"id": command, "time": now, "drive": drive}))
  return True


def shortcuts(drive=0, authorized=None):
  if not os.environ.get("STARPILOT_ZEROG_SLOT"):
    return {}
  from openpilot.starpilot.galaxy import zerog_panels as panels
  from openpilot.starpilot.software import zerog_extensions as ext, zerog_plan, zerog_services as services
  actions = {}
  try:
    for item in panels.running(panels.ROOT):
      commands = zerog_plan.shortcuts(item)
      if not commands or not ext.enabled(ext.spec(item)["service"], item.get("settingValues", {})):
        continue
      manifest = item["manifest"]
      ext.location(manifest)
      path = services.current() / manifest
      status = panels.service_status(path) if drive else {}
      ready = bool(drive and authorized and status.get("shortcutDrive") == drive and status.get("status") in ("Waiting", "Running"))
      for command, label in commands.items():
        # Persist the source, package and command identity across updates. Reject stale invocations on a new build or drive.
        identity = "\0".join((item["source"], item["id"], command))
        key = PREFIX + hashlib.sha256(identity.encode()).hexdigest()
        invoke = partial(_send, path.with_suffix(".shortcut"), command, drive, authorized) if ready else None
        actions[key] = FavoriteAction(key, f'{label} · {item["name"][:32]}', section="ZeroG", available=ready, invoke=invoke,
                                      reason="" if ready else "Available while the module is running onroad", token=f"{manifest}:{drive}")
  except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
    return {}
  return actions
