import unittest

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.chrysler.interface import CarInterface
from opendbc.car.chrysler.pacifica_eco import (
  apply_pacifica_hybrid_eco,
  clip_pacifica_hybrid_eco_mph,
  pacifica_hybrid_eco_mph,
  pacifica_hybrid_eco_supported,
)
from opendbc.car.chrysler.values import CAR, ChryslerSafetyFlags


class TestPacificaHybridEco(unittest.TestCase):
  def test_clip_bounds(self):
    self.assertEqual(clip_pacifica_hybrid_eco_mph(0), 0)
    self.assertEqual(clip_pacifica_hybrid_eco_mph(-3), 0)
    self.assertEqual(clip_pacifica_hybrid_eco_mph(1), 2)
    for v in range(2, 8):
      self.assertEqual(clip_pacifica_hybrid_eco_mph(v), v)
    self.assertEqual(clip_pacifica_hybrid_eco_mph(12), 7)
    self.assertEqual(clip_pacifica_hybrid_eco_mph("bad"), 0)

  def test_support_and_apply_scoped_to_pacifica_hybrids(self):
    for candidate, expected in (
      (CAR.CHRYSLER_PACIFICA_2018_HYBRID, True),
      (CAR.CHRYSLER_PACIFICA_2019_HYBRID, True),
      (CAR.CHRYSLER_PACIFICA_2018, False),
      (CAR.CHRYSLER_PACIFICA_2020, False),
      (CAR.RAM_1500_5TH_GEN, False),
    ):
      cp = CarInterface.get_params(candidate, gen_empty_fingerprint(), [], False, False, False)
      self.assertEqual(pacifica_hybrid_eco_supported(cp), expected, candidate)
      apply_pacifica_hybrid_eco(cp, 4)
      if expected:
        self.assertEqual(pacifica_hybrid_eco_mph(cp), 4)
        self.assertTrue(cp.safetyConfigs[0].safetyParam & ChryslerSafetyFlags.PACIFICA_HYBRID_ECO)
        apply_pacifica_hybrid_eco(cp, 0)
        self.assertEqual(pacifica_hybrid_eco_mph(cp), 0)
        self.assertFalse(cp.safetyConfigs[0].safetyParam & ChryslerSafetyFlags.PACIFICA_HYBRID_ECO)
      else:
        self.assertEqual(pacifica_hybrid_eco_mph(cp), 0)
        self.assertFalse(cp.safetyConfigs[0].safetyParam & ChryslerSafetyFlags.PACIFICA_HYBRID_ECO)

  def test_controller_sends_decel_only_when_setpoint_exceeds_cap(self):
    cp = CarInterface.get_params(CAR.CHRYSLER_PACIFICA_2019_HYBRID, gen_empty_fingerprint(), [], False, False, False)
    apply_pacifica_hybrid_eco(cp, 3)
    ci = CarInterface(cp)
    ci.CC.frame = 100
    ci.CS.out.canValid = True
    ci.CS.out.canTimeout = False
    ci.CS.out.cruiseState.enabled = True
    ci.CS.out.vEgo = 30.0 * CV.MPH_TO_MS
    ci.CS.out.cruiseState.speed = 36.0 * CV.MPH_TO_MS

    cc = structs.CarControl(latActive=True)
    _, sends = ci.CC.update(cc.as_reader(), ci.CS, 1_000_000_000)
    button_msgs = [m for m in sends if m[0] == 0x23B]
    self.assertEqual(len(button_msgs), 1)
    self.assertEqual(button_msgs[0][1][0], 0x08)  # ACC_Decel only

    # Within cap: no button press sent
    ci.CC.frame = 200
    ci.CS.out.cruiseState.speed = 32.0 * CV.MPH_TO_MS
    _, sends = ci.CC.update(cc.as_reader(), ci.CS, 2_000_000_000)
    self.assertEqual([m for m in sends if m[0] == 0x23B], [])

    # Gas pressed: no button press sent
    ci.CC.frame = 300
    ci.CS.out.cruiseState.speed = 40.0 * CV.MPH_TO_MS
    ci.CS.out.gasPressed = True
    _, sends = ci.CC.update(cc.as_reader(), ci.CS, 3_000_000_000)
    self.assertEqual([m for m in sends if m[0] == 0x23B], [])


if __name__ == "__main__":
  unittest.main()
