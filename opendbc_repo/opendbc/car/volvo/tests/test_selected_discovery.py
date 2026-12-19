"""A selected Volvo queries only its declared bus 0, even when the car is asleep at startup."""
from dataclasses import replace
from unittest import mock

import pytest

from opendbc.car import car_helpers, fw_versions
from opendbc.car.can_definitions import CanData
from opendbc.car.volvo.interface import CarInterface
from opendbc.car.volvo.values import CAR

VIN = 'YV1ZWA8U0R1000001'
V60_ENGINE = b'31361041 AJ\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00'


class VolvoCan:
  """No Volvo traffic (car asleep). Optionally answers the VIN and V60 engine queries on bus 0."""
  def __init__(self, *, answers=False):
    self.clock = 0.
    self.answers = answers
    self.frames = []
    self.pending = {}
    self.sent = []

  def send(self, messages):
    self.sent.extend(messages)
    if not self.answers:
      return
    for message in messages:
      if message.src != 0:
        continue
      payload = message.dat
      if payload[0] >> 4 == 3:
        self.frames.extend(self.pending.pop(message.address, []))
      elif payload[0] >> 4 == 0:
        request = payload[1:1 + payload[0]]
        if message.address in (0x7DF, 0x7E0) and request == b'\x22\xf1\x90':
          self.reply(0x7E0, 0x7E8, b'\x62\xf1\x90' + VIN.encode())
        elif message.address == 0x7E0 and request == b'\x22\xf1\xa2':
          self.reply(0x7E0, 0x7E8, b'\x62\xf1\xa2' + V60_ENGINE)

  def reply(self, tx, rx, value):
    self.frames.append(CanData(rx, bytes([0x10 | len(value) >> 8, len(value) & 0xFF]) + value[:6], 0))
    self.pending[tx] = [CanData(rx, bytes([0x20 | (i + 1) % 16]) + value[start:start + 7] +
                               bytes(max(0, 7 - len(value[start:start + 7]))), 0)
                        for i, start in enumerate(range(6, len(value), 7))]

  def recv(self, wait_for_one=False):
    self.clock += .001
    values, self.frames = self.frames, []
    return [values]


def discover(peer, candidate, *, cached=None, env_selection=False):
  callbacks = []
  with mock.patch.dict(car_helpers.os.environ, {'FINGERPRINT': str(candidate) if env_selection else '',
                                               'SKIP_FW_QUERY': '', 'DISABLE_FW_CACHE': ''}), \
       mock.patch.object(car_helpers.time, 'monotonic', side_effect=lambda: peer.clock), \
       mock.patch.object(car_helpers.time, 'sleep', side_effect=lambda seconds: setattr(peer, 'clock', peer.clock + seconds)), \
       mock.patch.object(car_helpers, 'get_present_ecus', return_value=set()) as present, \
       mock.patch.object(car_helpers, 'get_fw_versions_ordered', return_value=[]) as generic:
    ci = car_helpers.get_car(peer.recv, peer.send, callbacks.append, False, False, cached,
                            forced_candidate=None if env_selection else candidate)
  present.assert_not_called()
  generic.assert_not_called()
  return ci, callbacks


@pytest.mark.parametrize('candidate', list(CAR))
def test_selected_volvo_never_switches_to_the_obd_port_while_the_car_is_asleep(candidate):
  peer = VolvoCan()
  ci, callbacks = discover(peer, candidate)
  assert callbacks and set(callbacks) == {False}
  assert peer.sent and all(frame.src == 0 for frame in peer.sent)
  assert ci.CP.carFingerprint == candidate
  assert ci.CP.fingerprintSource == car_helpers.CarParams.FingerprintSource.fixed


def test_selected_v60_still_reads_its_vin_and_engine_firmware_on_bus0():
  peer = VolvoCan(answers=True)
  ci, callbacks = discover(peer, CAR.VOLVO_V60)
  assert set(callbacks) == {False} and all(frame.src == 0 for frame in peer.sent)
  assert ci.CP.carVin == VIN
  assert [(fw.ecu, fw.address, fw.bus, fw.fwVersion) for fw in ci.CP.carFw] == [('engine', 0x7E0, 0, V60_ENGINE)]


def test_environment_selection_uses_same_query_wiring():
  peer = VolvoCan()
  _, callbacks = discover(peer, CAR.VOLVO_S60_RECHARGE, env_selection=True)
  assert set(callbacks) == {False} and all(frame.src == 0 for frame in peer.sent)


def test_stale_other_vehicle_cache_is_not_used_for_a_volvo_selection():
  stale = CarInterface.get_non_essential_params(CAR.VOLVO_V60)
  stale.carVin = VIN
  stale.carFw = [{'ecu': 'engine', 'address': 0x7E0, 'fwVersion': V60_ENGINE, 'brand': 'volvo', 'bus': 0}]
  peer = VolvoCan()
  ci, _ = discover(peer, CAR.VOLVO_S60_RECHARGE, cached=stale)
  assert peer.sent and all(frame.src == 0 for frame in peer.sent)
  assert ci.CP.carFingerprint == CAR.VOLVO_S60_RECHARGE and not ci.CP.carFw


@pytest.mark.parametrize('registry', ['configured', 'effective'])
@pytest.mark.parametrize('change', ['bus1', 'empty'])
def test_volvo_scope_requires_unchanged_declared_and_effective_query_bus(registry, change):
  if registry == 'configured':
    target, name = fw_versions.FW_QUERY_CONFIGS['volvo'], 'requests'
    altered = [replace(request, bus=1) for request in target.requests] if change == 'bus1' else []
  else:
    target, name = fw_versions, 'REQUESTS'
    altered = [(brand, config, replace(request, bus=1) if brand == 'volvo' else request)
               for brand, config, request in fw_versions.REQUESTS] if change == 'bus1' else [
                 item for item in fw_versions.REQUESTS if item[0] != 'volvo']
  with mock.patch.object(target, name, altered):
    assert not car_helpers._volvo_fw_uses_normal_bus0()
    with pytest.raises(ValueError, match='Volvo discovery topology'):
      car_helpers.fingerprint(mock.Mock(), mock.Mock(), mock.Mock(), None, known_volvo_bus0=True)


def test_discovery_does_not_waive_the_can2_interrupt_fault():
  from openpilot.cereal import log
  from openpilot.starpilot.aol.panda_faults import blocking_fault_list
  cp = CarInterface.get_non_essential_params(CAR.VOLVO_S60_RECHARGE)
  assert blocking_fault_list([log.PandaState.FaultType.interruptRateCan2], cp)


def test_without_the_selection_scope_an_asleep_car_falls_into_the_obd_scan():
  peer = VolvoCan()
  callbacks = []
  with mock.patch.dict(car_helpers.os.environ, {'FINGERPRINT': '', 'SKIP_FW_QUERY': '', 'DISABLE_FW_CACHE': ''}), \
       mock.patch.object(car_helpers.time, 'monotonic', side_effect=lambda: peer.clock), \
       mock.patch.object(car_helpers.time, 'sleep', side_effect=lambda seconds: setattr(peer, 'clock', peer.clock + seconds)), \
       mock.patch.object(car_helpers, 'get_present_ecus', return_value=set()), \
       mock.patch.object(car_helpers, 'get_fw_versions_ordered', return_value=[]), \
       mock.patch.object(car_helpers, '_volvo_fw_uses_normal_bus0', return_value=False):
    car_helpers.get_car(peer.recv, peer.send, callbacks.append, False, False, forced_candidate=CAR.VOLVO_S60_RECHARGE)
  assert True in callbacks
  assert any(frame.src == 1 for frame in peer.sent)
