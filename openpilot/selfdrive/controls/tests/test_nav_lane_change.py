import pytest

from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper, LANE_CHANGE_SPEED_MIN
from openpilot.selfdrive.controls.tests.test_desire_helper_preferences import car
from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy

NOW = 10_000_000_000
DT = 50_000_000
State = log.LaneChangeState


def signal(cs, side):
  cs.leftBlinker, cs.rightBlinker = side < 0, side > 0
  return cs


def update(helper, cs, tick, side=-1, evidence=True, engaged=True, active=True, prob=1.):
  helper.update(cs, active, prob, nav_request=side, auto_evidence=evidence, engaged=engaged, now_ns=NOW + tick * DT)
  return helper.desire


@pytest.mark.parametrize('side,desire', [(-1, log.Desire.laneChangeLeft), (1, log.Desire.laneChangeRight)])
@pytest.mark.parametrize('once', [True, False])
def test_single_lane_then_six_seconds_clear(side, desire, once):
  helper = DesireHelper(LaneChangePolicy(one_per_signal=once, auto_delay_s=0.))
  cs = signal(car(brakePressed=False), side)
  for i in range(20):
    assert update(helper, cs, i, side) == log.Desire.none
    assert helper.lane_change_state == State.preLaneChange
  assert update(helper, cs, 20, side) == desire
  for i in range(21, 35):
    update(helper, cs, i, side, prob=0.)
    if helper.lane_change_state == State.off:
      break
  assert helper.lane_change_state == State.off
  end = i
  signal(cs, 0)
  update(helper, cs, end + 1, side)
  signal(cs, side)
  for i in range(end + 2, end + 120):
    assert update(helper, cs, i, side) == log.Desire.none
    assert helper.nav_direction == 0
  fired = [i for i in range(end + 120, end + 142) if update(helper, cs, i, side) == desire]
  assert fired and fired[0] >= end + 138


@pytest.mark.parametrize('field', ['leftBlindspot', 'brakePressed', 'steeringPressed', 'rightBlinker', 'vEgo'])
@pytest.mark.parametrize('tick', [8, 21])
def test_override_withdraws_queued_and_active_change(field, tick):
  helper, cs = DesireHelper(), signal(car(brakePressed=False), -1)
  for i in range(tick):
    update(helper, cs, i)
  assert helper.nav_direction == -1
  setattr(cs, field, LANE_CHANGE_SPEED_MIN if field == 'vEgo' else True)
  assert not helper.nav_allowed(cs, -1, NOW + tick * DT)
  assert update(helper, cs, tick) == log.Desire.none
  assert helper.nav_direction == 0 and helper.lane_change_state == State.off


@pytest.mark.parametrize('patch', [{'active': False}, {'engaged': False}, {'evidence': False}, {'side': 0}, {'side': 1}])
def test_continuous_evidence_required(patch):
  helper, cs = DesireHelper(), signal(car(brakePressed=False), -1)
  for i in range(20):
    update(helper, cs, i)
  assert update(helper, cs, 20, **patch) == log.Desire.none
  assert helper.nav_direction == 0


@pytest.mark.parametrize('policy', [LaneChangePolicy(enabled=False), LaneChangePolicy(minimum_speed_mps=20.)])
def test_policy_limits(policy):
  helper, cs = DesireHelper(policy), signal(car(brakePressed=False), -1)
  for i in range(40):
    assert update(helper, cs, i) == log.Desire.none
    assert helper.lane_change_state == State.off


def test_route_only_suggests_until_driver_signals():
  helper, cs = DesireHelper(LaneChangePolicy(auto_delay_s=0.)), car(brakePressed=False)
  for i in range(40):
    assert update(helper, cs, i) == log.Desire.none
    assert helper.nav_direction == 0
  signal(cs, -1)
  for i in range(40, 60):
    update(helper, cs, i)
  assert helper.nav_direction == -1
  assert update(helper, cs, 60) == log.Desire.laneChangeLeft
  signal(cs, 0)
  assert update(helper, cs, 61) == log.Desire.laneChangeLeft
