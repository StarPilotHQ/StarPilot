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
