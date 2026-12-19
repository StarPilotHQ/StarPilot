"""Host radar config (safety-param bit 16): the 0x560 records, the ready gate, donor VIN substitution and the F190 allow-list.

Vectors follow the NotAutopilot and BogPilot donor tests; the rules follow BogPilot (0x560 needs the flag and is ignored while
locked). Stricter than both: a record 0 with position > 2, EPAS type > 4 or nonzero reserved bytes is ignored whole.
The VINs are synthetic: each contains I, O and Q, which no real VIN may contain.
"""
import unittest

from opendbc.safety.tests.common import make_msg
from opendbc.safety.tests.libsafety import libsafety_py
from opendbc.safety.tests.libsafety.libsafety_py import new_CANPacket
from opendbc.safety.tests import test_tesla_preap_radar, test_tesla_preap_stock as stock_fixture

HOST = 18
DONOR_4WD = "TESTQQQ4OIQ000001"   # char 8 '4' (dual motor)
DONOR_DM2 = "TESTQQQ2OIQ000002"   # char 8 '2' (dual motor)
DONOR_RWD = "TESTQQQ1OIQ000003"   # char 8 '1' (single motor)
SOURCE_398 = "0281555300000000"

F190 = bytes.fromhex("0322f19000000000")
TESTER = bytes.fromhex("023e000000000000")
ALLOWED = (TESTER, bytes.fromhex("0210010000000000"), bytes.fromhex("0210030000000000"), F190,
           bytes.fromhex("3000000000000000"), bytes.fromhex("023e800000000000"))
REFUSED = (bytes.fromhex("0322f01400000000"),   # other DID
           bytes.fromhex("0227110000000000"),   # security access
           bytes.fromhex("04310100a0300000"),   # routine
           bytes.fromhex("10142ef190414141"),   # write F190
           bytes(8), F190[:7] + b"\x01")


def donor_config(vin="", use_radar=True, position=0, epas_type=0):
  padded = (vin + " " * 17)[:17]
  flags = (1 if use_radar else 0) | ((position & 3) << 1) | ((epas_type & 7) << 3)
  return [bytes((0, 1, flags, 0, 0, *padded[0:3].encode())), bytes((1, *padded[3:10].encode())),
          bytes((2, *padded[10:17].encode()))]


class DonorCase(unittest.TestCase):
  PARAM = HOST

  def setUp(self):
    self.safety = libsafety_py.libsafety
    self.init(self.PARAM)

  def tearDown(self):
    self.safety.init_tests()
    self.safety.set_alternative_experience(0)
    self.safety.set_safety_hooks(19, 0)

  def init(self, param, experience=32):
    self.safety.init_tests()
    self.safety.set_alternative_experience(experience)
    self.safety.set_safety_hooks(39, param)
    self.safety.set_timer(1_000_000)
    self.safety.reset_recorded_can()

  def send(self, data, bus=0, address=0x560):
    return bool(self.safety.safety_tx_hook(make_msg(bus, address, dat=data)))

  def configure(self, *args, **kwargs):
    self.assertEqual([self.send(d) for d in donor_config(*args, **kwargs)], [False, False, False], "0x560 is never sent")

  def rx(self, address, data):
    self.safety.reset_recorded_can()
    self.safety.safety_rx_hook(make_msg(0, address, dat=data))
    out = []
    for index in range(self.safety.get_recorded_can_count()):
      packet = new_CANPacket()
      self.assertTrue(self.safety.get_recorded_can(index, packet))
      out.append((packet[0].addr, packet[0].bus, bytes(packet[0].data[0:8])))
    return out

  def car_config(self, source=SOURCE_398):
    frames = [f for f in self.rx(0x398, bytes.fromhex(source)) if f[0] == 0x2A9]
    return frames[0][2].hex() if frames else None


class TestHostRadarConfig(DonorCase):
  def test_gateway_silent_until_all_three_records(self):
    self.assertIsNone(self.car_config())
    self.assertEqual(self.rx(0x145, bytes(8)), [])
    records = donor_config("")
    for record in records[:2]:
      self.assertFalse(self.send(record))
      self.assertIsNone(self.car_config())
    self.assertFalse(self.send(records[2]))
    self.assertEqual(self.car_config(), "4285555300000010")
    self.assertEqual(self.rx(0x145, bytes(8)), [(0x149, 1, bytes(8))])

  def test_records_in_any_order(self):
    for record in reversed(donor_config("")):
      self.assertFalse(self.send(record))
    self.assertEqual(self.car_config(), "4285555300000010")

  def test_use_radar_clear_keeps_gateway_silent(self):
    self.configure(DONOR_4WD, use_radar=False)
    self.assertIsNone(self.car_config())
    self.assertEqual(self.rx(0x405, bytes((0x11, 0, 0, 0, 0, 0, 0, 0))), [])
    self.configure(DONOR_4WD, use_radar=True)
    self.assertIsNotNone(self.car_config())
    self.configure(DONOR_4WD, use_radar=False)
    self.assertIsNone(self.car_config(), "the host can close the gateway again while disengaged")

  def test_empty_vin_passes_this_car_through(self):
    self.configure("")
    mux = bytes((0x11, 0x41, 0x42, 0x43, 0x44, 0x45, 0x46, 0x47))
    self.assertEqual(self.rx(0x405, mux), [(0x2B9, 1, mux)])
    self.configure("\0" * 17)
    self.assertEqual(self.rx(0x405, mux), [(0x2B9, 1, mux)], "NULs also mean this car")

  def test_position_and_epas_type(self):
    for position, epas, expected in ((1, 0, "4285555310000010"), (2, 0, "4285555320000010"), (0, 4, "4285555300400010"),
                                     (2, 4, "4285555320400010")):
      with self.subTest(position=position, epas=epas):
        self.configure("", position=position, epas_type=epas)
        self.assertEqual(self.car_config(), expected)

  def test_out_of_range_record_zero_is_ignored_whole(self):
    for position, epas in ((3, 0), (0, 5), (0, 7), (3, 7)):
      with self.subTest(position=position, epas=epas):
        self.init(HOST)
        self.configure("", position=position, epas_type=epas)
        self.assertIsNone(self.car_config())
    self.init(HOST)
    self.configure("", position=1)
    self.configure("", position=3, epas_type=0)
    self.assertEqual(self.car_config(), "4285555310000010", "a bad record 0 keeps the accepted position")

  def test_malformed_records_are_ignored(self):
    good = donor_config("")
    bad_zero = (bytes((0, 0)) + good[0][2:], bytes((0, 1, 0x41)) + good[0][3:], bytes((0, 1, 0x81)) + good[0][3:],
                good[0][:3] + b"\x01" + good[0][4:], good[0][:4] + b"\x01" + good[0][5:])
    for record in bad_zero:
      with self.subTest(record=record.hex()):
        self.init(HOST)
        for data in (record, good[1], good[2]):
          self.assertFalse(self.send(data))
        self.assertIsNone(self.car_config())
    for record in (3, 0x10, 0xFF):
      self.init(HOST)
      for data in good[:2] + [bytes((record,)) + good[2][1:]]:
        self.assertFalse(self.send(data))
      self.assertIsNone(self.car_config())

  def test_wrong_bus_length_and_frame_type_are_ignored(self):
    good = donor_config("")
    for fault in ("bus", "length", "fd", "extended"):
      with self.subTest(fault=fault):
        self.init(HOST)
        for data in good:
          packet = make_msg(1 if fault == "bus" else 0, 0x560, dat=data[:7] if fault == "length" else data)
          if fault in ("fd", "extended"):
            setattr(packet[0], fault, 1)
          self.assertFalse(self.safety.safety_tx_hook(packet))
        self.assertIsNone(self.car_config())

  def test_donor_4wd_vin(self):
    self.configure(DONOR_4WD, position=1, epas_type=3)
    self.assertEqual(self.car_config(), "4a85555310300010")
    self.configure(DONOR_4WD)
    self.assertEqual(self.car_config("0a90555300001700"), "4a95555300001710")

  def test_donor_char_8_two_sets_4wd(self):
    self.configure(DONOR_DM2)
    self.assertEqual(self.car_config("0290555300001700"), "4a95555300001710")

  def test_single_motor_donor_keeps_the_car_bit(self):
    self.configure(DONOR_RWD)
    self.assertEqual(self.car_config("0290555300001700"), "4295555300001710")
    self.assertEqual(self.car_config("0a90555300001700"), "4a95555300001710")

  def test_donor_vin_replaces_mux_records(self):
    self.configure(DONOR_4WD)
    vin = DONOR_4WD.encode()
    tail = bytes((0x51, 0x52, 0x53, 0x54, 0x55, 0x56, 0x57))
    self.assertEqual(self.rx(0x405, b"\x10" + tail), [(0x2B9, 1, bytes((0x10, 0, 0, 0, 0)) + vin[0:3])])
    self.assertEqual(self.rx(0x405, b"\x11" + tail), [(0x2B9, 1, b"\x11" + vin[3:10])])
    self.assertEqual(self.rx(0x405, b"\x12" + tail), [(0x2B9, 1, b"\x12" + vin[10:17])])
    for record in (0x00, 0x0F, 0x13, 0x20):
      self.assertEqual(self.rx(0x405, bytes((record,)) + tail), [(0x2B9, 1, bytes((record,)) + tail)])

  def test_substituted_frames_cannot_be_replayed_by_the_host(self):
    self.configure(DONOR_4WD)
    frames = self.rx(0x405, b"\x11" + bytes(7))
    self.assertFalse(self.send(frames[0][2], bus=1, address=0x2B9))

  def test_init_clears_the_config(self):
    self.configure(DONOR_4WD)
    self.assertIsNotNone(self.car_config())
    self.init(HOST)
    self.assertIsNone(self.car_config())
    self.configure("")
    mux = b"\x11" + bytes(7)
    self.assertEqual(self.rx(0x405, mux), [(0x2B9, 1, mux)], "no donor VIN survives a re-init")


class TestHostRadarConfigLocks(DonorCase):
  def test_ignored_while_controls_allowed(self):
    self.safety.set_controls_allowed(True)
    self.configure("")
    self.safety.set_controls_allowed(False)
    self.assertIsNone(self.car_config())

  def test_cannot_change_mid_engagement(self):
    self.configure("")
    self.safety.set_controls_allowed(True)
    self.configure(DONOR_4WD, position=2, epas_type=4)
    self.assertEqual(self.car_config(), "4285555300000010")
    mux = bytes((0x11, 1, 2, 3, 4, 5, 6, 7))
    self.assertEqual(self.rx(0x405, mux), [(0x2B9, 1, mux)])

  def _fixture(self, experience):
    fixture = stock_fixture.TestTeslaPreapStock()
    fixture.setUp()
    self.safety.set_alternative_experience(experience)
    self.safety.set_safety_hooks(39, HOST)
    return fixture

  def test_ignored_while_an_engage_latch_is_armed(self):
    # Physical pull without the host heartbeat: pending latch only.
    fixture = self._fixture(32)
    fixture.safety.set_aol_test_heartbeat(False)
    for _ in range(10):
      fixture.feed()
    fixture.feed(lever=2)
    self.safety.set_controls_allowed(False)
    self.configure("")
    for data in ALLOWED:
      self.assertFalse(self.send(data, bus=1, address=0x641))
    self.assertIsNone(self.car_config())
    # Accepted latch (lateral permission), controls_allowed cleared by the test: still locked.
    fixture = self._fixture(32)
    fixture.arm()
    self.safety.set_controls_allowed(False)
    self.configure("")
    self.assertFalse(self.send(F190, bus=1, address=0x641))
    self.assertIsNone(self.car_config())
    # Cancel clears the latch: the host may configure again.
    fixture.feed(lever=1)
    self.safety.set_controls_allowed(False)
    self.configure("")
    self.assertIsNotNone(self.car_config())
    self.assertTrue(self.send(F190, bus=1, address=0x641))
    fixture.tearDown()


class TestLockPaths(DonorCase):
  """Every latch that lets the panda accept steering or pedal commands also locks 0x560 and 0x641."""

  def locked(self):
    self.configure("")
    return not self.send(F190, bus=1, address=0x641) and self.car_config() is None

  def _fixture(self, experience):
    fixture = stock_fixture.TestTeslaPreapStock()
    fixture.setUp()
    self.safety.set_alternative_experience(experience)
    self.safety.set_safety_hooks(39, HOST)
    return fixture

  def test_pedal_long_arm_alone_locks(self):
    from openpilot.starpilot.car.tesla.tests.pedal_fixture import configure_native
    from opendbc.car.tesla.preap.pedal_contract import PedalCalibration
    from opendbc.safety.tests.test_tesla_preap_pedal import warm
    # Word 19 with a staged pedal profile, before any arming: the host radar config works as on word 18.
    configure_native(self.safety, PedalCalibration(1., 0., 2), 19, b"actual-registered-profile-test")
    self.safety.set_timer(1_000_000)
    self.configure("")
    self.assertTrue(self.send(F190, bus=1, address=0x641))
    self.assertEqual(self.rx(0x145, bytes(8)), [(0x149, 1, bytes(8))])
    # Armed for pedal longitudinal, then the host heartbeat goes (axis mode keeps the pedal arm) and controls_allowed is
    # cleared: only the pedal arm is left, and it still locks.
    safety, _, _ = warm(2, 19)
    safety.set_aol_test_heartbeat(False)
    self.assertEqual(safety.aol_get_permission_mask(), 0)
    safety.set_controls_allowed(False)
    self.assertTrue(self.locked())

  def test_lateral_arm_without_heartbeat_unlocks(self):
    # The same steps on word 18 (no pedal): with the heartbeat gone and controls_allowed cleared nothing is armed.
    fixture = self._fixture(32)
    fixture.arm()
    self.safety.set_aol_test_heartbeat(False)
    self.assertEqual(self.safety.aol_get_permission_mask(), 0)
    self.safety.set_controls_allowed(False)
    self.assertFalse(self.locked())
    fixture.tearDown()

  def test_non_axis_brake_keeps_the_lock_until_cancel(self):
    fixture = self._fixture(0)
    for _ in range(10):
      fixture.feed()
    fixture.feed(lever=2)
    self.assertTrue(self.safety.get_controls_allowed())
    fixture.feed(brake=2)
    self.assertFalse(self.safety.get_controls_allowed())
    self.assertTrue(self.locked(), "the engage latch outlives the brake press")
    fixture.feed(lever=1)
    self.assertFalse(self.locked())
    fixture.tearDown()

  def test_reverse_and_neutral_keep_the_lock(self):
    for gear in (2, 3):
      with self.subTest(gear=gear):
        fixture = self._fixture(32)
        fixture.arm()
        fixture.feed(gear=gear)
        self.assertFalse(self.safety.get_controls_allowed())
        self.assertTrue(self.locked())
        fixture.tearDown()

  def test_relay_malfunction_refuses_uds(self):
    self.configure("")
    self.assertTrue(self.send(F190, bus=1, address=0x641))
    self.safety.set_relay_malfunction(True)
    for data in ALLOWED:
      self.assertFalse(self.send(data, bus=1, address=0x641), data.hex())
    self.safety.set_relay_malfunction(False)


class TestHostConfigGatewayInjection(test_tesla_preap_radar.TestTeslaPreapRadar):
  """The gateway's anti-injection tests again on word 18 with a complete host config."""

  def setUp(self):
    super().setUp()
    self.safety.set_safety_hooks(39, HOST)
    for data in donor_config(""):
      self.assertFalse(self.safety.safety_tx_hook(make_msg(0, 0x560, dat=data)))
    self.safety.reset_recorded_can()

  def test_all_sources_exact_outputs_and_no_host_injection(self):
    for address, (_, destinations) in self.SOURCES.items():
      with self.subTest(address=address):
        self.setUp()
        self.safety.safety_rx_hook(self.source(address))
        packets = self.recorded()
        self.assertEqual(tuple(p[0].addr for p in packets), destinations)
        for packet in packets:
          self.assertEqual(packet[0].bus, 1)
          self.assertFalse(packet[0].fd)
          self.assertFalse(self.safety.safety_tx_hook(packet))
        self.safety.safety_tick()
        self.assertEqual(self.safety.get_recorded_can_count(), len(destinations))

  # Word-specific tests of the base class that set their own words: covered there and in TestHostRadarWords.
  test_native_gateway_rx_callbacks_finish = None
  test_native_gateway_rejects_host_tx_without_ticket = None
  test_physical_counter_and_accepted_echo_are_not_gateway_sources = None
  test_exact_all_16bit_profiles_and_stock_gateway_invariant = None
  test_mount_and_counter_transforms_have_independent_literal_bytes = None
  test_exact_alternative_experience_and_no_timer_replay = None
  test_invalid_steering_status_is_rewritten_with_literal_crc = None


class TestRadarUds(DonorCase):
  def test_allows_only_the_read_sequence_while_disengaged(self):
    for data in ALLOWED:
      self.assertTrue(self.send(data, bus=1, address=0x641), data.hex())
    for data in REFUSED:
      self.assertFalse(self.send(data, bus=1, address=0x641), data.hex())
    self.assertFalse(self.send(F190[:4], bus=1, address=0x641), "DLC must be 8")

  def test_refused_when_controls_allowed(self):
    self.safety.set_controls_allowed(True)
    for data in ALLOWED:
      self.assertFalse(self.send(data, bus=1, address=0x641), data.hex())

  def test_refused_without_host_config(self):
    for param in (0, 2, 6, 14, 8):
      self.init(param)
      for data in ALLOWED:
        self.assertFalse(self.send(data, bus=1, address=0x641), (param, data.hex()))

  def test_refused_on_other_buses_addresses_and_frame_types(self):
    for bus in (0, 2, 3):
      self.assertFalse(self.send(F190, bus=bus, address=0x641), bus)
    for address in (0x7DF, 0x7E0, 0x651, 0x640, 0x642):
      for bus in range(4):
        self.assertFalse(self.send(F190, bus=bus, address=address), (hex(address), bus))
    for fault in ("fd", "extended"):
      packet = make_msg(1, 0x641, dat=F190)
      setattr(packet[0], fault, 1)
      self.assertFalse(self.safety.safety_tx_hook(packet), fault)

  def test_uds_does_not_disturb_the_gateway(self):
    self.configure("")
    for data in ALLOWED:
      self.assertTrue(self.send(data, bus=1, address=0x641))
    self.assertEqual(self.rx(0x145, bytes(8)), [(0x149, 1, bytes(8))])

  def test_560_never_leaves_the_host(self):
    for param in (0, 2, 6, HOST):
      self.init(param)
      for bus in range(4):
        for data in donor_config(DONOR_4WD):
          self.assertFalse(self.send(data, bus=bus), (param, bus))


class TestHostRadarWords(DonorCase):
  def test_without_bit_8_nothing_changes(self):
    for param, expected in ((2, "4285555300000010"), (6, "4285555310000010")):
      with self.subTest(param=param):
        self.init(param)
        self.assertEqual(self.car_config(), expected)
        self.configure(DONOR_4WD, position=2, epas_type=4)
        self.assertEqual(self.car_config(), expected, "0x560 is not on the TX list without bit 16")
        mux = b"\x11" + bytes(7)
        self.assertEqual(self.rx(0x405, mux), [(0x2B9, 1, mux)])

  def test_exact_16bit_sweep_opens_the_gateway_only_for_radar_words(self):
    records = [make_msg(0, 0x560, dat=d) for d in donor_config("")]
    source = make_msg(0, 0x145, dat=bytes(8))
    uds = make_msg(1, 0x641, dat=F190)
    for parameter in range(65536):
      self.safety.set_safety_hooks(39, parameter)
      for record in records:
        self.assertFalse(self.safety.safety_tx_hook(record))
      self.safety.reset_recorded_can()
      self.safety.safety_rx_hook(source)
      self.assertEqual(self.safety.get_recorded_can_count(), int(parameter in (2, 6, 10, 14, 18)), parameter)
      self.assertEqual(bool(self.safety.safety_tx_hook(uds)), parameter == 18, parameter)

  def test_alternative_experience(self):
    for experience in (0, 1, 16, 32, 33):
      self.init(HOST, experience)
      self.configure("")
      self.assertEqual(self.rx(0x145, bytes(8)) != [], experience in (0, 32), experience)
      self.assertEqual(self.send(F190, bus=1, address=0x641), experience in (0, 32), experience)


if __name__ == "__main__":
  unittest.main()
