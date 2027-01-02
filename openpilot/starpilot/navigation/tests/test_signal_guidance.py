import json
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from opendbc.car import structs
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.starpilot.lateral.lane_change_preferences import KEY, LaneChangePolicy, decode, to_value
from openpilot.starpilot.lateral.tests.test_signal_turn import matching_forecast
from openpilot.starpilot.lateral.turn_initiation_preferences import KEY as TURN_KEY
from openpilot.starpilot.navigation.intent import TurnIntent
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
from openpilot.starpilot.ui.feature_settings_state import FeaturePage, row_change
from openpilot.starpilot.ui.lane_change_feature import GUIDANCE

NOW = 20_000_000_000


@pytest.fixture
def case(tmp_path):
  params = Params(str(tmp_path))
  cp = structs.CarParams.new_message(carFingerprint='real', brand='toyota', steerControlType='torque')
  cp.safetyConfigs = [structs.CarParams.SafetyConfig.new_message(safetyModel='toyota')]
  params.put_bool(TURN_KEY, True, block=True)
  class SM(dict):
    valid = dict.fromkeys(('carState', 'carControl', 'deviceState', 'longitudinalPlan'), True)
    alive = dict(valid)
    recv_time = dict.fromkeys(valid, NOW / 1e9)
    logMonoTime = dict.fromkeys(valid, NOW)
  sm = SM(carState=NS(canValid=True, canTimeout=False, gearShifter='drive', vEgo=5., aEgo=0., standstill=False,
                     steeringPressed=False, steerFaultTemporary=False, steerFaultPermanent=False,
                     leftBlinker=True, rightBlinker=False, leftBlindspot=False, rightBlindspot=False),
          carControl=NS(latActive=True), deviceState=NS(started=True, startedMonoTime=1),
          longitudinalPlan=NS(shouldStop=False, speeds=[5.], modelMonoTime=NOW))
  return params, cp, sm


def select(owner, sm, desire=log.Desire.none, **kwargs):
  if owner.guidance.last_read_ns is None:
    owner.guidance.sample(NOW - 1)  # Observe a neutral sample before the test maneuver.
  with matching_forecast(owner, sm, NOW):
    return owner.select(sm, NOW, desire, supported=kwargs.get('supported', True), model_stop=kwargs.get('model_stop', False),
                        side_turn=kwargs.get('side_turn', False))


@pytest.mark.parametrize('brand', ['toyota', 'hyundai', 'honda', 'gm', 'ford'])
def test_global_direction_and_model_selection(case, brand):
  params, cp, sm = case
  cp.brand = brand
  owner = TurnIntent(params, cp)
  assert select(owner, sm) == log.Desire.turnLeft
  sm['carState'].leftBlinker, sm['carState'].rightBlinker = False, True
  assert select(owner, sm) == log.Desire.turnRight
  for desire in (log.Desire.laneChangeLeft, log.Desire.laneChangeRight, log.Desire.turnLeft):
    assert select(owner, sm, desire) == desire


@pytest.mark.parametrize('field,value', [('canValid', False), ('canTimeout', True), ('gearShifter', 'reverse'),
  ('standstill', True), ('vEgo', 0), ('vEgo', float('nan')), ('vEgo', 10.), ('leftBlindspot', True), ('rightBlinker', True)])
def test_vehicle_guards(case, field, value):
  params, cp, sm = case
  setattr(sm['carState'], field, value)
  assert select(TurnIntent(params, cp), sm) == log.Desire.none


@pytest.mark.parametrize('service', ['carState', 'carControl', 'longitudinalPlan', 'deviceState'])
@pytest.mark.parametrize('invalid', ['stale', 'future', 'invalid', 'dead'])
def test_delivery_guards(case, service, invalid):
  params, cp, sm = case
  if invalid == 'stale':
    sm.logMonoTime[service] = 1
  if invalid == 'future':
    sm.logMonoTime[service] = NOW + 1
  if invalid == 'invalid':
    sm.valid[service] = False
  if invalid == 'dead':
    sm.alive[service] = False
  assert select(TurnIntent(params, cp), sm) == log.Desire.none


def test_stops_disabled_and_incompatible_model(case):
  params, cp, sm = case
  owner = TurnIntent(params, cp)
  assert select(owner, sm, model_stop=True) == log.Desire.none
  assert select(owner, sm) == log.Desire.none
  sm['carState'].leftBlinker = False
  select(owner, sm)
  sm['carState'].leftBlinker = True
  assert select(owner, sm) == log.Desire.turnLeft
  assert select(owner, sm, supported=False) == log.Desire.none
  sm['longitudinalPlan'].shouldStop = True
  assert select(owner, sm) == log.Desire.none
  params.remove(TURN_KEY)
  assert select(TurnIntent(params, cp), sm) == log.Desire.none


def test_galaxy_canonical_toggle_and_save(case):
  params, cp, _ = case
  params.remove(TURN_KEY)
  owner = FeatureSettingsOwner(params, lambda group: True, vehicle_fingerprint=lambda: cp.carFingerprint, vehicle_params=lambda: cp)
  row = next(row for row in owner.snapshot(FeaturePage.TORQUE, parked=True, system_long=False, lateral_context=True, metric=False).rows if row.key == GUIDANCE)
  assert row.label == 'Automatic Turn Initiation' and row.value == 'Off' and row.available
  request = row_change(row, 1)
  assert request is not None
  request = replace(request, confirmation=True)
  assert owner.apply(request)
  assert params.get_bool(TURN_KEY)
  assert not owner.apply(request)


def test_old_preferences_remain_default_on():
  old = to_value(LaneChangePolicy())
  old['version'] = 4
  del old['turnSignalGuidance']
  del old['autoRequiresCruise']
  assert decode(json.dumps(old).encode()) == LaneChangePolicy()


def test_independent_of_lane_change_master(case):
  params, cp, sm = case
  params.put(KEY, to_value(replace(LaneChangePolicy(), enabled=False)), block=True)
  assert select(TurnIntent(params, cp), sm) == log.Desire.turnLeft


@pytest.mark.parametrize('field', ['passive', 'dashcamOnly', 'notCar'])
def test_passive_vehicle_never_guided(case, field):
  params, cp, sm = case
  setattr(cp, field, True)
  assert select(TurnIntent(params, cp), sm) == log.Desire.none


@pytest.mark.parametrize('kind,modifier', [('turn', 'straight'), ('turn', 'right'), ('arrive', 'straight')])
def test_guiding_route_does_not_hide_user_signal(case, kind, modifier):
  params, cp, sm = case
  sm.valid['starpilotNavigation'] = sm.alive['starpilotNavigation'] = True
  sm.logMonoTime['starpilotNavigation'] = NOW
  instruction = NS(maneuverType=kind, maneuverModifier=modifier, distanceMeters=30.)
  nav = NS(version=2, enabled=True, controlValid=True, status='guiding', sessionId='producer', revision='one',
           frameMonoTime=NOW, startedMonoTime=1, locationMonoTime=NOW, instruction=instruction, nextManeuver=instruction)
  sm['starpilotNavigation'] = NS(navigation=nav)
  assert select(TurnIntent(params, cp), sm) == log.Desire.turnLeft


@pytest.mark.parametrize('speed,expected', [(10., log.LaneChangeState.off), (25., log.LaneChangeState.preLaneChange)])
def test_actual_helper_turning_and_lane_change_regimes(case, speed, expected):
  from openpilot.common.constants import CV
  from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
  params, cp, sm = case
  sm['carState'].vEgo = speed * CV.MPH_TO_MS
  helper = DesireHelper(replace(LaneChangePolicy(), turn_signal_guidance=True))
  helper.update(sm['carState'], True, 0.)
  assert helper.lane_change_state == expected
  result = select(TurnIntent(params, cp), sm, helper.desire)
  assert result == (log.Desire.turnLeft if speed < 20 else log.Desire.none)
  sm['carState'].steeringPressed = False
  assert select(TurnIntent(params, cp), sm, helper.desire, side_turn=True) == log.Desire.turnLeft


def test_explicit_off_preserves_existing_low_speed_lane_change(case):
  from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
  _, _, sm = case
  helper = DesireHelper(replace(LaneChangePolicy(), turn_signal_guidance=False))
  helper.update(sm['carState'], True, 0.)
  assert helper.lane_change_state == log.LaneChangeState.preLaneChange


@pytest.mark.parametrize('version', [1, 2, 3, 4])
def test_legacy_preferences_do_not_opt_in_without_writes(case, version):
  params, cp, sm = case
  value = to_value(LaneChangePolicy())
  value['version'] = version
  del value['turnSignalGuidance']
  del value['autoRequiresCruise']
  if version < 4:
    del value['durationS']
  if version < 3:
    del value['closeGap']
    del value['closeGapSeconds']
  if version < 2:
    for key in ('autoLaneChange', 'autoDelayS', 'minimumLaneWidthM'):
      del value[key]
  params.remove(TURN_KEY)
  params.put(KEY, value, block=True)
  before = params.get(KEY)
  assert select(TurnIntent(params, cp), sm) == log.Desire.none
  assert params.get(KEY) == before


def test_missing_defaults_off_and_old_guidance_is_independent(case):
  params, cp, sm = case
  params.remove(TURN_KEY)
  assert select(TurnIntent(params, cp), sm) == log.Desire.none
  params.put(KEY, to_value(replace(LaneChangePolicy(), turn_signal_guidance=False)), block=True)
  params.put_bool(TURN_KEY, True, block=True)
  assert select(TurnIntent(params, cp), sm) == log.Desire.turnLeft
  assert not params.get(KEY)['turnSignalGuidance']


@pytest.mark.parametrize('status', ['noDestination', 'disabled'])
def test_idle_auto_drive_keeps_driver_signal_guidance(case, status):
  params, cp, sm = case
  params.put_bool('NavAutoDrive', True, block=True)
  service = 'starpilotNavigation'
  sm[service] = NS(navigation=NS(version=2, status=status, controlValid=False, startedMonoTime=1, frameMonoTime=NOW))
  sm.valid[service] = sm.alive[service] = True
  sm.logMonoTime[service] = NOW
  owner = TurnIntent(params, cp)
  cs = sm['carState']
  owner.guidance.sample(NOW - 1)
  assert owner.select(sm, NOW, log.Desire.none, supported=True, model_stop=False, side_turn=True) == log.Desire.none
  cs.vEgo, cs.aEgo = 1.8, -1.1
  assert select(owner, sm) == log.Desire.none
  cs.vEgo, cs.aEgo = 5., -1.1
  assert select(owner, sm) == log.Desire.turnLeft
  assert select(owner, sm, model_stop=True) == log.Desire.none
  params.put_bool(TURN_KEY, False, block=True)
  assert select(TurnIntent(params, cp), sm) == log.Desire.none


@pytest.mark.parametrize('status,stamp', [('guiding', NOW), ('routing', NOW), ('noDestination', 1)])
def test_route_gap_does_not_enable_signal_fallback(case, status, stamp):
  params, cp, sm = case
  params.put_bool('NavAutoDrive', True, block=True)
  service = 'starpilotNavigation'
  sm[service] = NS(navigation=NS(version=2, status=status, controlValid=False, startedMonoTime=1, frameMonoTime=stamp))
  sm.valid[service] = sm.alive[service] = True
  sm.logMonoTime[service] = NOW
  assert select(TurnIntent(params, cp), sm) == log.Desire.none


@pytest.mark.parametrize('change', [{}, {'source': ''}, {'source': 'phone:iphoneGoogleMaps'}, {'locationMonoTime': NOW},
                                    {'startedMonoTime': 2}, {'frameMonoTime': 1}, {'controlValid': True}, {'status': 'routing'},
                                    {'observationMonoTime': NOW}, {'instruction': NS(maneuverType='turn', maneuverModifier='left')}])
def test_saved_preview_only_allows_independently_confirmed_signal(case, change):
  params, cp, sm = case
  params.put_bool('NavAutoDrive', True, block=True)
  service = 'starpilotNavigation'
  nav = NS(version=2, status='waitingForLocation', source='savedPreview', sessionId='session', revision='1',
           enabled=True, controlValid=False, startedMonoTime=1, frameMonoTime=NOW, locationMonoTime=0,
           observationMonoTime=0, instruction=NS(maneuverType='', maneuverModifier=''))
  sm['carState'].steeringAngleDeg = 0.
  sm['carState'].steeringDisengage = False
  vars(nav).update(change)
  sm[service] = NS(navigation=nav)
  sm.valid[service] = sm.alive[service] = True
  sm.logMonoTime[service] = NOW
  owner = TurnIntent(params, cp)
  owner.guidance.sample(NOW - 1)
  assert owner.select(sm, NOW, log.Desire.none, supported=True, model_stop=False, side_turn=True) == log.Desire.none
  sm['carState'].steeringPressed = True
  assert select(owner, sm) == log.Desire.none
  sm['carState'].steeringPressed = False
  sm['carState'].steeringAngleDeg = 90.
  assert select(owner, sm) == log.Desire.none
  sm['carState'].steeringAngleDeg = 0.
  assert select(owner, sm) == (log.Desire.none if change else log.Desire.turnLeft)
  assert owner.route_desire == log.Desire.none and not owner.lane_request
  assert select(owner, sm, model_stop=True) == log.Desire.none


@pytest.mark.parametrize('side', [-1, 1])
@pytest.mark.parametrize('block', [None, 'brake', 'blind', 'override', 'lane', 'stop', 'weak', 'flat', 'stale', 'marked', 'already', 'slowing'])
def test_idle_turn_hint_needs_fresh_matching_opening(case, side, block, monkeypatch):
  from openpilot.starpilot.lateral.tests.test_signal_turn import frame
  params, cp, _ = case
  params.put_bool('NavAutoDrive', True, block=True)
  owner = TurnIntent(params, cp)
  sm, now, model = frame(0, side)
  owner.guidance.sample(now - 1)
  car = sm['carState']
  car.vEgo = 4.
  car.brakePressed = block == 'brake'
  car.steeringPressed = block == 'override'
  car.leftBlindspot = car.rightBlindspot = block == 'blind'
  sm['longitudinalPlan'].speeds = [3. if block == 'slowing' else 6.]
  service = 'starpilotNavigation'
  sm[service] = NS(navigation=NS(version=2, status='noDestination', controlValid=False,
                                startedMonoTime=sm['deviceState'].startedMonoTime, frameMonoTime=now))
  sm.valid[service] = sm.alive[service] = True
  sm.logMonoTime[service] = now
  model.velocity.x = [4.] * 33
  model.init('roadEdges', 2)
  model.roadEdges[int(side > 0)].y = [side * (2. + (0. if block == 'flat' else i / 10.)) for i in range(33)]
  model.laneLineProbs = [.9 if block == 'marked' else 0.] * 4
  model.meta.desireState = [0.] * 8
  turn = log.Desire.turnRight if side > 0 else log.Desire.turnLeft
  if block == 'already':
    model.meta.desireState[int(turn)] = 1.
  if block == 'weak':
    model.meta.desirePrediction = [1., 0., 0., 0., 0., 0., 0., 0.] * 4
  boot = model.timestampEof
  monkeypatch.setattr('openpilot.starpilot.lateral.signal_turn.boottime_ns', lambda: boot + (200_000_000 if block == 'stale' else 0))
  assert not owner.signal_model.observe(sm, model, model_ns=now, now_ns=now, now_boot_ns=boot, valid=True, enabled=True)
  result = owner.select(sm, now, log.Desire.none, supported=True, model_stop=False, side_turn=True,
                        stop_ahead=block == 'stop', waiting_for_lane=block == 'lane')
  assert result == (turn if block is None else log.Desire.none)


@pytest.mark.parametrize('direction', [-1, 1])
@pytest.mark.parametrize('fork', [False, True])
@pytest.mark.parametrize('gate', [None, 'off', 'edge', 'straight', 'opposite', 'lane', 'stop', 'brake', 'override', 'blind', 'stale', 'crawl', 'gap',
                                  'slow_exit', 'closed', 'marked'])
def test_stalk_guides_a_confirmed_bend_before_model_decision(case, direction, gate, fork, monkeypatch):
  from openpilot.starpilot.lateral.tests.test_signal_turn import frame
  params, cp, _ = case
  if gate == 'off':
    params.put_bool(TURN_KEY, False, block=True)
  if fork:
    params.put_bool('NavAutoDrive', True, block=True)
  owner = TurnIntent(params, cp)
  owner.guidance.sample(1)
  turn = log.Desire.turnLeft if direction < 0 else log.Desire.turnRight
  for tick in range(3):
    sm, now, model = frame(tick, direction)
    car = sm['carState']
    car.vEgo, car.aEgo = 2., .6
    car.brakePressed, car.steeringPressed = gate == 'brake', gate == 'override'
    car.leftBlindspot = car.rightBlindspot = gate == 'blind'
    sm['longitudinalPlan'].speeds = [2., .1 if gate == 'crawl' else 8.]
    model.position.x = [i * .4 for i in range(33)]
    model.position.y = [direction * (.0 if gate == 'straight' else .002) * i ** 2 for i in range(33)]
    model.velocity.x = [2. + .2 * i for i in range(33)]
    model.laneLineProbs = [0.] * 4
    model.init('roadEdges', 2)[int(direction > 0)].y = [direction * (3. + (0. if gate == 'edge' else .1 * i)) for i in range(33)]
    left = (direction < 0) != (gate == 'opposite')
    model.meta.desirePrediction = [.3, .45 if left else .25, .25 if left else .45, 0., 0., 0., 0., 0.] * 4
    if fork or gate in ('slow_exit', 'closed', 'marked'):
      service = 'starpilotNavigation'
      sm[service] = NS(navigation=NS(version=2, status='noDestination', controlValid=False,
                                    startedMonoTime=sm['deviceState'].startedMonoTime, frameMonoTime=now))
      sm.valid[service] = sm.alive[service] = True
      sm.logMonoTime[service] = now
      model.roadEdges[int(direction < 0)].y = [-direction * (3. + .1 * i) for i in range(33)]
      # The model prefers the other exit, but both are plausible and the path bends toward the signal.
      other = .65 if gate == 'opposite' else .5
      left_prob, right_prob = (.25, other) if direction < 0 else (other, .25)
      model.meta.desirePrediction = [.75 - other, left_prob, right_prob, 0., 0., 0., 0., 0.] * 4
      model.velocity.x = [4. if tick < 2 or gate == 'slow_exit' else 6.] * 33
      if gate == 'closed':
        model.roadEdges[int(direction < 0)].y = [-direction * 3.] * 33
      if gate == 'marked':
        model.laneLineProbs = [.9] * 4
    boot = model.timestampEof
    assert not owner.signal_model.observe(sm, model, model_ns=now, now_ns=now, now_boot_ns=boot,
                                          valid=not (gate == 'gap' and tick == 1), enabled=True)
    monkeypatch.setattr('openpilot.starpilot.lateral.signal_turn.boottime_ns', lambda boot=boot: boot + (200_000_000 if gate == 'stale' else 0))
    assert not owner.signal_model.current(sm, now)
    result = owner.select(sm, now, log.Desire.none, supported=True, model_stop=False,
                          stop_ahead=gate == 'stop', waiting_for_lane=gate == 'lane')
    assert result == (turn if tick == 2 and gate is None else log.Desire.none)
