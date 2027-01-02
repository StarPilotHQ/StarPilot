import json
from types import SimpleNamespace
import time
from unittest.mock import Mock

import pytest

from opendbc.car import structs
from openpilot.selfdrive.car.card import Car
from openpilot.starpilot.galaxy import zerog as zg
from openpilot.starpilot.software import zerog_radar as radar

DECODER = b"""
class Radar:
  def __init__(self, platform, settings):
    self.value = settings['value']

  def update(self, packets, speed):
    address, data, bus = packets[0][1][0]
    if address == 3:
      raise RuntimeError('broken decoder')
    if address == 2:
      return []
    if address == 1:
      return [(data[0], self.value, bus, -speed)]
    return None
"""


def package():
  return {"id": "receiver", "name": "Test", "author": "Test", "version": "1.0.0", "description": "Test", "experimental": True,
          "port": {"radar": 1, "platforms": ["DODGE_INTREPID_2003"], "dashcam": True, "firmware": {}},
          "files": [{"path": "radar.py", "size": len(DECODER), "sha256": zg.digest(DECODER)}]}


def test_contract():
  source = {"host": "github", "project": "local/ZeroG", "commit": "a" * 40, "branch": "main"}
  index = {"format": 7, "name": "Test", "modules": [package()]}
  parsed = zg.read_catalog(source, index, None)["packages"][0]
  assert parsed["kind"] == "Port" and not parsed["base"]
  assert zg.package(source, dict(package(), experimental=False))["experimental"] is False
  with pytest.raises(zg.Invalid, match="format 7"):
    zg.read_catalog(source, dict(index, format=6), None)
  with pytest.raises(zg.Invalid, match="direct local"):
    zg.confirm_release({}, parsed, False)
  for field in [{"base": "a" * 40}, {"experimental": "false"}, {"port": dict(parsed["port"], radar=True)},
                {"port": dict(parsed["port"], firmware={"panda_h7": "a" * 64})}, {"files": [dict(parsed["files"][0], path="other.py")]}]:
    with pytest.raises(zg.Invalid):
      zg.package(source, dict(package(), **field))


@pytest.mark.parametrize("rows", [[[1, 1., 2., float("nan")]], [[1, 1., 2., 3.]] * 2, [[-1, 1, 2, 3]], [[0, -1, 0., 0.]], [[0, 1, 1]], [None] * 129])
def test_bad_tracks(rows):
  with pytest.raises(ValueError):
    radar.tracks(rows)


def test_live_decoder_and_faults(tmp_path, monkeypatch):
  slot, manifest = "f" * 64, "e" * 64
  item = dict(package(), enabled=True, kind="Port", manifest=manifest, consent=manifest, source="local", slot=slot, settingValues={"value": 12.5})
  folder = tmp_path / "ports" / slot / radar.location(manifest)
  folder.mkdir(parents=True)
  (folder / "radar.py").write_bytes(DECODER)
  (tmp_path / "state.json").write_text(json.dumps({"active": {}, "installed": [item], "sources": []}))
  monkeypatch.setenv("STARPILOT_ZEROG_SLOT", slot)
  cp = SimpleNamespace(carFingerprint="OTHER", radarUnavailable=True, dashcamOnly=True)
  assert radar.connect(cp, tmp_path) is None
  cp.carFingerprint = item["port"]["platforms"][0]
  cp.radarUnavailable = False
  assert radar.connect(cp, tmp_path) is None
  cp.radarUnavailable = True
  decoder = radar.connect(cp, tmp_path)
  owner = Car.__new__(Car)
  owner.RI = SimpleNamespace(v_ego=4., update=lambda _: None)
  owner.zerog_radar = decoder
  owner.zerog_can_valid = True
  owner.pm = Mock()

  def next_scan(address):
    deadline = time.monotonic() + 3
    sent = 0
    while time.monotonic() < deadline:
      packets = []
      if time.monotonic() - sent > .25:
        sent = time.monotonic()
        packets = [(time.monotonic_ns(), [(address, bytes([7]), 2)])]
      data = owner.radar_update(packets)
      if data is not None and not data.errors.radarFault:
        return data
      time.sleep(.01)
    pytest.fail("No radar result")

  try:
    data = next_scan(1)
    owner.radar_publish(data)
    point = owner.pm.send.call_args.args[1].radarTracks.points[0]
    assert (point.trackId, point.dRel, point.yRel, point.vRel) == (7, 12.5, 2, -4.)
    stock = structs.RadarData()
    stock.errors.wrongConfig = True
    owner.RI.update = lambda _: stock
    assert owner.radar_update([]) is stock
    owner.RI.update = lambda _: None
    assert not next_scan(2).points
    time.sleep(.22)
    assert owner.radar_update([]).errors.radarFault
    assert owner.radar_update([(1, [(1, bytes([7]), 2)])]).errors.radarFault
    owner.zerog_can_valid = False
    assert owner.radar_update([]).errors.canError
    owner.zerog_can_valid = True
    owner.radar_update([(time.monotonic_ns(), [(3, b"n", 0)])])
    assert decoder.process.wait(timeout=5) != 0
    assert owner.radar_update([]).errors.radarFault
  finally:
    decoder.close()
  monkeypatch.delenv("STARPILOT_ZEROG_SLOT")
  assert radar.connect(cp, tmp_path) is None


DECODER2 = b"""
class Radar:
  def __init__(self, platform, settings, fingerprint):
    self.fingerprint = fingerprint

  def update(self, packets, speed):
    address, data, bus = packets[0][1][0]
    if self.fingerprint != {0: {123: 8}, 2: {456: 4}}:
      raise RuntimeError("Unexpected startup buses")
    if address in self.fingerprint.get(bus, {}):
      return {"status": "blocked", "reason": "CAN ID conflict"}
    if address == 1:
      return {"status": "active", "tracks": [[7, 12.5, 2, -speed]]}
    if address == 2:
      return []
    if address == 3:
      return {"status": "lost", "reason": "Sensor offline"}
    if address == 4:
      return {"status": "searching"}
    if address == 5:
      raise RuntimeError("stopped")
    return None
"""


def package2():
  item = package()
  item["port"]["radar"] = 2
  item["files"][0].update(size=len(DECODER2), sha256=zg.digest(DECODER2))
  return item


def test_api2_contract_and_compatibility(tmp_path):
  source = {"host": "github", "project": "local/ZeroG", "commit": "a" * 40, "branch": "main"}
  index = {"format": 11, "name": "Test", "modules": [package2()]}
  item = zg.read_catalog(source, index, None)["packages"][0]
  assert item["port"]["radar"] == 2
  with pytest.raises(zg.Invalid, match="format 11"):
    zg.read_catalog(source, dict(index, format=10), None)
  for bad in (0, 3, True, "2"):
    with pytest.raises(zg.Invalid):
      zg.package(source, dict(package2(), port=dict(package2()["port"], radar=bad)))
  (tmp_path / "radar.py").write_bytes(DECODER)
  with pytest.raises(TypeError):
    radar.load(tmp_path, "TEST", {"value": 1}, {})


@pytest.mark.parametrize("value", [
  [[2**32, 8, 0, -2]], {"status": "active", "tracks": [[2**32, 8, 0, -2]]},
  {"status": "active"}, {"status": "blocked", "tracks": []}, {"status": "lost", "tracks": None}, {"status": "online"},
  {"status": "searching", "reason": "x" * 97}, {"status": "lost", "reason": "x\n"}, {"status": "blocked", "reason": 42},
  {"status": "active", "tracks": [[1, -1, 1, 1]]}, {"status": "lost", "alert": "message"},
])
def test_reject_invalid_status(value):
  with pytest.raises(ValueError):
    radar.report(value)


@pytest.fixture
def receiver(tmp_path, monkeypatch):
  from openpilot.starpilot.software import zerog_services
  slot, manifest = "f" * 64, "e" * 64
  item = dict(package2(), enabled=True, kind="Port", manifest=manifest, consent=manifest, source="local", slot=slot, assets={})
  directory = tmp_path / "ports" / slot / radar.location(manifest)
  directory.mkdir(parents=True)
  (directory / "radar.py").write_bytes(DECODER2)
  (tmp_path / "state.json").write_text(json.dumps({"active": {}, "installed": [item], "sources": []}))
  monkeypatch.setenv("STARPILOT_ZEROG_SLOT", slot)
  monkeypatch.setattr(zerog_services, "current", lambda: tmp_path / "ram")
  cp = SimpleNamespace(carFingerprint=item["port"]["platforms"][0], radarUnavailable=True, dashcamOnly=True)
  decoder = radar.connect(cp, tmp_path, {0: {123: 8}, 2: {456: 4}, 128: {321: 8}})
  try:
    yield decoder, item
  finally:
    decoder.close()


def scan(decoder, address):
  stamp = time.monotonic_ns()
  data = decoder.update([(stamp, [(address, b"n", 2)])], 4., True)
  deadline = time.monotonic() + 3
  while decoder.last_reply != stamp and time.monotonic() < deadline:
    assert not decoder.failed
    time.sleep(.002)
    if time.monotonic_ns() - stamp > radar.MAX_AGE_NS:
      stamp = time.monotonic_ns()
      data = decoder.update([(stamp, [(address, b"n", 2)])], 4., True)
    else:
      data = decoder.update([], 4., True)
  assert decoder.last_reply == stamp
  return data


def test_api2_status_conflicts_and_recovery(receiver, monkeypatch, tmp_path):
  decoder, item = receiver
  assert scan(decoder, 4).errors.radarUnavailableTemporary
  active = scan(decoder, 1)
  assert active.points[0].vRel == -4 and not active.errors.radarFault
  blocked = scan(decoder, 456)
  assert blocked.errors.radarUnavailableTemporary and not blocked.points and not decoder.last
  decoder.publish_health(decoder.next_report)
  assert radar.last_report(item) == {"status": "blocked", "reason": "CAN ID conflict"}
  state = zg.manage(None, lambda: True, lambda: None, root=tmp_path)
  assert state["installed"][0]["radarReport"] == radar.last_report(item)
  assert "radarReport" not in (tmp_path / "state.json").read_text()
  assert radar.last_report(dict(item, slot="0" * 64)) is None
  assert scan(decoder, 3).errors.radarFault
  empty = scan(decoder, 2)
  assert not empty.points and not any(empty.errors.to_dict().values())
  assert decoder.health == ("active", "")
  assert decoder.update([], 4., False).errors.canError
  assert decoder.update([], 4., True).errors.radarFault
  monkeypatch.setattr(radar.os, "pwrite", Mock(side_effect=OSError("Full")))
  decoder.next_report = 0
  assert scan(decoder, 1).points[0].trackId == 7


def test_api2_crash_and_silence_are_faults(receiver):
  decoder, item = receiver
  assert scan(decoder, 1).points
  decoder.update([(time.monotonic_ns(), [(0, b"n", 2)])], 4., True)
  time.sleep(.22)
  stale = decoder.update([], 4., True)
  assert stale.errors.radarFault and not stale.points and decoder.health[0] == "lost"
  assert scan(decoder, 1).points
  decoder.update([(time.monotonic_ns(), [(5, b"n", 2)])], 4., True)
  assert decoder.process.wait(timeout=5) != 0
  assert decoder.update([], 4., True).errors.radarFault and decoder.failed
  decoder.publish_health(decoder.next_report)
  assert radar.last_report(item)["status"] == "lost"


@pytest.mark.parametrize("temporary", [False, True])
def test_api2_standard_radar_alerts(temporary):
  from openpilot.selfdrive.selfdrived.events import ET, EVENTS, EventName
  from openpilot.selfdrive.selfdrived.tests.test_jetlink_event_faults import events_drive
  drive, cs = events_drive()
  drive.CP.radarUnavailable = True
  drive.CP.openpilotLongitudinalControl = True
  drive.sm["radarState"].radarErrors = radar.fault(temporary=temporary).errors
  drive.update_events(cs)
  event = EventName.radarTempUnavailable if temporary else EventName.radarFault
  assert event in drive.events.names
  assert ET.NO_ENTRY in EVENTS[event] and ET.SOFT_DISABLE in EVENTS[event]


def test_api2_update_guard(tmp_path):
  from openpilot.starpilot.software import zerog_compat as compat
  api = {"Port": 1, "ExternalPort": 1, "SystemRebuild": 1, "Radar": 1}
  target = "a" * 40

  def reader(command, *args):
    if command == "rev-parse":
      return target
    if command == "ls-tree":
      return "100644 blob 123" if args[-1] == compat.API else ""
    assert command == "show" and args[-1] == target + ":" + compat.API
    return json.dumps(api)

  item = dict(package2(), enabled=True, kind="Port", source="local", manifest="f" * 64, builtFor="b" * 40)
  (tmp_path / "state.json").write_text(json.dumps({"active": {}, "installed": [item], "sources": []}))
  with pytest.raises(ValueError, match="incompatible"):
    compat.check_revision(reader, target, tmp_path)
  blocked = tmp_path / "blocked.json"
  assert "radar plugin API" in json.loads(blocked.read_text())["conflicts"][0]["reason"]
  api["Radar2"] = 1
  compat.check_revision(reader, target, tmp_path)
  assert not blocked.exists()


def test_api2_startup_failure(tmp_path, monkeypatch):
  start = Mock(side_effect=OSError("Cannot spawn"))
  monkeypatch.setattr(radar.subprocess, "Popen", start)
  for fingerprint in ({0: {1: 65}}, {0: dict.fromkeys(range(16000), 8)}, {}):
    decoder = radar.Radar(tmp_path, "TEST", {}, fingerprint)
    try:
      assert decoder.update([], 0., True).errors.radarFault
      assert decoder.update([], 0., False).errors.canError
      assert decoder.failed and decoder.health[0] == "lost"
    finally:
      decoder.close()
  start.assert_called_once()


def test_api2_build_check(tmp_path):
  import subprocess
  import sys
  (tmp_path / "radar.py").write_bytes(DECODER2)
  subprocess.run([sys.executable, "-B", radar.__file__, str(tmp_path), "TEST", "{}", "check", "2"], timeout=5, check=True)


def test_lost_sensor_cannot_be_reported_as_an_empty_scan():
  from openpilot.selfdrive.controls.radard import KalmanParams, Track, get_lead
  # A close stationary object can be visible only to the radar.
  track = Track(1, 0., KalmanParams(.05))
  track.update(8., 0., -2., 0.)
  assert get_lead(2., True, {1: track}, None, 2., 0.)["present"]
  assert not get_lead(2., True, {}, None, 2., 0.)["present"]
  assert radar.report({"status": "lost"})[2] is None
  assert radar.report([])[2] is not None
