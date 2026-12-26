"""A verified MAIN-off idle ends an old Ford transport fault, so that the next MAIN-on arms AOL."""
import pytest

from opendbc.car import structs
from openpilot.cereal import log
from openpilot.starpilot.tests.ford_alpha_test_support import baseline
from openpilot.starpilot.tests.test_ford_reverse_intent import NOW, PRODUCER, change, native_change, sample

MAIN_OFF = [{'name': 'wrongCarMode', 'noEntry': True, 'userDisable': True}, {'name': 'pcmDisable', 'userDisable': True}]


def main_off(cp, now, sequence, events=MAIN_OFF):
  sm, native = sample(cp, now, now, sequence, active=False, requested=False, allowed=False, event_stamp=now)
  for name, value in (('mode', 'off'), ('desiredLateral', False), ('nativeAcknowledged', False)):
    change(sm, 'aolAxisState', lambda axis, name=name, value=value: setattr(axis, name, value))
  event = sm.messages['onroadEvents'].as_builder()
  event.onroadEvents = events
  sm.messages['onroadEvents'] = event.as_reader()
  return sm, native


def failed_feedback():
  cp, cs, feedback = baseline(combined=False)
  cs.cruiseState.available = False
  now = NOW + 10_000_000
  sm, _ = main_off(cp, now, 2, [*MAIN_OFF, {'name': 'accFaulted', 'immediateDisable': True}])
  change(sm, 'aolAxisState', lambda axis: setattr(axis, 'faultReason', 'critical'))
  assert feedback.observe(sm, cp, cs, now, latched=False, intent_producer_session=PRODUCER)
  assert feedback.failed
  return cp, cs, feedback, now + 10_000_000


def test_main_off_idle_ends_the_fault():
  cp, cs, feedback, now = failed_feedback()
  sm, _ = main_off(cp, now, 3)
  assert not feedback.observe(sm, cp, cs, now, latched=False, intent_producer_session=PRODUCER)
  assert not feedback.failed and not feedback.lateral_baseline_ns


@pytest.mark.parametrize('veto', ('latched', 'main_on', 'native_request', 'native_grant', 'acc_fault', 'eps_fault', 'park', 'button',
                                  'other_user', 'soft', 'immediate', 'wrong_producer', 'stale'))
def test_anything_else_keeps_the_fault(veto):
  cp, cs, feedback, now = failed_feedback()
  events = MAIN_OFF
  if veto in ('soft', 'immediate'):
    events = [*MAIN_OFF, {'name': 'commIssue', veto + 'Disable': True}]
  elif veto == 'other_user':
    events = [*MAIN_OFF, {'name': 'buttonCancel', 'userDisable': True}]
  sm, native = main_off(cp, now, 3, events)
  producer = PRODUCER
  if veto == 'main_on':
    cs.cruiseState.available = True
  elif veto == 'native_request':
    native_change(sm, native, requestedLateral=True)
  elif veto == 'native_grant':
    native_change(sm, native, lateralAllowed=True)
  elif veto == 'acc_fault':
    cs.accFaulted = True
  elif veto == 'eps_fault':
    cs.steerFaultPermanent = True
  elif veto == 'park':
    cs.gearShifter = structs.CarState.GearShifter.park
  elif veto == 'button':
    cs.buttonEvents = [structs.CarState.ButtonEvent(type=structs.CarState.ButtonEvent.Type.mainCruise, pressed=True)]
  elif veto == 'wrong_producer':
    producer = 'other'
  elif veto == 'stale':
    now += 31_000_000
  assert feedback.observe(sm, cp, cs, now, latched=veto == 'latched', intent_producer_session=producer)
  assert feedback.failed
