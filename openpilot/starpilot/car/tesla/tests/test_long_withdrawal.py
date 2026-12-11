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


def snapshot(cp, stamp, native, *, combined, names=(), controls_allowed=True):
  wire = message('aolSafetyWire', native.observedMonoTime, 0)
  wire.aolSafetyWire = encode_safety(native)
  axis = message('aolAxisState', stamp)
  axis.aolAxisState = {'sessionId': 'axis', 'faultSessionId': 'axis', 'sequence': 1 if combined else 2,
    'qualified': True, 'faultReason': 'none', 'observedMonoTime': stamp, 'sourceCarStateMonoTime': stamp,
    'validUntilMonoTime': stamp + 30_000_000, 'intentProducerSessionId': 'card', 'intentIntegrityEpoch': 1,
    'desiredLateral': True, 'lateralActive': True, 'desiredLongitudinal': combined, 'longitudinalActive': combined,
    'nativeAcknowledged': True, 'mode': 'combined' if combined else 'lateralOnly'}
  pandas = message('pandaStates', stamp, 1)
  pandas.pandaStates[0] = {'safetyModel': 'tesla', 'safetyParam': cp.safetyConfigs[0].safetyParam,
    'alternativeExperience': 32, 'controlsAllowed': controls_allowed}
  events = message('onroadEvents', stamp, len(names))
  for event, name in zip(events.onroadEvents, names, strict=True):
    event.name = name
    event.userDisable = name != 'controlsMismatch'
    event.immediateDisable = name == 'controlsMismatch'
  return Peers([wire.as_reader(), axis.as_reader(), pandas.as_reader(), events.as_reader()])


@pytest.mark.parametrize('screen,brake', [(False, True), (True, True), (True, False), (False, False)])
@pytest.mark.parametrize('fault', [None, 'lateral_denied', 'wrong_panda', 'mismatch', 'steering_override', 'stale'])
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
  native = replace(native, observedMonoTime=stamp, validUntilMonoTime=stamp+200_000_000,
                   longitudinalAllowed=False, lateralAllowed=fault != 'lateral_denied')
  if fault == 'wrong_panda':
    native = replace(native, pandaSerial='other', pandaInventory=(replace(slot, hardwareSerial='other'),))
  names = ('controlsMismatch',) if fault == 'mismatch' else ('pcmDisable', 'pedalPressed') if brake else ('pcmDisable',)
  peers = snapshot(cp, stamp, native, combined=False, names=names, controls_allowed=False)
  now = stamp + (31_000_000 if fault == 'stale' else 0)
  assert feedback.observe(peers, cp, cs, now, intent_producer_session='card') is (fault is not None)
  if fault is None:
    intent = IntentState('card', 2, stamp, stamp, stamp+30_000_000, True, False, False, True, True)
    decision = decide_axes(standard_lateral=False, standard_longitudinal=False, intent=intent, native=native, car_state=cs,
      initialized=True, model_ready=True, no_entry=False, immediate_disable=False, dm_lockout=False, pause_brake_mps=0.)
    assert decision.lateral_active and not decision.longitudinal_active
