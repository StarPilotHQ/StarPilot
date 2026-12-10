import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from opendbc.car import structs
from opendbc.car.hyundai.values import CAR
from openpilot.starpilot.car.hyundai import kona_radar_test as radar


DONGLE = b"865123cc70ba9f7b"


def params_at(tmp_path, *, saved=None, device=DONGLE):
  if saved is not None:
    (tmp_path / radar.KEY).write_bytes(saved)
  (tmp_path / 'DongleId').write_bytes(device)
  return SimpleNamespace(get_param_path=lambda key: tmp_path / key)


def owner_for(params, cp):
  return SimpleNamespace(params=params, _galaxy=lambda: True, vehicle_params=lambda: cp,
                         authority=lambda group: group == 'parked_preferences',
                         vehicle_fingerprint=lambda: str(cp.carFingerprint))


def kona_cp():
  return structs.CarParams.new_message(
    carFingerprint=CAR.HYUNDAI_KONA_EV, fingerprintSource='fw', openpilotLongitudinalControl=True,
    carFw=[{'ecu': 'fwdRadar', 'address': 0x7d0, 'fwVersion': radar._RADAR_FW}],
    safetyConfigs=[{'safetyModel': 'hyundai', 'safetyParam': 0x45}],
  )


@pytest.mark.parametrize(('saved', 'device', 'expected'), (
  (None, DONGLE, False), (b'0', DONGLE, False), (b'1', DONGLE, True),
  (b'1\n', DONGLE, False), (b'1', b'another device', False),
))
def test_capture_is_off_unless_the_exact_device_opts_in(tmp_path, saved, device, expected):
  assert radar.capture_requested(params_at(tmp_path, saved=saved, device=device)) == expected


@pytest.mark.parametrize('fingerprint', (CAR.HYUNDAI_KONA_EV, 'mock'))
def test_capture_forces_no_output_even_if_isolation_changes_fingerprint(fingerprint):
  cp = kona_cp()
  cp.carFingerprint = fingerprint
  capture = radar.prepare_capture(cp)
  assert capture.passive and capture.dashcamOnly and capture.pcmCruise
  assert not capture.openpilotLongitudinalControl
  assert [(str(cfg.safetyModel), cfg.safetyParam) for cfg in capture.safetyConfigs] == [('noOutput', 0)]


def test_only_exact_factory_firmware_can_enable_capture(tmp_path):
  params = params_at(tmp_path)
  cp = kona_cp()
  assert radar.eligible(params, cp)
  assert radar.capability(owner_for(params, cp))
  cp.carFw[0].fwVersion = b'other radar'
  assert not radar.eligible(params, cp)
  assert radar.capability(owner_for(params, cp)) is None


def test_capture_can_be_turned_off_after_fingerprint_changes(tmp_path):
  params = params_at(tmp_path, saved=b'1')
  cp = structs.CarParams.new_message(carFingerprint='mock', dashcamOnly=True)
  owner = owner_for(params, cp)
  request = SimpleNamespace(confirmation=True, value='On', dependencies=(),
                            capability=radar.capability(owner), vehicle_fingerprint='mock', expected=b'1')
  assert request.capability is not None
  assert not radar.apply(owner, request)
  request.value = 'Off'
  assert radar.apply(owner, request)
  assert not radar.capture_requested(params)


def test_card_capture_skips_actuation_but_publishes_radar():
  path = Path(__file__).resolve().parents[4] / 'selfdrive/car/card.py'
  tree = ast.parse(path.read_text())
  card = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Car')
  step = next(n for n in card.body if isinstance(n, ast.FunctionDef) and n.name == '_step')
  namespace: dict = {'EventName': SimpleNamespace(selfdriveInitializing=1)}
  exec(compile(ast.Module(body=[step], type_ignores=[]), str(path), 'exec'), namespace)
  called = []
  state = object()
  raw_can = object()
  sm = {'onroadEvents': [], 'carControl': object()}
  class Messages(dict):
    seen = {'onroadEvents': True}

  real_step = namespace['_step']

  def forbidden_actuation(*args, **kwargs):
    raise AssertionError('capture entered actuation')

  card_fixture = SimpleNamespace(
    kona_radar_capture=True, CP=radar.prepare_capture(kona_cp()), sm=Messages(sm),
    vehicle_startup=SimpleNamespace(owner=None), ioniq6_startup_keepalive=lambda: False,
    _deferred_radar_can=raw_can, state_update=lambda **kwargs: (state, None),
    state_publish=lambda cs, rd: called.append(('state', cs)),
    controls_update=forbidden_actuation,
    radar_update=lambda can: can, radar_publish=lambda data: called.append(('radar', data)),
  )
  real_step(card_fixture)
  assert called == [('state', state), ('radar', raw_can)]
  assert card_fixture.CS_prev is state
