from dataclasses import replace
from unittest.mock import patch

import numpy as np
import pytest

from opendbc.car.volkswagen.interface import CarInterface
from opendbc.car.volkswagen.values import CAR
from openpilot.starpilot.car.volkswagen.model_smoothing import CH3_SHA256, CHRONOS_SHA256, ControlSmoothing
from openpilot.starpilot.car.volkswagen.torque_response import ChronosTorqueResponse
from openpilot.starpilot.models.chronos_plan import CHRONOS_RELEASES
from openpilot.starpilot.models.status import ModelLoad, ModelVariant


@pytest.mark.parametrize('veto', ('none', 'pid', 'automatic', 'stock', 'untagged', 'fallback', 'big', 'hash', 'newer_release',
                                     'early', 'old', 'future', 'restarted'))
def test_chronos_tune_requires_exact_golf_and_current_model(veto):
  fingerprint = {b: {} for b in range(8)}
  fingerprint[1][0xFD] = 8
  if veto == 'automatic':
    fingerprint[0][0xAD] = 8
  cp = CarInterface.get_params(CAR.VOLKSWAGEN_GOLF_MK7, fingerprint, [], veto != 'stock', False, False)
  if veto != 'pid':
    cp.lateralTuning.init('torque')
  if veto != 'untagged':
    cp.alternativeExperience = 32
    cp.safetyConfigs[-1].safetyParam |= 24 if veto != 'automatic' else 8
  owner = ControlSmoothing(cp)
  load = ModelLoad(42, 123, 1_000_000_000, 'chronos', ModelVariant.SMALL, CHRONOS_SHA256)
  if veto in ('fallback', 'big', 'hash', 'newer_release'):
    edit = {'fallback': {'fallback_reason': 'selected-load-failed'}, 'big': {'variant': ModelVariant.CHESTNUT},
            'hash': {'artifact_sha256': '0'*64},
            'newer_release': {'model_id': 'chronos-1-1', 'artifact_sha256': CHRONOS_RELEASES['chronos-1-1'].sha256}}[veto]
    load = replace(load, **edit)
  model_ns = {'early': 999_999_999, 'old': 1_874_999_999, 'future': 2_000_000_001}.get(veto, 1_980_000_000)
  module = 'openpilot.starpilot.car.volkswagen.model_smoothing'
  with (patch(f'{module}.read_receipt', return_value=load),
        patch(f'{module}.process_start_ticks', return_value=124 if veto == 'restarted' else 123)):
    assert owner.seconds(model_ns, 2_000_000_000) == 0.
    assert owner.chronos_active == (veto == 'none')
    assert not owner.ch3_active

  ch3 = replace(load, model_id='ch3', artifact_sha256=load.artifact_sha256 if veto in ('hash', 'newer_release') else CH3_SHA256)
  with patch('openpilot.starpilot.car.volkswagen.model_smoothing.read_receipt', return_value=ch3), \
       patch('openpilot.starpilot.car.volkswagen.model_smoothing.process_start_ticks', return_value=(124 if veto == 'restarted' else 123)):
    owner = ControlSmoothing(cp)
    assert owner.seconds(model_ns, 2_000_000_000) == 0.
    assert owner.ch3_active == (veto == 'none')
    assert not owner.chronos_active
    owner.seconds(0, 2_010_000_000)
    assert not owner.ch3_active


def test_curb_speed_and_resets_are_neutral():
  tune = ChronosTorqueResponse(.01)
  for step in range(300):
    signal = np.sin(step * .08)
    assert tune.correction(8.6, signal, signal, 1.8, .27, signal) == 0.
  tune.reset()
  assert tune.correction(17.8, 1.6, -.2, 1.8, .27, 0.) == 0.


def test_correction_is_bounded_and_steady_feedback_has_unity_gain():
  tune = ChronosTorqueResponse(.01)
  for step in range(500):
    assert abs(tune.correction(17.8, 1. + np.sin(step * .04), np.cos(step * .15), 1.8, .27, 0.)) <= .45
  for _ in range(500):
    residual = tune.correction(17.8, 1., 0., 1.8, .27, 0.)
  assert abs(residual) < 1e-6
  tune.reset()
  assert tune.correction(17.8, 1., 0., 1.8, .27, 0.) == 0.


def test_standard_torque_uses_correction_only_in_admitted_speed_range():
  from opendbc.car import structs
  from opendbc.car.vehicle_model import VehicleModel
  from openpilot.cereal import log
  from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
  from openpilot.starpilot.lateral.controller_selection import ControllerMode

  fingerprint = {bus: ({0xFD: 8} if bus == 1 else {}) for bus in range(8)}
  cp = CarInterface.get_params(CAR.VOLKSWAGEN_GOLF_MK7, fingerprint, [], True, False, False)
  CarInterface.configure_torque_tune(cp.carFingerprint, cp.lateralTuning)
  cp.alternativeExperience = 32
  cp.safetyConfigs[-1].safetyParam |= 24
  model = VehicleModel(cp)
  params = log.VehicleParameters.new_message(angleOffsetDeg=0., roll=0.)
  tuned, reference = (LatControlTorque(cp.as_reader(), CarInterface(cp), .01, controller_mode=ControllerMode.STANDARD)
                      for _ in range(2))
  tuned.chronos_active = True
  assert tuned.chronos_response is not None
  state = structs.CarState(vEgo=8.6)
  for tick in range(70):
    target = .007 + .002 * np.sin(tick / 8.)
    out = tuned.update(True, state, model, params, False, target, False, .45)[0]
    stock = reference.update(True, state, model, params, False, target, False, .45)[0]
    assert out == stock

  state.vEgo = 17.7
  differences = []
  for tick in range(180):
    target = .0018 + .0004 * np.sin(tick / 11.)
    state.steeringAngleDeg = float(np.degrees(model.get_steer_from_curvature(-.0018, state.vEgo, 0.)))
    out = tuned.update(True, state, model, params, False, target, False, .45)[0]
    stock = reference.update(True, state, model, params, False, target, False, .45)[0]
    differences.append(abs(out - stock))
    assert -1. <= out <= 1.
  assert max(differences) > .01

  state.steeringPressed = True
  tuned.update(True, state, model, params, False, .002, False, .45)
  assert tuned.chronos_response.previous_target is None

  tuned, reference = (LatControlTorque(cp.as_reader(), CarInterface(cp), .01, controller_mode=ControllerMode.STANDARD)
                      for _ in range(2))
  tuned.ch3_active = True
  state = structs.CarState(vEgo=3.)
  for controller in (tuned, reference):
    controller.update_torque_parameters(1.3356, 0., .1755)
    for _ in range(50):
      controller.update(True, state, model, params, False, .006, False, .46)
  for veto in (None, 'steeringPressed', 'brakePressed', 'leftBlinker', 'rightBlinker', 'limited'):
    state = structs.CarState(vEgo=3.)
    if veto and veto != 'limited':
      setattr(state, veto, True)
    out, stock = (controller.update(True, state, model, params, True, -.006, veto == 'limited', .46)[0]
                  for controller in (tuned, reference))
    if veto:
      assert out == stock
    else:
      assert 0.5 <= out / stock < 1.


def test_ch3_low_speed_only_eases_a_late_command():
  from openpilot.starpilot.car.volkswagen.torque_response import unwind_low_speed

  for sign in (-1., 1.):
    for output, expected in ((.01, .002), (.3, .06), (1.3, .95)):
      eased = sign * unwind_low_speed(sign * output, 3., .08 * sign, -.04 * sign, 30.)
      assert eased == pytest.approx(expected)
      assert 0. < eased < output
      assert output - eased <= .350001
    for speed, delayed, target in ((2.3, .08, -.04), (3.7, .08, -.04), (3., .08, .03), (3., .08, .08),
                                   (3., -.08, .04), (3., .16, -.04)):
      assert unwind_low_speed(sign, speed, delayed * sign, target * sign, 30.) == sign

    # Half weight at each speed ramp and halfway through the curvature-change ramp.
    for speed in (2.55, 3., 3.5):
      delta = (.007 if speed == 3. else .009) * speed**2
      eased = unwind_low_speed(sign, speed, sign * delta, 0., 30.)
      assert sign * eased == pytest.approx(.825)
