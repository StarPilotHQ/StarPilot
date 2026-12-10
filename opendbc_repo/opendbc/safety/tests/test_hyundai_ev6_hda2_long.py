"""EV6 2025-26 HDA II developer LONG (0x7895): PE-shaped ADAS-ECU takeover with EV6 frame contents."""
import unittest
from types import SimpleNamespace

from opendbc.can import CANPacker
from opendbc.car.structs import CarParams
from opendbc.car.hyundai import ioniq5pe_long_sender as sender
from opendbc.car.hyundai.values import CAR
from opendbc.safety.tests.libsafety import libsafety_py
from opendbc.safety.tests.test_hyundai_ev9_long import Ev9LongFixture
from opendbc.safety.tests.test_ioniq5pe_paired_native import release_safety

EV6_LONG = 0x7895
CAN = SimpleNamespace(ECAN=1, ACAN=0, CAM=2)


class EV6LongFixture:
  RELEASE_NATIVE = False
  packet = Ev9LongFixture.packet
  angle = Ev9LongFixture.angle

  def setUp(self):
    self.safety = release_safety() if self.RELEASE_NATIVE else libsafety_py.libsafety
    self.packer = CANPacker('hyundai_canfd_generated')
    self.safety.init_tests()
    self.safety.set_alternative_experience(0)
    self.assertEqual(self.safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, EV6_LONG), 0)
    self.now = 1_000_000
    self.safety.set_timer(self.now)

  def feed(self, *, measured=0.0, fault=0, gear=5, buttons=True, brake=0):
    # EV6 long measures MDPS_EstStrAnglVal (offset 16) like the stock HDA II profile; PaStrAnglVal is deliberately far away.
    self.safety.set_timer(self.now)
    entries = [('ACCELERATOR', {'GEAR': gear}), ('TCS', {'DriverBraking': brake}),
               ('WHEEL_SPEEDS', dict.fromkeys(('WHL_SpdFLVal', 'WHL_SpdFRVal', 'WHL_SpdRLVal', 'WHL_SpdRRVal'), 40.0)),
               ('MDPS', {'MDPS_EstStrAnglVal': measured, 'MDPS_PaStrAnglVal': measured + 30.0,
                         'MDPS_ADAS_AciFltSig_Lv2': fault})]
    if buttons:
      entries += [('CRUISE_BUTTONS', {'CRUISE_BUTTONS': 2}), ('CRUISE_BUTTONS', {'CRUISE_BUTTONS': 0})]
    for name, values in entries:
      self.assertTrue(self.safety.safety_rx_hook(self.packet(name, 1, values)), name)
    self.now += 10_000

  def ready(self, measured=0.0):
    for _ in range(6):
      self.feed(measured=measured)
    self.assertTrue(self.safety.safety_rx_hook(self.packet('CRUISE_BUTTONS', 1, {'ADAPTIVE_CRUISE_MAIN_BTN': 1})))
    self.assertTrue(self.safety.safety_rx_hook(self.packet('CRUISE_BUTTONS', 1, {})))
    self.feed(measured=measured)
    self.assertTrue(self.safety.get_controls_allowed())

  def tx(self, frame):
    return self.safety.safety_tx_hook(libsafety_py.make_CANPacket(frame[0], frame[2], frame[1]))


class TestEV6HDA2LongDebug(EV6LongFixture, unittest.TestCase):
  def test_engaged_direct_cb_uses_ev6_model_and_mdps_est_angle(self):
    self.ready(measured=5.0)
    # Inactive CB must equal the EstStrAnglVal measurement, not PaStrAnglVal (35 deg).
    self.assertFalse(self.safety.safety_tx_hook(self.angle(value=35.0, active=False)))
    self.assertTrue(self.safety.safety_tx_hook(self.angle(value=5.0, active=False)))
    # Active steering then rate-limits from the measured angle.
    self.assertTrue(self.safety.safety_tx_hook(self.angle(value=5.1)))
    self.assertFalse(self.safety.safety_tx_hook(self.angle(value=5.1, bus=0)))
    self.assertFalse(self.safety.safety_tx_hook(self.angle(value=5.1, bad_crc=True)))
    self.assertFalse(self.safety.safety_tx_hook(self.angle(value=9.0)))

  def test_no_actuation_without_engagement_or_with_eps_fault(self):
    for _ in range(6):
      self.feed(buttons=False)
    self.assertFalse(self.safety.get_controls_allowed())
    self.assertFalse(self.safety.safety_tx_hook(self.angle(value=.1)))
    for fault in (1, 2, 4):
      self.setUp()
      self.ready()
      self.feed(fault=fault)
      self.assertFalse(self.safety.safety_tx_hook(self.angle(value=.1)), fault)

  def test_lfa_status_frame_is_exact_stock_pattern(self):
    self.ready()
    for active in (False, True):
      self.assertTrue(self.tx(sender.create_ev6_lfa_status(self.packer, CAN, active)), active)
    pe_neutral = self.packer.make_can_msg('LFA', 1, {'LKA_OptUsmSta': 2, 'LKA_SysIndReq': 1, 'StrTqReqVal': 0, 'Damping_Gain': 100})
    self.assertFalse(self.tx(pe_neutral))
    for values in ({'LKA_SysIndReq': 2, 'ELK_SymbDisp': 1, 'StrTqReqVal': 50},
                   {'LKA_SysIndReq': 4, 'ELK_SymbDisp': 1},
                   {'LKA_SysIndReq': 1, 'ELK_SymbDisp': 1, 'LKA_SysWrn': 15}):
      self.assertFalse(self.tx(self.packer.make_can_msg('LFA', 1, values)), values)

  def test_acan_0x100_motion_is_free_and_fixed_bytes_are_exact(self):
    self.ready()
    for yaw, angle, speed, engaged in ((0., 0., 0., False), (-12.5, 250.0, 30.0, True), (3.2, -40.0, -2.5, False)):
      frames = sender.create_ev6_acan_messages(0, yaw, angle, speed, engaged)
      self.assertTrue(all(self.tx(f) for f in frames), (yaw, angle, speed, engaged))
    base = sender.create_ev6_acan_messages(1, 1.0, 2.0, 10.0, True)[0]
    for index, value in ((12, 0x00), (16, 0x00), (20, 0xA8), (20, 0x08), (22, 0x01), (10, 0x01)):
      data = bytearray(base.dat)
      data[index] = value
      from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
      data[0:2] = hkg_can_fd_checksum(0x100, None, data).to_bytes(2, 'little')
      self.assertFalse(self.tx((0x100, bytes(data), 0)), (index, hex(value)))
    bad_crc = bytearray(base.dat)
    bad_crc[0] ^= 1
    self.assertFalse(self.tx((0x100, bytes(bad_crc), 0)))
    # PE's static heartbeat is not the EV6 frame.
    self.assertFalse(self.tx(sender.create_radar_heartbeat(1, False, False)))

  def test_acan_0x500_speed_only(self):
    self.ready()
    frame = sender.create_ev6_acan_messages(0, 0., 0., 21.0, False)[1]
    self.assertEqual(frame.address, 0x500)
    self.assertTrue(self.tx(frame))
    from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
    data = bytearray(frame.dat)
    data[7] = 1
    data[0:2] = hkg_can_fd_checksum(0x500, None, data).to_bytes(2, 'little')
    self.assertFalse(self.tx((0x500, bytes(data), 0)))
    self.assertFalse(self.tx((0x500, frame.dat, 1)))

  def test_ev6_templates_are_allowed(self):
    self.ready()
    for address in (0x160, 0x1DA, 0x1EA, 0x200, 0x345, 0x1E0, 0x38C, 0x1E5):
      self.assertTrue(self.tx(sender._create_ccnc_adrv_message(CAR.KIA_EV6_2025, address, 1, 3)), hex(address))

  def test_accel_limits_and_brake(self):
    self.ready()

    def acc(accel, enabled=True):
      return sender.create_ccnc_acc_control(self.packer, CAN, enabled, accel, False, False, False, 20.0, 1, 0., 0., False, 15.)
    self.assertTrue(self.tx(acc(1.5)))
    self.assertTrue(self.tx(acc(-3.0)))
    self.feed(brake=1)
    self.assertFalse(self.safety.get_controls_allowed())
    self.assertFalse(self.tx(acc(1.0)))
    self.assertFalse(self.safety.safety_tx_hook(self.angle(value=.1)))

  def test_exact_selector(self):
    for word in (0x7894, 0x7897, 0x7995, 0x789D, 0x78B5, 0x7815, 0x5495):
      with self.subTest(word=hex(word)):
        self.safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, word)
        self.safety.set_controls_allowed(True)
        self.assertFalse(self.tx(sender.create_ev6_acan_messages(0, 0., 0., 10., False)[1]))
    self.safety.set_alternative_experience(32)
    self.safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, EV6_LONG)
    self.safety.set_controls_allowed(True)
    self.assertFalse(self.tx(sender.create_ev6_acan_messages(0, 0., 0., 10., False)[1]))

  def test_stock_hda2_word_still_has_no_long_or_cb(self):
    self.safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, 0x7891)
    self.safety.set_controls_allowed(True)
    self.assertFalse(self.safety.safety_tx_hook(self.angle(value=.1)))
    self.assertFalse(self.tx(sender.create_ev6_acan_messages(0, 0., 0., 10., False)[0]))


class TestEV6HDA2LongReleaseDenied(EV6LongFixture, unittest.TestCase):
  RELEASE_NATIVE = True

  def setUp(self):
    self.safety = release_safety()
    self.packer = CANPacker('hyundai_canfd_generated')
    self.safety.init_tests()
    self.safety.set_alternative_experience(0)
    self.safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, EV6_LONG)
    self.now = 1_000_000

  def test_release_never_admits_ev6_long(self):
    for _ in range(6):
      self.safety.set_timer(self.now)
      for name, values in (('ACCELERATOR', {'GEAR': 5}), ('TCS', {'DriverBraking': 0}),
                           ('WHEEL_SPEEDS', dict.fromkeys(('WHL_SpdFLVal', 'WHL_SpdFRVal', 'WHL_SpdRLVal', 'WHL_SpdRRVal'), 40.)),
                           ('MDPS', {'MDPS_EstStrAnglVal': 0., 'MDPS_ADAS_AciFltSig_Lv2': 0}),
                           ('CRUISE_BUTTONS', {'CRUISE_BUTTONS': 2}), ('CRUISE_BUTTONS', {'CRUISE_BUTTONS': 0})):
        self.safety.safety_rx_hook(self.packet(name, 1, values))
      self.now += 10_000
    self.assertFalse(self.safety.safety_tx_hook(self.angle(value=.1)))
    self.assertFalse(self.tx(sender.create_ev6_acan_messages(0, 0., 0., 10., False)[0]))


if __name__ == "__main__":
  unittest.main()
