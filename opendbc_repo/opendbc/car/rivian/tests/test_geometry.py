from unittest.mock import patch

import pytest

from opendbc.car import gen_empty_fingerprint, scale_rot_inertia, scale_tire_stiffness, structs
from opendbc.car.car_helpers import get_car
from opendbc.car.rivian.values import CAR
from opendbc.car.vin import VIN_UNKNOWN


@pytest.mark.parametrize('vin,gen2,source,wheelbase', [
  ('7FCTGAAA0PN000000', False, 'fw', 3.45),
  ('7PDSGAAA0PN000000', False, 'fw', 3.08),
  ('7FCT', False, 'fw', 3.08),
  (VIN_UNKNOWN, False, 'fw', 3.08),
  ('7FCTGAAA0SN000000', True, 'fw', 3.08),
  ('7FCTGAAA0PN000000', False, 'fixed', 3.08),
])
def test_rivian_live_factory_geometry(vin, gen2, source, wheelbase):
  fp = gen_empty_fingerprint()
  if not gen2:
    fp[0][0x321] = 7
  with patch('opendbc.car.car_helpers.fingerprint',
             return_value=(CAR.RIVIAN_R1, fp, vin, [], getattr(structs.CarParams.FingerprintSource, source), True)):
    cp = get_car(lambda wait_for_one=False: [], lambda frames: None, lambda enabled: None, False, True).CP
  assert cp.wheelbase == pytest.approx(wheelbase)
  assert cp.centerToFront == pytest.approx(wheelbase * CAR.RIVIAN_R1.config.specs.centerToFrontRatio)
  assert cp.rotationalInertia == pytest.approx(scale_rot_inertia(cp.mass, wheelbase))
  assert (cp.tireStiffnessFront, cp.tireStiffnessRear) == pytest.approx(
    scale_tire_stiffness(cp.mass, wheelbase, cp.centerToFront, cp.tireStiffnessFactor))
  assert cp.safetyConfigs[0].safetyParam == 0
  assert not cp.openpilotLongitudinalControl
