"""Compare runtime output against frozen default original StarPilot traces."""

import json
import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from openpilot.cereal import log
from opendbc.car import structs
from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR, ToyotaFlags
from opendbc.car.vehicle_model import VehicleModel
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.starpilot.lateral.torque_extension import selected_policy
from openpilot.starpilot.lateral.torque_shaping import INTERP_SPEEDS, KP_INTERP, KP
from openpilot.starpilot.lateral.corolla_tss2_policy import CenterReversals, CorollaTSS2GasTorquePolicy, CorollaTSS2TorquePolicy, gas_cp, supported_cp

FIXTURE = Path(__file__).with_name('fixtures') / 'corolla_tss2_ba901b5f.json'
GAS_FIXTURE = Path(__file__).with_name('fixtures') / 'corolla_tss2_gas.json'


def controller_for(car=CAR.TOYOTA_COROLLA_TSS2, hybrid=False):
  cp = interfaces[car].get_non_essential_params(car)
  if hybrid:
    cp.flags |= int(ToyotaFlags.HYBRID)
  return cp, LatControlTorque(cp.as_reader(), interfaces[car](cp), 0.01), VehicleModel(cp)


@pytest.mark.parametrize('case_index', range(5))
def test_frozen_original_numeric_traces(case_index):
  fixture = json.loads(FIXTURE.read_text())
  cp, controller, vm = controller_for(hybrid=True)
  assert type(selected_policy(controller)) is CorollaTSS2TorquePolicy
  assert selected_policy(controller) is not None
  assert controller.pid._k_p == [[0.0], [KP]]
  # Isolate the historical gain schedule while keeping the original numeric traces frozen.
  controller.pid._k_p = [list(INTERP_SPEEDS), list(KP_INTERP)]
  params = log.VehicleParameters.new_message(angleOffsetDeg=0.3, roll=0.006)
  for index, frame in enumerate(fixture['cases'][case_index]['frames']):
    active, speed, angle, pressed, limited, curve, curve_limited, delay = frame['input']
    cs = SimpleNamespace(vEgo=speed, steeringAngleDeg=angle, steeringPressed=pressed)
    torque, desired_angle, state = controller.update(active, cs, vm, params, limited, curve, curve_limited, delay)
    assert desired_angle == 0.0
    assert torque == pytest.approx(frame['torque'], abs=1e-12), (case_index, index)
    assert [getattr(state, field) for field in fixture['log_fields']] == pytest.approx(frame['log'], abs=1e-12)
    assert state.active == frame['active']
    assert state.saturated == frame['saturated']
    assert abs(torque) <= 1.0
    if not active:
      assert torque == 0.0
      assert controller.pid.i == 0.0


@pytest.mark.parametrize('case_index', range(5))
def test_gas_corolla_traces(case_index):
  fixture, gas = json.loads(FIXTURE.read_text()), json.loads(GAS_FIXTURE.read_text())
  cp, controller, vm = controller_for()
  assert type(selected_policy(controller)) is CorollaTSS2GasTorquePolicy
  controller.pid._k_p = [list(INTERP_SPEEDS), list(KP_INTERP)]
  params = log.VehicleParameters.new_message(angleOffsetDeg=0.3, roll=0.006)
  for index, frame in enumerate(fixture['cases'][case_index]['frames']):
    active, speed, angle, pressed, limited, curve, curve_limited, delay = frame['input']
    cs = SimpleNamespace(vEgo=speed, steeringAngleDeg=angle, steeringPressed=pressed)
    torque, _, state = controller.update(active, cs, vm, params, limited, curve, curve_limited, delay)
    assert torque == pytest.approx(gas['torque'][case_index][index], abs=1e-12), (case_index, index)
    assert state.saturated == gas['saturated'][case_index][index]


def test_exact_vehicle_admission_and_upstream_gains():
  cp, controller, _ = controller_for()
  assert supported_cp(cp)
  assert controller.pid._k_i[1] == [0.35]
  for field, value in [('brand', 'hyundai'), ('dashcamOnly', True), ('passive', True), ('steerControlType', structs.CarParams.SteerControlType.angle)]:
    changed = cp.as_reader().as_builder()
    setattr(changed, field, value)
    assert not supported_cp(changed)
    native = LatControlTorque(changed.as_reader(), interfaces[CAR.TOYOTA_COROLLA_TSS2](changed), 0.01)
    assert selected_policy(native) is None
    assert native.pid._k_i[1] == [0.15]
  other_cp, other, _ = controller_for(CAR.TOYOTA_RAV4_TSS2)
  assert not supported_cp(other_cp)
  assert type(selected_policy(other)).__name__ == "Rav4TSS2TorquePolicy"
  assert other.pid._k_i[1] == [0.15]


def test_live_source_updates_keep_raw_calibration_and_limits():
  cp, controller, _ = controller_for()
  original = cp.lateralTuning.torque.latAccelFactor
  assert controller.torque_params.latAccelFactor == original
  for _ in range(3):
    controller.update_torque_parameters(original * 1.1, 0.025, 0.08)
    assert controller.torque_params.latAccelFactor == pytest.approx(original * 1.1)
    assert controller.torque_params.latAccelOffset == pytest.approx(0.025)
    assert controller.torque_params.friction == pytest.approx(0.08)
    assert controller.pid.pos_limit == controller.lateral_accel_from_torque(1.0, controller.torque_params)
    assert controller.pid.neg_limit == controller.lateral_accel_from_torque(-1.0, controller.torque_params)


def test_hybrid_keeps_original_policy():
  cp, controller, _ = controller_for(hybrid=True)
  assert supported_cp(cp) and not gas_cp(cp)
  assert type(selected_policy(controller)) is CorollaTSS2TorquePolicy


def test_tight_low_speed_unwind_releases_more_feedforward():
  from openpilot.starpilot.lateral.corolla_tss2_policy import get_toyota_corolla_tss2_gas_ff_scale as scale
  assert scale(-2.0, 1.5, 6.0) < scale(-2.0, 1.5, 14.0) - 0.1
  assert scale(-2.0, 1.5, 14.0) == pytest.approx(scale(-0.6, 1.5, 14.0), abs=0.01)
  assert scale(-0.5, 1.5, 6.0) > scale(-2.0, 1.5, 6.0) + 0.1
  assert scale(-2.0, -1.5, 6.0) > 1.0


def drive_policy(driver_torque, curve, frames=300, speed=12.0):
  cp, controller, vm = controller_for()
  params = log.VehicleParameters.new_message(angleOffsetDeg=0.0, roll=0.0)
  torque = 0.0
  for _ in range(frames):
    cs = SimpleNamespace(vEgo=speed, steeringAngleDeg=0.0, steeringPressed=abs(driver_torque) > 100, steeringTorque=driver_torque)
    torque, _, _ = controller.update(True, cs, vm, params, False, curve, False, 0.4)
  return torque, selected_policy(controller)


def test_steady_opposing_hand_caps_torque_only_near_straight():
  free, _ = drive_policy(0.0, 0.004)
  opposed, policy = drive_policy(-math.copysign(150.0, free), 0.004)
  assert abs(free) > 0.6
  assert 0.4 <= abs(opposed) < 0.55 and policy.yielding == 1.0
  helped, policy = drive_policy(math.copysign(150.0, free), 0.004)
  assert abs(helped) > 0.6 and policy.yielding == 0.0
  light, policy = drive_policy(-math.copysign(80.0, free), 0.004)
  assert abs(light) > 0.6 and policy.yielding == 0.0
  curve, _ = drive_policy(0.0, 0.012)
  held_curve, _ = drive_policy(-math.copysign(150.0, curve), 0.012)
  assert abs(held_curve) > 0.9


def test_opposing_hand_release_restores_torque_within_a_second():
  cp, controller, vm = controller_for()
  params = log.VehicleParameters.new_message(angleOffsetDeg=0.0, roll=0.0)
  def step(driver):
    cs = SimpleNamespace(vEgo=12.0, steeringAngleDeg=0.0, steeringPressed=abs(driver) > 100, steeringTorque=driver)
    return controller.update(True, cs, vm, params, False, 0.004, False, 0.4)[0]
  free = [step(0.0) for _ in range(200)][-1]
  for _ in range(200):
    step(-math.copysign(150.0, free))
  assert abs(step(-math.copysign(70.0, free))) < 0.55
  restored = [step(0.0) for _ in range(110)][-1]
  assert abs(restored) > 0.6


@pytest.mark.parametrize("sign", [-1, 1])
def test_center_reversals_require_repeated_requests_and_fade(sign):
  guard = CenterReversals(0.01)

  def hold(request, frames=150):
    return [guard.update(True, 18., sign * request, 0.) for _ in range(frames)]

  assert hold(0.12) == [1.] * 150
  assert hold(-0.12) == [1.] * 150
  assert hold(0.02) == [1.] * 150
  ramp = hold(0.12)
  assert 0.8 <= ramp[-1] < 0.81 < ramp[0] < 1.
  assert all(a >= b for a, b in zip(ramp, ramp[1:]))
  assert hold(0.12, 850)[-1] == pytest.approx(1.)


@pytest.mark.parametrize("sample", [(False, 18., .1, 0.), (True, 12., .1, 0.), (True, 26., .1, 0.),
                                    (True, 18., -.45, 0.), (True, 18., 0., .45)])
def test_center_reversals_reset(sample):
  guard = CenterReversals(.01)
  for request in (.12, -.12, .12):
    for _ in range(150):
      scale = guard.update(True, 18., request, 0.)
  assert scale < 1.
  assert guard.update(*sample) == 1.
  assert guard.update(True, 18., -.12, 0.) == 1.


def test_center_reversals_reject_fast_noise():
  guard = CenterReversals(.01)
  for tick in range(600):
    assert guard.update(True, 18., .08 if tick % 20 < 10 else -.08, 0.) == 1.


@pytest.mark.parametrize("interrupt", ["steeringPressed", "leftBlinker", "rightBlinker", "brakePressed", "inactive"])
def test_gas_policy_resets_reversal_history(interrupt):
  _, controller, vm = controller_for()
  guard = selected_policy(controller).center_reversals
  cs = SimpleNamespace(vEgo=17., steeringAngleDeg=0., steeringPressed=False)
  params = log.VehicleParameters.new_message()
  for request in (.12, -.12, .12):
    for _ in range(150):
      controller.update(True, cs, vm, params, False, request / cs.vEgo**2, False, .37)
  assert guard.blend > .9
  setattr(cs, interrupt, True)
  controller.update(interrupt != "inactive", cs, vm, params, False, .12 / cs.vEgo**2, False, .37)
  assert guard.blend == 0.
  assert guard.side == 0
