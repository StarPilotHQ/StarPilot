from dataclasses import replace

import pytest

from opendbc.car.hyundai.interface import CarInterface as Hyundai
from opendbc.car.hyundai.values import CAR as HYUNDAI
from opendbc.car.toyota.interface import CarInterface as Toyota
from opendbc.car.toyota.values import CAR as TOYOTA
from openpilot.common.params import Params
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
from openpilot.starpilot.ui.feature_settings_state import FeaturePage, row_change


def switch(owner):
  state = owner.snapshot(FeaturePage.VEHICLE, parked=True, system_long=True, lateral_context=True, metric=False)
  return next((row for row in state.rows if row.key == "NavAutoDrive"), None)


def make(cp, tmp_path):
  params = Params(str(tmp_path))
  return params, FeatureSettingsOwner(params, lambda group: True, vehicle_fingerprint=lambda: cp.carFingerprint, vehicle_params=lambda: cp)


@pytest.mark.parametrize("cp", [Toyota.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2),
                                Hyundai.get_non_essential_params(HYUNDAI.HYUNDAI_IONIQ_5)], ids=["corolla", "ioniq5"])
def test_every_car_openpilot_steers_gets_the_switch_off_by_default(cp, tmp_path):
  params, owner = make(cp, tmp_path)
  row = switch(owner)
  assert (row.label, row.value, row.available) == ("Nav Auto Drive", "Off", True)
  change = row_change(row)
  assert change is not None and not owner.apply(change)
  assert owner.apply(replace(change, confirmation=True))
  assert params.get_bool("NavAutoDrive")
  assert switch(owner).value == "On"


def test_a_car_openpilot_does_not_steer_has_no_switch(tmp_path):
  cp = Toyota.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2)
  cp.dashcamOnly = True
  params, owner = make(cp, tmp_path)
  assert switch(owner) is None
  other = Toyota.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2)
  change = replace(row_change(switch(make(other, tmp_path)[1])), confirmation=True)
  assert not owner.apply(change)
  assert not params.get_bool("NavAutoDrive")
