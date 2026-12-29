"""Check local qlog/rlog segments before using them for stock tuning."""
import argparse
import json
import math
from pathlib import Path
import warnings

# A shared host's total is context only. No part of it is charged to a module.
HOSTS = {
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
    if info["schema"] != 1 or not isinstance(info["modules"], list) or len(info["modules"]) > 32:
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
  own = [row for row in rows if row["scope"] == "moduleProcess" and row["module"] == module["id"]] if module.get("running") else []
  return {**item, "scope": "moduleProcessesOnly" if own else "sharedOrUnmeasured",
          "processes": [{k: row[k] for k in ("process", "pid", "meanCpuPercentOneCore", "peakCpuPercentOneCore", "peakRssBytes")} for row in own],
          "sharedHosts": hosts.get(module.get("kind"), [])}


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

  def add(self, event):
    kind = event.which()
    if kind == "initData":
      self.headers += 1
      self.info = header(event.initData)
      for module in (self.info or {}).get("modules", []):
        if module.get("running") is True and module.get("system") is True:
          for name, change in module.get("pythonModules", {}).items():
            self.owners[name] = (module["id"], change)
    elif kind == "managerState" and event.valid:
      self.managed = {p.pid: p.name for p in event.managerState.processes if p.running and p.pid > 0}
    elif kind == "procLog" and event.valid:
      self.samples += 1
      current = {}
      for proc in event.procLog.procs:
        entry = proc.cmdline[0].strip() if proc.cmdline else ""
        host = HOSTS.get(entry) or self.managed.get(proc.pid)
        owner, change = self.owners.get(entry, (None, None))
        if not owner and host not in HOSTS.values():
          continue
        name = entry if owner else host
        stamp = event.logMonoTime
        ticks = proc.cpuUser + proc.cpuSystem
        if not math.isfinite(ticks) or ticks < 0 or not math.isfinite(proc.startTime) or stamp <= 0:
          continue
        key = (name, proc.pid, proc.startTime)
        current[key] = (stamp, ticks)
        row = self.processes.setdefault(key, {"process": name, "pid": proc.pid, "startTime": proc.startTime,
                                             "scope": "moduleProcess" if change == "added" else "sharedHost",
                                             "module": owner, "peakRssBytes": 0, "intervals": 0,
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
