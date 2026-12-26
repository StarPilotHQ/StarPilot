"""WK2 geometry is common; mass and torque ceiling follow the profile, not marketing names."""
import pytest
from types import SimpleNamespace

from opendbc.car.chrysler.values import CAR
from opendbc.car.chrysler.wk2 import (
  FINGERPRINTS, PROFILE_BY_FP, applies, body_dimensions, ignore_standstill,
  initial_cruise_set_allowed, line_anchor_m, line_center, long_limits_for,
  long_limits_from_profile, min_line_clearance_m, profile_for,
)
from opendbc.car.chrysler.wk2.eu_crd_overland_air import CURB_KG as EU_CURB, TORQUE_MAX as EU_TQ
from opendbc.car.chrysler.wk2.platform import LANE_WIDTH_M, LINE_MARGIN_M, MIRROR_WIDTH_M, WHEELBASE_M
from opendbc.car.chrysler.wk2.us_36_gas import CURB_KG as GAS_CURB, TORQUE_MAX as GAS_TQ


def jeep(fp=CAR.JEEP_GRAND_CHEROKEE_2019, **kw):
  base = dict(carFingerprint=fp, openpilotLongitudinalControl=True, flags=0)
  base.update(kw)
  return SimpleNamespace(**base)


def test_anchor_keeps_the_body_and_mirrors_inside_the_lane():
  center = line_anchor_m()
  half_mirror = MIRROR_WIDTH_M / 2.0
  assert center == pytest.approx(LANE_WIDTH_M / 2.0)
  assert center == pytest.approx(1.55)
  assert center >= half_mirror + LINE_MARGIN_M
  assert LANE_WIDTH_M - center >= half_mirror + LINE_MARGIN_M
  assert min_line_clearance_m() == pytest.approx(half_mirror + LINE_MARGIN_M)


def test_geometry_is_shared_mass_and_torque_follow_profile():
  assert WHEELBASE_M == pytest.approx(2.915)
  assert FINGERPRINTS == frozenset({CAR.JEEP_GRAND_CHEROKEE_2019, CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD})
  assert PROFILE_BY_FP[CAR.JEEP_GRAND_CHEROKEE_2019].curb_kg == GAS_CURB == pytest.approx(2153.0)
  assert PROFILE_BY_FP[CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD].curb_kg == EU_CURB == pytest.approx(2522.0)
  assert PROFILE_BY_FP[CAR.JEEP_GRAND_CHEROKEE_2019].torque_max == GAS_TQ == pytest.approx(353.0)
  assert PROFILE_BY_FP[CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD].torque_max == EU_TQ == pytest.approx(570.0)
  gas_lim = long_limits_from_profile(PROFILE_BY_FP[CAR.JEEP_GRAND_CHEROKEE_2019])
  crd_lim = long_limits_from_profile(PROFILE_BY_FP[CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD])
  assert gas_lim.torque_base_v == crd_lim.torque_base_v
  assert gas_lim.torque_max != crd_lim.torque_max
  assert line_center(jeep()) == line_center(jeep(CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD))
  assert body_dimensions(jeep())[0] == MIRROR_WIDTH_M
  assert profile_for(jeep(CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD)).name == "eu_crd_overland_air"
  assert long_limits_for(jeep()).torque_max == GAS_TQ
  assert not applies(None)


def test_standstill_and_initial_set_follow_alpha_long_only():
  assert ignore_standstill(jeep())
  assert ignore_standstill(jeep(CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD))
  assert initial_cruise_set_allowed(jeep())
  assert not ignore_standstill(jeep(openpilotLongitudinalControl=False))
  assert not initial_cruise_set_allowed(SimpleNamespace(carFingerprint=CAR.CHRYSLER_PACIFICA_2019_HYBRID,
                                                        openpilotLongitudinalControl=True))
