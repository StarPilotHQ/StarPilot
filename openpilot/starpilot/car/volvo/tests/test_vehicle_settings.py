"""The Volvo V40 parked preferences through StarPilot 7.1.0's vehicle page: rows from vehicle_feature_rows, the confirmation
from vehicle_bool and the apply dispatch in FeatureSettingsOwner, all via the vehicle_settings registry."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from opendbc.car.volvo.interface import CarInterface
from opendbc.car.volvo.values import CAR
from openpilot.starpilot.car.volvo import auto_hold_settings, vehicle_settings
from openpilot.starpilot.ui.vehicle_bool import VEHICLE_BOOL_KEYS, confirmation_question

try:  # libparams_c is built for the device; on a dev machine without it only the registry test runs
  from openpilot.common.params import Params
  from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
  from openpilot.starpilot.ui.feature_settings_state import FeaturePage, row_change
except (OSError, ImportError):  # also msgq on a dev machine
  Params = None
needs_params = pytest.mark.skipif(Params is None, reason="libparams_c / msgq not built")

FLAG_TOGGLES = list(vehicle_settings.MODULES)


def v40_params(alpha: bool):
  cp = CarInterface.get_non_essential_params(CAR.VOLVO_V40)
  return CarInterface._get_params(cp, CAR.VOLVO_V40, {0: {}, 1: {}, 2: {}}, [], alpha, False, False)


@pytest.fixture
def flags(monkeypatch, tmp_path):
  paths = {}
  for module in FLAG_TOGGLES:
    path = str(tmp_path / module.KEY)
    paths[module.KEY] = path
    monkeypatch.setattr(module.enabled, '__defaults__', (path,))
    monkeypatch.setattr(module.apply, '__defaults__', (path,))
    if hasattr(module, 'read_selection'):
      monkeypatch.setattr(module, 'read_selection', lambda params: SimpleNamespace(readable=True, valid=True, raw=b'v40'))
  return paths


def owner_for(tmp_path, cp):
  current = SimpleNamespace(cp=cp, parked=True)
  owner = FeatureSettingsOwner(Params(str(tmp_path / 'params')), lambda group: current.parked and group in ('vehicle', 'parked_preferences'),
                               vehicle_fingerprint=lambda: current.cp.carFingerprint, vehicle_params=lambda: current.cp)
  return owner, current


def vehicle_rows(owner, current):
  state = owner.snapshot(FeaturePage.VEHICLE, parked=current.parked, system_long=True, lateral_context=True, metric=True)
  return {row.key: row for row in state.rows if row.key in vehicle_settings.KEYS}


def test_registry_keys_and_questions():
  # handoff 0.61: the longitudinal / stop-and-go rows are gone (the Alpha Longitudinal core); Auto Brake Hold stays standalone
  assert vehicle_settings.KEYS == {'VolvoC1AutoHold'}
  assert vehicle_settings.KEYS <= VEHICLE_BOOL_KEYS
  for key in vehicle_settings.KEYS:
    on = confirmation_question(SimpleNamespace(key=key, value='On'))
    off = confirmation_question(SimpleNamespace(key=key, value='Off'))
    assert on.endswith(('?', '.', ':')) and off and on != off


@needs_params
def test_every_flag_toggle_round_trips_through_the_vehicle_page(flags, tmp_path):
  owner, current = owner_for(tmp_path, v40_params(alpha=True))
  rows = vehicle_rows(owner, current)
  assert {m.KEY for m in FLAG_TOGGLES} <= set(rows)
  for module in FLAG_TOGGLES:
    row = vehicle_rows(owner, current)[module.KEY]
    assert row.available and row.value == 'Off'
    request = row_change(row)
    assert request is not None and request.key in VEHICLE_BOOL_KEYS
    assert not owner.apply(request)  # unconfirmed
    request = replace(request, confirmation=True)
    current.parked = False
    assert not owner.apply(request)  # On only while parked
    current.parked = True
    assert owner.apply(request) and module.enabled()
    row = vehicle_rows(owner, current)[module.KEY]
    assert row.value == 'On'
    current.parked = False  # Off is allowed while driving
    assert owner.apply(replace(row_change(vehicle_rows(owner, current)[module.KEY]), confirmation=True))
    assert not module.enabled()
    current.parked = True


@needs_params
def test_no_volvo_rows_without_alpha_long_or_on_other_cars(flags, tmp_path):
  owner, current = owner_for(tmp_path, v40_params(alpha=False))
  assert not ({auto_hold_settings.KEY} & set(vehicle_rows(owner, current)))
  from opendbc.car.toyota.interface import CarInterface as ToyotaInterface
  from opendbc.car.toyota.values import CAR as TOYOTA
  from opendbc.car import gen_empty_fingerprint
  current.cp = ToyotaInterface.get_params(TOYOTA.TOYOTA_COROLLA_TSS2, gen_empty_fingerprint(), [], False, False, False)
  assert not vehicle_rows(owner, current)


def test_v40_alpha_long_warning_only_for_the_v40():
  # what Alpha Longitudinal turns on for the V40 (C1_ALPHA_LONG_CORE + param 114) is spelled out before it is turned on
  w = vehicle_settings.ALPHA_LONG_WARNING
  assert '25 km/h' in w and '33 km/h' in w and 'automatic emergency braking' in w and 'Resume Assist presses Resume' in w
  on = confirmation_question(SimpleNamespace(key='AlphaLongitudinalEnabled', value='On', vehicle_fingerprint=str(CAR.VOLVO_V40)))
  assert on.endswith(w)
  off = confirmation_question(SimpleNamespace(key='AlphaLongitudinalEnabled', value='Off', vehicle_fingerprint=str(CAR.VOLVO_V40)))
  other = confirmation_question(SimpleNamespace(key='AlphaLongitudinalEnabled', value='On', vehicle_fingerprint='TOYOTA_COROLLA_TSS2'))
  assert w not in off and w not in other


def test_alpha_long_selects_the_takeover_safety_mode():
  # the core includes the takeover: Alpha Longitudinal on the V40 = param 114 (long + brake test + takeover), no flag file
  from opendbc.car.volvo.values import VolvoSafetyFlags
  cp = v40_params(alpha=True)
  assert [(str(c.safetyModel), c.safetyParam) for c in cp.safetyConfigs] == [('volvo', 114)]
  assert cp.safetyConfigs[0].safetyParam & VolvoSafetyFlags.C1_TAKEOVER
  assert v40_params(alpha=False).safetyConfigs[0].safetyParam == VolvoSafetyFlags.C1.value
