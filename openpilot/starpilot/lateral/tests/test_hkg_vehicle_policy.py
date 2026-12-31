import pytest

from opendbc.car.car_helpers import interfaces
from opendbc.car.hyundai.values import CAR
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.starpilot.lateral.controller_selection import ControllerMode, default_selection, replace_mode, selection_from_bytes
from openpilot.starpilot.lateral.hkg_vehicle_policy import HKGVehicleTorquePolicy, PROFILES, policy_for


CASES = [(vehicle, profile, factor) for profile, (vehicles, factor) in PROFILES.items() for vehicle in sorted(vehicles, key=str)]


@pytest.mark.parametrize('vehicle,profile,factor', CASES)
def test_exact_profile_defaults_and_saved_controller_selection(vehicle, profile, factor):
  cp = interfaces[vehicle].get_non_essential_params(vehicle)
  assert policy_for(cp) == profile
  expected = ControllerMode.STARPILOT
  assert default_selection(cp).mode == expected
  for raw in (b'{', b'{"version":true,"vehicles":{}}', b'{"version":1,"vehicles":{},"vehicles":{}}', b'x' * 4097):
    assert selection_from_bytes(cp, raw).mode == expected
  unrelated = interfaces[CAR.HYUNDAI_IONIQ_6].get_non_essential_params(CAR.HYUNDAI_IONIQ_6)
  assert selection_from_bytes(cp, replace_mode(None, unrelated, ControllerMode.STANDARD)).mode == expected
  saved = replace_mode(None, cp, ControllerMode.STARPILOT)
  choice = selection_from_bytes(cp, saved)
  assert choice.mode == ControllerMode.STARPILOT
  assert choice.policy == profile
  ci = interfaces[vehicle](cp)
  default = LatControlTorque(cp.as_reader(), ci, 0.01)
  assert bool(default.starpilot_extension) == (expected == ControllerMode.STARPILOT)
  standard_choice = selection_from_bytes(cp, replace_mode(saved, cp, ControllerMode.STANDARD))
  standard = LatControlTorque(cp.as_reader(), ci, 0.01, controller_mode=standard_choice.mode)
  assert standard.starpilot_extension is None
  assert standard.torque_params.latAccelFactor == pytest.approx(cp.lateralTuning.torque.latAccelFactor)
  controller = LatControlTorque(cp.as_reader(), ci, 0.01, controller_mode=choice.mode)
  policy = controller.starpilot_extension.policy
  assert isinstance(policy, HKGVehicleTorquePolicy)
  assert policy.profile == profile
  assert controller.torque_params.latAccelFactor == pytest.approx(cp.lateralTuning.torque.latAccelFactor * factor)
  assert controller.pid.pos_limit == pytest.approx(controller.lateral_accel_from_torque(controller.steer_max, cp.lateralTuning.torque))
  for _ in range(3):
    controller.update_torque_parameters(3.0, 0.02, 0.12)
    assert controller.torque_params.latAccelFactor == pytest.approx(3.0 * factor)
    assert controller.torque_params.latAccelOffset == pytest.approx(0.02)
    assert controller.torque_params.friction == pytest.approx(0.12)
  assert selection_from_bytes(cp, replace_mode(saved, cp, ControllerMode.STANDARD)).mode == ControllerMode.STANDARD


@pytest.mark.parametrize('vehicle,profile,factor', CASES)
def test_unadmitted_and_cross_vehicle_choices_are_not_applied(vehicle, profile, factor):
  cp = interfaces[vehicle].get_non_essential_params(vehicle)
  for field in ('passive', 'dashcamOnly', 'notCar'):
    other = cp.as_reader().as_builder()
    setattr(other, field, True)
    assert policy_for(other) is None
  cp.brand = 'gm'
  assert policy_for(cp) is None
  cp.brand = 'hyundai'
  saved = replace_mode(None, cp, ControllerMode.STARPILOT)
  other = interfaces[CAR.HYUNDAI_IONIQ_5].get_non_essential_params(CAR.HYUNDAI_IONIQ_5)
  if vehicle != CAR.HYUNDAI_IONIQ_5:
    assert selection_from_bytes(other, saved).mode == ControllerMode.STARPILOT
    assert selection_from_bytes(other, saved).source == 'default'


@pytest.mark.parametrize('vehicle,profile,factor', CASES)
def test_invalid_torque_contract_cannot_select_vehicle_policy(vehicle, profile, factor):
  cp = interfaces[vehicle].get_non_essential_params(vehicle)
  for field, value in (('latAccelFactor', 0.0), ('latAccelFactor', float('nan')), ('latAccelOffset', float('inf')), ('friction', -1.0)):
    other = cp.as_reader().as_builder()
    setattr(other.lateralTuning.torque, field, value)
    assert policy_for(other) is None
    assert selection_from_bytes(other, None).mode == ControllerMode.STANDARD
  cp.lateralTuning.init('pid')
  assert policy_for(cp) is None


@pytest.mark.parametrize('kph,desired,increment', (
  (60., 0., 0.), (100., .65, 0.), (110., .65, .30), (120., .65, .30),
  (120., -.65, .30), (120., 1.6, .15), (120., -1.6, .15),
  (120., 2.0, 0.), (140., 0., .30), (140., -2., 0.),
))
def test_kona_2022_high_speed_friction_boundaries(monkeypatch, kph, desired, increment):
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping
  threshold = shaping.get_kona_ev_2022_friction_threshold(kph / 3.6, desired)
  monkeypatch.setattr(shaping, 'KONA_EV_2022_HIGH_SPEED_FRICTION_THRESHOLD_GAIN', 0.)
  baseline = shaping.get_kona_ev_2022_friction_threshold(kph / 3.6, desired)
  assert threshold == pytest.approx(baseline + increment)
  assert baseline <= threshold <= baseline + .30


def test_kona_2022_high_speed_friction_reaches_selected_controller(monkeypatch):
  from types import SimpleNamespace
  from openpilot.cereal import log
  from opendbc.car.vehicle_model import VehicleModel
  from opendbc.car.lateral import get_friction
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping

  cp = interfaces[CAR.HYUNDAI_KONA_EV_2022].get_non_essential_params(CAR.HYUNDAI_KONA_EV_2022)
  cs = SimpleNamespace(vEgo=120. / 3.6, steeringAngleDeg=0., steeringPressed=False)
  params = log.VehicleParameters.new_message(angleOffsetDeg=0., roll=0.)

  def run():
    controller = LatControlTorque(cp.as_reader(), interfaces[cp.carFingerprint](cp), .01, controller_mode=ControllerMode.STARPILOT)
    for _ in range(60):
      output, _, state = controller.update(True, cs, VehicleModel(cp), params, False, .0001, False, .28)
    return controller, output, state

  controller, output, state = run()
  threshold = shaping.get_kona_ev_2022_friction_threshold(cs.vEgo, .65)
  standard = shaping.get_standard_friction_threshold(cs.vEgo)
  for direction in (-1., 1.):
    small = get_friction(direction * .1, 0., threshold, controller.torque_params)
    assert abs(small) < abs(get_friction(direction * .1, 0., standard, controller.torque_params))
    assert small * direction > 0.
    assert get_friction(direction, 0., threshold, controller.torque_params) == pytest.approx(
      get_friction(direction, 0., standard, controller.torque_params))
  monkeypatch.setattr(shaping, 'KONA_EV_2022_HIGH_SPEED_FRICTION_THRESHOLD_GAIN', 0.)
  baseline, base_output, base_state = run()
  assert state.active and base_state.active
  assert state.desiredLateralAccel == pytest.approx(base_state.desiredLateralAccel)
  assert state.p == pytest.approx(base_state.p)
  assert abs(state.f) < abs(base_state.f)
  assert abs(output) < abs(base_output)
  assert controller.steer_max == baseline.steer_max


@pytest.mark.parametrize('vehicle', (CAR.HYUNDAI_IONIQ_5, CAR.HYUNDAI_KONA_NON_SCC))
def test_kona_2022_friction_does_not_change_sibling_policies(monkeypatch, vehicle):
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping

  def unexpected(*_):
    raise AssertionError('Kona 2022 friction used by sibling policy')

  monkeypatch.setattr(shaping, 'get_kona_ev_2022_friction_threshold', unexpected)
  cp = interfaces[vehicle].get_non_essential_params(vehicle)
  controller = LatControlTorque(cp.as_reader(), interfaces[vehicle](cp), .01, controller_mode=ControllerMode.STARPILOT)
  threshold, scale = controller.starpilot_extension.policy.friction_context(.1, 0., 0., 120. / 3.6)
  assert threshold > 0. and scale > 0.


@pytest.mark.parametrize('alpha', (False, True))
@pytest.mark.parametrize('direction', (-1., 1.))
def test_ev6_highway_center_damping_preserves_controller_and_curve_response(monkeypatch, alpha, direction):
  from types import SimpleNamespace
  import math
  from openpilot.cereal import log
  from opendbc.car.vehicle_model import VehicleModel
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping

  cp = interfaces[CAR.KIA_EV6].get_non_essential_params(CAR.KIA_EV6)
  cp.openpilotLongitudinalControl, cp.pcmCruise = alpha, not alpha
  cs = SimpleNamespace(vEgo=26., steeringAngleDeg=0., steeringPressed=False, leftBlinker=False, rightBlinker=False)
  params = log.VehicleParameters.new_message(angleOffsetDeg=0., roll=0.)
  selected = shaping.KIA_EV6_HIGHWAY_CENTER_DAMPING
  assert selected == .08

  def run(taper, turn, mode=ControllerMode.STARPILOT):
    monkeypatch.setattr(shaping, 'KIA_EV6_HIGHWAY_CENTER_DAMPING', taper)
    controller = LatControlTorque(cp.as_reader(), interfaces[cp.carFingerprint](cp), .01, controller_mode=mode)
    vm = VehicleModel(cp)
    outputs, stages = [], []
    for tick in range(300):
      acceleration = direction * (1.5 if turn else .12 * math.sin(2 * math.pi * .4 * tick * .01))
      value, _, state = controller.update(True, cs, vm, params, False, acceleration / cs.vEgo**2, False, .386)
      assert math.isfinite(value) and abs(value) <= controller.steer_max + 1e-6
      outputs.append(value)
      stages.append((state.p, state.i, state.d, state.f))
    off, _, state = controller.update(False, cs, vm, params, False, 0., False, .386)
    assert off == 0. and not state.active
    return outputs, stages, controller.torque_params.to_dict(), (controller.pid.pos_limit, controller.pid.neg_limit, controller.steer_max)

  actual, baseline = run(selected, False), run(0., False)
  assert actual[1:] == baseline[1:]
  assert sum(x*x for x in actual[0]) < .88 * sum(x*x for x in baseline[0])
  assert all(a*b >= -1e-12 for a, b in zip(actual[0], baseline[0], strict=True))
  actual_turn, baseline_turn = run(selected, True), run(0., True)
  assert actual_turn[1:] == baseline_turn[1:]
  assert actual_turn[0] == pytest.approx(baseline_turn[0], rel=1e-6, abs=1e-8)
  assert run(selected, False, ControllerMode.STANDARD) == run(0., False, ControllerMode.STANDARD)


def test_ev6_taper_keeps_low_speed_and_substantial_curve_effect_small():
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping
  for speed in (0., 3., 26., 36.):
    for acceleration in (-2., -1., 0., 1., 2.):
      actual = shaping.get_kia_ev6_center_output_scale(acceleration, speed)
      speed_weight = shaping._kia_ev6_sigmoid((speed - shaping.KIA_EV6_CENTER_OUTPUT_TAPER_SPEED) /
                                              shaping.KIA_EV6_CENTER_OUTPUT_TAPER_SPEED_WIDTH)
      center_weight = shaping._kia_ev6_sigmoid((shaping.KIA_EV6_CENTER_OUTPUT_TAPER_LAT - abs(acceleration)) /
                                               shaping.KIA_EV6_CENTER_OUTPUT_TAPER_LAT_WIDTH)
      old = 1. - .14 * speed_weight * center_weight
      assert .78 <= actual <= old <= 1.
      if speed <= 3.:
        assert old - actual < .002
      if abs(acceleration) >= 1.:
        assert old - actual < .00002


@pytest.mark.parametrize('vehicle,profile,factor', CASES)
@pytest.mark.parametrize('alpha_long', [False, True])
def test_vehicle_tune_defaults_are_independent_of_longitudinal_choice(vehicle, profile, factor, alpha_long):
  cp = interfaces[vehicle].get_non_essential_params(vehicle)
  cp.openpilotLongitudinalControl = alpha_long
  assert default_selection(cp).mode == ControllerMode.STARPILOT
  raw = replace_mode(None, cp, ControllerMode.STANDARD)
  selected = selection_from_bytes(cp, raw)
  assert selected.mode == ControllerMode.STANDARD
  assert selected.source == 'saved'
  assert selected.policy == profile


@pytest.mark.parametrize('vehicle', [CAR.KIA_CARNIVAL_2025, CAR.KIA_CARNIVAL_HEV_4TH_GEN])
@pytest.mark.parametrize('alpha', [False, True])
def test_carnival_crawl_center_tune_reaches_selected_controller(monkeypatch, vehicle, alpha):
  from types import SimpleNamespace
  from openpilot.cereal import log
  from opendbc.car.vehicle_model import VehicleModel
  from opendbc.car import structs
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping

  cp = interfaces[vehicle].get_non_essential_params(vehicle)
  cp.openpilotLongitudinalControl, cp.pcmCruise = alpha, not alpha
  cs = SimpleNamespace(vEgo=2., steeringAngleDeg=8., steeringPressed=False, standstill=False,
                       steerFaultTemporary=False, steerFaultPermanent=False,
                       gearShifter=structs.CarState.GearShifter.drive)
  params = log.VehicleParameters.new_message(angleOffsetDeg=0., roll=0.)

  def run(enabled):
    controller = LatControlTorque(cp.as_reader(), interfaces[vehicle](cp), .01,
                                  controller_mode=ControllerMode.STARPILOT)
    with monkeypatch.context() as patch:
      if not enabled:
        patch.setattr(shaping, 'get_kia_carnival_crawl_center_weight', lambda *args: 0., raising=False)
      output, _, state = controller.update(True, cs, VehicleModel(cp), params, False, .001, False, .3)
    return controller, output, state

  baseline, old_output, old_state = run(False)
  candidate, new_output, new_state = run(True)
  policy = candidate.starpilot_extension.policy
  assert policy.hev_center_weight == pytest.approx(1.)
  assert abs(new_state.p) < abs(old_state.p)
  assert abs(new_output) < abs(old_output)
  assert candidate.pid.pos_limit == baseline.pid.pos_limit
  assert candidate.pid.neg_limit == baseline.pid.neg_limit
  assert candidate.torque_params.to_dict() == baseline.torque_params.to_dict()
  cs.steeringPressed = True
  controller, _, _ = run(True)
  assert controller.starpilot_extension.policy.hev_center_weight == 0.
  cs.steeringPressed = False
  cs.vEgo = 6.
  candidate, output, state = run(True)
  baseline, old_output, old_state = run(False)
  assert output == old_output and state.to_dict() == old_state.to_dict()


@pytest.mark.parametrize('speed,setpoint,future,expected', [
  (0., 0., 0., 0.), (.3, 0., 0., 0.), (1., 0., 0., 1.), (2., .1, -.1, 1.),
  (3., -.1, .1, 1.), (4., 0., 0., .5), (5., 0., 0., 0.), (30., 0., 0., 0.),
  (2., .3, 0., 0.), (2., 0., -.3, 0.), (2., -.2, .1, .5),
])
def test_carnival_crawl_center_tune_boundaries(speed, setpoint, future, expected):
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping
  assert shaping.get_kia_carnival_crawl_center_weight(speed, setpoint, future) == pytest.approx(expected)
  assert shaping.get_kia_carnival_crawl_center_weight(speed, -setpoint, -future) == pytest.approx(expected)



@pytest.mark.parametrize('alpha', (False, True))
def test_sonata_softens_low_speed_center_without_affecting_turns_or_override(monkeypatch, alpha):
  import math
  from types import SimpleNamespace

  from opendbc.car.vehicle_model import VehicleModel
  from openpilot.cereal import log
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping

  cp = interfaces[CAR.HYUNDAI_SONATA].get_non_essential_params(CAR.HYUNDAI_SONATA)
  cp.openpilotLongitudinalControl, cp.pcmCruise = alpha, not alpha
  params = log.VehicleParameters.new_message(angleOffsetDeg=0., roll=0.)

  def run(speed=6., demand=.08, driver=False, mode=ControllerMode.STARPILOT):
    controller = LatControlTorque(cp.as_reader(), interfaces[cp.carFingerprint](cp), .01, controller_mode=mode)
    state = SimpleNamespace(vEgo=speed, steeringAngleDeg=0., steeringPressed=driver)
    vm = VehicleModel(cp)
    output = []
    for tick in range(150):
      state.steeringAngleDeg = 4.5 * math.sin(tick * .06)
      torque, _, trace = controller.update(True, state, vm, params, False, demand / speed**2, False, .25)
      assert trace.active and abs(torque) <= controller.steer_max
      output.append(torque)
    return output, controller.steer_max

  cases = ({}, {'demand': .50}, {'speed': 14.}, {'driver': True}, {'mode': ControllerMode.STANDARD})
  tuned = [run(**case) for case in cases]
  monkeypatch.setattr(shaping, 'SONATA_LOW_SPEED_CENTER_OUTPUT_REDUCTION', 0., raising=False)
  baseline = [run(**case) for case in cases]
  assert tuned[0][1] == baseline[0][1]
  assert tuned[0][0][40:] == pytest.approx([.78 * torque for torque in baseline[0][0][40:]])
  assert tuned[1:] == baseline[1:]



@pytest.mark.parametrize('alpha', (False, True))
@pytest.mark.parametrize('direction', (-1., 1.))
def test_ev6_mid_speed_curve_feedforward_reduces_phase_swing(alpha, direction):
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping

  cp = interfaces[CAR.KIA_EV6].get_non_essential_params(CAR.KIA_EV6)
  cp.openpilotLongitudinalControl, cp.pcmCruise = alpha, not alpha
  controller = LatControlTorque(cp.as_reader(), interfaces[cp.carFingerprint](cp), .01, controller_mode=ControllerMode.STARPILOT)
  policy = controller.starpilot_extension.policy
  speed, accel = 19.5, direction * 1.5

  def baseline(setpoint, jerk, velocity):
    return (shaping.get_kia_ev6_ff_scale(setpoint, jerk, velocity) *
            shaping.get_kia_ev6_center_taper_scale(setpoint, velocity))

  steady = baseline(accel, 0., speed)
  assert policy.feedforward_context(1., accel, 0., 0., speed) == steady
  for jerk in (-direction, direction):
    original = baseline(accel, jerk, speed)
    result = policy.feedforward_context(1., accel, jerk, 0., speed)
    assert result == pytest.approx(steady + .4 * (original - steady))

  for setpoint, velocity in ((accel, 16.), (accel, 24.), (direction * .3, speed), (direction * 3.2, speed)):
    assert policy.feedforward_context(1., setpoint, direction, 0., velocity) == baseline(setpoint, direction, velocity)

  for state in ('steering_pressed', 'previous_pressed'):
    setattr(policy, state, True)
    assert policy.feedforward_context(1., accel, direction, 0., speed) == baseline(accel, direction, speed)
    setattr(policy, state, False)


@pytest.mark.parametrize('hda2,alpha', ((False, False), (True, False), (False, True), (True, True)))
def test_ev6_highway_curve_feedforward(hda2, alpha):
  from opendbc.car.hyundai.values import HyundaiFlags
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping

  cp = interfaces[CAR.KIA_EV6].get_non_essential_params(CAR.KIA_EV6)
  cp.openpilotLongitudinalControl, cp.pcmCruise = alpha, not alpha
  cp.flags |= int(HyundaiFlags.CANFD_LKA_STEER_MSG if hda2 else HyundaiFlags.CANFD_CAMERA_SCC)
  controller = LatControlTorque(cp.as_reader(), interfaces[cp.carFingerprint](cp), .01, controller_mode=ControllerMode.STARPILOT)
  policy = controller.starpilot_extension.policy
  for speed, target, future, value, fraction in ((28., 2.3, 2.4, 2., 1.), (25., 2.3, 2.4, 2., .5),
                                                  (28., 1.9, 2.4, 2., 1.), (28., 1.5, 2.4, 2., 1.),
                                                  (28., .925, 1., .8, .5), (28., -.925, -1., -.8, .5),
                                                  (28., .65, .7, .6, 0.), (28., -.65, -.7, -.6, 0.),
                                                  (28., 2.3, -1., 2., 0.), (28., 2.3, 2.4, -1., 0.),
                                                  (28., -2.3, -2.4, -2., 1.), (23., 2.3, 2.4, 2., 0.)):
    policy.future_lateral_accel = future
    policy.ev6_curve_active = False
    original = policy.feedforward_context(value, target, 0., target, speed)
    policy.ev6_curve_active = True
    base = value * shaping.get_kia_ev6_center_taper_scale(target, speed)
    expected = original if alpha or hda2 else original - fraction * (original - base)
    assert policy.feedforward_context(value, target, 0., target, speed) == pytest.approx(expected)
    if fraction:
      assert (original - base) * target > 0.


@pytest.mark.parametrize('direction', (-1., 1.))
@pytest.mark.parametrize('hda2,alpha', ((False, False), (True, False), (False, True), (True, True)))
def test_ev6_stock_curve_taper_only_eases_excess_inward_torque(direction, hda2, alpha):
  from opendbc.car.hyundai.values import HyundaiFlags

  cp = interfaces[CAR.KIA_EV6].get_non_essential_params(CAR.KIA_EV6)
  cp.openpilotLongitudinalControl, cp.pcmCruise = alpha, not alpha
  cp.flags |= int(HyundaiFlags.CANFD_LKA_STEER_MSG if hda2 else HyundaiFlags.CANFD_CAMERA_SCC)
  controller = LatControlTorque(cp.as_reader(), interfaces[cp.carFingerprint](cp), .01, controller_mode=ControllerMode.STARPILOT)
  policy = controller.starpilot_extension.policy
  policy.ev6_curve_active = True
  policy.future_lateral_accel = direction * 2.

  def output(measured, torque=.45, speed=25.):
    return policy.output_context(direction * torque, direction * 2., 0., direction * measured, speed)

  nominal = output(2.)
  assert output(2.02) == nominal
  first = output(2.14)
  assert first == pytest.approx(nominal * (.996 if not (alpha or hda2) else 1.))
  for _ in range(15):
    moderate = output(2.14)
  assert moderate == pytest.approx(nominal * (.95 if not (alpha or hda2) else 1.))
  assert output(2.) == nominal
  for _ in range(30):
    reduced = output(2.5)
  assert reduced == pytest.approx(nominal * (.90 if not (alpha or hda2) else 1.))
  assert output(1.9) == nominal
  assert output(2.5, torque=-.45) == -nominal
  assert output(2.5, speed=15.) == output(2., speed=15.)
  policy.future_lateral_accel = direction * 2.6
  assert output(2.5) == output(2.)
  policy.future_lateral_accel = direction * 2.
  policy.ev6_curve_active = False
  assert output(2.5) == nominal


@pytest.mark.parametrize('alpha', (False, True))
@pytest.mark.parametrize('direction', (-1., 1.))
def test_ev6_hda2_damps_small_neighborhood_speed_corrections(alpha, direction):
  from opendbc.car.hyundai.values import HyundaiFlags
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping

  cp = interfaces[CAR.KIA_EV6].get_non_essential_params(CAR.KIA_EV6)
  cp.openpilotLongitudinalControl, cp.pcmCruise = alpha, not alpha
  cp.flags |= int(HyundaiFlags.CANFD_LKA_STEER_MSG)
  controller = LatControlTorque(cp.as_reader(), interfaces[cp.carFingerprint](cp), .01, controller_mode=ControllerMode.STARPILOT)
  policy = controller.starpilot_extension.policy
  value = direction * .15

  def check(speed, setpoint, future, expected):
    policy.future_lateral_accel = direction * future
    setpoint *= direction
    baseline = (value * shaping.get_kia_ev6_low_speed_center_taper_scale(setpoint, speed) *
                shaping.get_kia_ev6_center_output_scale(setpoint, speed, policy.future_lateral_accel))
    assert policy.output_context(value, setpoint, 0., 0., speed) == pytest.approx(expected * baseline)

  check(11.2, .10, .13, .54)
  for speed, setpoint, future in ((7.5, .1, .1), (23., .1, .1), (11.2, .45, .1), (11.2, .1, .45)):
    check(speed, setpoint, future, 1.)
  for state in ('steering_pressed', 'previous_pressed'):
    setattr(policy, state, True)
    check(11.2, .10, .13, 1.)
    setattr(policy, state, False)

  cp.flags &= ~int(HyundaiFlags.CANFD_LKA_STEER_MSG)
  controller = LatControlTorque(cp.as_reader(), interfaces[cp.carFingerprint](cp), .01, controller_mode=ControllerMode.STARPILOT)
  policy = controller.starpilot_extension.policy
  check(11.2, .10, .13, 1.)


@pytest.mark.parametrize('speed', (30., 32.))
def test_ev6_hda2_feedforward_damps_oscillation_without_changing_steady_or_sharp_request(speed):
  import math
  from opendbc.car import gen_empty_fingerprint
  from opendbc.car.hyundai.hyundaicanfd import CanBus

  fingerprints = gen_empty_fingerprint()
  fingerprints[CanBus(None, fingerprints).CAM][0x50] = 16
  interface = interfaces[CAR.KIA_EV6]
  cp = interface.get_params(CAR.KIA_EV6, fingerprints, [], False, False, False)
  controller = LatControlTorque(cp.as_reader(), interface(cp), .01)
  policy = controller.starpilot_extension.policy
  assert policy.ev6_hda2
  reference = [policy.feedforward_context(.3 + .1 * math.sin(t * .075), .18, 0., .18, speed) for t in range(300)]
  policy.ev6_ff_active = True
  smoothed = [policy.feedforward_context(.3 + .1 * math.sin(t * .075), .18, 0., .18, speed) for t in range(300)]
  assert max(smoothed[100:]) - min(smoothed[100:]) < .8 * (max(reference[100:]) - min(reference[100:]))
  for _ in range(150):
    steady = policy.feedforward_context(.3, .18, 0., .18, speed)
  policy.ev6_ff_active = False
  assert steady == pytest.approx(policy.feedforward_context(.3, .18, 0., .18, speed), abs=1e-5)
  sharp = policy.feedforward_context(1.5, 1.5, .8, .8, speed)
  policy.ev6_ff_active = True
  assert policy.feedforward_context(1.5, 1.5, .8, .8, speed) == sharp
  assert not policy.ev6_ff.initialized


@pytest.mark.parametrize('alpha', (False, True))
def test_ev6_hda2_highway_arc_feedforward_keeps_steady_gain(alpha):
  from opendbc.car.hyundai.values import HyundaiFlags
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping

  cp = interfaces[CAR.KIA_EV6].get_non_essential_params(CAR.KIA_EV6)
  cp.openpilotLongitudinalControl, cp.pcmCruise = alpha, not alpha
  cp.flags |= int(HyundaiFlags.CANFD_LKA_STEER_MSG)
  policy = LatControlTorque(cp.as_reader(), interfaces[cp.carFingerprint](cp), .01,
                            controller_mode=ControllerMode.STARPILOT).starpilot_extension.policy

  def full(setpoint, jerk, speed):
    return shaping.get_kia_ev6_ff_scale(setpoint, jerk, speed) * shaping.get_kia_ev6_center_taper_scale(setpoint, speed)

  for sign in (-1., 1.):
    accel, jerk = sign * .9, sign * 1.0
    original = full(accel, jerk, 33.)
    steady = full(accel, 0., 33.)
    assert policy.feedforward_context(1., accel, 0., 0., 33.) == steady
    assert policy.feedforward_context(1., accel, jerk, 0., 33.) == pytest.approx(steady + .12 * (original - steady))
    for speed, demand in ((26., accel), (33., .3 * sign), (33., 1.5 * sign)):
      assert policy.feedforward_context(1., demand, jerk, 0., speed) == full(demand, jerk, speed)
    for flag in ('steering_pressed', 'previous_pressed'):
      setattr(policy, flag, True)
      assert policy.feedforward_context(1., accel, jerk, 0., 33.) == original
      setattr(policy, flag, False)


@pytest.mark.parametrize('alpha', (False, True))
@pytest.mark.parametrize('direction', (-1., 1.))
def test_ev6_camera_scc_releases_path_correction_without_holding_old_steering(alpha, direction):
  from opendbc.car import gen_empty_fingerprint
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping

  fp = gen_empty_fingerprint()
  fp[0][0x1CF] = 8
  ci = interfaces[CAR.KIA_EV6]
  cp = ci.get_params(CAR.KIA_EV6, fp, [], alpha, False, False)
  assert cp.openpilotLongitudinalControl == alpha
  policy = LatControlTorque(cp.as_reader(), ci(cp), .01, controller_mode=ControllerMode.STARPILOT).starpilot_extension.policy
  speed = 23.
  bank = .08
  path = policy.ev6_hda1_path
  path.update(.3 * direction)

  for demand in (.05 * direction, 0., -.05 * direction):
    policy.future_lateral_accel = demand
    policy.ev6_hda1_weight = 1.
    result = policy.feedforward_context(demand - bank, demand, 0., 0., speed)
    scale = shaping.get_kia_ev6_ff_scale(demand, 0., speed) * shaping.get_kia_ev6_center_taper_scale(demand, speed)
    expected = demand if demand * direction > 0. else 0.
    assert result == pytest.approx((expected - bank) * scale)

  value = .2 * direction
  damped = policy.output_context(value, 0., 0., 0., speed)
  policy.ev6_hda1_weight = 0.
  assert damped == pytest.approx(.64 * policy.output_context(value, 0., 0., 0., speed))

  # The extra taper must fade out for a curve and preserve steering direction.
  for demand, weight in ((.35, 1.), (.6, .5), (.85, 0.)):
    policy.future_lateral_accel = direction * demand
    policy.ev6_hda1_weight = 1.
    policy.feedforward_context(direction * demand, direction * demand, 0., 0., speed)
    assert policy.ev6_hda1_weight == pytest.approx(weight)
    output = policy.output_context(value, direction * demand, 0., 0., speed)
    policy.ev6_hda1_weight = 0.
    original = policy.output_context(value, direction * demand, 0., 0., speed)
    assert output == pytest.approx(original * (1. - .36 * weight))
    assert output * direction > 0.


@pytest.mark.parametrize('direction', (-1., 1.))
@pytest.mark.parametrize('speed', (14., 19., 22.35, 30.))
def test_ev6_hda1_earlier_shallow_response_only_at_road_speeds(speed, direction):
  from opendbc.car import gen_empty_fingerprint
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping

  fp = gen_empty_fingerprint()
  fp[0][0x1CF] = 8
  ci = interfaces[CAR.KIA_EV6]
  cp = ci.get_params(CAR.KIA_EV6, fp, [], True, False, False)
  policy = LatControlTorque(cp.as_reader(), ci(cp), .01, controller_mode=ControllerMode.STARPILOT).starpilot_extension.policy

  def step(target):
    policy.ev6_hda1_weight = 1.
    policy.future_lateral_accel = target
    scale = shaping.get_kia_ev6_ff_scale(target, 0., speed) * shaping.get_kia_ev6_center_taper_scale(target, speed)
    return policy.feedforward_context(target, target, 0., 0., speed) / scale

  step(0.)
  for frame in range(15):
    response = direction * step(direction * .3)
    if speed == 19. and frame == 5:
      assert direction * policy.ev6_road_path.x > .15
  if speed == 14.:
    assert response == pytest.approx(.3)
  else:
    highway = .3 + policy.ev6_hda1_weight * (direction * policy.ev6_hda1_path.x - .3)
    if speed == 30.:
      assert .11 < response < .13
    if speed == 19.:
      assert highway < response <= highway + .08 + 1e-9
    else:
      assert response == pytest.approx(highway)
  assert step(0.) == pytest.approx(0.)
  assert direction * step(-.05 * direction) <= 0.
  step(direction)
  assert not policy.ev6_road_path.initialized and not policy.ev6_hda1_path.initialized


@pytest.mark.parametrize('direction', [-1., 1.])
def test_ioniq_5_hda2_straight_feedback(monkeypatch, direction):
  from types import SimpleNamespace

  from opendbc.car import gen_empty_fingerprint
  from openpilot.starpilot.lateral.hkg_vehicle_policy import HKGShapedTorquePolicy

  fp = gen_empty_fingerprint()
  fp[2][0x50] = 16
  fp[1][0x1cf] = 8
  ci = interfaces[CAR.HYUNDAI_IONIQ_5]
  cp = ci.get_params(CAR.HYUNDAI_IONIQ_5, fp, [], False, False, False)
  policy = LatControlTorque(cp.as_reader(), ci(cp), .01, controller_mode=ControllerMode.STARPILOT).starpilot_extension.policy
  assert policy.ioniq_5_hda2
  monkeypatch.setattr(HKGShapedTorquePolicy, 'update', lambda *args: None)

  def step(target=.12, jerk=.3, speed=27., active=True, pressed=False, signal=False, limited=False):
    cs = SimpleNamespace(vEgo=speed, steeringPressed=pressed, leftBlinker=signal, rightBlinker=False)
    policy.update(active, cs, None, None, False, direction * target / speed**2, limited, .3)
    policy.feedforward_context(direction * target, direction * target, jerk, 0., speed)
    return policy.pid_error_context(.1, direction * target, speed), policy.friction_context(direction * target, jerk, 0., speed)[0]

  for _ in range(150):
    assert step(jerk=0.)[0] == .1
  baseline = step()
  for reset in (dict(pressed=True), dict(signal=True), dict(speed=12.), dict(active=False), dict(limited=True), dict(target=.6)):
    for i in range(150):
      step(jerk=.3 if i % 100 < 50 else -.3)
    error, threshold = step()
    assert 0. < error < baseline[0]
    assert threshold > baseline[1]
    step(**reset)
    assert step() == baseline

  def request(target, jerk, bank=0.):
    policy.future_lateral_accel = direction * target
    return direction * policy.feedforward_context(direction * target - bank, direction * target, direction * jerk, 0., 28.)

  steady = request(.14, 0.)
  turn_in = request(.14, .4)
  bank = request(.14, 0., .25)
  for _ in range(150):
    request(.14, .4)
  assert request(.14, .4) == pytest.approx(turn_in)
  eased = request(.14, 0.)
  assert 0. < eased < steady
  assert request(.14, 0., .25) - eased == pytest.approx(bank - steady)
  assert request(0., -.3) == 0.
  assert request(-.14, -.4) < 0.
  step(pressed=True)
  assert request(.14, 0.) == pytest.approx(steady)


@pytest.mark.parametrize('direction', (-1., 1.))
@pytest.mark.parametrize('alpha', (False, True))
def test_ev6_hda1_tracking_taper_only_relaxes_for_persistent_understeer(direction, alpha, monkeypatch):
  from types import SimpleNamespace

  from opendbc.car import gen_empty_fingerprint
  from openpilot.starpilot.lateral.hkg_vehicle_policy import HKGShapedTorquePolicy

  fp = gen_empty_fingerprint()
  fp[0][0x1CF] = 8
  ci = interfaces[CAR.KIA_EV6]
  cp = ci.get_params(CAR.KIA_EV6, fp, [], alpha, False, False)
  policy = LatControlTorque(cp.as_reader(), ci(cp), .01, controller_mode=ControllerMode.STARPILOT).starpilot_extension.policy
  monkeypatch.setattr(HKGShapedTorquePolicy, 'update', lambda *args: None)
  speed = 26.
  target = direction * .25

  def step(actual=0., active=True, pressed=False, signal=False, limited=False, safety=False, request=target, torque=.08):
    cs = SimpleNamespace(vEgo=speed, steeringPressed=pressed, leftBlinker=signal, rightBlinker=False)
    policy.update(active, cs, None, None, safety, request / speed**2, limited, .3)
    policy.feedforward_context(request, request, 0., actual, speed)
    return direction * policy.output_context(direction * torque, request, 0., actual, speed)

  baseline = step(target)
  for reset in (dict(active=False), dict(pressed=True), dict(signal=True), dict(limited=True), dict(request=1.)):
    first = step()
    for _ in range(50):
      held = step()
    assert baseline < first < held <= baseline * .76 / .64 + 1e-10
    assert baseline < step(safety=True) < held
    assert step(torque=0.) == 0.
    assert step(target) == pytest.approx(baseline)
    step(**reset)
    assert policy.ev6_tracking_trim.x == 0.
  for _ in range(50):
    excess = step(2. * target)
  assert 0. < excess < baseline

  speed = 10.
  shallow = direction * .1
  base = step(shallow, request=shallow)
  for _ in range(80):
    trimmed = step(2. * shallow, request=shallow)
  assert .65 * base <= trimmed < base
  assert step(0., request=shallow) == pytest.approx(base)
  assert step(2. * shallow, request=shallow, safety=True) == pytest.approx(base)
  assert policy.ev6_low_speed_trim.x == 0.
  assert step(2. * shallow, request=shallow, torque=0.) == 0.
  assert step(direction, request=direction * .6) == pytest.approx(step(direction * .6, request=direction * .6))
  step(signal=True)
  assert policy.ev6_low_speed_trim.x == 0.


@pytest.mark.parametrize('direction', (-1., 1.))
@pytest.mark.parametrize('alpha', (False, True))
def test_ev6_stock_camera_curve_and_small_correction_response(direction, alpha):
  from opendbc.car import gen_empty_fingerprint
  from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping

  fp = gen_empty_fingerprint()
  fp[0][0x1CF] = 8
  ci = interfaces[CAR.KIA_EV6]
  cp = ci.get_params(CAR.KIA_EV6, fp, [], alpha, False, False)
  policy = LatControlTorque(cp.as_reader(), ci(cp), .01, controller_mode=ControllerMode.STARPILOT).starpilot_extension.policy
  assert policy.ev6_stock_curve == (not alpha)

  def step(target, jerk, speed=28., bank=0., active=True):
    demand = target * direction
    policy.future_lateral_accel = demand
    policy.ev6_curve_active = active
    policy.ev6_hda1_weight = float(active)
    scale = shaping.get_kia_ev6_ff_scale(demand, jerk * direction, speed) * shaping.get_kia_ev6_center_taper_scale(demand, speed)
    return direction * policy.feedforward_context(demand - bank, demand, jerk * direction, 0., speed) / scale

  assert step(1.3, 0., active=False) == pytest.approx(1.3)
  assert step(1.3, 0., speed=23.) == pytest.approx(1.3)
  arc = step(1.3, 0.)
  if alpha:
    assert arc == pytest.approx(1.3)
  else:
    assert 0. < arc < 1.3
  assert step(1.3, 0., bank=direction * 1.5) == pytest.approx(-.2)
  step(0., 0., 20.)
  rise = step(.15, .3, 20.)
  assert 0. < rise <= .15
  steady = step(.15, 0., 20.)
  unwind = step(.15, -.3, 20.)
  if alpha:
    assert unwind >= steady
  else:
    assert 0. <= unwind < steady
  assert step(0., -.4, 20., bank=.25) == pytest.approx(-direction * .25)
  assert -.15 <= step(-.15, .4, 20.) <= 0.
