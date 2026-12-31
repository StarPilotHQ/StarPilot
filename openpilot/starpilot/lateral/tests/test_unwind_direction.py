"""Exercise magnitude-based unwind through each production torque policy."""
from collections import deque
from unittest.mock import patch

import pytest

from opendbc.car import structs
from opendbc.car.car_helpers import interfaces
from opendbc.car.gm.tests.test_ordinary_camera import params as camera_params
from opendbc.car.gm.values import CAR as GM
from opendbc.car.hyundai.values import CAR as HYUNDAI
from opendbc.car.toyota.values import CAR as TOYOTA
from opendbc.car.vehicle_model import VehicleModel
from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.starpilot.lateral.controller_selection import ControllerMode
from openpilot.starpilot.lateral.torque_extension import selected_policy


@pytest.mark.parametrize('vehicle', [GM.CHEVROLET_BOLT_ACC_2022_2023, GM.CHEVROLET_SILVERADO,
                                     HYUNDAI.KIA_EV6, HYUNDAI.HYUNDAI_PALISADE_2023,
                                     HYUNDAI.GENESIS_G70_2020, HYUNDAI.GENESIS_GV70_ELECTRIFIED_1ST_GEN,
                                     TOYOTA.TOYOTA_COROLLA_TSS2, HYUNDAI.HYUNDAI_IONIQ_6])
@pytest.mark.parametrize('previous,current,expected', [(.25, .1, True), (-.25, -.1, True),
                                                     (.1, .25, False), (-.1, -.25, False),
                                                     (.1, -.1, False), (-.1, .1, False),
                                                     (.1, 0., True), (-.1, 0., True), (0., 0., False)])
def test_actual_pid_unwind_is_mirrored_and_handles_zero_crossing(vehicle, previous, current, expected):
  cp = camera_params(vehicle) if vehicle == GM.CHEVROLET_SILVERADO else interfaces[vehicle].get_non_essential_params(vehicle)
  controller = LatControlTorque(cp.as_reader(), interfaces[vehicle](cp), .01, controller_mode=ControllerMode.STARPILOT)
  owner = selected_policy(controller)
  assert owner is not None
  cs = structs.CarState.new_message(vEgo=25., steeringAngleDeg=0., steeringPressed=False, gearShifter='drive')
  params = log.VehicleParameters.new_message(angleOffsetDeg=0., roll=0.)
  curvature = current / cs.vEgo ** 2
  if hasattr(owner, "previous_setpoint"):
    owner.curvature_buffer = deque([curvature] * owner.buffer_len, maxlen=owner.buffer_len)
    owner.previous_setpoint = previous
  else:
    owner.curvature_request_buffer = deque([curvature] * owner.request_buffer_len, maxlen=owner.request_buffer_len)
    owner.prev_desired_lateral_accel = previous
  with patch.object(controller.pid, 'update', wraps=controller.pid.update) as pid:
    _, _, state = controller.update(True, cs, VehicleModel(cp), params, False, curvature, False, .2)
  assert state.active
  actual = owner.previous_setpoint if hasattr(owner, "previous_setpoint") else owner.prev_desired_lateral_accel
  assert actual == pytest.approx(current)
  assert bool(pid.call_args.kwargs['freeze_integrator']) is expected


@pytest.mark.parametrize('vehicle', [GM.CHEVROLET_BOLT_ACC_2022_2023, GM.CHEVROLET_SILVERADO,
                                     HYUNDAI.KIA_EV6, HYUNDAI.HYUNDAI_PALISADE_2023,
                                     HYUNDAI.GENESIS_G70_2020, HYUNDAI.GENESIS_GV70_ELECTRIFIED_1ST_GEN,
                                     TOYOTA.TOYOTA_COROLLA_TSS2, HYUNDAI.HYUNDAI_IONIQ_6])
@pytest.mark.parametrize('direction', (-1., 1.))
def test_highway_curve_prediction(vehicle, direction):
  cp = camera_params(vehicle) if vehicle == GM.CHEVROLET_SILVERADO else interfaces[vehicle].get_non_essential_params(vehicle)
  controller = LatControlTorque(cp.as_reader(), interfaces[vehicle](cp), .01, controller_mode=ControllerMode.STARPILOT)
  cs = structs.CarState.new_message(vEgo=28., gearShifter='drive')
  params = log.VehicleParameters.new_message()
  vm = VehicleModel(cp)
  for _ in range(30):
    controller.update(True, cs, vm, params, False, direction * .5 / cs.vEgo**2, False, .2)
  for field in (None, 'steeringPressed', 'leftBlinker', 'rightBlinker'):
    if field:
      setattr(cs, field, True)
    _, _, state = controller.update(True, cs, vm, params, False, direction * .7 / cs.vEgo**2, False, .2)
    assert direction * state.desiredLateralJerk > 0
    prediction = state.desiredLateralJerk * (.2 if field else .1)
    assert state.desiredLateralAccel == pytest.approx(direction * .5 + prediction)
    if field:
      setattr(cs, field, False)


@pytest.mark.parametrize('speed,expected,future,weight', [(23., .5, .6, 0.), (24.5, .5, .6, .5),
                                                           (28., .18, .6, 0.), (28., .6, .26, .5),
                                                           (28., .5, -.6, 0.), (28., 1.05, 1.1, .5),
                                                           (28., 1.25, 1.3, 0.)])
def test_highway_curve_prediction_boundaries(speed, expected, future, weight):
  from openpilot.starpilot.lateral.torque_shaping import predicted_setpoint

  cs = structs.CarState.new_message(vEgo=speed)
  assert predicted_setpoint(cs, expected, future, -.5, .2) == pytest.approx(expected - .1 * (1. - .5 * weight))


@pytest.mark.parametrize('direction', (-1., 1.))
@pytest.mark.parametrize('speed,peak', [(12., .18), (14., .15), (16., .12), (30., .12)])
def test_prediction_does_not_extend_small_peaks(direction, speed, peak):
  from openpilot.starpilot.lateral.torque_shaping import predicted_setpoint

  cs = structs.CarState.new_message(vEgo=speed)
  for start, end in ((.12, .08), (.08, .12), (.12, -.08)):
    assert predicted_setpoint(cs, direction * start, direction * end, direction * (.18 - start) / .2, .2) == pytest.approx(direction * peak)
  assert predicted_setpoint(cs, direction * .08, direction * .16, direction * .2, .2) == pytest.approx(direction * .12)
  for field in ('leftBlinker', 'rightBlinker', 'steeringPressed'):
    setattr(cs, field, True)
    assert predicted_setpoint(cs, direction * .12, direction * .08, direction * .3, .2) == pytest.approx(direction * .18)
    setattr(cs, field, False)
