import unittest

from opendbc.car import structs
from opendbc.safety.tests.libsafety import libsafety_py


class TestProfileGuards(unittest.TestCase):
  def setUp(self):
    self.safety = libsafety_py.libsafety
    self.safety.init_tests()
    self.addCleanup(self.safety.set_alternative_experience, 0)

  def test_camera_brake_rejects_unadmitted_word_and_full_table(self):
    for admitted in (False, True):
      self.assertTrue(self.safety.safety_test_gm_camera_brake_guard(admitted))

  def test_refresh_main_policy(self):
    self.safety.set_alternative_experience(32)
    for word in (0x840E, 0x8C0E):
      self.assertEqual(self.safety.set_safety_hooks(structs.CarParams.SafetyModel.hyundai, word), 0)
      self.assertTrue(self.safety.safety_test_hyundai_main_tracks())

  def test_gateway_transform_only_on_expected_bus_and_address(self):
    self.safety.set_alternative_experience(32)
    self.assertEqual(self.safety.set_safety_hooks(structs.CarParams.SafetyModel.volkswagen, 0x49), 0)
    for address, bus, expected in ((0x12B, 0, True), (0x12B, 2, False), (0x126, 0, False)):
      packet = libsafety_py.make_CANPacket(address, bus, bytes(8))
      self.assertEqual(self.safety.safety_uses_forward_transform(packet), expected)
