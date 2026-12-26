"""V40 (C1) experimental OP longitudinal, drive and coast only (safety param flag 16): OP's 0x160/0x280 are the camera's
own recent frames with only the request or the mode and traction replaced, and the camera keeps the brakes."""
import unittest
from opendbc.can import CANPacker
from opendbc.safety.tests.libsafety import libsafety_py
from opendbc.safety.tests.test_volvo_c1 import packet

lib = libsafety_py.libsafety
packer = CANPacker('volvo_v40_2017_pt')
VOLVO = 36
C1 = 2
C1_LONG = 2 | 16
ACC_REQUEST, ACC_MODE = 0x160, 0x280

# stock camera frames, route 7c7d3d5e5ff31d51/0000000d
REQUEST = bytes.fromhex("b000dd54cfd001af")  # ACC active, request raw 47
REQUEST_MASKED = bytes.fromhex("20000814cf00012f")
REQUEST_BRAKE = bytes.fromhex("9000fd5433f001a5")  # hydraulic brake flags set
MODE_DRIVE = bytes.fromhex("40000000001dde62")
MODE_COAST = bytes.fromhex("400000000002dda3")
MODE_BRAKE = bytes.fromhex("400000000015dc00")


def with_request(dat: bytes, counts: int) -> bytes:
  return dat[:7] + bytes([(dat[7] & 0x80) | (counts + 64)])


def with_mode(dat: bytes, mode: int, traction: int) -> bytes:
  return dat[:6] + bytes([(dat[6] & 0xFC) | mode, traction & 0xFF])


class TestVolvoC1Long(unittest.TestCase):
  def setUp(self, param=C1_LONG):
    lib.set_alternative_experience(0)
    self.assertEqual(0, lib.set_safety_hooks(VOLVO, param))
    lib.init_tests()
    lib.set_timer(1_000_000)

  def _cam(self, addr, dat):
    lib.safety_rx_hook(packet((addr, dat, 2)))

  def _tx(self, addr, dat):
    return lib.safety_tx_hook(packet((addr, dat, 0)))

  def _engage(self):
    lib.set_controls_allowed(True)

  def test_param_admitted_and_stock_profile_unchanged(self):
    self.setUp(C1)
    self._engage()
    self._cam(ACC_REQUEST, REQUEST)
    self._cam(ACC_MODE, MODE_DRIVE)
    self.assertFalse(self._tx(ACC_REQUEST, REQUEST))
    self.assertFalse(self._tx(ACC_MODE, MODE_DRIVE))
    for addr in (ACC_REQUEST, ACC_MODE):
      self.assertEqual(0, lib.safety_fwd_hook(2, addr))

  def test_forwarding_blocked_only_while_op_sends(self):
    # route 00000026: card crashed at the engage and sent nothing, the camera's frames stayed blocked and the camera
    # latched its ACC fault. They are held back only while OP's own copies keep coming.
    for allowed in (False, True):
      self.setUp()
      lib.set_controls_allowed(allowed)
      for addr in (ACC_REQUEST, ACC_MODE):
        self.assertEqual(0, lib.safety_fwd_hook(2, addr))  # OP hasn't sent: the camera's frames go through
        self.assertEqual(2, lib.safety_fwd_hook(0, addr))
      self.assertEqual(0, lib.safety_fwd_hook(2, 0x30))
      self.assertEqual(-1, lib.safety_fwd_hook(2, 0xD0))  # steering stays OP's, as before
    self._cam(ACC_REQUEST, REQUEST)
    self._cam(ACC_MODE, MODE_DRIVE)
    self.assertTrue(self._tx(ACC_REQUEST, with_request(REQUEST, 0)))
    self.assertEqual(-1, lib.safety_fwd_hook(2, ACC_REQUEST))
    self.assertEqual(0, lib.safety_fwd_hook(2, ACC_MODE))  # each message on its own
    self.assertTrue(self._tx(ACC_MODE, with_mode(MODE_DRIVE, 2, 0)))
    self.assertEqual(-1, lib.safety_fwd_hook(2, ACC_MODE))
    lib.set_timer(1_050_000)
    self.assertEqual(-1, lib.safety_fwd_hook(2, ACC_REQUEST))
    lib.set_timer(1_050_001)  # OP went quiet for longer than a missed frame
    for addr in (ACC_REQUEST, ACC_MODE):
      self.assertEqual(0, lib.safety_fwd_hook(2, addr))
    self._cam(ACC_REQUEST, REQUEST)
    self.assertFalse(self._tx(ACC_REQUEST, REQUEST_BRAKE))  # a refused frame doesn't count as OP sending
    self.assertEqual(0, lib.safety_fwd_hook(2, ACC_REQUEST))

  def test_no_forwarding_block_without_controls(self):
    self._engage()
    self._cam(ACC_REQUEST, REQUEST)
    self.assertTrue(self._tx(ACC_REQUEST, with_request(REQUEST, 0)))
    lib.set_controls_allowed(False)
    self.assertEqual(0, lib.safety_fwd_hook(2, ACC_REQUEST))

  def test_gas_hands_back_to_the_camera(self):
    self._engage()
    self._cam(ACC_REQUEST, REQUEST)
    lib.safety_rx_hook(packet(packer.make_can_msg('PedalandBrake', 0, {'AccPedal': 10})))
    self.assertTrue(lib.get_gas_pressed_prev())
    self.assertEqual(0, lib.safety_fwd_hook(2, ACC_REQUEST))
    self.assertFalse(self._tx(ACC_REQUEST, with_request(REQUEST, 0)))

  def test_no_tx_without_controls(self):
    self._cam(ACC_REQUEST, REQUEST)
    self._cam(ACC_MODE, MODE_DRIVE)
    self.assertFalse(self._tx(ACC_REQUEST, REQUEST))
    self.assertFalse(self._tx(ACC_MODE, MODE_DRIVE))

  def test_request_limits(self):
    self._engage()
    self._cam(ACC_REQUEST, REQUEST)
    for counts in range(-64, 64):
      with self.subTest(counts=counts):
        unchanged = counts == -17  # the camera's own frame (raw 47) may go back as it is
        self.assertEqual(-7 <= counts <= 25 or unchanged, bool(self._tx(ACC_REQUEST, with_request(REQUEST, counts))))

  def test_request_only_replaces_the_request_bits(self):
    self._engage()
    self._cam(ACC_REQUEST, REQUEST)
    self._cam(ACC_REQUEST, REQUEST_MASKED)
    self.assertTrue(self._tx(ACC_REQUEST, with_request(REQUEST_MASKED, 5)))
    for byte in range(8):
      for bit in range(8):
        if byte == 7 and bit < 7:
          continue
        dat = bytearray(with_request(REQUEST, 5))
        dat[byte] ^= 1 << bit
        with self.subTest(byte=byte, bit=bit):
          self.assertFalse(self._tx(ACC_REQUEST, bytes(dat)))

  def test_camera_keeps_the_brakes(self):
    self._engage()
    self._cam(ACC_REQUEST, REQUEST_BRAKE)
    self.assertTrue(self._tx(ACC_REQUEST, REQUEST_BRAKE))
    for counts in (-7, 0, 5):
      self.assertFalse(self._tx(ACC_REQUEST, with_request(REQUEST_BRAKE, counts)))
    self._cam(ACC_MODE, MODE_BRAKE)
    self.assertTrue(self._tx(ACC_MODE, MODE_BRAKE))
    self.assertFalse(self._tx(ACC_MODE, with_mode(MODE_BRAKE, 1, -20)))
    self.assertFalse(self._tx(ACC_MODE, with_mode(MODE_BRAKE, 2, 20)))

  def test_camera_keeps_the_brakes_with_either_flag(self):
    # the camera has the brakes when either hydraulic flag is set, not only when both are
    for byte in (2, 5):
      self.setUp()
      self._engage()
      cam = bytearray(REQUEST)
      cam[byte] |= 0x20
      self._cam(ACC_REQUEST, bytes(cam))
      self.assertTrue(self._tx(ACC_REQUEST, bytes(cam)))
      for counts in (-7, 0, 5):
        with self.subTest(byte=byte, counts=counts):
          self.assertFalse(self._tx(ACC_REQUEST, with_request(bytes(cam), counts)))

  def test_brake_flags_are_bit_5_only(self):
    # other bits in the two flag bytes aren't brake flags: OP may still replace the request
    self._engage()
    cam = bytearray(REQUEST)  # byte 2 bit 0 is already set
    cam[5] |= 0x01
    self._cam(ACC_REQUEST, bytes(cam))
    self.assertTrue(self._tx(ACC_REQUEST, with_request(bytes(cam), 5)))

  def test_mode_and_traction(self):
    self._engage()
    self._cam(ACC_MODE, MODE_DRIVE)
    for traction in range(256):
      with self.subTest(traction=traction):
        self.assertEqual(traction <= 186, bool(self._tx(ACC_MODE, with_mode(MODE_DRIVE, 2, traction))))
        self.assertEqual(traction >= 0x81, bool(self._tx(ACC_MODE, with_mode(MODE_DRIVE, 1, traction))))
        self.assertFalse(self._tx(ACC_MODE, with_mode(MODE_DRIVE, 0, traction)))  # OP never picks brake mode
        self.assertFalse(self._tx(ACC_MODE, with_mode(MODE_DRIVE, 3, traction)))
    self._cam(ACC_MODE, MODE_COAST)
    self.assertTrue(self._tx(ACC_MODE, with_mode(MODE_COAST, 2, 50)))
    for byte in range(7):
      for bit in range(8):
        if byte == 6 and bit < 2:
          continue
        dat = bytearray(with_mode(MODE_DRIVE, 2, 50))
        dat[byte] ^= 1 << bit
        with self.subTest(byte=byte, bit=bit):
          self.assertFalse(self._tx(ACC_MODE, bytes(dat)))

  def test_camera_frames_expire(self):
    self._engage()
    self._cam(ACC_REQUEST, REQUEST)
    self._cam(ACC_MODE, MODE_DRIVE)
    lib.set_timer(1_100_000)
    self.assertTrue(self._tx(ACC_REQUEST, with_request(REQUEST, 0)))
    self.assertTrue(self._tx(ACC_MODE, with_mode(MODE_DRIVE, 2, 0)))
    lib.set_timer(1_100_001)
    self.assertFalse(self._tx(ACC_REQUEST, with_request(REQUEST, 0)))
    self.assertFalse(self._tx(ACC_MODE, with_mode(MODE_DRIVE, 2, 0)))

  def test_no_camera_frame_no_tx(self):
    self._engage()
    self.assertFalse(self._tx(ACC_REQUEST, REQUEST))
    self.assertFalse(self._tx(ACC_MODE, MODE_DRIVE))

  def test_wrong_bus(self):
    self._engage()
    self._cam(ACC_REQUEST, REQUEST)
    self.assertFalse(lib.safety_tx_hook(packet((ACC_REQUEST, REQUEST, 2))))
    self.assertFalse(lib.safety_tx_hook(packet((ACC_REQUEST, REQUEST[:7], 0))))


C1_BRAKE_TEST = C1_LONG | 32


def with_flags(dat: bytes, a: int, b: int) -> bytes:
  out = bytearray(dat)
  out[2] = (out[2] & 0xDF) | (0x20 * a)
  out[5] = (out[5] & 0xDF) | (0x20 * b)
  return bytes(out)


class TestVolvoC1BrakeTest(TestVolvoC1Long):
  """Brake-test branch (flag 32 with 16): OP may also brake lightly the way the camera does, never while it brakes.
  Inherits the long tests that hold with the flag; the ones that change are overridden below."""
  def setUp(self, param=C1_BRAKE_TEST):
    super().setUp(param)

  def test_param_admitted_and_stock_profile_unchanged(self):
    self.assertEqual(0, lib.set_safety_hooks(VOLVO, C1_BRAKE_TEST))
    self.assertEqual(-1, lib.set_safety_hooks(VOLVO, C1 | 32))  # the brake test needs long

  def test_request_limits(self):
    self._engage()
    self._cam(ACC_REQUEST, REQUEST)
    for counts in range(-64, 64):
      with self.subTest(counts=counts):
        unchanged = counts == -17
        self.assertEqual(-28 <= counts <= 25 or unchanged, bool(self._tx(ACC_REQUEST, with_request(REQUEST, counts))))

  def test_request_only_replaces_the_request_bits(self):
    # as in step 1, except that the two flags may now change together
    self._engage()
    self._cam(ACC_REQUEST, REQUEST)
    for byte in range(8):
      for bit in range(8):
        if (byte == 7 and bit < 7) or (byte in (2, 5) and bit == 5):
          continue
        dat = bytearray(with_request(REQUEST, -5))
        dat[byte] ^= 1 << bit
        with self.subTest(byte=byte, bit=bit):
          self.assertFalse(self._tx(ACC_REQUEST, bytes(dat)))

  def test_op_brake_flags(self):
    self._engage()
    self._cam(ACC_REQUEST, REQUEST)
    for counts in range(-20, 10):
      for a, b in ((0, 0), (1, 1), (1, 0), (0, 1)):
        unchanged = counts == -17 and (a, b) == (0, 0)  # the camera's own frame (raw 47)
        expected = unchanged or (-28 <= counts <= 25 and ((a, b) == (0, 0) or ((a, b) == (1, 1) and counts <= 0)))
        with self.subTest(counts=counts, flags=(a, b)):
          self.assertEqual(expected, bool(self._tx(ACC_REQUEST, with_flags(with_request(REQUEST, counts), a, b))))

  def test_no_op_braking_while_the_camera_brakes(self):
    self._engage()
    self._cam(ACC_REQUEST, REQUEST_BRAKE)
    for counts in (-13, -7, 0):
      self.assertFalse(self._tx(ACC_REQUEST, with_request(REQUEST_BRAKE, counts)))
    self._cam(ACC_MODE, MODE_BRAKE)
    self.assertFalse(self._tx(ACC_MODE, with_mode(MODE_BRAKE, 1, -20)))

  def test_mode_and_traction(self):
    self._engage()
    self._cam(ACC_MODE, MODE_DRIVE)
    for traction in range(256):
      with self.subTest(traction=traction):
        self.assertEqual(traction <= 186, bool(self._tx(ACC_MODE, with_mode(MODE_DRIVE, 2, traction))))
        self.assertEqual(traction >= 0x81, bool(self._tx(ACC_MODE, with_mode(MODE_DRIVE, 1, traction))))
        self.assertEqual(traction == 0, bool(self._tx(ACC_MODE, with_mode(MODE_DRIVE, 0, traction))))  # OP brake mode
        self.assertFalse(self._tx(ACC_MODE, with_mode(MODE_DRIVE, 3, traction)))


def with_target(dat: bytes, kph: int) -> bytes:
  return dat[:5] + bytes([kph]) + dat[6:]


class TestVolvoC1Deepen(unittest.TestCase):
  """Stage B: while the camera brakes, OP may deepen its request in the camera's own frame, never lessen it."""
  def setUp(self, param=C1_BRAKE_TEST):
    lib.set_alternative_experience(0)
    self.assertEqual(0, lib.set_safety_hooks(VOLVO, param))
    lib.init_tests()
    lib.set_timer(1_000_000)
    lib.set_controls_allowed(True)
    self.cam = with_request(REQUEST_BRAKE, -10)  # the camera braking gently, flags on (-0.8)
    lib.safety_rx_hook(packet((ACC_REQUEST, self.cam, 2)))

  def _tx(self, dat):
    return bool(lib.safety_tx_hook(packet((ACC_REQUEST, dat, 0))))

  def test_deeper_allowed(self):
    for counts in (-10, -15, -22, -28):
      self.assertTrue(self._tx(with_request(self.cam, counts)), counts)

  def test_never_weaker(self):
    for counts in (-9, -5, 0, 10):
      self.assertFalse(self._tx(with_request(self.cam, counts)), counts)

  def test_not_beyond_the_brake_limit(self):
    self.assertFalse(self._tx(with_request(self.cam, -29)))

  def test_only_the_cameras_own_frame(self):
    no_flags = with_flags(with_request(self.cam, -15), 0, 0)
    self.assertFalse(self._tx(no_flags))  # flags dropped: not the camera's braking frame
    other = bytes([self.cam[0], self.cam[1] ^ 0x01]) + with_request(self.cam, -15)[2:]
    self.assertFalse(self._tx(other))

  def test_not_without_the_brake_test_permission(self):
    self.setUp(C1_LONG)
    self.assertFalse(self._tx(with_request(self.cam, -15)))
    self.assertTrue(self._tx(self.cam))  # the unchanged copy as before


def stopping(dat: bytes, a: int, b: int, counts: int, bit: int = 0x08) -> bytes:
  out = with_flags(with_request(dat, counts), a, b)
  return bytes([out[0] | bit]) + out[1:]


class TestVolvoC1FullStop(unittest.TestCase):
  """Phase C: below 5 km/h OP may set the camera's stopping bit with flag B on; at a standstill drop flag A (hold)."""
  def setUp(self, param=C1_BRAKE_TEST):
    lib.set_alternative_experience(0)
    self.assertEqual(0, lib.set_safety_hooks(VOLVO, param))
    lib.init_tests()
    lib.set_timer(1_000_000)
    lib.set_controls_allowed(True)
    lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST, 2)))  # the camera not braking, no stopping bit

  def _speed(self, kph):
    for _ in range(6):
      lib.safety_rx_hook(packet(packer.make_can_msg('VehicleSpeed1', 0, {'VehicleSpeed': kph})))

  def _tx(self, dat):
    return bool(lib.safety_tx_hook(packet((ACC_REQUEST, dat, 0))))

  def test_stopping_bit_below_5_kph_while_braking(self):
    self._speed(3)
    self.assertTrue(self._tx(stopping(REQUEST, 1, 1, -5)))
    self.assertTrue(self._tx(stopping(REQUEST, 1, 1, 0)))

  def test_stopping_bit_refused(self):
    self._speed(20)
    self.assertFalse(self._tx(stopping(REQUEST, 1, 1, -5)))  # at speed
    self._speed(3)
    self.assertFalse(self._tx(stopping(REQUEST, 0, 0, -5)))  # not braking
    self.assertFalse(self._tx(stopping(REQUEST, 1, 1, 3)))  # asking to accelerate
    self.assertFalse(self._tx(stopping(REQUEST, 1, 1, -5, bit=0x04)))  # another bit of byte 0

  def test_hold_pattern_only_at_a_standstill(self):
    self._speed(0)
    self.assertTrue(self._tx(stopping(REQUEST, 0, 1, 0)))  # the camera's hold: flag A off, B on, zero request
    self.assertFalse(self._tx(stopping(REQUEST, 0, 1, -3)))  # not with a request
    self.assertFalse(self._tx(with_flags(REQUEST, 0, 1)))  # not without the stopping bit
    self._speed(3)
    self.assertFalse(self._tx(stopping(REQUEST, 0, 1, 0)))  # not while moving

  def test_not_without_the_brake_test_permission(self):
    self.setUp(C1_LONG)
    self._speed(3)
    self.assertFalse(self._tx(stopping(REQUEST, 1, 1, -5)))


class TestVolvoC1BrakeTarget(unittest.TestCase):
  """Test 5: in OP's brake mode 0x280 byte 5 (SpeedTarget) may be lowered below the camera's, never raised."""
  def setUp(self, param=C1_BRAKE_TEST):
    self.assertEqual(0, lib.set_safety_hooks(VOLVO, param))
    lib.init_tests()
    lib.set_timer(1_000_000)
    lib.set_controls_allowed(True)
    lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST, 2)))  # camera not braking hydraulically

  def _tx(self, dat):
    return bool(lib.safety_tx_hook(packet((ACC_MODE, dat, 0))))

  def test_lower_target_in_brake_mode(self):
    lib.safety_rx_hook(packet((ACC_MODE, MODE_DRIVE, 2)))  # camera target 0x1d = 29 km/h
    brake = with_mode(MODE_DRIVE, 0, 0)
    for kph in range(64):
      with self.subTest(kph=kph):
        self.assertEqual(kph <= 29, self._tx(with_target(brake, kph)))

  def test_target_floor_follows_the_current_speed(self):
    # at 54 km/h OP may aim no lower than 54 - 17 = 37, never the camera's hard-stop 0-2
    for _ in range(6):
      lib.safety_rx_hook(packet(packer.make_can_msg('VehicleSpeed1', 0, {'VehicleSpeed': 54})))
    lib.safety_rx_hook(packet((ACC_MODE, with_target(MODE_DRIVE, 60), 2)))
    brake = with_mode(with_target(MODE_DRIVE, 60), 0, 0)
    for kph in range(61):
      with self.subTest(kph=kph):
        self.assertEqual(kph >= 37, self._tx(with_target(brake, kph)))

  def test_target_only_in_brake_mode(self):
    lib.safety_rx_hook(packet((ACC_MODE, MODE_DRIVE, 2)))
    self.assertFalse(self._tx(with_target(with_mode(MODE_DRIVE, 1, -20), 10)))
    self.assertFalse(self._tx(with_target(with_mode(MODE_DRIVE, 2, 20), 10)))

  def test_target_over_camera_engine_braking_but_not_hydraulic(self):
    lib.safety_rx_hook(packet((ACC_MODE, MODE_BRAKE, 2)))  # camera brake mode, target 0x15 = 21
    self.assertTrue(self._tx(with_target(MODE_BRAKE, 10)))  # camera only engine-braking
    lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST_BRAKE, 2)))
    self.assertFalse(self._tx(with_target(MODE_BRAKE, 10)))  # camera braking hydraulically: its frame only
    self.assertTrue(self._tx(MODE_BRAKE))

  def test_not_without_the_brake_test_flag(self):
    self.setUp(C1_LONG)
    lib.safety_rx_hook(packet((ACC_MODE, MODE_DRIVE, 2)))
    self.assertFalse(self._tx(with_target(with_mode(MODE_DRIVE, 0, 0), 10)))


# car 0x1B0 frames, route 00000019: ACC braking (status 5, pressure 51/36), driving, and a driver's braking (status 0, pressure)
BRAKE_ACC = bytes.fromhex("fc33a5020024c000")
BRAKE_NONE = bytes.fromhex("fc00a0000000c000")
BRAKE_DRIVER = bytes.fromhex("fc3ba003002ac000")
BRAKE_MSGS = 0x1B0


def masked(dat: bytes) -> bytes:
  out = bytearray(dat)
  out[0] &= 0xFC
  out[1] = 0
  out[2] &= 0xF8
  out[4] &= 0xFC
  out[5] = 0
  return bytes(out)


class TestVolvoC1BrakeRelay(unittest.TestCase):
  """Test 2: while OP brakes, OP may relay the car's 0x1B0 to the camera with the ACC braking status and pressures zeroed."""
  def setUp(self, param=C1_BRAKE_TEST):
    lib.set_alternative_experience(0)
    self.assertEqual(0, lib.set_safety_hooks(VOLVO, param))
    lib.init_tests()
    lib.set_timer(1_000_000)
    lib.set_controls_allowed(True)
    lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST, 2)))

  def _car(self, dat):
    lib.safety_rx_hook(packet((BRAKE_MSGS, dat, 0)))

  def _relay(self, dat):
    return bool(lib.safety_tx_hook(packet((BRAKE_MSGS, dat, 2))))

  def _op_brakes(self):
    self.assertTrue(lib.safety_tx_hook(packet((ACC_REQUEST, with_flags(with_request(REQUEST, -12), 1, 1), 0))))

  def test_only_after_op_braked(self):
    self._car(BRAKE_ACC)
    self.assertFalse(self._relay(masked(BRAKE_ACC)))
    self._op_brakes()
    self.assertTrue(self._relay(masked(BRAKE_ACC)))
    self.assertTrue(self._relay(BRAKE_ACC))  # unchanged is fine too

  def test_window_after_op_braking(self):
    self._op_brakes()
    lib.set_timer(1_300_000)
    self._car(BRAKE_ACC)
    self.assertTrue(self._relay(masked(BRAKE_ACC)))
    lib.set_timer(1_300_001)
    self._car(BRAKE_ACC)
    self.assertFalse(self._relay(masked(BRAKE_ACC)))

  def test_never_hides_a_drivers_braking(self):
    self._op_brakes()
    self._car(BRAKE_DRIVER)
    self.assertTrue(self._relay(BRAKE_DRIVER))
    self.assertFalse(self._relay(masked(BRAKE_DRIVER)))

  def test_only_the_braking_fields_change(self):
    self._op_brakes()
    self._car(BRAKE_ACC)
    keep = (0xFC, 0x00, 0xF8, 0xFF, 0xFC, 0x00, 0xFF, 0xFF)
    for byte in range(8):
      for bit in range(8):
        if not keep[byte] >> bit & 1:
          continue
        dat = bytearray(masked(BRAKE_ACC))
        dat[byte] ^= 1 << bit
        with self.subTest(byte=byte, bit=bit):
          self.assertFalse(self._relay(bytes(dat)))
    partly = bytearray(masked(BRAKE_ACC))
    partly[1] = BRAKE_ACC[1]  # one pressure left in: all three fields zero together or none
    self.assertFalse(self._relay(bytes(partly)))

  def test_car_frames_expire(self):
    self._op_brakes()
    self._car(BRAKE_ACC)
    lib.set_timer(1_100_001)
    lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST, 2)))  # a fresh camera frame, but the car's 0x1B0 is now stale
    self._op_brakes()
    self.assertFalse(self._relay(masked(BRAKE_ACC)))

  def test_not_without_controls_or_on_the_wrong_bus(self):
    self._op_brakes()
    self._car(BRAKE_ACC)
    self.assertFalse(bool(lib.safety_tx_hook(packet((BRAKE_MSGS, masked(BRAKE_ACC), 0)))))
    lib.set_controls_allowed(False)
    self.assertFalse(self._relay(masked(BRAKE_ACC)))

  def test_forwarding_pauses_while_op_relays(self):
    self.assertEqual(2, lib.safety_fwd_hook(0, BRAKE_MSGS))
    self._op_brakes()
    self._car(BRAKE_ACC)
    self.assertTrue(self._relay(masked(BRAKE_ACC)))
    self.assertEqual(-1, lib.safety_fwd_hook(0, BRAKE_MSGS))
    lib.set_timer(1_025_001)
    self.assertEqual(2, lib.safety_fwd_hook(0, BRAKE_MSGS))

  def test_not_without_the_brake_test_flag(self):
    self.setUp(C1_LONG)
    self._car(BRAKE_ACC)
    self.assertFalse(self._relay(masked(BRAKE_ACC)))
    self.assertFalse(self._relay(BRAKE_ACC))


# camera FSM0 (0x30) frames, routes 00000016/0000001b: ACC active, active + tracking, and ACC off (after the fault)
FSM0_ACTIVE = bytes.fromhex("b1906f000000638e")
FSM0_OFF = bytes.fromhex("b1906f102000638a")
FSM0 = 0x30


def tracking(dat: bytes) -> bytes:
  return dat[:7] + bytes([dat[7] | 0x01])


class TestVolvoC1Fsm0Relay(TestVolvoC1BrakeRelay):
  """Test 3: while OP brakes, OP may relay the camera's FSM0 to the car with only ACCStatusTracking set."""
  def _fsm0(self, dat):
    lib.safety_rx_hook(packet((FSM0, dat, 2)))

  def _relay0(self, dat):
    return bool(lib.safety_tx_hook(packet((FSM0, dat, 0))))

  def test_fsm0_only_after_op_braked(self):
    self._fsm0(FSM0_ACTIVE)
    self.assertFalse(self._relay0(tracking(FSM0_ACTIVE)))
    self._op_brakes()
    self._fsm0(FSM0_ACTIVE)
    self.assertTrue(self._relay0(tracking(FSM0_ACTIVE)))
    self.assertTrue(self._relay0(FSM0_ACTIVE))

  def test_fsm0_tracking_only_while_acc_active(self):
    self._op_brakes()
    self._fsm0(FSM0_OFF)  # ACC off also ends controls, so nothing goes out, least of all a set tracking bit
    self.assertFalse(self._relay0(tracking(FSM0_OFF)))

  def test_fsm0_only_the_tracking_bit(self):
    self._op_brakes()
    self._fsm0(FSM0_ACTIVE)
    for byte in range(8):
      for bit in range(8):
        if byte == 7 and bit == 0:
          continue
        dat = bytearray(tracking(FSM0_ACTIVE))
        dat[byte] ^= 1 << bit
        with self.subTest(byte=byte, bit=bit):
          self.assertFalse(self._relay0(bytes(dat)))

  def test_fsm0_forwarding_pauses_while_op_relays(self):
    self.assertEqual(0, lib.safety_fwd_hook(2, FSM0))
    self._op_brakes()
    self._fsm0(FSM0_ACTIVE)
    self.assertTrue(self._relay0(tracking(FSM0_ACTIVE)))
    self.assertEqual(-1, lib.safety_fwd_hook(2, FSM0))
    lib.set_timer(1_025_001)
    self.assertEqual(0, lib.safety_fwd_hook(2, FSM0))

  def test_fsm0_not_without_the_brake_test_flag(self):
    self.setUp(C1_LONG)
    self._fsm0(FSM0_ACTIVE)
    self.assertFalse(self._relay0(FSM0_ACTIVE))


class TestVolvoC1AccBrakeGrace(unittest.TestCase):
  """ACC's brake pressure bleeds off after the status clears: while ACC stays active it isn't the driver's for 1 s."""
  def setUp(self):
    self.assertEqual(0, lib.set_safety_hooks(VOLVO, C1_LONG))
    lib.init_tests()
    lib.set_timer(1_000_000)

  def _state(self, status, pressure, acc_active):
    lib.safety_rx_hook(packet((FSM0, FSM0_ACTIVE if acc_active else FSM0_OFF, 2)))
    lib.safety_rx_hook(packet(packer.make_can_msg('BrakeMessages', 0, {'BrakeStatus': status, 'BrakePress0': 60 if pressure else 0})))
    lib.safety_rx_hook(packet(packer.make_can_msg('PedalandBrake', 0, {'BrakePedalActive': int(pressure)})))
    return bool(lib.get_brake_pressed_prev())

  def test_pressure_after_acc_braking_is_not_the_driver(self):
    self.assertFalse(self._state(5, True, True))
    lib.set_timer(1_500_000)
    self.assertFalse(self._state(0, True, True))  # route 0000001b at 89.3 s: status 0, pressure still up
    lib.set_timer(2_400_000)
    self.assertFalse(self._state(0, True, True))  # 0.9 s after the last status 5 (seen at 1.5 s, before the status 0 frame)
    lib.set_timer(2_500_001)
    self.assertTrue(self._state(0, True, True))

  def test_acc_off_ends_the_grace(self):
    self.assertFalse(self._state(5, True, True))
    self.assertTrue(self._state(0, True, False))  # the driver's tap cancels ACC

  def test_no_grace_without_acc_braking_first(self):
    self.assertTrue(self._state(0, True, True))


def warning(dat: bytes) -> bytes:
  return dat[:3] + bytes([dat[3] | 0x03]) + dat[4:]


class TestVolvoC1CollisionWarning(TestVolvoC1Fsm0Relay):
  """City Safety: from the camera's collision warning (FSM0 byte 3 bits 1-0, route 00000030 at 379.1 s) the camera's own
  0x160, 0x280 and FSM0 reach the car untouched for 3 s, whatever bits its automatic braking uses."""
  def _op_long(self):
    self.assertTrue(lib.safety_tx_hook(packet((ACC_REQUEST, with_request(REQUEST, 0), 0))))
    lib.safety_rx_hook(packet((ACC_MODE, MODE_DRIVE, 2)))
    self.assertTrue(lib.safety_tx_hook(packet((ACC_MODE, with_mode(MODE_DRIVE, 2, 0), 0))))

  def test_warning_hands_everything_to_the_camera(self):
    self._fsm0(FSM0_ACTIVE)
    self._op_long()
    self.assertEqual(-1, lib.safety_fwd_hook(2, ACC_REQUEST))
    self._fsm0(warning(FSM0_ACTIVE))
    self.assertTrue(lib.get_controls_allowed())  # no disengagement: the camera simply has it
    for addr in (ACC_REQUEST, ACC_MODE, FSM0):
      self.assertEqual(0, lib.safety_fwd_hook(2, addr))  # OP's last frame was just now
    self.assertFalse(lib.safety_tx_hook(packet((ACC_REQUEST, with_request(REQUEST, 0), 0))))
    self.assertFalse(lib.safety_tx_hook(packet((ACC_MODE, with_mode(MODE_DRIVE, 2, 0), 0))))
    self.assertFalse(lib.safety_tx_hook(packet((ACC_REQUEST, REQUEST, 0))))  # not even an unchanged copy

  def test_warning_ends_op_braking_and_its_relays(self):
    self._fsm0(FSM0_ACTIVE)
    self._op_brakes()
    self._car(BRAKE_ACC)
    self.assertTrue(self._relay(masked(BRAKE_ACC)))
    self.assertTrue(self._relay0(tracking(FSM0_ACTIVE)))
    self._fsm0(warning(FSM0_ACTIVE))
    self.assertFalse(self._relay(masked(BRAKE_ACC)))
    self.assertFalse(self._relay0(tracking(warning(FSM0_ACTIVE))))
    self.assertFalse(lib.safety_tx_hook(packet((ACC_REQUEST, with_flags(with_request(REQUEST, -12), 1, 1), 0))))
    self.assertEqual(2, lib.safety_fwd_hook(0, BRAKE_MSGS))  # the car's real brake status reaches the camera
    self.assertEqual(0, lib.safety_fwd_hook(2, FSM0))

  def test_lockout_lasts_3_s_after_the_last_warning_frame(self):
    self._fsm0(warning(FSM0_ACTIVE))
    lib.set_timer(1_000_000 + 2_900_000)
    self._fsm0(warning(FSM0_ACTIVE))  # still warning: the 3 s run from here
    lib.set_timer(1_000_000 + 5_800_000)
    self._fsm0(FSM0_ACTIVE)
    lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST, 2)))
    self.assertFalse(lib.safety_tx_hook(packet((ACC_REQUEST, with_request(REQUEST, 0), 0))))
    lib.set_timer(1_000_000 + 5_900_001)
    lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST, 2)))
    self._op_long()

  def test_self_cancel_code_is_not_a_warning(self):
    self._fsm0(bytes.fromhex("b1906f100000638e"))  # byte 3 = 0x10, the camera's own cancel
    self._op_long()


if __name__ == "__main__":
  unittest.main()


# Phase C2: OP holds after its own stop while the camera is in standby (route 00000040 frames)
FSM0_STANDBY = bytes.fromhex("b1906f102000638a")  # after the cancel/fault: main on, not active, reason 0x10
FSM0_HELD = bytes.fromhex("b1906f002000638e")  # OP's copy for the car: ACCStatusActive set, reason cleared
BUTTONS_STOCK = bytes.fromhex("f8b1906f00008000")
CANCEL_STOCK = bytes.fromhex("f8b1906f00008010")


class TestVolvoC1Hold(unittest.TestCase):
  def setUp(self):
    lib.set_alternative_experience(0)
    self.assertEqual(0, lib.set_safety_hooks(VOLVO, C1_BRAKE_TEST))
    lib.init_tests()
    lib.set_timer(1_000_000)
    lib.safety_rx_hook(packet((0x10, BUTTONS_STOCK, 0)))
    self._cam(FSM0_ACTIVE)
    lib.set_controls_allowed(True)
    lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST, 2)))
    lib.safety_rx_hook(packet((ACC_MODE, MODE_DRIVE, 2)))
    self._speed(0)

  def _cam(self, fsm0):
    lib.safety_rx_hook(packet((FSM0, fsm0, 2)))

  def _speed(self, kph):
    for _ in range(6):
      lib.safety_rx_hook(packet(packer.make_can_msg('VehicleSpeed1', 0, {'VehicleSpeed': kph})))

  def _tx(self, addr, dat, bus=0):
    return bool(lib.safety_tx_hook(packet((addr, dat, bus))))

  def _stop(self):
    self.assertTrue(self._tx(ACC_REQUEST, stopping(REQUEST, 1, 1, 0)))  # OP's stopping frame at the standstill

  def _hold(self):
    self._stop()
    self.assertTrue(self._tx(0x10, CANCEL_STOCK, bus=2))  # the camera only
    self._cam(FSM0_STANDBY)
    self.assertTrue(lib.get_controls_allowed())

  def test_fsm0_byte7_bit4_cleared_never_set(self):
    # handoff 0.33: the captured active 0x30 is often the camera's last before standby (0x9e: byte 7 bit 4); OP may clear it
    active_9e = FSM0_ACTIVE[:7] + bytes([0x9e])
    for _ in range(5):  # the camera's 0x9e frames fill the live store: setUp's 0x8e is gone from it
      self._cam(active_9e)
    self._hold()
    self.assertTrue(self._tx(FSM0, active_9e))
    self.assertTrue(self._tx(FSM0, FSM0_ACTIVE))  # 0x8e: cleared
    TestVolvoC1Hold.setUp(self)  # captured 0x8e: never set by OP
    self._hold()
    self.assertTrue(self._tx(FSM0, FSM0_ACTIVE))
    self.assertFalse(self._tx(FSM0, active_9e))

  def _keep_sending(self):
    lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST, 2)))  # the camera keeps sending in standby
    self.assertTrue(self._tx(ACC_REQUEST, stopping(REQUEST, 0, 1, 0)))

  def test_hold_after_ops_stop(self):
    self._hold()
    self.assertTrue(self._tx(FSM0, FSM0_HELD))
    self.assertTrue(self._tx(ACC_REQUEST, stopping(REQUEST, 0, 1, 0)))
    self.assertTrue(self._tx(ACC_MODE, MODE_BRAKE[:5] + bytes([0, MODE_BRAKE[6], 0])))
    self.assertEqual(-1, lib.safety_fwd_hook(2, FSM0))  # the camera's standby 0x30 stays off the car

  def test_only_the_hold_in_the_hold(self):
    self._hold()
    self.assertFalse(self._tx(ACC_REQUEST, REQUEST))  # no stopping bit: no driving off
    self.assertFalse(self._tx(ACC_REQUEST, stopping(REQUEST, 0, 0, 0)))  # flag B off
    self.assertFalse(self._tx(ACC_MODE, MODE_DRIVE))
    self.assertFalse(self._tx(FSM0, FSM0_STANDBY[:7] + bytes([0x8f])))  # tracking: only the active bit may differ
    self.assertFalse(self._tx(FSM0, bytes([0xb2]) + FSM0_HELD[1:]))

  def test_no_hold_without_ops_stop(self):
    self._cam(FSM0_STANDBY)  # the camera cancelled on its own
    self.assertFalse(lib.get_controls_allowed())
    self.assertFalse(self._tx(FSM0, FSM0_HELD))

  def test_no_hold_after_the_arm_window(self):
    self._stop()
    lib.set_timer(1_000_000 + 2_000_000)
    self._cam(FSM0_STANDBY)
    self.assertFalse(lib.get_controls_allowed())

  def test_camera_only_cancel_needs_ops_stop(self):
    self.assertFalse(self._tx(0x10, CANCEL_STOCK, bus=2))
    self._speed(3)
    self._stop()
    self._speed(10)
    self.assertFalse(self._tx(0x10, CANCEL_STOCK, bus=2))  # moving

  def _ends(self):
    self.assertFalse(lib.get_controls_allowed())
    self.assertFalse(self._tx(FSM0, FSM0_HELD))
    self.assertFalse(self._tx(ACC_REQUEST, stopping(REQUEST, 0, 1, 0)))

  def test_gas_ends_the_hold(self):
    self._hold()
    lib.safety_rx_hook(packet(packer.make_can_msg('PedalandBrake', 0, {'AccPedal': 30})))
    self._cam(FSM0_STANDBY)
    self._ends()

  def test_moving_ends_the_hold(self):
    self._hold()
    self._speed(2)
    self._ends()

  def test_the_hold_times_out(self):
    self._hold()
    t = 1_000_000
    for _ in range(198):  # VOLVO_C1_C2_MAX_US: 200 s, inside the V40's 240 s factory service-brake limit
      t += 1_000_000
      lib.set_timer(t)
      self._keep_sending()
      self._cam(FSM0_STANDBY)
    self.assertTrue(lib.get_controls_allowed())  # held 198 s
    for _ in range(3):
      t += 1_000_000
      lib.set_timer(t)
      lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST, 2)))
      self._tx(ACC_REQUEST, stopping(REQUEST, 0, 1, 0))
      self._cam(FSM0_STANDBY)
    self._ends()

  def test_op_stopping_ends_the_hold(self):
    self._hold()
    lib.set_timer(1_000_000 + 200_000)
    self._cam(FSM0_STANDBY)
    self._ends()


# C3: the camera shown the ECM's ACC state as off for OP's stop (route 00000041 frames)
ECM_ACC_ON = bytes.fromhex("7047e6f11a72a71c")  # SpeedTargetACC 35.5 km/h
ECM_ACC_OFF = bytes.fromhex("7000e6f11a72a71c")
ECM7_ON = bytes.fromhex("5036b293633fd74b")
ECM7_OFF = bytes.fromhex("5036b293623fd74b")


class TestVolvoC1C3(TestVolvoC1Hold):
  def setUp(self):
    super().setUp()
    lib.safety_rx_hook(packet((0x2C5, ECM_ACC_ON, 0)))
    lib.safety_rx_hook(packet((0x2B5, ECM7_ON, 0)))

  def test_ecm_acc_off_to_the_camera_while_op_stops(self):
    self.assertFalse(self._tx(0x2C5, ECM_ACC_OFF, bus=2))  # not before OP's stopping frames
    self._speed(2)
    self._stop()
    self.assertTrue(self._tx(0x2C5, ECM_ACC_OFF, bus=2))
    self.assertTrue(self._tx(0x2B5, ECM7_OFF, bus=2))
    self.assertEqual(-1, lib.safety_fwd_hook(0, 0x2C5))  # the car's own frame stays off the camera meanwhile
    self.assertFalse(self._tx(0x2C5, bytes.fromhex("7000e6f11a72a71d"), bus=2))  # only the ACC state may change
    self.assertFalse(self._tx(0x2B5, ECM7_ON[:3] + bytes([0x00]) + ECM7_ON[4:], bus=2))
    self.assertFalse(self._tx(0x2C5, ECM_ACC_OFF, bus=0))

  def test_no_ecm_acc_off_at_speed(self):
    self._stop()
    self._speed(20)
    self.assertFalse(self._tx(0x2C5, ECM_ACC_OFF, bus=2))

  def test_hold_entered_just_before_the_standstill(self):
    self._speed(2)
    self._stop()
    self._cam(FSM0_STANDBY)  # the camera to standby while rolling at 2 km/h
    self.assertTrue(lib.get_controls_allowed())
    self.assertTrue(self._tx(FSM0, FSM0_HELD))
    self._speed(0)
    self._cam(FSM0_STANDBY)
    self.assertTrue(lib.get_controls_allowed())
    self._speed(1)  # moving again after the standstill: the end
    self._ends()

  def test_rolling_too_fast_ends_the_hold(self):
    self._speed(2)
    self._stop()
    self._cam(FSM0_STANDBY)
    self._speed(6)
    self._ends()


# ECM-led exit (route 00000060): 0x145 byte 7 bits 1-0 = the ECM's ACC state; the hold ended on the gas with the ECM engaged
ECM3_ENGAGED = bytes.fromhex("b91068fc8dee11ff")  # holding: byte0 0xB9, byte7 0xFF (engaged)
ECM3_DROPPED = bytes.fromhex("a11068fc8dea51fe")  # 40 ms after the camera's standby reached it: byte7 0xFE (main on, not engaged)
REQUEST_STANDBY = bytes.fromhex("9000dfd404d001bf")  # the camera's 0x160 in standby: byte 2 bit 1 and byte 3 bit 7 set
REQUEST_EXIT = bytes.fromhex("9000dd5404d001bf")  # ... with both standby markers cleared
REQUEST_STANDBY_MASKED = bytes.fromhex("00000a940400013f")
REQUEST_EXIT_MASKED = bytes.fromhex("000008140400013f")
FSM0_REPLAY = FSM0_ACTIVE  # OP's 0x30 in the exit: the captured clean active frame (the live ones are standby)
MODE_STANDBY = bytes.fromhex("4000000000fcdc00")  # the camera's 0x280 in standby (brake mode, target 0xfc)
MODE_EXIT = bytes.fromhex("400000000000dc00")  # the hold's brake mode, target 0, no traction (OP's in route 60)


class TestVolvoC1EcmExit(unittest.TestCase):
  setUp = TestVolvoC1Hold.setUp
  _cam = TestVolvoC1Hold._cam
  _speed = TestVolvoC1Hold._speed
  _tx = TestVolvoC1Hold._tx
  _stop = TestVolvoC1Hold._stop
  _hold = TestVolvoC1Hold._hold

  def _ecm(self, dat=ECM3_ENGAGED):
    lib.safety_rx_hook(packet((0x145, dat, 0)))

  def _standby_frames(self):
    lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST_STANDBY, 2)))
    lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST_STANDBY_MASKED, 2)))
    lib.safety_rx_hook(packet((ACC_MODE, MODE_STANDBY, 2)))
    self._cam(FSM0_STANDBY)

  def _gas(self):
    lib.safety_rx_hook(packet(packer.make_can_msg('PedalandBrake', 0, {'AccPedal': 30})))

  def _gas_exit(self):
    self._ecm()
    self._hold()
    self._standby_frames()
    self._gas()
    self.assertFalse(lib.get_controls_allowed())

  def _exit_frames_ok(self):
    return (self._tx(FSM0, FSM0_REPLAY) and self._tx(ACC_REQUEST, REQUEST_EXIT) and
            self._tx(ACC_REQUEST, REQUEST_EXIT_MASKED) and self._tx(ACC_MODE, MODE_EXIT))

  def test_gas_exit_keeps_the_active_view_until_the_ecm_drops(self):
    self._gas_exit()
    self.assertTrue(self._exit_frames_ok())  # no controls: the exit window
    self.assertEqual(-1, lib.safety_fwd_hook(2, ACC_REQUEST))  # the camera's standby 0x160 stays off the car
    self.assertEqual(-1, lib.safety_fwd_hook(2, ACC_MODE))
    self.assertEqual(-1, lib.safety_fwd_hook(2, FSM0))
    self._ecm(ECM3_DROPPED)  # OP's Cancel: the ECM drops ACC first, as in stock
    self.assertFalse(self._tx(FSM0, FSM0_REPLAY))
    self.assertFalse(self._tx(ACC_REQUEST, REQUEST_EXIT))
    self.assertFalse(self._tx(ACC_MODE, MODE_EXIT))
    self.assertNotEqual(-1, lib.safety_fwd_hook(2, ACC_REQUEST))  # now the camera's own frames reach the car
    self._ecm()
    self.assertFalse(self._tx(FSM0, FSM0_REPLAY))  # ended for good

  def test_only_the_exit_frames_in_the_exit(self):
    self._gas_exit()
    lib.set_timer(1_000_000 + 150_000)  # setUp's active camera frames age out
    self._ecm()
    self._standby_frames()
    self.assertFalse(self._tx(ACC_REQUEST, stopping(REQUEST_STANDBY, 0, 1, 0)))  # no hold flags: the driver drives off
    self.assertFalse(self._tx(ACC_REQUEST, with_flags(REQUEST_EXIT, 1, 1)))
    self.assertFalse(self._tx(ACC_REQUEST, with_request(REQUEST_EXIT, 10)))  # the camera's request only
    self.assertFalse(self._tx(ACC_REQUEST, REQUEST))  # the active template isn't a fresh camera frame
    self.assertFalse(self._tx(ACC_MODE, MODE_DRIVE))
    self.assertFalse(self._tx(ACC_MODE, with_mode(MODE_EXIT, 0, 20)))  # no traction
    self.assertFalse(self._tx(FSM0, FSM0_STANDBY[:7] + bytes([0x8f])))
    self.assertTrue(self._tx(ACC_REQUEST, REQUEST_STANDBY))  # unchanged is fine, the markers are only ever cleared

  def test_the_markers_are_never_set(self):
    self._gas_exit()
    lib.set_timer(1_000_000 + 150_000)  # the standby frames age out, only a clean one is fresh
    self._ecm()
    lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST_EXIT, 2)))
    self.assertTrue(self._tx(ACC_REQUEST, REQUEST_EXIT))
    self.assertFalse(self._tx(ACC_REQUEST, REQUEST_STANDBY))

  def test_no_exit_when_the_ecm_is_not_engaged(self):
    self._ecm(ECM3_DROPPED)
    self._hold()
    self._standby_frames()
    self._gas()
    self.assertFalse(self._tx(FSM0, FSM0_REPLAY))
    self.assertFalse(self._tx(ACC_REQUEST, REQUEST_EXIT))

  def test_exit_times_out(self):
    self._gas_exit()
    t = 1_000_000
    for _ in range(9):
      t += 100_000
      lib.set_timer(t)
      self._ecm()
      self._standby_frames()
      self.assertTrue(self._exit_frames_ok())
    lib.set_timer(t + 150_000)
    self._ecm()
    self._standby_frames()
    self.assertFalse(self._tx(FSM0, FSM0_REPLAY))

  def test_exit_ends_when_the_ecm_goes_quiet(self):
    self._gas_exit()
    lib.set_timer(1_000_000 + 150_000)
    self._standby_frames()
    self.assertFalse(self._tx(ACC_REQUEST, REQUEST_EXIT))

  def test_exit_ends_when_the_camera_comes_back(self):
    self._gas_exit()
    self._cam(FSM0_ACTIVE)
    self.assertFalse(self._tx(FSM0, FSM0_REPLAY))

  def test_exit_ends_above_15_kph(self):
    self._gas_exit()
    self._speed(10)
    self.assertTrue(self._exit_frames_ok())
    self._speed(16)
    self.assertFalse(self._tx(FSM0, FSM0_REPLAY))

  def test_exit_frame_in_the_hold_only_with_the_ecm_engaged(self):
    # OP may switch to the exit frames a frame before the panda sees the gas (or on its own hold end)
    self._ecm()
    self._hold()
    self._standby_frames()
    self.assertTrue(self._tx(ACC_REQUEST, REQUEST_EXIT))
    self._ecm(ECM3_DROPPED)
    self.assertFalse(self._tx(ACC_REQUEST, REQUEST_EXIT))


FSM3 = 0x270
FSM3_CLEAN = bytes.fromhex("0000ffff87000000")  # the camera's 0x270 (route 60): no counter or checksum
FSM3_CANCEL = bytes.fromhex("0000ffff87000100")  # with its own ACC cancel (byte 6 bit 0), 69.06-74.09 in route 60's hold


class TestVolvoC1Fsm3Mask(unittest.TestCase):
  setUp = TestVolvoC1Hold.setUp
  _cam = TestVolvoC1Hold._cam
  _speed = TestVolvoC1Hold._speed
  _tx = TestVolvoC1Hold._tx
  _stop = TestVolvoC1Hold._stop
  _hold = TestVolvoC1Hold._hold
  _keep_sending = TestVolvoC1Hold._keep_sending
  _ecm = TestVolvoC1EcmExit._ecm
  _standby_frames = TestVolvoC1EcmExit._standby_frames
  _gas = TestVolvoC1EcmExit._gas
  _gas_exit = TestVolvoC1EcmExit._gas_exit

  def _fsm3(self, dat=FSM3_CANCEL):
    lib.safety_rx_hook(packet((FSM3, dat, 2)))

  def test_cancel_masked_in_the_hold(self):
    self._hold()
    self._fsm3()
    self.assertTrue(self._tx(FSM3, FSM3_CLEAN))
    self.assertEqual(-1, lib.safety_fwd_hook(2, FSM3))  # the camera's cancel stays off the ECM

  def test_masked_in_the_stop(self):
    self._stop()  # OP's stopping frame opens the window before the hold
    self._fsm3()
    self.assertTrue(self._tx(FSM3, FSM3_CLEAN))

  def test_only_the_cancel_bit_is_cleared(self):
    self._hold()
    self._fsm3(FSM3_CLEAN)
    self.assertFalse(self._tx(FSM3, FSM3_CANCEL))  # never set
    self.assertFalse(self._tx(FSM3, FSM3_CLEAN[:2] + bytes([0x10]) + FSM3_CLEAN[3:]))  # the camera's lead bytes unchanged
    self.assertFalse(self._tx(FSM3, FSM3_CLEAN[:6] + bytes([0x02, 0x00])))
    self.assertTrue(self._tx(FSM3, FSM3_CLEAN))

  def test_needs_a_fresh_camera_frame(self):
    self._hold()
    self.assertFalse(self._tx(FSM3, FSM3_CLEAN))  # none seen yet
    self._fsm3()
    lib.set_timer(1_000_000 + 150_000)
    self._keep_sending()
    self.assertFalse(self._tx(FSM3, FSM3_CLEAN))

  def test_not_outside_the_stop(self):
    self._fsm3()
    self.assertFalse(self._tx(FSM3, FSM3_CLEAN))  # controls, but no stop of OP's
    self.assertNotEqual(-1, lib.safety_fwd_hook(2, FSM3))

  def test_not_without_the_brake_test(self):
    self.assertEqual(0, lib.set_safety_hooks(VOLVO, C1_BRAKE_TEST & ~32))
    lib.init_tests()
    lib.set_controls_allowed(True)
    self._fsm3()
    self.assertFalse(self._tx(FSM3, FSM3_CLEAN))
    self.assertNotEqual(-1, lib.safety_fwd_hook(2, FSM3))

  def test_masked_in_the_ecm_exit(self):
    self._gas_exit()
    self._fsm3()
    self.assertTrue(self._tx(FSM3, FSM3_CLEAN))  # no controls: the exit window
    self.assertEqual(-1, lib.safety_fwd_hook(2, FSM3))
    self._ecm(ECM3_DROPPED)  # the ECM dropped ACC first: the camera's own 0x270 may follow, as in stock (route 5d)
    self.assertFalse(self._tx(FSM3, FSM3_CLEAN))
    self.assertNotEqual(-1, lib.safety_fwd_hook(2, FSM3))

  def test_not_after_the_hold_without_an_exit(self):
    self._ecm(ECM3_DROPPED)
    self._hold()
    self._standby_frames()
    self._gas()
    self._fsm3()
    self.assertFalse(self._tx(FSM3, FSM3_CLEAN))
    self.assertNotEqual(-1, lib.safety_fwd_hook(2, FSM3))

  def test_forwarded_when_op_stops_sending(self):
    self._hold()
    self._fsm3()
    self.assertTrue(self._tx(FSM3, FSM3_CLEAN))
    lib.set_timer(1_000_000 + 150_000)
    self._keep_sending()  # still in the hold
    self.assertNotEqual(-1, lib.safety_fwd_hook(2, FSM3))  # fail safe: OP's copy gone, the camera's gets through

  def test_collision_warning_forwards(self):
    self._hold()
    self._fsm3()
    self.assertTrue(self._tx(FSM3, FSM3_CLEAN))
    self._cam(warning(FSM0_ACTIVE))
    self.assertFalse(self._tx(FSM3, FSM3_CLEAN))
    self.assertNotEqual(-1, lib.safety_fwd_hook(2, FSM3))


FSM5 = 0x355
FSM5_ACTIVE = bytes.fromhex("cb2f000808aa2000")  # route 65 at the standstill, camera active: byte 0 0xCB, byte 2 speed 0
FSM5_STANDBY = bytes.fromhex("cf2f000808552000")  # 105.768: ACC on but not engaged (byte 0 bit 2), byte 5 alternates 0x55/0xAA
FSM5_REPLAY_A = bytes.fromhex("cb2f000808552000")  # OP's copy of the standby frame: byte 0 the active 0xCB
FSM5_REPLAY_B = bytes.fromhex("cb2f000808aa2000")


class TestVolvoC1Fsm5Replay(unittest.TestCase):
  _cam = TestVolvoC1Hold._cam
  _speed = TestVolvoC1Hold._speed
  _tx = TestVolvoC1Hold._tx
  _stop = TestVolvoC1Hold._stop
  _hold = TestVolvoC1Hold._hold
  _keep_sending = TestVolvoC1Hold._keep_sending
  _ecm = TestVolvoC1EcmExit._ecm
  _standby_frames = TestVolvoC1EcmExit._standby_frames
  _gas = TestVolvoC1EcmExit._gas
  _gas_exit = TestVolvoC1EcmExit._gas_exit

  def setUp(self):
    TestVolvoC1Hold.setUp(self)
    self._fsm5(FSM5_ACTIVE)  # captured while the camera's ACC is active
    self._ecm()  # the ECM has ACC engaged

  def _fsm5(self, dat=FSM5_STANDBY):
    lib.safety_rx_hook(packet((FSM5, dat, 2)))

  def test_replayed_in_the_hold(self):
    self._hold()
    self._fsm5()
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_A))
    self.assertEqual(-1, lib.safety_fwd_hook(2, FSM5))  # the camera's "not engaged" stays off the ECM
    self._fsm5(FSM5_STANDBY[:5] + bytes([0xAA]) + FSM5_STANDBY[6:])
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_B))

  def test_replayed_in_the_stop(self):
    self._stop()  # OP's stopping frame opens the window before the hold
    self._fsm5()
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_A))

  def test_byte5_alternates(self):
    self._hold()
    self._fsm5()
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_A))
    self.assertFalse(self._tx(FSM5, FSM5_REPLAY_A))  # the same parity twice
    self.assertFalse(self._tx(FSM5, FSM5_REPLAY_A[:5] + bytes([0x00]) + FSM5_REPLAY_A[6:]))  # only 0x55/0xAA
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_B))
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_A))
    lib.set_timer(1_000_000 + 300_000)  # past OP's last copy: either value starts it again
    self._ecm()
    self._keep_sending()
    self._fsm5()
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_A))

  def test_only_the_active_byte0(self):
    self._hold()
    self._ecm(ECM3_RELEASED)  # the ECM engaged, out of its hold
    self._fsm5()
    self.assertFalse(self._tx(FSM5, FSM5_STANDBY[:5] + bytes([0xAA]) + FSM5_STANDBY[6:]))  # the standby 0xCF: not outside b9
    self.assertFalse(self._tx(FSM5, bytes([0xC0]) + FSM5_REPLAY_A[1:]))
    self.assertFalse(self._tx(FSM5, FSM5_REPLAY_A[:2] + bytes([0x05]) + FSM5_REPLAY_A[3:]))  # the camera's speed unchanged
    self.assertFalse(self._tx(FSM5, FSM5_REPLAY_A[:4] + bytes([0x0A]) + FSM5_REPLAY_A[5:]))  # and its road sign
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_A))

  def test_cf_only_in_the_ecm_hold(self):
    # handoff 0.33: the active camera's own 0x355 reads 0xCF from the ECM's b9 to the resume (route 77, 8e 475.66 / 484.37)
    self._hold()
    self._fsm5()
    self.assertTrue(self._tx(FSM5, bytes([0xCF]) + FSM5_REPLAY_A[1:]))  # ECM3_ENGAGED is the b9 hold
    self.assertFalse(self._tx(FSM5, bytes([0xC7]) + FSM5_REPLAY_B[1:]))  # only bit 2 on top of the active byte 0
    self._ecm(ECM3_RELEASED)
    self._fsm5()
    self.assertFalse(self._tx(FSM5, bytes([0xCF]) + FSM5_REPLAY_B[1:]))
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_B))

  def test_needs_a_captured_active_frame(self):
    TestVolvoC1Hold.setUp(self)  # a fresh drive: no 0x355 seen while the camera was active
    self._ecm()
    self._hold()
    self._fsm5()
    self.assertFalse(self._tx(FSM5, FSM5_REPLAY_A))
    self.assertNotEqual(-1, lib.safety_fwd_hook(2, FSM5))

  def test_not_captured_from_a_standby_camera(self):
    self._hold()  # the camera in standby
    other = bytes([0xC3]) + FSM5_STANDBY[1:]  # byte 0 bit 2 clear, but the camera's ACC isn't active: not captured
    self._fsm5(other)
    self.assertFalse(self._tx(FSM5, other))
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_A))  # still the active 0xCB from before the standby

  def test_needs_a_fresh_camera_frame(self):
    self._hold()
    lib.set_timer(1_000_000 + 150_000)
    self._keep_sending()
    self._ecm()
    self.assertFalse(self._tx(FSM5, FSM5_REPLAY_A))  # no camera frame in the last 100 ms
    self._fsm5()
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_A))

  def test_not_once_the_ecm_dropped(self):
    self._hold()
    self._fsm5()
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_A))
    self._ecm(ECM3_DROPPED)  # route 66: the ECM dropped ACC first, the camera's 0x355 follows as in stock
    self._fsm5()
    self.assertFalse(self._tx(FSM5, FSM5_REPLAY_B))
    self.assertNotEqual(-1, lib.safety_fwd_hook(2, FSM5))

  def test_not_outside_the_stop(self):
    self._fsm5()
    self.assertFalse(self._tx(FSM5, FSM5_REPLAY_A))  # controls, but no stop of OP's
    self.assertNotEqual(-1, lib.safety_fwd_hook(2, FSM5))

  def test_not_without_the_brake_test(self):
    self.assertEqual(0, lib.set_safety_hooks(VOLVO, C1_BRAKE_TEST & ~32))
    lib.init_tests()
    lib.set_controls_allowed(True)
    self._cam(FSM0_ACTIVE)
    self._fsm5(FSM5_ACTIVE)
    self._fsm5()
    self.assertFalse(self._tx(FSM5, FSM5_REPLAY_A))
    self.assertNotEqual(-1, lib.safety_fwd_hook(2, FSM5))

  def test_replayed_in_the_ecm_exit(self):
    self._gas_exit()
    self._fsm5()
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_A))  # no controls: the exit window
    self.assertEqual(-1, lib.safety_fwd_hook(2, FSM5))
    self._ecm(ECM3_DROPPED)
    self._fsm5()
    self.assertFalse(self._tx(FSM5, FSM5_REPLAY_B))
    self.assertNotEqual(-1, lib.safety_fwd_hook(2, FSM5))

  def test_forwarded_when_op_stops_sending(self):
    self._hold()
    self._fsm5()
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_A))
    self.assertEqual(-1, lib.safety_fwd_hook(2, FSM5))
    lib.set_timer(1_000_000 + 300_000)  # 0.3 s without OP's copy, still in the hold
    self._ecm()
    self._keep_sending()
    self.assertNotEqual(-1, lib.safety_fwd_hook(2, FSM5))  # fail open: the camera's own frame gets through

  def test_collision_warning_forwards(self):
    self._hold()
    self._fsm5()
    self.assertTrue(self._tx(FSM5, FSM5_REPLAY_A))
    self._cam(warning(FSM0_ACTIVE))
    self._fsm5()
    self.assertFalse(self._tx(FSM5, FSM5_REPLAY_B))
    self.assertNotEqual(-1, lib.safety_fwd_hook(2, FSM5))


C1_TAKEOVER = C1_BRAKE_TEST | 64


class TestVolvoC1Takeover(unittest.TestCase):
  """c1v40noaeb (param 114): the camera (FSM AEB) in standby only for OP's own low-speed stop, hold and launch. It arms on the
  camera's drop right after OP's camera-only Cancel below 27 km/h; OP's frames must be the camera's captured clean active ones;
  it ends on the pedals, the ECM's drop, 45 km/h, 190 s after the camera's last clean active 0x30, or the resync."""
  def setUp(self, param=C1_TAKEOVER):
    lib.set_alternative_experience(0)
    self.assertEqual(0, lib.set_safety_hooks(VOLVO, param))
    lib.init_tests()
    self.t = 1_000_000
    lib.set_timer(self.t)
    self._speed(20)
    self._ecm(ECM3_RELEASED)
    lib.safety_rx_hook(packet((0x10, BUTTONS_STOCK, 0)))
    lib.safety_rx_hook(packet((WHEELSPEED, light(False), 0)))
    self._cam(FSM0_ACTIVE)
    lib.set_controls_allowed(True)

  def _cam(self, fsm0):
    lib.safety_rx_hook(packet((FSM0, fsm0, 2)))
    lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST, 2)))
    lib.safety_rx_hook(packet((ACC_REQUEST, REQUEST_MASKED, 2)))
    lib.safety_rx_hook(packet((ACC_MODE, MODE_DRIVE, 2)))

  def _ecm(self, dat):
    lib.safety_rx_hook(packet((0x145, dat, 0)))

  def _speed(self, kph):
    for _ in range(6):
      lib.safety_rx_hook(packet(packer.make_can_msg('VehicleSpeed1', 0, {'VehicleSpeed': kph})))

  def _tx(self, addr, dat, bus=0):
    return bool(lib.safety_tx_hook(packet((addr, dat, bus))))

  def _arm(self):
    self.assertTrue(self._tx(ACC_REQUEST, REQUEST))  # OP driving (its long) when it cancels the camera
    self.assertTrue(self._tx(0x10, CANCEL_STOCK, bus=2))  # the camera only, below 27 km/h
    self._cam(FSM0_STANDBY)
    self.assertTrue(lib.get_controls_allowed())

  def _step(self, dt_us=50_000, ecm=None):
    ecm = ECM3_RELEASED if ecm is None else ecm
    self.t += dt_us
    lib.set_timer(self.t)
    self._ecm(ecm)
    lib.safety_rx_hook(packet((WHEELSPEED, light(False), 0)))
    self._cam(FSM0_STANDBY)
    return self._tx(ACC_REQUEST, with_request(REQUEST, 2))

  def test_tracked_target_revokes_pending_camera_cancel(self):
    self.assertTrue(self._tx(ACC_REQUEST, REQUEST))
    self.assertTrue(self._tx(0x10, CANCEL_STOCK, bus=2))
    self._cam(tracking(FSM0_ACTIVE))
    self.assertFalse(self._tx(0x10, CANCEL_STOCK, bus=2))
    self._cam(FSM0_STANDBY)
    self.assertFalse(lib.get_controls_allowed())

  def test_arms_after_ops_camera_cancel_below_27(self):
    self._arm()
    self.assertTrue(self._tx(ACC_REQUEST, with_request(REQUEST, 5)))  # +0.4 drive on the active template
    self.assertTrue(self._tx(ACC_REQUEST, with_flags(with_request(REQUEST, -20), 1, 1)))  # braking
    self.assertTrue(self._tx(ACC_REQUEST, with_request(REQUEST_MASKED, 5)))  # the masked copy's own template
    self.assertTrue(self._tx(ACC_MODE, with_mode(MODE_DRIVE, 2, 40)))
    self.assertTrue(self._tx(ACC_MODE, with_mode(MODE_DRIVE, 0, 0)))
    self.assertTrue(self._tx(FSM0, FSM0_HELD))  # 0x30 active to the car
    self.assertEqual(-1, lib.safety_fwd_hook(2, FSM0))  # the camera's standby 0x30 stays off the car

  def test_no_camera_cancel_above_27(self):
    self._speed(40)
    self.assertFalse(self._tx(0x10, CANCEL_STOCK, bus=2))  # the scope: AEB stays on above
    self._cam(FSM0_STANDBY)
    self.assertFalse(lib.get_controls_allowed())

  def test_not_on_the_cameras_own_drop(self):
    self.assertTrue(self._tx(ACC_REQUEST, REQUEST))  # OP driving
    self._cam(FSM0_STANDBY)  # no Cancel from OP: the camera's own cancel drops controls as always
    self.assertFalse(lib.get_controls_allowed())

  def test_not_long_after_the_cancel(self):
    self.assertTrue(self._tx(0x10, CANCEL_STOCK, bus=2))
    self.t += 1_600_000
    lib.set_timer(self.t)
    self._ecm(ECM3_RELEASED)
    self._cam(FSM0_ACTIVE)
    self.assertTrue(self._tx(ACC_REQUEST, REQUEST))  # OP driving
    self._cam(FSM0_STANDBY)
    self.assertFalse(lib.get_controls_allowed())

  def test_not_if_the_drop_comes_above_27(self):
    self.assertTrue(self._tx(0x10, CANCEL_STOCK, bus=2))  # cancelled at 20 km/h ...
    self._speed(30)
    self.assertTrue(self._tx(ACC_REQUEST, REQUEST))
    self._cam(FSM0_STANDBY)  # ... the camera's drop at 30
    self.assertFalse(lib.get_controls_allowed())

  def test_not_with_the_ecm_off(self):
    self._ecm(ECM3_DROPPED)
    self.assertFalse(self._tx(0x10, CANCEL_STOCK, bus=2))
    self._cam(FSM0_STANDBY)
    self.assertFalse(lib.get_controls_allowed())

  def test_frames_are_the_active_template(self):
    self._arm()
    lib.safety_rx_hook(packet((ACC_REQUEST, with_byte(REQUEST, 2, 0x02), 2)))  # the live standby frames
    self.assertFalse(self._tx(ACC_REQUEST, with_byte(REQUEST, 2, 0x02)))  # standby marker byte 2 bit 1
    self.assertFalse(self._tx(ACC_REQUEST, with_byte(REQUEST, 3, 0x80)))  # standby marker byte 3 bit 7
    self.assertFalse(self._tx(ACC_REQUEST, with_byte(REQUEST, 4, 0x01)))  # anything else of the camera's
    self.assertFalse(self._tx(ACC_REQUEST, with_byte(REQUEST, 0, 0x08)))  # the stopping bit above 5 km/h
    self.assertFalse(self._tx(ACC_MODE, with_mode(MODE_DRIVE, 3, 0)))
    self.assertFalse(self._tx(ACC_MODE, with_byte(MODE_DRIVE, 4, 0x01)))

  def test_no_braking_relay_of_the_standby_0x30(self):
    self._arm()
    self.assertTrue(self._tx(ACC_REQUEST, with_flags(with_request(REQUEST, -20), 1, 1)))  # OP brakes (the relay window)
    self.assertFalse(self._tx(FSM0, FSM0_STANDBY))  # the camera's live standby frame, unchanged
    self.assertFalse(self._tx(FSM0, FSM0_STANDBY[:7] + bytes([FSM0_STANDBY[7] | 1])))  # nor with the tracking bit

  def test_limits_still_enforced(self):
    self._arm()
    self.assertFalse(self._tx(ACC_REQUEST, with_request(REQUEST, 40)))  # beyond the accel limit
    self.assertFalse(self._tx(ACC_REQUEST, with_request(REQUEST, -40)))  # beyond the brake floor
    self.assertFalse(self._tx(ACC_REQUEST, with_flags(REQUEST, 1, 0)))  # mismatched flags

  def test_the_bcm_hold_is_not_the_drivers_brake(self):
    self._arm()
    self._speed(0)
    self._ecm(ECM3_ENGAGED)
    lib.safety_rx_hook(packet((0x1B0, BRAKE_HOLD, 0)))
    lib.safety_rx_hook(packet((0x55, bytes([0, 0, 0, 1, 0, 0, 0, 0]), 0)))  # the hold's pressure bits
    self._cam(FSM0_STANDBY)
    self.assertTrue(lib.get_controls_allowed())

  def _hold(self):
    self._arm()
    self._speed(0)
    for _ in range(3):
      self._ecm(ECM3_ENGAGED)
      lib.safety_rx_hook(packet((0x1B0, BRAKE_HOLD, 0)))
      self._step(ecm=ECM3_ENGAGED)
    for _ in range(12):  # 0.6 s held, OP's frames going on (they stopping would end it)
      lib.safety_rx_hook(packet((0x1B0, BRAKE_HOLD, 0)))
      self._step(ecm=ECM3_ENGAGED)
    self.assertTrue(lib.get_controls_allowed())

  def test_resume_launches_the_takeover_hold(self):
    self._hold()
    self.assertTrue(self._tx(0x10, BUTTONS_STOCK[:7] + bytes([0x20])))

  def test_no_resume_without_the_ecm_hold(self):
    self._hold()
    self._ecm(ECM3_RELEASED)
    self.assertFalse(self._tx(0x10, BUTTONS_STOCK[:7] + bytes([0x20])))

  def test_no_resume_with_the_brake_light(self):
    self._hold()
    lib.safety_rx_hook(packet((WHEELSPEED, light(True), 0)))
    self.assertFalse(self._tx(0x10, BUTTONS_STOCK[:7] + bytes([0x20])))

  def test_resync_set_only_in_the_takeover_above_29(self):
    self._arm()
    set_ = BUTTONS_STOCK[:7] + bytes([0x80])
    self.assertFalse(self._tx(0x10, set_, bus=2))  # 20 km/h
    self._speed(35)
    self._step()
    self.assertTrue(self._tx(0x10, set_, bus=2))
    self.assertFalse(self._tx(0x10, set_, bus=0))  # never to the ECM

  def test_no_resync_after_the_driver_took_over(self):
    self._arm()
    self._speed(35)
    lib.safety_rx_hook(packet(packer.make_can_msg('PedalandBrake', 0, {'AccPedal': 30})))
    self._cam(FSM0_STANDBY)
    self.assertFalse(lib.get_controls_allowed())
    self.assertFalse(self._tx(0x10, BUTTONS_STOCK[:7] + bytes([0x80]), bus=2))

  def test_clean_resync_keeps_the_controls(self):
    self._arm()
    self._speed(35)
    self._step()
    self._cam(FSM0_ACTIVE)  # the camera back on after OP's Set: ACC is the camera's again, OP engaged
    self.assertTrue(lib.get_controls_allowed())
    self.assertTrue(self._tx(ACC_REQUEST, with_request(REQUEST, 5)))  # OP long on the live frames again
    self.t += 200_000  # past the button relay window of the last Cancel
    lib.set_timer(self.t)
    self.assertFalse(self._tx(0x10, CANCEL_STOCK, bus=2))  # above 27: no new takeover

  def test_gas_ends_it_and_the_exit_runs(self):
    self._arm()
    lib.safety_rx_hook(packet(packer.make_can_msg('PedalandBrake', 0, {'AccPedal': 30})))
    self._cam(FSM0_STANDBY)
    self.assertFalse(lib.get_controls_allowed())
    self.assertTrue(self._tx(FSM0, FSM0_HELD))  # the ECM-led exit until the ECM drops
    self._ecm(ECM3_DROPPED)
    self.assertFalse(self._tx(FSM0, FSM0_HELD))

  def test_the_ecms_drop_ends_it(self):
    self._arm()
    self._step(ecm=ECM3_DROPPED)
    self.assertFalse(lib.get_controls_allowed())

  def test_too_fast_ends_it_with_the_exit(self):
    self._arm()
    self._speed(46)
    self._step()
    self.assertFalse(lib.get_controls_allowed())
    self.assertTrue(self._tx(FSM0, FSM0_HELD))  # the exit runs at this speed for the takeover

  def test_ends_before_the_template_ceiling(self):
    self._arm()
    steps = 0
    while self._step() and steps < 4000:
      steps += 1
    self.assertFalse(lib.get_controls_allowed())
    held_s = steps * 0.05
    self.assertGreater(held_s, 185.)
    self.assertLess(held_s, 191.)  # VOLVO_C1_TKO_MAX_US after the last active 0x30, inside the 200 s replay ceiling
    self.assertTrue(self._tx(FSM0, FSM0_HELD))  # the exit's 0x30 replay is still inside it

  def test_not_without_the_param(self):
    self.setUp(C1_BRAKE_TEST)
    lib.set_controls_allowed(True)
    self._cam(FSM0_ACTIVE)
    self.assertFalse(self._tx(0x10, CANCEL_STOCK, bus=2))
    self._cam(FSM0_STANDBY)
    self.assertFalse(lib.get_controls_allowed())  # no takeover: standby drops controls as normal


# Pull-away (param 178, v40_pullaway_spec.md): route 70's no-lead stock hold at 470.6 s
C1_PULLAWAY = C1_BRAKE_TEST | 128
PA_REQUEST_1 = bytes.fromhex("9800dd5404d001bf")  # type 1 (byte 7 bit 7), stopping bit (byte 0 bit 3) set, request -1
PA_REQUEST_0 = bytes.fromhex("080008140400013f")  # type 0
PA_MODE = bytes.fromhex("40000000001cdc00")  # brake mode, traction 0, SpeedTarget 28
BRAKE_HOLD = bytes.fromhex("fc00e0000000c000")  # 0x1B0 byte 2 0xE0: the brake module holds
ECM3_RELEASED = bytes([0xa1]) + ECM3_ENGAGED[1:]  # the Resume took the ECM out of its hold, still engaged
ECM3_HOLD_DROPPED = bytes([0xb9]) + ECM3_DROPPED[1:]  # holding, ACC not engaged
FSM0_CANCEL_REASON = bytes.fromhex("b1906f100000638e")  # active with a cancel reason in byte 3
FSM0_WARNING = bytes.fromhex("b1906f010000638e")  # the collision warning
WHEELSPEED = 0xF5


def pa_frame(dat: bytes, counts: int = 5) -> bytes:
  return bytes([dat[0] & 0xF7]) + dat[1:7] + bytes([(dat[7] & 0x80) | (counts + 64)])


def light(on: bool, inverse: bool | None = None) -> bytes:
  inverse = (not on) if inverse is None else inverse
  return bytes([0, 0, 0, (0x80 if on else 0) | (0x40 if inverse else 0), 0, 0, 0, 0])


def with_byte(dat: bytes, i: int, mask: int) -> bytes:
  out = bytearray(dat)
  out[i] ^= mask
  return bytes(out)


class TestVolvoC1PullAway(unittest.TestCase):
  """The car (50 Hz) and the camera in a stock no-lead hold; OP sends a copy of each camera 0x160 type every step."""
  def setUp(self, param=C1_PULLAWAY):
    lib.set_alternative_experience(0)
    self.assertEqual(0, lib.set_safety_hooks(VOLVO, param))
    lib.init_tests()
    self.t = 1_000_000
    lib.set_timer(self.t)
    self.kph = 0
    self.gas = 0
    self.car = {WHEELSPEED: light(False), BRAKE_MSGS: BRAKE_HOLD, 0x145: ECM3_ENGAGED}
    self.cam = {FSM0: FSM0_ACTIVE, FSM3: FSM3_CLEAN, ACC_MODE: PA_MODE}
    self.requests = [PA_REQUEST_1, PA_REQUEST_0]
    self.op = None  # OP's request while it sends
    self._feed()
    lib.set_controls_allowed(True)

  def _feed(self):
    lib.safety_rx_hook(packet(packer.make_can_msg('VehicleSpeed1', 0, {'VehicleSpeed': self.kph})))
    lib.safety_rx_hook(packet(packer.make_can_msg('PedalandBrake', 0, {'AccPedal': self.gas})))
    for addr, dat in self.car.items():
      if dat is not None:
        lib.safety_rx_hook(packet((addr, dat, 0)))
    for addr, dat in self.cam.items():
      if dat is not None:
        lib.safety_rx_hook(packet((addr, dat, 2)))
    for dat in self.requests:
      lib.safety_rx_hook(packet((ACC_REQUEST, dat, 2)))

  def _tx(self, addr, dat, bus=0):
    return bool(lib.safety_tx_hook(packet((addr, dat, bus))))

  def _send(self, counts):
    return all([self._tx(ACC_REQUEST, pa_frame(dat, counts)) for dat in self.requests])

  def _run(self, n=1, expect=None):
    for _ in range(n):
      self.t += 20_000
      lib.set_timer(self.t)
      self._feed()
      if self.op is not None:
        sent = self._send(self.op)
        if expect is not None:
          self.assertEqual(expect, sent)

  def _arm(self):
    self._run(50)  # the hold latched 1 s
    self.assertTrue(self._send(5))
    self.op = 5

  def _release(self):
    self.car[0x145] = ECM3_RELEASED
    self._run(1, expect=True)
    self.car[BRAKE_MSGS] = BRAKE_NONE
    self._run(1, expect=True)

  def _drive(self):
    self._arm()
    self._run(10, expect=True)
    self._release()
    self.assertTrue(self._tx(ACC_MODE, with_mode(PA_MODE, 2, 8)))

  def _open(self):
    self.assertEqual(-1, lib.safety_fwd_hook(2, ACC_REQUEST))  # the camera's 0x160 held back

  def _ended(self):
    self.assertEqual(0, lib.safety_fwd_hook(2, ACC_REQUEST))
    self.assertEqual(0, lib.safety_fwd_hook(2, ACC_MODE))
    for dat in (PA_REQUEST_1, PA_REQUEST_0):
      for counts in (5, 0):
        self.assertFalse(self._tx(ACC_REQUEST, pa_frame(dat, counts)))

  def test_param_gates(self):
    for param in (C1_BRAKE_TEST, C1_TAKEOVER):
      self.setUp(param)
      self._run(60)
      self.assertFalse(self._send(5), param)

  def test_arms_in_a_latched_camera_hold(self):
    self._run(45)
    self.assertFalse(self._send(5))  # latched 0.9 s
    self._run(5)
    self.assertTrue(self._send(5))
    self._open()
    self.op = 5
    self._run(100, expect=True)
    self._open()

  def test_no_arm_without_each_condition(self):
    cases = {
      'ECM not holding': lambda: self.car.update({0x145: ECM3_RELEASED}),
      'ECM not engaged': lambda: self.car.update({0x145: ECM3_HOLD_DROPPED}),
      'no ECM frames': lambda: self.car.update({0x145: None}),
      'camera standby': lambda: self.cam.update({FSM0: FSM0_STANDBY}),
      'camera cancel reason': lambda: self.cam.update({FSM0: FSM0_CANCEL_REASON}),
      'collision warning': lambda: self.cam.update({FSM0: FSM0_WARNING}),
      'camera FSM3 cancel': lambda: self.cam.update({FSM3: FSM3_CANCEL}),
      'camera flag A': lambda: self.requests.__setitem__(0, with_flags(PA_REQUEST_1, 1, 0)),
      'camera flag B': lambda: self.requests.__setitem__(1, with_flags(PA_REQUEST_0, 0, 1)),
      'camera standby marker byte 2': lambda: self.requests.__setitem__(0, with_byte(PA_REQUEST_1, 2, 0x02)),
      'camera standby marker byte 3': lambda: self.requests.__setitem__(0, with_byte(PA_REQUEST_1, 3, 0x80)),
      'brake light': lambda: self.car.update({WHEELSPEED: light(True)}),
      'implausible brake light': lambda: self.car.update({WHEELSPEED: light(False, False)}),
      'no brake light frames': lambda: self.car.update({WHEELSPEED: None}),
      'no hold': lambda: self.car.update({BRAKE_MSGS: BRAKE_NONE}),
      'moving': lambda: setattr(self, 'kph', 1),
      'gas': lambda: setattr(self, 'gas', 30),
    }
    for name, change in cases.items():
      self.setUp()
      change()
      self._run(60)
      lib.set_controls_allowed(True)
      self.assertFalse(self._send(5), name)
    self.setUp()
    self._run(60)
    lib.set_controls_allowed(False)
    self.assertFalse(self._send(5), 'no controls')

  def test_no_arm_right_after_ops_own_stop(self):
    self._run(50)
    self.assertTrue(self._tx(ACC_REQUEST, stopping(PA_REQUEST_1, 0, 1, 0)))  # OP's full stop frame
    self.assertFalse(self._send(5))
    self._run(76)
    self.assertTrue(self._send(5))

  def test_prep_only_the_prep_frame(self):
    self._arm()
    for counts in (4, 6, 0, 12, -1):
      self.assertFalse(self._tx(ACC_REQUEST, pa_frame(PA_REQUEST_1, counts)), counts)
    self.assertFalse(self._tx(ACC_REQUEST, with_request(PA_REQUEST_1, 5)))  # the stopping bit is never set
    self.assertFalse(self._tx(ACC_REQUEST, with_flags(pa_frame(PA_REQUEST_1), 1, 0)))
    self.assertFalse(self._tx(ACC_REQUEST, with_flags(pa_frame(PA_REQUEST_1), 0, 1)))
    self.assertFalse(self._tx(ACC_REQUEST, with_flags(pa_frame(PA_REQUEST_1), 1, 1)))
    for i, mask in ((0, 0x20), (0, 0x01), (1, 0x01), (2, 0x02), (3, 0x01), (3, 0x80), (4, 0x01), (6, 0x01)):
      self.assertFalse(self._tx(ACC_REQUEST, with_byte(pa_frame(PA_REQUEST_1), i, mask)), (i, mask))
    self.assertFalse(self._tx(ACC_REQUEST, pa_frame(PA_REQUEST_1)[:7] + bytes([0x45])))  # type 1 bytes as type 0
    self.assertTrue(self._tx(ACC_MODE, PA_MODE))  # the camera's 0x280 unchanged only
    self.assertFalse(self._tx(ACC_MODE, with_mode(PA_MODE, 2, 0)))
    self.assertFalse(self._tx(ACC_MODE, with_mode(PA_MODE, 1, 0x81)))
    self.assertFalse(self._tx(ACC_MODE, with_byte(PA_MODE, 5, 0x01)))
    self.assertTrue(self._send(5))

  def test_needs_a_fresh_camera_template(self):
    self._arm()
    self.requests = []
    self._run(5)  # 100 ms of OP frames without camera frames: none match
    self._ended()

  def test_release_then_drive(self):
    self._arm()
    self._run(10, expect=True)
    self.car[0x145] = ECM3_RELEASED
    self._run(1, expect=True)
    self.assertFalse(self._tx(ACC_MODE, with_mode(PA_MODE, 2, 8)))  # RELEASE: the brake module still holds
    self.assertFalse(self._tx(ACC_REQUEST, pa_frame(PA_REQUEST_1, 6)))
    self.car[BRAKE_MSGS] = BRAKE_NONE
    self._run(1, expect=True)
    self._open()
    self.assertTrue(self._tx(ACC_MODE, with_mode(PA_MODE, 2, 48)))  # 8 * 5 + 8
    self.assertFalse(self._tx(ACC_MODE, with_mode(PA_MODE, 2, 49)))
    self.assertFalse(self._tx(ACC_MODE, with_mode(PA_MODE, 1, 0x81)))
    self.assertFalse(self._tx(ACC_MODE, with_byte(with_mode(PA_MODE, 2, 8), 5, 0x01)))
    self.assertTrue(self._tx(ACC_MODE, PA_MODE))
    self.assertFalse(self._send(6))  # within 40 ms of the DRIVE start
    self._run(1, expect=True)
    self.assertFalse(self._send(6))  # 20 ms
    self._run(1, expect=True)
    self.assertTrue(self._send(6))  # 40 ms
    self.op = 6
    self.assertFalse(self._send(7))
    for counts in range(7, 13):
      self._run(2, expect=True)
      self.assertTrue(self._send(counts), counts)
      self.op = counts
    self._run(2, expect=True)
    self.assertFalse(self._send(13))
    self.assertTrue(self._tx(ACC_MODE, with_mode(PA_MODE, 2, 100)))
    self.assertFalse(self._tx(ACC_MODE, with_mode(PA_MODE, 2, 101)))
    self.assertFalse(self._send(-1))
    self.assertTrue(self._send(0))  # down at any rate
    self.op = 0
    self.assertFalse(self._tx(ACC_MODE, with_mode(PA_MODE, 2, 9)))
    self.assertTrue(self._tx(ACC_MODE, with_mode(PA_MODE, 2, 8)))
    self._run(2, expect=True)
    self.assertTrue(self._send(1))
    self.assertFalse(self._send(2))  # the two types in the same step

  def test_taper_and_ceiling(self):
    self._drive()
    self.car[BRAKE_MSGS] = BRAKE_NONE
    self.kph = 27
    self._run(6, expect=True)
    self.assertTrue(self._send(6))
    self.op = 6
    self.kph = 28
    self._run(6, expect=True)
    self.assertFalse(self._send(7))  # never up from 28 km/h
    self.assertTrue(self._send(5))
    self.op = 5
    self.kph = 32
    self._run(1)
    self._ended()

  def test_every_abort_ends_the_window(self):
    cases = {
      'brake light': (lambda: self.car.update({WHEELSPEED: light(True)}), 1),
      'implausible brake light': (lambda: self.car.update({WHEELSPEED: light(True, True)}), 1),
      'brake light frames missing': (lambda: self.car.update({WHEELSPEED: None}), 6),
      'gas': (lambda: setattr(self, 'gas', 30), 1),
      'collision warning': (lambda: self.cam.update({FSM0: FSM0_WARNING}), 1),
      'camera standby': (lambda: self.cam.update({FSM0: FSM0_STANDBY}), 1),
      'camera cancel reason': (lambda: self.cam.update({FSM0: FSM0_CANCEL_REASON}), 1),
      'camera 0x30 missing': (lambda: self.cam.update({FSM0: None}), 6),
      'camera FSM3 cancel': (lambda: self.cam.update({FSM3: FSM3_CANCEL}), 1),
      'camera flag A': (lambda: self.requests.__setitem__(0, with_flags(PA_REQUEST_1, 1, 0)), 1),
      'camera flag B': (lambda: self.requests.__setitem__(1, with_flags(PA_REQUEST_0, 0, 1)), 1),
      'camera standby marker byte 2': (lambda: self.requests.__setitem__(1, with_byte(PA_REQUEST_0, 2, 0x02)), 1),
      'camera standby marker byte 3': (lambda: self.requests.__setitem__(0, with_byte(PA_REQUEST_1, 3, 0x80)), 1),
      'ECM drops ACC': (lambda: self.car.update({0x145: bytes([0xa1]) + ECM3_DROPPED[1:]}), 1),
      'ECM frames missing': (lambda: self.car.update({0x145: None}), 6),
      'no controls': (lambda: lib.set_controls_allowed(False), 1),
      "OP's frames stop": (lambda: setattr(self, 'op', None), 3),
      '32 km/h': (lambda: setattr(self, 'kph', 32), 1),
    }
    for phase in ('prep', 'drive'):
      for name, (change, steps) in cases.items():
        if phase == 'prep' and name == '32 km/h':
          continue
        self.setUp()
        if phase == 'drive':
          self._drive()
        else:
          self._arm()
        change()
        self._run(steps)
        with self.subTest(phase=phase, abort=name):
          self._ended()

  def test_phase_caps(self):
    self._arm()
    self.kph = 1
    self._run(1)
    self._ended()  # moving in PREP
    self.setUp()
    self._arm()
    self._run(5995, expect=True)
    self._run(6)
    self._ended()  # PREP 120 s without a Resume
    self.setUp()
    self._arm()
    self.car[0x145] = ECM3_RELEASED
    self._run(51, expect=True)  # the ECM's release on the first step, 1.0 s
    self._run(1)
    self._ended()  # RELEASE 1 s with the brake module still holding
    self.setUp()
    self._drive()
    self._run(595, expect=True)
    self._run(6)
    self._ended()  # DRIVE 12 s

  def test_prep_survives_a_stop_bit_flicker(self):
    # route 7b holds 2/3: a lead flickering in the camera's view (0x30 8e<->8f) toggles its stopping bit in the hold. PREP
    # stays open through it (still held, the ECM's hold flag up) and the Resume still releases
    self._arm()
    for _ in range(3):
      self.cam[FSM0] = tracking(FSM0_ACTIVE)
      self.requests = [with_byte(r, 0, 0x08) for r in (PA_REQUEST_1, PA_REQUEST_0)]
      self._run(20, expect=True)
      self._open()
      self.cam[FSM0] = FSM0_ACTIVE
      self.requests = [PA_REQUEST_1, PA_REQUEST_0]
      self._run(30, expect=True)
      self._open()
    self._release()
    self.assertTrue(self._tx(ACC_MODE, with_mode(PA_MODE, 2, 8)))  # DRIVE

  def test_camera_frames_through_at_once_on_the_end(self):
    self._drive()
    self._open()
    self.assertEqual(-1, lib.safety_fwd_hook(2, ACC_MODE))
    self.op = None
    self.car[WHEELSPEED] = light(True)
    self._run(1)  # OP's last frames are 20 ms old
    self.assertEqual(0, lib.safety_fwd_hook(2, ACC_REQUEST))
    self.assertEqual(0, lib.safety_fwd_hook(2, ACC_MODE))

  def test_one_window_per_stop(self):
    self._drive()
    self.car[WHEELSPEED] = light(True)
    self._run(1)
    self._ended()
    self.op = None
    self.car.update({WHEELSPEED: light(False), BRAKE_MSGS: BRAKE_HOLD, 0x145: ECM3_ENGAGED})
    self._run(100)
    lib.set_controls_allowed(True)
    self.assertFalse(self._send(5))  # a new latched hold, no move since
    for kph, rearmed in ((4, False), (6, True)):
      self.car[BRAKE_MSGS] = BRAKE_NONE
      self.kph = kph
      self._run(10)
      self.kph = 0
      self._run(10)
      self.car[BRAKE_MSGS] = BRAKE_HOLD
      self._run(51)
      lib.set_controls_allowed(True)
      self.assertEqual(rearmed, self._send(5), kph)

  def test_never_masks_while_open(self):
    self._arm()
    for addr, dat, bus in ((FSM0, FSM0_ACTIVE, 0), (BRAKE_MSGS, BRAKE_HOLD, 2), (BRAKE_MSGS, masked(BRAKE_HOLD), 2),
                           (FSM3, FSM3_CLEAN, 0), (FSM5, FSM5_ACTIVE, 0), (0x2C5, ECM_ACC_OFF, 2), (0x2B5, ECM7_OFF, 2),
                           (0x145, bytes([0xa1]) + ECM3_ENGAGED[1:], 2)):
      self.assertFalse(self._tx(addr, dat, bus), hex(addr))

  def test_resume_in_prep_waits_for_the_prep_frames(self):
    lib.safety_rx_hook(packet((0x10, BUTTONS_STOCK, 0)))
    resume = BUTTONS_STOCK[:7] + bytes([0x20])
    self._arm()
    self.assertFalse(self._tx(0x10, resume))
    self._run(9, expect=True)
    self.assertFalse(self._tx(0x10, resume))  # 180 ms
    self._run(1, expect=True)
    self.assertTrue(self._tx(0x10, resume))  # 200 ms
    self.assertTrue(self._tx(0x10, resume, bus=2))  # relayed to the camera (route 24)


ECM4 = 0x28C
ECM4_CAR = bytes.fromhex("c7be660000001000")  # route 78 at 353.80: the ECM's override bit (byte 1 bit 6) clear
PEDAL_CAR = bytes.fromhex("809c00b22813f7a0")  # route 78 at 353.08: 0x55 with AccPedal 0


def spoof_frame(kind: str, car: bytes, pedal: int = 80) -> bytes:
  out = bytearray(car)
  if kind == '28c':
    out[1] |= 0x40
  else:
    out[1] = (out[1] & 0xFC) | (pedal >> 8)
    out[2] = pedal & 0xFF
  return bytes(out)


class TestVolvoC1PullAwaySpoof(TestVolvoC1PullAway):
  """The pull-away's override spoof (routes 77/78): from the ECM's release OP may show the camera only (bus 2) the car's
  0x28C with byte 1 bit 6 set or its 0x55 with a small AccPedal, until the camera clears its stopping bit, 2.5 s or 6 km/h."""
  def setUp(self, param=C1_PULLAWAY):
    self.spoof = None  # the spoof OP sends every step ('28c' or '55')
    self.spoof_ok = []
    super().setUp(param)
    self.car[ECM4] = ECM4_CAR

  def _pedal_car(self) -> bytes:
    return spoof_frame('55', PEDAL_CAR, int(self.gas * 10))

  def _feed(self):
    lib.safety_rx_hook(packet(packer.make_can_msg('VehicleSpeed1', 0, {'VehicleSpeed': self.kph})))
    lib.safety_rx_hook(packet((0x55, self._pedal_car(), 0)))
    for addr, dat in self.car.items():
      if dat is not None:
        lib.safety_rx_hook(packet((addr, dat, 0)))
    for addr, dat in self.cam.items():
      if dat is not None:
        lib.safety_rx_hook(packet((addr, dat, 2)))
    for dat in self.requests:
      lib.safety_rx_hook(packet((ACC_REQUEST, dat, 2)))

  def _spoof(self, kind: str, bus: int = 2, pedal: int = 80) -> bool:
    if kind == '28c':
      return self._tx(ECM4, spoof_frame(kind, ECM4_CAR), bus)
    return self._tx(0x55, spoof_frame(kind, self._pedal_car(), pedal), bus)

  def _run(self, n=1, expect=None):
    for _ in range(n):
      super()._run(1, expect)
      if self.spoof is not None:
        self.spoof_ok.append(self._spoof(self.spoof))

  def _released(self, spoof='28c'):
    """In RELEASE (the ECM left its hold) with OP sending the spoof every step from there."""
    self._arm()
    self._run(10, expect=True)
    self.car[0x145] = ECM3_RELEASED
    self.spoof = spoof
    self._run(1, expect=True)
    self.assertEqual([True], self.spoof_ok)

  def _spoof_ended(self):
    self.assertFalse(self._spoof('28c'))
    self.assertFalse(self._spoof('55'))
    self.assertEqual(2, lib.safety_fwd_hook(0, ECM4))  # the car's own frames reach the camera again
    self.assertEqual(2, lib.safety_fwd_hook(0, 0x55))

  def test_only_from_the_release_and_only_to_the_camera(self):
    self._arm()
    self._run(10, expect=True)
    for kind in ('28c', '55'):
      self.assertFalse(self._spoof(kind), kind)  # PREP: the car is still held
    self.car[0x145] = ECM3_RELEASED
    self._run(1, expect=True)
    for state in ('release', 'drive'):
      for kind in ('28c', '55'):
        self.assertTrue(self._spoof(kind), (state, kind))
        self.assertFalse(self._spoof(kind, bus=0), (state, kind))  # never the car's bus, the ECM/BCM/City Safety side
      self.assertFalse(self._tx(ECM4, ECM4_CAR, 0))
      self.assertFalse(self._tx(0x55, PEDAL_CAR, 0))
      self.car[BRAKE_MSGS] = BRAKE_NONE
      self._run(1, expect=True)

  def test_the_copy_changes_only_its_signal(self):
    self._released()
    self.assertFalse(self._tx(ECM4, ECM4_CAR, 2))  # an unchanged copy is not the spoof
    for i in range(8):
      for mask in (0x01, 0x80):
        self.assertFalse(self._tx(ECM4, with_byte(spoof_frame('28c', ECM4_CAR), i, mask), 2), (i, mask))
    for pedal in (0, 1, 80, 100):
      self.assertTrue(self._spoof('55', pedal=pedal), pedal)
    for pedal in (101, 0x3FF):
      self.assertFalse(self._spoof('55', pedal=pedal), pedal)  # at most 10.0 %
    for i, mask in ((0, 0x01), (1, 0x04), (1, 0x80), (3, 0x01), (4, 0x01), (5, 0x40), (6, 0x01), (7, 0x01)):
      self.assertFalse(self._tx(0x55, with_byte(spoof_frame('55', PEDAL_CAR), i, mask), 2), (i, mask))

  def test_needs_a_fresh_car_frame(self):
    self._released()
    self.spoof = None
    self.car[ECM4] = None
    self._run(6, expect=True)  # 120 ms without the car's 0x28C
    self.assertFalse(self._spoof('28c'))
    self.assertTrue(self._spoof('55'))

  def test_forwarding_holds_back_only_the_spoofed_frame(self):
    self.assertEqual(2, lib.safety_fwd_hook(0, ECM4))
    self.assertEqual(2, lib.safety_fwd_hook(0, 0x55))
    self._released('28c')
    self.assertEqual(-1, lib.safety_fwd_hook(0, ECM4))  # the camera gets OP's copy only
    self.assertEqual(2, lib.safety_fwd_hook(0, 0x55))
    self.assertEqual(2, lib.safety_fwd_hook(0, 0x145))
    self.assertEqual(0, lib.safety_fwd_hook(2, 0x30))  # the camera's frames to the car untouched
    self.spoof = None
    self._run(6, expect=True)  # OP stopped sending the copy: the car's frame gets through again
    self.assertEqual(2, lib.safety_fwd_hook(0, ECM4))
    self.setUp()
    self._released('55')
    self.assertEqual(-1, lib.safety_fwd_hook(0, 0x55))
    self.assertEqual(2, lib.safety_fwd_hook(0, ECM4))

  def test_spoof_time_cap(self):
    self._released()
    self.car[BRAKE_MSGS] = BRAKE_NONE
    self._run(125, expect=True)  # 2.50 s after the release
    self.assertTrue(all(self.spoof_ok), self.spoof_ok)
    self._run(1, expect=True)
    self.assertFalse(self.spoof_ok[-1])
    self._spoof_ended()
    self._open()  # the window itself goes on (12 s)

  def test_six_kph_cap_latches(self):
    self._released()
    self.car[BRAKE_MSGS] = BRAKE_NONE
    self.kph = 5.9
    self._run(5, expect=True)
    self.assertTrue(all(self.spoof_ok))
    self.kph = 6
    self._run(1, expect=True)
    self._spoof_ended()
    self.kph = 4
    self._run(10, expect=True)
    self._spoof_ended()  # once per window
    self._open()

  def test_waits_for_the_cameras_target_to_clear(self):
    # route 7a w2: the target from the hold (0x30 8f) cleared 63 ms after the release. No spoof until then, not latched off,
    # and the 2.5 s still counted from the release
    self._arm()
    self._run(10, expect=True)
    self.cam[FSM0] = tracking(FSM0_ACTIVE)
    self._run(1, expect=True)
    self.car[0x145] = ECM3_RELEASED
    self.spoof = '28c'
    self._run(3, expect=True)
    self.assertEqual([False] * 3, self.spoof_ok)
    self.assertEqual(2, lib.safety_fwd_hook(0, ECM4))  # the camera gets the car's own frame meanwhile
    self.car[BRAKE_MSGS] = BRAKE_NONE
    self.cam[FSM0] = FSM0_ACTIVE
    self._run(123, expect=True)  # 2.50 s after the release (as test_spoof_time_cap: 1 + 125 steps)
    self.assertTrue(all(self.spoof_ok[3:]), self.spoof_ok)
    self._run(1, expect=True)
    self.assertFalse(self.spoof_ok[-1])
    self._spoof_ended()
    self._open()

  def test_a_target_once_started_ends_it_for_the_window(self):
    self._released()
    self.car[BRAKE_MSGS] = BRAKE_NONE
    self._run(5, expect=True)
    self.assertTrue(all(self.spoof_ok))
    self.cam[FSM0] = tracking(FSM0_ACTIVE)
    self._run(1, expect=True)
    self.assertFalse(self.spoof_ok[-1])
    self.cam[FSM0] = FSM0_ACTIVE
    self._run(5, expect=True)
    self._spoof_ended()  # latched, though the target is gone again
    self._open()

  def test_every_abort_drops_it_at_once_and_for_the_window(self):
    cases = {
      'brake light': (lambda: self.car.update({WHEELSPEED: light(True)}), lambda: self.car.update({WHEELSPEED: light(False)})),
      'collision warning': (lambda: self.cam.update({FSM0: FSM0_WARNING}), lambda: self.cam.update({FSM0: FSM0_ACTIVE})),
      'camera flag A': (lambda: self.requests.__setitem__(0, with_flags(PA_REQUEST_1, 1, 0)),
                        lambda: self.requests.__setitem__(0, PA_REQUEST_1)),
      'camera flag B': (lambda: self.requests.__setitem__(1, with_flags(PA_REQUEST_0, 0, 1)),
                        lambda: self.requests.__setitem__(1, PA_REQUEST_0)),
      'camera FSM3 cancel': (lambda: self.cam.update({FSM3: FSM3_CANCEL}), lambda: self.cam.update({FSM3: FSM3_CLEAN})),
      'the camera clears its stopping bit': (lambda: setattr(self, 'requests', [with_byte(r, 0, 0x08) for r in self.requests]),
                                             lambda: setattr(self, 'requests', [PA_REQUEST_1, PA_REQUEST_0])),
      'gas': (lambda: setattr(self, 'gas', 30), lambda: setattr(self, 'gas', 0)),
      'no controls': (lambda: lib.set_controls_allowed(False), lambda: lib.set_controls_allowed(True)),
    }
    steps = {"the window's own 0x160 stop": 3}  # the window ends on OP's 50 ms gap
    cases["the window's own 0x160 stop"] = (lambda: setattr(self, 'op', None), lambda: setattr(self, 'op', 6))
    for phase in ('release', 'drive'):
      for name, (change, restore) in cases.items():
        with self.subTest(phase=phase, abort=name):
          self.setUp()
          self._released()
          if phase == 'drive':
            self.car[BRAKE_MSGS] = BRAKE_NONE
            self._run(2, expect=True)
          change()
          self._run(steps.get(name, 1))
          self.assertFalse(self.spoof_ok[-1])
          self._spoof_ended()
          restore()
          self._run(5)
          self._spoof_ended()

  def test_not_without_the_pull_away(self):
    for param in (C1_BRAKE_TEST, C1_TAKEOVER):
      self.setUp(param)
      self.car[0x145] = ECM3_RELEASED
      self.car[BRAKE_MSGS] = BRAKE_NONE
      self._run(60)
      self._spoof_ended()

  def test_a_new_window_allows_it_again(self):
    self._released()
    self.car[WHEELSPEED] = light(True)
    self._run(1)
    self._spoof_ended()
    self.op, self.spoof = None, None
    self.car.update({WHEELSPEED: light(False), BRAKE_MSGS: BRAKE_NONE, 0x145: ECM3_ENGAGED})
    self.kph = 6
    self._run(10)
    self.kph = 0
    self._run(10)
    self.car[BRAKE_MSGS] = BRAKE_HOLD
    self._run(51)
    lib.set_controls_allowed(True)
    self.spoof_ok = []
    self._released()


# Handoff 0.34 Part B: the camera follows the ECM, not the Cancel button (all 6 real Cancels on 8e/8f/90: 0x145 byte 7 ff/fb ->
# fe/fa, then 0x2B5's active markers, then the camera's clean standby 10-40 ms later). In the takeover OP may show the camera
# that standby from its camera-only Cancel on (before the drop): 0x145 byte 7 bit 0 cleared, 0x2C5 unchanged (stock standby
# keeps the set speed); and the 0x1B0 relay runs from the Cancel too (8e/8f: the camera got the BCM's raw hold for ~0.7 s
# between stage 3's last flag A frame + 0.3 s and its own drop, which arms tko_active).
ECM3_RELEASED_STANDBY = ECM3_RELEASED[:7] + bytes([0xfe])
ECM3_HOLD_STANDBY = bytes([0xa1]) + ECM3_ENGAGED[1:7] + bytes([0xfe])


class TestVolvoC1TakeoverStandbyRx(TestVolvoC1Takeover):
  def setUp(self, param=C1_TAKEOVER):
    super().setUp(param)
    self._ecm_frames()

  def _ecm_frames(self):
    lib.safety_rx_hook(packet((0x2C5, ECM_ACC_ON, 0)))
    lib.safety_rx_hook(packet((0x2B5, ECM7_ON, 0)))

  def _cancel(self):
    self.assertTrue(self._tx(ACC_REQUEST, REQUEST))  # OP driving
    self.assertTrue(self._tx(0x10, CANCEL_STOCK, bus=2))  # the camera only; it stays active (no drop yet)

  def _c3_ok(self, ecm3=ECM3_RELEASED_STANDBY):
    return [self._tx(0x145, ecm3, bus=2), self._tx(0x2B5, ECM7_OFF, bus=2), self._tx(0x2C5, ECM_ACC_ON, bus=2)]

  def test_ecm_standby_from_the_cancel_before_the_drop(self):
    self.assertEqual([False] * 3, self._c3_ok())  # not before OP's Cancel
    self._cancel()
    self.assertEqual([True] * 3, self._c3_ok())  # ff -> fe, 0x2B5's markers off, 0x2C5 with its set speed
    for addr in (0x145, 0x2B5, 0x2C5):
      self.assertEqual(-1, lib.safety_fwd_hook(0, addr))  # the car's own frames stay off the camera meanwhile
    self.assertTrue(lib.get_controls_allowed())
    self._cam(FSM0_STANDBY)  # the camera's drop: the takeover arms as before
    self.assertTrue(lib.get_controls_allowed())
    self.assertTrue(self._tx(0x145, ECM3_RELEASED_STANDBY, bus=2))

  def test_byte7_only_bit0_cleared(self):
    self._cancel()
    self.assertTrue(self._tx(0x145, ECM3_RELEASED, bus=2))  # unchanged (C3's old shape) still allowed
    self.assertFalse(self._tx(0x145, ECM3_RELEASED[:7] + bytes([0xfc]), bus=2))  # bit 1 too
    self.assertFalse(self._tx(0x145, ECM3_RELEASED[:7] + bytes([0xfa]), bus=2))  # bit 2: not the ECM's own fa from ff
    self._ecm(ECM3_DROPPED)  # the ECM itself not engaged (fe): never set to engaged
    self.assertFalse(self._tx(0x145, ECM3_DROPPED[:7] + bytes([0xff]), bus=2))
    self.assertFalse(self._tx(0x145, ECM3_RELEASED_STANDBY[:5] + bytes([0x00]) + ECM3_RELEASED_STANDBY[6:], bus=2))

  def test_the_hold_flag_and_byte7_together_in_the_hold(self):
    self._cancel()
    self._cam(FSM0_STANDBY)
    self._speed(0)
    self._ecm(ECM3_ENGAGED)
    self.assertTrue(self._tx(0x145, ECM3_HOLD_STANDBY, bus=2))  # b9 ff -> a1 fe
    self.assertFalse(self._tx(0x145, ECM3_ENGAGED[:7] + bytes([0xfe]), bus=2))  # the hold flag must go with it

  def test_2c5_set_speed_kept_or_zeroed_never_other(self):
    self._cancel()
    self.assertTrue(self._tx(0x2C5, ECM_ACC_ON, bus=2))
    self.assertTrue(self._tx(0x2C5, ECM_ACC_OFF, bus=2))  # C3's old shape still allowed
    self.assertFalse(self._tx(0x2C5, ECM_ACC_ON[:1] + bytes([0x50]) + ECM_ACC_ON[2:], bus=2))

  def test_no_ecm_standby_above_27(self):
    self._cancel()
    self._speed(30)
    self._ecm_frames()
    self.assertEqual([False] * 3, self._c3_ok())

  def test_no_ecm_standby_long_after_the_cancel(self):
    self._cancel()
    self.t += 1_600_000
    lib.set_timer(self.t)
    self._ecm(ECM3_RELEASED)
    self._ecm_frames()
    self._cam(FSM0_ACTIVE)
    self.assertEqual([False] * 3, self._c3_ok())

  def test_no_ecm_standby_with_the_ecm_off(self):
    self._cancel()
    self._ecm(ECM3_DROPPED)
    self.assertFalse(self._tx(0x145, ECM3_DROPPED, bus=2))

  def test_no_byte7_mask_without_the_takeover(self):
    # 178/50 keep C3's old shape: only the hold flag (0x145) and 0x2C5 zeroed
    self.setUp(C1_BRAKE_TEST)
    lib.set_controls_allowed(True)
    self._speed(2)
    self.assertTrue(self._tx(ACC_REQUEST, stopping(REQUEST, 1, 1, 0)))  # OP's stop: C3's own window
    self.assertTrue(self._tx(0x145, ECM3_RELEASED, bus=2))
    self.assertFalse(self._tx(0x145, ECM3_RELEASED_STANDBY, bus=2))
    self.assertTrue(self._tx(0x2C5, ECM_ACC_OFF, bus=2))
    self.assertFalse(self._tx(0x2C5, ECM_ACC_ON, bus=2))

  def test_brake_relay_has_no_hole_before_the_drop(self):
    # 8f 125.62-126.37: at the standstill, stage 3's flag A over > 0.3 s ago, the camera still active and the BCM holding
    self._cancel()
    self._speed(0)
    self.assertTrue(self._tx(ACC_REQUEST, with_flags(with_request(REQUEST, -20), 1, 1)))  # OP's flag A
    self.t += 400_000
    lib.set_timer(self.t)
    self._ecm(ECM3_ENGAGED)
    lib.safety_rx_hook(packet((0x1B0, BRAKE_HOLD, 0)))
    self.assertTrue(self._tx(0x1B0, BRAKE_NONE, bus=2))  # the hold masked for the camera
    self.assertEqual(-1, lib.safety_fwd_hook(0, 0x1B0))  # and the car's own frame held back
    self.assertFalse(self._tx(0x1B0, BRAKE_HOLD[:2] + bytes([0xe1]) + BRAKE_HOLD[3:], bus=2))  # never anything else

  def test_brake_relay_hole_still_closed_without_the_cancel(self):
    # without OP's camera-only Cancel there is no takeover window: the relay needs OP's braking as before
    self.assertTrue(self._tx(ACC_REQUEST, with_flags(with_request(REQUEST, -20), 1, 1)))
    self._speed(0)
    self.t += 400_000
    lib.set_timer(self.t)
    self._ecm(ECM3_ENGAGED)
    lib.safety_rx_hook(packet((0x1B0, BRAKE_HOLD, 0)))
    self.assertFalse(self._tx(0x1B0, BRAKE_NONE, bus=2))

  def test_fsm3_mask_from_the_cancel(self):
    fsm3 = bytes.fromhex("0000ffff87000100")  # the camera's 0x270 with its cancel pulse (8f's standby)
    lib.safety_rx_hook(packet((0x270, fsm3, 2)))
    self.assertFalse(self._tx(0x270, fsm3[:6] + bytes([0]) + fsm3[7:]))  # not before OP's Cancel
    self._cancel()
    lib.safety_rx_hook(packet((0x270, fsm3, 2)))
    self.assertTrue(self._tx(0x270, fsm3[:6] + bytes([0]) + fsm3[7:]))


FSM0_STANDBY_CLEAN = bytes.fromhex("b1906f002000638a")  # the camera's plain standby, main on, no cancel reason (routes 5d-99)
SET_STOCK = BUTTONS_STOCK[:7] + bytes([0x80])
ECM3_MAIN_OFF = ECM3_DROPPED[:7] + bytes([0xfd])
ECM3_LOCKED_OUT = ECM3_DROPPED[:7] + bytes([0xf9])
ECM3_SET_ENGAGED = ECM3_DROPPED[:7] + bytes([0xff])  # a1/ff: the Set landed, the hold not yet latched
ECM3_SET_HOLD = bytes([0xb9]) + ECM3_DROPPED[1:7] + bytes([0xff])  # b9/ff: the stock hold


class TestVolvoC1AutoHold(unittest.TestCase):
  """Auto Brake Hold: OP's Set at a standstill with the driver's foot on the brake (brake light), in D, the ECM in plain standby
  (a1/fe), so the stock hold latches as for the driver's own Set. One press per stop, re-armed only above 1.5 km/h."""
  def setUp(self, param=C1_TAKEOVER):
    lib.set_alternative_experience(0)
    self.assertEqual(0, lib.set_safety_hooks(VOLVO, param))
    lib.init_tests()
    self.t = 1_000_000
    self.light = light(True)
    self.gear = 3
    self.ecm = ECM3_DROPPED
    self.fsm0 = FSM0_STANDBY_CLEAN
    self.gas = 0
    self._at(20)
    self._at(0)  # the stop

  def _feed(self, kph):
    self.t += 20_000
    lib.set_timer(self.t)
    for _ in range(6):
      lib.safety_rx_hook(packet(packer.make_can_msg('VehicleSpeed1', 0, {'VehicleSpeed': kph})))
    lib.safety_rx_hook(packet(packer.make_can_msg('PedalandBrake', 0, {'AccPedal': self.gas})))
    lib.safety_rx_hook(packet(packer.make_can_msg('TCM0', 0, {'GearShifter': self.gear})))
    lib.safety_rx_hook(packet((0x10, BUTTONS_STOCK, 0)))
    lib.safety_rx_hook(packet((WHEELSPEED, self.light, 0)))
    lib.safety_rx_hook(packet((0x145, self.ecm, 0)))
    lib.safety_rx_hook(packet((FSM0, self.fsm0, 2)))

  def _at(self, kph, n=5):
    for _ in range(n):
      self._feed(kph)

  def _set(self, dat=SET_STOCK, bus=0):
    return bool(lib.safety_tx_hook(packet((0x10, dat, bus))))

  def test_set_with_the_foot_on_the_brake(self):
    self.assertTrue(self._set())
    self.assertTrue(self._set(bus=2))  # the camera's copy of the press, as it sees the driver's

  def test_one_press_per_stop(self):
    sent = sum(self._set() for _ in range(40))
    self.assertEqual(30, sent)
    self._at(0, 50)
    self.assertFalse(self._set())

  def test_only_the_stock_shaped_set(self):
    self.assertFalse(self._set(bytes(7) + bytes([0x80])))  # the all-zero shape
    self.assertFalse(self._set(SET_STOCK[:2] + bytes([SET_STOCK[2] ^ 1]) + SET_STOCK[3:]))
    self.assertFalse(self._set(bus=2))  # never to the camera on its own

  def test_needs_the_brake_light(self):
    for frame in (light(False), light(True, inverse=True), light(False, inverse=False)):  # off, implausible both ways
      with self.subTest(frame=frame.hex()):
        self.light = frame
        self._at(0)
        self.assertFalse(self._set())
    self.light = light(True)
    self._at(0)
    self.assertTrue(self._set())

  def test_a_stale_brake_light_isnt_on(self):
    self._at(0)
    self.t += 150_000
    lib.set_timer(self.t)
    self.assertFalse(self._set())
    self._at(0, 1)
    self.assertTrue(self._set())

  def test_only_in_drive(self):
    for gear in (0, 1, 2):
      with self.subTest(gear=gear):
        self.gear = gear
        self._at(0)
        self.assertFalse(self._set())
    self.gear = 3
    self._at(0)
    self.assertTrue(self._set())

  def test_only_from_the_ecms_plain_standby(self):
    for ecm in (ECM3_MAIN_OFF, ECM3_LOCKED_OUT):
      with self.subTest(ecm=ecm.hex()):
        self.ecm = ecm
        self._at(0)
        self.assertFalse(self._set())
    self.ecm = ECM3_DROPPED
    self._at(0)
    self.assertTrue(self._set())
    self.ecm = ECM3_HOLD_DROPPED  # the ECM holding at the stop: spent
    self._at(0)
    self.ecm = ECM3_DROPPED
    self._at(0)
    self.assertFalse(self._set())

  def test_never_with_the_camera_active(self):
    self.fsm0 = FSM0_ACTIVE
    self._at(0)
    self.assertFalse(self._set())
    self.fsm0 = FSM0_STANDBY_CLEAN
    self._at(0)
    self.assertTrue(self._set())

  def test_never_in_the_collision_warning(self):
    self.fsm0 = FSM0_WARNING
    self._at(0)
    self.fsm0 = FSM0_STANDBY_CLEAN
    self._at(0, 1)
    self.assertFalse(self._set())

  def test_never_moving_or_on_the_gas(self):
    self._at(1)
    self.assertFalse(self._set())
    self._at(0)
    self.gas = 200
    self._at(0)
    self.assertFalse(self._set())
    self.gas = 0
    self._at(0)
    self.assertTrue(self._set())

  def test_not_before_the_car_has_moved(self):
    self.assertEqual(0, lib.set_safety_hooks(VOLVO, C1_TAKEOVER))
    self._at(0)
    self.assertFalse(self._set())  # started at a standstill: not a stop yet

  def test_the_brake_tap_out_of_the_hold_doesnt_relatch(self):
    self.assertTrue(self._set())
    self.ecm = ECM3_SET_HOLD  # the stock hold latched
    self._at(0)
    self.ecm = ECM3_DROPPED  # the driver's brake tap: ECM fe 0.55 s after the light
    self._at(0, 50)
    self.assertFalse(self._set())

  def test_the_gas_out_of_the_hold_doesnt_relatch_at_the_same_stop(self):
    self.assertTrue(self._set())
    self.ecm = ECM3_SET_ENGAGED
    self._at(0)
    self.ecm = ECM3_DROPPED
    self._at(1)  # rolled < 1.5 km/h and braked again
    self._at(0)
    self.assertFalse(self._set())

  def test_the_drivers_own_set_spends_it(self):
    self.ecm = ECM3_SET_HOLD
    self._at(0)
    self.ecm = ECM3_DROPPED
    self._at(0)
    self.assertFalse(self._set())

  def test_rearms_above_1_5_kph(self):
    for _ in range(30):
      self._set()
    self._at(1)
    self._at(0)
    self.assertFalse(self._set())
    self._at(2)
    self._at(0)
    self.assertTrue(self._set())

  def test_needs_the_brake_test_permission(self):
    for param in (C1, C1_LONG):
      with self.subTest(param=param):
        self.setUp(param)
        self.assertFalse(self._set())

  def test_at_the_pullaway_param_too(self):
    self.setUp(C1_PULLAWAY)
    self.assertTrue(self._set())


if __name__ == "__main__":
  unittest.main()
