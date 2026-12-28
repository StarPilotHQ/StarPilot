"""Native CAN-FD contract for the closed-course Wind VOACC profile."""

import unittest

from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.tests.test_wind_voacc_integration import PARKED_ADRV
from opendbc.car.structs import CarParams
from opendbc.safety.tests.libsafety import libsafety_py
from opendbc.safety.tests.test_hyundai_ev9_long import Ev9LongFixture


class TestWindVOACCDebug(Ev9LongFixture, unittest.TestCase):
  HEARTBEAT = (0x100, 0x500)

  def setUp(self):
    super().setUp()
    self.assertEqual(self.safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, 0x7895), 0)
    self.frames = {address: bytes.fromhex(payload)[3:] for address, (_, payload) in PARKED_ADRV.items()}
    self.frames.update({0x1E0: bytes.fromhex('02') + bytes(12),
                        0x345: bytes.fromhex('1500560000'),
                        0x38C: bytes.fromhex('f79f') + bytes(27)})

  def tearDown(self):
    self.safety.set_safety_hooks(CarParams.SafetyModel.noOutput, 0)

  def feed_wind(self, speed=0.):
    wheels = dict.fromkeys(('WHL_SpdFLVal', 'WHL_SpdFRVal', 'WHL_SpdRLVal', 'WHL_SpdRRVal'), speed)
    for _ in range(6):
      self.safety.set_timer(self.now)
      for name, values in (('ACCELERATOR', {'GEAR': 5}), ('TCS', {'DriverBraking': 0}),
                           ('WHEEL_SPEEDS', wheels), ('MDPS', {}), ('CRUISE_BUTTONS', {})):
        self.assertTrue(self.safety.safety_rx_hook(self.packet(name, 1, values)), name)
      self.now += 10_000
    self.safety.safety_tick()

  def tx(self, address, bus, *, wrong_body=False, wrong_checksum=False):
    frame = bytearray(3) + self.frames[address]
    if wrong_body:
      frame[3] ^= 1
    frame[:2] = hkg_can_fd_checksum(address, None, frame).to_bytes(2, 'little')
    if wrong_checksum:
      frame[0] ^= 1
    return self.safety.safety_tx_hook(libsafety_py.make_CANPacket(address, bus, frame))

  def test_templates_require_fresh_sources_and_exact_body_checksum_and_bus(self):
    self.assertFalse(self.tx(0x161, 1))
    self.feed_wind()
    for address in self.frames:
      buses = (0, 2) if address in self.HEARTBEAT else (1,)
      for bus in (0, 1, 2):
        with self.subTest(address=hex(address), bus=bus):
          self.assertEqual(self.tx(address, bus), bus in buses)
          if bus in buses:
            self.assertFalse(self.tx(address, bus, wrong_body=True))
            self.assertFalse(self.tx(address, bus, wrong_checksum=True))

    self.safety.set_timer(self.now + 1_000_000)
    self.safety.safety_tick()
    self.assertFalse(self.tx(0x161, 1))

  def test_heartbeat_is_denied_while_moving(self):
    self.feed_wind(speed=16.)
    for address in self.HEARTBEAT:
      for bus in (0, 2):
        self.assertFalse(self.tx(address, bus))
    self.assertTrue(self.tx(0x161, 1))


class TestWindIndependentLateral(Ev9LongFixture, unittest.TestCase):
  def setUp(self):
    super().setUp()
    self.safety.set_aol_test_heartbeat(False)
    self.safety.set_alternative_experience(32)
    self.assertEqual(self.safety.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, 0x7895), 0)
    self.safety.set_timer(self.now)

  def test_lkas_without_cruise_then_brake_cancel_and_withdrawal(self):
    from opendbc.safety.tests.test_ev9_combined_aol import CombinedFixture

    def tick(**kwargs):
      CombinedFixture.tick(self, **kwargs)

    for _ in range(6):
      tick()
    self.safety.set_aol_test_heartbeat(True)
    self.safety.aol_set_host_request(1)
    self.assertEqual(self.safety.aol_get_permission_mask(), 0)
    tick(lkas=1)
    tick()
    self.safety.aol_set_host_request(1)
    self.assertFalse(self.safety.get_controls_allowed())
    self.assertEqual(self.safety.aol_get_permission_mask(), 1)
    self.assertTrue(self.safety.safety_tx_hook(self.angle(value=.1)))
    self.assertFalse(self.safety.safety_tx_hook(CombinedFixture.scc(self, 1.)))
    for event in ({'brake': True}, {'button': 4}):
      tick(button=2)
      tick()
      self.safety.set_aol_test_heartbeat(True)
      self.safety.aol_set_host_request(3)
      self.assertEqual(self.safety.aol_get_permission_mask(), 3)
      tick(**event)
      self.assertEqual(self.safety.aol_get_permission_mask(), 1)
      self.assertFalse(self.safety.safety_tx_hook(CombinedFixture.scc(self, 1.)))
      tick()
    self.safety.aol_set_host_request(0)
    self.assertFalse(self.safety.safety_tx_hook(self.angle()))

  def test_wind_eps_faults_withdraw_steering(self):
    from opendbc.safety.tests.test_ev9_combined_aol import CombinedFixture

    for fault in range(1, 8):
      with self.subTest(fault=fault):
        self.setUp()
        for _ in range(6):
          CombinedFixture.tick(self)
        CombinedFixture.tick(self, lkas=1)
        CombinedFixture.tick(self)
        self.safety.set_aol_test_heartbeat(True)
        self.safety.aol_set_host_request(1)
        self.assertEqual(self.safety.aol_get_permission_mask(), 1)
        CombinedFixture.tick(self, fault=fault)
        self.assertEqual(self.safety.aol_get_permission_mask(), 0)
        self.assertFalse(self.safety.safety_tx_hook(self.angle()))
