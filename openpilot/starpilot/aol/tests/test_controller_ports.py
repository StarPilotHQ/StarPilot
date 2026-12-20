from types import SimpleNamespace

import pytest
from opendbc.car import structs
from opendbc.car.chrysler.values import CAR
from openpilot.starpilot.aol.intent import AOL_TOGGLE, AolCardIntent, AolSettings
from openpilot.starpilot.car.chrysler.intent import ChryslerCardIntent
from openpilot.starpilot.car.honda.stock_intent import HondaStockCardIntent
from openpilot.starpilot.car.hyundai.ev6_intent import Ev6CardIntent
from openpilot.starpilot.car.mazda.stock_intent import MazdaStockCardIntent
from openpilot.starpilot.car.nissan.aol import NissanCardIntent
from openpilot.starpilot.car.rivian.aol import RivianStockCardIntent


def settings():
  return AolSettings(True, 0., AOL_TOGGLE, 0, (0, 0, 0), (0, 0, 0))


def state(*, available=True):
  return structs.CarState(canValid=True, gearShifter='drive', cruiseState={'available': available}).as_reader()


def test_only_idle_button_frames_reuse_the_input():
  idle = state()
  assert AolCardIntent._with_button_events(idle, []) is idle
  main = structs.CarState.ButtonEvent(type='mainCruise', pressed=True)
  synthetic = AolCardIntent._with_button_events(idle, [main])
  assert not idle.buttonEvents
  assert synthetic.buttonEvents[0].type == 'mainCruise' and synthetic.buttonEvents[0].pressed
  suppressed = AolCardIntent._with_button_events(synthetic, [])
  assert not suppressed.buttonEvents and len(synthetic.buttonEvents) == 1
  assert suppressed.canValid and suppressed.cruiseState.available


def press(owner, cs, now_ns, *, fault_active=False):
  return owner.toggle_aol_from_controller(cs, standard_enabled=False, now_ns=now_ns,
                                          fault_active=fault_active, native_rejection_ns=0)


@pytest.mark.parametrize('factory', [
  lambda: HondaStockCardIntent(SimpleNamespace(carFingerprint='honda'), settings()),
  lambda: MazdaStockCardIntent(SimpleNamespace(carFingerprint='mazda'), settings()),
  lambda: NissanCardIntent(None, settings()),
  lambda: RivianStockCardIntent(settings()),
  lambda: ChryslerCardIntent(SimpleNamespace(carFingerprint=CAR.CHRYSLER_PACIFICA_2018), settings()),
], ids=['honda', 'mazda', 'nissan', 'rivian', 'chrysler'])
def test_controller_arms_disarms_and_rearms_through_mapped_owner(factory):
  owner = factory()
  cs = state()
  owner.update(cs, now_ns=1)
  assert owner.output(cs) == (False, False, False)
  assert not press(owner, cs, 2, fault_active=True)
  for now_ns, armed in ((3, True), (5, False), (7, True)):
    assert press(owner, cs, now_ns)
    owner.update(cs, now_ns=now_ns + 1)
    assert owner.output(cs) == (armed, not armed, False)
    assert owner.physical_arm_ns == 0


def test_ev6_still_requires_physical_authorization():
  owner = Ev6CardIntent(settings())
  cs = state()
  assert not press(owner, cs, 2)
  assert not owner.allowed_latch


def test_chrysler_hybrid_still_requires_prior_set():
  owner = ChryslerCardIntent(SimpleNamespace(carFingerprint=CAR.CHRYSLER_PACIFICA_2019_HYBRID), settings())
  cs = state()
  owner.update(cs, now_ns=1)
  assert not press(owner, cs, 2)
  assert not owner.allowed_latch
