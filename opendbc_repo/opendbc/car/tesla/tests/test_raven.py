import pytest

from opendbc.car import structs
from opendbc.car.tesla.discovery import RAVEN_LAYOUT, normal_bus0_topology
from opendbc.car.tesla.interface import CarInterface
from opendbc.car.tesla.values import CAR
from opendbc.car.tesla.tests.test_hw1_engagement import state
from openpilot.selfdrive.car.car_events import CarEvents
from openpilot.selfdrive.selfdrived.state import StateMachine


def params(alpha, skip=None, eps=b'SX_0.0.0 (99),SR013.7'):
  fp = {}
  for key, size in RAVEN_LAYOUT.items():
    if key != skip:
      fp.setdefault(key[0], {})[key[1]] = size
  assert normal_bus0_topology(fp) == (skip is None)
  fw = structs.CarParams.CarFw(ecu='eps', address=0x730, fwVersion=eps, bus=0)
  return CarInterface.get_params(CAR.TESLA_MODEL_S_HW3, fp, [fw], alpha, False, False)


@pytest.mark.parametrize("skip", list(RAVEN_LAYOUT) + [None])
def test_incomplete_or_wrong_car_cannot_transmit(skip):
  cp = params(True, skip) if skip else params(True, eps=b'unknown')
  assert cp.dashcamOnly and not cp.openpilotLongitudinalControl
  assert [str(x.safetyModel) for x in cp.safetyConfigs] == ['noOutput']
  ci = CarInterface(cp)
  cc = structs.CarControl(enabled=True, latActive=True, longActive=True)
  assert not ci.apply(cc.as_reader(), 1)[1]


@pytest.mark.parametrize('alpha', [False, True])
def test_dual_roles_and_cruise(alpha):
  cp = params(alpha)
  assert not cp.dashcamOnly and cp.openpilotLongitudinalControl == alpha
  assert [(str(x.safetyModel), x.safetyParam) for x in cp.safetyConfigs] == [('tesla', 8224), ('tesla', 8228 + alpha)]
  car_events, sm = CarEvents(cp), StateMachine()
  cc = structs.CarControl()
  off, on = state(False), state(True)
  assert sm.update(car_events.update(on, off, cc)) == (True, True)
  assert sm.update(car_events.update(off, on, cc)) == (False, False)
  ci = CarInterface(cp)
  ci.CS.out = on.as_reader()
  frames = [msg for tick in range(100) for msg in ci.apply(cc.as_reader(), (tick + 1) * 10_000_000)[1]]
  assert len(frames) == 60 + 25 * alpha
  for address, data, bus in frames:
    assert (address, bus) in {(0x488, 0), (0x27D, 0), (0x2BF, 4)}
    assert data[-1] == (sum(data[:-1]) + {0x488: 140, 0x27D: 127, 0x2BF: 187}[address]) % 256
    if address == 0x2BF:
      assert alpha


def test_automatic_raven_discovery():
  from opendbc.car.can_definitions import CanData
  from opendbc.car.tesla.tests.test_automatic_hw1_discovery import AP1Ecu, automatic

  class RavenEcu(AP1Ecu):
    def recv(self, wait_for_one=False):
      self.clock += .001
      values, self.frames = self.frames, []
      return [values + [CanData(address, bytes(size), bus) for (bus, address), size in RAVEN_LAYOUT.items()]]

  peer = RavenEcu(b'SX_0.0.0 (99),SR013.7')
  ci, callbacks = automatic(peer)
  assert callbacks and not any(callbacks)
  assert ci.CP.carFingerprint == CAR.TESLA_MODEL_S_HW3
  assert not ci.CP.dashcamOnly and ci.CP.pcmCruise
  assert [c.safetyParam for c in ci.CP.safetyConfigs] == [8224, 8228]
