import json

import pytest

from openpilot.cereal import messaging
from openpilot.starpilot.aol.wire import INTENT_SERVICE, IntentState, encode_intent
from openpilot.starpilot.galaxy import zerog
from openpilot.starpilot.galaxy.tests.test_zerog_extensions import SOURCE, module, package
from openpilot.starpilot.software import zerog_compat, zerog_extensions as ext, zerog_services as services

MS = 1_000_000


def audio(*events):
  item = module(["python", "vehicle", "audio"], service={"events": list(events)}, sounds=dict.fromkeys(events, "extension/sample.wav"))
  files = {"extension/service.py": b"def handle(event, data, context): return None", "extension/sample.wav": b"test"}
  return item, files


def test_audio_contract():
  for level, names in [(10, ("engage", "disengage", "onroad", "offroad")), (15, ext.DRIVE_EVENTS)]:
    item, files = audio(*names)
    package(item, files)
    assert zerog.parse_group(SOURCE, {"format": level, "modules": [item]})
  with pytest.raises(zerog.Invalid, match="format 15"):
    zerog.parse_group(SOURCE, {"format": 14, "modules": [item]})
  for access in ("audio", "vehicle"):
    broken, files = audio("lead_acquired")
    broken["port"]["extension"]["access"].remove(access)
    with pytest.raises(zerog.Invalid, match=access):
      package(broken, files)
  item["port"]["extension"]["service"]["events"].remove("slc_confirmed")
  with pytest.raises(zerog.Invalid, match="Missing audio"):
    package(item, files)
  with pytest.raises(zerog.Invalid, match="Unknown event"):
    package(*audio("arbitrary"))


@pytest.mark.parametrize("feature,reason", [("DriveEvents", "driving events"), ("Shortcuts", "shortcuts"), ("RoadCardSize", "road card sizes")])
def test_update_requires_event_support(tmp_path, feature, reason):
  if feature == "RoadCardSize":
    view = {"surface": "road", "id": "status", "title": "Status", "shape": "round", "size": 54}
    pkg = package(module(["display"], views=[view]), {"extension/content.json": b"{}"})
  elif feature == "Shortcuts":
    from openpilot.starpilot.galaxy.tests.test_zerog_extensions import shortcut_module
    pkg = package(shortcut_module(), {"extension/service.py": b"def handle(event, data, ctx): pass"})
  else:
    pkg = package(*audio("green_light"))
  (tmp_path / "state.json").write_text(json.dumps({"installed": [pkg], "active": {}, "sources": []}))
  api = {"Port": 1, "ExternalPort": 1, "SystemRebuild": 1, "Extensions": 1}

  def git(command, *args):
    if command == "rev-parse":
      return "a" * 40
    if command == "ls-tree":
      return "100644 blob 123" if args[-1] == zerog_compat.API else ""
    assert command == "show" and args[-1].endswith(":" + zerog_compat.API)
    return json.dumps(api)

  with pytest.raises(ValueError, match="incompatible"):
    zerog_compat.check_revision(git, "HEAD", tmp_path)
  assert reason in (tmp_path / "blocked.json").read_text()
  api[feature] = 1
  zerog_compat.check_revision(git, "HEAD", tmp_path)
  assert not (tmp_path / "blocked.json").exists()


class Samples(dict):
  def __init__(self, *events):
    self.events = services.Events(events)
    self.now, self.drive, self.seq = 10_000 * MS, 9_000 * MS, 0
    self.seen = dict.fromkeys(self.events.topics, True)
    self.alive, self.valid, self.updated = self.seen.copy(), self.seen.copy(), self.seen.copy()
    self.logMonoTime = {}
    for name in self.events.topics:
      if name != INTENT_SERVICE:
        self[name] = getattr(messaging.new_message(name, valid=True), name)
    self["deviceState"].started = True

  def step(self, *, armed=False, pause=False, producer="card", age=None, dt=260):
    self.now += dt * MS
    self.seq += 1
    self["deviceState"].startedMonoTime = self.drive
    for name in self.events.topics:
      stamp = self.now - (age or {}).get(name, 0) * MS
      self.logMonoTime[name] = stamp
      if name == INTENT_SERVICE:
        self[name] = encode_intent(IntentState(producer, self.seq, stamp, stamp, stamp + 30 * MS, False, False, pause, True, lateralArmed=armed))
      elif name == "aolAxisState":
        axis = self[name]
        axis.sequence = self.seq
        axis.sourceCarStateMonoTime = axis.observedMonoTime = stamp
        axis.validUntilMonoTime = stamp + 30 * MS
        axis.intentProducerSessionId = producer
      elif name == "slcState":
        state = self[name]
        state.frameMonoTime = stamp
        scene = state.conditionalMode
        scene.observedMonoTime = scene.modelMonoTime = scene.carStateMonoTime = stamp
        scene.validUntilMonoTime = stamp + 150 * MS
        scene.driveStartMonoTime = self.drive
        scene.sequence = self.seq
    changes = self.events.sample(self, self.now / 1e9)
    return {k: v for k, v in changes.items() if k in self.events.requested}


def test_subscribe_only_for_requested_events():
  assert services.Events(["tick"]).topics == ["deviceState"]
  assert services.Events(["engage"]).topics == ["deviceState", "selfdriveState"]
  assert services.Events(["lead_lost"]).topics == ["deviceState", "radarState"]
  assert services.Events(["green_light"]).topics == ["deviceState", "selfdriveState"]
  assert services.Events(["stop_confirmed"]).topics == ["deviceState", "slcState"]
  assert services.Events(["slc_detected"]).topics == ["deviceState", "slcState"]


def test_independent_engagement():
  sm = Samples("engage", "disengage", "aol_engage", "aol_disengage", "longitudinal_engage", "longitudinal_disengage")
  axis, state = sm["aolAxisState"], sm["selfdriveState"]
  axis.qualified, axis.sessionId = True, "axis"
  assert sm.step() == {}
  assert sm.step(armed=True) == {}
  axis.desiredLateral = axis.lateralActive = True
  assert sm.step(armed=True) == {}
  axis.nativeAcknowledged = True
  assert sm.step(armed=True) == {"aol_engage": {}}
  axis.lateralActive = False
  assert not sm.step(armed=True)
  axis.lateralActive = True
  assert not sm.step(armed=True)
  state.enabled = True
  changes = sm.step(armed=True)
  assert changes == {"engage": {}, "longitudinal_engage": {}}
  assert services.sound_event(changes, {"engage", "longitudinal_engage"}) == "longitudinal_engage"
  assert services.sound_event(changes, {"engage"}) == "engage"
  assert sm.step(armed=True, pause=True) == {"longitudinal_disengage": {}}
  assert sm.step(armed=True) == {"longitudinal_engage": {}}
  assert sm.step() == {"aol_disengage": {}}
  state.enabled = False
  assert sm.step() == {"disengage": {}, "longitudinal_disengage": {}}
  assert not sm.step(armed=True, producer="restart")
  assert not sm.step(armed=True, producer="restart", age={"aolAxisState": 40})


def test_consistent_fresh_lead():
  sm = Samples("lead_acquired", "lead_lost")
  lead = sm["radarState"].leadOne
  assert not sm.step()
  lead.present = True
  assert not sm.step()
  assert sm.step() == {"lead_acquired": {}}
  lead.present = False
  assert not sm.step()
  lead.present = True
  assert not sm.step()
  lead.present = False
  assert not sm.step()
  assert sm.step() == {"lead_lost": {}}
  lead.present = True
  assert not sm.step()
  assert not sm.step(age={"radarState": 200})
  assert not sm.step()
  sm.valid["radarState"] = False
  lead.present = False
  assert not sm.step()
  sm.valid["radarState"] = True
  assert not sm.step()
  sm["deviceState"].started = False
  assert not sm.step()
  sm.drive = sm.now
  sm["deviceState"].started = lead.present = True
  assert not sm.step()


def test_departure_alerts():
  sm = Samples("lead_departure", "green_light")
  state = sm["selfdriveState"]
  assert not sm.step()
  state.alertType = "leadDeparting/warning"
  assert sm.step() == {"lead_departure": {}}
  assert not sm.step()
  state.alertType = "other/warning"
  assert not sm.step()
  state.alertType = "greenLight/warning"
  assert sm.step() == {"green_light": {}}
  assert not sm.step()
  assert not sm.step(dt=1100)


def test_stop_scene():
  sm = Samples("stop_confirmed")
  scene = sm["slcState"].conditionalMode
  scene.version, scene.sessionId = 1, "a" * 32
  scene.settingsRevision, scene.settingsFingerprint, scene.status = 1, "b" * 64, "proposed"
  assert not sm.step()
  scene.perceivedStop = True
  assert sm.step() == {"stop_confirmed": {}}
  assert not sm.step()
  scene.perceivedStop = False
  assert not sm.step()
  scene.sessionId, scene.perceivedStop = "c" * 32, True
  assert not sm.step()


def test_speed_limit_detection_prompt_and_approval():
  sm = Samples("slc_detected", "slc_confirmation_requested", "slc_confirmed")
  state = sm["slcState"]
  sm["selfdriveState"].enabled = True
  state.enabled, state.sessionId = True, "session"
  assert not sm.step()
  state.observationKind, state.speedLimit, state.source = "valid", 20., "map"
  assert sm.step() == {"slc_detected": {"speedLimitMps": 20.}}
  state.source = "dashboard"
  assert not sm.step()
  state.pendingSpeedLimit = state.speedLimit
  state.pendingSource = state.source
  state.hasPending, state.decisionId, state.presentationId = True, 2, 3
  state.pendingSinceMonoTime = sm.now
  assert sm.step() == {"slc_confirmation_requested": {"speedLimitMps": 20.}}
  assert not sm.step()
  state.hasPending = False
  state.hasAccepted, state.acceptedSource, state.acceptedSpeedLimit = True, state.source, 20.
  state.acceptedMonoTime = sm.now
  assert sm.step() == {"slc_confirmed": {"speedLimitMps": 20.}}
  assert not sm.step()
  state.decisionId, state.hasPending, state.automaticAdoptionPending = 3, True, True
  assert not sm.step()
  state.automaticAdoptionPending, state.pendingSinceMonoTime = False, sm.now
  assert "slc_confirmation_requested" in sm.step()
  state.hasPending = False
  assert not sm.step()
  state.speedLimit = 30.
  assert not sm.step(age={"slcState": 140})
  assert not sm.step()
  state.sessionId, state.speedLimit = "new", 40.
  assert not sm.step()


def test_radar_fault_is_not_lead_loss():
  sm = Samples("lead_lost")
  radar = sm["radarState"]
  radar.leadOne.present = True
  assert not sm.step()
  radar.leadOne.present = False
  radar.radarErrors.radarUnavailableTemporary = True
  assert not sm.step()
  assert not sm.step()
  radar.radarErrors.radarUnavailableTemporary = False
  assert not sm.step()


def test_warnings_take_priority():
  from openpilot.starpilot.software.zerog_audio import clip_allowed
  sm = Samples("green_light")
  sm.step()
  assert clip_allowed(sm, sm.now)
  state = sm["selfdriveState"]
  for sound in ("warningImmediate", "warningSoft", "promptDistracted", "refuse", "prompt", "disengage"):
    state.alertSound = sound
    assert not clip_allowed(sm, sm.now)
  state.alertType = "greenLight/warning"
  state.alertSound = "prompt"
  assert clip_allowed(sm, sm.now)
  assert not clip_allowed(sm, sm.now + 101 * MS)


@pytest.mark.skipif(not hasattr(services.socket, "SOCK_SEQPACKET") or services.sys.platform != "linux", reason="Linux service socket")
def test_real_worker_clip_selection_and_timeout(tmp_path, monkeypatch):
  import time

  item, files = audio("engage", "longitudinal_engage")
  item["port"]["extension"]["sounds"]["engage"] = "extension/generic.wav"
  files["extension/generic.wav"] = b"generic"
  files["extension/service.py"] = b'def handle(event, data, context): return {"event": event}'
  item = package(item, files)
  item["consent"] = item["manifest"]
  folder = ext.folder(tmp_path, item)
  folder.mkdir(parents=True)
  for path, raw in files.items():
    (folder / path.split("/")[-1]).write_bytes(raw)
  (tmp_path / "state.json").write_text(json.dumps({"installed": [item], "sources": [], "active": {}}))
  player = tmp_path / "aplay"
  player.write_text('#!/bin/sh\nprintf "%s\\n" "$2" >> "$0.log"\n')
  player.chmod(0o700)
  monkeypatch.setenv("PATH", str(tmp_path))
  log = tmp_path / "aplay.log"
  worker = services.Service(item, tmp_path, tmp_path)

  def send(allowed, age=0., *, combined=False):
    changes = {"engage": {}} if combined else {}
    changes["longitudinal_engage"] = {}
    worker.send(changes, True, time.monotonic() - age, allow_clips=allowed)
    while worker.deadline:
      worker.collect(time.monotonic())
      time.sleep(.005)
    assert not worker.failed
    assert services.read(worker.path) == {"event": "longitudinal_engage"}

  try:
    send(False)
    send(True, age=.6)
    send(True, combined=True)
    for _ in range(100):
      if log.exists() and log.stat().st_size:
        break
      time.sleep(.005)
    assert log.read_text().splitlines() == [str(folder / "sample.wav")]
  finally:
    worker.stop()
