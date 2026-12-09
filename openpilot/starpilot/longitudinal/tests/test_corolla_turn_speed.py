import math
from types import SimpleNamespace as NS

import numpy as np
import pytest

from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.values import CAR
from openpilot.common.test import require_value
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.starpilot.longitudinal.corolla_turn_speed import (
  CorollaTurnSpeed, HOLD_SECONDS, MAX_LATERAL_ACCEL, MIN_SPEED, holdable_speed, planned_curvature, supported,
)


def model(curvature=0.0, speed=6.0, start=0.0, spike=None):
  rates = [curvature * speed if stamp >= start else 0.0 for stamp in ModelConstants.T_IDXS]
  if spike is not None:
    rates[spike] = 0.5
  return NS(velocity=NS(x=[speed] * ModelConstants.IDX_N), orientationRate=NS(z=rates))


def _cp(car, long=True):
  cp = CarInterface.get_non_essential_params(car)
  cp.openpilotLongitudinalControl = long
  return cp


def test_only_corolla_with_longitudinal_control():
  assert supported(_cp(CAR.TOYOTA_COROLLA_TSS2))
  assert not supported(_cp(CAR.TOYOTA_COROLLA_TSS2, long=False))
  assert not supported(_cp(CAR.TOYOTA_CAMRY_TSS2))


def test_tight_planned_turn_sets_ceiling_from_steering_authority():
  from openpilot.starpilot.longitudinal.corolla_turn_speed import ENTRY_DECEL
  policy = CorollaTurnSpeed()
  goal = holdable_speed(0.06, MAX_LATERAL_ACCEL)
  first = require_value(policy.update(model(0.06, start=3.0), 9.0, 0.05, True))
  assert first == pytest.approx(9.0 - ENTRY_DECEL * 0.05) and policy.ceiling == pytest.approx(goal)
  previous = first
  for _ in range(200):
    current = require_value(policy.update(model(0.06, start=3.0), 9.0, 0.05, True))
    assert 0.0 <= previous - current <= ENTRY_DECEL * 0.05 + 1e-9
    previous = current
  assert current == pytest.approx(goal)
  slow = CorollaTurnSpeed()
  assert slow.update(model(0.5, start=1.0), 3.0, 0.05, True) == MIN_SPEED and slow.ceiling == MIN_SPEED


@pytest.mark.parametrize('case', ('gentle', 'beyond_horizon', 'single_spike', 'fast', 'inactive', 'short', 'nan'))
def test_no_ceiling_without_a_credible_tight_turn(case):
  frame, speed, active = model(0.06), 9.0, True
  if case == 'gentle':
    frame = model(0.006)
  elif case == 'beyond_horizon':
    frame = model(0.06, start=5.0)
  elif case == 'single_spike':
    frame = model(0.0, spike=10)
  elif case == 'fast':
    speed = 20.0
  elif case == 'inactive':
    active = False
  elif case == 'short':
    frame = NS(velocity=NS(x=[6.0] * 5), orientationRate=NS(z=[0.4] * 5))
  elif case == 'nan':
    frame.orientationRate.z[3] = float('nan')
  assert CorollaTurnSpeed().update(frame, speed, 0.05, active) is None
  if case in ('short', 'nan'):
    assert planned_curvature(frame) is None


def test_ceiling_latches_lowest_then_releases_after_hold():
  policy = CorollaTurnSpeed()
  policy.update(model(0.07, start=2.0), 4.0, 0.05, True)
  low = policy.ceiling
  assert policy.update(model(0.04, start=2.0), 4.0, 0.05, True) == low == policy.ceiling
  steps = 0
  while policy.update(model(0.0), 4.0, 0.05, True) == low:
    steps += 1
  assert abs(steps - HOLD_SECONDS / 0.05) <= 1 and policy.ceiling is None
  policy.update(model(0.07, start=2.0), 8.0, 0.05, True)
  assert policy.update(model(0.07, start=2.0), 8.0, 0.05, False) is None


def test_ceiling_holds_turns_to_what_1500_can_carry_at_each_speed():
  from openpilot.starpilot.longitudinal.corolla_turn_speed import HOLD_LATERAL_ACCEL, HOLD_SPEEDS
  for curvature in (0.04, 0.06, 0.1):
    speed = holdable_speed(curvature, MAX_LATERAL_ACCEL)
    assert speed * speed * curvature == pytest.approx(min(MAX_LATERAL_ACCEL, float(np.interp(speed, HOLD_SPEEDS, HOLD_LATERAL_ACCEL))), rel=1e-3)
    assert speed < math.sqrt(MAX_LATERAL_ACCEL / curvature)


def test_ceiling_lets_go_at_the_apex_and_stays_off_through_the_exit():
  policy = CorollaTurnSpeed()
  assert policy.update(model(0.07, start=2.0), 8.0, 0.05, True) is not None
  assert policy.update(model(0.07, start=0.5), 5.0, 0.05, True) is not None
  assert policy.update(model(0.07), 4.5, 0.05, True) is None
  assert policy.released
  for curvature in (0.07, 0.05, 0.035):
    assert policy.update(model(curvature, start=1.0), 5.0, 0.05, True) is None
  for _ in range(int(HOLD_SECONDS / 0.05) + 2):
    assert policy.update(model(0.0), 6.0, 0.05, True) is None
  assert not policy.released
  assert policy.update(model(0.07, start=2.0), 8.0, 0.05, True) is not None


def test_long_bend_is_held_to_what_the_steering_can_carry_and_lets_go_when_it_opens():
  from openpilot.starpilot.longitudinal.corolla_turn_speed import SUSTAINED_LATERAL_ACCEL
  policy = CorollaTurnSpeed()
  ramp = policy.update(model(0.014, speed=13.0), 13.0, 0.05, True)
  assert ramp == pytest.approx(holdable_speed(0.014, SUSTAINED_LATERAL_ACCEL))
  assert policy.update(model(0.014, speed=13.0, start=3.0), 13.0, 0.05, True) == ramp
  assert policy.update(model(0.010, speed=13.0), 13.0, 0.05, True) == pytest.approx(holdable_speed(0.010, SUSTAINED_LATERAL_ACCEL))
  assert policy.update(model(0.0, speed=13.0), 12.0, 0.05, True) is None
  for curvature, speed in ((0.006, 13.0), (0.014, 26.0)):
    assert CorollaTurnSpeed().update(model(curvature, speed=13.0), speed, 0.05, True) is None
  assert CorollaTurnSpeed().update(model(0.014, speed=13.0), 13.0, 0.05, False) is None
  tight = CorollaTurnSpeed()
  tight.update(model(0.07, start=2.0), 8.0, 0.05, True)
  assert tight.ceiling == pytest.approx(holdable_speed(0.07, MAX_LATERAL_ACCEL))
