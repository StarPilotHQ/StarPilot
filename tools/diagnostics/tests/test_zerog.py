import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import mock

import pytest

from openpilot.cereal import log
from openpilot.tools.lib.logreader import LogReader, save_log
from tools.diagnostics import longitudinal, zerog


def header(modules=(), *, overrides=None, dirty=False, **fields):
  msg = log.Event.new_message(valid=True)
  init = msg.init("initData")
  init.gitCommit = "a" * 40
  init.dirty = dirty
  entry = init.init("commands").init("entries", 1)[0]
  entry.key = "starpilot.settings.v1"
  body = {"schema": 1, "safeMode": False, "modules": list(modules), "tuning": "noDrivingModule", **fields}
  entry.value = json.dumps({"zeroG": body, "TorqueOverrideDocument": overrides or {}}).encode()
  return msg


def sample(at, cpu, start=10.0):
  msg = log.Event.new_message(logMonoTime=int(at * 1e9), valid=True)
  processes = msg.init("procLog").init("procs", 3)
  for index, name in enumerate(("openpilot.helper", "openpilot.selfdrive.controls.controlsd", "openpilot.selfdrive.ui.ui")):
    proc = processes[index]
    proc.pid = 20 + index
    proc.startTime = start
    proc.cpuUser = cpu * (index + 1)
    proc.cpuSystem = cpu / 2
    proc.memRss = 1000 * (index + 1)
    proc.cmdline = [name, "private"]
  return msg


PORT = {"id": "test", "kind": "Port", "enabled": True, "running": True, "system": True, "drivingCode": True,
        "pythonModules": {"openpilot.helper": "added", "openpilot.selfdrive.controls.controlsd": "modified"}}


def test_speed_proposals_survive_qlog_and_require_a_unique_running_package(tmp_path):
  import logging
  from openpilot.common.logging_extra import SwagFormatter
  from openpilot.common.swaglog import cloudlog
  from openpilot.system.logmessaged import keep_in_qlog

  module = dict(PORT, slot="a" * 64, manifest="b" * 64, source="c" * 20)
  msg = {"event": "zerog.speed.v1", "manifest": module["manifest"], "beforeMps": 10., "limitMps": 7.}
  record = logging.LogRecord("test", logging.INFO, __file__, 1, msg, (), None)
  payload = SwagFormatter(cloudlog).format(record)
  assert keep_in_qlog(logging.INFO, payload)
  assert keep_in_qlog(logging.ERROR, "unrelated")
  assert not keep_in_qlog(logging.INFO, "unrelated " + payload)
  snapshot = header([module], runningSlot=module["slot"])
  event = log.Event.new_message(valid=True, logMonoTime=123, errorLogMessage=payload)
  duplicate = log.Event.new_message(valid=True, logMonoTime=123, logMessage=payload)
  path = str(tmp_path / "qlog.zst")
  save_log(path, [msg.as_reader() for msg in (snapshot, duplicate, event)])
  assert zerog.analyze(LogReader(path))["navigationSpeedProposals"] == [
    {"logMonoTime": 123, "id": "test", "source": module["source"], "beforeMps": 10., "limitMps": 7.}]
  assert longitudinal.analyze(LogReader(path))["zeroG"]["navigationSpeedProposals"][0]["limitMps"] == 7.
  for rows in ([], [module, module], [dict(module, running=False)], [dict(module, manifest="e" * 64)]):
    assert not zerog.analyze([header(rows, runningSlot=module["slot"]), event])["navigationSpeedProposals"]
  for value in ("", '"zerog.speed.v1"', json.dumps({"msg": dict(msg, limitMps=12)}), json.dumps({"msg": dict(msg, limitMps="x")})):
    assert not zerog.analyze([snapshot, log.Event.new_message(valid=True, errorLogMessage=value)])["navigationSpeedProposals"]


def test_segments_and_measured_process_scope(capsys):
  with TemporaryDirectory() as directory:
    paths = [str(Path(directory) / name) for name in ("qlog.zst", "rlog.zst")]
    for path, events in zip(paths, ([header()], [header([PORT], runningSlot="c" * 64), sample(20, 1), sample(50, 7)]), strict=True):
      save_log(path, [msg.as_reader() for msg in events])
    with mock.patch.object(sys, "argv", ["zerog", "--require-stock", *paths]), pytest.raises(SystemExit) as exc:
      zerog.main()
    assert exc.value.code == 1
    clean, active = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert not clean["holdStockTuning"] and active["holdStockTuning"]
    assert longitudinal.analyze(LogReader(paths[1]))["zeroG"] == {k: v for k, v in active.items() if k != "input"}
    owned, changed, shared = active["processes"]
    assert owned["module"] == "test" and owned["scope"] == "moduleProcess"
    assert owned["meanCpuPercentOneCore"] == 30 and owned["observedSeconds"] == 30
    assert changed["scope"] == shared["scope"] == "sharedHost"
    assert changed["meanCpuPercentOneCore"] == 50 and changed["module"] == "test"
    assert active["moduleResources"][0]["processes"][0]["meanCpuPercentOneCore"] == 30
    assert len(active["moduleResources"][0]["processes"]) == 1
    assert shared["peakRssBytes"] == 3000 and shared["module"] is None
    assert "private" not in json.dumps(active)


def test_restarted_process_gaps_and_invalid_counters():
  report = zerog.analyze([header([PORT]), sample(20, 1), sample(50, 5, 29), sample(100, 8, 29), sample(130, 1, 29)])
  assert len(report["processes"]) == 6
  assert all(row["meanCpuPercentOneCore"] is None for row in report["processes"])


def test_combined_slot_keeps_all_members():
  items = [dict(PORT, id=f"module-{n}") for n in range(40)]
  report = zerog.analyze([header(items)])
  assert report["holdStockTuning"] and len(report["snapshot"]["modules"]) == len(items)


def test_eligibility_is_conservative():
  theme = {"id": "test", "kind": "Theme", "enabled": True, "drivingCode": False, "settings": {"a": False}}
  port = {**PORT, "enabled": False, "running": False}
  clean = zerog.analyze([header([theme, port])])
  assert not clean["holdStockTuning"] and clean["snapshot"]["modules"][0]["settings"] == {"a": False}
  assert clean["moduleResources"][0]["scope"] == "sharedOrUnmeasured"
  assert clean["moduleResources"][0]["sharedHosts"] == ["ui"]
  assert clean["moduleResources"][1]["scope"] == "notRunning"
  legacy = header()
  legacy.initData.commands.entries[0].value = b'{}'
  for events in ([], [legacy], [header(), header()], [header([PORT])], [header([port], runningSlot="b" * 64)],
                 [header(dirty=True)], [header(safeMode=True)], [header(tuning="unknown")], [header(restartPending=True)],
                 [header(overrides={"car": {"friction": {"mode": "custom"}}})]):
    assert zerog.analyze(events)["holdStockTuning"]


SLOT = "b" * 64
SERVICE = "openpilot.starpilot.software.zerog_services"
WORKER = {**PORT, "source": "1" * 20, "manifest": "a" * 64, "slot": SLOT, "system": False, "pythonModules": {}}


def worker_sample(at, cpu, *, slot=SLOT, start=10.):
  msg = sample(at, cpu, start)
  first, second, supervisor = msg.procLog.procs
  for proc, manifest in ((first, WORKER["manifest"]), (second, "c" * 64)):
    proc.cmdline = ["/private/python", "-B", "-m", SERVICE, "/data/starpilot/zerog", slot, manifest, "4"]
  supervisor.cmdline = [SERVICE]
  return msg


@pytest.mark.parametrize("name", ["qlog.zst", "rlog.zst"])
def test_service_cpu_follows_source_and_manifest(tmp_path, name):
  second = dict(WORKER, source="2" * 20, manifest="c" * 64)
  events = [header([WORKER, second], runningSlot=SLOT), worker_sample(20, 1), worker_sample(50, 7)]
  path = str(tmp_path / name)
  save_log(path, [msg.as_reader() for msg in events])
  result = zerog.analyze(LogReader(path))
  first, second = result["moduleResources"]
  for resource, pid, cpu in ((first, 20, 30), (second, 21, 50)):
    assert resource["scope"] == "moduleProcessesOnly"
    process, = resource["processes"]
    assert process["pid"] == pid and process["meanCpuPercentOneCore"] == cpu
    assert process["peakRssBytes"] == (pid - 19) * 1000
  shared, = [p for p in result["processes"] if p["scope"] == "sharedHost"]
  assert shared["process"] == "zerogd" and shared["module"] is None
  assert "private" not in json.dumps(result)


def test_service_requires_unique_active_match():
  for modules, fields in (([WORKER], {"runningSlot": "d" * 64}), ([dict(WORKER, running=False)], {}),
                          ([WORKER, dict(WORKER, source="2" * 20)], {}), ([WORKER], {"safeMode": True}),
                          ([dict(WORKER, manifest=[])], {})):
    info = header(modules, **{"runningSlot": SLOT, **fields})
    result = zerog.analyze([info, worker_sample(20, 1)])
    assert all(p["scope"] == "sharedHost" for p in result["processes"])
  events = [header([WORKER], runningSlot=SLOT), worker_sample(20, 1), worker_sample(30, 2, slot="d" * 64),
            worker_sample(40, 3), worker_sample(50, 4, start=45.)]
  workers = zerog.analyze(events)["moduleResources"][0]["processes"]
  assert len(workers) == 2 and all(p["meanCpuPercentOneCore"] is None for p in workers)


def test_worker_arguments_are_not_matched_by_hash_alone():
  for index, value in ((2, "-c"), (3, "another.service"), (4, "/private"), (7, "invalid")):
    event = worker_sample(20, 1)
    event.procLog.procs[0].cmdline[index] = value
    result = zerog.analyze([header([WORKER], runningSlot=SLOT), event])
    assert not result["moduleResources"][0]["processes"]
    assert "private" not in json.dumps(result)


def test_shared_titles_and_ambiguous_owners_never_charge_a_package():
  items = [dict(PORT, source="1" * 20), dict(PORT, source="2" * 20, pythonModules={"openpilot.helper": "added", SERVICE: "added"})]
  event = sample(20, 1)
  event.procLog.procs[2].cmdline = [SERVICE]
  result = zerog.analyze([header(items), event])
  assert all(not m["processes"] for m in result["moduleResources"])
  assert {r["process"] for r in result["processes"]} == {"openpilot.selfdrive.controls.controlsd", "zerogd"}
