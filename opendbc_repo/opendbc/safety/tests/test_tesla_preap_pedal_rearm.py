"""Pedal mode39: a validated physical pull re-arms cruise after controls were dropped without a cancel.

Route 0000007e (2026-12-20): the comma restarted mid-drive. A pull 16 s after boot was granted by the panda, but
openpilot was still initializing, so the heartbeat engaged-mismatch in main.c cleared controls_allowed 2.4 s later.
That path does not call pcm_cruise_check(false), so cruise_engaged_prev stayed set and the panda ignored the next
double pull (47.2 s, 47.4 s) while the host engaged on it: controlsMismatch 1.7 s later. Only a stalk cancel cleared
it. Standalone helpers (no openpilot imports) so this runs with libsafety alone.
"""
import hashlib
import struct
import unittest

from opendbc.car.tesla.tests.preap_stream import PreAPStream
from opendbc.car.tesla.preap.pedal_contract import D, M1, M2, PedalCalibration
from opendbc.safety.tests.libsafety import libsafety_py

WORD = 1  # pedal, no host radar config


def native_words(calibration, word, cp_bytes):
  prefix = struct.pack('<HHHHff', 1, calibration.bus, word, 0xD051, calibration.factor, calibration.zero)
  return struct.unpack('<24H', prefix + hashlib.sha256(cp_bytes).digest())


def feedback_frame(calibration, counter, di=0.):
  physical = calibration.physical(di)
  prefix = struct.pack('>HHB', int((physical - D) / M1), int((physical - D) / M2), counter & 15)
  return 0x552, prefix + bytes([(0x52 + 0x05 + sum(prefix)) & 255]), calibration.bus


class TestTeslaPreapPedalRearm(unittest.TestCase):
  def setUp(self):
    self.safety = libsafety_py.libsafety
    self.calibration = PedalCalibration(1., 0., 2)
    self.safety.init_tests()
    self.assertEqual(self.safety.set_safety_hooks(0, 0), 0)
    self.safety.set_aol_test_heartbeat(False)
    self.safety.set_alternative_experience(32)
    for i, value in enumerate(native_words(self.calibration, WORD, b'rearm-test')):
      self.assertTrue(self.safety.tesla_preap_test_config_word(i, value))
    self.assertTrue(self.safety.tesla_preap_test_config_word(0xFFFF, 0xC051))
    self.assertEqual(self.safety.set_safety_hooks(39, WORD), 0)
    self.stream = PreAPStream()
    self.tick = 0
    self.run_ticks(60)

  def run_ticks(self, count, *, lever_at=(), brake=1, gear=4):
    for _ in range(count):
      self.tick += 1
      self.safety.set_timer(1_000_000 + self.tick * 10000)
      frames = self.stream.frames(self.tick, lever=2 if self.tick in lever_at else 0, cruise=1, brake=brake, gear=gear)
      if self.tick % 2 == 0:
        frames.append(feedback_frame(self.calibration, self.tick // 2))
      for address, data, source in frames:
        self.safety.safety_rx_hook(libsafety_py.make_CANPacket(address, source, data))
      self.safety.safety_tick()

  def pull(self):
    self.run_ticks(10, lever_at=(self.tick + 1,))

  def test_first_pull_grants(self):
    self.assertFalse(self.safety.get_controls_allowed())
    self.pull()
    self.assertTrue(self.safety.get_controls_allowed())

  def test_pull_after_heartbeat_drop_grants_again(self):
    self.pull()
    self.assertTrue(self.safety.get_controls_allowed())
    self.safety.set_controls_allowed(False)  # main.c heartbeat engaged-mismatch: no pcm_cruise_check(false)
    self.run_ticks(30)
    self.assertFalse(self.safety.get_controls_allowed())
    self.pull()
    self.assertTrue(self.safety.get_controls_allowed(), 'a validated physical pull is a new cruise request')

  def test_held_lever_does_not_rearm(self):
    self.run_ticks(1, lever_at=(self.tick + 1,))
    self.assertTrue(self.safety.get_controls_allowed())
    self.safety.set_controls_allowed(False)
    self.run_ticks(10, lever_at=range(self.tick + 1, self.tick + 11))
    self.assertFalse(self.safety.get_controls_allowed())

  def test_pull_while_allowed_keeps_controls(self):
    self.pull()
    self.pull()
    self.assertTrue(self.safety.get_controls_allowed())

  def test_drop_alone_never_regrants(self):
    self.pull()
    self.safety.set_controls_allowed(False)
    self.run_ticks(100)
    self.assertFalse(self.safety.get_controls_allowed(), 'only a new physical pull re-arms')

  def test_pull_with_brake_or_out_of_drive_still_refused(self):
    self.pull()
    self.safety.set_controls_allowed(False)
    self.run_ticks(1, lever_at=(self.tick + 1,), brake=2)
    self.assertFalse(self.safety.get_controls_allowed())
    self.run_ticks(9, brake=2)
    self.assertFalse(self.safety.get_controls_allowed())
    self.run_ticks(10, lever_at=(self.tick + 1,), gear=3)
    self.assertFalse(self.safety.get_controls_allowed())


if __name__ == '__main__':
  unittest.main()
