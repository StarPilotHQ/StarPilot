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
    self.assertEqual(helper.auto_status, "manualRequired")
    helper.update(car(), True, 1.0, auto_evidence=True, engaged=True)
    helper.update(car(rightBlinker=True), True, 1.0, auto_evidence=True, engaged=True)
    helper.update(car(rightBlinker=True), True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual((helper.lane_change_state, helper.lane_change_direction, helper.desire),
                     (log.LaneChangeState.laneChangeStarting, log.LaneChangeDirection.right, log.Desire.laneChangeRight))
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

  def test_issue21a_transient_evidence_flicker_does_not_wipe_auto_delay_while_blindspot_resets(self):
    """Issue #21a regression: a single-frame width-dip flicker during a 1.0 s delay pauses
    instead of resetting to 0.0 (preserving 3-blink comfort taps), while unavailable/blindspot hard-resets."""
    policy = LaneChangePolicy(True, 0.0, False, True, 1.0, 2.7432)
    helper = DesireHelper(policy)
    left = car(leftBlinker=True)
    helper.update(left, True, 1.0, auto_evidence=True, engaged=True)  # off -> preLaneChange
    for _ in range(14):  # 0.70 s accumulated
      helper.update(left, True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.preLaneChange)
    self.assertAlmostEqual(helper.pre_lane_change_timer, 0.70, places=5)
    # 1-frame transient width-dip flicker pauses at 0.70 s instead of wiping to 0.0
    helper.update(left, True, 1.0, auto_evidence=False, width_dip=True, engaged=True)
    self.assertAlmostEqual(helper.pre_lane_change_timer, 0.70, places=5)
    for _ in range(5):  # 0.95 s
      helper.update(left, True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.preLaneChange)
    # Next True tick hits 1.00 s and triggers cleanly!
    helper.update(left, True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.laneChangeStarting)

    # Blindspot still immediately hard-resets timer to 0.0
    bs_helper = DesireHelper(policy)
    bs_helper.update(left, True, 1.0, auto_evidence=True, engaged=True)
    for _ in range(10):
      bs_helper.update(left, True, 1.0, auto_evidence=True, engaged=True)
    self.assertAlmostEqual(bs_helper.pre_lane_change_timer, 0.50, places=5)
    bs_helper.update(car(leftBlinker=True, leftBlindspot=True), True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(bs_helper.pre_lane_change_timer, 0.0)
    self.assertEqual(bs_helper.lane_change_state, log.LaneChangeState.preLaneChange)

  def test_once_requires_both_blinkers_off_after_completion_and_interruption(self):
    helper = DesireHelper(LaneChangePolicy(True, 0.0, True))
    left = car(leftBlinker=True)
    nudged = car(leftBlinker=True, steeringPressed=True, steeringTorque=1)
    self.assertEqual(observed(helper, left)[0], log.LaneChangeState.preLaneChange)
    self.assertEqual(observed(helper, nudged),
                     (log.LaneChangeState.laneChangeStarting, log.LaneChangeDirection.left, log.Desire.laneChangeLeft))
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

  def test_issue34_sharp_left_turn_aborts_and_disarms_lane_change_and_opposing_torque_cancels(self):
    """Issue #34 regression: making a 90-deg left turn with left blinker and autoLaneChange (5 mph min)
    must never leave Desire.laneChangeLeft latched or trigger a post-turn lane change into the curb."""
    policy = LaneChangePolicy(True, 5 * CV.MPH_TO_MS, True, True, 0.10, 2.7432, turn_signal_guidance=False)
    helper = DesireHelper(policy)
    # 1. Approaching left turn at 15 mph with left blinker on -> preLaneChange, then driver nudges & turns wheel
    helper.update(car(vEgo=15 * CV.MPH_TO_MS, leftBlinker=True, steeringAngleDeg=5.0), True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.preLaneChange)
    # Driver cranks wheel left into a 90-deg intersection turn (torque > 0, angle reaches +85 deg)
    helper.update(car(vEgo=12 * CV.MPH_TO_MS, leftBlinker=True, steeringPressed=True, steeringTorque=2.0, steeringAngleDeg=20.0),
                  True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.laneChangeStarting)
    helper.update(car(vEgo=10 * CV.MPH_TO_MS, leftBlinker=True, steeringPressed=True, steeringTorque=2.5, steeringAngleDeg=85.0),
                  True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual((helper.lane_change_state, helper.desire), (log.LaneChangeState.off, log.Desire.none))
    # Even if left blinker lingers briefly while straightening out onto the new road at 25 mph,
    # auto lane change must remain disarmed until blinkers turn off!
    for _ in range(10):
      helper.update(car(vEgo=25 * CV.MPH_TO_MS, leftBlinker=True, steeringAngleDeg=8.0), True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual((helper.lane_change_state, helper.desire), (log.LaneChangeState.off, log.Desire.none))
    # Clearing blinker re-arms normal future lane changes
    helper.update(car(vEgo=30 * CV.MPH_TO_MS, leftBlinker=False, steeringAngleDeg=0.0), True, 0.0, auto_evidence=True, engaged=True)
    helper.update(car(vEgo=30 * CV.MPH_TO_MS, leftBlinker=True, steeringAngleDeg=0.0), True, 0.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper.lane_change_state, log.LaneChangeState.preLaneChange)

    # 2. Default turn_signal_guidance=True (20 mph floor): left turn from 10 mph with left blinker on
    #    disarms auto-LC even below 20 mph so accelerating past 20 mph with lingering blinker never pulls left!
    helper_tsg = DesireHelper(LaneChangePolicy(True, 5 * CV.MPH_TO_MS, True, True, 0.10, 2.7432, turn_signal_guidance=True))
    helper_tsg.update(car(vEgo=10 * CV.MPH_TO_MS, leftBlinker=True, steeringPressed=True, steeringTorque=2.5, steeringAngleDeg=110.0),
                      True, 1.0, auto_evidence=True, engaged=True)
    for _ in range(10):
      helper_tsg.update(car(vEgo=25 * CV.MPH_TO_MS, leftBlinker=True, steeringAngleDeg=5.0), True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual((helper_tsg.lane_change_state, helper_tsg.desire), (log.LaneChangeState.off, log.Desire.none))

    # 3. Opposing driver torque during an active laneChangeStarting immediately cancels to off / Desire.none
    helper2 = DesireHelper(policy)
    helper2.update(car(leftBlinker=True, steeringAngleDeg=0.0), True, 1.0, auto_evidence=True, engaged=True)
    helper2.update(car(leftBlinker=True, steeringPressed=True, steeringTorque=1.0, steeringAngleDeg=10.0), True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual(helper2.lane_change_state, log.LaneChangeState.laneChangeStarting)
    helper2.update(car(leftBlinker=False, steeringPressed=True, steeringTorque=-1.5, steeringAngleDeg=12.0), True, 1.0, auto_evidence=True, engaged=True)
    self.assertEqual((helper2.lane_change_state, helper2.desire), (log.LaneChangeState.off, log.Desire.none))


if __name__ == "__main__":
  unittest.main()
