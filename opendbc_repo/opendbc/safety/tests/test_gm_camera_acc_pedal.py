"""Camera ACC paired-interceptor physical ownership and neutral handoff."""
import unittest
from types import SimpleNamespace

from opendbc.can import CANPacker
from opendbc.car import Bus
from opendbc.car.gm import gmcan
from opendbc.car.gm.values import CAR, DBC, VOLT_ASCM_CAMERA_BRAKE_BASE
from opendbc.car.structs import CarParams
from opendbc.safety.tests.libsafety import libsafety_py


class TestGmCameraAccPedal(unittest.TestCase):
  def setUp(self):
    self.configure_native(libsafety_py.libsafety)

  def configure_native(self, native):
    self.safety = native
    self.release = self.safety.set_safety_hooks(CarParams.SafetyModel.allOutput, 0) != 0
    self.packer = CANPacker(DBC[CAR.CHEVROLET_SILVERADO][Bus.pt])
    self.cp = SimpleNamespace(carFingerprint=CAR.CHEVROLET_SILVERADO)

  def init(self, word):
    self.assertEqual(self.safety.set_safety_hooks(CarParams.SafetyModel.gm, word), 0)
    self.safety.init_tests()
    self.word = word
    self.now = 1
    self.sensor_counter = 0
    self.safety.set_timer(self.now)

  @staticmethod
  def packet(frame):
    return libsafety_py.make_CANPacket(frame[0], frame[2], frame[1])

  def rx(self, addr, data):
    return self.safety.safety_rx_hook(libsafety_py.make_CANPacket(addr, 0, bytes(data)))

  def observations(self, *, speed=0, right=None, acc=4, main=True, brake=False, gas=False, gear=4, analog=True, sensor=True, gear_source=True,
                   regen=False, regen_source=True, friction_source=True):
    self.now += 10_000
    self.safety.set_timer(self.now)
    self.rx(0x184, bytes(8))
    self.rx(0x34A, [speed >> 8, speed & 255, (speed if right is None else right) >> 8,
                    (speed if right is None else right) & 255, 0])
    self.rx(0x1E1, bytes(7))
    if analog:
      alternate = self.word in tuple(base + i for base in (0xE500, 0xE510, 0xE520, 0xE540, 0xE560) for i in (1, 3)) or self.word in (
        0xE101, 0xE103, 0xE111, 0xE113,
                                0xE401, 0xE403, 0xE411, 0xE413, 0xE421, 0xE423, 0xE441, 0xE443, 0xE461, 0xE463,
                                0xEA01, 0xEA03, 0xEA05, 0xEA07,
                                0xE301, 0xE303, 0xE311, 0xE313, 0xE321, 0xE323, 0xE341, 0xE343, 0xE361, 0xE363,
                                0xC171, 0xE201, 0xE203, 0xE211, 0xE213, 0xE221, 0xE223, 0xE241, 0xE243, 0xE261, 0xE263)
      gateway_f1 = self.word in (0xE301, 0xE303, 0xE321, 0xE323, 0xE341, 0xE343, 0xE361, 0xE363)
      ascm_be = self.word in tuple(base + i for base in (0xE500, 0xE510, 0xE520, 0xE540, 0xE560) for i in (0, 2)) or self.word in (
        0xE400, 0xE402, 0xE410, 0xE412, 0xE420, 0xE422, 0xE440, 0xE442, 0xE460, 0xE462)
      analog_brake = 6 if brake and gateway_f1 else (8 if brake and ascm_be else 0)
      self.rx(0xF1 if alternate else 0xBE, bytes([0, analog_brake]) + bytes(4))
    engine = bytearray(8)
    engine[1] = acc << 5
    engine[5] = int(gas)
    self.rx(0x1C4, engine)
    c9 = bytearray(8)
    c9[3] = 0x20 if main else 0
    c9[5] = int(brake)
    self.rx(0xC9, c9)
    if sensor:
      data = bytearray([2, 92, 1, 48, self.sensor_counter & 15, 0])
      data[5] = gmcan.pedal_crc(data)
      self.sensor_counter += 1
      self.rx(0x201, data)
    prndl = bytearray(8)
    prndl[3] = gear
    if gear_source:
      self.rx(0x1F5, prndl)
    if regen_source:
      self.rx(0xBD, [0x10 if regen else 0, 0, 0, 0, 0, 0, 0])
    if friction_source:
      self.rx(0x232, bytes(8))
    self.safety.safety_tick()

  def engage(self):
    for button in (3, 1):
      frame = self.packer.make_can_msg('ASCMSteeringButton', 0, {'ACCButtons': button})
      self.rx(frame[0], frame[1])

  def gas(self, demand=None, idx=0, enabled=True):
    if demand is None:
      volt_legacy = tuple(base + i for base in (0xE300, 0xE310, 0xE320, 0xE340, 0xE360,
                                               0xE400, 0xE410, 0xE420, 0xE440, 0xE460) for i in range(4))
      demand = -650 if self.word in volt_legacy else -500
    return self.packet(gmcan.create_gas_regen_command(self.packer, 0, demand, idx, enabled, False))

  def brake(self, demand=0, idx=0):
    bus = 2 if self.word in tuple(base + i for base in (0xE500, 0xE510, 0xE520, 0xE540, 0xE560) for i in range(4)) else 0
    return self.packet(gmcan.create_friction_brake_command(self.packer, bus, demand, idx, True, False, False, self.cp))

  def pedal(self, fraction=18 / 255, idx=0):
    return self.packet(gmcan.create_pedal_command(self.packer, fraction, idx))

  def neutral_pair(self, idx=0):
    self.assertTrue(self.safety.safety_tx_hook(self.gas(idx=idx)))
    self.assertTrue(self.safety.safety_tx_hook(self.brake(idx=idx)))

  def ready(self, word):
    self.init(word)
    self.observations()
    self.engage()

  def sdgm_hold(self, demand, idx=0, mode=0xD):
    raw = (0x1000 - demand) & 0xFFF
    checksum = (0x10000 - (mode << 12) - raw - idx) & 0xFFFF
    return libsafety_py.make_CANPacket(0x315, 2, bytes([(mode << 4) | (raw >> 8), raw & 255,
                                                     checksum >> 8, checksum & 255, idx]))

  def test_volt_ascm_camera_brake_is_opt_in_and_preserves_safety(self):
    for base, opt_in in ((0x4E07, 0xEA00), (0xE403, 0xEA01)):
      with self.subTest(base=hex(base)):
        self.init(opt_in)
        if self.release:
          self.assertFalse(self.safety.safety_tx_hook(self.sdgm_hold(0, mode=1)))
          self.assertEqual(self.safety.safety_fwd_hook(0, 0x123), -1)
          continue
        self.assertTrue(self.safety.safety_tx_hook(self.sdgm_hold(0, mode=1)))
        self.assertFalse(self.safety.safety_tx_hook(self.sdgm_hold(40)))
        self.assertFalse(self.safety.safety_tx_hook(self.brake()))
        self.assertEqual(self.safety.safety_fwd_hook(2, 0x315), -1)
        self.observations(analog=opt_in == 0xEA01)
        self.safety.set_controls_allowed(True)
        self.assertTrue(self.safety.safety_tx_hook(self.sdgm_hold(40)))
        self.assertFalse(self.safety.safety_tx_hook(self.sdgm_hold(401)))
        self.assertFalse(self.safety.safety_tx_hook(libsafety_py.make_CANPacket(0x315, 2, bytes(5))))
        if opt_in == 0xEA01:
          self.assertTrue(self.safety.safety_tx_hook(self.gas(-650)))
          self.assertTrue(self.safety.safety_tx_hook(self.sdgm_hold(0, mode=1)))
          self.assertTrue(self.safety.safety_tx_hook(self.pedal()))
        self.init(base)
        self.assertTrue(self.safety.safety_tx_hook(self.brake()))
        self.assertFalse(self.safety.safety_tx_hook(self.sdgm_hold(0, mode=1)))

  def test_ascm_legacy_brake_bus_retains_auto_hold_and_release(self):
    for word in (0xEA02, 0xEA03, 0xEA06, 0xEA07):
      with self.subTest(word=hex(word)):
        self.init(word)
        hold = self.sdgm_hold(100)
        if self.release:
          self.assertFalse(self.safety.safety_tx_hook(hold))
          self.assertFalse(self.safety.safety_tx_hook(self.sdgm_hold(0, mode=1)))
          continue
        pedal = VOLT_ASCM_CAMERA_BRAKE_BASE[word] in (0xE423, 0xE463)
        self.assertFalse(self.safety.safety_tx_hook(hold))
        for _ in range(320):
          self.observations(speed=100, sensor=pedal, analog=pedal)
        self.observations(brake=True, sensor=pedal, analog=pedal)
        self.assertFalse(self.safety.get_controls_allowed())
        self.assertFalse(self.safety.safety_tx_hook(libsafety_py.make_CANPacket(0x315, 0, bytes(hold.data[0:5]))))
        self.assertTrue(self.safety.safety_tx_hook(hold))
        self.assertFalse(self.safety.safety_tx_hook(self.sdgm_hold(241, idx=1)))
        self.observations(gas=True, sensor=pedal, analog=pedal)
        self.assertFalse(self.safety.safety_tx_hook(self.sdgm_hold(100, idx=1)))
        self.assertTrue(self.safety.safety_tx_hook(self.sdgm_hold(0, idx=1, mode=1)))

  def test_volt_sdgm_exact_compositions_and_cam_brake_credit(self):
    for base in (0xE500, 0xE520, 0xE540, 0xE560):
      for index in range(4):
        with self.subTest(word=hex(base + index)):
          self.ready(base + index)
          if self.release:
            self.assertFalse(self.safety.safety_tx_hook(self.pedal(.16)))
            self.assertFalse(self.safety.safety_tx_hook(self.gas(100)))
            continue
          self.assertFalse(self.safety.safety_tx_hook(self.gas(-650)))
          self.assertTrue(self.safety.safety_tx_hook(self.brake()))
          self.assertFalse(self.safety.safety_tx_hook(self.pedal(.16)))
          wrong_bus = gmcan.create_friction_brake_command(self.packer, 0, 0, 0, True, False, False, self.cp)
          self.assertFalse(self.safety.safety_tx_hook(self.packet(wrong_bus)))
          self.neutral_pair()
          self.assertTrue(self.safety.safety_tx_hook(self.pedal(.16)))
          self.assertFalse(self.safety.safety_tx_hook(self.brake(100, idx=1)))
          self.assertTrue(self.safety.safety_tx_hook(self.pedal(0, idx=1)))
          self.assertTrue(self.safety.safety_tx_hook(self.gas(2698, idx=1)))
          self.assertFalse(self.safety.safety_tx_hook(self.gas(2699, idx=2)))
    for word in (0xE504, 0xE514, 0xE524, 0xE544, 0xE564, 0xE53F, 0xE55F):
      self.ready(word)
      self.assertFalse(self.safety.safety_tx_hook(self.pedal()))

  def test_volt_sdgm_inactive_owner_retention_is_not_solo_one_pedal(self):
    if self.release:
      self.skipTest("Active Volt interceptor profiles are DEBUG-only")
    for index in range(4):
      for base in (0xE520, 0xE540, 0xE560):
        with self.subTest(word=hex(base + index)):
          self.init(base + index)
          for _ in range(320):
            self.observations(speed=100, gear=6)
          self.observations(speed=0, gear=6)
          self.assertFalse(self.safety.get_controls_allowed())
          self.assertFalse(self.safety.safety_tx_hook(self.sdgm_hold(99)))
          self.assertTrue(self.safety.safety_tx_hook(self.sdgm_hold(100)))
          self.observations(speed=28, right=10, gear=6)
          self.assertEqual(self.safety.safety_tx_hook(self.sdgm_hold(200, idx=1)), base != 0xE540)
          self.observations(speed=29, right=10, gear=6)
          self.assertFalse(self.safety.safety_tx_hook(self.sdgm_hold(200, idx=2)))
          self.observations(speed=0, gear=6)
          self.assertEqual(self.safety.safety_tx_hook(self.sdgm_hold(400, idx=1 if base == 0xE540 else 2)), base != 0xE520)
          self.assertTrue(self.safety.safety_tx_hook(self.sdgm_hold(0, mode=1)))
          self.observations(speed=20, right=10, gear=6)
          self.assertFalse(self.safety.safety_tx_hook(self.sdgm_hold(200, idx=1)))
          # Ordinary long ownership consumes previously accepted inactive hold credit.
          self.observations(speed=0, gear=6)
          self.assertTrue(self.safety.safety_tx_hook(self.sdgm_hold(100, idx=1)))
          self.engage()
          self.assertTrue(self.safety.safety_tx_hook(self.gas(100)))
          self.observations(speed=20, right=10, gear=6, brake=True)
          self.assertFalse(self.safety.safety_tx_hook(self.sdgm_hold(200, idx=2)))

  def test_volt_sdgm_shared_health_resets_to_stock_and_previous_owners(self):
    if self.release:
      self.skipTest("Active Volt interceptor profiles are DEBUG-only")
    for index in range(4):
      self.ready(0xE500 + index)
      self.assertTrue(self.safety.safety_config_valid())
      self.init(0xE520 + index)
      self.observations(sensor=False, friction_source=False)
      self.assertFalse(self.safety.safety_config_valid())
      self.observations()
      self.assertTrue(self.safety.safety_config_valid())
      self.init(0xE510 + index)
      self.observations(sensor=False, gear_source=False, friction_source=False)
      self.assertTrue(self.safety.safety_config_valid())
      self.ready(0xE400 + index)
      self.assertTrue(self.safety.safety_config_valid())
      self.init(0xE100 + (index & 1))
      self.observations(sensor=False, gear_source=False)
      self.assertFalse(self.safety.safety_config_valid())
      self.observations()
      self.assertTrue(self.safety.safety_config_valid())

  def test_volt_gateway_exact_compositions_and_neutral_codec(self):
    words = tuple(base + i for base in (0xE300, 0xE320, 0xE340, 0xE360, 0xE400, 0xE420, 0xE440, 0xE460) for i in range(4))
    for word in words:
      self.init(word)
      if self.release:
        self.observations()
        self.engage()
        self.assertFalse(self.safety.safety_tx_hook(self.pedal()))
        continue
      self.ready(word)
      self.assertTrue(self.safety.get_controls_allowed())
      self.assertTrue(self.safety.safety_tx_hook(self.gas(-500)))
      self.assertTrue(self.safety.safety_tx_hook(self.brake()))
      self.assertFalse(self.safety.safety_tx_hook(self.pedal(.16)))
      self.neutral_pair()
      self.assertTrue(self.safety.safety_tx_hook(self.pedal(.16)))
      self.assertFalse(self.safety.safety_tx_hook(self.brake(100, idx=1)))
      self.assertTrue(self.safety.safety_tx_hook(self.pedal(0, idx=1)))
      self.assertTrue(self.safety.safety_tx_hook(self.gas(100, idx=1)))
      self.assertFalse(self.safety.safety_tx_hook(libsafety_py.make_CANPacket(0x315, 2, bytes(5))))
    for word in (0xE304, 0xE314, 0xE324, 0xE344, 0xE364, 0xE404, 0xE414, 0xE424, 0xE444, 0xE464):
      self.ready(word)
      self.assertFalse(self.safety.safety_tx_hook(self.pedal()))

  def test_volt_gateway_selected_physical_brake_owner(self):
    if self.release:
      self.skipTest("Active Volt interceptor profiles are DEBUG-only")
    self.ready(0xE300)
    # BE travel does not replace the reached camera-forwarded C9 pressed signal.
    self.rx(0xBE, bytes([0, 8]) + bytes(4))
    self.assertFalse(self.safety.get_brake_pressed_prev())
    self.observations(brake=True)
    self.assertTrue(self.safety.get_brake_pressed_prev())
    self.ready(0xE301)
    self.observations()
    self.rx(0xC9, bytes([0, 0, 0, 32, 0, 1, 0, 0]))
    self.assertFalse(self.safety.get_brake_pressed_prev())
    self.rx(0xF1, bytes([0, 5]) + bytes(4))
    self.assertFalse(self.safety.get_brake_pressed_prev())
    self.rx(0xF1, bytes([0, 6]) + bytes(4))
    self.assertTrue(self.safety.get_brake_pressed_prev())

  def test_volt_ascm_forbidden_adas_outputs(self):
    for word in (0xE410, 0xE411, 0xE412, 0xE413, 0xE400, 0xE401, 0xE402, 0xE403):
      self.init(word)
      for addr, bus, length in ((0x409, 0, 7), (0x40A, 0, 7), (0xA1, 1, 7), (0x306, 1, 8), (0x308, 1, 7), (0x310, 1, 8)):
        self.assertFalse(self.safety.safety_tx_hook(libsafety_py.make_CANPacket(addr, bus, bytes(length))))

  def test_volt_ascm_analog_dlc_and_profile_reset(self):
    for length in (6, 7, 8):
      self.init(0xE410)
      self.observations(sensor=False, gear_source=False, analog=False)
      self.rx(0xBE, bytes(length))
      self.safety.safety_tick()
      self.assertTrue(self.safety.safety_config_valid())
      if not self.release:
        self.init(0xE400)
        self.observations(analog=False)
        self.rx(0xBE, bytes(length))
        self.safety.safety_tick()
        self.engage()
        self.assertTrue(self.safety.safety_tx_hook(self.gas(100)))
    # Alternate BE layouts are not inherited by the next gateway owner.
    self.init(0xE310)
    self.observations(sensor=False, gear_source=False, analog=False)
    self.rx(0xBE, bytes(8))
    self.safety.safety_tick()
    self.assertFalse(self.safety.safety_config_valid())
    self.rx(0xBE, bytes(6))
    self.safety.safety_tick()
    self.assertTrue(self.safety.safety_config_valid())

  def test_volt_ascm_selected_physical_brake(self):
    if self.release:
      self.skipTest("Active Volt interceptor profiles are DEBUG-only")
    for word in (0xE400, 0xE402):
      self.ready(word)
      self.rx(0xC9, bytes([0, 0, 0, 32, 0, 1, 0, 0]))
      self.assertFalse(self.safety.get_brake_pressed_prev())
      self.rx(0xBE, bytes([0, 7]) + bytes(4))
      self.assertFalse(self.safety.get_brake_pressed_prev())
      self.rx(0xBE, bytes([0, 8]) + bytes(4))
      self.assertTrue(self.safety.get_brake_pressed_prev())
    for word in (0xE401, 0xE403):
      self.ready(word)
      self.rx(0xF1, bytes([0, 100]) + bytes(4))
      self.assertFalse(self.safety.get_brake_pressed_prev())
      self.observations(brake=True)
      self.assertTrue(self.safety.get_brake_pressed_prev())

  def test_volt_gateway_gear_cadence_and_expiry(self):
    if self.release:
      self.skipTest("Active Volt interceptor profiles are DEBUG-only")
    for word in (0xE300, 0xE301, 0xE302, 0xE303, 0xE400, 0xE401, 0xE402, 0xE403, 0xE500, 0xE501, 0xE502, 0xE503):
      self.ready(word)
      for tick in range(220):
        self.observations(gear_source=tick % 11 == 0)
        self.assertTrue(self.safety.safety_config_valid())
        self.assertTrue(self.safety.safety_tx_hook(self.gas(100)))
      self.observations(gear_source=True)
      for _ in range(100):
        self.observations(gear_source=False)
      self.assertTrue(self.safety.safety_tx_hook(self.gas(100)))
      self.observations(gear_source=False)
      self.assertFalse(self.safety.safety_tx_hook(self.gas(100)))
      self.observations(gear_source=True)
      self.assertFalse(self.safety.safety_tx_hook(self.gas(100)))
      self.engage()
      self.assertTrue(self.safety.safety_tx_hook(self.gas(100)))

  def test_volt_gateway_stock_no_pedal_or_gear_authority(self):
    for word in (0xE310, 0xE311, 0xE312, 0xE313, 0xE410, 0xE411, 0xE412, 0xE413, 0xE510, 0xE511, 0xE512, 0xE513):
      self.init(word)
      self.observations(sensor=False, gear_source=False)
      self.engage()
      self.assertTrue(self.safety.safety_config_valid())
      for frame in (self.pedal(), self.gas(), self.brake(100)):
        self.assertFalse(self.safety.safety_tx_hook(frame))

  def test_volt_gateway_stock_cancel_physical_credit(self):
    for word in (0xE310, 0xE311, 0xE312, 0xE313, 0xE410, 0xE411, 0xE412, 0xE413, 0xE510, 0xE511, 0xE512, 0xE513):
      self.init(word)
      self.observations(sensor=False, gear_source=False)
      neutral = gmcan.create_buttons(self.packer, 0, 1, 1)
      cancel = self.packet(gmcan.create_buttons(self.packer, 2, 1, 6))
      self.assertFalse(self.safety.safety_tx_hook(cancel))
      self.assertTrue(self.rx(neutral[0], neutral[1]))
      for button in (1, 2, 3, 4, 5):
        self.assertFalse(self.safety.safety_tx_hook(self.packet(gmcan.create_buttons(self.packer, 2, 1, button))))
      self.assertFalse(self.safety.safety_tx_hook(self.packet(gmcan.create_buttons(self.packer, 0, 1, 6))))
      self.assertFalse(self.safety.safety_tx_hook(self.packet(gmcan.create_buttons(self.packer, 2, 2, 6))))
      self.assertTrue(self.safety.safety_tx_hook(cancel))
      self.assertFalse(self.safety.safety_tx_hook(cancel))
      self.assertTrue(self.rx(neutral[0], neutral[1]))
      self.assertFalse(self.safety.safety_tx_hook(cancel))
      self.now += 50000
      self.safety.set_timer(self.now)
      next_neutral = gmcan.create_buttons(self.packer, 0, 2, 1)
      self.assertTrue(self.rx(next_neutral[0], next_neutral[1]))
      next_cancel = self.packet(gmcan.create_buttons(self.packer, 2, 2, 6))
      self.assertTrue(self.safety.safety_tx_hook(next_cancel))
      for changes in ({'main': False}, {'acc': 0}):
        self.init(word)
        self.observations(sensor=False, gear_source=False, **changes)
        self.assertTrue(self.rx(neutral[0], neutral[1]))
        self.assertFalse(self.safety.safety_tx_hook(cancel))
      self.init(word)
      self.observations(sensor=False, gear_source=False)
      self.assertTrue(self.rx(neutral[0], neutral[1]))
      self.safety.set_timer(self.now + 100001)
      self.assertFalse(self.safety.safety_tx_hook(cancel))

  def test_reduced_volt_gap_and_late_duplicate_require_two_fresh_slots(self):
    for word in (0xE212, 0xE213, *range(0xE310, 0xE314), *range(0xE410, 0xE414), *range(0xE510, 0xE514)):
      with self.subTest(word=hex(word)):
        self.init(word)
        for stamp, counter in ((1000, 0), (151000, 0), (181000, 1), (211000, 2), (216000, 2)):
          self.safety.set_timer(stamp)
          for name, values in (('ECMEngineStatus', {'CruiseMainOn': 1}), ('AcceleratorPedal2', {'CruiseState': 2})):
            frame = self.packer.make_can_msg(name, 0, values)
            self.assertTrue(self.rx(frame[0], frame[1]))
          neutral = gmcan.create_buttons(self.packer, 0, counter, 1)
          self.assertTrue(self.rx(neutral[0], neutral[1]))
          cancel = self.packet(gmcan.create_buttons(self.packer, 0 if word in (0xE212, 0xE213) else 2, counter, 6))
          self.assertEqual(bool(self.safety.safety_tx_hook(cancel)), stamp in (1000, 211000))
          self.assertFalse(self.safety.safety_tx_hook(cancel))

  def test_volt_interceptor_gas_withdraws_inactive_hold_and_rearm_credit(self):
    if self.release:
      self.skipTest("Active Volt interceptor profiles are DEBUG-only")
    for word in (0xE220, 0xE221, 0xE222, 0xE223, 0xE260, 0xE261, 0xE262, 0xE263,
                 0xE320, 0xE321, 0xE322, 0xE323, 0xE360, 0xE361, 0xE362, 0xE363,
                 0xE420, 0xE421, 0xE422, 0xE423, 0xE460, 0xE461, 0xE462, 0xE463,
                 0xE520, 0xE521, 0xE522, 0xE523, 0xE560, 0xE561, 0xE562, 0xE563):
      for fault in ('gas', 'adc', 'stale'):
        self.init(word)
        for _ in range(320):
          self.observations(speed=100)
        self.observations(speed=0, brake=True)
        self.assertFalse(self.safety.get_controls_allowed())
        brake = 100
        raw = 0x1000 - brake
        checksum = (0x10000 - (0xD << 12) - raw) & 0xFFFF
        hold = libsafety_py.make_CANPacket(0x315, 2 if 0xE500 <= word <= 0xE563 else 0, bytes([0xD0 | (raw >> 8), raw & 255, checksum >> 8, checksum & 255, 0]))
        self.assertTrue(self.safety.safety_tx_hook(hold))
        checksum = (0x10000 - (0xD << 12) - raw - 1) & 0xFFFF
        hold = libsafety_py.make_CANPacket(0x315, 2 if 0xE500 <= word <= 0xE563 else 0, bytes([0xD0 | (raw >> 8), raw & 255, checksum >> 8, checksum & 255, 1]))
        data = bytearray.fromhex('053502ba0164' if fault == 'gas' else '0279012a06f6')
        if fault == 'adc':
          data[:2] = (4096).to_bytes(2, 'big')
        data[4] = self.sensor_counter & 15
        data[5] = gmcan.pedal_crc(data)
        self.sensor_counter += 1
        self.rx(0x201, data)
        if fault == 'stale':
          self.now += 100001
          self.safety.set_timer(self.now)
        self.assertFalse(self.safety.safety_tx_hook(hold))
        self.observations(speed=0, brake=False)
        self.assertFalse(self.safety.safety_tx_hook(hold))

  def test_volt_camera_exact_compositions_and_maneuver_bounds(self):
    active = (0xE200, 0xE201, 0xE202, 0xE203, 0xE220, 0xE221, 0xE222, 0xE223,
              0xE240, 0xE241, 0xE242, 0xE243, 0xE260, 0xE261, 0xE262, 0xE263)
    for word in active:
      with self.subTest(word=hex(word)):
        self.ready(word)
        if self.release:
          self.assertFalse(self.safety.safety_tx_hook(self.gas(1)))
          self.assertFalse(self.safety.safety_tx_hook(self.pedal(.16)))
          continue
        self.assertTrue(self.safety.safety_config_valid())
        self.observations(speed=231)
        self.neutral_pair()
        self.assertFalse(self.safety.safety_tx_hook(self.pedal(.161)))
        self.assertTrue(self.safety.safety_tx_hook(self.pedal(.16)))
        self.assertTrue(self.safety.safety_tx_hook(self.pedal(0, 1)))
        self.observations(speed=232)
        self.neutral_pair(2)
        self.assertFalse(self.safety.safety_tx_hook(self.pedal(.16, 2)))
        self.observations(speed=0, regen=True)
        self.assertFalse(self.safety.safety_tx_hook(self.pedal(idx=2)))
    for word in (0xE210, 0xE211, 0xE212, 0xE213):
      self.init(word)
      self.observations(sensor=False, gear_source=False)
      self.assertTrue(self.safety.safety_config_valid())
      self.assertFalse(self.safety.safety_tx_hook(self.pedal(.16)))
      self.assertFalse(self.safety.safety_tx_hook(self.gas(1)))
    for word in (0xE204, 0xE214, 0xE224, 0xE244, 0xE264, 0xE2FF):
      self.ready(word)
      self.assertFalse(self.safety.safety_tx_hook(self.pedal(.16)))
      self.assertFalse(self.safety.safety_tx_hook(self.gas(1)))

  def test_exact_profiles_and_stock_without_pedal_or_gear(self):
    for word in (0xE110, 0xE111, 0xE112, 0xE113):
      self.init(word)
      self.observations(sensor=False, gear_source=False)
      self.assertTrue(self.safety.safety_config_valid())
      self.assertTrue(self.safety.get_controls_allowed())
      steer = self.packer.make_can_msg('ASCMLKASteeringCmd', 0, {'LKASteeringCmd': 1, 'LKASteeringCmdActive': 1})
      self.assertTrue(self.safety.safety_tx_hook(self.packet(steer)))
      self.assertFalse(self.safety.safety_tx_hook(self.pedal()))
      self.assertFalse(self.safety.safety_tx_hook(self.gas(1)))
    for word in (0xE100, 0xE101, 0xE102, 0xE103):
      self.ready(word)
      if self.release:
        self.assertFalse(self.safety.safety_tx_hook(self.gas(1)))
        self.assertFalse(self.safety.safety_tx_hook(self.pedal()))
      else:
        self.assertTrue(self.safety.safety_config_valid())
        self.assertFalse(self.safety.safety_tx_hook(self.pedal()))
        self.neutral_pair()
        self.assertTrue(self.safety.safety_tx_hook(self.pedal()))

  def test_launch_requires_neutral_counter_epoch_and_no_overlap(self):
    if self.release:
      self.skipTest("Active camera interceptor profiles are DEBUG-only")
    self.ready(0xE100)
    self.assertFalse(self.safety.safety_tx_hook(self.pedal()))
    self.assertTrue(self.safety.safety_tx_hook(self.gas()))
    self.assertFalse(self.safety.safety_tx_hook(self.pedal()))
    self.assertTrue(self.safety.safety_tx_hook(self.brake()))
    self.assertFalse(self.safety.safety_tx_hook(self.pedal(idx=1)))
    self.assertTrue(self.safety.safety_tx_hook(self.pedal()))
    self.assertFalse(self.safety.safety_tx_hook(self.gas(1)))
    self.assertFalse(self.safety.safety_tx_hook(self.brake(1)))
    self.assertTrue(self.safety.safety_tx_hook(self.pedal(0, 1)))
    self.assertTrue(self.safety.safety_tx_hook(self.gas(2698, 1)))
    self.assertFalse(self.safety.safety_tx_hook(self.gas(2699, 1)))
    self.assertTrue(self.safety.safety_tx_hook(self.brake(400, 1)))
    self.assertFalse(self.safety.safety_tx_hook(self.brake(401, 1)))

  def test_physical_nearzero_and_driver_withdrawal(self):
    if self.release:
      self.skipTest("Active camera interceptor profiles are DEBUG-only")
    for changes in ({'speed': 34}, {'speed': 35}, {'speed': 0, 'right': 35}, {'acc': 0}, {'acc': 1}, {'acc': 3},
                    {'main': False}, {'brake': True}, {'gas': True}, {'gear': 2}):
      self.ready(0xE101)
      self.observations(**changes)
      # Neutral releases remain legal even if driver/state admission withdraws.
      self.assertTrue(self.safety.safety_tx_hook(self.gas(enabled=self.safety.get_controls_allowed())))
      self.assertTrue(self.safety.safety_tx_hook(self.brake()))
      allowed = changes == {'speed': 34}
      self.assertEqual(self.safety.safety_tx_hook(self.pedal()), allowed)

  def test_stale_pair_and_selected_analog_deny_all_demands(self):
    if self.release:
      self.skipTest("Active camera interceptor profiles are DEBUG-only")
    for word in (0xE100, 0xE101):
      for missing in ('sensor', 'analog'):
        self.ready(word)
        for _ in range(32):
          self.observations(**{missing: False})
          if missing == 'analog':
            self.rx(0xBE if word == 0xE101 else 0xF1, bytes(6))
        self.assertFalse(self.safety.safety_tx_hook(self.gas(1)))
        self.assertFalse(self.safety.safety_tx_hook(self.brake(1)))
        self.assertFalse(self.safety.safety_tx_hook(self.pedal()))
        self.assertTrue(self.safety.safety_tx_hook(self.gas(enabled=False)))
        self.assertTrue(self.safety.safety_tx_hook(self.brake()))

  def test_credit_expiry_invalid_shapes_and_timer_wrap(self):
    if self.release:
      self.skipTest("Active camera interceptor profiles are DEBUG-only")
    self.ready(0xE100)
    self.neutral_pair()
    for _ in range(9):
      self.observations()
    self.assertFalse(self.safety.safety_tx_hook(self.pedal()))
    bad = bytearray(gmcan.create_gas_regen_command(self.packer, 0, -500, 0, True, False)[1])
    bad[7] ^= 1
    self.assertFalse(self.safety.safety_tx_hook(libsafety_py.make_CANPacket(0x2CB, 0, bad)))
    self.assertTrue(self.safety.safety_tx_hook(self.brake()))
    self.assertFalse(self.safety.safety_tx_hook(self.pedal()))
    self.now = 0xFFFF0000
    self.observations()
    self.neutral_pair()
    self.now = (self.now + 100_000) & 0xFFFFFFFF
    self.observations()
    self.assertFalse(self.safety.safety_tx_hook(self.pedal()))

  def test_counter_three_to_zero_and_unknown_neighbors(self):
    if not self.release:
      self.ready(0xE102)
      for idx in (3, 0, 1):
        self.neutral_pair(idx)
        self.assertTrue(self.safety.safety_tx_hook(self.pedal(idx=idx)))
      self.neutral_pair(0)
      self.assertFalse(self.safety.safety_tx_hook(self.pedal(idx=0)))
      self.assertFalse(self.safety.safety_tx_hook(self.pedal(idx=4)))
    for word in (0xE0FF, 0xE104, 0xE10F, 0xE114, 0xE11F):
      self.ready(word)
      self.assertFalse(self.safety.safety_tx_hook(self.pedal()))
      self.assertFalse(self.safety.safety_tx_hook(self.gas(1)))

  def test_profile_reset_does_not_require_active_tails_in_stock(self):
    for word in (0xE102, 0xE110, 0xE103, 0xE113, 0xC171):
      self.init(word)
      self.observations(sensor=False, gear_source=False)
      if word not in (0xE102, 0xE103):
        # Stock/profile baseline excludes sensor and gear health from RX admission.
        self.assertTrue(self.safety.safety_config_valid())
      self.assertFalse(self.safety.safety_tx_hook(self.pedal()))

  def test_extended_rx_storage_resets_across_camera_hold_and_stock(self):
    if self.release:
      self.skipTest("Active camera interceptor profiles are DEBUG-only")
    from opendbc.safety.tests.test_gm_volt_auto_hold import TestVoltAutoHold

    for camera in (0xE100, 0xE101, 0xE102, 0xE103):
      self.ready(camera)
      self.assertTrue(self.safety.safety_config_valid())
      hold = TestVoltAutoHold()
      hold.init(word=0x4287)
      for _ in range(32):
        hold.observations(be_length=8)
      self.assertTrue(self.safety.safety_config_valid())
      hold.init(word=0x4084)
      hold.observations(analog_source=False, healthy=False)
      self.assertFalse(self.safety.safety_config_valid())
      hold.observations()
      self.assertTrue(self.safety.safety_config_valid())
      self.init(camera)
      self.observations(sensor=False, gear_source=False)
      self.assertFalse(self.safety.safety_config_valid())
      self.observations()
      self.assertTrue(self.safety.safety_config_valid())
      self.init(0xE110 if camera in (0xE100, 0xE102) else 0xE111)
      self.observations(sensor=False, gear_source=False)
      self.assertTrue(self.safety.safety_config_valid())
      self.init(0xC171)
      self.observations(sensor=False, gear_source=False)
      self.assertTrue(self.safety.safety_config_valid())

  def test_physical_adc_samples_preserve_engagement_and_driver_gas_withdrawal(self):
    if self.release:
      self.skipTest("Active camera interceptor profiles are DEBUG-only")
    samples = ('053502ba0164', '04e30286048f', '046c024108e3', '0279012a06f6')
    for word in (0xE100, 0xE101, 0xE102, 0xE103):
      for sample in samples:
        with self.subTest(word=hex(word), sample=sample):
          self.init(word)
          self.observations(sensor=False)
          data = bytes.fromhex(sample)
          self.assertEqual(gmcan.pedal_crc(data), data[5])
          self.assertTrue(self.rx(0x201, data))
          self.safety.safety_tick()
          self.engage()
          self.assertTrue(self.safety.get_controls_allowed())
          steering = gmcan.create_steering_control(self.packer, 0, 0, 0, True)
          self.assertTrue(self.safety.safety_tx_hook(self.packet(steering)))
          driver_gas = int.from_bytes(data[:2], 'big') + int.from_bytes(data[2:4], 'big') > 1190
          if driver_gas:
            self.assertFalse(self.safety.safety_tx_hook(self.gas(1)))
            self.assertFalse(self.safety.safety_tx_hook(self.brake(1)))
            self.assertFalse(self.safety.safety_tx_hook(self.pedal()))
          else:
            self.neutral_pair()
            self.assertTrue(self.safety.safety_tx_hook(self.pedal()))

  def test_volt_ascm_fixed_launch_requires_matching_pedal_and_neutral_pair(self):
    def sample(first=310, second=598):
      data = bytearray(first.to_bytes(2, 'big') + second.to_bytes(2, 'big') + bytes([self.sensor_counter, 0]))
      self.sensor_counter += 1
      data[5] = gmcan.pedal_crc(data)
      self.rx(0x201, data)

    for word in (0xE403, 0xE423, 0xE443, 0xE463, 0xE401, 0xE402, 0xE303, 0xE503):
      with self.subTest(word=hex(word)):
        self.init(word)
        if self.release:
          self.assertFalse(self.safety.safety_tx_hook(self.packet(gmcan.create_volt_ascm_launch(0))))
          continue
        sample()
        self.observations(sensor=False)
        self.safety.set_controls_allowed(True)
        self.neutral_pair()
        volt = self.packet(gmcan.create_volt_ascm_launch(0))
        self.assertFalse(self.safety.safety_tx_hook(volt))
        sample()
        sample()
        if word not in (0xE403, 0xE423, 0xE443, 0xE463):
          self.assertFalse(self.safety.safety_tx_hook(volt))
          continue
        self.assertFalse(self.safety.safety_tx_hook(self.pedal()))
        for pos in (1, 3):
          data = bytearray(gmcan.create_volt_ascm_launch(0)[1])
          data[pos] += 1
          data[5] = gmcan.pedal_crc(data)
          self.assertFalse(self.safety.safety_tx_hook(libsafety_py.make_CANPacket(0x200, 0, bytes(data))))
        self.assertTrue(self.safety.safety_tx_hook(volt))
        self.assertFalse(self.safety.safety_tx_hook(self.pedal(idx=1)))
        sample(605, 304)
        for _ in range(3):
          sample()
        self.neutral_pair(1)
        self.assertFalse(self.safety.safety_tx_hook(self.packet(gmcan.create_volt_ascm_launch(1))))

  def test_volt_ascm_low_first_launch_withdrawal(self):
    if self.release:
      self.skipTest("Active Volt interceptor profiles are DEBUG-only")
    for changes in ({'speed': 11}, {'right': 11}, {'speed': 35}, {'acc': 1}, {'acc': 3}, {'main': False}, {'gas': True},
                    {'brake': True}, {'gear': 2}, {'regen': True}, {'sensor': False}):
      with self.subTest(changes=changes):
        self.init(0xE403)
        for i in range(3):
          data = bytearray([1, 54, 2, 86, i, 0])
          data[5] = gmcan.pedal_crc(data)
          self.rx(0x201, data)
        self.observations(sensor=False)
        self.safety.set_controls_allowed(True)
        volt = self.packet(gmcan.create_volt_ascm_launch(0))
        self.assertFalse(self.safety.safety_tx_hook(volt))
        self.neutral_pair()
        if 'sensor' in changes:
          self.safety.set_timer(self.now + 101_000)
        else:
          self.observations(sensor=False, **changes)
        self.assertFalse(self.safety.safety_tx_hook(volt))

  def test_volt_sascm_echo_needs_recent_native_launch_and_physical_rest(self):
    if self.release:
      self.skipTest("Active Volt interceptor profiles are DEBUG-only")

    def sample(first=310, second=598):
      data = first.to_bytes(2, 'big') + second.to_bytes(2, 'big') + bytes([self.sensor_counter % 16])
      self.sensor_counter += 1
      self.rx(0x201, data + bytes([gmcan.pedal_crc(data)]))

    for case in ('echo', 'no_response', 'missing_sascm', 'other_word', 'driver', 'light', 'stale', 'level', 'motion',
                 'brake', 'regen', 'cancel', 'missing_pair', 'acc_off', 'bad_sensor', 'no_permission'):
      with self.subTest(case=case):
        self.init(0xE423 if case == 'other_word' else 0xE403)
        for _ in range(3):
          sample()
        self.observations(sensor=False)
        self.engage()
        count = {'echo': 33, 'no_response': 3}.get(case, 1)
        for i in range(count + 1):
          idx = i % 4
          self.now += 40_000
          self.safety.set_timer(self.now)
          if case != 'missing_sascm':
            self.rx(0x2FF, bytes([1, 0, 0, 0]))
          sample()
          level = 0 if i == 0 or case == 'no_response' else 22 if case == 'level' else 20
          self.rx(0x1C4, bytes([0, 128, 0, 0, 0, level, 0, 0]))
          if i > 0:
            self.assertEqual(self.safety.get_gas_pressed_prev(), case in ('missing_sascm', 'other_word', 'level'))
          if i == count and case == 'missing_pair':
            self.assertTrue(self.safety.safety_tx_hook(self.gas(idx=idx)))
          elif i == count and case == 'acc_off':
            self.assertTrue(self.safety.safety_tx_hook(self.gas(idx=idx, enabled=False)))
            self.assertTrue(self.safety.safety_tx_hook(self.brake(idx=idx)))
          else:
            self.neutral_pair(idx)
          if i == count:
            if case == 'driver':
              sample(420, 815)
            elif case == 'light':
              sample(325, 625)
            elif case == 'stale':
              self.safety.set_timer(self.now + 20001)
            elif case == 'motion':
              self.rx(0x34A, bytes([0, 0, 0, 11, 0]))
            elif case == 'brake':
              self.rx(0xC9, bytes([0, 0, 0, 32, 0, 1, 0, 0]))
            elif case == 'regen':
              self.rx(0xBD, bytes([0x20]) + bytes(6))
            elif case == 'cancel':
              self.rx(0x1E1, bytes([0, 0, 0, 0, 0, 0x60, 0]))
            elif case == 'bad_sensor':
              self.rx(0x201, bytes(6))
            elif case == 'no_permission':
              self.safety.set_controls_allowed(False)
          self.assertEqual(self.safety.safety_tx_hook(self.packet(gmcan.create_volt_ascm_launch(idx))), i < count, i)
          if i < count:
            self.assertFalse(self.safety.safety_tx_hook(self.gas(1, idx)))
            self.assertFalse(self.safety.safety_tx_hook(self.brake(1, idx)))
          else:
            self.assertTrue(self.safety.safety_tx_hook(self.pedal(0, idx)))
          if i < count - 1:
            self.observations(sensor=False)
            self.now -= 10_000

  def test_adc_fault_crc_and_pedal_ceiling(self):
    if self.release:
      self.skipTest("Active camera interceptor profiles are DEBUG-only")
    for fault in ('crc', 'state', 'adc1', 'adc2', 'repeat'):
      self.ready(0xE100)
      data = bytearray([2, 92, 1, 48, self.sensor_counter & 15, 0])
      if fault == 'state':
        data[4] |= 0x10
      if fault == 'adc1':
        data[0:2] = (4096).to_bytes(2, 'big')
      if fault == 'adc2':
        data[2:4] = (4096).to_bytes(2, 'big')
      if fault == 'repeat':
        data[4] = (self.sensor_counter - 1) & 15
      data[5] = gmcan.pedal_crc(data)
      if fault == 'crc':
        data[5] ^= 1
      self.rx(0x201, data)
      self.assertFalse(self.safety.safety_tx_hook(self.gas(1)))
      self.assertFalse(self.safety.safety_tx_hook(self.brake(1)))
      self.assertFalse(self.safety.safety_tx_hook(self.pedal()))
    self.ready(0xE100)
    self.neutral_pair()
    self.assertFalse(self.safety.safety_tx_hook(self.pedal(19 / 255)))
    self.assertTrue(self.safety.safety_tx_hook(self.pedal(18 / 255)))

  def test_positive_acc_invalidates_neutral_credit(self):
    if self.release:
      self.skipTest("Active camera interceptor profiles are DEBUG-only")
    self.ready(0xE103)
    self.neutral_pair()
    self.assertTrue(self.safety.safety_tx_hook(self.gas(1)))
    self.assertFalse(self.safety.safety_tx_hook(self.pedal()))
    self.neutral_pair()
    self.assertTrue(self.safety.safety_tx_hook(self.pedal()))
    self.observations(main=False)
    self.assertFalse(self.safety.safety_tx_hook(self.gas(1)))
    self.assertFalse(self.safety.safety_tx_hook(self.brake(1)))
    self.assertFalse(self.safety.safety_tx_hook(self.pedal(idx=1)))
    self.assertTrue(self.safety.safety_tx_hook(self.pedal(0, 1)))
