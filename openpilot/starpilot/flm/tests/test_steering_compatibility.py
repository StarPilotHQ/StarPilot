"""Compatibility follows steering consumers, not unrelated platform discovery."""
from dataclasses import replace
from types import SimpleNamespace

import pytest
from openpilot.starpilot.flm.steering_compatibility import source_paths, revision
from openpilot.starpilot.flm.offroad_store import RouteScope, startup_row, NAMESPACE, KEY
from openpilot.starpilot.flm.offroad_surface import ROUTE_NAMES
from openpilot.starpilot.flm.learned_lifecycle import encode


@pytest.fixture
def closure(tmp_path):
  control = tmp_path / 'openpilot/selfdrive/controls/lib/latcontrol_torque.py'
  brand = tmp_path / 'opendbc_repo/opendbc/car/hyundai/interface.py'
  seed = [control, brand, brand.with_name('hyundaicanfd.py'),
          tmp_path / 'openpilot/starpilot/lateral/model_turn_assist.py',
          tmp_path / 'opendbc_repo/opendbc/safety/modes/hyundai_canfd.h']
  for path in seed:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('declared baseline\n')
  for path in source_paths(tmp_path, control, brand):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
      path.write_text('declared baseline\n')
  def token(native='native-one'):
    return revision(tmp_path, control, brand, ('LatControlTorque', 'HyundaiInterface'), native)
  return tmp_path, control, brand, token


@pytest.mark.parametrize('state', ['ready_for_next_drive', 'accepted_after_drive', 'retained_after_drive', 'rolled_back'])
def test_unrelated_updates_preserve_queued_accepted_and_rollback_selection(closure, state):
  root, _, _, token = closure
  before = token()
  for name in ('opendbc_repo/opendbc/car/car_helpers.py', 'opendbc_repo/opendbc/car/chrysler/discovery.py',
               'openpilot/starpilot/galaxy/server.py', 'openpilot/starpilot/flm/offroad_worker.py',
               'openpilot/starpilot/flm/route_recording.py', 'openpilot/starpilot/flm/feedback_wire.py',
               'openpilot/starpilot/aol/transport_pause.py'):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('unrelated changed implementation\n')
  assert token() == before
  scope = RouteScope('a' * 64, before, 'b' * 64, 'c' * 64, '0', 'native', 'torque')
  values = dict.fromkeys(ROUTE_NAMES, 0.)
  values['friction_threshold_mid'] = .0036
  row = {'scope': scope.document(), 'values': values, 'previous': dict.fromkeys(ROUTE_NAMES, 0.),
         'route_sha256s': ['d' * 64], 'source_start_ns': 1, 'source_end_ns': 2, 'analysis_sha256': 'e' * 64,
         'completed_wall_ns': 1794777785171179957, 'sequence': 1, 'state': state}
  store = root / KEY
  store.write_bytes(encode({'version': 3, 'profiles': {}, 'fullSurfaces': {}, NAMESPACE: {scope.key(): row}}))
  params = SimpleNamespace(get_param_path=lambda _: str(store))
  assert startup_row(params, scope) == (row, 'route_tune_loaded')
  legacy = replace(scope, controller_revision='actual-controller-registry-v2:' + 'f' * 64)
  assert startup_row(params, legacy) == (None, 'saved_tune_requires_controller_compatibility_review')


@pytest.mark.parametrize('name', [
  'openpilot/selfdrive/controls/lib/latcontrol_torque.py',
  'opendbc_repo/opendbc/car/hyundai/hyundaicanfd.py',
  'openpilot/starpilot/lateral/model_turn_assist.py',
  'opendbc_repo/opendbc/safety/modes/hyundai_canfd.h',
  'openpilot/starpilot/flm/offroad_surface.py',
  'opendbc_repo/opendbc/car/vehicle_model.py',
])
def test_relevant_controller_encoder_model_safety_and_bounds_changes_invalidate(closure, name):
  root, _, _, token = closure
  before = token()
  (root / name).write_text('relevant steering changed\n')
  assert token() != before


def test_missing_semantics_or_changed_native_cannot_reuse_identity(closure):
  root, _, _, token = closure
  assert token('native-one') != token('native-two')
  (root / 'openpilot/starpilot/flm/offroad_surface.py').unlink()
  with pytest.raises(ValueError, match='source unavailable'):
    token()


@pytest.mark.parametrize('optimized', [False, True])
@pytest.mark.parametrize('state', ['ready_for_next_drive', 'accepted_after_drive', 'retained_after_drive', 'rolled_back'])
def test_gm_card_update_loads_existing_learning_without_rewriting(tmp_path, optimized, state):
  from pathlib import Path
  from opendbc.car.car_helpers import interfaces
  from opendbc.car.gm.values import CAR
  from openpilot.common.params import Params
  from openpilot.common.prefix import OpenpilotPrefix
  from openpilot.starpilot.flm.offroad_runtime import _current_controller, configure, current_configuration
  from openpilot.starpilot.flm.runtime_adapter_registry import baseline_revision, optimized_descriptor, selected_descriptor

  with OpenpilotPrefix():
    params = Params(str(tmp_path / 'params'))
    params.put_bool('OpenpilotEnabledToggle', True, block=True)
    model = CAR.CHEVROLET_BOLT_ACC_2022_2023
    cp = interfaces[model].get_non_essential_params(model)
    cp.carVin = '1G1FZ6S07N4100001'
    scope, descriptor, numeric = current_configuration(cp, params)
    ci, controller = _current_controller(cp, params)
    alternate = optimized_descriptor(descriptor, ci, controller)
    assert alternate != descriptor
    if optimized:
      descriptor = alternate
      scope = replace(scope, controller_revision=descriptor.controller_revision, baseline_revision=baseline_revision(descriptor, numeric))
    values = dict.fromkeys(ROUTE_NAMES, 0.)
    values['friction_threshold_mid'] = .0036
    row = {'scope': scope.document(), 'values': values, 'previous': dict.fromkeys(ROUTE_NAMES, 0.),
           'route_sha256s': ['d' * 64], 'source_start_ns': 1, 'source_end_ns': 2, 'analysis_sha256': 'e' * 64,
           'completed_wall_ns': 1794777785171179957, 'sequence': 1, 'state': state}
    store = Path(params.get_param_path(KEY))
    data = encode({'version': 3, 'profiles': {}, 'fullSurfaces': {}, NAMESPACE: {scope.key(): row}})
    store.write_bytes(data)
    assert current_configuration(cp, params) == (scope, descriptor, numeric)
    effects, status = configure(cp, ci, controller, params, manual_status='not_configured')
    assert status == 'configured_pending_actual_stage'
    assert effects.scope == scope and dict(effects.values) == values
    assert selected_descriptor(cp, ci, controller) == descriptor
    params.put('AutoSteeringLearningReset', '1', block=True)
    assert configure(cp, ci, controller, params, manual_status='not_configured')[0] is None
    assert store.read_bytes() == data


def test_gm_review_does_not_alias_unreviewed_source(tmp_path):
  from pathlib import Path
  from shutil import copyfile
  from openpilot.starpilot.flm.steering_compatibility import _GM_VALUES
  root = Path(__file__).resolve().parents[4]
  control = root / 'openpilot/selfdrive/controls/lib/latcontrol_torque.py'
  brand = (root / _GM_VALUES).with_name('interface.py')
  receipt = root / 'openpilot/starpilot/flm/gm_profile_transition.json'
  for src in (*source_paths(root, control, brand), receipt):
    dest = tmp_path / src.relative_to(root)
    dest.parent.mkdir(exist_ok=True, parents=True)
    copyfile(src, dest)
  def keys():
    return {revision(tmp_path, tmp_path / control.relative_to(root), tmp_path / brand.relative_to(root),
                     ('torque', 'gm'), 'native', optimized_gm=v) for v in (False, True)}
  original = keys()
  assert len(original) == 2
  for path in (tmp_path / _GM_VALUES, tmp_path / receipt.relative_to(root), tmp_path / control.relative_to(root),
               tmp_path / 'openpilot/starpilot/flm/offroad_runtime.py'):
    before = path.read_bytes()
    path.write_bytes(before + b'changed')
    assert original.isdisjoint(keys())
    path.write_bytes(before)
