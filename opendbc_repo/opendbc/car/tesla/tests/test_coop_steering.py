import math
from types import SimpleNamespace

import pytest

from opendbc.car import gen_empty_fingerprint
from opendbc.car.tesla.carcontroller import CarController, get_safety_CP
from opendbc.car.tesla.coop_steering import CooperativeSteeringController
from opendbc.car.tesla.interface import CarInterface
from opendbc.car.tesla.values import CAR, DBC, CarControllerParams, TeslaSafetyFlags
from opendbc.car.vehicle_model import VehicleModel


def make_car_state(torque=0.0, speed=15.0, angle=0.0):
  return SimpleNamespace(out=SimpleNamespace(
    steeringTorque=torque,
    steeringDisengage=False,
    steeringAngleDeg=angle,
    vEgo=speed,
    vEgoRaw=speed,
  ))


@pytest.fixture
def vehicle_model():
  return VehicleModel(get_safety_CP())


def test_disabled_preserves_angle_command(vehicle_model):
  controller = CooperativeSteeringController()
  angle, lat_active = controller.update(12.5, True, False, make_car_state(torque=2.0), vehicle_model)

  assert angle == 12.5
  assert lat_active


def test_light_driver_torque_adjusts_angle(vehicle_model):
  controller = CooperativeSteeringController()
  angle = 0.0

  for _ in range(10):
    angle, lat_active = controller.update(0.0, True, True, make_car_state(torque=1.5), vehicle_model)

  assert lat_active
  assert angle > 0.0
  assert angle <= CarControllerParams.ANGLE_LIMITS.STEER_ANGLE_MAX


def test_inactive_lateral_resets_override(vehicle_model):
  controller = CooperativeSteeringController()
  for _ in range(10):
    controller.update(0.0, True, True, make_car_state(torque=1.5), vehicle_model)

  angle, lat_active = controller.update(8.0, False, True, make_car_state(torque=1.5, angle=8.0), vehicle_model)
  assert angle == 8.0
  assert not lat_active

  angle, lat_active = controller.update(8.0, True, True, make_car_state(angle=8.0), vehicle_model)
  assert angle == 8.0
  assert lat_active


@pytest.mark.parametrize(("candidate", "enabled", "expected"), (
  (CAR.TESLA_MODEL_3, False, False),
  (CAR.TESLA_MODEL_3, True, True),
  (CAR.TESLA_MODEL_Y, False, False),
  (CAR.TESLA_MODEL_Y, True, True),
  (CAR.TESLA_MODEL_S_PREAP, True, False),
))
def test_safety_flag_is_modern_model_3_y_only(candidate, enabled, expected):
  params = CarInterface.get_params(candidate, gen_empty_fingerprint(), [], False, False, True)
  from openpilot.starpilot.car.tesla.coop_preferences import prepare
  prepare(params, enabled)

  has_flag = any(config.safetyParam & TeslaSafetyFlags.COOP_STEERING.value for config in params.safetyConfigs)
  assert has_flag is expected

  if candidate != CAR.TESLA_MODEL_S_PREAP:
    assert CarController(DBC[candidate], params).coop_enabled is expected


def assert_finite_nonnegative_limit_errors(controller):
  errors = (controller.resume_limit_error_deg, controller.cooperative_limit_error_deg)
  assert all(math.isfinite(error) and error >= 0.0 for error in errors)
  assert math.isfinite(controller.cooperative_offset_deg)


def test_zero_torque_has_zero_cooperative_diagnostics(vehicle_model):
  controller = CooperativeSteeringController()

  angle, lat_active = controller.update(0.0, True, True, make_car_state(), vehicle_model)

  assert angle == 0.0
  assert lat_active
  assert controller.resume_limit_error_deg == 0.0
  assert controller.cooperative_limit_error_deg == 0.0
  assert controller.cooperative_offset_deg == 0.0
  assert_finite_nonnegative_limit_errors(controller)


def test_steady_light_torque_reports_offset_without_real_limiting(vehicle_model):
  controller = CooperativeSteeringController()

  for _ in range(100):
    controller.update(0.0, True, True, make_car_state(torque=0.9), vehicle_model)

  assert controller.cooperative_offset_deg > 2.5
  assert controller.resume_limit_error_deg < 2.5
  assert controller.cooperative_limit_error_deg < 2.5
  assert_finite_nonnegative_limit_errors(controller)


def test_torque_reversal_updates_signed_offset_without_negative_errors(vehicle_model):
  controller = CooperativeSteeringController()
  for _ in range(100):
    controller.update(0.0, True, True, make_car_state(torque=0.9), vehicle_model)

  for _ in range(200):
    controller.update(0.0, True, True, make_car_state(torque=-0.9), vehicle_model)

  assert controller.cooperative_offset_deg < -2.5
  assert_finite_nonnegative_limit_errors(controller)


def test_release_reports_gradual_offset_unwind(vehicle_model):
  controller = CooperativeSteeringController()
  for _ in range(100):
    controller.update(0.0, True, True, make_car_state(torque=1.5), vehicle_model)

  offsets = []
  for _ in range(100):
    controller.update(0.0, True, True, make_car_state(), vehicle_model)
    offsets.append(controller.cooperative_offset_deg)

  assert offsets[0] > offsets[-1] >= 0.0
  assert all(next_offset <= offset for offset, next_offset in zip(offsets, offsets[1:], strict=False))
  assert offsets[-1] == pytest.approx(0.0, abs=1e-6)
  assert_finite_nonnegative_limit_errors(controller)


def test_resume_ramp_reports_resume_limiting(vehicle_model):
  controller = CooperativeSteeringController()
  controller.reset_resume_state(0.0)
  controller.reset_override_state(0.0)

  controller.update(20.0, True, True, make_car_state(), vehicle_model)

  assert controller.resume_limit_error_deg > 2.5
  assert controller.cooperative_limit_error_deg < 2.5
  assert controller.cooperative_offset_deg == 0.0


def test_final_limiter_reports_cooperative_target_clipping(vehicle_model):
  controller = CooperativeSteeringController()
  controller.reset_resume_state(20.0)
  controller.reset_override_state(0.0)

  controller.update(20.0, True, True, make_car_state(), vehicle_model)

  assert controller.resume_limit_error_deg == 0.0
  assert controller.cooperative_limit_error_deg > 2.5
  assert controller.cooperative_offset_deg == 0.0


def test_final_limiter_remains_visible_with_light_torque(vehicle_model):
  controller = CooperativeSteeringController()
  controller.reset_resume_state(20.0)
  controller.reset_override_state(0.0)

  controller.update(20.0, True, True, make_car_state(torque=-0.9), vehicle_model)

  assert abs(controller.cooperative_offset_deg) > 0.0
  assert controller.cooperative_limit_error_deg > 2.5


def test_diagnostics_reset_on_disabled_update(vehicle_model):
  controller = CooperativeSteeringController()
  controller.reset_resume_state(20.0)
  controller.update(20.0, True, True, make_car_state(), vehicle_model)
  assert controller.cooperative_limit_error_deg > 2.5

  controller.update(4.0, True, False, make_car_state(torque=2.0), vehicle_model)

  assert controller.resume_limit_error_deg == 0.0
  assert controller.cooperative_limit_error_deg == 0.0
  assert controller.cooperative_offset_deg == 0.0


@pytest.mark.parametrize('direction', [-1, 1])
def test_model_y_turn_lead_tracks_motion_and_resets(direction):
  controller = CarController(DBC[CAR.TESLA_MODEL_Y], get_safety_CP())
  state = make_car_state(speed=5.0).out
  state.canValid = True
  state.steeringPressed = state.canTimeout = state.steerFaultTemporary = state.steerFaultPermanent = False
  for angle in range(0, 200, 2):
    target = direction * angle
    state.steeringAngleDeg = direction * max(0, angle - 24)
    shaped = controller._turn_target(target, state, True)
    assert 0 <= direction * (shaped - target) <= 12
    if angle > 100:
      assert direction * (shaped - target) > 5
  state.steeringAngleDeg = target
  assert controller._turn_target(target, state, True) == target
  for signal, value in (('steeringPressed', True), ('steeringTorque', 1.0), ('canValid', False),
                        ('canTimeout', True), ('steerFaultTemporary', True), ('steerFaultPermanent', True),
                        ('vEgo', 2.0), ('vEgo', 10.0)):
    original = getattr(state, signal)
    setattr(state, signal, value)
    assert controller._turn_target(0., state, True) == 0.
    setattr(state, signal, original)
    assert controller._turn_target(target, state, True) == target
  assert controller._turn_target(0., state, False) == 0.


@pytest.mark.parametrize("direction", (-1, 1))
def test_model_y_unwind_follows_unmodified_target(direction):
  controller = CarController(DBC[CAR.TESLA_MODEL_Y], get_safety_CP())
  state = make_car_state(speed=5.0).out
  state.canValid = True
  state.steeringPressed = state.canTimeout = state.steerFaultTemporary = state.steerFaultPermanent = False
  for angle in range(0, 180, 2):
    state.steeringAngleDeg = direction * max(0, angle - 20)
    controller._turn_target(direction * angle, state, True)
  assert direction * controller.turn_lead > 0
  for angle in range(178, -1, -2):
    state.steeringAngleDeg = direction * (angle + 20)
    target = direction * angle
    assert controller._turn_target(target, state, True) == target


@pytest.mark.parametrize("direction", (-1, 1))
def test_model_y_releases_only_residual_opposing_offset(direction):
  controller = CarController(DBC[CAR.TESLA_MODEL_Y], get_safety_CP())
  state = make_car_state(speed=3., angle=direction * 100.).out
  state.canValid = True
  state.steeringPressed = state.canTimeout = state.steerFaultTemporary = state.steerFaultPermanent = False
  controller.coop_steer.angle_override = -direction * 22.
  for signal, value in (('steeringPressed', True), ('steeringTorque', -.51 * direction), ('steeringDisengage', True),
                        ('steerFaultTemporary', True), ('steerFaultPermanent', True), ('canValid', False),
                        ('canTimeout', True), ('vEgo', 2.), ('vEgo', 10.)):
    original = getattr(state, signal)
    setattr(state, signal, value)
    controller._turn_target(direction * 140., state, True)
    setattr(state, signal, original)
  controller._turn_target(direction * 140., state, False)
  for target in (60., 100., 105.):
    controller._turn_target(direction * target, state, True)
  assert controller.coop_steer.angle_override == -direction * 22.
  controller._turn_target(direction * 140., state, True)
  assert controller.coop_steer.angle_override == pytest.approx(-direction * 21.4)
  for _ in range(50):
    controller._turn_target(direction * 140., state, True)
  assert controller.coop_steer.angle_override == 0.


@pytest.mark.parametrize('direction', (-1, 1))
def test_model_y_signaled_turn_response_requires_neutral_driver_and_clear_path(direction):
  def response(**changes):
    controller = CarController(DBC[CAR.TESLA_MODEL_Y], get_safety_CP())
    state = make_car_state(speed=5., angle=30. * direction).out
    state.canValid = True
    state.leftBlinker, state.rightBlinker = direction > 0, direction < 0
    state.steeringPressed = state.canTimeout = state.steerFaultTemporary = state.steerFaultPermanent = False
    state.brakePressed = state.leftBlindspot = state.rightBlindspot = False
    vars(state).update(changes)
    controller._turn_target(direction * 30., state, True)
    return direction * controller._turn_target(direction * 60., state, True)

  assert response() == pytest.approx(61.2)
  assert response(leftBlinker=False, rightBlinker=False) == pytest.approx(60.6)
  assert response(brakePressed=True) == pytest.approx(60.6)
  assert response(leftBlindspot=True) == pytest.approx(60.6)
  assert response(steeringTorque=.6) == pytest.approx(60.6)
  assert response(steeringPressed=True) == 60.
