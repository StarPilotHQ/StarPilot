import pytest

from opendbc.car.chrysler.interface import CarInterface
from opendbc.car.chrysler.values import CAR
from opendbc.car.structs import CarState
from opendbc.car.vehicle_model import VehicleModel
from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.starpilot.lateral.controller_selection import ControllerMode, default_selection, policy_for
from openpilot.starpilot.lateral.generic_torque_policy import GenericTorquePolicy
from openpilot.starpilot.lateral.torque_extension import selected_policy


@pytest.mark.parametrize('speed,demand,driver,blinker,safety_limited,curvature_limited,scale', (
  (22., .1, False, False, False, False, .4),
  (22., .525, False, False, False, False, .90625),
  (22., -.9, False, False, False, False, 1.),
  (7., .1, False, False, False, False, 1.),
  (22., .1, True, False, False, False, 1.),
  (22., .1, False, True, False, False, 1.),
  (22., .1, False, False, True, False, 1.),
  (22., .1, False, False, False, True, 1.),
))
def test_ram_1500_center_feedback(speed, demand, driver, blinker, safety_limited, curvature_limited, scale):
  cp = CarInterface.get_non_essential_params(CAR.RAM_1500_5TH_GEN).as_reader()
  ci = CarInterface(cp)
  baseline = LatControlTorque(cp, ci, .01, controller_mode=ControllerMode.STARPILOT)
  tuned = LatControlTorque(cp, ci, .01, controller_mode=ControllerMode.STARPILOT)
  baseline_policy, tuned_policy = selected_policy(baseline), selected_policy(tuned)
  assert isinstance(baseline_policy, GenericTorquePolicy)
  assert isinstance(tuned_policy, GenericTorquePolicy)
  baseline_policy.ram_1500 = False
  state = CarState(vEgo=speed, steeringPressed=driver, leftBlinker=blinker)
  vm = VehicleModel(cp)
  params = log.VehicleParameters.new_message()
  for _ in range(500):
    args = True, state, vm, params, safety_limited, demand / speed ** 2, curvature_limited, .2
    base_torque, _, ref = baseline.update(*args)
    tuned_torque, _, result = tuned.update(*args)
  assert result.p == pytest.approx(ref.p * scale)
  assert result.f == pytest.approx(demand + (ref.f - demand) * (.2 + .8 * scale))
  if scale == 1.:
    assert tuned_torque == base_torque
  else:
    assert tuned_torque * base_torque > 0
    assert abs(tuned_torque) < abs(base_torque)


def test_ram_1500_policy_scope():
  cp = CarInterface.get_non_essential_params(CAR.RAM_1500_5TH_GEN).as_reader()
  assert default_selection(cp).mode == ControllerMode.STARPILOT
  control = LatControlTorque(cp, CarInterface(cp), .01, controller_mode=ControllerMode.STANDARD)
  assert selected_policy(control) is None
  hd_cp = CarInterface.get_non_essential_params(CAR.RAM_HD_5TH_GEN).as_reader()
  assert policy_for(hd_cp) == 'generic'


def test_ram_1500_restores_feedback_on_large_tracking_error():
  cp = CarInterface.get_non_essential_params(CAR.RAM_1500_5TH_GEN).as_reader()
  control = LatControlTorque(cp, CarInterface(cp), .01, controller_mode=ControllerMode.STARPILOT)
  policy = selected_policy(control)
  state = CarState(vEgo=22.)
  vm = VehicleModel(cp)
  params = log.VehicleParameters.new_message()
  for _ in range(50):
    control.update(True, state, vm, params, False, .1 / state.vEgo ** 2, False, .2)
  assert policy.feedback_scale == pytest.approx(.4)
  state.steeringAngleDeg = 15.
  control.update(True, state, vm, params, False, .1 / state.vEgo ** 2, False, .2)
  assert policy.feedback_scale == 1.


@pytest.mark.parametrize('direction', (-1., 1.))
def test_ram_1500_unwinds_residual_torque_at_low_speed_reversal(direction):
  cp = CarInterface.get_non_essential_params(CAR.RAM_1500_5TH_GEN).as_reader()
  control = LatControlTorque(cp, CarInterface(cp), .01, controller_mode=ControllerMode.STARPILOT)
  policy = selected_policy(control)
  state = CarState(vEgo=10.)
  vm = VehicleModel(cp)
  params = log.VehicleParameters.new_message()
  curvature = direction * .20 / state.vEgo**2
  control.update(True, state, vm, params, False, curvature, False, .45)
  assert policy.output_context(-.12 * direction, .20 * direction, .15 * direction, -.08 * direction, 10.) == pytest.approx(-.06 * direction)
  assert policy.output_context(-.04 * direction, .20 * direction, .15 * direction, -.08 * direction, 10.) == 0.
  assert policy.output_context(.12 * direction, .20 * direction, .15 * direction, -.08 * direction, 10.) == .12 * direction
  assert policy.output_context(-.12 * direction, .20 * direction, -.15 * direction, -.08 * direction, 10.) == -.12 * direction
  assert policy.output_context(-.12 * direction, .20 * direction, .15 * direction, -.08 * direction, 22.) == -.12 * direction
  control.update(True, state, vm, params, True, curvature, False, .45)
  assert policy.output_context(-.12 * direction, .20 * direction, .15 * direction, -.08 * direction, 10.) == -.12 * direction
