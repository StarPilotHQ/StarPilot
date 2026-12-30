"""Accord 11G alpha long: StarPilot's final-stop output follows a clearly stronger planner target."""
import pytest

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR
from openpilot.selfdrive.controls.lib.longcontrol import LongControl, LongCtrlState

LIMITS = (-3.5, 2.0)


def accord_11g(alpha=True):
  fingerprint = gen_empty_fingerprint()
  fingerprint[0][0x1A3] = 8
  return CarInterface.get_params(CAR.HONDA_ACCORD_11G, fingerprint, [], alpha, False, False)


def state(v_ego, brake=False):
  return structs.CarState.new_message(vEgo=v_ego, aEgo=-0.5, brakePressed=brake)


def into_stop(control, v_ego):
  # pid at -0.5, then the planner says stop: StarPilot starts its own stop ramp from there
  control.update(True, state(v_ego), -0.5, False, LIMITS)
  control.last_output_accel = -0.5
  output = control.update(True, state(v_ego), -0.5, True, LIMITS)
  assert control.long_control_state == LongCtrlState.stopping
  return output


def test_the_accord_11g_long_profile_installs_the_stop_follow():
  assert LongControl(accord_11g()).extension.honda_canfd_stop is not None


def test_a_stronger_target_during_the_stop_is_followed():
  control = LongControl(accord_11g())
  output = into_stop(control, 8.0)
  outputs = [control.update(True, state(8.0), -2.5, True, LIMITS) for _ in range(60)]
  # 0.05 m/s^2 per 10 ms at 8 m/s (5 m/s^2/s), not StarPilot's own 0.3 m/s^2/s
  assert outputs[0] == pytest.approx(output - 0.003 - 0.06, abs=1e-3)
  assert outputs[30] < -1.9
  # it stops following within the margin of the target, and never brakes harder than the planner asks
  assert min(outputs) >= -2.5 and outputs[-1] <= -2.5 + 0.25 + 1e-6


def test_its_own_stop_ramp_stays_when_the_planner_asks_for_little_more():
  control = LongControl(accord_11g())
  output = into_stop(control, 8.0)
  outputs = [control.update(True, state(8.0), -0.6, True, LIMITS) for _ in range(50)]
  assert outputs[-1] == pytest.approx(output - 50 * 0.003, abs=1e-3)


@pytest.mark.parametrize("v_ego, brake", ((0.8, False), (8.0, True)))
def test_not_in_the_last_metre_or_with_the_driver_braking(v_ego, brake):
  control = LongControl(accord_11g())
  output = into_stop(control, v_ego)
  outputs = [control.update(True, state(v_ego, brake), -2.5, True, LIMITS) for _ in range(10)]
  if brake:  # the driver's brake ends the stop state: StarPilot's own handling, not this rule
    assert control.long_control_state != LongCtrlState.stopping or outputs[-1] >= output - 10 * 0.003 - 1e-3
  else:
    assert outputs[-1] == pytest.approx(output - 10 * 0.003, abs=1e-3)


def test_other_profiles_do_not_get_it():
  stock = LongControl(accord_11g(alpha=False))
  assert stock.extension is None or stock.extension.honda_canfd_stop is None
