from types import SimpleNamespace
import unittest

from opendbc.car.hyundai.values import CAR
from openpilot.starpilot.car.hyundai.settings import (
  configuration_media_supported, configuration_wheel_policy, supports_long_configuration,
)


class HyundaiConfigurationSettingsTests(unittest.TestCase):
  def test_saved_ioniq6_declares_editors_without_live_authority(self):
    cp = SimpleNamespace(brand='hyundai', carFingerprint=CAR.HYUNDAI_IONIQ_6, notCar=False, passive=False,
                         dashcamOnly=False, alphaLongitudinalAvailable=False, openpilotLongitudinalControl=False,
                         pcmCruise=True)
    before = vars(cp).copy()
    self.assertTrue(supports_long_configuration(cp))
    self.assertTrue(configuration_media_supported(cp))
    policy = configuration_wheel_policy(cp)
    assert policy is not None
    self.assertFalse(policy.fixed_cruise_buttons)
    self.assertTrue(policy.distance_pause_only)
    self.assertFalse(policy.runtime_supported)
    self.assertEqual(vars(cp), before)
    cp.dashcamOnly = True
    self.assertFalse(supports_long_configuration(cp))
    self.assertFalse(configuration_media_supported(cp))
    self.assertIsNone(configuration_wheel_policy(cp))

  def test_other_identity_does_not_borrow_ioniq6_media_or_policy(self):
    cp = SimpleNamespace(brand='hyundai', carFingerprint=CAR.HYUNDAI_IONIQ_5, notCar=False, passive=False,
                         dashcamOnly=False, alphaLongitudinalAvailable=True)
    self.assertTrue(supports_long_configuration(cp))
    self.assertFalse(configuration_media_supported(cp))
    self.assertIsNone(configuration_wheel_policy(cp))


def test_aeb_icon_preference(tmp_path):
  from dataclasses import replace
  from opendbc.car.hyundai import ev9_longitudinal, ioniq5pe_long_profile
  from opendbc.car.hyundai.tests.test_ioniq5pe_stock import params
  from openpilot.common.params import Params
  from openpilot.starpilot.car.hyundai.settings import AEB_ICON_KEYS, hide_aeb_off_icon, aeb_icon_key
  from openpilot.starpilot.galaxy.settings import _projection, _question
  from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
  from openpilot.starpilot.ui.feature_settings_state import FeaturePage, row_change
  from openpilot.starpilot.ui.vehicle_bool import VEHICLE_BOOL_KEYS

  saved = Params(str(tmp_path))
  current = SimpleNamespace(parked=True)
  for car, profile in ((CAR.KIA_EV9, ev9_longitudinal), (CAR.HYUNDAI_IONIQ_5_PE, ioniq5pe_long_profile)):
    stock = params(candidate=car)
    cp = profile.candidate(stock, enabled=True, is_release=False)
    assert aeb_icon_key(stock) is None
    assert not hide_aeb_off_icon(cp, saved)
    current.cp = cp
    owner = FeatureSettingsOwner(saved, lambda group: current.parked and group in ('vehicle', 'parked_preferences'),
                                 vehicle_fingerprint=lambda: current.cp.carFingerprint, vehicle_params=lambda: current.cp)
    state = owner.snapshot(FeaturePage.VEHICLE, parked=True, system_long=True, lateral_context=True, metric=False)
    row, = [r for r in state.rows if r.key in AEB_ICON_KEYS.values()]
    assert row.value == 'Off' and row.available and _projection(row)['confirm']
    req = row_change(row)
    assert req.key in VEHICLE_BOOL_KEYS and 'does not restore' in _question(row, req)
    assert not owner.apply(req)
    req = replace(req, confirmation=True)
    current.parked = False
    assert not owner.apply(req)
    current.parked = True
    assert owner.apply(req)
    assert hide_aeb_off_icon(cp, saved)
    assert not hide_aeb_off_icon(stock, saved)
    cp.safetyConfigs[0].safetyParam |= 0x8000
    assert not hide_aeb_off_icon(cp, saved)


def test_galaxy_aeb_icon_requires_explicit_confirmation(tmp_path):
  from unittest.mock import Mock
  from opendbc.car.hyundai import ev9_longitudinal
  from opendbc.car.hyundai.tests.test_ioniq5pe_stock import params
  from openpilot.common.params import Params
  from openpilot.starpilot.galaxy.settings import AuthorityContext, SettingsGateway
  from openpilot.starpilot.car.hyundai.settings import hide_aeb_off_icon

  saved = Params(str(tmp_path))
  cp = ev9_longitudinal.candidate(params(candidate=CAR.KIA_EV9), enabled=True, is_release=False)
  context = Mock()
  context.sample.return_value = AuthorityContext(True, cp, b"current-cp")
  gateway = SettingsGateway(saved, context, clock=lambda: 10)
  for enabled in (True, False):
    view = gateway.page("vehicle", "session", b"generation")
    i, = (i for i, row in enumerate(view["rows"]) if row["label"] == "Hide AEB Off Icon")
    assert view["rows"][i]["confirm"]
    pending = gateway.preview(view["view"], i, 0, "session", b"generation")
    if enabled:
      assert "AEB remains disabled" in pending["question"]
    assert hide_aeb_off_icon(cp, saved) != enabled
    assert gateway.confirm(pending["intent"], "session", b"generation")
    assert hide_aeb_off_icon(cp, saved) == enabled


def test_stinger_aeb_icon_preference(tmp_path):
  from dataclasses import replace
  from opendbc.car import gen_empty_fingerprint
  from opendbc.car.hyundai.interface import CarInterface
  from openpilot.common.params import Params, ParamKeyFlag
  from openpilot.starpilot.car.hyundai.settings import aeb_icon_key, hide_aeb_off_icon
  from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
  from openpilot.starpilot.ui.feature_settings_state import FeaturePage, row_change

  stock, cp = (CarInterface.get_params(CAR.KIA_STINGER_2022, gen_empty_fingerprint(), [], long, False, False)
               for long in (False, True))
  assert aeb_icon_key(stock) is None and aeb_icon_key(cp) == "StingerHideAebOffIcon"
  saved = Params(str(tmp_path))
  owner = FeatureSettingsOwner(saved, lambda group: True, vehicle_fingerprint=lambda: cp.carFingerprint,
                               vehicle_params=lambda: cp)
  state = owner.snapshot(FeaturePage.VEHICLE, parked=True, system_long=True, lateral_context=True, metric=False)
  row, = [r for r in state.rows if r.key == aeb_icon_key(cp)]
  assert row.value == "Off" and not hide_aeb_off_icon(cp, saved)
  assert owner.apply(replace(row_change(row), confirmation=True))
  # the choice must survive the manager start that applies it (unregistered keys are deleted there)
  saved.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  assert hide_aeb_off_icon(cp, saved)


def test_aeb_icon_keys_survive_manager_start(tmp_path):
  from openpilot.common.params import Params, ParamKeyFlag
  from openpilot.starpilot.car.hyundai.settings import AEB_ICON_KEYS

  saved = Params(str(tmp_path))
  for key in AEB_ICON_KEYS.values():
    with open(saved.get_param_path(key), "wb") as f:
      f.write(b"1")
  saved.clear_all(ParamKeyFlag.CLEAR_ON_MANAGER_START)
  assert all(saved.get_bool(key) for key in AEB_ICON_KEYS.values())
