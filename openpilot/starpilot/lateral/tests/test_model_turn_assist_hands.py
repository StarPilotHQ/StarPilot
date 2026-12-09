import unittest
from types import SimpleNamespace as N

from openpilot.starpilot.lateral.model_turn_assist import ModelTurnAssist


def cs(direction, torque, pressed=True):
  return N(leftBlinker=direction < 0, rightBlinker=direction > 0, steeringPressed=pressed, steeringTorque=torque)


class TestHelpingHands(unittest.TestCase):
  def test_default_never_admits_pressed_driver(self):
    a = ModelTurnAssist()
    self.assertFalse(a.hands_help(cs(1, -200.0)))
    self.assertFalse(a.hands_help(cs(-1, 200.0)))

  def test_torque_toward_signaled_turn_helps(self):
    a = ModelTurnAssist(helping_hands=True)
    self.assertTrue(a.hands_help(cs(1, -200.0)))
    self.assertTrue(a.hands_help(cs(-1, 200.0)))

  def test_opposing_torque_or_no_signal_does_not_help(self):
    a = ModelTurnAssist(helping_hands=True)
    self.assertFalse(a.hands_help(cs(1, 200.0)))
    self.assertFalse(a.hands_help(cs(-1, -200.0)))
    self.assertFalse(a.hands_help(cs(0, -200.0)))
    self.assertFalse(a.hands_help(cs(1, -200.0, pressed=False)))
