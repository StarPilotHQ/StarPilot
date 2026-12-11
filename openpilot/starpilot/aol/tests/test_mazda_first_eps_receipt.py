from dataclasses import replace

import pytest

from openpilot.starpilot.aol.tests.test_mazda_eps_recovery import output, set_events, setup
from openpilot.starpilot.tests.test_ford_reverse_intent import NOW, PRODUCER, change, native_change, sample


@pytest.mark.parametrize('stop', [False, True])
@pytest.mark.parametrize('fault', [None, 'panda', 'stale', 'permanent', 'main_off'])
def test_first_eps_frame_with_previous_active_receipt(stop, fault):
  cp, cs, feedback = setup()
  cs.steerFaultTemporary = True
  cs.standstill = cs.brakePressed = stop
  cs.gasPressed = not stop
  cs.vEgo = 0.02 if stop else 6.
  now = NOW + 10_000_000
  sm, native = sample(cp, NOW, NOW, 1)
  # Event receipt can predate Card's new physical sample.
  set_events(sm, {'name': 'pcmDisable', 'userDisable': True})
  if fault == 'panda':
    native = native_change(sm, native, pandaInventory=(replace(native.pandaInventory[0], faults=1),))
  elif fault == 'stale':
    now = NOW + 31_000_000
  elif fault == 'permanent':
    cs.steerFaultPermanent = True
  elif fault == 'main_off':
    cs.cruiseState.available = False
  lost = feedback.observe(sm, cp, cs, now, latched=True, intent_producer_session=PRODUCER)
  assert not output(cs, native).lateral_active
  if fault:
    assert getattr(feedback, 'mazda_restriction_native_ns', 0) == 0
    return
  assert not lost and feedback.mazda_restriction_ns == now
  cs.steerFaultTemporary = cs.standstill = cs.brakePressed = False
  waiting, denial = sample(cp, now + 10_000_000, now + 10_000_000, 2, active=False, allowed=False, event_stamp=now + 10_000_000)
  change(waiting, 'aolAxisState', lambda axis: setattr(axis, 'desiredLateral', True))
  set_events(waiting)
  assert not feedback.observe(waiting, cp, cs, now + 10_000_000, latched=True, intent_producer_session=PRODUCER)
  assert feedback.mazda_restriction_ns == now
  assert not output(cs, denial).lateral_active
  resumed, grant = sample(cp, now + 100_000_000, now + 100_000_000, 3, event_stamp=now + 10_000_000)
  set_events(resumed)
  assert not feedback.observe(resumed, cp, cs, now + 100_000_000, latched=True, intent_producer_session=PRODUCER)
  assert output(cs, grant).lateral_active


@pytest.mark.parametrize('fault', [None, 'native_denied', 'permanent_eps', 'critical_event'])
def test_eps_reblock_on_first_recovered_axis(fault):
  cp, cs, feedback = setup(acc=True)
  cs.steerFaultTemporary = True
  stamp = NOW + 10_000_000
  withdrawn, _ = sample(cp, stamp, stamp, 2, active=False, requested=False, allowed=False, event_stamp=stamp)
  set_events(withdrawn, {'name': 'steerTempUnavailableSilent'})
  assert not feedback.observe(withdrawn, cp, cs, stamp, latched=True, intent_producer_session=PRODUCER)

  cs.steerFaultTemporary = False
  stamp += 10_000_000
  recovery, _ = sample(cp, stamp, stamp, 3, active=False, requested=False, allowed=False, event_stamp=stamp)
  set_events(recovery)
  assert not feedback.observe(recovery, cp, cs, stamp, latched=True, intent_producer_session=PRODUCER)

  cs.steerFaultTemporary = True
  cs.steerFaultPermanent = fault == 'permanent_eps'
  stamp += 10_000_000
  reblocked, native = sample(cp, stamp, stamp, 4, allowed=fault != 'native_denied', event_stamp=stamp)
  set_events(reblocked, *([{'name': 'canError', 'immediateDisable': True}] if fault == 'critical_event' else []))
  assert feedback.observe(reblocked, cp, cs, stamp, latched=True, intent_producer_session=PRODUCER) == bool(fault)
  assert not output(cs, native).lateral_active

  if fault is None:
    cs.steerFaultTemporary = False
    stamp += 10_000_000
    resumed, grant = sample(cp, stamp, stamp, 5, event_stamp=stamp)
    set_events(resumed)
    assert not feedback.observe(resumed, cp, cs, stamp, latched=True, intent_producer_session=PRODUCER)
    assert output(cs, grant).lateral_active


@pytest.mark.parametrize('fault', [None, 'different_event', 'cancel', 'gas'])
def test_brake_release_during_eps_pause_keeps_only_the_accepted_brake_event(fault):
  cp, cs, feedback = setup()
  cs.steerFaultTemporary = cs.brakePressed = True
  brake = {'name': 'pedalPressed', 'userDisable': True}
  events = (brake, {'name': 'steerTempUnavailableSilent'})
  event_stamp = NOW + 10_000_000
  stamp = NOW + 60_000_000
  held, _ = sample(cp, stamp, stamp, 2, active=False, requested=False, allowed=False, event_stamp=event_stamp)
  set_events(held, *events)
  assert not feedback.observe(held, cp, cs, stamp, latched=True, intent_producer_session=PRODUCER)

  cs.brakePressed = False
  cs.gasPressed = fault == 'gas'
  stamp += 10_000_000
  released, native = sample(cp, stamp, stamp, 3, active=False, requested=False, allowed=False,
                            event_stamp=stamp if fault == 'different_event' else event_stamp)
  set_events(released, *events, *([{'name': 'buttonCancel', 'userDisable': True}] if fault == 'cancel' else []))
  lost = feedback.observe(released, cp, cs, stamp, latched=True, intent_producer_session=PRODUCER)
  assert (feedback.mazda_restriction_native_ns == native.observedMonoTime) == (fault is None)
  if fault is None:
    assert not lost
  assert not output(cs, native).lateral_active
