from types import SimpleNamespace as NS

import pytest

from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.values import CAR, ToyotaFlags
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.starpilot.navigation.intent import TurnIntent
from openpilot.starpilot.navigation.tests.test_intent import NOW, sm as sm_fixture

sm = sm_fixture
D = log.Desire


@pytest.fixture(autouse=True)
def fresh_route_state(monkeypatch):
  monkeypatch.setattr('openpilot.starpilot.navigation.intent._declined', [None])
  monkeypatch.setattr('openpilot.starpilot.navigation.intent._lane_seen', [None, 0])


@pytest.fixture
def route(sm, tmp_path):
  params = Params(str(tmp_path))
  assert params.get_default_value('NavAutoDrive') is False
  params.put_bool('NavAutoDrive', True, block=True)
  cp = CarInterface.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  cp.openpilotLongitudinalControl = True
  cp.flags |= int(ToyotaFlags.HAS_BSM)
  cs = sm['carState']
  cs.rightBlinker = cs.steeringPressed = cs.steeringDisengage = False
  cs.steeringTorque = cs.steeringAngleDeg = 0.
  sm['longitudinalPlan'] = NS(modelMonoTime=NOW, shouldStop=False)
  sm.logMonoTime['longitudinalPlan'] = NOW
  sm.valid['longitudinalPlan'] = sm.alive['longitudinalPlan'] = True
  nav = sm['starpilotNavigation'].navigation
  return NS(params=params, cp=cp, owner=TurnIntent(params, cp), sm=sm, cs=cs, nav=nav, step=nav.instruction)


@pytest.fixture
def armed(monkeypatch):
  monkeypatch.setattr('openpilot.starpilot.navigation.intent.OVERRIDE_ARM_NS', 0)
  monkeypatch.setattr('openpilot.starpilot.navigation.intent.STEER_OVERRIDE_NS', 0)


def select(r, now=NOW, desire=D.none, supported=True, model_stop=False, **kwargs):
  return r.owner.select(r.sm, now, desire, supported=supported, model_stop=model_stop, **kwargs)


@pytest.mark.parametrize('gate', ['off', 'passive', 'dashcam'])
def test_opt_in_and_vehicle(route, gate):
  if gate == 'off':
    route.params.put_bool('NavAutoDrive', False, block=True)
  elif gate == 'passive':
    route.cp.passive = True
  else:
    route.cp.dashcamOnly = True
  route.owner = TurnIntent(route.params, route.cp.as_reader())
  assert select(route) == D.none
  route.step.maneuverType = 'fork'
  assert select(route) == D.none


@pytest.mark.parametrize('car', ['hybrid', 'camry'])
def test_other_cars_get_route_help(route, car):
  if car == 'hybrid':
    route.cp.flags |= int(ToyotaFlags.HYBRID)
  else:
    route.cp = CarInterface.get_non_essential_params(CAR.TOYOTA_CAMRY_TSS2)
  route.owner = TurnIntent(route.params, route.cp.as_reader())
  assert select(route) == D.turnRight


def test_blind_spot_sensors_are_read_per_brand(route):
  assert route.owner.has_bsm
  camry = CarInterface.get_non_essential_params(CAR.TOYOTA_CAMRY_TSS2)
  assert not TurnIntent(route.params, camry.as_reader()).has_bsm
  from opendbc.car.hyundai.interface import CarInterface as Hyundai
  from opendbc.car.hyundai.values import CAR as HYUNDAI
  from opendbc.car.mazda.interface import CarInterface as Mazda
  from opendbc.car.mazda.values import CAR as MAZDA
  ioniq = Hyundai.get_non_essential_params(HYUNDAI.HYUNDAI_IONIQ_6)
  ioniq.flags = int(ToyotaFlags.HAS_BSM)
  ioniq.deprecated.enableBsm = False
  assert not TurnIntent(route.params, ioniq.as_reader()).has_bsm
  ioniq.deprecated.enableBsm = True
  assert TurnIntent(route.params, ioniq.as_reader()).has_bsm
  assert TurnIntent(route.params, Mazda.get_non_essential_params(MAZDA.MAZDA_CX5_2022).as_reader()).has_bsm
  assert not TurnIntent(route.params, None).has_bsm


def test_a_car_with_blind_spot_sensors_gets_a_lane_request_only_with_the_switch_on(route):
  from opendbc.car.hyundai.interface import CarInterface as Hyundai
  from opendbc.car.hyundai.values import CAR as HYUNDAI
  cp = Hyundai.get_non_essential_params(HYUNDAI.HYUNDAI_IONIQ_6)
  cp.deprecated.enableBsm = True
  route.step.distanceMeters = 200.
  route.owner = TurnIntent(route.params, cp.as_reader())
  select(route)
  assert route.owner.lane_request == 1
  route.params.put_bool('NavAutoDrive', False, block=True)
  route.owner = TurnIntent(route.params, cp.as_reader())
  select(route)
  assert route.owner.lane_request == 0


def test_a_car_without_blind_spot_sensors_gets_a_lane_request_for_the_driver_to_signal(route):
  camry = CarInterface.get_non_essential_params(CAR.TOYOTA_CAMRY_TSS2)
  route.step.distanceMeters = 200.
  route.owner = TurnIntent(route.params, camry.as_reader())
  assert not route.owner.has_bsm
  select(route)
  assert route.owner.lane_request == 1
  route.params.put_bool('NavAutoDrive', False, block=True)
  route.owner = TurnIntent(route.params, camry.as_reader())
  select(route)
  assert route.owner.lane_request == 0


@pytest.mark.parametrize('side,expected', [('left', D.turnLeft), ('sharpLeft', D.turnLeft), ('right', D.turnRight),
  ('sharpRight', D.turnRight), ('slightLeft', D.none), ('straight', D.none), ('uturn', D.none), ('', D.none)])
def test_explicit_turns_only(route, side, expected):
  route.step.maneuverModifier = side
  assert select(route) == expected
  assert select(route, desire=D.laneChangeLeft) == D.laneChangeLeft
  route.cs.leftBlinker = side in ('left', 'sharpLeft')
  route.cs.rightBlinker = not route.cs.leftBlinker
  assert select(route) == expected


@pytest.mark.parametrize('field,value', [('standstill', True), ('rightBlindspot', True), ('vEgo', 14.), ('vEgo', 0.),
  ('vEgo', float('nan')), ('canValid', False), ('canTimeout', True), ('gearShifter', 'reverse')])
def test_turn_gates(route, field, value):
  setattr(route.cs, field, value)
  assert select(route) == D.none


def test_window_and_freshness(route):
  route.cs.vEgo = 13.
  route.step.distanceMeters = 79.
  assert select(route) == D.none
  route.nav.frameMonoTime -= 100_000_000
  assert select(route) == D.turnRight
  assert select(route, supported=False) == D.none
  assert select(route, stop_ahead=True) == D.none
  route.sm['carControl'].latActive = False
  assert select(route) == D.none
  route.sm['carControl'].latActive = True
  route.sm.logMonoTime['longitudinalPlan'] -= 150_000_001
  assert select(route) == D.none


@pytest.mark.parametrize('veto', ['steeringPressed', 'leftBlinker'])
def test_cancel_survives_countdown_refresh_and_dropout(armed, route, veto):
  route.step.remainingDistanceMeters = 400.
  assert select(route) == D.turnRight
  setattr(route.cs, veto, True)
  assert select(route) == D.none
  setattr(route.cs, veto, False)
  route.nav.controlValid = False
  assert select(route) == D.none
  route.nav.controlValid = True
  route.nav.revision = 'updated'
  route.step.distanceMeters, route.step.remainingDistanceMeters = 5., 375.
  assert select(route) == D.none
  route.step.distanceMeters = 30.
  assert select(route) == D.turnRight
  setattr(route.cs, veto, True)
  assert select(route) == D.none
  setattr(route.cs, veto, False)
  route.nav.sessionId = 'new'
  assert select(route) == D.turnRight


@pytest.mark.parametrize('model', [True, False])
def test_stop_until_standstill_and_clear(route, model):
  plan = route.sm['longitudinalPlan']
  plan.shouldStop = not model
  assert select(route, model_stop=model) == D.none
  plan.shouldStop = False
  assert select(route) == D.none
  route.cs.standstill = True
  assert select(route) == D.none
  route.cs.standstill = False
  assert select(route, model_stop=True) == D.none
  assert select(route) == D.turnRight


def test_phone_requires_admission_and_side(route):
  route.nav.source = 'phone:iphoneGoogleMaps'
  route.nav.controlValid = False
  assert select(route) == D.none
  route.nav.controlValid = True
  route.step.maneuverModifier = ''
  assert select(route) == D.none
  route.step.maneuverModifier = 'left'
  assert select(route) == D.turnLeft
  route.cs.leftBlindspot = True
  assert select(route) == D.none


@pytest.mark.parametrize('kind', ['fork', 'off ramp', 'on ramp', 'ramp', 'exit'])
@pytest.mark.parametrize('side,expected', [('slightLeft', D.keepLeft), ('right', D.keepRight), ('straight', D.none)])
def test_keep_window(route, kind, side, expected):
  route.step.maneuverType, route.step.maneuverModifier = kind, side
  route.cs.vEgo = 30.
  for distance, desire in [(301., D.none), (300., expected), (1., expected), (0., D.none)]:
    route.step.distanceMeters = distance
    assert select(route) == desire


def test_live_disable(route):
  assert select(route) == D.turnRight
  route.params.put_bool('NavAutoDrive', False, block=True)
  now = NOW + 1_000_000_000
  route.sm.logMonoTime = dict.fromkeys(route.sm, now)
  route.nav.frameMonoTime = route.nav.locationMonoTime = now
  assert select(route, now) == D.none


def test_override_during_missing_route_sample(armed, route):
  assert select(route) == D.turnRight
  route.cs.leftBlinker = True
  route.nav.controlValid = False
  assert select(route) == D.none
  route.cs.leftBlinker = False
  route.nav.controlValid = True
  assert select(route) == D.none


@pytest.mark.parametrize('side,cue', [('left', 'autoLeft'), ('right', 'autoRight')])
def test_cue_shows_route_turn(route, side, cue):
  from openpilot.starpilot.navigation.intent import turn_cue
  route.step.maneuverModifier = side
  route.sm['selfdriveState'] = NS(enabled=False)
  assert turn_cue(route.sm, route.cp, NOW, auto_drive=True) == cue
  assert turn_cue(route.sm, route.cp, NOW) != cue
  setattr(route.cs, 'leftBlindspot' if side == 'left' else 'rightBlindspot', True)
  assert turn_cue(route.sm, route.cp, NOW, auto_drive=True) != cue


@pytest.mark.parametrize('side,angle', [('left', 35.), ('right', -35.)])
def test_cue_asks_nothing_once_the_wheel_is_over(route, side, angle):
  from openpilot.starpilot.navigation.intent import turn_cue
  route.step.maneuverModifier = side
  route.sm['selfdriveState'] = NS(enabled=False)
  route.cs.steeringAngleDeg = angle
  assert turn_cue(route.sm, route.cp, NOW, auto_drive=True) == ''
  route.cs.steeringAngleDeg = -angle
  assert turn_cue(route.sm, route.cp, NOW, auto_drive=True) == ('autoLeft' if side == 'left' else 'autoRight')


@pytest.mark.parametrize('kind,speed,expected', [('arrive', 6.9, 6.1), ('arrive', 5.8, 5.655), ('arrive', 11.2, 9.694)])
def test_a_late_arrival_notice_brakes_gently(route, kind, speed, expected):
  from openpilot.starpilot.navigation import intent
  route.sm['carControl'].longActive = True
  route.sm.alive['modelV2'] = False
  route.cs.vEgo, route.step.distanceMeters = speed, 35.
  route.step.maneuverType, route.step.maneuverModifier = kind, 'left'
  route.nav.locationMonoTime = NOW
  route.nav.nextManeuver = NS(maneuverType='', maneuverModifier='', distanceMeters=0.)
  assert intent.cruise_ceiling(route.sm, route.cp, NOW, 15., auto_drive=True, model_guided=False) == pytest.approx(expected, abs=.01)


def test_signal_away_from_a_routed_turn_ends_its_slowdown(route, monkeypatch):
  from openpilot.starpilot.navigation import intent
  route.sm['carControl'].longActive = True
  route.cs.vEgo, route.step.distanceMeters = 12., 60.
  route.nav.nextManeuver = NS(maneuverType='', maneuverModifier='', distanceMeters=0.)
  slowed = intent.cruise_ceiling(route.sm, route.cp, NOW, 30., auto_drive=True)
  assert slowed is not None and slowed < 12.5
  route.cs.rightBlinker = True
  assert intent.cruise_ceiling(route.sm, route.cp, NOW, 30., auto_drive=True) == slowed
  route.cs.rightBlinker, route.cs.leftBlinker = False, True
  assert intent.cruise_ceiling(route.sm, route.cp, NOW, 30., auto_drive=True) is None
  route.cs.leftBlinker = False
  assert intent.cruise_ceiling(route.sm, route.cp, NOW, 30., auto_drive=True) is None
  route.step.text = 'Turn right onto another road'
  assert intent.cruise_ceiling(route.sm, route.cp, NOW, 30., auto_drive=True) is not None


@pytest.mark.parametrize('kind,speed,distance,expected', [
  ('turn', 12., 250., 1), ('turn', 12., 251., 0), ('turn', 12., 72., 0),
  ('exit', 25., 1500., 1), ('off ramp', 25., 1501., 0), ('fork', 30., 300., 0), ('on ramp', 25., 350., 1),
  ('continue', 30., 600., 0), ('exit', 12., 350., 0),
])
def test_lane_approach(route, kind, speed, distance, expected):
  route.cs.vEgo = speed
  route.step.maneuverType, route.step.distanceMeters = kind, distance
  select(route)
  assert route.owner.lane_request == expected


@pytest.mark.parametrize('gate', ['off', 'brakePressed', 'steeringPressed', 'steeringDisengage', 'leftBlindspot', 'rightBlinker',
                                  'stop', 'stale', 'lat', 'noSide'])
def test_lane_request_gates(armed, route, gate):
  route.cs.vEgo = 27.
  route.step.maneuverType, route.step.maneuverModifier, route.step.distanceMeters = 'fork', 'slightLeft', 600.
  if gate == 'off':
    route.params.put_bool('NavAutoDrive', False, block=True)
  elif gate == 'stop':
    route.sm['longitudinalPlan'].shouldStop = True
  elif gate == 'stale':
    route.nav.frameMonoTime = 1
  elif gate == 'lat':
    route.sm['carControl'].latActive = False
  elif gate == 'noSide':
    route.nav.source = 'phone:googleMaps'
    route.step.maneuverModifier = ''
  else:
    select(route)
    assert route.owner.lane_request == -1
    setattr(route.cs, gate, True)
  assert select(route) == D.none
  assert route.owner.lane_request == 0
  if gate in ('brakePressed', 'steeringPressed', 'rightBlinker'):
    setattr(route.cs, gate, False)
    select(route)
    assert route.owner.lane_request == 0


@pytest.mark.parametrize('gate', ['clear', 'steeringPressed', 'brakePressed', 'rightBlindspot', 'leftBlinker', 'stale', 'stop',
                                  'session', 'map', 'cruise', 'disabled'])
def test_recheck_before_model_pulse(armed, route, gate, monkeypatch):
  from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
  from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy
  from openpilot.starpilot.navigation.lane_change import select_desire
  from openpilot.starpilot.navigation.tests.test_notification_map import BOOT, packet
  helper = DesireHelper(LaneChangePolicy(auto_requires_cruise=True))
  route.step.maneuverType, route.step.distanceMeters = 'off ramp', 800.
  route.cs.vEgo = 25.
  sm = route.sm
  sm['carControl'].enabled = True
  sm['mapdOut'] = packet(oneWay=True, lanes=3, directionalLanes=3).mapdOut
  sm.alive['mapdOut'] = sm.valid['mapdOut'] = True
  sm.seen = dict.fromkeys(sm, True)
  monkeypatch.setattr('openpilot.starpilot.navigation.lane_change.boottime_ns', lambda: BOOT)

  def frame(tick):
    now = NOW + tick * 50_000_000
    sm.logMonoTime = dict.fromkeys(sm, now)
    sm.logMonoTime['mapdOut'] = BOOT
    route.nav.frameMonoTime = route.nav.locationMonoTime = now
    desire = select_desire(sm, route.owner, helper, now, supported=True, model_stop=False, side_turn=False, stop_ahead=False)
    helper.update(route.cs, True, 1., nav_request=route.owner.lane_request, now_ns=now, auto_evidence=True, engaged=True)
    return desire

  route.cs.rightBlinker = True
  route.owner.auto_drive.sample(NOW - 950_000_000)  # Next refresh falls on the queued pulse.
  for i in range(21):
    assert frame(i) == D.none
  assert helper.desire == D.laneChangeRight
  if gate == 'stale':
    route.nav.controlValid = False
  elif gate == 'session':
    route.nav.sessionId = 'other'
  elif gate == 'stop':
    sm['longitudinalPlan'].shouldStop = True
  elif gate == 'map':
    sm['mapdOut'].oneWay = False
  elif gate == 'cruise':
    sm['carControl'].enabled = False
  elif gate == 'disabled':
    route.params.put_bool('NavAutoDrive', False, block=True)
  elif gate != 'clear':
    setattr(route.cs, gate, True)
  assert frame(21) == (D.laneChangeRight if gate == 'clear' else D.none)


@pytest.mark.parametrize('side,expected', [('left', D.turnLeft), ('right', D.turnRight), ('straight', D.none)])
def test_end_of_road_is_a_route_turn(route, side, expected):
  route.step.maneuverType, route.step.maneuverModifier = 'end of road', side
  assert select(route) == expected


def test_cancel_survives_highway_horizon_crossing(armed, route):
  route.step.maneuverType, route.step.maneuverModifier = 'fork', 'right'
  route.step.distanceMeters = 600.
  route.cs.vEgo = 20.1
  select(route)
  assert route.owner.lane_request == 1
  route.cs.vEgo, route.cs.brakePressed = 19.9, True
  select(route)
  route.cs.vEgo, route.cs.brakePressed = 20.1, False
  select(route)
  assert route.owner.lane_request == 0


def test_lane_suggestion_waits_for_signal(route, monkeypatch):
  from openpilot.starpilot.navigation.intent import turn_cue
  monkeypatch.setattr('openpilot.starpilot.navigation.lane_change.marked_lane', lambda model, direction, width: True)
  route.step.maneuverType, route.step.maneuverModifier, route.step.distanceMeters = 'off ramp', 'right', 800.
  route.cs.vEgo = 25.
  route.sm['selfdriveState'] = NS(enabled=False)
  model = NS()
  assert turn_cue(route.sm, route.cp, NOW, auto_drive=True, model=model) == 'laneRight'
  assert turn_cue(route.sm, route.cp, NOW, auto_drive=False, model=model) != 'laneRight'
  route.cs.rightBlinker = True
  assert turn_cue(route.sm, route.cp, NOW, auto_drive=True, model=model) != 'laneRight'
  route.cs.rightBlinker, route.cs.rightBlindspot = False, True
  assert turn_cue(route.sm, route.cp, NOW, auto_drive=True, model=model) != 'laneRight'


def test_lane_suggestion_holds_through_a_gap_in_the_markings(route, monkeypatch):
  from openpilot.starpilot.navigation import intent
  marked = [False]
  monkeypatch.setattr('openpilot.starpilot.navigation.lane_change.marked_lane', lambda model, direction, width: marked[0])
  route.step.maneuverType, route.step.maneuverModifier, route.step.distanceMeters = 'off ramp', 'right', 800.
  route.cs.vEgo = 25.
  route.sm['selfdriveState'] = NS(enabled=False)

  def cue(after_ms, lane):
    now = NOW + after_ms * 1_000_000
    marked[0] = lane
    route.sm.logMonoTime = dict.fromkeys(route.sm.logMonoTime, now)
    route.nav.frameMonoTime = route.nav.locationMonoTime = now
    return intent.turn_cue(route.sm, route.cp, now, auto_drive=True, model=NS()) == 'laneRight'

  assert not cue(0, False)
  assert cue(100, True)
  assert cue(1000, False)
  assert not cue(2200, False)
  assert cue(2300, True)
  route.cs.rightBlinker = True
  assert not cue(2400, False)
  route.cs.rightBlinker = False
  assert not cue(2500, False)


def at(r, now):
  r.sm.logMonoTime = dict.fromkeys(r.sm.logMonoTime, now)
  r.nav.frameMonoTime = r.nav.locationMonoTime = now
  return select(r, now=now)


def test_held_input_from_last_turn_does_not_cancel(route):
  route.cs.steeringPressed, route.cs.steeringTorque = True, 150.
  assert at(route, NOW) == D.turnRight
  route.cs.steeringPressed, route.cs.steeringTorque = False, 0.
  assert at(route, NOW + 500_000_000) == D.turnRight
  route.cs.steeringPressed, route.cs.steeringTorque = True, 150.
  assert at(route, NOW + 600_000_000) == D.turnRight
  route.cs.steeringPressed, route.cs.steeringTorque = False, 0.
  assert at(route, NOW + 700_000_000) == D.turnRight
  assert at(route, NOW + 1_800_000_000) == D.turnRight
  route.cs.steeringPressed, route.cs.steeringTorque = True, 150.
  assert at(route, NOW + 1_900_000_000) == D.turnRight
  assert at(route, NOW + 2_250_000_000) == D.none
  route.cs.steeringPressed, route.cs.steeringTorque = False, 0.
  assert at(route, NOW + 2_300_000_000) == D.none


def test_unwinding_wheel_does_not_arm(route):
  route.cs.steeringAngleDeg = 60.
  assert at(route, NOW) == D.turnRight
  assert at(route, NOW + 1_500_000_000) == D.turnRight
  route.cs.steeringPressed, route.cs.steeringTorque = True, 150.
  assert at(route, NOW + 1_600_000_000) == D.turnRight
  assert at(route, NOW + 2_000_000_000) == D.turnRight


@pytest.mark.parametrize('torque,cancels', [(-150., False), (150., True)])
def test_steering_toward_turn_does_not_cancel(armed, route, torque, cancels):
  assert select(route) == D.turnRight
  route.cs.steeringPressed, route.cs.steeringTorque = True, torque
  assert select(route) == (D.none if cancels else D.turnRight)


def test_far_input_does_not_cancel_turn(armed, route):
  route.step.distanceMeters = 900.
  route.cs.brakePressed = True
  assert select(route) == D.none
  route.cs.brakePressed = False
  route.step.distanceMeters = 30.
  assert select(route) == D.turnRight


@pytest.mark.parametrize('distance', [250., 90., 30.])
def test_brake_does_not_cancel_turn(armed, route, distance):
  route.step.distanceMeters = distance
  select(route)
  route.cs.brakePressed = True
  select(route)
  route.cs.brakePressed = False
  route.step.distanceMeters = 30.
  assert select(route) == D.turnRight


def test_roundabout_target_with_auto_drive():
  from openpilot.common.constants import CV
  from openpilot.starpilot.navigation.intent import turn_target
  step = NS(maneuverType='roundabout', maneuverModifier='right', distanceMeters=8.)
  assert turn_target(step, 0., auto_drive=True) == pytest.approx(18. * CV.MPH_TO_MS)
  assert turn_target(step, 0.) == pytest.approx(12. * CV.MPH_TO_MS)


def test_brake_at_standstill_does_not_cancel(armed, route):
  route.cs.vEgo, route.cs.standstill, route.cs.brakePressed = 0., True, True
  assert select(route) == D.none
  route.cs.vEgo, route.cs.standstill, route.cs.brakePressed = 5., False, False
  assert select(route) == D.turnRight


def test_cue_drops_auto_after_cancel(armed, route):
  from openpilot.starpilot.navigation import intent
  intent._cue_override = intent.RouteOverride()
  route.step.maneuverModifier = 'left'
  assert intent.turn_cue(route.sm, route.cp, NOW, auto_drive=True) == 'autoLeft'
  route.cs.steeringPressed, route.cs.steeringTorque = True, -150.
  intent.turn_cue(route.sm, route.cp, NOW, auto_drive=True)
  route.cs.steeringPressed, route.cs.steeringTorque = False, 0.
  assert intent.turn_cue(route.sm, route.cp, NOW, auto_drive=True) != 'autoLeft'
