from dataclasses import replace

import pytest

from opendbc.car import structs
from opendbc.car.tesla.screen_button import apply_modern_aol
from opendbc.car.tesla.tests.test_screen_button import screen_params
from opendbc.car.tesla.values import CAR
from openpilot.starpilot.aol.runtime import decide_axes
from openpilot.starpilot.aol.tests.test_ford_cancel_raw_health import Peers, message
from openpilot.starpilot.aol.transport_pause import TransportPauseFeedback
from openpilot.starpilot.aol.wire import IntentState, PandaSlot, SafetyState, encode_safety

STAMP = 10_000_000_000


def snapshot(cp, stamp, native, *, combined, names=(), controls_allowed=True, sequence=None, lateral_active=True, desired_lateral=True, native_ack=True):
  wire = message('aolSafetyWire', native.observedMonoTime, 0)
  wire.aolSafetyWire = encode_safety(native)
  axis = message('aolAxisState', stamp)
  axis.aolAxisState = {'sessionId': 'axis', 'faultSessionId': 'axis', 'sequence': sequence if sequence is not None else 1 if combined else 2,
    'qualified': True, 'faultReason': 'none', 'observedMonoTime': stamp, 'sourceCarStateMonoTime': stamp,
    'validUntilMonoTime': stamp + 30_000_000, 'intentProducerSessionId': 'card', 'intentIntegrityEpoch': 1,
    'desiredLateral': desired_lateral, 'lateralActive': lateral_active, 'desiredLongitudinal': combined, 'longitudinalActive': combined,
    'nativeAcknowledged': native_ack, 'mode': 'combined' if combined else 'lateralOnly' if lateral_active else 'off'}
  pandas = message('pandaStates', stamp, 1)
  pandas.pandaStates[0] = {'safetyModel': 'tesla', 'safetyParam': cp.safetyConfigs[0].safetyParam,
    'alternativeExperience': 32, 'controlsAllowed': controls_allowed}
  events = message('onroadEvents', stamp, len(names))
  for event, name in zip(events.onroadEvents, names, strict=True):
    event.name = name
    event.userDisable = name not in ('controlsMismatch', 'steerTempUnavailable')
    event.softDisable = name == 'steerTempUnavailable'
    event.immediateDisable = name == 'controlsMismatch'
  return Peers([wire.as_reader(), axis.as_reader(), pandas.as_reader(), events.as_reader()])


@pytest.mark.parametrize('screen,brake', [(False, True), (True, True), (True, False), (False, False)])
@pytest.mark.parametrize('fault', [None, 'gas_after_cruise', 'lateral_denied', 'wrong_panda', 'mismatch', 'steering_override', 'stale'])
def test_cruise_withdrawal_retains_only_the_live_tesla_lateral_grant(screen, brake, fault):
  cp = screen_params(CAR.TESLA_MODEL_Y if screen else CAR.TESLA_MODEL_3, harness=screen, long=True)
  apply_modern_aol(cp, True, screen, False)
  cp.alternativeExperience = 32
  cs = structs.CarState(canValid=True, gearShifter='drive', vEgo=12.)
  cs.cruiseState.available = cs.cruiseState.enabled = True
  param = cp.safetyConfigs[0].safetyParam
  slot = PandaSlot(0, 'panda', 10, param, 32, True)
  native = SafetyState(1, True, STAMP, STAMP+200_000_000, 10, param, True, True, True, True,
    'panda', 'axis', sourcePandaStatesMonoTime=STAMP, pandaInventory=(slot,))
  feedback = TransportPauseFeedback(cp)
  peers = snapshot(cp, STAMP, native, combined=True)
  assert not feedback.observe(peers, cp, cs, STAMP, intent_producer_session='card')

  stamp = STAMP + 20_000_000
  cs.brakePressed = brake
  cs.cruiseState.enabled = False
  cs.steeringDisengage = fault == 'steering_override'
  cs.gasPressed = fault == 'gas_after_cruise' and not brake
  native = replace(native, observedMonoTime=stamp, validUntilMonoTime=stamp+200_000_000,
                   longitudinalAllowed=False, lateralAllowed=fault != 'lateral_denied')
  if fault == 'wrong_panda':
    native = replace(native, pandaSerial='other', pandaInventory=(replace(slot, hardwareSerial='other'),))
  names = ('controlsMismatch',) if fault == 'mismatch' else ('pcmDisable', 'pedalPressed') if brake else ('pcmDisable',)
  peers = snapshot(cp, stamp, native, combined=False, names=names, controls_allowed=False)
  now = stamp + (31_000_000 if fault == 'stale' else 0)
  assert feedback.observe(peers, cp, cs, now, intent_producer_session='card') is (fault not in (None, 'gas_after_cruise'))
  if fault in (None, 'gas_after_cruise'):
    intent = IntentState('card', 2, stamp, stamp, stamp+30_000_000, True, False, False, True, True)
    decision = decide_axes(standard_lateral=False, standard_longitudinal=False, intent=intent, native=native, car_state=cs,
      initialized=True, model_ready=True, no_entry=False, immediate_disable=False, dm_lockout=False, pause_brake_mps=0.)
    assert decision.lateral_active and not decision.longitudinal_active


@pytest.mark.parametrize('fault', [None, 'no_brake', 'brake_disarm', 'steering_override', 'controlsMismatch',
                                   'wrong_panda', 'expired', 'native_first', 'eps_pause', 'release_eps', 'release_eps_override'])
def test_brake_unavailability_preserves_intent_until_a_fresh_native_grant(fault):
  cp = screen_params(CAR.TESLA_MODEL_3, harness=False, long=True)
  apply_modern_aol(cp, True, False, fault == 'brake_disarm')
  cp.alternativeExperience = 32
  cs = structs.CarState(canValid=True, gearShifter='drive', vEgo=5.)
  cs.cruiseState.available = cs.cruiseState.enabled = True
  param = cp.safetyConfigs[0].safetyParam
  slot = PandaSlot(0, 'panda', 10, param, 32, True)
  full = SafetyState(1, True, STAMP, STAMP+200_000_000, 10, param, True, True, True, True,
    'panda', 'axis', sourcePandaStatesMonoTime=STAMP, pandaInventory=(slot,))
  feedback = TransportPauseFeedback(cp)
  assert not feedback.observe(snapshot(cp, STAMP, full, combined=True), cp, cs, STAMP, intent_producer_session='card')

  source = STAMP+20_000_000
  cs.cruiseState.enabled = False
  lat = replace(full, observedMonoTime=source, longitudinalAllowed=False, requestedLongitudinal=False)
  assert not feedback.observe(snapshot(cp, source, lat, combined=False, controls_allowed=False), cp, cs, source,
                              intent_producer_session='card')

  native_stamp = source+(10_000_000 if fault == 'native_first' else 300_000_000)
  cs.cruiseState.available = False
  cs.brakePressed = fault != 'no_brake'
  cs.steeringDisengage = fault == 'steering_override'
  denied = replace(lat, observedMonoTime=native_stamp, validUntilMonoTime=native_stamp+200_000_000,
                   sourcePandaStatesMonoTime=native_stamp, lateralAllowed=False,
                   pandaInventory=(replace(slot, controlsAllowed=False),))
  if fault == 'wrong_panda':
    denied = replace(denied, pandaSerial='other', pandaInventory=(replace(slot, hardwareSerial='other', controlsAllowed=False),))
  names = ('wrongCarMode', 'pcmDisable', 'pedalPressed') + (('controlsMismatch',) if fault == 'controlsMismatch' else ())
  peers = snapshot(cp, native_stamp, denied, combined=False, controls_allowed=False, names=names, sequence=3)
  if fault == 'native_first':
    cs.cruiseState.available = True
    peers = snapshot(cp, native_stamp, denied, combined=False, controls_allowed=False,
                     names=('pcmDisable', 'pedalPressed'), sequence=3)
    assert not feedback.observe(peers, cp, cs, native_stamp, intent_producer_session='card')
    assert feedback.tesla_brake_native_ns == native_stamp
    assert not feedback.tesla_brake_pause_ns
    cs.cruiseState.available = False
    native_stamp += 10_000_000
    peers = snapshot(cp, native_stamp, denied, combined=False, controls_allowed=False, sequence=4,
                     names=names, lateral_active=False)
  rejected = fault not in (None, 'expired', 'native_first', 'eps_pause', 'release_eps', 'release_eps_override')
  assert feedback.observe(peers, cp, cs, native_stamp, intent_producer_session='card') is rejected
  if rejected:
    assert not feedback.tesla_brake_native_ns
    return
  assert feedback.tesla_brake_native_ns == denied.observedMonoTime
  intent = IntentState('card', 3, native_stamp, native_stamp, native_stamp+30_000_000, True, False, False, True, True)
  decision = decide_axes(standard_lateral=False, standard_longitudinal=False, intent=intent, native=denied, car_state=cs,
    initialized=True, model_ready=True, no_entry=False, immediate_disable=False, dm_lockout=False, pause_brake_mps=0.)
  assert decision.desired_lateral and not decision.lateral_active and not decision.longitudinal_active

  if fault == 'eps_pause':
    inhibited = native_stamp + 20_000_000
    cs.steerFaultTemporary = True
    eps = replace(denied, observedMonoTime=inhibited, validUntilMonoTime=inhibited+200_000_000,
                  sourcePandaStatesMonoTime=inhibited)
    peers = snapshot(cp, inhibited, eps, combined=False, controls_allowed=False,
                     names=names+('steerTempUnavailable',), sequence=4, lateral_active=False)
    assert not feedback.observe(peers, cp, cs, inhibited, intent_producer_session='card')
    assert feedback.tesla_brake_native_ns == inhibited
    cs.steerFaultTemporary = False

  cs.brakePressed = False
  if fault in ('release_eps', 'release_eps_override'):
    inhibited = native_stamp + 130_000_000
    cs.steerFaultTemporary = True
    cs.steeringDisengage = fault == 'release_eps_override'
    eps = replace(denied, observedMonoTime=inhibited, validUntilMonoTime=inhibited+200_000_000,
                  sourcePandaStatesMonoTime=inhibited)
    peers = snapshot(cp, inhibited, eps, combined=False, controls_allowed=False,
                     names=('wrongCarMode', 'pcmDisable'), sequence=4, lateral_active=False)
    assert feedback.observe(peers, cp, cs, inhibited, intent_producer_session='card') is cs.steeringDisengage
    if cs.steeringDisengage:
      assert not feedback.tesla_brake_native_ns
      return
    assert feedback.tesla_brake_native_ns == inhibited

    # The EPS state can clear before the axis and warning topics carry that recovery.
    cs.steerFaultTemporary = False
    echo = inhibited + 10_000_000
    peers = snapshot(cp, echo, eps, combined=False, controls_allowed=False,
                     names=('wrongCarMode', 'pcmDisable', 'steerTempUnavailable'), sequence=5,
                     lateral_active=False, desired_lateral=False, native_ack=False)
    assert not feedback.observe(peers, cp, cs, echo, intent_producer_session='card')

  if fault == 'expired':
    expired = native_stamp+500_000_001
    stale_pause = replace(denied, observedMonoTime=expired, validUntilMonoTime=expired+200_000_000,
                          sourcePandaStatesMonoTime=expired)
    assert feedback.observe(snapshot(cp, expired, stale_pause, combined=False, controls_allowed=False,
      names=('wrongCarMode', 'pcmDisable'), sequence=4, lateral_active=False), cp, cs, expired, intent_producer_session='card')
    assert not feedback.tesla_brake_native_ns
    return

  recovery = native_stamp+350_000_000
  cs.cruiseState.available = True
  granted = replace(denied, observedMonoTime=recovery, validUntilMonoTime=recovery+200_000_000,
                    sourcePandaStatesMonoTime=recovery, lateralAllowed=True)
  assert not feedback.observe(snapshot(cp, recovery, granted, combined=False, controls_allowed=False, sequence=6), cp, cs,
                              recovery, intent_producer_session='card')
  assert not feedback.tesla_brake_native_ns
  intent = IntentState('card', 4, recovery, recovery, recovery+30_000_000, True, False, False, True, True)
  decision = decide_axes(standard_lateral=False, standard_longitudinal=False, intent=intent, native=granted, car_state=cs,
    initialized=True, model_ready=True, no_entry=False, immediate_disable=False, dm_lockout=False, pause_brake_mps=0.)
  assert decision.lateral_active and not decision.longitudinal_active


def test_brake_health_can_arrive_before_the_tesla_lateral_only_reply():
  cp = screen_params(CAR.TESLA_MODEL_3, harness=False, long=True)
  apply_modern_aol(cp, True, False, False)
  cp.alternativeExperience = 32
  cs = structs.CarState(canValid=True, gearShifter='drive', vEgo=5.)
  cs.cruiseState.available = cs.cruiseState.enabled = True
  param = cp.safetyConfigs[0].safetyParam
  slot = PandaSlot(0, 'panda', 10, param, 32, True)
  full = SafetyState(1, True, STAMP, STAMP+200_000_000, 10, param, True, True, True, True,
    'panda', 'axis', sourcePandaStatesMonoTime=STAMP, pandaInventory=(slot,))
  feedback = TransportPauseFeedback(cp)
  assert not feedback.observe(snapshot(cp, STAMP, full, combined=True), cp, cs, STAMP, intent_producer_session='card')

  stamp = STAMP+20_000_000
  cs.cruiseState.enabled = False
  cs.brakePressed = True
  peers = snapshot(cp, stamp, full, combined=False, names=('pedalPressed', 'pcmDisable'), controls_allowed=False)
  assert not feedback.observe(peers, cp, cs, stamp, intent_producer_session='card')


@pytest.mark.parametrize('axis_first', [False, True])
@pytest.mark.parametrize('fault', [None, 'cruise_still_enabled', 'steering_override', 'controlsMismatch', 'expired'])
def test_cancel_health_can_arrive_before_tesla_long_withdrawal_ack(axis_first, fault):
  cp = screen_params(CAR.TESLA_MODEL_Y, harness=False, long=True)
  apply_modern_aol(cp, True, False, True)
  cp.alternativeExperience = 32
  cs = structs.CarState(canValid=True, gearShifter='drive', vEgo=8.)
  cs.cruiseState.available = cs.cruiseState.enabled = True
  param = cp.safetyConfigs[0].safetyParam
  slot = PandaSlot(0, 'panda', 10, param, 32, True)
  full = SafetyState(1, True, STAMP, STAMP+200_000_000, 10, param, True, True, True, True,
    'panda', 'axis', sourcePandaStatesMonoTime=STAMP, pandaInventory=(slot,))
  feedback = TransportPauseFeedback(cp)
  assert not feedback.observe(snapshot(cp, STAMP, full, combined=True), cp, cs, STAMP, intent_producer_session='card')

  stamp = STAMP+20_000_000
  cs.cruiseState.enabled = fault == 'cruise_still_enabled'
  cs.steeringDisengage = fault == 'steering_override'
  names = ('controlsMismatch',) if fault == 'controlsMismatch' else ('pcmDisable',) if axis_first else ()
  peers = snapshot(cp, stamp, full, combined=not axis_first, names=names, controls_allowed=False, sequence=2)
  now = stamp + (31_000_000 if fault == 'expired' else 0)
  assert feedback.observe(peers, cp, cs, now, intent_producer_session='card') is (fault is not None)


@pytest.mark.parametrize('screen', [False, True])
@pytest.mark.parametrize('fault', [None, 'override', 'cancel', 'permanent', 'expired', 'wrong_panda', 'critical'])
def test_standby_eps_recovery_waits_for_native_steering(screen, fault):
  from openpilot.starpilot.tests.test_ford_reverse_intent import NOW, PRODUCER, change, native_change, sample

  cp = screen_params(CAR.TESLA_MODEL_Y if screen else CAR.TESLA_MODEL_3, harness=screen, long=True)
  apply_modern_aol(cp, True, screen, False)
  cp.alternativeExperience = 32
  cs = structs.CarState(canValid=True, gearShifter='drive', vEgo=12.)
  cs.cruiseState.available = True
  feedback = TransportPauseFeedback(cp)
  sm, _ = sample(cp, NOW, NOW, 1)
  assert not feedback.observe(sm, cp, cs, NOW, intent_producer_session=PRODUCER)
  assert feedback.lateral_only_baseline

  stamp = NOW + 10_000_000
  cs.steerFaultTemporary = True
  sm, _ = sample(cp, stamp, stamp, 2, active=False, requested=False, allowed=False, event_stamp=stamp)
  change(sm, 'aolAxisState', lambda axis: setattr(axis, 'nativeAcknowledged', False))
  events = message('onroadEvents', stamp, 2)
  events.onroadEvents = [{'name': 'steerTempUnavailable', 'softDisable': True}, {'name': 'pcmDisable', 'userDisable': True}]
  sm.messages['onroadEvents'] = events.as_reader()
  assert not feedback.observe(sm, cp, cs, stamp, intent_producer_session=PRODUCER)
  assert feedback.temporary_eps_event_ns == stamp

  cs.steerFaultTemporary = False
  cs.steerFaultPermanent = fault == 'permanent'
  cs.steeringDisengage = fault == 'override'
  if fault == 'cancel':
    cs.buttonEvents = [structs.CarState.ButtonEvent(type='cancel', pressed=True)]
  now = stamp + (210_000_000 if fault == 'expired' else 10_000_000)
  sm, native = sample(cp, now, now, 3, active=False, requested=False, allowed=False, event_stamp=stamp)
  change(sm, 'aolAxisState', lambda axis: setattr(axis, 'nativeAcknowledged', False))
  sm.messages['onroadEvents'] = events.as_reader()
  sm.logMonoTime['onroadEvents'] = stamp
  if fault == 'wrong_panda':
    native_change(sm, native, pandaSerial='other')
  if fault == 'critical':
    events.onroadEvents[0].immediateDisable = True
  assert feedback._temporary_host_intent_current(sm, cp, cs, sm['aolAxisState'], now, now,
    latched=True, producer=PRODUCER) is (fault is None)
  dropped = feedback.observe(sm, cp, cs, now, intent_producer_session=PRODUCER)
  from openpilot.starpilot.aol.intent import AolSettings
  from openpilot.starpilot.car.tesla.screen_intent import TeslaScreenCardIntent
  owner = TeslaScreenCardIntent(cp, AolSettings(True, 0, 9, 0, (0, 0, 0), (0, 0, 0)))
  owner.update(structs.CarState(canValid=True, gearShifter='drive', cruiseState={'enabled': True, 'available': True}).as_reader(), now_ns=NOW)
  assert owner.allowed_latch
  owner.update(cs.as_reader(), now_ns=now, fault_active=dropped)
  assert owner.allowed_latch is (fault is None)
  if fault is None:
    assert not native.lateralAllowed
    pending = now + 10_000_000
    sm, native = sample(cp, pending, pending, 4, active=False, requested=False, allowed=False, event_stamp=pending)
    change(sm, 'aolAxisState', lambda axis: setattr(axis, 'desiredLateral', True))
    assert not feedback.observe(sm, cp, cs, pending, intent_producer_session=PRODUCER)
    assert not native.lateralAllowed
    recovered = pending + 20_000_000
    sm, native = sample(cp, recovered, recovered, 5, event_stamp=pending)
    assert not feedback.observe(sm, cp, cs, recovered, intent_producer_session=PRODUCER)
    assert native.lateralAllowed and not native.longitudinalAllowed
