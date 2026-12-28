from contextlib import ExitStack
from unittest.mock import patch

import pytest

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR
from opendbc.car.lateral import get_friction
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.starpilot.lateral.controller_selection import ControllerMode
from openpilot.starpilot.lateral.generic_torque_policy import GenericTorquePolicy
from openpilot.starpilot.lateral.torque_extension import selected_policy


PROFILES = ((CAR.KIA_NIRO_EV_2ND_GEN, False), (CAR.KIA_NIRO_EV_2ND_GEN, True),
            (CAR.HYUNDAI_KONA_EV_2ND_GEN, False), (CAR.HYUNDAI_KONA_EV_2ND_GEN, True),
            (CAR.GENESIS_GV60_EV_1ST_GEN, False))


def factory(car, alpha, stack):
  fp = gen_empty_fingerprint()
  bus = 0
  if car == CAR.HYUNDAI_KONA_EV_2ND_GEN:
    fp[2].update({0x50: 16, 0x2A4: 24})
    bus = 1
  fp[bus].update({0x1CF: 8, 0x35: 32, 0x175: 24, 0xA0: 24, 0xEA: 24, 0x1BA: 24})
  fp[2][0x1A0] = 32
  cp = CarInterface.get_params(car, fp, [], alpha, False, False)
  if alpha and not cp.openpilotLongitudinalControl:
    from opendbc.car.hyundai.tests import test_torque_ev_startup as startup_fixture
    startup, _ = startup_fixture.owner(cp)
    stack.callback(startup.close)
    with patch('opendbc.car.hyundai.torque_ev_startup.time.sleep'):
      cp = startup.prepare(admission=lambda: True)
  assert cp.openpilotLongitudinalControl == alpha
  return cp.as_reader()


@pytest.mark.parametrize('car,alpha', PROFILES)
@pytest.mark.parametrize('speed', (0.0, 2.0, 10.0, 20.0, 35.0))
def test_generic_canfd_matches_stable_hkg_friction(car, alpha, speed):
  with ExitStack() as stack:
    cp = factory(car, alpha, stack)
    control = LatControlTorque(cp, CarInterface(cp), .01, controller_mode=ControllerMode.STARPILOT)
    policy = selected_policy(control)
    assert isinstance(policy, GenericTorquePolicy)
    state = structs.CarState()
    state.vEgo = speed
    for setpoint in (-1.0, 1.0):
      threshold, scale = policy.friction_context(setpoint, .2, .1, speed)
      assert threshold == pytest.approx(.39)
      assert scale == 1.0
      for deadzone in (0.0, .01):
        for error in (-.5, -.08, -.01, 0.0, .01, .08, .5):
          actual = scale * control.friction(error, deadzone, threshold, state, setpoint)
          assert actual == pytest.approx(get_friction(error, deadzone, .39, control.torque_params))


@pytest.mark.parametrize('alpha', (False, True))
def test_explicit_standard_controller_is_unchanged(alpha):
  with ExitStack() as stack:
    cp = factory(CAR.KIA_NIRO_EV_2ND_GEN, alpha, stack)
    control = LatControlTorque(cp, CarInterface(cp), .01, controller_mode=ControllerMode.STANDARD)
    assert selected_policy(control) is None
    state = structs.CarState()
    state.vEgo = 10.0
    assert control.friction(.08, 0.0, .30, state, 1.0) == pytest.approx(
      get_friction(.08, 0.0, .30, control.torque_params))


@pytest.mark.parametrize('family', ('classic_hyundai', 'toyota'))
def test_generic_other_family_keeps_standard_base(family):
  if family == 'classic_hyundai':
    cp = CarInterface.get_params(CAR.HYUNDAI_SONATA, gen_empty_fingerprint(), [], False, False, False).as_reader()
    interface = CarInterface(cp)
  else:
    from opendbc.car.toyota.interface import CarInterface as ToyotaInterface
    from opendbc.car.toyota.values import CAR as TOYOTA
    cp = ToyotaInterface.get_params(TOYOTA.TOYOTA_COROLLA_TSS2, gen_empty_fingerprint(), [], False, False, False).as_reader()
    interface = ToyotaInterface(cp)
  parent = LatControlTorque(cp, interface, .01, controller_mode=ControllerMode.STANDARD)
  policy = GenericTorquePolicy(parent, cp)
  assert policy.friction(1.0, .2, 10.0) == (.30, 1.0)


@pytest.mark.parametrize('car', (CAR.HYUNDAI_IONIQ_5, CAR.KIA_EV6))
def test_existing_vehicle_policy_is_not_replaced(car):
  fp = gen_empty_fingerprint()
  fp[0][0x1CF] = 8
  cp = CarInterface.get_params(car, fp, [], False, False, False).as_reader()
  control = LatControlTorque(cp, CarInterface(cp), .01, controller_mode=ControllerMode.STARPILOT)
  assert selected_policy(control) is not None
  assert not isinstance(selected_policy(control), GenericTorquePolicy)



@pytest.mark.parametrize('alpha', (False, True))
def test_sportage_hda1_reduces_shallow_steering_corrections(alpha):
  with ExitStack() as stack:
    cp = factory(CAR.KIA_SPORTAGE_5TH_GEN, alpha, stack)
    ci = CarInterface(cp)
    control = LatControlTorque(cp, ci, .01, controller_mode=ControllerMode.STARPILOT)
    policy = selected_policy(control)
    assert isinstance(policy, GenericTorquePolicy)
    for speed, friction, feedback in ((5., .55, .55), (17., 1., 1.), (29., .80, .75)):
      assert policy.friction_context(.1, .1, 0., speed)[1] == pytest.approx(friction)
      assert policy.pid_error_context(.4, .1, speed) == pytest.approx(.4 * feedback)
      assert policy.friction_context(.65, .1, 0., speed)[1] == 1.0
      assert policy.friction_context(.1, 1., 0., speed)[1] == 1.0
    policy.sportage_demand = .65
    assert policy.friction_context(.1, 0., 0., 5.)[1] == 1.0
    policy.sportage_demand = 0.
    policy.sportage_driver_steering = True
    assert policy.friction_context(.1, 0., 0., 5.)[1] == 1.0
    assert policy.pid_error_context(-.4, .1, 5.) == -.4
    standard = LatControlTorque(cp, ci, .01, controller_mode=ControllerMode.STANDARD)
    assert selected_policy(standard) is None


@pytest.mark.parametrize('alpha', (False, True))
@pytest.mark.parametrize('direction', (-1., 1.))
def test_sportage_hda1_releases_torque_when_steering_past_curve_demand(alpha, direction):
  with ExitStack() as stack:
    cp = factory(CAR.KIA_SPORTAGE_5TH_GEN, alpha, stack)
    control = LatControlTorque(cp, CarInterface(cp), .01, controller_mode=ControllerMode.STARPILOT)
    policy = selected_policy(control)
    value, setpoint = .4 * direction, 1.5 * direction
    policy.sportage_demand = 1.4 * direction
    assert policy.output_context(value, setpoint, -.8 * direction, 2.0 * direction, 10.) == pytest.approx(.5 * value)
    assert policy.output_context(value, setpoint, 0., 2.0 * direction, 10.) == pytest.approx(.75 * value)
    assert policy.output_context(value, setpoint, .5 * direction, 2.0 * direction, 10.) == value
    assert policy.output_context(value, setpoint, -.8 * direction, 1.4 * direction, 10.) == value
    assert policy.output_context(-value, setpoint, -.8 * direction, 2.0 * direction, 10.) == -value
    assert policy.output_context(value, setpoint, -.8 * direction, 2.0 * direction, 25.) == value
    policy.sportage_demand = 2.1 * direction
    assert policy.output_context(value, setpoint, -.8 * direction, 2.0 * direction, 10.) == value
    policy.sportage_demand = -1.4 * direction
    assert policy.output_context(value, setpoint, -.8 * direction, 2.0 * direction, 10.) == value
    policy.sportage_demand = 1.4 * direction
    policy.sportage_driver_steering = True
    assert policy.output_context(value, setpoint, -.8 * direction, 2.0 * direction, 10.) == value


@pytest.mark.parametrize('alpha', (False, True))
@pytest.mark.parametrize('direction', (-1., 1.))
def test_sportage_hda1_reduces_sustained_steady_curve_oversteer(alpha, direction):
  with ExitStack() as stack:
    cp = factory(CAR.KIA_SPORTAGE_5TH_GEN, alpha, stack)
    control = LatControlTorque(cp, CarInterface(cp), .01, controller_mode=ControllerMode.STARPILOT)
    policy = selected_policy(control)
    policy.sportage_demand = .9 * direction
    value, setpoint, actual, jerk = .4 * direction, .9 * direction, 1.12 * direction, .20 * direction
    baseline = policy.output_context(value, setpoint, jerk, actual, 13.)
    for _ in range(18):
      assert policy.output_context(value, setpoint, jerk, actual, 13.) == baseline
    for _ in range(22):
      result = policy.output_context(value, setpoint, jerk, actual, 13.)
    assert result == pytest.approx(.5 * value)
    assert policy.output_context(value, setpoint, jerk, .85 * direction, 13.) == value
    assert policy.output_context(value, setpoint, jerk, actual, 13.) == baseline


@pytest.mark.parametrize('alpha', (False, True))
def test_sportage_hda1_smooths_shallow_highway_feedforward_only(alpha):
  with ExitStack() as stack:
    cp = factory(CAR.KIA_SPORTAGE_5TH_GEN, alpha, stack)
    control = LatControlTorque(cp, CarInterface(cp), .01, controller_mode=ControllerMode.STARPILOT)
    policy = selected_policy(control)
    state = structs.CarState(vEgo=34.)
    with patch('openpilot.starpilot.lateral.hkg_torque_policy.HKGShapedTorquePolicy.update'):
      policy.update(True, state, None, None, False, .0001, False, .1)
      assert policy.feedforward_context(.1, .1, 0., 0., 34.) == .1
      assert .1 < policy.feedforward_context(.3, .1, 0., 0., 34.) < .3
      assert policy.feedforward_context(.5, .8, 0., 0., 34.) == .5
      state.rightBlinker = True
      policy.update(True, state, None, None, False, .0001, False, .1)
      assert policy.feedforward_context(.3, .1, 0., 0., 34.) == .3
      state.rightBlinker = False
      state.vEgo = 15.
      policy.update(True, state, None, None, False, .0001, False, .1)
      assert policy.feedforward_context(.3, .1, 0., 0., 15.) == .3


@pytest.mark.parametrize('direction', (-1., 1.))
@pytest.mark.parametrize('motion', (-1., 1.))
def test_santa_fe_hybrid_curve_friction_preview(direction, motion):
  cp = CarInterface.get_params(CAR.HYUNDAI_SANTA_FE_HEV_2022, gen_empty_fingerprint(), [], False, False, False).as_reader()
  policy = selected_policy(LatControlTorque(cp, CarInterface(cp), .01, controller_mode=ControllerMode.STARPILOT))
  target, jerk = direction * .50, direction * motion * .4
  assert policy.jerk_deadzone(target, jerk, target, 25.) == 0.
  policy.santa_fe_demand = .50
  assert policy.jerk_deadzone(target, jerk, target + .1 * jerk, 25.) == pytest.approx(.12)
  assert policy.jerk_deadzone(target, jerk, target - .4 * jerk, 25.) == 0.
  assert policy.jerk_deadzone(target, jerk, target, 12.) == 0.
  assert policy.jerk_deadzone(.1, jerk, .1, 25.) == 0.
  assert policy.jerk_deadzone(1.3, jerk, 1.3, 25.) == 0.


@pytest.mark.parametrize('direction', (-1., 1.))
def test_santa_fe_hybrid_sustained_error(direction):
  cp = CarInterface.get_params(CAR.HYUNDAI_SANTA_FE_HEV_2022, gen_empty_fingerprint(), [], False, False, False).as_reader()
  policy = selected_policy(LatControlTorque(cp, CarInterface(cp), .01, controller_mode=ControllerMode.STARPILOT))
  target = direction * .30
  assert policy.feedforward_context(target, target, 0., 0., 27.) == target
  policy.santa_fe_demand = .30
  for speed, jerk in ((16., 0.), (27., .35), (27., -.35)):
    for _ in range(100):
      assert policy.feedforward_context(target, target, jerk, 0., speed) == target
  for _ in range(100):
    assert policy.feedforward_context(target, target, 0., target - direction * .03, 27.) == target
  for _ in range(100):
    result = policy.feedforward_context(target, target, 0., 0., 27.)
  assert result == pytest.approx(target + direction * .01)
  assert policy.feedforward_context(target, target, 0., target * 2, 27.) == target
  assert policy.feedforward_context(target, target, 0., 0., 27.) == target
  # A sustained modest miss should get a correction before reaching the cap.
  for _ in range(25):
    result = policy.feedforward_context(target, target, 0., target - direction * .065, 27.)
  assert .001 < (result - target) * direction < .010
  policy.santa_fe_demand = .95
  for _ in range(100):
    assert policy.feedforward_context(target, target, 0., 0., 27.) == target
