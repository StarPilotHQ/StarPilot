import pytest

from opendbc.car.gm.interface import CarInterface as GMInterface
from opendbc.car.gm.values import CAR as GM
from opendbc.car.hyundai.interface import CarInterface as HyundaiInterface
from opendbc.car.hyundai.values import CAR as HYUNDAI
from opendbc.car.toyota.interface import CarInterface as ToyotaInterface
from opendbc.car.toyota.values import CAR as TOYOTA
from openpilot.starpilot.lateral.lane_runtime import runtime_supported as lane_supported
from openpilot.starpilot.lateral.parked_runtime import runtime_supported as parked_supported
from openpilot.starpilot.longitudinal.corolla_turn_speed import supported as turn_speed_supported
from openpilot.starpilot.longitudinal.toyota_output_policy import corolla_eligible
from openpilot.starpilot.longitudinal.traffic_coast import supported as traffic_coast_supported

FINGERPRINT = {0: {}, 1: {}, 2: {}}


def _cp(interface, car):
  cp = interface.get_params(car, FINGERPRINT, [], False, False, False)
  cp.radarUnavailable = False
  cp.openpilotLongitudinalControl = True
  return cp


def _corolla_features(cp):
  return (parked_supported(cp), corolla_eligible(cp), turn_speed_supported(cp), traffic_coast_supported(cp))


def test_corolla_gets_every_corolla_feature():
  assert _corolla_features(_cp(ToyotaInterface, TOYOTA.TOYOTA_COROLLA_TSS2)) == (True,) * 4


@pytest.mark.parametrize('field', ['passive', 'dashcamOnly'])
def test_inactive_corolla_gets_none(field):
  cp = _cp(ToyotaInterface, TOYOTA.TOYOTA_COROLLA_TSS2)
  setattr(cp, field, True)
  assert not any(_corolla_features(cp))


def test_corolla_without_openpilot_long_keeps_parked_clearance_only():
  cp = _cp(ToyotaInterface, TOYOTA.TOYOTA_COROLLA_TSS2)
  cp.openpilotLongitudinalControl = False
  assert _corolla_features(cp) == (True, False, False, False)


def test_corolla_without_radar_has_no_parked_clearance():
  cp = _cp(ToyotaInterface, TOYOTA.TOYOTA_COROLLA_TSS2)
  cp.radarUnavailable = True
  assert _corolla_features(cp) == (False, True, True, True)


OTHERS = [(ToyotaInterface, TOYOTA.TOYOTA_RAV4_TSS2), (ToyotaInterface, TOYOTA.TOYOTA_CAMRY_TSS2),
          (ToyotaInterface, TOYOTA.TOYOTA_SIENNA_4TH_GEN), (GMInterface, GM.CHEVROLET_BOLT_EUV), (HyundaiInterface, HYUNDAI.HYUNDAI_IONIQ_6)]


@pytest.mark.parametrize('interface,car', OTHERS, ids=lambda v: str(v) if isinstance(v, str) else None)
def test_other_cars_get_no_corolla_features(interface, car):
  assert not any(_corolla_features(_cp(interface, car)))


@pytest.mark.parametrize('interface,car', [(ToyotaInterface, TOYOTA.TOYOTA_COROLLA_TSS2), (ToyotaInterface, TOYOTA.TOYOTA_RAV4_TSS2),
                                         (ToyotaInterface, TOYOTA.TOYOTA_CAMRY_TSS2), (HyundaiInterface, HYUNDAI.HYUNDAI_IONIQ_6)],
                         ids=lambda v: str(v) if isinstance(v, str) else None)
def test_lane_centering_with_curve_strength_follows_plain_lane_centering(interface, car):
  cp = _cp(interface, car)
  assert lane_supported(cp) is True


def test_missing_params_are_unsupported():
  assert not any(_corolla_features(None))
