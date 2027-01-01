from dataclasses import replace

import pytest

from opendbc.car import structs
from openpilot.starpilot.aol.intent import AOL_TOGGLE, AolSettings
from openpilot.starpilot.aol.tests.test_ford_cancel_raw_health import NOW, change, fixture, invoke, sample, wire
from openpilot.starpilot.aol.transport_pause import TransportPauseFeedback
from openpilot.starpilot.car.ford.aol import LIGHTNING, FordCardIntent

MACH_E = 'FORD_MUSTANG_MACH_E_MK1'
SETTINGS = AolSettings(True, 0., AOL_TOGGLE, 0, (0, 0, 0), (0, 0, 0))
TICK = 10_000_000


class Drive:
  def __init__(self, fingerprint=LIGHTNING, *, started_engaged=False):
    cp = fixture()[0]
    cp.carFingerprint = fingerprint
    self.owner, self.now, self.engaged = FordCardIntent(cp, SETTINGS), NOW, started_engaged
    for _ in range(0 if started_engaged else 3):
      self.step(cruise=False)

  def step(self, *, cruise=True, main=None, fault=False, buttons=(), standard=False, **state):
    self.now += TICK
    cs = structs.CarState(canValid=True, gearShifter='drive', buttonEvents=[{'type': b, 'pressed': p} for b, p in buttons], **state)
    cs.cruiseState.enabled, cs.cruiseState.available = cruise, cruise if main is None else main
    self.owner.update(cs, now_ns=self.now, fault_active=fault, standard_enabled=standard)
    self.owner.observe_full_engagement(cs, enabled=self.engaged, active=self.engaged, source_ns=self.now, observation_valid=True,
                                       now_ns=self.now, fault_active=fault)
    self.engaged = cruise
    return self.owner.allowed_latch

  def run(self, ticks, **kwargs):
    return [self.step(**kwargs) for _ in range(ticks)][-1]


@pytest.mark.parametrize('healthy, faulted', [(0, 1), (0, 2), (0, 5), (0, 100), (1, 1), (1, 4)])
def test_momentary_fault_while_cruise_engages_still_arms(healthy, faulted):
  drive, other = Drive(), Drive(MACH_E)
  for car in (drive, other):
    for _ in range(healthy):
      assert not car.step()
    assert not car.run(faulted, fault=True)
    car.run(5)
  assert drive.owner.allowed_latch and not drive.owner.pause_lateral
  assert not other.owner.allowed_latch


def test_lasting_fault_never_arms():
  drive = Drive()
  assert not drive.run(310, fault=True)
  assert not drive.run(50)


def test_driver_turning_steering_off_is_kept():
  drive = Drive()
  assert drive.run(5)
  assert not drive.step(buttons=[('lkas', True)])
  drive.step(buttons=[('lkas', False)])
  assert not drive.run(50) and drive.owner.pause_lateral


@pytest.mark.parametrize('button', ['cancel', 'lkas', 'mainCruise'])
def test_button_press_ends_the_retry(button):
  drive = Drive()
  drive.run(2, fault=True)
  drive.step(fault=True, buttons=[(button, True)])
  drive.step(fault=True, buttons=[(button, False)])
  assert not drive.run(50)


def test_fault_after_arming_is_not_undone():
  drive = Drive()
  assert drive.run(5)
  assert not drive.step(fault=True)
  assert not drive.run(50)


def test_starting_with_cruise_already_on_does_not_arm():
  assert not Drive(started_engaged=True).run(50)


@pytest.mark.parametrize('state', [{'accFaulted': True}, {'steerFaultPermanent': True}, {'canTimeout': True}])
def test_vehicle_fault_ends_the_retry(state):
  drive = Drive()
  drive.step(fault=True)
  drive.run(2, fault=True, **state)
  assert not drive.run(50)


def lkas(drive, **kwargs):
  drive.step(buttons=[('lkas', True)], **kwargs)
  return drive.step(buttons=[('lkas', False)], **kwargs)


def test_lane_keep_works_with_cruise_off_and_survives_setting_cruise():
  drive = Drive()
  assert lkas(drive, cruise=False)
  assert drive.run(20, cruise=False)
  assert all(drive.step() for _ in range(50))
  assert all(drive.step(cruise=False, main=True) for _ in range(20))


def test_turning_cruise_off_ends_steering_until_the_next_press():
  drive = Drive()
  assert drive.run(5)
  assert not drive.step(cruise=False)
  assert not drive.run(50, cruise=False) and not drive.owner.pause_lateral
  assert lkas(drive, cruise=False)
  assert drive.run(50, cruise=False)


def test_setting_cruise_does_not_pause_steering_when_engagement_is_reported_first():
  drive, other = Drive(), Drive(MACH_E)
  for car in (drive, other):
    for _ in range(5):
      car.step(standard=True)
  assert drive.owner.allowed_latch and not drive.owner.pause_lateral
  assert not other.owner.allowed_latch and other.owner.pause_lateral


def cruise_drops_before_brake(fingerprint):
  cp, cs, _, _, native, _ = fixture()
  cp.carFingerprint = fingerprint
  cs.cruiseState.enabled = True
  feedback = TransportPauseFeedback(cp)
  assert not invoke(cp, cs, feedback, sample(cp, NOW, 1, native, combined=True, event=False, raw_controls=True), NOW)
  cs.cruiseState.enabled = False
  stamp = NOW + 8_000_000
  return cp, cs, feedback, sample(cp, stamp, 2, native, combined=True, event=False, raw_controls=False), native, stamp + 2_000_000


def test_cruise_drop_between_panda_messages_keeps_lightning_steering():
  cp, cs, feedback, sm, _, now = cruise_drops_before_brake(LIGHTNING)
  assert not invoke(cp, cs, feedback, sm, now)
  cp, cs, feedback, sm, _, now = cruise_drops_before_brake(MACH_E)
  assert invoke(cp, cs, feedback, sm, now)


@pytest.mark.parametrize('fault', ['cruise_on', 'main_off', 'gas', 'steering_denied', 'panda_fault', 'native_fault', 'door', 'not_armed', 'expired'])
def test_cruise_drop_still_releases_steering_without_proof(fault):
  cp, cs, feedback, sm, native, now = cruise_drops_before_brake(LIGHTNING)
  latched = True
  if fault == 'cruise_on':
    cs.cruiseState.enabled = True
  elif fault == 'main_off':
    cs.cruiseState.available = False
  elif fault == 'gas':
    cs.gasPressed = True
  elif fault == 'steering_denied':
    wire(sm, replace(native, lateralAllowed=False))
  elif fault == 'panda_fault':
    change(sm, 'pandaStates', lambda p: setattr(p[0], 'safetyRxChecksInvalid', True))
  elif fault == 'native_fault':
    wire(sm, replace(native, pandaInventory=(replace(native.pandaInventory[0], faults=1),)))
  elif fault == 'door':
    cs.doorOpen = True
  elif fault == 'not_armed':
    latched = False
  elif fault == 'expired':
    now = NOW + 250_000_000
  assert feedback._native_long_withdrawal_lateral_current(
    sm, cp, cs, sm['aolAxisState'], now, latched=latched, producer='producer') is None
