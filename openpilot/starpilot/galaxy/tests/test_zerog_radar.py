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
  with pytest.raises(zg.Invalid, match="format 7"):
    zg.read_catalog(source, dict(index, format=6), None)
  with pytest.raises(zg.Invalid, match="direct local"):
    zg.confirm_release({}, parsed, False)
  for field in [{"base": "a" * 40}, {"experimental": False}, {"port": dict(parsed["port"], radar=True)},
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
