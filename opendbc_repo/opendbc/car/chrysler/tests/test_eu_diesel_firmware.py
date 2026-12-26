"""Recorded ECU identity for the EU 2019 Grand Cherokee, opendbc issue 4101."""
import pytest

from opendbc.car import structs
from opendbc.car.chrysler.interface import CarInterface
from opendbc.car.chrysler.values import CAR, ChryslerFlags, ChryslerSafetyFlags
from opendbc.car.fingerprints import FW_VERSIONS
from opendbc.car.fw_versions import match_fw_to_car

Ecu = structs.CarParams.Ecu
RECORDED = (
  (Ecu.combinationMeter, 0x742, b'68402710AB'),
  (Ecu.srs, 0x744, b'68355363AB'),
  (Ecu.abs, 0x747, b'68408639AC'),
  (Ecu.fwdRadar, 0x753, b'04672788AA'),
  (Ecu.eps, 0x75a, b'68417281AA'),
  (Ecu.engine, 0x7e0, b'68422857AD'),
  (Ecu.transmission, 0x7e1, b'68423907AB'),
)
# Meter/TCM versions shared; engine FW lives only on the EU CRD fingerprint.
ADDED_ENGINE = b'68422857AD'
ADDED_SHARED = {b'68402710AB', b'68423907AB'}


def firmware():
  return [structs.CarParams.CarFw(ecu=ecu, address=address, fwVersion=version, brand='chrysler', bus=0)
          for ecu, address, version in RECORDED]


def test_recorded_eu_diesel_is_a_unique_exact_match():
  fw = firmware()
  assert match_fw_to_car(fw, '', allow_fuzzy=False, log=False) == (True, {CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD})
  # The route also contains unrelated cross-brand responses at the engine's neighbor.
  fw.append(structs.CarParams.CarFw(ecu=Ecu.transmission, address=0x7e1, fwVersion=b'\xf1\0\0E\x01\x01', brand='hyundai', bus=1))
  assert match_fw_to_car(fw, '', allow_fuzzy=False, log=False) == (True, {CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD})


@pytest.mark.parametrize('index', range(len(RECORDED)))
def test_unknown_firmware_still_refuses_exact_match(index):
  fw = firmware()
  fw[index].fwVersion = b'UNRECOGNIZED'
  assert match_fw_to_car(fw, '', allow_fuzzy=False, log=False) == (True, set())


@pytest.mark.parametrize('index', range(len(RECORDED)))
def test_unknown_firmware_falls_back_to_a_wk2_fuzzy_match(index):
  fw = firmware()
  fw[index].fwVersion = b'UNRECOGNIZED'
  # Only the engine FW tells the variants apart; without it the US platform is kept, as before the split.
  expected = CAR.JEEP_GRAND_CHEROKEE_2019 if RECORDED[index][0] == Ecu.engine else CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD
  assert match_fw_to_car(fw, '', log=False) == (False, {expected})


def test_wk2_fuzzy_match_needs_two_wk2_only_ecus():
  fw = [f for f in firmware() if f.ecu in (Ecu.abs, Ecu.fwdRadar, Ecu.eps)]
  assert match_fw_to_car(fw, '', log=False) == (True, set())


def test_wk2_fuzzy_match_needs_an_engine_response():
  fw = [f for f in firmware() if f.ecu != Ecu.engine]
  fw[0].fwVersion = b'UNRECOGNIZED'
  assert match_fw_to_car(fw, '', log=False) == (True, set())


def test_eu_crd_engine_fw_is_scoped_to_eu_crd_fingerprint():
  for identity, ecus in FW_VERSIONS.items():
    found_engine = {version for versions in ecus.values() for version in versions if version == ADDED_ENGINE}
    if identity == CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD:
      assert found_engine == {ADDED_ENGINE}
    else:
      assert not found_engine
    found_shared = {version for versions in ecus.values() for version in versions} & ADDED_SHARED
    if identity in (CAR.JEEP_GRAND_CHEROKEE_2019, CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD):
      assert found_shared == ADDED_SHARED
    else:
      assert not found_shared


def test_diesel_stock_acc_keeps_native_limits():
  cp = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD, {b: {} for b in range(8)}, firmware(), False, False, False)
  assert cp.pcmCruise and not cp.openpilotLongitudinalControl
  assert cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.chrysler
  assert cp.safetyConfigs[0].safetyParam == 0
  assert cp.minSteerSpeed == 17.5 and cp.lateralTuning.which() == 'pid'
  assert cp.flags & ChryslerFlags.HIGHER_MIN_STEERING_SPEED
  assert cp.carFingerprint == CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD
  assert not cp.flags & ChryslerFlags.STEERING_SPEED_BYPASS


def test_eu_crd_and_gas_load_separate_mass_and_torque_ceilings():
  from opendbc.car import STD_CARGO_KG
  from opendbc.car.chrysler.values import CarControllerParams
  from opendbc.car.chrysler.wk2.eu_crd_overland_air import CURB_KG as EU_CURB, TORQUE_MAX as EU_TQ
  from opendbc.car.chrysler.wk2.us_36_gas import CURB_KG as GAS_CURB, TORQUE_MAX as GAS_TQ
  empty = {b: {} for b in range(8)}
  diesel = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD, empty, firmware(), True, False, False)
  gasoline = CarInterface.get_params(CAR.JEEP_GRAND_CHEROKEE_2019, empty, [], True, False, False)
  assert diesel.carFingerprint == CAR.JEEP_GRAND_CHEROKEE_2019_EU_CRD
  assert gasoline.carFingerprint == CAR.JEEP_GRAND_CHEROKEE_2019
  assert diesel.mass == pytest.approx(EU_CURB + STD_CARGO_KG)
  assert gasoline.mass == pytest.approx(GAS_CURB + STD_CARGO_KG)
  assert diesel.wheelbase == gasoline.wheelbase == pytest.approx(2.915)
  assert CarControllerParams(diesel).TORQUE_MAX == EU_TQ
  assert CarControllerParams(gasoline).TORQUE_MAX == GAS_TQ
  assert diesel.alphaLongitudinalAvailable and gasoline.alphaLongitudinalAvailable
  assert diesel.openpilotLongitudinalControl and gasoline.openpilotLongitudinalControl
  assert diesel.safetyConfigs[0].safetyParam & int(ChryslerSafetyFlags.LONG_CONTROL)
  assert diesel.minSteerSpeed == gasoline.minSteerSpeed == 17.5
  assert list(diesel.lateralTuning.pid.kpV) == list(gasoline.lateralTuning.pid.kpV)
