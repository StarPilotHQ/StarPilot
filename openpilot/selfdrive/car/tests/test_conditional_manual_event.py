"""Card wheel fixtures and Traffic Mode source freshness."""

import tempfile
import time
import unittest
import json
from types import SimpleNamespace as NS

from opendbc.car.structs import car
from opendbc.car.hyundai.ioniq6_media import MediaObservation, MediaSample
from opendbc.car.hyundai.values import CAR as HYUNDAI_CAR, HyundaiFlags
from openpilot.common.params import Params
from openpilot.selfdrive.car.card import conditional_traffic_candidate
from openpilot.starpilot.conditional_mode.manual import Button, ButtonTracker, Gesture, Press
from openpilot.starpilot.conditional_mode.policy import ModeChoice
from openpilot.starpilot.conditional_mode.preferences import SavedPreferences, encode_preferences
from openpilot.starpilot.conditional_mode.runtime_settings import ConditionalSettingsOwner


ButtonType = car.CarState.ButtonEvent.Type


def state(*events):
  return car.CarState(canValid=True, buttonEvents=[car.CarState.ButtonEvent(type=button, pressed=pressed)
                                                  for button, pressed in events])


class Publisher:
  def __init__(self):
    self.events = []

  def send(self, service, event):
    self.events.append((service, event.to_bytes()))


class FakeSM:
  def __init__(self, now, drive_id):
    self.logMonoTime = {'carControl': now, 'deviceState': now}
    self.valid = {'carControl': True, 'deviceState': True}
    self.alive = {'carControl': True, 'deviceState': True}
    self.data = {'carControl': NS(enabled=True, longActive=True),
                 'deviceState': NS(started=True, startedMonoTime=drive_id)}
    self.frame = 1

  def __getitem__(self, key):
    return self.data[key]

  def all_checks(self, _services):
    return True


class CardManualEventTests(unittest.TestCase):
  def setUp(self):
    self.directory = tempfile.TemporaryDirectory()
    self.addCleanup(self.directory.cleanup)
    self.params = Params(self.directory.name)
    self.params.put('ConditionalModeConfig', json.loads(encode_preferences(SavedPreferences(mode=ModeChoice.CEM))), block=True)
    self.owner = ConditionalSettingsOwner(self.params)
    self.tracker = ButtonTracker()
    self.cp = car.CarParams(openpilotLongitudinalControl=True, pcmCruise=False)
    self.cp.init('safetyConfigs', 1)  # One Panda maps the physical buses to 0–3.
    self.now = time.monotonic_ns()
    self.drive_id = self.now - 1_000_000_000
    self.sm = FakeSM(self.now, self.drive_id)
    self.tracker.observe(state())

  @staticmethod
  def media(*samples):
    return MediaObservation(tuple(MediaSample(mode, custom, stamp) for mode, custom, stamp in samples),
                            samples[-1][2], 0, True)

  def test_traffic_media_uses_only_new_packet_durations_across_empty_card_polls(self):
    self.cp.carFingerprint = HYUNDAI_CAR.HYUNDAI_IONIQ_6
    self.cp.safetyConfigs = [{'safetyModel': 'hyundaiCanfd'}]
    self.cp.flags = int(HyundaiFlags.CANFD_LKA_STEER_MSG)
    self.params.put('ModeButtonControl', 6, block=True)
    self.params.put('LongModeButtonControl', 6, block=True)
    self.params.put('VeryLongModeButtonControl', 6, block=True)
    tracker = ButtonTracker()

    def pulse(*samples):
      observation = self.media(*samples) if samples else MediaObservation((), 1_300_000_000, 0, True)
      return conditional_traffic_candidate(state(), tracker, self.params, self.owner, self.cp,
                                           self.sm, now_ns=self.now, media=observation)

    self.assertFalse(pulse((False, False, 1_000_000_000))[0])
    for _ in range(15):
      self.assertIsNone(pulse())
    self.assertFalse(pulse((True, False, 1_200_000_000))[0])
    for _ in range(15):
      self.assertIsNone(pulse())
    short = pulse((False, False, 1_400_000_000))
    self.assertTrue(short[0])
    self.assertEqual(short[1], Gesture(Button.MODE, Press.SHORT))
    pulse((True, False, 1_600_000_000))
    for _ in range(50):
      self.assertIsNone(pulse())
    self.assertFalse(pulse((True, False, 1_800_000_000))[0])
    self.assertFalse(pulse((True, False, 2_000_000_000))[0])
    self.assertEqual((tracker.media_press_ns, tracker.media_long_emitted), (1_600_000_000, False))
    long = pulse((True, False, 2_200_000_000))
    self.assertTrue(long[0], long)
    self.assertEqual(long[1], Gesture(Button.MODE, Press.LONG))
    self.assertFalse(pulse((False, False, 2_400_000_000))[0])
    pulse((True, False, 2_600_000_000))
    for stamp in range(2_800_000_000, 5_200_000_000, 200_000_000):
      pulse((True, False, stamp))
    very_long = pulse((True, False, 5_200_000_000))
    self.assertTrue(very_long[0])
    self.assertEqual(very_long[1], Gesture(Button.MODE, Press.VERY_LONG))

if __name__ == '__main__':
  unittest.main()
