"""The host dispatcher must reach the GWM policy, or AOL is silently never armed."""
import unittest

from opendbc.car import structs
from opendbc.car.car_helpers import interfaces
from opendbc.car.gwm.values import CAR, GwmFlags
from openpilot.starpilot.aol.vehicle import native_profile_supported, policy_for


def car_params(alpha_long=True):
  fingerprint = {bus: {} for bus in range(8)}
  return interfaces[CAR.GWM_HAVAL_H6].get_params(CAR.GWM_HAVAL_H6, fingerprint, [], alpha_long, False, False)


class TestGwmAolRegistration(unittest.TestCase):
  def test_dispatch_arms_the_panda_policy(self):
    policy = policy_for(car_params())
    self.assertTrue(policy.intent_supported)
    self.assertTrue(policy.runtime_supported)
    self.assertTrue(policy.physical_stalk_owner)
    # gwm_init registers its AolSafetyPolicy only on exactly this value.
    self.assertEqual(policy.alternative_experience_addition, 32)

  def test_native_profile_is_listed(self):
    model = int(structs.CarParams.SafetyModel.gwm)
    self.assertTrue(native_profile_supported(model, int(GwmFlags.LONG_CONTROL)))

  def test_without_openpilot_longitudinal_gets_no_authority(self):
    CP = car_params()
    CP.openpilotLongitudinalControl = False
    self.assertEqual(policy_for(CP).alternative_experience_addition, 0)


if __name__ == "__main__":
  unittest.main()
