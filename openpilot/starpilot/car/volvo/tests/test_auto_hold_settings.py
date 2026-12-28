from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from opendbc.car.volvo.interface import CarInterface
from opendbc.car.volvo.values import CAR, CarControllerParams
from openpilot.starpilot.car.volvo import auto_hold_settings as ah, vehicle_settings
from openpilot.starpilot.ui.vehicle_bool import VEHICLE_BOOL_KEYS, confirmation_question


def v40_params(alpha: bool):
  cp = CarInterface.get_non_essential_params(CAR.VOLVO_V40)
  return CarInterface._get_params(cp, CAR.VOLVO_V40, {0: {}, 1: {}, 2: {}}, [], alpha, False, False)


class Owner:
  def __init__(self, cp, parked=True):
    self.cp, self.parked = cp, parked
    self.params = None

  def vehicle_params(self):
    return self.cp

  def vehicle_fingerprint(self):
    return str(self.cp.carFingerprint)

  def authority(self, name):
    return name == 'parked_preferences' and self.parked


@dataclass
class Request:
  value: str
  capability: object
  vehicle_fingerprint: str
  expected: bytes | None = None
  confirmation: bool = True
  dependencies: tuple = ()
  key: str = ah.KEY


@pytest.fixture
def flag(monkeypatch, tmp_path):
  monkeypatch.setattr(ah, 'read_selection', lambda params: SimpleNamespace(readable=True, valid=True, raw=b'v40'))
  path = tmp_path / 'volvo_c1_auto_hold'
  monkeypatch.setattr(ah.enabled, '__defaults__', (str(path),))
  monkeypatch.setattr(ah.apply, '__defaults__', (str(path),))
  return path


def turn(o, value, expected=None):
  return ah.apply(o, Request(value, ah.capability(o), o.vehicle_fingerprint(), expected))


def test_its_own_flag_file_off_by_default():
  assert ah.FLAG == CarControllerParams.C1_AUTO_HOLD_FLAG == "/data/volvo_c1_auto_hold"
  assert ah.FLAG not in CarControllerParams.C1_ALPHA_LONG_CORE  # a standalone toggle, not part of the core
  assert ah.KEY in vehicle_settings.KEYS and ah.KEY in VEHICLE_BOOL_KEYS
  assert 'brake' in confirmation_question(SimpleNamespace(key=ah.KEY, value='On'))


def test_the_text_states_the_hold_limit_and_the_warning():
  # handoff 0.70: the car's own hold limit (route a4: 251.4 s) and the 200 s alert, on the row and in the On question
  for text in (ah.DESCRIPTION, confirmation_question(SimpleNamespace(key=ah.KEY, value='On'))):
    assert '0.4 s' in text and 'ACC main switch' in text and '~4 min (240-250 s)' in text and '200 s' in text
  assert 'firm' not in ah.DESCRIPTION  # the gate is the brake light, not a pressure threshold


def test_standalone_with_alpha_long(flag):
  # no other toggle needed: Alpha Longitudinal on the V40 always has the brake-test permission (param 114)
  o = Owner(v40_params(alpha=True))
  row = ah.row(o, True, ah.capability(o))
  assert row.available and row.value == 'Off'
  assert turn(o, 'On', b'0') and flag.exists()
  assert ah.row(o, True, ah.capability(o)).value == 'On'
  assert turn(o, 'Off', b'1') and not flag.exists()


def test_on_only_while_parked_off_any_time(flag):
  assert not turn(Owner(v40_params(alpha=True), parked=False), 'On') and not flag.exists()
  assert not ah.row(Owner(v40_params(alpha=True), parked=False), False, ah.capability(Owner(v40_params(alpha=True)))).available
  assert turn(Owner(v40_params(alpha=True)), 'On')
  assert turn(Owner(v40_params(alpha=True), parked=False), 'Off') and not flag.exists()


def test_unconfirmed_or_stale_requests_refused(flag):
  o = Owner(v40_params(alpha=True))
  assert not ah.apply(o, Request('On', ah.capability(o), o.vehicle_fingerprint(), confirmation=False))
  assert not ah.apply(o, Request('On', ah.capability(o), o.vehicle_fingerprint(), expected=b'1'))
  assert not ah.apply(o, Request('On', None, o.vehicle_fingerprint()))
  assert not flag.exists()


def test_no_row_without_alpha_long():
  assert ah.capability(Owner(v40_params(alpha=False))) is None
