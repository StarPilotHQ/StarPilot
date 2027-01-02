"""Signalled lane changes on a route, through modeld's own lane change block, with nudge and automatic lane changes."""
import ast
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.values import CAR
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.starpilot.lateral import auto_lane_change, signal_turn
from openpilot.starpilot.lateral.adjacent_lane_evidence import LaneEvidence
from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy
from openpilot.starpilot.navigation import intent as route_intent, lane_change

T0 = 20_000_000_000
START = 10_000_000_000
D = log.Desire
CHANGES = (D.laneChangeLeft, D.laneChangeRight)
NUDGE = (2.5, 3.)


def modeld_block():
  source = Path(__file__).resolve().parents[3] / 'selfdrive/modeld/modeld.py'
  published = next(node.body for node in ast.walk(ast.parse(source.read_text()))
                   if isinstance(node, ast.If) and ast.unparse(node.test) == 'published')
  text = [ast.unparse(node) for node in published]
  first = next(i for i, line in enumerate(text) if line.startswith('car_state = '))
  last = next(i for i, line in enumerate(text) if line.startswith('DH.update('))
  replaced = ('paired_clocks_ns', 'refresh_lane_change_policy')
  return compile('\n'.join(line for line in text[first:last + 1] if not any(name in line for name in replaced)), 'modeld', 'exec')


BLOCK = modeld_block()


def line(y):
  return NS(x=ModelConstants.X_IDXS, y=[y] * ModelConstants.IDX_N)


def during(window, t):
  return window is not None and window[0] <= t < window[1]


@pytest.fixture
def drive(monkeypatch, tmp_path):
  clock = NS(now=T0)
  for module in (auto_lane_change, lane_change, signal_turn):
    monkeypatch.setattr(module, 'boottime_ns', lambda: clock.now)
  monkeypatch.setattr(route_intent, '_declined', [None])

  def run(*, auto, switch=True, side=1, distance=277., v=27., kind='off ramp', modifier='slightRight', divided=False, width=3.7,
          nudge=None, steer_away=None, blind_spot=None, unmarked=None, turning=None, seconds=8., accel=0., braking=False):
    """The first lane change desire handed to the model, as (time, desire), and how long it was asked for."""
    params = Params(str(tmp_path))
    params.put_bool('NavAutoDrive', switch, block=True)
    params.put_bool('AutomaticTurnInitiation', False, block=True)
    cp = CarInterface.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
    intent = route_intent.TurnIntent(params, cp)
    policy = LaneChangePolicy(auto_lane_change=auto, auto_delay_s=.2)
    helper = DesireHelper(policy)
    monkeypatch.setattr(lane_change, 'divided_road', lambda sm, now: divided)
    cs = NS(canValid=True, canTimeout=False, gearShifter='drive', vEgo=v, aEgo=accel, standstill=False, leftBlindspot=False, rightBlindspot=False,
            gasPressed=False, brakePressed=braking, steeringDisengage=False, steeringAngleDeg=0.)
    step = NS(maneuverType=kind, maneuverModifier=modifier, text='')
    nav = NS(enabled=True, controlValid=True, status='guiding', sessionId='s', revision='1', startedMonoTime=START, instruction=step, version=2)
    plan = NS(shouldStop=False, speeds=[v])
    sm = type('SM', (dict,), {})(starpilotNavigation=NS(navigation=nav), deviceState=NS(started=True, startedMonoTime=START), carState=cs,
                                 carControl=NS(latActive=True, enabled=True), longitudinalPlan=plan,
                                 extrinsicsCalibration=NS(calStatus=log.ExtrinsicsCalibration.Status.calibrated, rpyCalib=[0.] * 3))
    sm.valid = sm.alive = sm.seen = dict.fromkeys(sm, True)
    asked = []
    for tick in range(int(seconds * 20)):
      t, now = tick * .05, T0 + tick * 50_000_000
      clock.now = now
      sm.logMonoTime, sm.recv_time = dict.fromkeys(sm, now), dict.fromkeys(sm, now * 1e-9)
      plan.modelMonoTime = nav.frameMonoTime = nav.locationMonoTime = now
      step.distanceMeters = distance - v * t
      step.remainingDistanceMeters = step.distanceMeters + 5000.
      cs.leftBlinker, cs.rightBlinker = t >= 1. and side < 0, t >= 1. and side > 0
      cs.leftBlindspot = cs.rightBlindspot = during(blind_spot, t)
      cs.steeringPressed = during(nudge, t) or during(steer_away, t)
      cs.steeringTorque = -150. * side if during(nudge, t) else 150. * side if during(steer_away, t) else 0.
      desire = lane_change.select_desire(sm, intent, helper, now, supported=True, model_stop=False, stop_ahead=False, side_turn=False)
      if desire in CHANGES:
        asked.append((round(t, 2), desire))
      ys = [-1.8 - width, -1.8, 1.8, 1.8 + width]
      outer = .3 if during(unmarked, t) else .95
      forecast = [0.] * 32
      for offset in range(0, 32, 8):
        forecast[offset + (D.turnRight if during(turning, t) else D.none)] = 1.
      model = NS(frameId=tick, frameAge=0, timestampEof=now, laneLines=[line(y) for y in ys], laneLineProbs=[outer, .95, .95, outer], laneLineStds=[.1] * 4,
                 roadEdges=[line(ys[0] - .5), line(ys[3] + .5)], roadEdgeStds=[.1] * 2, action=NS(shouldStop=False),
                 meta=NS(desirePrediction=forecast))
      exec(BLOCK, {'sm': sm, 'DH': helper, 'navigation_turn': intent, 'runtime_lane_policy': policy, 'mono_now_ns': now, 'boot_now_ns': now, 'clock_skew_ns': 0,
                       'CP': cp, 'log': log, 'lane_clock_guard': NS(ready=lambda *args: True), 'modelv2_send': NS(modelV2=model, valid=True, logMonoTime=now),
                       'auto_vehicle_capable': True, 'lane_change_available': True, 'turn_supported': True, 'experimental_nav': switch, 'nav_inputs': None,
                       'is_rhd': False, 'lane_change_prob': .9 if asked and t - asked[0][0] < 3. else 0., 'LaneEvidence': LaneEvidence,
                       'auto_evidence': auto_lane_change.auto_evidence, 'auto_trigger_engaged': auto_lane_change.auto_trigger_engaged,
                       'forecast_turn': signal_turn.forecast_turn, 'divided_road': lane_change.divided_road,
                       'marked_lane': lane_change.marked_lane,
                       'slowing_signal': signal_turn.slowing_signal, 'oncoming_side': route_intent.oncoming_side,
                       'matching_turn_signal': route_intent.matching_turn_signal, 'route_turn_signal': route_intent.route_turn_signal})
    return asked[0] if asked else None, round(len(asked) * .05, 2)
  return run


@pytest.mark.parametrize('side,kind,modifier', [(1, 'off ramp', 'slightRight'), (-1, 'fork', 'slightLeft'), (-1, 'off ramp', 'slightRight')])
@pytest.mark.parametrize('distance', [1200., 347., 277.])
def test_a_signal_near_an_exit_works_as_with_the_switch_off(drive, side, kind, modifier, distance):
  road = {'side': side, 'kind': kind, 'modifier': modifier, 'distance': distance}
  desire = D.laneChangeRight if side > 0 else D.laneChangeLeft
  for switch in (False, True):
    assert drive(auto=False, nudge=NUDGE, switch=switch, **road)[0] == (2.55, desire)
    assert drive(auto=False, switch=switch, **road)[0] is None
    assert drive(auto=True, switch=switch, **road)[0] == (1.25, desire)


def test_automatic_change_waits_for_blind_spot_and_width_near_an_exit(drive):
  assert drive(auto=True, blind_spot=(0., 9.))[0] is None
  assert drive(auto=False, nudge=NUDGE, blind_spot=(0., 9.))[0] is None
  assert drive(auto=True, width=2.5)[0] is None
  assert drive(auto=False, nudge=NUDGE, width=2.5)[0] == (2.55, D.laneChangeRight)


def test_a_signal_at_the_turn_itself_is_still_the_turn(drive):
  corner = {'distance': 72., 'v': 12., 'kind': 'turn', 'modifier': 'right', 'seconds': 5.}
  assert drive(auto=True, **corner)[0] is None
  assert drive(auto=False, nudge=NUDGE, **corner)[0] is None


@pytest.mark.parametrize('divided', [False, True])
@pytest.mark.parametrize('switch', [False, True])
@pytest.mark.parametrize('side,kind,modifier', [(1, 'off ramp', 'slightRight'), (-1, 'off ramp', 'slightLeft'), (1, 'fork', 'slightRight'),
                                                (-1, 'fork', 'slightLeft'), (1, 'turn', 'right'), (-1, 'turn', 'left'), (-1, 'off ramp', 'slightRight')])
def test_nudge_style_never_changes_lanes_without_a_nudge(drive, divided, switch, side, kind, modifier):
  for v, distance in ((27., 1400.), (27., 347.), (27., 277.), (12., 212.), (12., 132.)):
    road = {'auto': False, 'switch': switch, 'side': side, 'kind': kind, 'modifier': modifier, 'divided': divided, 'v': v, 'distance': distance}
    assert drive(**road)[0] is None
    assert drive(steer_away=(2.5, 3.), **road)[0] is None


@pytest.mark.parametrize('distance', [1200., 360.])
def test_the_route_does_not_change_when_either_style_starts(drive, distance):
  for switch in (False, True):
    road = {'switch': switch, 'distance': distance, 'divided': True}
    assert drive(auto=False, nudge=(1.5, 2.), **road) == ((1.55, D.laneChangeRight), 3.05)
    assert drive(auto=True, **road) == ((1.25, D.laneChangeRight), 3.05)
    assert drive(auto=True, turning=(0., 9.), **road)[0] is None


def test_deceleration_alone_does_not_block_a_confirmed_same_direction_lane(drive):
  road = {'auto': True, 'switch': False, 'side': -1, 'v': 12., 'accel': -.8}
  assert drive(**road, divided=True)[0] == (1.25, D.laneChangeLeft)
  assert drive(**road, divided=False)[0] is None
  assert drive(**road, divided=True, braking=True)[0] is None
  assert drive(**road, divided=True, unmarked=(0., 9.))[0] is None
  assert drive(**road, divided=True, blind_spot=(0., 9.))[0] is None
  assert drive(**road, divided=True, width=2.5)[0] is None
