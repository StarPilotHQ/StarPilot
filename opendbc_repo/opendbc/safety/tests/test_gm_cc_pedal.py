import unittest

from opendbc.can import CANPacker
from opendbc.car.gm.gmcan import create_buttons, create_pedal_command, create_steering_control, create_volt_cc_pedal_command
from opendbc.car.structs import CarParams
from opendbc.safety.tests.libsafety import libsafety_py


def crc(data):
  value = 255
  for byte in reversed(data[:5]):
    value ^= byte
    for _ in range(8):
      value = ((value << 1) ^ (0xD5 if value & 128 else 0)) & 255
  return value


class TestGmCcPedal(unittest.TestCase):
  def setUp(self):
    self.configure_native(libsafety_py.libsafety)

  def configure_native(self, native):
    self.safety = native
    self.packer = CANPacker('gm_global_a_powertrain_generated')
    self.init(0xC180)

  def init(self, word):
    self.assertEqual(self.safety.set_safety_hooks(CarParams.SafetyModel.gm, word), 0)
    self.safety.init_tests()
    self.safety.set_timer(0)

  @staticmethod
  def packet(msg):
    return libsafety_py.make_CANPacket(msg[0], msg[2], msg[1])

  def rx(self, addr, data, bus=0):
    return self.safety.safety_rx_hook(libsafety_py.make_CANPacket(addr, bus, bytes(data)))

  def buttons(self, counter, button=1):
    return self.packet(create_buttons(self.packer, 0, counter, button))

  def sensor(self, counter, track1=604, track2=304, bad_crc=False):
    data = bytearray([track1 >> 8, track1 & 255, track2 >> 8, track2 & 255, counter, 0])
    data[5] = crc(data) ^ int(bad_crc)
    return data

  def feed(self, counter=0, active=False, main=True, gear=4, brake=False, tracks=(604, 304)):
    self.rx(0x184, bytes(8))
    self.rx(0x34A, bytes(5))
    self.rx(0xF1, bytes(6))
    self.rx(0x1C4, bytes(8))
    c9 = bytearray(8)
    c9[3] = 32 if main else 0
    c9[5] = int(brake)
    self.rx(0xC9, c9)
    prndl = bytearray(8)
    prndl[3] = gear
    self.rx(0x1F5, prndl)
    self.rx(0x201, self.sensor(counter, *tracks))
    stock = bytearray(8)
    stock[4] = 128 if active else 0
    self.rx(0x3D1, stock)
    self.safety.safety_rx_hook(self.buttons(counter % 4))

  def command(self, counter, fraction=.2):
    return self.packet(create_pedal_command(self.packer, fraction, counter))

  def engage(self):
    self.safety.safety_rx_hook(self.buttons(0, 2))

  def test_physical_latch_independent_from_stock_and_sensor_drop_recovery(self):
    for word in (0xC180, 0xC181):
      self.init(word)
      self.feed(active=False)
      self.assertFalse(self.safety.get_controls_allowed())
      self.engage()
      self.assertTrue(self.safety.get_controls_allowed())
      self.assertTrue(self.safety.safety_tx_hook(self.command(0)))
      self.assertFalse(self.safety.safety_tx_hook(self.command(0)))
      self.rx(0x201, self.sensor(3))  # Missed sensor counters do not revoke the independent latch.
      self.assertTrue(self.safety.get_controls_allowed())
      self.assertTrue(self.safety.safety_tx_hook(self.command(2)))
      self.rx(0x3D1, bytes(8))
      self.assertTrue(self.safety.get_controls_allowed())
      self.assertTrue(self.safety.safety_tx_hook(self.command(3)))
      self.assertFalse(self.safety.safety_tx_hook(self.command(4)))
      low = bytearray(8)
      low[3] = 6
      self.rx(0x1F5, low)
      self.assertTrue(self.safety.get_controls_allowed())
      self.assertTrue(self.safety.safety_tx_hook(self.command(0)))
      low[3] = 4
      self.rx(0x1F5, low)
      self.assertTrue(self.safety.get_controls_allowed())
      self.assertTrue(self.safety.safety_tx_hook(self.command(1)))

  def test_sensor_crc_override_and_stale_sources(self):
    self.feed()
    self.engage()
    self.rx(0x201, self.sensor(1, bad_crc=True))
    self.assertFalse(self.safety.get_controls_allowed())
    self.assertFalse(self.safety.safety_tx_hook(self.command(0)))
    self.assertTrue(self.safety.safety_tx_hook(self.command(0, 0.)))
    self.rx(0x201, self.sensor(4))
    self.engage()
    # Release then press is a genuine physical rearm edge.
    self.safety.safety_rx_hook(self.buttons(1))
    self.engage()
    self.assertTrue(self.safety.safety_tx_hook(self.command(1)))
    self.safety.set_timer(100001)
    self.assertFalse(self.safety.safety_tx_hook(self.command(2)))
    self.assertTrue(self.safety.safety_tx_hook(self.command(2, 0.)))
    self.rx(0x201, self.sensor(8, track1=900, track2=450))
    self.assertFalse(self.safety.safety_tx_hook(self.command(3)))

  def test_cancel_has_physical_credit_and_never_acceleration_buttons(self):
    self.feed(active=True)
    self.assertFalse(self.safety.get_controls_allowed())
    self.assertTrue(self.safety.safety_tx_hook(self.buttons(1, 6)))
    self.assertFalse(self.safety.safety_tx_hook(self.buttons(1, 6)))
    self.assertFalse(self.safety.safety_tx_hook(self.buttons(1, 2)))
    self.assertFalse(self.safety.safety_tx_hook(self.buttons(1, 3)))
    self.safety.set_timer(50000)
    self.safety.safety_rx_hook(self.buttons(1))
    self.assertTrue(self.safety.safety_tx_hook(self.buttons(2, 6)))
    self.safety.set_timer(100000)
    self.safety.safety_rx_hook(self.buttons(1))
    self.assertFalse(self.safety.safety_tx_hook(self.buttons(2, 6)))
    self.rx(0x3D1, bytes(8))
    self.safety.safety_rx_hook(self.buttons(2))
    self.assertFalse(self.safety.safety_tx_hook(self.buttons(3, 6)))

  def test_main_brake_gear_and_wrong_sensor_provenance(self):
    for main, gear, brake in ((False, 4, False), (True, 2, False), (True, 0, False), (True, 4, True)):
      self.init(0xC180)
      self.feed(main=main, gear=gear, brake=brake)
      self.engage()
      self.assertFalse(self.safety.safety_tx_hook(self.command(0)))
    self.init(0xC180)
    self.feed()
    self.engage()
    self.safety.set_timer(100001)
    self.rx(0x201, self.sensor(1), bus=2)
    self.rx(0x201, self.sensor(1)[:-1])
    self.assertFalse(self.safety.safety_tx_hook(self.command(0)))

  def test_topology_and_unowned_messages(self):
    for word in (0xC180, 0xC181):
      self.init(word)
      for addr, length in ((0x315, 8), (0x2CB, 5), (0x370, 6), (0x3D1, 8), (0xBD, 7), (0x1F5, 8)):
        self.assertFalse(self.safety.safety_tx_hook(libsafety_py.make_CANPacket(addr, 0, bytes(length))))
      for addr in (0x409, 0x40A):
        packet = libsafety_py.make_CANPacket(addr, 0, bytes(7))
        self.assertEqual(self.safety.safety_tx_hook(packet), word == 0xC181)
        self.assertFalse(self.safety.safety_tx_hook(libsafety_py.make_CANPacket(addr, 0, bytes([1] + [0] * 6))))

  def test_cancel_jitter_skipped_slot_and_idle_recovery(self):
    self.feed(active=True)
    self.assertTrue(self.safety.safety_tx_hook(self.buttons(1, 6)))
    self.safety.set_timer(110000)
    self.safety.safety_rx_hook(self.buttons(1))
    self.assertTrue(self.safety.safety_tx_hook(self.buttons(2, 6)))
    self.safety.set_timer(220000)
    self.safety.safety_rx_hook(self.buttons(3))  # A dropped physical neutral cannot grant fresh credit.
    self.assertFalse(self.safety.safety_tx_hook(self.buttons(0, 6)))
    self.safety.set_timer(250000)
    self.safety.safety_rx_hook(self.buttons(0))
    self.assertTrue(self.safety.safety_tx_hook(self.buttons(1, 6)))
    self.safety.set_timer(600000)
    self.feed(counter=1, active=True)
    self.assertFalse(self.safety.safety_tx_hook(self.buttons(2, 6)))
    self.safety.set_timer(650000)
    self.safety.safety_rx_hook(self.buttons(2))
    self.assertTrue(self.safety.safety_tx_hook(self.buttons(3, 6)))

  def test_aol_lateral_never_grants_pedal_longitudinal(self):
    for word in (0xC180, 0xC181):
      self.safety.set_alternative_experience(32)
      self.init(word)
      self.safety.set_aol_test_heartbeat(True)
      self.feed(active=False)
      self.safety.aol_set_host_request(1)
      self.assertEqual(self.safety.aol_get_permission_mask(), 1)
      steer = self.packet(create_steering_control(self.packer, 0, 5, 0, True))
      self.assertTrue(self.safety.safety_tx_hook(steer))
      self.assertFalse(self.safety.safety_tx_hook(self.command(0)))
      self.engage()
      self.assertFalse(self.safety.safety_tx_hook(self.command(0)))
      self.safety.aol_set_host_request(3)
      self.assertTrue(self.safety.safety_tx_hook(self.command(0)))
    self.safety.set_alternative_experience(0)

  def test_recorded_adc_tracks_and_overflow_keep_command_pair_contract(self):
    for sample in ('053502ba0164', '04e30286048f', '046c024108e3', '0279012a06f6'):
      with self.subTest(sample=sample):
        self.init(0xC180)
        self.feed()
        self.engage()
        self.assertTrue(self.safety.get_controls_allowed())
        data = bytes.fromhex(sample)
        self.assertEqual(crc(data), data[5])
        self.assertTrue(self.rx(0x201, data))
        self.assertTrue(self.safety.get_controls_allowed())
        self.assertEqual(self.safety.safety_tx_hook(self.command(1)), sample == '0279012a06f6')
    self.init(0xC180)
    self.feed()
    self.engage()
    command = create_pedal_command(self.packer, .2, 1)
    bad_pair = bytearray(command[1])
    bad_pair[2:4] = (int.from_bytes(bad_pair[2:4], "big") + 12).to_bytes(2, "big")
    bad_pair[5] = crc(bad_pair)
    self.assertFalse(self.safety.safety_tx_hook(self.packet((command[0], bytes(bad_pair), command[2]))))
    self.assertTrue(self.safety.safety_tx_hook(self.packet(command)))
    for track1, track2 in ((4096, 304), (604, 4096)):
      self.feed(counter=8 if track1 == 4096 else 9)
      self.safety.safety_rx_hook(self.buttons(1))
      self.engage()
      self.assertTrue(self.safety.get_controls_allowed())
      self.rx(0x201, self.sensor(2 if track1 == 4096 else 3, track1=track1, track2=track2))
      self.assertFalse(self.safety.get_controls_allowed())

  def volt_command(self, counter, fraction=.2):
    return self.packet(create_volt_cc_pedal_command(fraction, counter))

  def volt_pair(self, track1, track2, counter=0):
    data = bytearray([track1 >> 8, track1 & 255, track2 >> 8, track2 & 255, 0x80 | counter, 0])
    data[5] = crc(data)
    return libsafety_py.make_CANPacket(0x200, 0, bytes(data))

  def volt_feed(self, word, counter=0, *, active=True, regen=False):
    self.feed(counter=counter, active=active, tracks=(308, 604))
    if not (word & 1):
      self.rx(0xBE, bytes(6))
    self.rx(0xBD, bytes([16 if regen else 0] + [0] * 6))

  def test_volt_cc_exact_records_and_release_denial(self):
    release = self.safety.set_safety_hooks(CarParams.SafetyModel.allOutput, 0) != 0
    for index in range(8):
      word = 0xE600 + index
      with self.subTest(word=word):
        self.init(word)
        self.volt_feed(word)
        self.engage()
        self.assertEqual(self.safety.safety_tx_hook(self.volt_command(0)), not release)
        for address, length in ((0x315, 5), (0x2CB, 8), (0x370, 6), (0x2CD, 8), (0x306, 8)):
          self.assertFalse(self.safety.safety_tx_hook(libsafety_py.make_CANPacket(address, 0, bytes(length))))
        for address in (0x409, 0x40A):
          self.assertEqual(self.safety.safety_tx_hook(libsafety_py.make_CANPacket(address, 0, bytes(7))),
                           bool(index & 2) and not release)
    for word in (0xE5FF, 0xE608, 0xE60F, 0xE618, 0xE61F, 0xE6FF):
      self.init(word)
      self.feed()
      self.engage()
      self.assertFalse(self.safety.safety_tx_hook(self.volt_command(0)))

  def test_volt_cc_independent_adc_gas_threshold_and_regen(self):
    if self.safety.set_safety_hooks(CarParams.SafetyModel.allOutput, 0) != 0:
      self.skipTest("Active Volt CC interceptor profiles are DEBUG-only")
    for raw1, raw2, gas in ((0, 787, False), (0, 788, True), (308, 634, False), (308, 635, True)):
      self.init(0xE600)
      self.volt_feed(0xE600)
      self.engage()
      self.assertTrue(self.rx(0x201, self.sensor(1, raw1, raw2)))
      self.assertEqual(self.safety.safety_tx_hook(self.volt_command(0)), not gas)
    self.init(0xE601)
    self.volt_feed(0xE601, regen=True)
    self.engage()
    self.assertFalse(self.safety.safety_tx_hook(self.volt_command(0)))
    self.assertTrue(self.safety.safety_tx_hook(self.volt_command(0, 0.)))

  def test_volt_cc_stock_optional_pedal_and_gear_cannot_withdraw_cruise(self):
    for index in range(8):
      word = 0xE610 + index
      self.init(word)
      # Feed every stock-owned source, deliberately never supplying 201 or gear.
      for address, length in ((0x184, 8), (0x34A, 5), (0x1C4, 8), (0xBD, 7)):
        self.rx(address, bytes(length))
      self.rx(0xF1 if index & 1 else 0xBE, bytes(6))
      main = bytearray(8)
      main[3] = 32
      self.rx(0xC9, main)
      cruise = bytearray(8)
      cruise[4] = 128
      self.rx(0x3D1, cruise)
      self.safety.safety_rx_hook(self.buttons(0))
      self.engage()
      self.assertTrue(self.safety.get_controls_allowed())
      self.rx(0x201, self.sensor(1, 4096, 0))
      self.rx(0x1F5, bytes(8))
      self.assertTrue(self.safety.get_controls_allowed())
      self.assertFalse(self.safety.safety_tx_hook(self.volt_command(0)))
      self.safety.safety_rx_hook(self.buttons(1))
      cancel = create_buttons(self.packer, 2, 1, 6)
      self.assertTrue(self.safety.safety_tx_hook(self.packet(cancel)))
      self.assertFalse(self.safety.safety_tx_hook(self.packet(cancel)))
      self.assertFalse(self.safety.safety_tx_hook(self.buttons(1, 6)))

  def test_volt_cc_sequential_command_counter_and_source_expiry(self):
    if self.safety.set_safety_hooks(CarParams.SafetyModel.allOutput, 0) != 0:
      self.skipTest("Active Volt CC interceptor profiles are DEBUG-only")
    self.init(0xE600)
    self.volt_feed(0xE600)
    self.engage()
    self.assertTrue(self.safety.safety_tx_hook(self.volt_command(3)))
    self.assertTrue(self.safety.safety_tx_hook(self.volt_command(0)))
    self.assertFalse(self.safety.safety_tx_hook(self.volt_command(2)))
    self.assertTrue(self.safety.safety_tx_hook(self.volt_command(1)))
    self.safety.set_timer(100001)
    self.assertFalse(self.safety.safety_tx_hook(self.volt_command(2)))
    self.assertTrue(self.safety.safety_tx_hook(self.volt_command(2, 0.)))

  def test_volt_cc_command_uses_low_then_high_track_order(self):
    if self.safety.set_safety_hooks(CarParams.SafetyModel.allOutput, 0) != 0:
      self.skipTest("Active Volt CC interceptor profiles are DEBUG-only")
    # 663/333 and 1079/541 are recorded Bolt-order commands that faulted a Volt ECM.
    # 373/716 and 561/1149 are the same two requests in the Volt output calibration.
    for track1, track2, allowed in ((663, 333, False), (1079, 541, False), (373, 716, True), (561, 1149, True),
                                    (716, 373, False), (346, 655, True), (345, 655, False), (346, 654, False),
                                    (1264, 2765, True), (1265, 2765, False), (1264, 2766, False),
                                    (561, 1164, True), (561, 1165, False), (561, 1132, True), (561, 1131, False)):
      with self.subTest(track1=track1, track2=track2):
        self.init(0xE600)
        self.volt_feed(0xE600)
        self.engage()
        self.assertEqual(self.safety.safety_tx_hook(self.volt_pair(track1, track2)), allowed)

  def test_volt_cc_every_command_fraction_passes_and_never_uses_bolt_order(self):
    if self.safety.set_safety_hooks(CarParams.SafetyModel.allOutput, 0) != 0:
      self.skipTest("Active Volt CC interceptor profiles are DEBUG-only")
    self.init(0xE600)
    self.volt_feed(0xE600)
    self.engage()
    for step in range(2, 1001):
      self.assertTrue(self.safety.safety_tx_hook(self.volt_command(step & 3, step / 1000.)), step)
    for step in range(2, 1001):
      self.assertFalse(self.safety.safety_tx_hook(self.command(1, step / 1000.)), step)

  def test_volt_cc_reversed_sensor_denies_commands_until_order_recovers(self):
    if self.safety.set_safety_hooks(CarParams.SafetyModel.allOutput, 0) != 0:
      self.skipTest("Active Volt CC interceptor profiles are DEBUG-only")
    for tracks in ((604, 308), (400, 400)):
      self.init(0xE600)
      self.volt_feed(0xE600)
      self.engage()
      self.rx(0x201, self.sensor(1, *tracks))
      self.assertFalse(self.safety.get_controls_allowed())
      self.engage()
      self.assertFalse(self.safety.safety_tx_hook(self.volt_command(0)))
      self.assertTrue(self.safety.safety_tx_hook(self.volt_command(0, 0.)))
      self.rx(0x201, self.sensor(2, 308, 604))
      self.safety.safety_rx_hook(self.buttons(1))
      self.engage()
      self.assertTrue(self.safety.safety_tx_hook(self.volt_command(1)))


def test_release_interceptor_guards_keep_stock_steering_without_mutating_default_native():
  """Execute the existing physical-traffic guards on a real RELEASE library."""
  from opendbc.safety.tests.test_gm_camera_acc_pedal import TestGmCameraAccPedal

  default, default_path = libsafety_py.libsafety, libsafety_py.libpath
  release = libsafety_py.ffi.dlopen(libsafety_py._build_libsafety(release=True))
  volt = TestGmCcPedal(methodName='test_volt_cc_exact_records_and_release_denial')
  camera = TestGmCameraAccPedal(methodName='test_exact_profiles_and_stock_without_pedal_or_gear')
  try:
    volt.configure_native(release)
    volt.test_volt_cc_exact_records_and_release_denial()
    camera.configure_native(release)
    assert camera.release
    camera.test_exact_profiles_and_stock_without_pedal_or_gear()
  finally:
    volt.doCleanups()
    camera.doCleanups()
  assert libsafety_py.libsafety is default
  assert libsafety_py.libpath == default_path
