"""Pre-AP steering comfort limit (BogPilot's current tesla_ap1 rate table): the wheel winds up by at most 3.0 deg per
50 Hz frame at 5 m/s, 1.9 at 10, 0.9 at 15 and 0.6 from 20 m/s, unwinds by at most 0.8 from 15 m/s, and the limit is only
ever tighter than the panda-mirror table."""
import random

import pytest

from opendbc.car.tesla.preap.stock import apply_comfort_limit, apply_rate_table


@pytest.mark.parametrize('speed,up,down', [(15., .9, .8), (20., .6, .8), (25., .6, .8), (35., .6, .8), (5., 3., 7.), (10., 1.9, 3.9)])
def test_wind_up_and_unwind_steps(speed, up, down):
  for previous in (5., -5.):
    sign = 1. if previous > 0 else -1.
    assert apply_comfort_limit(previous + sign * 10., previous, speed) == pytest.approx(previous + sign * up)
    assert apply_comfort_limit(previous - sign * 10., previous, speed) == pytest.approx(previous - sign * down)
  # Leaving exactly center is a wind-up in either direction, as in BogPilot's apply_std_steer_angle_limits.
  assert apply_comfort_limit(10., 0., speed) == pytest.approx(up)
  assert apply_comfort_limit(-10., 0., speed) == pytest.approx(-up)
  # Crossing center from one side is unwinding.
  assert apply_comfort_limit(-10., 0.2, speed) == pytest.approx(0.2 - down)


def test_small_requests_pass_unchanged():
  for speed in (0., 8., 20., 33.):
    assert apply_comfort_limit(2.05, 2., speed) == pytest.approx(2.05)
    assert apply_comfort_limit(-2.05, -2., speed) == pytest.approx(-2.05)


def test_never_looser_than_the_panda_mirror_table():
  rng = random.Random(7)
  for _ in range(20000):
    speed, previous = rng.uniform(0., 40.), rng.uniform(-90., 90.)
    angle = previous + rng.uniform(-15., 15.)
    table = apply_rate_table(angle, previous, speed)
    both = apply_comfort_limit(table, previous, speed)
    assert abs(both - previous) <= abs(table - previous) + 1e-9
    assert (both - previous) * (table - previous) >= 0.


def test_matches_bogpilot_limiter():
  # BogPilot tesla_ap1 actuator_plan.apply_std_steer_angle_limits with its CarControllerParams (bogpilot-tesla 51794aca),
  # restated without its panda and lateral-jerk caps, which this port applies separately.
  import numpy as np

  def bog(angle, last, v):
    up = last * angle >= 0. and abs(angle) > abs(last)
    rate = np.interp(v, [0., 5., 10., 15., 20.], [10., 3., 1.9, .9, .6]) if up else np.interp(v, [0., 5., 15.], [10., 7., .8])
    return float(np.clip(angle, last - rate, last + rate))
  rng = random.Random(11)
  for _ in range(20000):
    speed, previous = rng.uniform(0., 40.), rng.choice([0., rng.uniform(-90., 90.)])
    angle = previous + rng.uniform(-15., 15.)
    assert apply_comfort_limit(angle, previous, speed) == pytest.approx(bog(angle, previous, speed))


@pytest.mark.parametrize('start', [0., 3.])
def test_the_controller_applies_it_while_steering(start):
  """PreAPStockCarController.update at 20 m/s: a 10 deg step request becomes 0.6 deg turn-in steps (the lateral-jerk
  limit at 20 m/s is just under 0.6, so the vehicle model is what binds)."""
  from types import SimpleNamespace
  from opendbc.car import gen_empty_fingerprint, structs
  from opendbc.car.tesla.interface import CarInterface
  from opendbc.car.tesla.preap.stock import PreAPStockCarController
  from opendbc.car.tesla.values import CAR, DBC

  cp = CarInterface.get_params(CAR.TESLA_MODEL_S_PREAP, gen_empty_fingerprint(), [], False, False, False)
  cp.fingerprintSource = structs.CarParams.FingerprintSource.can
  ctrl = PreAPStockCarController(DBC[cp.carFingerprint], cp)
  assert ctrl.admitted
  ctrl.stock_cc.update = lambda *a, **k: []
  cs = SimpleNamespace(out=SimpleNamespace(steeringAngleDeg=start, vEgoRaw=20.), hands_on_level=0,
                       preap_lateral_authorized=True, cruiseEnabled=False)
  cc = structs.CarControl.new_message()
  cc.latActive = False
  cc.actuators.steeringAngleDeg = start
  for _ in range(4):                               # inactive: the command follows the measured angle
    ctrl.update(cc.as_reader(), cs, 0)
  assert ctrl.apply_angle_last == pytest.approx(start)
  cc.latActive = True
  cc.actuators.steeringAngleDeg = start + 10.
  angles = []
  for _ in range(40):                              # 50 Hz command frames on every second call
    ctrl.update(cc.as_reader(), cs, 0)
    angles.append(ctrl.apply_angle_last)
  steps = [b - a for a, b in zip([start] + angles[:-1], angles, strict=True)]
  from opendbc.car.lateral import get_max_angle_delta_vm
  from opendbc.car.tesla.values import CarControllerParams
  step = min(.6, get_max_angle_delta_vm(20., ctrl.VM, CarControllerParams))
  assert .5 < step <= .6
  assert max(steps) == pytest.approx(step) and min(steps) >= 0.
  assert angles[-1] == pytest.approx(start + 10.)


def test_engaging_outside_the_envelope_returns_at_the_table_rate():
  """Engaging at 30 m/s with the driver holding 40 deg: the command must get back inside the lateral-accel envelope
  (where the panda accepts it) as fast as without the comfort limit, not at 0.8 deg per frame."""
  from types import SimpleNamespace
  from opendbc.car import gen_empty_fingerprint, structs
  from opendbc.car.lateral import get_max_angle_vm
  from opendbc.car.tesla.interface import CarInterface
  from opendbc.car.tesla.preap.stock import PreAPStockCarController
  from opendbc.car.tesla.values import CAR, DBC, CarControllerParams

  cp = CarInterface.get_params(CAR.TESLA_MODEL_S_PREAP, gen_empty_fingerprint(), [], False, False, False)
  cp.fingerprintSource = structs.CarParams.FingerprintSource.can
  ctrl = PreAPStockCarController(DBC[cp.carFingerprint], cp)
  ctrl.stock_cc.update = lambda *a, **k: []
  cs = SimpleNamespace(out=SimpleNamespace(steeringAngleDeg=40., vEgoRaw=30.), hands_on_level=0,
                       preap_lateral_authorized=True, cruiseEnabled=False)
  envelope = get_max_angle_vm(30., ctrl.VM, CarControllerParams)
  assert envelope < 30.
  cc = structs.CarControl.new_message()
  cc.actuators.steeringAngleDeg = 40.
  for _ in range(4):
    ctrl.update(cc.as_reader(), cs, 0)
  cc.latActive = True
  cc.actuators.steeringAngleDeg = 0.
  angles = []
  for _ in range(80):
    ctrl.update(cc.as_reader(), cs, 0)
    angles.append(ctrl.apply_angle_last)
  outside = [a for a in angles[::2] if abs(a) > envelope + 1e-6]
  assert len(outside) <= -(-(40. - envelope) // 4.5)    # 4.5 deg per frame, the table's unwind rate from 17 m/s
  inside = [a for a in angles[::2] if abs(a) <= envelope + 1e-6]
  assert all(b - a >= -.8 - 1e-6 for a, b in zip(inside, inside[1:], strict=False))
