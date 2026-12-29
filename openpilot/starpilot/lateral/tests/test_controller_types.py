"""Explicit controller choices reach startup without changing vehicle authority."""
import json
from dataclasses import replace
from unittest.mock import patch

import pytest

from opendbc.car import DT_CTRL
from opendbc.car.car_helpers import interfaces
from openpilot.common.params import Params
from openpilot.selfdrive.controls.lib.lateral_controller_factory import create_lateral_controller
from openpilot.starpilot.lateral.controller_selection import (
  DOCUMENT_KEY, ControllerMode, parse_document, prepare_controller, replace_mode,
  selection_from_bytes, torque_choice_cp,
)
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
from openpilot.starpilot.ui.feature_settings_state import FeatureSettingsRequest
from openpilot.starpilot.vehicle_preferences import VehicleStartupPreferences

PID_CARS = ('CHRYSLER_PACIFICA_2018_HYBRID', 'CHRYSLER_PACIFICA_2019_HYBRID',
            'HONDA_CIVIC', 'VOLKSWAGEN_GOLF_MK7')


def factory(identity):
  return interfaces[identity].get_non_essential_params(identity)


@pytest.mark.parametrize('identity', PID_CARS)
@pytest.mark.parametrize('mode', list(ControllerMode))
def test_explicit_choice_selects_real_controller_and_preserves_authority(identity, mode):
  cp = factory(identity)
  assert cp.lateralTuning.which() == 'pid'
  baseline = cp.to_dict()
  assert torque_choice_cp(cp) is not None
  assert cp.to_dict() == baseline
  assert prepare_controller(cp, None).to_dict() == baseline
  raw = replace_mode(None, cp, mode, force_torque=True)
  prepared = VehicleStartupPreferences(controller_selection=raw).prepare(cp)
  actual = prepared.to_dict()
  actual.pop('lateralTuning')
  expected = baseline.copy()
  expected.pop('lateralTuning')
  assert actual == expected
  assert prepared.lateralTuning.which() == 'torque'
  selection = selection_from_bytes(prepared, raw)
  ci = interfaces[identity](prepared)
  controller = create_lateral_controller(prepared.as_reader(), ci, DT_CTRL, mode=selection.mode)
  assert type(controller).__name__ == 'LatControlTorque'
  assert (controller.starpilot_extension is not None) == (mode == ControllerMode.STARPILOT)
  assert controller.torque_params.to_dict() == prepared.lateralTuning.torque.to_dict()
  restored_raw = replace_mode(raw, prepared, ControllerMode.STANDARD)
  stock = prepare_controller(factory(identity), restored_raw)
  assert stock.to_dict() == baseline
  stock_controller = create_lateral_controller(stock.as_reader(), interfaces[identity](stock), DT_CTRL, mode=ControllerMode.STANDARD)
  assert type(stock_controller).__name__ == 'LatControlPID'


@pytest.mark.parametrize('identity', PID_CARS)
def test_developer_choice_saved_and_startup_snapshot_is_frozen(tmp_path, identity):
  cp = factory(identity)
  params = Params(str(tmp_path))
  owner = FeatureSettingsOwner(params, lambda _: True, vehicle_fingerprint=lambda: identity, vehicle_params=lambda: cp)
  state = owner.snapshot('torque/developer', parked=True, system_long=False, lateral_context=True, metric=False)
  current = next(r for r in state.rows if r.key == DOCUMENT_KEY)
  assert current.available and current.value == 'Stock Controller'
  assert current.choices == ('Stock Controller', 'Torque Controller', 'StarPilot Controller')
  frozen = VehicleStartupPreferences.read(params, enabled=True)
  request = FeatureSettingsRequest(current.key, current.source, 'Torque Controller', vehicle_fingerprint=identity,
                                  capability=current.capability, dependencies=current.dependencies)
  assert owner.apply(request)
  assert not owner.apply(request)
  assert frozen.prepare(factory(identity)).lateralTuning.which() == 'pid'
  saved = VehicleStartupPreferences.read(params, enabled=True)
  params.remove(DOCUMENT_KEY)
  assert saved.prepare(factory(identity)).lateralTuning.which() == 'torque'
  assert VehicleStartupPreferences.read(params, enabled=False).prepare(factory(identity)).lateralTuning.which() == 'pid'
  assert cp.lateralTuning.which() == 'pid'
  assert not owner.apply(replace(request, value='Invented Controller'))


@pytest.mark.parametrize('identity', PID_CARS)
def test_reader_car_params_exposes_steering_controller_in_settings(tmp_path, identity):
  cp = factory(identity).as_reader()
  assert torque_choice_cp(cp) is not None
  params = Params(str(tmp_path))
  owner = FeatureSettingsOwner(params, lambda _: True, vehicle_fingerprint=lambda: identity, vehicle_params=lambda: cp)
  for page in ('torque', 'torque/developer'):
    state = owner.snapshot(page, parked=True, system_long=False, lateral_context=True, metric=False)
    current = next(r for r in state.rows if r.key == DOCUMENT_KEY)
    assert current.available and current.value == 'Stock Controller'
    assert current.choices == ('Stock Controller', 'Torque Controller', 'StarPilot Controller')


@pytest.mark.parametrize('field,value', [('steerControlType', 'angle'), ('steerControlType', 'curvature'),
  ('brand', 'toyota'), ('notCar', True), ('passive', True), ('dashcamOnly', True), ('carFingerprint', 'UNKNOWN')])
def test_forced_choice_refuses_unsupported_configuration(field, value):
  cp = factory(PID_CARS[0])
  raw = replace_mode(None, cp, ControllerMode.STARPILOT, force_torque=True)
  setattr(cp, field, value)
  before = cp.to_dict()
  assert torque_choice_cp(cp) is None
  assert prepare_controller(cp, raw).to_dict() == before
  with pytest.raises(ValueError):
    replace_mode(None, cp, ControllerMode.STANDARD, force_torque=True)


def test_missing_calibration_unsafe_profile_and_malformed_choice_do_not_convert():
  cp = factory(PID_CARS[0])
  original = cp.to_dict()
  raw = replace_mode(None, cp, ControllerMode.STARPILOT, force_torque=True)
  with patch('opendbc.car.interfaces.CarInterfaceBase.configure_torque_tune', side_effect=KeyError('missing')):
    assert torque_choice_cp(cp) is None
    assert prepare_controller(cp, raw).to_dict() == original
  cp.safetyConfigs[0].safetyModel = 'noOutput'
  assert torque_choice_cp(cp) is None
  cp = factory(PID_CARS[0])
  for bad in (b'{}', b'x' * 4097, raw.replace(b'true', b'1'), raw.replace(b'true', b'"true"')):
    assert selection_from_bytes(cp, bad).source == 'invalid'
    assert prepare_controller(cp, bad).to_dict() == original
  document = json.loads(raw)
  del document['vehicles'][PID_CARS[0]]['forceTorque']
  legacy = json.dumps(document).encode()
  assert prepare_controller(cp, legacy).to_dict() == original
  assert prepare_controller(factory(PID_CARS[1]), raw).lateralTuning.which() == 'pid'
  assert parse_document(raw)['vehicles'][PID_CARS[0]]['forceTorque'] is True


@pytest.mark.parametrize('identity', PID_CARS[:2])
@pytest.mark.parametrize('mode', list(ControllerMode))
def test_pacifica_choice_reaches_actual_controls(identity, mode):
  import os
  from openpilot.common.prefix import OpenpilotPrefix
  from openpilot.selfdrive.controls.controlsd import Controls
  with OpenpilotPrefix(), patch.dict(os.environ, {'SIMULATION': '1', 'REPLAY': '1'}):
    params = Params()
    cp = factory(identity)
    raw = replace_mode(None, cp, mode, force_torque=True)
    params.put(DOCUMENT_KEY, json.loads(raw), block=True)
    preferences = VehicleStartupPreferences.read(params, enabled=True)
    preferences.prepare(cp)
    ci = interfaces[identity](cp)
    preferences.finalize(cp)
    preferences.configure_controller(ci)
    params.put('CarParams', cp.to_bytes(), block=True)
    controls = Controls()
    assert type(controls.LaC).__name__ == 'LatControlTorque'
    assert (controls.LaC.starpilot_extension is not None) == (mode == ControllerMode.STARPILOT)
    assert controls.CP.to_dict()['safetyConfigs'] == cp.to_dict()['safetyConfigs']


def test_every_eligible_factory_pid_can_select_and_restore():
  supported = []
  for identity in interfaces:
    cp = factory(identity)
    if cp.lateralTuning.which() != 'pid' or torque_choice_cp(cp) is None:
      continue
    before = cp.to_dict()
    raw = replace_mode(None, cp, ControllerMode.STANDARD, force_torque=True)
    prepare_controller(cp, raw)
    assert cp.lateralTuning.which() == 'torque', identity
    original = factory(identity)
    prepare_controller(original, replace_mode(raw, cp, ControllerMode.STANDARD))
    assert original.to_dict() == before, identity
    supported.append(identity)
  assert set(PID_CARS).issubset(supported)


def test_accord_11g_torque_choice_can_learn_the_strength_measured_on_the_car():
  # torqued's own fits on six alpha long drives; learning is clipped to a band around the stored value
  from openpilot.selfdrive.locationd.torqued import TorqueEstimator
  cp = factory('HONDA_ACCORD_11G')
  assert cp.lateralTuning.which() == 'pid'  # Stock Controller stays on PID
  estimator = TorqueEstimator(torque_choice_cp(cp))
  assert estimator.min_lataccel_factor < 5.66 and estimator.max_lataccel_factor > 7.16
  assert estimator.min_friction < 0.077 and estimator.max_friction > 0.09


@pytest.mark.parametrize('automatic', (False, True))
@pytest.mark.parametrize('alpha', (False, True))
def test_gateway_golf_upgrades_once_and_can_keep_stock_pid(tmp_path, automatic, alpha):
  from opendbc.car import gen_empty_fingerprint

  identity = 'VOLKSWAGEN_GOLF_MK7'
  interface = interfaces[identity]
  fingerprints = gen_empty_fingerprint()
  fingerprints[1][0xFD] = 8
  if automatic:
    fingerprints[0][0xAD] = 8

  def golf():
    return interface.get_params(identity, fingerprints, [], alpha, False, False)

  params = Params(str(tmp_path))
  cp = golf()
  factory_config = cp.to_dict()
  legacy = {'version': 1, 'vehicles': {identity: {'brand': 'volkswagen', 'mode': 'standard'}}}
  for saved in (None, json.dumps(legacy).encode()):
    torque = prepare_controller(golf(), saved)
    assert torque.lateralTuning.which() == 'torque'
    before = torque.to_dict()
    before['lateralTuning'] = factory_config['lateralTuning']
    assert before == factory_config
    choice = selection_from_bytes(torque, saved)
    assert choice.force_torque and choice.mode == ControllerMode.STANDARD
    ci = interface(torque)
    control = create_lateral_controller(torque.as_reader(), ci, DT_CTRL, mode=choice.mode)
    assert type(control).__name__ == 'LatControlTorque' and control.starpilot_extension is None

  params.put(DOCUMENT_KEY, legacy, block=True)
  owner = FeatureSettingsOwner(params, lambda _: True, vehicle_fingerprint=lambda: identity, vehicle_params=lambda: torque.as_reader())

  def row():
    state = owner.snapshot('torque/developer', parked=True, system_long=alpha, lateral_context=True, metric=False)
    return next(r for r in state.rows if r.key == DOCUMENT_KEY)

  current = row()
  assert current.value == current.default_value == 'Torque Controller'
  assert owner.apply(FeatureSettingsRequest(current.key, current.source, 'Stock Controller', vehicle_fingerprint=identity,
                                            capability=current.capability, dependencies=current.dependencies))
  current = row()
  assert current.value == 'Stock Controller' and 'Torque Controller' in current.choices
  assert parse_document(current.source)['vehicles'][identity]['forceTorque'] is False
  for _ in range(2):
    assert VehicleStartupPreferences.read(params, enabled=True).prepare(golf()).to_dict() == factory_config

  assert owner.apply(FeatureSettingsRequest(current.key, current.source, 'StarPilot Controller', vehicle_fingerprint=identity,
                                            capability=current.capability, dependencies=current.dependencies))
  other_raw = row().source
  assert parse_document(other_raw)['vehicles'][identity]['forceTorque'] is True
  assert selection_from_bytes(golf(), other_raw).mode == ControllerMode.STARPILOT
  assert VehicleStartupPreferences.read(params, enabled=False).prepare(golf()).to_dict() == factory_config
  assert prepare_controller(golf(), b'{}').to_dict() == factory_config

  fingerprints[1].clear()
  assert prepare_controller(golf(), None).lateralTuning.which() == 'pid'
  fingerprints[1][0xFD] = 8
  fingerprints[0].pop(0xAD, None)
  fingerprints[0][0x187] = 8
  assert prepare_controller(golf(), None).lateralTuning.which() == 'pid'


@pytest.mark.parametrize('identity', ('SUBARU_CROSSTREK_2018', 'SUBARU_IMPREZA'))
def test_early_subaru_defaults_to_torque_and_can_keep_stock_pid(identity):
  cp = factory(identity)
  baseline = cp.to_dict()
  legacy = json.dumps({'version': 1, 'vehicles': {identity: {'brand': 'subaru', 'mode': 'standard'}}}).encode()
  for raw in (None, legacy):
    torque = VehicleStartupPreferences(controller_selection=raw).prepare(factory(identity))
    choice = selection_from_bytes(torque.as_reader(), raw)
    assert choice.mode == ControllerMode.STANDARD and choice.force_torque
    assert torque.lateralTuning.which() == 'torque'
    actual = torque.to_dict()
    actual['lateralTuning'] = baseline['lateralTuning']
    assert actual == baseline

  saved_pid = replace_mode(legacy, torque.as_reader(), ControllerMode.STANDARD)
  assert parse_document(saved_pid)['vehicles'][identity]['forceTorque'] is False
  assert prepare_controller(factory(identity), saved_pid).to_dict() == baseline
  assert prepare_controller(factory(identity), b'{}').to_dict() == baseline


def test_subaru_torque_default_excludes_other_profiles_and_unqualified_early_cars():
  assert prepare_controller(factory('SUBARU_IMPREZA_2020'), None).lateralTuning.which() == 'pid'
  cp = factory('SUBARU_CROSSTREK_2018')
  cp.safetyConfigs[0].safetyParam = 0
  assert prepare_controller(cp, None).lateralTuning.which() == 'pid'
