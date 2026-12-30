"""Check local qlog/rlog segments before using them for stock tuning."""
import argparse
import json
import math
from pathlib import Path
import re
import warnings

SERVICE = "openpilot.starpilot.software.zerog_services"

# A shared host's total is context only. No part of it is charged to a module.
HOSTS = {
  SERVICE: "zerogd",
  "openpilot.selfdrive.ui.ui": "ui",
  "openpilot.selfdrive.ui.soundd": "soundd",
  "openpilot.selfdrive.car.card": "card",
  "openpilot.selfdrive.controls.controlsd": "controlsd",
  "openpilot.selfdrive.controls.plannerd": "plannerd",
  "openpilot.selfdrive.pandad.pandad": "pandad",
}


def header(init):
  records = [entry.value for entry in init.commands.entries if entry.key == "starpilot.settings.v1"]
  if len(records) != 1:
    return None
  try:
    settings = json.loads(records[0])
    info = settings["zeroG"]
    if info["schema"] != 1 or not isinstance(info["modules"], list):
      return None
    for module in info["modules"]:
      if (not isinstance(module.get("id"), str) or type(module.get("enabled")) is not bool or
          type(module.get("drivingCode")) is not bool or not isinstance(module.get("pythonModules", {}), dict)):
        return None
    overrides = settings.get("TorqueOverrideDocument", {})
    customized = {vehicle for vehicle, row in overrides.items()
                  if row.get("forceTorque") or any(isinstance(v, dict) and v.get("mode") == "custom" for v in row.values())}
    customized.update(vehicle for vehicle, row in settings.get("LateralControllerSelection", {}).items() if row.get("forceTorque"))
    return {**info, "gitCommit": init.gitCommit, "dirty": init.dirty, "savedTorqueOverrides": sorted(customized)}
  except (ValueError, KeyError, AttributeError, TypeError, RecursionError):
    return None


def concerns(info):
  if not info:
    return ["Missing or unreadable ZeroG snapshot"]
  reasons = []
  if info["dirty"]:
    reasons.append("Dirty checkout")
  if len(info["gitCommit"]) != 40 or any(c not in "0123456789abcdef" for c in info["gitCommit"]):
    reasons.append("Unknown StarPilot revision")
  if info["savedTorqueOverrides"]:
    reasons.append("Saved torque overrides, check the selected vehicle")
  if info.get("safeMode") is not False:
    reasons.append("Recovery or unknown boot state")
  if info.get("restartPending"):
    reasons.append("Restart pending")
  if info.get("tuning") != "noDrivingModule" or any(info.get(k) for k in ("runningSlot", "trialSlot", "confirmedSlot", "firmwareRequested")):
    reasons.append("Native module or uncertain tuning state")
  for row in info["modules"]:
    if row.get("running") or (row["enabled"] and (row["drivingCode"] or row.get("kind") not in ("Source", "Theme", "Sound", "Bundle"))):
      reasons.append("Check driving changes from " + row["id"])
  return reasons


def resources(module, rows, safe):
  item = {"id": module["id"], "source": module.get("source")}
  if not module.get("running") and (safe or not module["enabled"] or module.get("kind") in ("Source", "Port")):
    return {**item, "scope": "notRunning"}
  hosts = {"Theme": ["ui"], "Sound": ["soundd"], "Bundle": ["ui", "soundd"],
           "Vehicle": ["card"], "Port": ["card", "controlsd", "plannerd", "pandad"]}
  own = [row for row in rows if module.get("running") and row["scope"] == "moduleProcess"
         and row["module"] == item["id"] and row["source"] == item["source"]]
  return {**item, "scope": "moduleProcessesOnly" if own else "sharedOrUnmeasured",
          "processes": [{k: row[k] for k in ("process", "pid", "meanCpuPercentOneCore", "peakCpuPercentOneCore", "peakRssBytes")} for row in own],
          "sharedHosts": hosts.get(module.get("kind"), [])}


def process_owners(info):
  owners = {}
  if not info or info.get("safeMode") is not False:
    return owners
  slot = info.get("runningSlot")
  for module in info["modules"]:
    if module.get("running") is not True or module.get("kind") != "Port":
      continue
    source = module.get("source")
    if source is not None and not isinstance(source, str):
      continue
    identity = (module["id"], source)
    if module.get("system") is True:
      for name, change in module.get("pythonModules", {}).items():
        # A title shared by multiple packages doesn't identify an owner.
        owners[name] = None if name in owners else (*identity, change)
    manifest = module.get("manifest")
    if (isinstance(slot, str) and slot == module.get("slot") and re.fullmatch("[0-9a-f]{64}", slot)
        and isinstance(manifest, str) and re.fullmatch("[0-9a-f]{64}", manifest)
        and source and re.fullmatch("[0-9a-f]{20}", source)):
      key = (slot, manifest)
      owners[key] = None if key in owners else (*identity, "added")
  return owners


class Segment:
  """Consume one segment at a time. Never difference counters across boots or PID reuse."""
  def __init__(self):
    self.info = None
    self.headers = 0
    self.previous = {}
    self.processes = {}
    self.managed = {}
    self.samples = 0
    self.owners = {}
    self.speed_limits = []

  def record_speed_limit(self, event):
    # The priority stream is present in both logs. Avoid counting the rlog's logMessage copy twice.
    if not self.owners or len(self.speed_limits) >= 4096 or '"zerog.speed.v1"' not in event.errorLogMessage:
      return
    try:
      msg = json.loads(event.errorLogMessage)["msg"]
      if msg["event"] != "zerog.speed.v1":
        return
      owner = self.owners.get((self.info["runningSlot"], msg["manifest"]))
      before, limit = msg["beforeMps"], msg["limitMps"]
      if owner and type(before) in (float, int) and type(limit) in (float, int) and 0 <= limit < before <= 100:
        self.speed_limits.append({"logMonoTime": event.logMonoTime, "id": owner[0], "source": owner[1],
                                  "beforeMps": before, "limitMps": limit})
    except (ValueError, KeyError, TypeError, RecursionError):
      return

  def identify(self, proc):
    args = proc.cmdline
    # Service.start passes the active slot and manifest to a dedicated interpreter.
    if (self.owners and len(args) == 8 and args[1] == "-B" and args[2] == "-m" and args[3] == SERVICE
        and args[4] == "/data/starpilot/zerog" and args[7].isdigit()):
      owner = self.owners.get((args[5], args[6]))
      return ("zerogd.worker", *owner) if owner else None

    entry = args[0].strip() if args else ""
    owner = self.owners.get(entry)
    host = HOSTS.get(entry) or self.managed.get(proc.pid)
    if host in HOSTS.values() and (not owner or owner[2] == "added"):
      return host, None, None, None
    return (entry, *owner) if owner else None

  def add(self, event):
    kind = event.which()
    if kind == "initData":
      self.headers += 1
      self.info = header(event.initData)
      self.owners = process_owners(self.info) if self.headers == 1 else {}
    elif kind == "errorLogMessage" and event.valid:
      self.record_speed_limit(event)
    elif kind == "managerState" and event.valid:
      self.managed = {p.pid: p.name for p in event.managerState.processes if p.running and p.pid > 0}
    elif kind == "procLog" and event.valid:
      self.samples += 1
      current = {}
      for proc in event.procLog.procs:
        identity = self.identify(proc)
        if identity is None:
          continue
        name, module, source, change = identity
        stamp = event.logMonoTime
        ticks = proc.cpuUser + proc.cpuSystem
        if not math.isfinite(ticks) or ticks < 0 or not math.isfinite(proc.startTime) or stamp <= 0:
          continue
        key = (name, proc.pid, proc.startTime, module, source)
        current[key] = (stamp, ticks)
        row = self.processes.setdefault(key, {"process": name, "pid": proc.pid, "startTime": proc.startTime,
                                             "scope": "moduleProcess" if change == "added" else "sharedHost",
                                             "module": module, "source": source, "peakRssBytes": 0, "intervals": 0,
                                             "observedSeconds": 0., "cpuSeconds": 0., "peakCpuPercentOneCore": None})
        row["peakRssBytes"] = max(row["peakRssBytes"], proc.memRss)
        if key not in self.previous:
          continue
        previous_stamp, previous_ticks = self.previous[key]
        seconds = (stamp - previous_stamp) / 1e9
        used = ticks - previous_ticks
        if 0 < seconds <= 45 and used >= 0:
          row["intervals"] += 1
          row["observedSeconds"] += seconds
          row["cpuSeconds"] += used
          row["peakCpuPercentOneCore"] = max(row["peakCpuPercentOneCore"] or 0., 100 * used / seconds)
      self.previous = current

  def report(self):
    info = self.info if self.headers == 1 else None
    reasons = concerns(info)
    rows = []
    for value in self.processes.values():
      elapsed = value["observedSeconds"]
      rows.append({**value, "meanCpuPercentOneCore": 100 * value["cpuSeconds"] / elapsed if elapsed else None})
    return {"snapshot": info, "holdStockTuning": bool(reasons), "reasons": reasons, "procLogSamples": self.samples,
            "navigationSpeedProposals": self.speed_limits if info else [],
            "processes": rows, "moduleResources": [resources(m, rows, info.get("safeMode")) for m in info["modules"]] if info else []}


def analyze(events):
  segment = Segment()
  for event in events:
    segment.add(event)
  return segment.report()


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("logs", nargs="+", type=Path, help="Local qlog or rlog segments")
  parser.add_argument("--require-stock", action="store_true", help="Exit nonzero if any segment needs review")
  args = parser.parse_args()
  from openpilot.tools.lib.logreader import LogReader
  hold = False
  commits = set()
  for number, path in enumerate(args.logs):
    if not path.is_file():
      parser.error("Expected a local log file")
    with warnings.catch_warnings():
      warnings.filterwarnings("error", message="Corrupted events detected", category=RuntimeWarning)
      result = analyze(LogReader(str(path.resolve())))
    hold |= result["holdStockTuning"]
    commits.add((result["snapshot"] or {}).get("gitCommit"))
    print(json.dumps({"input": number, **result}, allow_nan=False))
  if len(commits) > 1:
    hold = True
    print(json.dumps({"holdStockTuning": True, "reasons": ["Mixed StarPilot revisions"]}))
  if hold and args.require_stock:
    raise SystemExit(1)


if __name__ == "__main__":
  main()
