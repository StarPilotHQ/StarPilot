import unittest
from types import SimpleNamespace

from opendbc.can import CANPacker
from opendbc.car import structs
from opendbc.car.hyundai.carnival_adrv import create_carnival_adrv_messages
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.safety.tests.libsafety import libsafety_py
from opendbc.safety.tests import test_hyundai_shared_canfd_stock_aol as fixtures

GAS_WORDS = (0x20B4, 0x28B4)
HYBRID_WORDS = (0x20B6, 0x28B6, 0x2CB6)
WORDS = GAS_WORDS + HYBRID_WORDS
NEW_BUSES = {0x100: (0, 2), 0x500: (0, 2), 0x161: (1,), 0x162: (1,), 0x1E5: (1,), 0x38C: (1,)}


class TestCarnivalAdrv(unittest.TestCase):
  packet = staticmethod(fixtures.TestHyundaiSharedCanfdStockAol.packet)
  healthy = fixtures.TestHyundaiSharedCanfdStockAol.healthy

  def setUp(self):
    self.safety = libsafety_py.libsafety
    self.packer = CANPacker("hyundai_canfd_generated")
    self.release = self.safety.set_safety_hooks(structs.CarParams.SafetyModel.allOutput, 0) != 0
    self.can = SimpleNamespace(ACAN=0, ECAN=1, CAM=2)

  def tearDown(self):
    self.safety.set_alternative_experience(0)
    self.safety.set_safety_hooks(structs.CarParams.SafetyModel.noOutput, 0)

  def mode(self, word, *, healthy=True):
    self.safety.set_alternative_experience(32 if word & 0x800 else 0)
    self.assertEqual(self.safety.set_safety_hooks(structs.CarParams.SafetyModel.hyundaiCanfd, word), 0)
    self.safety.init_tests()
    self.safety.set_timer(1_000_000)
    if healthy:
      self.healthy(word)
      self.safety.safety_tick()

  def frames(self, *, parked=True, drive_gear=False, hybrid=False):
    return create_carnival_adrv_messages(self.packer, self.can, 0, parked=parked, drive_gear=drive_gear, hybrid=hybrid)

  def tx(self, frame):
    return self.safety.safety_tx_hook(self.packet(frame))

  def move(self):
    speeds = dict.fromkeys(("WHL_SpdFLVal", "WHL_SpdFRVal", "WHL_SpdRLVal", "WHL_SpdRRVal"), 36.)
    self.assertTrue(self.safety.safety_rx_hook(self.packet(self.packer.make_can_msg("WHEEL_SPEEDS", 1, {"COUNTER": 7, **speeds}))))

  def test_replacements_are_allowed_only_for_the_carnival_profiles(self):
    for word in WORDS:
      hybrid = word in HYBRID_WORDS
      self.mode(word)
      for frame in self.frames(hybrid=hybrid) + self.frames(drive_gear=True, hybrid=hybrid):
        self.assertEqual(self.tx(frame), not self.release, (hex(word), hex(frame[0]), frame[2]))
    for word in (0x20B0, 0x20B2, 0xB4, 0x8B4, 0x95, 0x895):
      self.mode(word, healthy=False)
      if not self.release:
        self.healthy(word)
        self.safety.safety_tick()
      for frame in self.frames():
        if frame[0] in NEW_BUSES:
          self.assertFalse(self.tx(frame), (hex(word), hex(frame[0])))

  def test_exact_bus_length_body_and_checksum(self):
    if self.release:
      return
    for word in WORDS:
      self.mode(word)
      templates = {address: data for address, data, _ in self.frames(hybrid=word in HYBRID_WORDS)}
      for address, buses in NEW_BUSES.items():
        data = templates[address]
        for bus in (0, 1, 2):
          self.assertEqual(self.tx((address, data, bus)), bus in buses, (hex(address), bus))
        bus = buses[0]
        self.assertFalse(self.tx((address, data[:8], bus)))
        self.assertFalse(self.tx((address, bytes([data[0] ^ 1]) + data[1:], bus)))
        for index in range(3, len(data)):
          changed = bytearray(data)
          changed[index] ^= 0x80
          changed[:2] = hkg_can_fd_checksum(address, None, changed).to_bytes(2, "little")
          self.assertFalse(self.tx((address, bytes(changed), bus)), (hex(address), index))
      self.assertFalse(self.tx((0x1BA, bytes(24), 1)))

  def test_gas_and_hybrid_bodies_are_not_interchangeable(self):
    if self.release:
      return
    for word in WORDS:
      hybrid = word in HYBRID_WORDS
      self.mode(word)
      other = {address: (address, data, bus) for address, data, bus in self.frames(hybrid=not hybrid)}
      for address in (0x100, 0x161, 0x162):
        self.assertFalse(self.tx(other[address]), (hex(word), hex(address)))

  def test_motion_messages_stop_when_moving(self):
    if self.release:
      return
    for word in WORDS:
      self.mode(word)
      self.move()
      for frame in self.frames(hybrid=word in HYBRID_WORDS):
        self.assertEqual(self.tx(frame), frame[0] not in (0x100, 0x500), hex(frame[0]))

  def test_missing_sources_and_returning_factory_cruise_block(self):
    if self.release:
      return
    for word in WORDS:
      self.mode(word, healthy=False)
      for frame in self.frames(hybrid=word in HYBRID_WORDS):
        if frame[0] in NEW_BUSES:
          self.assertFalse(self.tx(frame))
      self.mode(word)
      self.safety.safety_rx_hook(self.packet(self.packer.make_can_msg("SCC_CONTROL", 1, {"COUNTER": 1})))
      self.assertTrue(self.safety.get_relay_malfunction())
      for frame in self.frames(hybrid=word in HYBRID_WORDS):
        self.assertFalse(self.tx(frame))

  def test_sender_cadence_and_counters(self):
    sent = {}
    for index in range(200):
      for address, data, bus in create_carnival_adrv_messages(self.packer, self.can, index, parked=index < 100, drive_gear=index >= 100):
        if address != 0x160:
          self.assertEqual(int.from_bytes(data[:2], "little"), hkg_can_fd_checksum(address, None, bytearray(data)))
        sent.setdefault((address, bus), []).append((index, data[2]))
    counts = {key: len(value) for key, value in sent.items()}
    self.assertEqual(counts, {(0x100, 0): 100, (0x100, 2): 100, (0x500, 0): 5, (0x500, 2): 5, (0x160, 1): 100, (0x161, 1): 40,
                              (0x162, 1): 40, (0x1DA, 1): 2, (0x1E5, 1): 40, (0x1EA, 1): 40, (0x200, 1): 40, (0x345, 1): 10, (0x38C, 1): 10})
    for key, samples in sent.items():
      if key[0] != 0x160:
        self.assertEqual([count for _, count in samples], list(range(len(samples))), key)


if __name__ == "__main__":
  unittest.main()
