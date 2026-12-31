"""Observable lane-change state sequences under optional saved preferences."""

from types import SimpleNamespace
import unittest

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.selfdrive.controls.lib.desire_helper import DesireHelper
from openpilot.starpilot.lateral.lane_change_preferences import LaneChangePolicy


def car(**changes):
  values = {"vEgo": 30 * CV.MPH_TO_MS, "leftBlinker": False, "rightBlinker": False,
            "steeringPressed": False, "steeringTorque": 0.0, "leftBlindspot": False, "rightBlindspot": False}
  values.update(changes)
  return SimpleNamespace(**values)


def observed(helper, state, active=True, probability=1.0):
  helper.update(state, active, probability)
  return helper.lane_change_state, helper.lane_change_direction, helper.desire


class DesireHelperPreferencesTests(unittest.TestCase):
  def test_held_steering_at_engagement_requires_release_and_new_press(self):
    for left in (True, False):
      helper = DesireHelper()
      held = car(leftBlinker=left, rightBlinker=not left, steeringPressed=True, steeringTorque=1 if left else -1)
      observed(helper, held, active=False)
      for _ in range(3):
        self.assertEqual(observed(helper, held)[0], log.LaneChangeState.preLaneChange)
      self.assertEqual(observed(helper, car(leftBlinker=left, rightBlinker=not left))[0], log.LaneChangeState.preLaneChange)
      self.assertEqual(observed(helper, held)[0], log.LaneChangeState.laneChangeStarting)

  def test_auto_delay_geometry_and_manual_fallback(self):
    policy = LaneChangePolicy(True, 0.0, False, True, 0.10, 3.0)
    helper = DesireHelper(policy)
    left = car(leftBlinker=True)
    helper.update(left, True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual((helper.lane_change_state, helper.desire), (log.LaneChangeState.preLaneChange, log.Desire.none))
    helper.update(left, True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.preLaneChange)
    for _ in range(3):
      helper.update(left, True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual((helper.lane_change_state, helper.desire),
                     (log.LaneChangeState.laneChangeStarting, log.Desire.laneChangeLeft))

    blocked = DesireHelper(policy)
    blocked.update(left, True, 1.0, auto_evidence=False, engaged=True)
    for _ in range(10):
      blocked.update(left, True, 1.0, auto_evidence=False, engaged=True)
    self.assertEqual(blocked.lane_change_state, log.LaneChangeState.preLaneChange)
    blocked.update(car(leftBlinker=True, steeringPressed=True, steeringTorque=1), True, 1.0,
                   auto_evidence=False, engaged=True)
    self.assertEqual(blocked.lane_change_state, log.LaneChangeState.laneChangeStarting)

    delayed = DesireHelper(policy)
    delayed.update(left, True, 1.0, auto_evidence=True, engaged=True)
    delayed.update(left, True, 1.0, auto_evidence=True, engaged=True)
    delayed.update(left, True, 1.0, auto_evidence=False, engaged=True)
    delayed.update(left, True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(delayed.lane_change_state, log.LaneChangeState.preLaneChange)
    delayed.update(left, True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(delayed.lane_change_state, log.LaneChangeState.laneChangeStarting)

    disengaged = DesireHelper(policy)
    disengaged.update(left, True, 1.0, auto_evidence=True, engaged=True)
    disengaged.update(left, True, 1.0, auto_evidence=True, engaged=False)
    self.assertEqual(disengaged.lane_change_state, log.LaneChangeState.preLaneChange)
    disengaged.update(left, True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(disengaged.lane_change_state, log.LaneChangeState.preLaneChange)
    disengaged.update(car(leftBlinker=True, steeringPressed=True, steeringTorque=1), True, 1.0,
                       auto_evidence=False, engaged=False)
    self.assertEqual(disengaged.lane_change_state, log.LaneChangeState.laneChangeStarting)

  def test_auto_width_dip_pauses_once_and_requires_a_qualified_frame(self):
    policy = LaneChangePolicy(True, 0.0, False, True, 1.0, 2.7432)
    left = car(vEgo=53 * CV.MPH_TO_MS, leftBlinker=True)
    for interruption in ("width", "repeated_width", "invalid", "blindspot"):
      with self.subTest(interruption=interruption):
        helper = DesireHelper(policy)
        for _ in range(20):
          helper.update(left, True, 1.0, auto_evidence=True, engaged=True)
        self.assertAlmostEqual(helper.pre_lane_change_timer, 0.95)
        blocked = car(vEgo=left.vEgo, leftBlinker=True, leftBlindspot=interruption == "blindspot")
        width_dip = interruption != "invalid"
        helper.update(blocked, True, 1.0, width_dip=width_dip, engaged=True)
        self.assertEqual(helper.lane_change_state, log.LaneChangeState.preLaneChange)
        if interruption == "repeated_width":
          helper.update(left, True, 1.0, width_dip=True, engaged=True)
        if interruption == "width":
          self.assertAlmostEqual(helper.pre_lane_change_timer, 0.95)
          self.assertEqual(helper.auto_status, "waitingForDelay")
        else:
          self.assertEqual(helper.pre_lane_change_timer, 0)
        helper.update(left, True, 1.0, auto_evidence=True, engaged=True)
        self.assertEqual(helper.lane_change_state, log.LaneChangeState.laneChangeStarting if interruption == "width"
                         else log.LaneChangeState.preLaneChange)

  def test_auto_status_is_set_with_the_signal_and_holds_through_short_gaps(self):
    policy = LaneChangePolicy(True, 0.0, False, True, 1.0, 3.0)
    left = car(leftBlinker=True)
    helper = DesireHelper(policy)
    helper.update(left, True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.auto_status, "waitingForDelay")
    for _ in range(10):
      helper.update(left, True, 1.0, auto_evidence=False, engaged=True)
      self.assertEqual(helper.auto_status, "waitingForDelay")
    self.assertEqual(helper.pre_lane_change_timer, 0)
    helper.update(left, True, 1.0, auto_evidence=False, engaged=True)
    self.assertEqual(helper.auto_status, "laneUnavailable")
    helper.update(left, True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.auto_status, "waitingForDelay")
    helper.update(car(leftBlinker=True, leftBlindspot=True), True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.auto_status, "blindspotBlocked")

    for evidence, engaged, blindspot, expected in ((False, True, False, "laneUnavailable"), (True, False, False, "manualRequired"),
                                                   (True, True, True, "blindspotBlocked")):
      helper = DesireHelper(policy)
      helper.update(car(leftBlinker=True, leftBlindspot=blindspot), True, 1.0, auto_evidence=evidence, engaged=engaged)
      self.assertEqual((helper.lane_change_state, helper.auto_status), (log.LaneChangeState.preLaneChange, expected))
    manual = DesireHelper(LaneChangePolicy(True, 0.0, False, False, 1.0, 3.0))
    manual.update(left, True, 1.0, auto_evidence=True, engaged=True)
    manual.update(left, True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(manual.auto_status, "manualRequired")

  def test_request_the_model_never_took_can_be_steered_once_more(self):
    policy = LaneChangePolicy(True, 0.0, True, True, 0.0, 3.0)
    right = car(rightBlinker=True)
    nudge = car(rightBlinker=True, steeringPressed=True, steeringTorque=-1)
    starting, waiting = log.LaneChangeState.laneChangeStarting, log.LaneChangeState.preLaneChange

    def refused(helper, state):
      for _ in range(11):
        helper.update(state, True, 0.0, auto_evidence=True, engaged=True)

    helper = DesireHelper(policy)
    helper.update(right, True, 0.0, auto_evidence=True, engaged=True)
    helper.update(right, True, 0.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, starting)
    refused(helper, right)
    self.assertEqual((helper.lane_change_state, helper.desire), (waiting, log.Desire.none))
    for _ in range(20):
      helper.update(right, True, 0.0, auto_evidence=True, engaged=True)
    self.assertEqual((helper.lane_change_state, helper.auto_status), (waiting, "laneUnavailable"))
    helper.update(nudge, True, 0.0, auto_evidence=True, engaged=True)
    self.assertEqual((helper.lane_change_state, helper.desire), (starting, log.Desire.laneChangeRight))
    refused(helper, right)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.off)
    helper.update(nudge, True, 0.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.off)
    helper.update(car(), True, 0.0, auto_evidence=True, engaged=True)
    helper.update(right, True, 0.0, auto_evidence=True, engaged=True)
    helper.update(right, True, 0.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, starting)

    taken = DesireHelper(policy)
    taken.update(right, True, 0.0, auto_evidence=True, engaged=True)
    taken.update(right, True, 0.0, auto_evidence=True, engaged=True)
    for _ in range(11):
      taken.update(right, True, 1.0, auto_evidence=True, engaged=True)
    taken.update(right, True, 0.0, auto_evidence=True, engaged=True)
    self.assertEqual(taken.lane_change_state, log.LaneChangeState.off)

  def test_auto_attempt_that_stayed_inside_lane_allows_only_a_manual_retry(self):
    for left in (False, True):
      for interruption in ('none', 'crossed', 'uncertain', 'missing', 'dropped', 'driver'):
        with self.subTest(left=left, interruption=interruption):
          helper = DesireHelper(LaneChangePolicy(True, 0., True, True, 0., 3.))
          cs = car(leftBlinker=left, rightBlinker=not left)
          idx = 1 if left else 2
          for frame in range(30):
            model = SimpleNamespace(frameId=frame, laneLineProbs=[.95] * 4,
                                    laneLines=[SimpleNamespace(y=[y]) for y in (-4., -1.3, 1.3, 4.)])
            if frame == 7:
              if interruption == 'crossed':
                model.laneLines[idx].y[0] = .1
              elif interruption == 'uncertain':
                model.laneLineProbs[idx] = .4
              elif interruption == 'missing':
                model = None
              elif interruption == 'dropped':
                model.frameId += 1
              elif interruption == 'driver':
                cs.steeringPressed = True
            helper.update(cs, True, float(2 <= frame < 20), model=model, auto_evidence=True, engaged=True)
            if frame == 15:
              self.assertEqual(helper.lane_change_state, log.LaneChangeState.laneChangeStarting)
          if interruption != 'none':
            self.assertEqual(helper.lane_change_state, log.LaneChangeState.off)
            continue
          self.assertEqual(helper.lane_change_state, log.LaneChangeState.preLaneChange)
          self.assertEqual(helper.desire, log.Desire.none)
          cs.steeringPressed, cs.steeringTorque = True, 1 if left else -1
          cs.leftBlindspot, cs.rightBlindspot = left, not left
          helper.update(cs, True, 0., auto_evidence=True, engaged=True)
          self.assertEqual(helper.auto_status, "blindspotBlocked")
          cs.leftBlindspot = cs.rightBlindspot = False
          helper.update(cs, True, 0., auto_evidence=True, engaged=True)
          self.assertEqual(helper.desire, log.Desire.laneChangeLeft if left else log.Desire.laneChangeRight)

  def test_auto_never_uses_blindspot_or_unengaged_and_hazards_disarm(self):
    policy = LaneChangePolicy(True, 0.0, True, True, 0.0, 3.0)
    helper = DesireHelper(policy)
    left = car(leftBlinker=True)
    helper.update(left, True, 1.0, auto_evidence=True, engaged=False)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.preLaneChange)
    helper.update(car(), True, 1.0, auto_evidence=True, engaged=True)
    helper.update(left, True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.preLaneChange)
    helper.update(car(leftBlinker=True, leftBlindspot=True), True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.preLaneChange)
    helper.update(car(leftBlinker=True, rightBlinker=True), True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.off)
    helper.update(car(rightBlinker=True), True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.preLaneChange)
    self.assertEqual(helper.auto_status, "laneUnavailable")
    helper.update(car(), True, 1.0, auto_evidence=True, engaged=True)
    helper.update(car(rightBlinker=True), True, 1.0, auto_evidence=True, engaged=True)
    helper.update(car(rightBlinker=True), True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual((helper.lane_change_state, helper.lane_change_direction, helper.desire),
                     (log.LaneChangeState.laneChangeStarting, log.LaneChangeDirection.right, log.Desire.laneChangeRight))
    helper.update(car(rightBlinker=True), True, 1.0, auto_evidence=True, engaged=True)
    for _ in range(30):
      helper.update(car(rightBlinker=True), True, 0.0, auto_evidence=True, engaged=True)
    self.assertEqual((helper.lane_change_state, helper.lane_change_direction, helper.desire),
                     (log.LaneChangeState.off, log.LaneChangeDirection.none, log.Desire.none))
    helper.update(car(leftBlinker=True), True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.off)

    manual = DesireHelper(LaneChangePolicy(True, 0.0, False, True, 0.0, 3.0))
    manual.update(car(leftBlinker=True), True, 1.0, auto_evidence=True, engaged=True)
    manual.update(car(leftBlinker=True, rightBlinker=True), True, 1.0, auto_evidence=True, engaged=True)
    manual.update(car(rightBlinker=True), True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(manual.lane_change_state, log.LaneChangeState.preLaneChange)
    manual.update(car(rightBlinker=True, steeringPressed=True, steeringTorque=-1), True, 1.0,
                  auto_evidence=False, engaged=True)
    self.assertEqual(manual.lane_change_state, log.LaneChangeState.laneChangeStarting)

  def test_absent_policy_keeps_stock_nudge_and_blindspot(self):
    helper = DesireHelper()
    self.assertEqual(observed(helper, car(leftBlinker=True)),
                     (log.LaneChangeState.preLaneChange, log.LaneChangeDirection.left, log.Desire.none))
    self.assertEqual(observed(helper, car(leftBlinker=True, steeringPressed=True, steeringTorque=1, leftBlindspot=True))[0],
                     log.LaneChangeState.preLaneChange)
    self.assertEqual(observed(helper, car(leftBlinker=True, steeringPressed=True, steeringTorque=1))[0],
                     log.LaneChangeState.laneChangeStarting)

  def test_disabled_and_speed_boundary(self):
    disabled = DesireHelper(LaneChangePolicy(False, 0.0, False))
    self.assertEqual(observed(disabled, car(leftBlinker=True, steeringPressed=True, steeringTorque=1)),
                     (log.LaneChangeState.off, log.LaneChangeDirection.none, log.Desire.none))
    minimum = 45 * CV.MPH_TO_MS
    helper = DesireHelper(LaneChangePolicy(True, minimum, False))
    self.assertEqual(observed(helper, car(leftBlinker=True, vEgo=minimum - 0.01))[0], log.LaneChangeState.off)
    observed(helper, car())
    self.assertEqual(observed(helper, car(leftBlinker=True, vEgo=minimum))[0], log.LaneChangeState.preLaneChange)

  def test_once_requires_both_blinkers_off_after_completion_and_interruption(self):
    helper = DesireHelper(LaneChangePolicy(True, 0.0, True))
    left = car(leftBlinker=True)
    nudged = car(leftBlinker=True, steeringPressed=True, steeringTorque=1)
    self.assertEqual(observed(helper, left)[0], log.LaneChangeState.preLaneChange)
    self.assertEqual(observed(helper, nudged),
                     (log.LaneChangeState.laneChangeStarting, log.LaneChangeDirection.left, log.Desire.laneChangeLeft))
    observed(helper, left)
    for _ in range(30):
      last = observed(helper, left, probability=0.0)
    self.assertEqual(last, (log.LaneChangeState.off, log.LaneChangeDirection.none, log.Desire.none))
    self.assertEqual(observed(helper, car(leftBlinker=True, rightBlinker=True))[0], log.LaneChangeState.off)
    self.assertEqual(observed(helper, car(rightBlinker=True, steeringPressed=True, steeringTorque=-1))[0], log.LaneChangeState.off)
    self.assertEqual(observed(helper, car(rightBlinker=True), active=False)[0], log.LaneChangeState.off)
    self.assertEqual(observed(helper, car(rightBlinker=True))[0], log.LaneChangeState.off)
    observed(helper, car())
    self.assertEqual(observed(helper, car(rightBlinker=True))[0], log.LaneChangeState.preLaneChange)

  def test_once_survives_timeout(self):
    helper = DesireHelper(LaneChangePolicy(True, 0.0, True))
    observed(helper, car(leftBlinker=True))
    observed(helper, car(leftBlinker=True, steeringPressed=True, steeringTorque=1))
    helper.lane_change_timer = 11.0
    self.assertEqual(observed(helper, car(leftBlinker=True))[0], log.LaneChangeState.off)
    self.assertEqual(observed(helper, car(rightBlinker=True))[0], log.LaneChangeState.off)
    observed(helper, car())
    self.assertEqual(observed(helper, car(rightBlinker=True))[0], log.LaneChangeState.preLaneChange)


if __name__ == "__main__":
  unittest.main()
