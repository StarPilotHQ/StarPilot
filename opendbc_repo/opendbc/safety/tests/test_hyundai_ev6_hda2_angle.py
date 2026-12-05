import unittest

from opendbc.car.structs import CarParams
from opendbc.safety.tests.test_hyundai_ioniq5_pe_stock import HyundaiOrdinaryAngleOwnershipChecks


class TestEv6Hda2Angle(HyundaiOrdinaryAngleOwnershipChecks, unittest.TestCase):
  DEFAULT_PARAM = 0x7891
  MEASURED_ANGLE_FIELD = 'MDPS_EstStrAnglVal'

  def test_stock_acc_and_angle_receiver_keep_ownership(self):
    self.ready()
    for name in ('SCC_CONTROL', 'LFA', 'LFA_ALT'):
      frame = self.packer.make_can_msg(name, 1, {})
      self.assertFalse(self.safety.safety_tx_hook(self.packet(frame)))
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x1a0), 0)
    self.assertEqual(self.safety.safety_fwd_hook(0, 0x1a0), 2)
    self.assertTrue(self.safety.safety_tx_hook(self.frame()))
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x110), -1)
    self.feed(cruise=False)
    self.assertEqual(self.safety.aol_get_permission_mask(), 0)
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x110), 0)
    self.assertFalse(self.safety.safety_tx_hook(self.frame(1)))

  def test_aol_experience_does_not_enable_the_stock_only_word(self):
    self.safety.init_tests()
    self.safety.set_alternative_experience(32)
    self.assertEqual(self.safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, self.DEFAULT_PARAM), 0)
    self.safety.set_timer(self.now)
    self.safety.set_aol_test_heartbeat(True)
    self.safety.aol_set_host_request(1)
    self.assertEqual(self.safety.aol_get_permission_mask(), 0)
    self.assertFalse(self.safety.safety_tx_hook(self.frame()))
