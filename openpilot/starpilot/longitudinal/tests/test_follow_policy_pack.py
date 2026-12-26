"""Follow-policy pack curves, native reset, and named Close/Medium/Far shapes."""
import unittest

from openpilot.starpilot.longitudinal.profile_document import (
  CURVE_BOUNDS, FOLLOW_POLICY_ACCELERATION, FOLLOW_POLICY_BRAKING, FOLLOW_POLICY_FOLLOWING,
  FOLLOWING_PRESET_CURVES, FOLLOWING_SPEEDS_MPH, PERSONALITY_IDS, follow_policy_pack_document,
  follow_policy_pack_needed, interpolate_category_curve, native_profile_document,
  strict_profile_document,
)


MPH_TO_MS = 0.44704


class FollowPolicyPackTests(unittest.TestCase):
  def test_pack_document_is_valid_and_native_reset_is_generic(self):
    pack = follow_policy_pack_document()
    native = native_profile_document()
    self.assertIsNotNone(strict_profile_document(pack))
    self.assertIsNotNone(strict_profile_document(native))
    self.assertTrue(pack["enabled"])
    self.assertEqual(pack["selectedDecelerationProfile"], "dom_default")
    self.assertFalse(native["enabled"])
    self.assertEqual(native["selectedDecelerationProfile"], "eco")
    self.assertTrue(follow_policy_pack_needed(native))
    self.assertFalse(follow_policy_pack_needed(pack))

  def test_following_curves_rise_and_keep_personality_order(self):
    for personality, curve in FOLLOW_POLICY_FOLLOWING.items():
      self.assertEqual(len(curve), len(FOLLOWING_SPEEDS_MPH), personality)
      self.assertTrue(all(CURVE_BOUNDS["following"][0] <= value <= CURVE_BOUNDS["following"][1] for value in curve), personality)
      self.assertEqual(list(curve), sorted(curve), personality)
    for index in range(len(FOLLOWING_SPEEDS_MPH)):
      traffic, aggressive, standard, relaxed = (FOLLOW_POLICY_FOLLOWING[name][index] for name in PERSONALITY_IDS)
      self.assertLessEqual(traffic, aggressive)
      self.assertLessEqual(aggressive, standard)
      self.assertLessEqual(standard, relaxed)
      if FOLLOWING_SPEEDS_MPH[index] >= 30:
        self.assertGreaterEqual(aggressive, 0.8)

  def test_named_close_medium_far_no_longer_narrow_with_speed(self):
    for preset in ("close", "medium", "far"):
      low = interpolate_category_curve("following", 20 * MPH_TO_MS, {"preset": preset, "curve": []}, False)
      high = interpolate_category_curve("following", 70 * MPH_TO_MS, {"preset": preset, "curve": []}, False)
      self.assertGreaterEqual(high, low, preset)
      self.assertEqual(FOLLOWING_PRESET_CURVES[preset], FOLLOW_POLICY_FOLLOWING[{"close": "aggressive", "medium": "standard", "far": "relaxed"}[preset]])

  def test_acceleration_and_braking_stay_inside_editor_bounds(self):
    for personality, curve in FOLLOW_POLICY_ACCELERATION.items():
      self.assertTrue(all(CURVE_BOUNDS["acceleration"][0] <= value <= CURVE_BOUNDS["acceleration"][1] for value in curve), personality)
    for personality, curve in FOLLOW_POLICY_BRAKING.items():
      if curve is None:
        continue
      minimum = 0.35 if personality == "traffic" else CURVE_BOUNDS["braking"][0]
      self.assertTrue(all(minimum <= value <= CURVE_BOUNDS["braking"][1] for value in curve), personality)
    self.assertGreater(FOLLOW_POLICY_ACCELERATION["aggressive"][0], FOLLOW_POLICY_ACCELERATION["standard"][0])
    self.assertGreater(FOLLOW_POLICY_ACCELERATION["standard"][0], FOLLOW_POLICY_ACCELERATION["relaxed"][0])
    self.assertGreater(FOLLOW_POLICY_ACCELERATION["traffic"][0], 1.10)


if __name__ == "__main__":
  unittest.main()
