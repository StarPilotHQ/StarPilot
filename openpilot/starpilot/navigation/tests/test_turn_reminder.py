import unittest

from openpilot.cereal import log
from openpilot.starpilot.navigation.turn_reminder import TurnReminder

L, R, NONE = log.Desire.turnLeft, log.Desire.turnRight, log.Desire.none


def run(r, frames, desire=L, direction=-1, v=5.0, angle=0.0):
  out = []
  for prob in frames:
    out.append(r.update(desire, direction, prob, v, angle))
  return out


class TestTurnReminder(unittest.TestCase):
  def test_dropped_turn_is_pulsed_once(self):
    r = TurnReminder(14.2, 2.64)
    out = run(r, [0.9, 0.9, 0.1, 0.1, 0.1, 0.1])
    self.assertEqual(out, [L, L, NONE, L, L, L])

  def test_right_turn(self):
    r = TurnReminder(14.2, 2.64)
    out = run(r, [0.9, 0.1, 0.1], desire=R, direction=1)
    self.assertEqual(out, [R, NONE, R])

  def test_never_without_model_ack(self):
    r = TurnReminder(14.2, 2.64)
    self.assertEqual(run(r, [0.1] * 10), [L] * 10)

  def test_completed_turn_is_left_alone(self):
    r = TurnReminder(14.2, 2.64)
    run(r, [0.9] * 200, angle=200.0)
    self.assertGreater(r.turned, 30.0)
    self.assertEqual(run(r, [0.1, 0.1], angle=0.0), [L, L])

  def test_speed_limits(self):
    for v in (0.0, 9.5):
      r = TurnReminder(14.2, 2.64)
      self.assertEqual(run(r, [0.9, 0.1, 0.1], v=v), [L, L, L])

  def test_lane_change_desire_is_untouched(self):
    r = TurnReminder(14.2, 2.64)
    out = run(r, [0.9, 0.1, 0.1], desire=log.Desire.laneChangeLeft)
    self.assertEqual(out, [log.Desire.laneChangeLeft] * 3)

  def test_new_signal_rearms(self):
    r = TurnReminder(14.2, 2.64)
    run(r, [0.9, 0.1, 0.1])
    r.update(NONE, 0, 0.0, 5.0, 0.0)
    self.assertEqual(run(r, [0.9, 0.1, 0.1]), [L, NONE, L])

  def test_bad_inputs(self):
    r = TurnReminder(14.2, 2.64)
    self.assertEqual(run(r, [0.9, float('nan'), 0.1], v=5.0), [L, L, NONE])
    r = TurnReminder(0.0, 0.0)
    self.assertEqual(run(r, [0.9, 0.1]), [L, NONE])
