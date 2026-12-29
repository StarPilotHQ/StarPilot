"""Galaxy renders typed contributions. No package JS, template compilation or credential access."""
import json
import os
import time

from openpilot.starpilot.software import zerog_extensions as ext
from openpilot.starpilot.software import zerog_services as services
from openpilot.starpilot.zerog import ROOT, read_state, safe_mode


def running(root):
  slot = os.environ.get("STARPILOT_ZEROG_SLOT", "")
  if not slot or safe_mode(root):
    return []
  state = read_state(root)
  meta = state.get("native", {})
  if meta.get("trial") or (meta.get("good") or {}).get("slot") != slot:
    return []
  return [i for i in state["installed"] if i["enabled"] and i.get("slot") == slot and i.get("consent") == i.get("manifest") and ext.spec(i)]


def surfaces(root=ROOT):
  return sorted({v["surface"] for i in running(root) for v in ext.spec(i).get("views", [])
                 if v["surface"].startswith("galaxy") and ext.enabled(v, i.get("settingValues", {}))})


def panels(root=ROOT):
  result = []
  for item in running(root):
    cfg = ext.spec(item)
    values = item.get("settingValues", {})
    manifest = item["manifest"]
    path = services.current() / manifest
    views = [v for v in cfg.get("views", []) if v["surface"].startswith("galaxy") and ext.enabled(v, values)]
    status = services.read(path.with_suffix(".status")) if cfg.get("service") else {}
    if status.get("status") == "Running" and time.monotonic() - status.get("updated", 0) > 10:
      status = {"status": "Stopped"}
    data = services.read(path) if status.get("status") == "Running" else {}
    keys = {v.get(k) for v in views for k in ("key", "chart")}
    plan = json.loads((ext.folder(root, item).parent / "index.json").read_bytes())[manifest]
    result.append({"manifest": manifest, "dynamic": bool(cfg.get("service")), "name": item["name"], "views": views, "status": status, "plan": plan,
                   "data": {k: v for k, v in data.items() if k in keys}})
  return result


def action(payload, allowed, root=ROOT):
  from openpilot.starpilot.galaxy.zerog import require, Invalid
  require(allowed(), "Park and connect directly to Galaxy.")
  require(isinstance(payload.get("command"), str) and payload.get("manifest"), "Invalid action")
  for item in running(root):
    if item["manifest"] != payload["manifest"]:
      continue
    extension = ext.spec(item)
    cfg = extension.get("service", {})
    settings = item.get("settingValues", {})
    require("action" in cfg.get("events", []) and ext.enabled(cfg, settings) and cfg.get("mode") != "driving", "Service is unavailable.")
    require(any(v.get("action") == payload["command"] and ext.enabled(v, settings) for v in extension.get("views", [])),
            "Unknown extension action.")
    path = services.current() / item["manifest"]
    require(services.read(path.with_suffix(".status")).get("status", "Waiting") in ("Waiting", "Running"), "Service stopped.")
    request = path.with_suffix(".request")
    require(path.parent.is_dir() and not path.parent.is_symlink() and services.read(request).get("expires", 0) < time.monotonic(),
            "Service is busy or hasn't started.")
    require(allowed(), "Park before using this action.")
    services.write(request, services.encode({"id": payload["command"], "expires": time.monotonic() + 4}))
    return
  raise Invalid("Extension changed. Reload ZeroG.")
