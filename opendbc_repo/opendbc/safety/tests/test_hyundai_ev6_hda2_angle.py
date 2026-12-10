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

  def test_aol_retains_physical_latch_through_braking_and_cancel(self):
    self.safety.init_tests()
    self.safety.set_alternative_experience(32)
    self.assertEqual(self.safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, self.DEFAULT_PARAM), 0)
    self.safety.set_timer(self.now)
    self.safety.set_aol_test_heartbeat(True)
    self.safety.aol_set_host_request(1)
    self.assertEqual(self.safety.aol_get_permission_mask(), 0)
    self.assertFalse(self.safety.safety_tx_hook(self.frame()))
    self.feed(cruise=False, measured=3.0)
    self.feed(cruise=False, measured=3.0)
    pressed = self.packer.make_can_msg('CRUISE_BUTTONS', 1, {'LDA_BTN': 1})
    released = self.packer.make_can_msg('CRUISE_BUTTONS', 1, {})
    self.assertTrue(self.safety.safety_rx_hook(self.packet(pressed)))
    self.assertTrue(self.safety.safety_rx_hook(self.packet(released)))
    self.safety.aol_set_host_request(3)
    self.assertEqual(self.safety.aol_get_permission_mask(), 1)
    self.assertTrue(self.safety.safety_tx_hook(self.frame(angle=3.0)))
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x110), -1)

    self.feed(cruise=False, brake=True, measured=3.0)
    cancel = self.packer.make_can_msg('CRUISE_BUTTONS', 1, {'CRUISE_BUTTONS': 4})
    self.assertTrue(self.safety.safety_rx_hook(self.packet(cancel)))
    self.assertFalse(self.safety.get_controls_allowed())
    self.assertEqual(self.safety.aol_get_permission_mask(), 1)
    self.assertTrue(self.safety.safety_tx_hook(self.frame(1, angle=3.0)))
    for name in ('SCC_CONTROL', 'LFA_ALT'):
      frame = self.packer.make_can_msg(name, 1, {})
      self.assertFalse(self.safety.safety_tx_hook(self.packet(frame)))

    self.feed(cruise=False, fault=1, measured=3.0)
    self.assertEqual(self.safety.aol_get_permission_mask(), 0)
    self.assertFalse(self.safety.safety_tx_hook(self.frame(2, angle=3.0)))
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x110), 0)
    self.feed(cruise=False, measured=3.0)
    self.assertEqual(self.safety.aol_get_permission_mask(), 1)
    self.assertTrue(self.safety.safety_tx_hook(self.frame(2, angle=3.0)))
    self.safety.aol_set_host_request(0)
    self.assertEqual(self.safety.aol_get_permission_mask(), 0)
    self.assertEqual(self.safety.safety_fwd_hook(2, 0x110), 0)
