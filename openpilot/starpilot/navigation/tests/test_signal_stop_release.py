from types import SimpleNamespace as NS

import pytest

from opendbc.car import structs
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.starpilot.lateral.tests.test_signal_turn import matching_forecast
from openpilot.starpilot.navigation.intent import TurnIntent

NOW = 20_000_000_000


@pytest.fixture
def case(tmp_path):
  class SM(dict):
    valid = dict.fromkeys(('carState', 'carControl', 'deviceState', 'longitudinalPlan'), True)
    alive = dict(valid)
    recv_time = dict.fromkeys(valid, NOW / 1e9)
    logMonoTime = dict.fromkeys(valid, NOW)
  params = Params(str(tmp_path))
  cp = structs.CarParams.new_message(carFingerprint='real', brand='hyundai', steerControlType='torque')
  cp.safetyConfigs = [structs.CarParams.SafetyConfig.new_message(safetyModel='hyundaiCanfd')]
  sm = SM(carState=NS(canValid=True, canTimeout=False, gearShifter='drive', vEgo=2., aEgo=0., standstill=False,
                     steeringPressed=False, steerFaultTemporary=False, steerFaultPermanent=False,
                     leftBlinker=True, rightBlinker=False, leftBlindspot=False, rightBlindspot=False),
          carControl=NS(latActive=True), deviceState=NS(started=True, startedMonoTime=1),
          longitudinalPlan=NS(shouldStop=False, speeds=[5.], modelMonoTime=NOW))
  from openpilot.starpilot.lateral.turn_initiation_preferences import KEY
  params.put_bool(KEY, True, block=True)
  owner = TurnIntent(params, cp)
  assert owner.guidance is not None
  owner.guidance.sample(NOW - 1)
  return owner, sm


def sample(owner, sm, model_stop=False, supported=True, desire=log.Desire.none):
  with matching_forecast(owner, sm, NOW):
    return owner.select(sm, NOW, desire, supported=supported, model_stop=model_stop)


@pytest.mark.parametrize('right', [False, True])
@pytest.mark.parametrize('source', ['model', 'planner'])
@pytest.mark.parametrize('lagged_release', [False, True])
def test_completed_stop_releases_same_signal_after_stop_request_clears(case, right, source, lagged_release):
  owner, sm = case
  cs, plan = sm['carState'], sm['longitudinalPlan']
  cs.leftBlinker, cs.rightBlinker = not right, right
  expected = log.Desire.turnRight if right else log.Desire.turnLeft
  assert sample(owner, sm) == expected
  def stop(value):
    plan.shouldStop = value if source == 'planner' else False
    return sample(owner, sm, model_stop=value if source == 'model' else False)
  for _ in range(3):
    assert stop(True) == log.Desire.none
    assert stop(False) == log.Desire.none  # An approach cannot release before standstill.
    cs.standstill, cs.vEgo = True, 0.
    assert stop(True) == log.Desire.none
    assert stop(True) == log.Desire.none
    cs.standstill, cs.vEgo = False, 1.
    if lagged_release:
      assert stop(True) == log.Desire.none
    assert stop(False) == expected
    assert stop(False) == expected


@pytest.mark.parametrize('service', ['carState', 'carControl', 'longitudinalPlan', 'deviceState'])
@pytest.mark.parametrize('invalid', ['stale', 'future', 'invalid', 'dead'])
def test_invalid_delivery_cannot_acknowledge_a_completed_stop(case, service, invalid):
  owner, sm = case
  assert sample(owner, sm, model_stop=True) == log.Desire.none
  cs = sm['carState']
  cs.standstill, cs.vEgo = True, 0.
  stamp = sm.logMonoTime[service]
  if invalid == 'stale':
    sm.logMonoTime[service] = 1
  elif invalid == 'future':
    sm.logMonoTime[service] = NOW + 1
  elif invalid == 'invalid':
    sm.valid[service] = False
  else:
    sm.alive[service] = False
  assert sample(owner, sm) == log.Desire.none
  sm.logMonoTime[service] = stamp
  sm.valid[service] = sm.alive[service] = True
  cs.standstill, cs.vEgo = False, 1.
  assert sample(owner, sm) == log.Desire.none
  cs.standstill, cs.vEgo = True, 0.
  assert sample(owner, sm) == log.Desire.none
  cs.standstill, cs.vEgo = False, 1.
  assert sample(owner, sm) == log.Desire.turnLeft


@pytest.mark.parametrize('field,value', [('canValid', False), ('canTimeout', True), ('gearShifter', 'reverse'),
                                        ('leftBlindspot', True), ('rightBlinker', True), ('vEgo', 10.),
                                        ('vEgo', float('nan')), ('vEgo', 0.)])
def test_release_keeps_vehicle_guards(case, field, value):
  owner, sm = case
  sm['carState'].standstill = True
  assert sample(owner, sm) == log.Desire.none
  sm['carState'].standstill = False
  setattr(sm['carState'], field, value)
  assert sample(owner, sm) == log.Desire.none


def test_signal_cancel_releases_approach_latch_and_existing_desire_is_preserved(case):
  owner, sm = case
  assert sample(owner, sm, model_stop=True) == log.Desire.none
  sm['carState'].leftBlinker = False
  assert sample(owner, sm) == log.Desire.none
  sm['carState'].leftBlinker = True
  assert sample(owner, sm) == log.Desire.turnLeft
  assert sample(owner, sm, supported=False) == log.Desire.none
  assert sample(owner, sm, desire=log.Desire.laneChangeRight) == log.Desire.laneChangeRight


@pytest.mark.parametrize('guard', ['lateral', 'device', 'unsupported', 'plan-source', 'off', 'passive'])
def test_completed_stop_never_bypasses_remaining_admission(case, guard):
  from openpilot.starpilot.lateral.turn_initiation_preferences import KEY
  owner, sm = case
  sm['carState'].standstill = True
  assert sample(owner, sm) == log.Desire.none
  sm['carState'].standstill = False
  if guard == 'lateral':
    sm['carControl'].latActive = False
  elif guard == 'device':
    sm['deviceState'].started = False
  elif guard == 'plan-source':
    sm['longitudinalPlan'].modelMonoTime = NOW + 1
  elif guard == 'off':
    owner.guidance.params.put_bool(KEY, False, block=True)
    owner.guidance.last_read_ns = None
  elif guard == 'passive':
    owner.steering_capable = False
  assert sample(owner, sm, supported=guard != 'unsupported') == log.Desire.none


@pytest.mark.parametrize('right', [False, True])
def test_stop_ahead_holds_signal_turn_until_it_clears(case, right):
  owner, sm = case
  cs = sm['carState']
  cs.leftBlinker, cs.rightBlinker, cs.vEgo = not right, right, 8.
  expected = log.Desire.turnRight if right else log.Desire.turnLeft
  with matching_forecast(owner, sm, NOW):
    assert owner.select(sm, NOW, log.Desire.none, supported=True, model_stop=False, stop_ahead=True) == log.Desire.none
    assert owner.select(sm, NOW, log.Desire.none, supported=True, model_stop=False, stop_ahead=False) == expected


@pytest.mark.parametrize('right', [False, True])
@pytest.mark.parametrize('guard', [None, 'other_car', 'model', 'plan', 'rolling', 'stale', 'reverse', 'brakePressed',
                                   'steeringPressed', 'steeringDisengage', 'steerFaultTemporary', 'steerFaultPermanent',
                                   'blindspot', 'gasReleased', 'changed', 'invalid'])
def test_model_y_signal_pedal_restart(case, right, guard):
  previous, sm = case
  cp = structs.CarParams.new_message(carFingerprint='TESLA_MODEL_3' if guard == 'other_car' else 'TESLA_MODEL_Y',
                                     brand='tesla', steerControlType='angle')
  cp.safetyConfigs = [structs.CarParams.SafetyConfig.new_message(safetyModel='tesla')]
  owner = TurnIntent(previous.guidance.params, cp)
  owner.guidance.sample(NOW - 1)
  cs = sm['carState'] = structs.CarState(canValid=True, gearShifter='drive', leftBlinker=not right, rightBlinker=right,
                                         vEgo=1., vEgoRaw=1.)
  assert sample(owner, sm, model_stop=True) == log.Desire.none

  def step(ms, stop=False):
    stamp = NOW + ms * 1_000_000
    sm.logMonoTime.update(dict.fromkeys(sm.valid, stamp))
    sm['longitudinalPlan'].modelMonoTime = stamp
    sm.recv_time = dict.fromkeys(sm.valid, stamp / 1e9)
    with matching_forecast(owner, sm, stamp):
      return owner.select(sm, stamp, log.Desire.none, supported=True, model_stop=stop)

  cs.gasPressed = True
  cs.vEgo = cs.vEgoRaw = .5 if guard == 'rolling' else .04
  assert step(50, True) == log.Desire.none
  cs.vEgo = cs.vEgoRaw = .2
  cs.aEgo = 1.
  if guard == 'invalid':
    sm.valid['carState'] = False
  assert step(100) == log.Desire.none
  sm.valid['carState'] = True
  cs.vEgo = cs.vEgoRaw = -.4 if guard == 'reverse' else .4
  if guard == 'changed':
    cs.leftBlinker, cs.rightBlinker = right, not right
  elif guard == 'blindspot':
    cs.leftBlindspot = cs.rightBlindspot = True
  elif guard == 'gasReleased':
    cs.gasPressed = False
  elif guard in ('brakePressed', 'steeringPressed', 'steeringDisengage', 'steerFaultTemporary', 'steerFaultPermanent'):
    setattr(cs, guard, True)
  sm['longitudinalPlan'].shouldStop = guard == 'plan'
  result = step(600 if guard == 'stale' else 150, guard == 'model')
  expected = log.Desire.turnRight if right else log.Desire.turnLeft
  assert result == (expected if guard is None else log.Desire.none)
  assert not cs.standstill
