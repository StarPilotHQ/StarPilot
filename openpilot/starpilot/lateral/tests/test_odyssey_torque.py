import pytest

from opendbc.car import structs
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.tests.test_modified_eps import eps, params
from opendbc.car.honda.values import CAR
from opendbc.car.vehicle_model import VehicleModel
from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.starpilot.lateral.controller_selection import ControllerMode
from openpilot.starpilot.lateral.torque_extension import selected_policy


def controller(version, mode=ControllerMode.STARPILOT):
  cp = params(CAR.HONDA_ODYSSEY, [eps(version)])
  CarInterface.configure_torque_tune(CAR.HONDA_ODYSSEY, cp.lateralTuning)
  cp = cp.as_reader()
  return LatControlTorque(cp, CarInterface(cp), .01, controller_mode=mode), VehicleModel(cp)


MODIFIED = b'39990-THR,A020\x00\x00'


@pytest.mark.parametrize('version', (b'39990-THR-A020\x00\x00', b'39990-THR-A030\x00\x00'))
def test_stock_odyssey_unchanged(version):
  control, _ = controller(version)
  assert not selected_policy(control).odyssey_modified


def test_standard_controller_unchanged():
  control, _ = controller(MODIFIED, ControllerMode.STANDARD)
  assert selected_policy(control) is None


@pytest.mark.parametrize('direction', (-1., 1.))
def test_modified_odyssey_unwind_and_tracking(direction):
  control, _ = controller(MODIFIED)
  policy = selected_policy(control)
  assert policy.odyssey_modified
  policy.odyssey_demand = .1
  value = .2 * direction
  for speed, target, actual, scale in (
    (12., .1, .1, .5), (12., .1, .3, .5), (12., .1, -.2, 1.), (12., .1, .7, 1.),
    (12., 1., 1., 1.), (3.5, .1, .1, 1.), (5., .1, .1, .75), (6., .1, .1, .6875), (19., .1, .1, 1.), (17.5, .1, .1, .75),
  ):
    assert policy.output_context(value, target * direction, 0., actual * direction, speed) == pytest.approx(value * scale)


def test_modified_odyssey_controller_scope_and_release():
  control, vm = controller(MODIFIED)
  state = structs.CarState(vEgo=12.)
  lp = log.VehicleParameters.new_message()

  def tick(active=True, limited=False, demand=.025):
    return control.update(active, state, vm, lp, False, demand / 144., limited, .1)[0]

  policy = selected_policy(control)
  for _ in range(60):
    tick()
  assert policy.odyssey_demand == pytest.approx(.025)
  assert tick() == pytest.approx(-.5 * control.pid.control / control.torque_params.latAccelFactor)
  state.steeringPressed = True
  tick()
  assert policy.odyssey_demand is None
  state.steeringPressed = False
  tick()
  assert policy.odyssey_demand is None
  state.leftBlinker = True
  tick()
  assert policy.odyssey_demand is None
  state.leftBlinker = False
  tick(limited=True)
  assert policy.odyssey_demand is None
  assert tick(demand=1.2) == pytest.approx(-control.pid.control / control.torque_params.latAccelFactor)
  assert tick(active=False) == 0.
  assert policy.odyssey_demand is None


@pytest.mark.parametrize('speed', (2.7, 20., 23.))
@pytest.mark.parametrize('direction', (-1., 1.))
def test_modified_odyssey_rapid_corrections(speed, direction):
  control, vm = controller(MODIFIED)
  state = structs.CarState(vEgo=speed)
  lp = log.VehicleParameters.new_message()
  policy = selected_policy(control)

  def tick(active=True, limited=False):
    control.update(active, state, vm, lp, False, 0., limited, .1)

  tick()
  value = direction * .16
  for _ in range(10):
    for request in (value, -value):
      output = policy.output_context(request, 0., 0., 0., speed)
      assert 0. < output / request < 1.
      assert abs(output - request) <= .12
  assert policy.output_context(0., 0., 0., 0., speed) == 0.
  assert policy.output_context(value, 0., 1., 0., speed) == value
  assert policy.output_context(-value, 1.5, 0., 1.5, speed) == -value
  assert policy.output_context(value, .4 * direction, 0., 0., speed) == value
  for _ in range(100):
    output = policy.output_context(value, 0., 0., 0., speed)
  assert output == value
  assert policy.output_context(value / 2., 0., 0., 0., speed) == value / 2.
  for field in ('brakePressed', 'steeringPressed', 'rightBlinker'):
    setattr(state, field, True)
    tick()
    assert policy.odyssey_previous is None
    setattr(state, field, False)
    tick()
    tick()
    assert policy.odyssey_activity.x == 0.
  tick(limited=True)
  assert policy.odyssey_previous is None
  tick()
  tick(active=False)
  assert policy.odyssey_previous is None


@pytest.mark.parametrize('direction', (-1., 1.))
def test_modified_odyssey_highway_damping(direction):
  control, vm = controller(MODIFIED)
  state = structs.CarState(vEgo=32.)
  control.update(True, state, vm, log.VehicleParameters.new_message(), False, 0., False, .1)
  policy = selected_policy(control)
  value = direction * .3

  def correct(speed, activity=2., target=0., jerk=0.):
    policy.odyssey_mean.x = 0.
    policy.odyssey_previous = value
    policy.odyssey_activity.x = activity
    return policy.output_context(value, target, jerk, target, speed)

  for speed, trim in ((24., .12), (25.5, .15), (27., .18), (32., .18), (36., .18), (37., .09), (38., 0.)):
    assert correct(speed) == pytest.approx(value - direction * trim)
  assert correct(32., activity=.9) == value
  assert correct(30., activity=1.4, target=1.2) == pytest.approx(value - direction * .18)
  assert correct(26., target=1.2) == pytest.approx(value - direction * .16)
  assert correct(24., target=1.2) == pytest.approx(value - direction * .12 * .25 / .55)
  assert correct(30., target=1.4) == pytest.approx(value - direction * .09)
  assert correct(32., target=1.5) == value
  assert correct(32., jerk=1.) == value
  assert policy.output_context(value, .4 * direction, 0., 0., 32.) == value
  assert policy.output_context(0., 0., 0., 0., 32.) == 0.
  state.steeringPressed = True
  control.update(True, state, vm, log.VehicleParameters.new_message(), False, 0., False, .1)
  assert policy.output_context(value, 0., 0., 0., 32.) == value
