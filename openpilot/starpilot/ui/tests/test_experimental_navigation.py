from dataclasses import replace

import pytest

from opendbc.car.hyundai.interface import CarInterface as Hyundai
from opendbc.car.hyundai.values import CAR as HYUNDAI
from opendbc.car.toyota.interface import CarInterface as Toyota
from opendbc.car.toyota.values import CAR as TOYOTA
from openpilot.common.params import Params
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
from openpilot.starpilot.ui.feature_settings_state import FeaturePage, row_change


@pytest.mark.parametrize("cp", [Toyota.get_non_essential_params(TOYOTA.TOYOTA_COROLLA_TSS2),
                                Hyundai.get_non_essential_params(HYUNDAI.HYUNDAI_IONIQ_5)], ids=["corolla", "ioniq5"])
def test_every_car_gets_the_switch_off_by_default(cp, tmp_path):
  params = Params(str(tmp_path))
  owner = FeatureSettingsOwner(params, lambda group: True, vehicle_fingerprint=lambda: cp.carFingerprint, vehicle_params=lambda: cp)

  def rows(page=FeaturePage.VEHICLE):
    state = owner.snapshot(page, parked=True, system_long=True, lateral_context=True, metric=False)
    return state.rows

  def shown():
    return {row.key: row for row in rows() if row.key in ("NavModelInputs", "NavModelTurnCommand")}

  assert any(row.page == FeaturePage.VEHICLE for row in rows(FeaturePage.HUB))
  assert list(shown()) == ["NavModelInputs"]
  switch = shown()["NavModelInputs"]
  assert (switch.label, switch.value, switch.available) == ("Experimental Navigation", "Off", True)
  change = row_change(switch)
  assert change is not None and owner.apply(replace(change, confirmation=True))
  assert params.get_bool("NavModelInputs")
  assert list(shown()) == ["NavModelInputs", "NavModelTurnCommand"]
