from openpilot.starpilot.navigation.wire import navigation_envelope
from types import SimpleNamespace as NS
from typing import Any, cast

import pytest

from openpilot.cereal import messaging, log
from openpilot.common.constants import CV
from openpilot.starpilot.navigation.intent import current_instruction, matching_turn_signal, turn_desire, cruise_ceiling, turn_speed


NOW = 20_000_000_000


@pytest.mark.parametrize('modifier,target_mph,decel,settling', [('right', 14., .75, 20.), ('sharpLeft', 10., .45, 8.)])
def test_slowdown_slider_preserves_default_target_and_braking_envelope(modifier, target_mph, decel, settling):
  target = target_mph * CV.MPH_TO_MS
  maneuver = NS(maneuverType='turn', maneuverModifier=modifier, distanceMeters=settling + 100.)
  ceilings = [turn_speed(maneuver, 0., percent) for percent in range(101)]
  assert all(ceiling is not None for ceiling in ceilings)
  ceilings = cast(list[float], ceilings)
  assert all(a >= b for a, b in zip(ceilings, ceilings[1:], strict=False))
  assert ceilings[0] == pytest.approx((target ** 2 + 2 * 100.) ** .5)
  assert ceilings[50] == turn_speed(maneuver, 0.) == pytest.approx((target ** 2 + 2 * decel * 100.) ** .5)
  assert ceilings[100] == pytest.approx((target ** 2 + decel * 100.) ** .5)
  for bad in (True, -1, 101, float('nan'), None, '0'):
    assert turn_speed(maneuver, 0., cast(int, bad)) == ceilings[50]
  maneuver.distanceMeters = settling
  assert all(turn_speed(maneuver, 0., percent) == target for percent in (0, 50, 100))


@pytest.fixture(autouse=True)
def fresh_route_state(monkeypatch):
  monkeypatch.setattr('openpilot.starpilot.navigation.intent._declined', [None])
  monkeypatch.setattr('openpilot.starpilot.navigation.intent._lane_seen', [None, 0])


@pytest.fixture
def corolla(monkeypatch):
  monkeypatch.setattr('openpilot.starpilot.navigation.intent.corolla_routing', lambda cp: True)
  monkeypatch.setattr('openpilot.starpilot.navigation.intent.route_capable', lambda cp: True)


@pytest.fixture
def sm():
  class SM(dict):
    valid = dict.fromkeys(('starpilotNavigation', 'deviceState', 'carState', 'carControl'), True)
    alive = dict(valid)
    logMonoTime = dict.fromkeys(valid, NOW)
  instruction = NS(maneuverType='turn', maneuverModifier='right', distanceMeters=30.)
  nav = NS(enabled=True, controlValid=True, status='guiding', sessionId='producer', revision='one', frameMonoTime=NOW,
           startedMonoTime=10_000_000_000, locationMonoTime=NOW, instruction=instruction, nextManeuver=instruction)
  nav.version = 2
  return SM(starpilotNavigation=NS(navigation=nav), deviceState=NS(started=True, startedMonoTime=10_000_000_000),
            carState=NS(canValid=True, canTimeout=False, gearShifter='drive', vEgo=5., standstill=False, leftBlinker=False,
                        rightBlinker=True, leftBlindspot=False, rightBlindspot=False, gasPressed=False, brakePressed=False,
                        steeringAngleDeg=0.),
            carControl=NS(latActive=True, longActive=True))


def test_signal_turn_and_existing_desire_preserved(sm):
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.turnRight
  assert turn_desire(sm, NOW, log.Desire.laneChangeLeft, supported=True) == log.Desire.laneChangeLeft
  assert turn_desire(sm, NOW, log.Desire.none, supported=False) == log.Desire.none
  sm['carState'].rightBlinker = False
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.none


@pytest.mark.parametrize('field,value', [('standstill', True), ('rightBlindspot', True), ('leftBlinker', True),
                                        ('vEgo', 14.), ('gearShifter', 'reverse'), ('canValid', False), ('canTimeout', True)])
def test_no_turn_without_vehicle_admission(sm, field, value):
  setattr(sm['carState'], field, value)
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.none


@pytest.mark.parametrize('field,value', [('controlValid', False), ('enabled', False), ('frameMonoTime', NOW-3_000_000_000),
                                        ('locationMonoTime', NOW+1), ('startedMonoTime', 1), ('sessionId', '')])
def test_stale_previous_drive_and_disabled_nav_are_inert(sm, field, value):
  setattr(sm['starpilotNavigation'].navigation, field, value)
  assert current_instruction(sm, NOW) is None


@pytest.mark.parametrize("percent", [0, 33, 50, 75, 100])
def test_turn_distance_advances_between_fixes(sm, percent):
  cp = NS(openpilotLongitudinalControl=True, passive=False, dashcamOnly=False, minSteerSpeed=0.)
  nav = sm['starpilotNavigation'].navigation
  nav.instruction.distanceMeters = 130.
  sm['carState'].vEgo = 12.
  nav.locationMonoTime = NOW - 500_000_000
  target = cruise_ceiling(sm, cp, NOW, 30., slowdown_percent=percent)
  nav.instruction.distanceMeters = 124.
  assert target == pytest.approx(turn_speed(nav.instruction, 0., percent))
  nav.locationMonoTime = NOW - 3_000_000_000
  assert cruise_ceiling(sm, cp, NOW, 30., slowdown_percent=percent) is None


def test_far_signal_is_available_for_lane_selection(sm):
  from openpilot.starpilot.navigation.intent import matching_turn_signal
  cs = sm['carState']
  cs.vEgo = 58 / 3.6
  nav = sm['starpilotNavigation'].navigation
  nav.instruction.distanceMeters = 181.
  assert not matching_turn_signal(sm, NOW, supported=True)
  nav.instruction.distanceMeters = 20.
  assert matching_turn_signal(sm, NOW, supported=True)
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.none
  cs.vEgo, nav.instruction.distanceMeters = 42 / 3.6, 63.
  assert matching_turn_signal(sm, NOW, supported=True)


def test_turn_ceiling_and_override(sm):
  cp = NS(openpilotLongitudinalControl=True, passive=False, dashcamOnly=False, minSteerSpeed=0.)
  expected = ((14 * CV.MPH_TO_MS) ** 2 + 2 * .75 * (30 - 20)) ** .5
  assert cruise_ceiling(sm, cp, NOW, 20.) == pytest.approx(expected)
  sm['carState'].gasPressed = True
  assert cruise_ceiling(sm, cp, NOW, 20.) is None
  sm['carState'].gasPressed = False
  cp.openpilotLongitudinalControl = False
  assert cruise_ceiling(sm, cp, NOW, 20.) is None


@pytest.mark.parametrize('kind,modifier,mph', [('turn', 'left', 14), ('turn', 'sharpRight', 10), ('turn', 'uturn', 5),
                                             ('roundabout', 'right', 12), ('fork', 'right', None)])
def test_turn_target_matches_dom_table(kind, modifier, mph):
  result = turn_speed(NS(maneuverType=kind, maneuverModifier=modifier, distanceMeters=8.), 0.)
  assert result == pytest.approx(mph * CV.MPH_TO_MS) if mph is not None else result is None


def test_new_event_roundtrip_keeps_route_and_control_evidence():
  message = messaging.new_message('starpilotNavigation')
  message.starpilotNavigation = navigation_envelope({'sessionId': 'owner', 'frameMonoTime': NOW, 'startedMonoTime': 10_000_000_000,
                                    'enabled': True, 'revision': 'one', 'controlValid': True, 'status': 'guiding',
                                    'instruction': {'text': 'Turn right', 'maneuverType': 'turn', 'maneuverModifier': 'right', 'distanceMeters': 30.},
                                    'route': [{'latitude': 1., 'longitude': 2.}], 'locationMonoTime': NOW})
  with log.Event.from_bytes(message.to_bytes()) as received:
    assert received.which() == 'starpilotNavigation'
    assert received.starpilotNavigation.navigation.route[0].latitude == 1.
    assert received.starpilotNavigation.navigation.controlValid


def test_native_planner_navigation_cap_and_default_equivalence():
  import numpy as np
  from unittest.mock import patch
  from opendbc.car.hyundai.interface import CarInterface
  from opendbc.car.hyundai.values import CAR
  from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import Frame, NOW as FRAME_NOW, DRIVE

  cp = CarInterface.get_non_essential_params(CAR.HYUNDAI_IONIQ_6)
  cp.openpilotLongitudinalControl = True
  baseline, absent, guided = (LongitudinalPlanner(cp, init_v=20.) for _ in range(3))
  changed = False
  for tick in range(40):
    frame = Frame()
    now = FRAME_NOW + tick * 50_000_000
    frame['carState'].vEgo = 20.
    frame['carState'].gearShifter = 'drive'
    frame.logMonoTime = dict.fromkeys(frame, now)
    with patch('openpilot.selfdrive.controls.lib.longitudinal_planner.navigation_ceiling', return_value=None):
      baseline.update(frame, now_ns=now)
    absent.update(frame, now_ns=now)
    assert baseline.output_a_target == absent.output_a_target
    np.testing.assert_array_equal(baseline.mpc.params, absent.mpc.params)
    nav = messaging.new_message('starpilotNavigation')
    nav.starpilotNavigation = navigation_envelope({'enabled': True, 'controlValid': True, 'status': 'guiding', 'sessionId': 'test',
                              'revision': 'one', 'frameMonoTime': now, 'startedMonoTime': DRIVE, 'locationMonoTime': now,
                              'instruction': {'maneuverType': 'turn', 'maneuverModifier': 'right', 'distanceMeters': 20.}})
    frame['starpilotNavigation'] = nav.starpilotNavigation
    frame.logMonoTime['starpilotNavigation'] = now
    frame.valid['starpilotNavigation'] = frame.alive['starpilotNavigation'] = True
    guided.update(frame, now_ns=now)
    assert guided.output_a_target <= baseline.output_a_target
    changed |= guided.output_a_target < baseline.output_a_target
  assert changed


def test_turn_stop_hold_reuses_planner_stop_until_standstill(sm, tmp_path):
  from openpilot.common.params import Params
  from openpilot.starpilot.navigation.intent import TurnIntent
  params = Params(str(tmp_path))
  params.put_bool('AutomaticTurnInitiation', True, block=True)
  owner = TurnIntent(params)
  assert owner.guidance is not None
  assert owner.guidance.sample(NOW)
  owner.steering_capable = True
  sm['longitudinalPlan'] = NS(modelMonoTime=NOW, shouldStop=False)
  sm.logMonoTime['longitudinalPlan'] = NOW
  sm.valid['longitudinalPlan'] = sm.alive['longitudinalPlan'] = True
  def sample(model_stop=False):
    return owner.select(sm, NOW, log.Desire.none, supported=True, model_stop=model_stop)
  assert sample() == log.Desire.turnRight
  sm['longitudinalPlan'].shouldStop = True
  assert sample() == log.Desire.none
  sm['longitudinalPlan'].shouldStop = False
  sm['starpilotNavigation'].navigation.revision = 'favorite-added'
  assert sample() == log.Desire.none
  sm['carState'].standstill = True
  assert sample() == log.Desire.none
  sm['carState'].standstill = False
  assert sample() == log.Desire.turnRight
  assert sample(model_stop=True) == log.Desire.none
  sm.valid['longitudinalPlan'] = False
  assert sample() == log.Desire.none


@pytest.mark.parametrize("one_per_signal", [True, False])
@pytest.mark.parametrize("left", [True, False])
def test_turn_lane_then_turn_on_one_signal(sm, left, one_per_signal, monkeypatch):
  from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
  from openpilot.starpilot.navigation.intent import TurnIntent, matching_turn_signal
  from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy
  cs = sm['carState']
  cs.leftBlinker, cs.rightBlinker = left, not left
  cs.steeringPressed, cs.steeringTorque = False, 0.
  cs.vEgo = 21 * CV.MPH_TO_MS
  sm['starpilotNavigation'].navigation.instruction.maneuverModifier = 'left' if left else 'right'
  sm['longitudinalPlan'] = NS(modelMonoTime=NOW, shouldStop=False)
  sm.logMonoTime['longitudinalPlan'] = NOW
  sm.valid['longitudinalPlan'] = sm.alive['longitudinalPlan'] = True
  owner = TurnIntent()
  monkeypatch.setattr(owner, 'guidance', NS(sample=lambda *args, **kwargs: True))
  owner.steering_capable = True
  helper = DesireHelper(LaneChangePolicy(auto_lane_change=True, auto_delay_s=.1, one_per_signal=one_per_signal))
  def select():
    return owner.select(sm, NOW, helper.desire, supported=True, model_stop=False,
                        waiting_for_lane=helper.waiting_for_lane(cs))
  def update(clear):
    helper.update(cs, True, 0., auto_evidence=clear, engaged=True, navigation_turn=True,
                  route_turn=matching_turn_signal(sm, NOW, supported=True))
  assert select() == log.Desire.none
  update(False)
  update(False)
  assert helper.lane_change_state == log.LaneChangeState.preLaneChange
  cs.leftBlindspot, cs.rightBlindspot = left, not left
  for _ in range(4):
    update(True)
  assert helper.auto_status == 'blindspotBlocked'
  assert select() == log.Desire.none
  cs.leftBlindspot = cs.rightBlindspot = False
  update(True)
  assert helper.auto_status == 'waitingForDelay'
  update(True)
  assert select() == (log.Desire.laneChangeLeft if left else log.Desire.laneChangeRight)
  for _ in range(15):
    update(True)
  assert helper.lane_change_state == log.LaneChangeState.off
  assert select() == (log.Desire.turnLeft if left else log.Desire.turnRight)


@pytest.mark.parametrize('modifier', ['left', 'right'])
@pytest.mark.parametrize('mph', [25., 35., 45., 50., 55., 65., 75.])
def test_ordinary_turn_onset_scales_with_speed_and_keeps_final_target(modifier, mph):
  target, cruise = 14 * CV.MPH_TO_MS, mph * CV.MPH_TO_MS
  old_onset = 8 + (cruise ** 2 - target ** 2)
  new_onset = 20 + (cruise ** 2 - target ** 2) / 1.5
  maneuver = NS(maneuverType='turn', maneuverModifier=modifier, distanceMeters=old_onset)
  assert turn_speed(maneuver, 0.) > cruise
  maneuver.distanceMeters = new_onset
  assert turn_speed(maneuver, 0.) == pytest.approx(cruise)
  assert new_onset < old_onset
  if mph == 50.:
    assert .19 < new_onset / 1609.344 < .21
  elif mph >= 65.:
    assert new_onset > .3 * 1609.344  # High-speed braking needs more than a fixed 0.2-mile cap.
  for distance in (20., 8., 0.):
    maneuver.distanceMeters = distance
    assert turn_speed(maneuver, 0.) == pytest.approx(target)
    assert turn_speed(maneuver, 10.) == pytest.approx(10.)


@pytest.mark.parametrize('kind,modifier,mph', [('turn', 'sharpLeft', 10.), ('turn', 'sharpRight', 10.),
                                             ('turn', 'uturn', 5.), ('roundabout', 'right', 12.)])
def test_tight_turn_approaches_keep_the_original_margin(kind, modifier, mph):
  maneuver = NS(maneuverType=kind, maneuverModifier=modifier, distanceMeters=100.)
  assert turn_speed(maneuver, 0.) == pytest.approx(((mph * CV.MPH_TO_MS) ** 2 + .9 * 92.) ** .5)


def test_native_navigation_approach_has_braking_capacity_without_changing_cruise_or_jerk():
  from unittest.mock import patch
  from opendbc.car.hyundai.interface import CarInterface
  from opendbc.car.hyundai.values import CAR
  from openpilot.selfdrive.controls.lib import longitudinal_planner as module
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import Frame, NOW as FRAME_NOW, DRIVE
  cp = CarInterface.get_non_essential_params(CAR.HYUNDAI_IONIQ_6)
  cp.openpilotLongitudinalControl = True
  for response in (None, 'eco', 'standard', 'sport'):
    for guided, switch in ((False, False), (True, False), (True, True)):
      planner = module.LongitudinalPlanner(cp, init_v=20., navigation_auto_drive=switch)
      limit = 1.5 if switch else 1.
      for tick in range(30):
        frame = Frame()
        now = FRAME_NOW + tick * 50_000_000
        frame['carState'].vEgo = 20.
        frame['carState'].gearShifter = 'drive'
        frame.logMonoTime = dict.fromkeys(frame, now)
        with patch.object(module, 'navigation_ceiling', return_value=10. if guided else None), \
             patch.object(module, 'get_cruise_accel', wraps=module.get_cruise_accel) as cruise:
          planner.update(frame, now_ns=now, drive_id=DRIVE, traffic_mode=False, global_braking_response=response)
        if guided:
          assert cruise.call_args.kwargs['base_brake_floor'] <= -limit
          assert planner.a_cruise >= -max(limit, {'sport': 2.4, 'standard': 1.2}.get(response, 0.))
        else:
          assert cruise.call_args.kwargs['base_brake_floor'] == -{None: .5, 'eco': .6, 'standard': 1.2, 'sport': 2.4}[response]


CP = NS(openpilotLongitudinalControl=True, passive=False, dashcamOnly=False, minSteerSpeed=0., brand='toyota', carFingerprint='X')


def phone(sm, source='phone:googleMaps', observed=NOW - 1_000_000_000, distance=30.):
  nav = sm['starpilotNavigation'].navigation
  nav.source, nav.locationMonoTime = source, observed
  nav.instruction.distanceMeters = distance
  nav.nextManeuver = NS(maneuverType='', maneuverModifier='', distanceMeters=0.)
  return nav


@pytest.mark.parametrize('source', ['phone:googleMaps', 'phone:waze'])
def test_verified_phone_guidance_slows_and_assists_the_turn(sm, source):
  phone(sm, source)
  assert current_instruction(sm, NOW) is not None
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.turnRight
  assert cruise_ceiling(sm, CP, NOW, 20.) is not None


def test_phone_distance_is_advanced_by_distance_driven(sm):
  phone(sm, distance=60.)
  sm['carState'].vEgo = 8.
  sm['starpilotNavigation'].navigation.instruction.maneuverModifier = 'left'
  sm['carState'].leftBlinker, sm['carState'].rightBlinker = True, False
  # 60 m minus 8 m/s over 5 s leaves 20 m, inside the assist window; 60 m alone would not be.
  phone(sm, observed=NOW - 5_000_000_000, distance=60.)
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.turnLeft
  phone(sm, observed=NOW - 1_000_000_000, distance=200.)
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.none


def test_stale_or_unverified_phone_guidance_is_inert(sm):
  nav = phone(sm, observed=NOW - 26_000_000_000)
  assert current_instruction(sm, NOW) is None
  assert cruise_ceiling(sm, CP, NOW, 20.) is None
  phone(sm)
  nav.controlValid = False
  assert current_instruction(sm, NOW) is None
  phone(sm, observed=5_000_000_000)
  nav.controlValid = True
  assert current_instruction(sm, NOW) is None


def test_phone_guidance_ends_once_the_reported_turn_is_passed(sm):
  sm['carState'].vEgo = 15.
  phone(sm, observed=NOW - 10_000_000_000, distance=30.)
  # 150 m driven against a 30 m turn with no newer notification.
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.none
  assert cruise_ceiling(sm, CP, NOW, 20.) is None


def test_arrow_only_phone_turn_takes_its_side_from_the_signal(sm):
  nav = sm['starpilotNavigation'].navigation
  nav.source, nav.instruction.maneuverModifier = 'phone:googleMaps', ''
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.turnRight
  assert matching_turn_signal(sm, NOW, supported=True)
  sm['carState'].rightBlinker, sm['carState'].leftBlinker = False, True
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.turnLeft
  sm['carState'].leftBlinker = False
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.none
  assert not matching_turn_signal(sm, NOW, supported=True)
  cp = NS(openpilotLongitudinalControl=True, passive=False, dashcamOnly=False, minSteerSpeed=0.)
  assert cruise_ceiling(sm, cp, NOW, 20.) == pytest.approx(((14 * CV.MPH_TO_MS) ** 2 + 2 * .45 * (30 - 8)) ** .5)
  # A routed turn always names its side; without one the signal does not choose it.
  nav.source = ''
  sm['carState'].leftBlinker = True
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.none


def engaged(sm, enabled=True, state='pid'):
  sm.update(selfdriveState=NS(enabled=enabled), controlsState=NS(longControlState=state))
  return sm


def test_cue_tells_the_driver_what_the_turn_is_waiting_for(sm):
  from openpilot.starpilot.navigation.intent import turn_cue
  cs = engaged(sm)['carState']
  assert turn_cue(sm, CP, NOW, turn_initiation=True) == 'assist'
  # Signaled but not yet where the turn desire acts.
  sm['starpilotNavigation'].navigation.instruction.distanceMeters = 70.
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.none
  assert turn_cue(sm, CP, NOW, turn_initiation=True) == 'ready'
  sm['starpilotNavigation'].navigation.instruction.distanceMeters = 30.
  cs.rightBlindspot = True
  assert turn_cue(sm, CP, NOW, turn_initiation=True) == 'blindspot'
  cs.rightBlindspot = cs.rightBlinker = False
  assert turn_cue(sm, CP, NOW, turn_initiation=True) == 'signalRight'
  sm['starpilotNavigation'].navigation.instruction.maneuverModifier = 'sharpLeft'
  assert turn_cue(sm, CP, NOW, turn_initiation=True) == 'signalLeft'
  # The wrong signal is not prompted; the slowdown still shows.
  cs.rightBlinker, cs.vEgo = True, 9.
  assert turn_cue(sm, CP, NOW, turn_initiation=True) == 'slowing'
  for patch in ({'enabled': False}, {'state': 'off'}):
    assert turn_cue(engaged(sm, **patch), CP, NOW, turn_initiation=True) == ''
  engaged(sm)
  cs.vEgo = 2.
  assert turn_cue(sm, CP, NOW, turn_initiation=True) == ''
  sm['starpilotNavigation'].navigation.controlValid = False
  cs.vEgo, cs.rightBlinker = 5., False
  assert turn_cue(sm, CP, NOW, turn_initiation=True) == ''


def test_cue_reports_only_the_slowdown_with_turn_initiation_off(sm):
  from openpilot.starpilot.navigation.intent import turn_cue
  cs = engaged(sm)['carState']
  for blinker, blindspot in ((True, False), (True, True), (False, False)):
    cs.rightBlinker, cs.rightBlindspot = blinker, blindspot
    cs.vEgo = 2.
    assert turn_cue(sm, CP, NOW, turn_initiation=False) == ''
    cs.vEgo = 9.
    assert turn_cue(sm, CP, NOW, turn_initiation=False) == 'slowing'


def test_cue_for_an_arrow_only_phone_turn_asks_for_either_signal(sm):
  from openpilot.starpilot.navigation.intent import turn_cue
  phone(engaged(sm)).instruction.maneuverModifier = ''
  sm['carState'].rightBlinker = False
  assert turn_cue(sm, CP, NOW, turn_initiation=True) == 'signal'
  sm['carState'].leftBlinker = True
  assert turn_cue(sm, CP, NOW, turn_initiation=True) == 'assist'
  # Far from the turn only the slowdown is reported, and only once it binds.
  sm['starpilotNavigation'].navigation.instruction.distanceMeters = 300.
  sm['carState'].vEgo = 20.
  assert turn_cue(sm, CP, NOW, turn_initiation=True) == 'slowing'
  sm['carState'].vEgo = 10.
  assert turn_cue(sm, CP, NOW, turn_initiation=True) == ''


def test_routed_turn_distance_is_advanced_between_route_frames(sm):
  # Routes publish about once a second: a frame 0.9 s old at 6.7 m/s puts a 40 m turn at 46 m, outside the window.
  nav = sm['starpilotNavigation'].navigation
  nav.instruction.distanceMeters, nav.frameMonoTime, nav.locationMonoTime = 45.6, NOW - 900_000_000, NOW - 2_000_000_000
  sm['carState'].vEgo = 6.7
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.turnRight
  assert matching_turn_signal(sm, NOW, supported=True)
  nav.frameMonoTime = NOW
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.none
  # The routed ceiling advances from the last location fix instead.
  nav.frameMonoTime = NOW - 900_000_000
  assert cruise_ceiling(sm, CP, NOW, 20.) == pytest.approx(turn_speed(nav.instruction, 0., traveled=6.7 * 2.))


def test_stop_cleared_one_sample_after_pulling_away_does_not_hold_the_turn(sm):
  # Standstill can clear while the planner still says stop.
  from openpilot.starpilot.navigation.intent import TurnIntent
  owner: Any = TurnIntent()
  owner.guidance, owner.steering_capable = NS(sample=lambda *args, **kwargs: True), True
  sm['longitudinalPlan'] = NS(modelMonoTime=NOW, shouldStop=True)
  sm.logMonoTime['longitudinalPlan'] = NOW
  sm.valid['longitudinalPlan'] = sm.alive['longitudinalPlan'] = True
  cs, plan = sm['carState'], sm['longitudinalPlan']
  def sample(model_stop=False):
    return owner.select(sm, NOW, log.Desire.none, supported=True, model_stop=model_stop)
  assert sample() == log.Desire.none
  cs.standstill, cs.vEgo = True, 0.
  assert sample() == log.Desire.none
  cs.standstill, cs.vEgo = False, .1
  assert sample() == log.Desire.none
  plan.shouldStop = False
  assert sample() == log.Desire.turnRight
  # It flickers back on while creeping away; each clear sample releases it again.
  plan.shouldStop = True
  assert sample() == log.Desire.none
  plan.shouldStop = False
  assert sample() == log.Desire.turnRight
  # A signal that starts as the car pulls away is released the same way.
  cs.rightBlinker = False
  assert sample() == log.Desire.none
  cs.rightBlinker = plan.shouldStop = True
  assert sample() == log.Desire.none
  plan.shouldStop = False
  assert sample() == log.Desire.turnRight
  cs.vEgo = 5.
  assert sample() == log.Desire.turnRight
  # Clear of the stop, a new stop request is a new approach and holds until standstill.
  plan.shouldStop = True
  assert sample() == log.Desire.none
  plan.shouldStop = False
  assert sample() == log.Desire.none
  cs.rightBlinker = False
  assert sample() == log.Desire.none
  cs.rightBlinker = True
  assert sample() == log.Desire.turnRight


def test_ceiling_takes_the_slower_of_the_turn_and_the_next_maneuver(sm):
  nav = sm['starpilotNavigation'].navigation
  nav.instruction = NS(maneuverType='turn', maneuverModifier='right', distanceMeters=300.)
  nav.nextManeuver = NS(maneuverType='turn', maneuverModifier='uturn', distanceMeters=320.)
  assert cruise_ceiling(sm, CP, NOW, 30.) == pytest.approx(turn_speed(nav.nextManeuver, 0.))
  nav.nextManeuver = NS(maneuverType='turn', maneuverModifier='left', distanceMeters=900.)
  assert cruise_ceiling(sm, CP, NOW, 30.) == pytest.approx(turn_speed(nav.instruction, 0.))


@pytest.mark.parametrize('source', ['', 'phone:googleMaps'])
@pytest.mark.parametrize('kind,modifier', [('fork', 'slightRight'), ('fork', 'right'), ('off ramp', 'right'), ('on ramp', 'right'),
                                           ('merge', 'right'), ('continue', 'right'), ('turn', 'slightRight')])
def test_keep_ramp_merge_and_continue_neither_slow_nor_turn(sm, source, kind, modifier):
  nav = sm['starpilotNavigation'].navigation
  nav.source = source
  nav.instruction = NS(maneuverType=kind, maneuverModifier=modifier, distanceMeters=30.)
  nav.nextManeuver = NS(maneuverType=kind, maneuverModifier=modifier, distanceMeters=60.)
  assert turn_desire(sm, NOW, log.Desire.none, supported=True) == log.Desire.none
  assert not matching_turn_signal(sm, NOW, supported=True)
  assert cruise_ceiling(sm, CP, NOW, 30.) is None


def test_corolla_routing_is_non_hybrid_corolla_tss2_only():
  from opendbc.car.toyota.interface import CarInterface
  from opendbc.car.toyota.values import CAR, ToyotaFlags
  from openpilot.starpilot.navigation.intent import corolla_routing
  cp = CarInterface.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  cp.openpilotLongitudinalControl = True
  assert corolla_routing(cp)
  hybrid = CarInterface.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  hybrid.openpilotLongitudinalControl = True
  hybrid.flags |= int(ToyotaFlags.HYBRID)
  assert not corolla_routing(hybrid)
  assert not corolla_routing(CarInterface.get_non_essential_params(CAR.TOYOTA_CAMRY_TSS2))
  assert not corolla_routing(None)


@pytest.mark.parametrize('kind,modifier,mph', [('arrive', 'straight', 10.), ('arrive', '', 10.), ('end of road', 'left', 14.),
                                               ('end of road', 'right', 14.)])
def test_auto_drive_slows_for_arrival_and_end_of_road(sm, corolla, kind, modifier, mph):
  nav = sm['starpilotNavigation'].navigation
  sm['carState'].rightBlinker = False
  nav.instruction = NS(maneuverType=kind, maneuverModifier=modifier, distanceMeters=150.)
  nav.nextManeuver = NS(maneuverType='', maneuverModifier='', distanceMeters=0.)
  assert cruise_ceiling(sm, CP, NOW, 30.) is None
  target = cruise_ceiling(sm, CP, NOW, 30., auto_drive=True)
  assert target is not None and target < 30.
  assert target == pytest.approx(turn_speed(nav.instruction, 0., auto_drive=True))
  nav.instruction.distanceMeters = 5.
  assert cruise_ceiling(sm, CP, NOW, 30., auto_drive=True) == pytest.approx(mph * CV.MPH_TO_MS)


def test_oncoming_side_follows_the_side_of_the_road():
  from openpilot.starpilot.navigation.intent import oncoming_side
  assert oncoming_side(False) == -1 and oncoming_side(True) == 1


def test_auto_drive_arrival_needs_a_car_openpilot_steers(sm):
  nav = sm['starpilotNavigation'].navigation
  nav.instruction = NS(maneuverType='arrive', maneuverModifier='straight', distanceMeters=5.)
  nav.nextManeuver = NS(maneuverType='', maneuverModifier='', distanceMeters=0.)
  assert cruise_ceiling(sm, CP, NOW, 30., auto_drive=True) is None


def test_auto_drive_arrival_as_next_maneuver(sm, corolla):
  nav = sm['starpilotNavigation'].navigation
  nav.instruction = NS(maneuverType='turn', maneuverModifier='slightRight', distanceMeters=20.)
  nav.nextManeuver = NS(maneuverType='arrive', maneuverModifier='', distanceMeters=40.)
  assert cruise_ceiling(sm, CP, NOW, 30.) is None
  assert cruise_ceiling(sm, CP, NOW, 30., auto_drive=True) == pytest.approx(turn_speed(nav.nextManeuver, 0., auto_drive=True))


def test_auto_drive_route_turn_slows_to_holdable_speed(sm, corolla, monkeypatch):
  from openpilot.selfdrive.modeld.constants import ModelConstants
  from openpilot.starpilot.longitudinal import corolla_turn_speed
  speeds = [5.] * ModelConstants.IDX_N
  nav = sm['starpilotNavigation'].navigation
  nav.instruction = NS(maneuverType='turn', maneuverModifier='right', distanceMeters=5.)
  nav.nextManeuver = NS(maneuverType='', maneuverModifier='', distanceMeters=0.)
  sm['modelV2'] = NS(velocity=NS(x=speeds), orientationRate=NS(z=[-.5] * ModelConstants.IDX_N))
  sm.logMonoTime['modelV2'] = NOW
  sm.valid['modelV2'] = sm.alive['modelV2'] = True
  holdable = corolla_turn_speed.holdable_speed(.1, corolla_turn_speed.MAX_LATERAL_ACCEL)
  assert holdable < 14 * CV.MPH_TO_MS
  assert cruise_ceiling(sm, CP, NOW, 30., auto_drive=True) == pytest.approx(holdable)
  assert cruise_ceiling(sm, CP, NOW, 30.) == pytest.approx(14 * CV.MPH_TO_MS)
  sm['modelV2'].orientationRate.z = [.5] * ModelConstants.IDX_N
  assert cruise_ceiling(sm, CP, NOW, 30., auto_drive=True) == pytest.approx(14 * CV.MPH_TO_MS)
  sm['modelV2'].orientationRate.z = [-.5] * ModelConstants.IDX_N
  sm.logMonoTime['modelV2'] = NOW - 200_000_000
  assert cruise_ceiling(sm, CP, NOW, 30., auto_drive=True) == pytest.approx(14 * CV.MPH_TO_MS)


@pytest.mark.parametrize('yaw_rate,ordinary,ioniq', [(.25, 20., 20.), (.3, 20., 18.3), (.4, 17.7, 15.8), (.6, 14.4, 12.9)])
def test_ioniq_5_pe_slows_further_for_a_routed_turn_its_steering_cannot_hold(sm, monkeypatch, yaw_rate, ordinary, ioniq):
  from openpilot.selfdrive.modeld.constants import ModelConstants
  monkeypatch.setattr('openpilot.starpilot.navigation.intent.route_capable', lambda cp: True)
  nav = sm['starpilotNavigation'].navigation
  nav.instruction = NS(maneuverType='turn', maneuverModifier='right', distanceMeters=5.)
  nav.nextManeuver = NS(maneuverType='', maneuverModifier='', distanceMeters=0.)
  sm['modelV2'] = NS(velocity=NS(x=[10.] * ModelConstants.IDX_N), orientationRate=NS(z=[-yaw_rate] * ModelConstants.IDX_N))
  sm.logMonoTime['modelV2'] = NOW
  sm.valid['modelV2'] = sm.alive['modelV2'] = True
  for fingerprint, mph in (('HYUNDAI_IONIQ_5', ordinary), ('HYUNDAI_IONIQ_5_PE', ioniq)):
    cp = NS(**vars(CP) | {'carFingerprint': fingerprint})
    assert cruise_ceiling(sm, cp, NOW, 30., auto_drive=True, model_guided=True) == pytest.approx(mph * CV.MPH_TO_MS, abs=.05)


@pytest.mark.parametrize('distance,turn,signal,oncoming,guided,expected', [
  (150., 'left', 'left', -1, False, True), (60., 'left', 'left', -1, False, True), (151., 'left', 'left', -1, False, False),
  (100., 'left', 'left', -1, True, True), (100., 'slightLeft', 'left', -1, False, True), (100., 'sharpLeft', 'left', -1, True, True),
  (100., 'left', 'right', -1, False, False), (100., 'uturn', 'left', -1, False, False),
  (100., 'left', 'left', 1, False, False), (100., 'right', 'right', 1, False, True), (20., 'left', 'left', 1, False, True),
  (150., 'right', 'right', -1, False, False), (36., 'right', 'right', -1, False, False), (35., 'right', 'right', -1, False, True),
  (20., 'right', 'right', -1, False, True), (20., 'right', 'right', -1, True, False), (20., 'right', 'left', -1, False, False),
  (100., 'end of road left', 'left', -1, False, True), (30., 'end of road right', 'right', -1, False, True),
  (100., 'end of road right', 'right', -1, False, False),
])
def test_signal_for_the_routed_turn_ahead_is_held_only_where_a_lane_move_is_unsafe(sm, distance, turn, signal, oncoming, guided, expected):
  from openpilot.starpilot.navigation.intent import route_turn_signal
  step = sm['starpilotNavigation'].navigation.instruction
  if turn.startswith('end of road'):
    step.maneuverType, turn = 'end of road', turn.split()[-1]
  step.maneuverModifier, step.distanceMeters = turn, distance
  sm['carState'].leftBlinker, sm['carState'].rightBlinker = signal == 'left', signal == 'right'
  assert route_turn_signal(sm, NOW, oncoming=oncoming, model_guided=guided) == expected


@pytest.mark.parametrize('turn_signal', [False, True])
def test_turn_signal_needs_a_nudge_to_change_lanes(turn_signal):
  from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
  from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy
  cs = NS(vEgo=13., leftBlinker=False, rightBlinker=True, leftBlindspot=False, rightBlindspot=False,
          steeringPressed=False, steeringTorque=0.)
  helper = DesireHelper(LaneChangePolicy(auto_lane_change=True, auto_delay_s=.1))
  started = False
  for _ in range(40):
    helper.update(cs, True, 0., auto_evidence=True, engaged=True, turn_signal=turn_signal)
    started |= helper.lane_change_state == log.LaneChangeState.laneChangeStarting
  assert started != turn_signal
  if turn_signal:
    assert helper.lane_change_state == log.LaneChangeState.preLaneChange
    for _ in range(40):
      helper.update(cs, True, 0., auto_evidence=True, engaged=True, turn_signal=False)
    assert helper.lane_change_state == log.LaneChangeState.preLaneChange
    cs.steeringPressed, cs.steeringTorque = True, -100.
    helper.update(cs, True, 0., auto_evidence=True, engaged=True, turn_signal=False)
    assert helper.lane_change_state == log.LaneChangeState.laneChangeStarting


@pytest.mark.parametrize('kind,modifier,mph,guided', [('turn', 'right', 14., 20.), ('turn', 'left', 14., 20.), ('end of road', 'left', 14., 20.),
                                                      ('turn', 'sharpRight', 10., 14.), ('turn', 'uturn', 5., 5.),
                                                      ('arrive', 'straight', 10., 10.)])
def test_model_guided_turn_keeps_a_looser_ceiling(sm, corolla, kind, modifier, mph, guided):
  nav = sm['starpilotNavigation'].navigation
  sm['carState'].rightBlinker = False
  nav.instruction = NS(maneuverType=kind, maneuverModifier=modifier, distanceMeters=5.)
  nav.nextManeuver = NS(maneuverType='', maneuverModifier='', distanceMeters=0.)
  assert cruise_ceiling(sm, CP, NOW, 30., auto_drive=True) == pytest.approx(mph * CV.MPH_TO_MS)
  assert cruise_ceiling(sm, CP, NOW, 30., auto_drive=True, model_guided=True) == pytest.approx(guided * CV.MPH_TO_MS)


def test_model_guided_turn_of_unknown_side_keeps_the_rule(sm, corolla):
  nav = sm['starpilotNavigation'].navigation
  nav.instruction = NS(maneuverType='turn', maneuverModifier='', distanceMeters=5.)
  nav.nextManeuver = NS(maneuverType='', maneuverModifier='', distanceMeters=0.)
  assert cruise_ceiling(sm, CP, NOW, 30., auto_drive=True) == pytest.approx(14 * CV.MPH_TO_MS)
  assert cruise_ceiling(sm, CP, NOW, 30., auto_drive=True, model_guided=True) == pytest.approx(14 * CV.MPH_TO_MS)


def test_model_guided_turn_without_auto_drive(sm):
  nav = sm['starpilotNavigation'].navigation
  nav.instruction.distanceMeters = 5.
  assert cruise_ceiling(sm, CP, NOW, 30.) == pytest.approx(14 * CV.MPH_TO_MS)
  assert cruise_ceiling(sm, CP, NOW, 30., model_guided=True) == pytest.approx(20 * CV.MPH_TO_MS)


def test_model_guided_turn_may_speed_up_close_to_the_turn(sm, corolla):
  nav = sm['starpilotNavigation'].navigation
  nav.instruction = NS(maneuverType='turn', maneuverModifier='right', distanceMeters=60.)
  nav.nextManeuver = NS(maneuverType='', maneuverModifier='', distanceMeters=0.)
  sm['carState'].vEgo = 9.
  assert cruise_ceiling(sm, CP, NOW, 30., auto_drive=True) == pytest.approx(9.)
  profile = turn_speed(nav.instruction, 0., auto_drive=True, model_guided=True)
  assert profile > turn_speed(nav.instruction, 0., auto_drive=True) > 9.
  assert cruise_ceiling(sm, CP, NOW, 30., auto_drive=True, model_guided=True) == pytest.approx(profile)


@pytest.mark.parametrize('distance,v,expected', [(100., 8., 8.), (60., 10., 10.), (101., 8., None), (60., 5., None)])
def test_auto_drive_does_not_speed_up_close_to_the_turn(sm, corolla, distance, v, expected):
  nav = sm['starpilotNavigation'].navigation
  nav.instruction = NS(maneuverType='turn', maneuverModifier='right', distanceMeters=distance)
  nav.nextManeuver = NS(maneuverType='', maneuverModifier='', distanceMeters=0.)
  sm['carState'].vEgo = v
  profile = turn_speed(nav.instruction, 0., auto_drive=True)
  ceiling = cruise_ceiling(sm, CP, NOW, 30., auto_drive=True)
  assert ceiling == pytest.approx(min(profile, expected) if expected is not None else profile)
  assert cruise_ceiling(sm, CP, NOW, 30.) == pytest.approx(turn_speed(nav.instruction, 0.))


def test_a_late_turn_may_brake_harder_on_every_car_with_experimental_navigation_on():
  from unittest.mock import patch
  from opendbc.car.honda.interface import CarInterface as Honda
  from opendbc.car.honda.values import CAR as HONDA
  from opendbc.car.hyundai.interface import CarInterface as Hyundai
  from opendbc.car.hyundai.values import CAR as HYUNDAI
  from opendbc.car.toyota.interface import CarInterface as Toyota
  from opendbc.car.toyota.values import CAR as TOYOTA, ToyotaFlags
  from openpilot.selfdrive.controls.lib import longitudinal_planner as module
  from openpilot.starpilot.longitudinal.tests.test_conditional_handoff import Frame, NOW as FRAME_NOW, DRIVE
  hybrid = Toyota.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2)
  hybrid.flags |= int(ToyotaFlags.HYBRID)
  cars = (Toyota.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2), hybrid, Hyundai.get_non_essential_params(HYUNDAI.HYUNDAI_IONIQ_6),
          Honda.get_non_essential_params(HONDA.HONDA_CIVIC))
  for cp in cars:
    cp.openpilotLongitudinalControl = True
    for switch, ceiling, floor in ((True, 10., -1.5), (True, 19.4, -.6), (False, 10., -1.), (False, 19.4, -.6)):
      planner = module.LongitudinalPlanner(cp, init_v=20., navigation_auto_drive=switch)
      lowest = 0.
      for tick in range(60):
        frame = Frame()
        now = FRAME_NOW + tick * 50_000_000
        frame['carState'].vEgo = 20.
        frame['carState'].gearShifter = 'drive'
        frame.logMonoTime = dict.fromkeys(frame, now)
        with patch.object(module, 'navigation_ceiling', return_value=ceiling):
          planner.update(frame, now_ns=now, drive_id=DRIVE, traffic_mode=False)
        lowest = min(lowest, float(planner.a_cruise))
      assert lowest == pytest.approx(floor, abs=1e-6)
