import pytest

from opendbc.car import car_helpers
from opendbc.car.can_definitions import CanData
from opendbc.car.tesla.discovery import PREAP_RADAR_LAYOUT, normal_bus0_topology
from opendbc.car.tesla.fingerprints import FINGERPRINTS
from opendbc.car.tesla.tests.test_automatic_hw1_discovery import automatic
from opendbc.car.tesla.tests.test_selected_discovery import TeslaEcu
from opendbc.car.tesla.values import CAR


class PreapRadarEcu(TeslaEcu):
  def recv(self, wait_for_one=False):
    self.clock += .01
    return [[CanData(address, bytes(length), 0) for address, length in FINGERPRINTS[CAR.TESLA_MODEL_S_PREAP][0].items()] +
            [CanData(0x300, bytes(8), 1), CanData(0x301, bytes(6), 1)]]

  def send(self, messages):
    self.sent.extend(messages)


def test_preap_radar_automatic_discovery_keeps_can_identity_and_normal_wiring():
  peer = PreapRadarEcu()
  ci, callbacks = automatic(peer)
  assert callbacks and set(callbacks) == {False}
  assert peer.sent and all(frame.src == 0 for frame in peer.sent)
  assert ci.CP.carFingerprint == CAR.TESLA_MODEL_S_PREAP
  assert ci.CP.fingerprintSource == car_helpers.CarParams.FingerprintSource.can


@pytest.mark.parametrize('source', list(PREAP_RADAR_LAYOUT))
@pytest.mark.parametrize('defect', ['missing', 'length', 'bus', 'echo'])
def test_preap_radar_requires_real_sources(source, defect):
  fp = {}
  for (bus, address), length in PREAP_RADAR_LAYOUT.items():
    if (bus, address) == source:
      if defect == 'missing':
        continue
      if defect == 'length':
        length -= 1
      else:
        bus += 128 if defect == 'echo' else 1
    fp.setdefault(bus, {})[address] = length
  assert not normal_bus0_topology(fp)
