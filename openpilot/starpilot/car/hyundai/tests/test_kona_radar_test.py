from types import SimpleNamespace

import pytest

from opendbc.car import structs
from opendbc.car.can_definitions import CanData
from opendbc.car.hyundai.values import CAR
from openpilot.selfdrive.pandad import can_capnp_to_list, can_list_to_can_capnp
from openpilot.starpilot.car.hyundai import kona_radar_test as radar


def response(service, subfunction):
  return CanData(0x7d8, bytes((2, service, subfunction, 0, 0, 0, 0, 0)), 0)


class Trial:
  def __init__(self):
    self.sent = []
    self.events = []
    self.probe = radar.KonaRadarTest(lambda *event: self.events.append(event))
    self.cs = SimpleNamespace(gearShifter=structs.CarState.GearShifter.park, parkingBrake=True,
                              standstill=True, vEgo=0., cruiseState=SimpleNamespace(enabled=False),
                              canValid=True, canTimeout=False)

  def update(self, now, *frames, admitted=True):
    batches = can_capnp_to_list([can_list_to_can_capnp(frames)])
    self.probe.update(now, self.cs, batches, lambda: admitted, self.sent.extend)

  def baseline(self, admitted=True):
    frames = (CanData(0x421, bytes(8), 0), CanData(0x601, bytes(8), 1))
    for i in range(12):
      self.update(i / 10., *frames, admitted=admitted)

  @property
  def wire(self):
    assert all(address == 0x7d0 and bus == 0 and len(data) == 8 for address, data, bus in self.sent)
    return [data[:data[0]+1] for _, data, _ in self.sent]


def test_single_probe_restores_before_reporting_scc():
  t = Trial()
  t.baseline()
  t.update(1.2, response(0x50, 3))
  t.update(1.3, response(0x68, 1))
  assert t.wire == [b"\x02\x10\x03", b"\x03\x28\x01\x01"]
  t.update(3.4)
  t.update(3.5, response(0x68, 0))
  t.update(3.6, response(0x50, 1))
  t.update(3.7, CanData(0x421, bytes(8), 0))
  t.baseline()
  assert t.probe.done
  assert t.wire[-2:] == [b"\x03\x28\x00\x01", b"\x02\x10\x01"]
  assert t.events[-1] == ("factory_scc_seen", "probe_acknowledged")


@pytest.mark.parametrize("field,value", [("parkingBrake", False), ("standstill", False),
                                         ("canValid", False), ("canTimeout", True), ("vEgo", .15)])
def test_ineligible_stationary_source_sends_nothing(field, value):
  t = Trial()
  setattr(t.cs, field, value)
  t.baseline()
  assert not t.wire


def test_denied_native_diagnostic_mode_sends_nothing():
  t = Trial()
  t.baseline(admitted=False)
  assert t.probe.done and not t.wire


def test_leaving_park_after_request_restores_even_without_response():
  t = Trial()
  t.baseline()
  t.update(1.2, response(0x50, 3))
  t.cs.gearShifter = structs.CarState.GearShifter.drive
  t.update(1.21)
  assert t.wire[-1] == b"\x03\x28\x00\x01"


def test_only_recorded_kona_and_device_are_eligible(monkeypatch):
  cp = SimpleNamespace(carFingerprint=CAR.HYUNDAI_KONA_EV, notCar=False, fuzzyFingerprint=False,
                       fingerprintSource=structs.CarParams.FingerprintSource.fw,
                       carFw=[SimpleNamespace(ecu=structs.CarParams.Ecu.fwdRadar, address=0x7d0, fwVersion=radar._RADAR_FW)])
  monkeypatch.setattr(radar, 'read_saved', lambda *_: (b"865123cc70ba9f7b", True))
  assert radar.eligible(None, cp)
  cp.carFingerprint = CAR.HYUNDAI_KONA_EV_2022
  assert not radar.eligible(None, cp)
  cp.carFingerprint = CAR.HYUNDAI_KONA_EV
  monkeypatch.setattr(radar, 'read_saved', lambda *_: (b"another device", True))
  assert not radar.eligible(None, cp)


def test_missing_parked_radar_capture_times_out_without_diagnostic():
  t = Trial()
  for second in range(31):
    t.update(second, CanData(0x421, bytes(8), 0))
  assert t.probe.done and not t.wire
  assert t.events[-1] == ("no_parked_baseline", "not_started")
