from dataclasses import replace

import pytest

from opendbc.car.hyundai.interface import CarInterface as Hyundai
from opendbc.car.hyundai.values import CAR as HYUNDAI
from opendbc.car.toyota.interface import CarInterface as Toyota
from opendbc.car.toyota.values import CAR as TOYOTA
from openpilot.common.params import Params
from openpilot.starpilot.navigation import nav_head_channel, nav_model_feed
from openpilot.starpilot.navigation.intent import TurnIntent
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
from openpilot.starpilot.ui.feature_settings_state import FeaturePage, row_change

NOW = 1_000_000_000


def make(cp, tmp_path):
  params = Params(str(tmp_path))
  return params, FeatureSettingsOwner(params, lambda group: True, vehicle_fingerprint=lambda: cp.carFingerprint, vehicle_params=lambda: cp)


def rows(owner, page=FeaturePage.VEHICLE):
  return owner.snapshot(page, parked=True, system_long=True, lateral_context=True, metric=False).rows


def navigation_rows(owner):
  return [row for row in rows(owner) if "Nav" in row.key or "nav" in row.label.lower()]


@pytest.mark.parametrize("cp", [Toyota.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2),
                                Hyundai.get_non_essential_params(HYUNDAI.HYUNDAI_IONIQ_5)], ids=["corolla", "ioniq5"])
def test_one_switch_off_by_default_turns_all_of_it_on(cp, tmp_path):
  params, owner = make(cp, tmp_path)
  assert any(row.page == FeaturePage.VEHICLE for row in rows(owner, FeaturePage.HUB))
  switch, = navigation_rows(owner)
  assert (switch.label, switch.value, switch.available) == ("Experimental Navigation", "Off", True)
  assert not nav_model_feed.enabled(params) and not TurnIntent(params, cp).auto_drive.sample(NOW)
  change = row_change(switch)
  assert change is not None and not owner.apply(change)
  assert owner.apply(replace(change, confirmation=True))
  assert nav_model_feed.enabled(params) and TurnIntent(params, cp).auto_drive.sample(NOW)
  switch, = navigation_rows(owner)
  assert switch.value == "On"


def test_the_removed_switches_turn_nothing_on(tmp_path, monkeypatch):
  monkeypatch.delenv("NAV_HEAD_DISPLAY", raising=False)
  cp = Toyota.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2)
  params, owner = make(cp, tmp_path)
  for key in ("NavModelInputs", "NavHeadDisplay"):
    params.put_bool(key, True, block=True)
  switch, = navigation_rows(owner)
  assert switch.value == "Off"
  assert not nav_model_feed.enabled(params) and not nav_head_channel.enabled(params)
  assert not TurnIntent(params, cp).auto_drive.sample(NOW)


def test_a_car_openpilot_does_not_steer_has_no_switch(tmp_path):
  cp = Toyota.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2)
  cp.dashcamOnly = True
  params, owner = make(cp, tmp_path)
  assert navigation_rows(owner) == []
  other = Toyota.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2)
  change = replace(row_change(navigation_rows(make(other, tmp_path)[1])[0]), confirmation=True)
  assert not owner.apply(change)
  assert not params.get_bool("NavAutoDrive")


def test_galaxy_says_each_thing_once(tmp_path):
  from openpilot.starpilot.galaxy.settings import _projection
  cp = Toyota.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2)
  switch, = navigation_rows(make(cp, tmp_path)[1])
  text = _projection(switch)["reason"]
  sentences = [part.strip() for part in text.split(".") if part.strip()]
  assert len(sentences) == len(set(sentences)) == 3, text


def test_the_comma_says_where_to_finish_setup():
  from types import SimpleNamespace as NS
  from openpilot.starpilot.ui.vehicle_bool import confirmation_question
  assert "Finish setup in Galaxy" in confirmation_question(NS(key="NavAutoDrive", value="On"))
  assert "Galaxy" not in confirmation_question(NS(key="NavAutoDrive", value="Off"))
