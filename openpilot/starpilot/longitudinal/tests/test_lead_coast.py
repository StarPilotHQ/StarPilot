"""Tests for factory-matched Aggressive following and mild lead-slowdown coasting."""
from __future__ import annotations

from collections import defaultdict
from types import SimpleNamespace
import unittest

from openpilot.cereal import log
from openpilot.starpilot.longitudinal.lead_coast import (
  AGGRESSIVE_STOPPED_TRIM_RADAR_M,
  AGGRESSIVE_STOPPED_TRIM_VISION_M,
  AGGRESSIVE_T_FOLLOW_HIGH_RADAR,
  AGGRESSIVE_T_FOLLOW_HIGH_VISION,
  AGGRESSIVE_T_FOLLOW_LOW_RADAR,
  AGGRESSIVE_T_FOLLOW_LOW_VISION,
  CloseStoppedLeadGuard,
  FACTORY_FOLLOW_DEFAULTS,
  RELAXED_T_FOLLOW_HIGH_RADAR,
  RELAXED_T_FOLLOW_HIGH_VISION,
  RELAXED_T_FOLLOW_LOW_RADAR,
  RELAXED_T_FOLLOW_LOW_VISION,
  STANDARD_STOPPED_TRIM_RADAR_M,
  STANDARD_STOPPED_TRIM_VISION_M,
  STANDARD_T_FOLLOW_HIGH_RADAR,
  STANDARD_T_FOLLOW_HIGH_VISION,
  STANDARD_T_FOLLOW_LOW_RADAR,
  STANDARD_T_FOLLOW_LOW_VISION,
  aggressive_follow_seconds,
  aggressive_stopped_gap_trim_m,
  feather_mild_lead_decel,
  mild_lead_slowdown_context,
  moving_stopped_gap_trim_scale,
  personality_follow_seconds,
  personality_stopped_gap_trim_m,
  smooth_decel_jerk_override,
)
from openpilot.starpilot.longitudinal.profile_document import FOLLOWING_PRESET_CURVES

Personality = log.LongitudinalPersonality
Source = log.LongitudinalPlan.LongitudinalPlanSource


def _lead(present=True, d_rel=30.0, v_lead=24.0, a_lead=-0.35):
  return SimpleNamespace(present=present, dRel=d_rel, vLead=v_lead, aLeadK=a_lead)


def _radar(lead_one=None, lead_two=None):
  return SimpleNamespace(
    leadOne=lead_one if lead_one is not None else _lead(present=False),
    leadTwo=lead_two if lead_two is not None else _lead(present=False),
  )


class TestAggressiveFactoryFollowAndLeadCoast(unittest.TestCase):
  def test_aggressive_speed_shaped_headway_radar_vs_vision(self):
    # Bar 1 (Aggressive) radar: 0.80 s low speed -> 0.85 s highway
    self.assertAlmostEqual(aggressive_follow_seconds(0.0, radar_unavailable=False), AGGRESSIVE_T_FOLLOW_LOW_RADAR)
    self.assertAlmostEqual(aggressive_follow_seconds(10.0, radar_unavailable=False), AGGRESSIVE_T_FOLLOW_LOW_RADAR)
    self.assertAlmostEqual(aggressive_follow_seconds(17.5, radar_unavailable=False), 0.825)
    self.assertAlmostEqual(aggressive_follow_seconds(25.0, radar_unavailable=False), AGGRESSIVE_T_FOLLOW_HIGH_RADAR)
    self.assertAlmostEqual(aggressive_follow_seconds(35.0, radar_unavailable=False), AGGRESSIVE_T_FOLLOW_HIGH_RADAR)

    # Bar 2 (Standard / Normal) radar: 1.10 s -> 1.15 s; Bar 3 (Relaxed) radar: 1.40 s -> 1.45 s
    self.assertAlmostEqual(personality_follow_seconds(Personality.standard, 10.0, radar_unavailable=False), STANDARD_T_FOLLOW_LOW_RADAR)
    self.assertAlmostEqual(personality_follow_seconds(Personality.standard, 25.0, radar_unavailable=False), STANDARD_T_FOLLOW_HIGH_RADAR)
    self.assertAlmostEqual(personality_follow_seconds(Personality.relaxed, 10.0, radar_unavailable=False), RELAXED_T_FOLLOW_LOW_RADAR)
    self.assertAlmostEqual(personality_follow_seconds(Personality.relaxed, 25.0, radar_unavailable=False), RELAXED_T_FOLLOW_HIGH_RADAR)

    # Vision-only cars (e.g. 22 Bolt EUV): +0.10 s extra safety margin on all 3 bars
    self.assertAlmostEqual(personality_follow_seconds(Personality.aggressive, 10.0, radar_unavailable=True), AGGRESSIVE_T_FOLLOW_LOW_VISION)
    self.assertAlmostEqual(personality_follow_seconds(Personality.aggressive, 31.0, radar_unavailable=True), AGGRESSIVE_T_FOLLOW_HIGH_VISION)
    self.assertAlmostEqual(personality_follow_seconds(Personality.standard, 10.0, radar_unavailable=True), STANDARD_T_FOLLOW_LOW_VISION)
    self.assertAlmostEqual(personality_follow_seconds(Personality.standard, 31.0, radar_unavailable=True), STANDARD_T_FOLLOW_HIGH_VISION)
    self.assertAlmostEqual(personality_follow_seconds(Personality.relaxed, 10.0, radar_unavailable=True), RELAXED_T_FOLLOW_LOW_VISION)
    self.assertAlmostEqual(personality_follow_seconds(Personality.relaxed, 31.0, radar_unavailable=True), RELAXED_T_FOLLOW_HIGH_VISION)

    # All 3 named presets & scalar slider defaults match Factory 1-2-3 bars; legacy_* remain preserved
    self.assertEqual(FOLLOWING_PRESET_CURVES["close"], (0.80, 0.85))
    self.assertEqual(FOLLOWING_PRESET_CURVES["medium"], (1.10, 1.15))
    self.assertEqual(FOLLOWING_PRESET_CURVES["far"], (1.40, 1.45))
    self.assertEqual(FOLLOWING_PRESET_CURVES["legacy_close"], (1.25, 1.25))
    self.assertEqual(FOLLOWING_PRESET_CURVES["legacy_medium"], (1.45, 1.45))
    self.assertEqual(FOLLOWING_PRESET_CURVES["legacy_far"], (1.75, 1.75))
    self.assertEqual(FACTORY_FOLLOW_DEFAULTS, {
      "AggressiveFollow": 0.80, "AggressiveFollowHigh": 0.85,
      "StandardFollow": 1.10, "StandardFollowHigh": 1.15,
      "RelaxedFollow": 1.40, "RelaxedFollowHigh": 1.45,
    })

  def test_stopped_gap_trim_respects_personality_vision_and_user_overrides(self):
    # Bar 1 (Aggressive): 1.8 m radar / 1.2 m vision
    self.assertAlmostEqual(
      personality_stopped_gap_trim_m(Personality.aggressive, radar_unavailable=False, follow_seconds=0.80),
      AGGRESSIVE_STOPPED_TRIM_RADAR_M,
    )
    self.assertAlmostEqual(
      aggressive_stopped_gap_trim_m(Personality.aggressive, radar_unavailable=True, follow_seconds=0.90),
      AGGRESSIVE_STOPPED_TRIM_VISION_M,
    )
    # Bar 2 (Standard): 1.0 m radar / 0.6 m vision
    self.assertAlmostEqual(
      personality_stopped_gap_trim_m(Personality.standard, radar_unavailable=False, follow_seconds=1.10),
      STANDARD_STOPPED_TRIM_RADAR_M,
    )
    self.assertAlmostEqual(
      personality_stopped_gap_trim_m(Personality.standard, radar_unavailable=True, follow_seconds=1.20),
      STANDARD_STOPPED_TRIM_VISION_M,
    )
    # Bar 3 (Relaxed): full 6.0 m cushion (0.0 trim)
    self.assertEqual(personality_stopped_gap_trim_m(Personality.relaxed, follow_seconds=1.40), 0.0)
    # Never fights explicit user extra_stopped_gap_m or far custom follows
    self.assertEqual(
      personality_stopped_gap_trim_m(Personality.aggressive, extra_stopped_gap_m=1.0, follow_seconds=0.80), 0.0)
    self.assertEqual(
      personality_stopped_gap_trim_m(Personality.standard, extra_stopped_gap_m=0.5, follow_seconds=1.10), 0.0)
    self.assertEqual(
      personality_stopped_gap_trim_m(Personality.aggressive, follow_seconds=1.40), 0.0)
    self.assertEqual(
      personality_stopped_gap_trim_m(Personality.standard, follow_seconds=1.60), 0.0)

  def test_aggressive_braking_jerk_decoupled_on_mild_slowdown_only(self):
    # Highway 65 mph (29 m/s), lead 30 m ahead gently slowing at -0.35 m/s^2 (28.5 m/s)
    rs = _radar(_lead(d_rel=30.0, v_lead=28.5, a_lead=-0.35))
    a_j, s_j = smooth_decel_jerk_override(Personality.aggressive, rs, 29.0, 0.85)
    self.assertIsNotNone(a_j)
    self.assertGreater(a_j, 0.95)
    self.assertEqual(a_j, s_j)

    # Custom user profile retains full ownership -> None override
    self.assertEqual(smooth_decel_jerk_override(Personality.aggressive, rs, 29.0, 0.85, has_custom_profile=True), (None, None))

    # Hard lead brake (-1.8 m/s^2) -> instant bypass back to native 0.5x Aggressive responsiveness
    rs_hard = _radar(_lead(d_rel=30.0, v_lead=28.0, a_lead=-1.8))
    self.assertEqual(smooth_decel_jerk_override(Personality.aggressive, rs_hard, 29.0, 0.85), (None, None))

  def test_mild_lead_coast_feathers_gentle_dips_and_bypasses_emergencies(self):
    # Lead slows gently from 70 -> 68 mph at 33 m (TTC ~ 37 s, headway 1.05 s)
    rs_mild = _radar(_lead(d_rel=33.0, v_lead=30.4, a_lead=-0.35))
    # Frame 1 from +0.6 gas: immediately lifts throttle to <= 0.0 (never holds positive gas!)
    out1 = feather_mild_lead_decel(
      -0.95, 0.60, radar_state=rs_mild, mpc_source=Source.lead0, v_ego=31.3,
      follow_seconds=0.85, accel_coast=-0.30, dt=0.05,
      active=True, stopping=False, force_stop=False, fcw=False,
    )
    self.assertLessEqual(out1, 0.0)
    self.assertGreater(out1, -0.15)

    # Once at coast shelf (-0.30 m/s^2), brake onset feathers gently (~ -0.32 to -0.36 instead of slamming -0.95)
    out_coast = feather_mild_lead_decel(
      -0.95, -0.30, radar_state=rs_mild, mpc_source=Source.lead0, v_ego=31.3,
      follow_seconds=0.85, accel_coast=-0.30, dt=0.05,
      active=True, stopping=False, force_stop=False, fcw=False,
    )
    self.assertGreater(out_coast, -0.40)
    self.assertLess(out_coast, -0.30)

    # Strict bypass cases (MUST return exact raw target with zero delay):
    # Strong MPC braking (<= -2.0 m/s^2)
    self.assertEqual(feather_mild_lead_decel(
      -2.20, -0.30, radar_state=rs_mild, mpc_source=Source.lead0, v_ego=31.3,
      follow_seconds=0.85, accel_coast=-0.30, dt=0.05,
      active=True, stopping=False, force_stop=False, fcw=False,
    ), -2.20)
    # 2. Short TTC (< 5.5 s)
    rs_ttc = _radar(_lead(d_rel=10.0, v_lead=28.0, a_lead=-0.3))
    self.assertEqual(feather_mild_lead_decel(
      -0.95, -0.30, radar_state=rs_ttc, mpc_source=Source.lead0, v_ego=30.0,
      follow_seconds=0.85, accel_coast=-0.30, dt=0.05,
      active=True, stopping=False, force_stop=False, fcw=False,
    ), -0.95)
    # 3. Closer / harder-braking leadTwo overrides mild leadOne (fail-closed)
    rs_two = _radar(_lead(d_rel=35.0, v_lead=30.4, a_lead=-0.3), _lead(d_rel=18.0, v_lead=27.0, a_lead=-1.6))
    self.assertEqual(mild_lead_slowdown_context(rs_two, 31.3, 0.85), (False, 1.0))
    self.assertEqual(feather_mild_lead_decel(
      -0.95, -0.30, radar_state=rs_two, mpc_source=Source.lead0, v_ego=31.3,
      follow_seconds=0.85, accel_coast=-0.30, dt=0.05,
      active=True, stopping=False, force_stop=False, fcw=False,
    ), -0.95)
    # 4. Non-lead sources (cruise / curve / SLC / e2e) are untouched
    for src in (Source.cruise, Source.e2e):
      self.assertEqual(feather_mild_lead_decel(
        -0.95, -0.30, radar_state=rs_mild, mpc_source=src, v_ego=31.3,
        follow_seconds=0.85, accel_coast=-0.30, dt=0.05,
        active=True, stopping=False, force_stop=False, fcw=False,
      ), -0.95)
    # 5. Low speed (< 6 m/s), stopping, ForceStop, or FCW -> untouched
    self.assertEqual(feather_mild_lead_decel(
      -0.95, -0.30, radar_state=rs_mild, mpc_source=Source.lead0, v_ego=5.0,
      follow_seconds=0.85, accel_coast=-0.30, dt=0.05,
      active=True, stopping=False, force_stop=False, fcw=False,
    ), -0.95)
    self.assertEqual(feather_mild_lead_decel(
      -0.95, -0.30, radar_state=rs_mild, mpc_source=Source.lead0, v_ego=31.3,
      follow_seconds=0.85, accel_coast=-0.30, dt=0.05,
      active=True, stopping=False, force_stop=False, fcw=True,
    ), -0.95)

  def test_longitudinal_planner_mpc_aggressive_radar_vs_vision_and_mild_coast(self):
    from opendbc.car.gm.interface import CarInterface as GMInterface
    from opendbc.car.gm.values import CAR as GM_CAR
    from opendbc.car.honda.interface import CarInterface as HondaInterface
    from opendbc.car.honda.values import CAR as HONDA_CAR
    from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner
    from openpilot.starpilot.longitudinal.tests.test_cruise_ceiling import messages
    from openpilot.starpilot.longitudinal.tests.test_profile_runtime import FrameSM

    # 1. Radar car (Civic): Aggressive highway -> 0.85 s, low-speed -> 0.80 s + 1.8 m trim
    cp_radar = HondaInterface.get_non_essential_params(HONDA_CAR.HONDA_CIVIC)
    cp_radar.openpilotLongitudinalControl = True
    cp_radar.radarUnavailable = False
    planner_r = LongitudinalPlanner(cp_radar, init_v=30.0)
    data, _ = messages(lead=True)
    data['carState'].vEgo = 30.0
    data['carState'].vCruise = 120.0
    data['carControl'].longActive = True
    data['selfdriveState'].personality = Personality.aggressive
    data['radarState'].leadOne.dRel = 35.0
    data['radarState'].leadOne.vLead = 29.0
    data['radarState'].leadOne.vLeadK = 29.0
    data['radarState'].leadOne.vRel = -1.0
    data['radarState'].leadOne.aLeadK = -0.35
    data['radarState'].leadTwo.present = False
    sm = FrameSM(data)
    planner_r.update(sm)
    self.assertAlmostEqual(float(planner_r.mpc.params[0, 4]), 0.85, places=3)
    # Mild highway slowdown should feather gently into coast rather than stabbing hard brakes
    self.assertGreater(planner_r.output_a_target, -0.55)

    # 2. Same radar car with urgent hard-braking lead -> instant full braking (no feathering!)
    planner_emerg = LongitudinalPlanner(cp_radar, init_v=30.0)
    data_e, _ = messages(lead=True)
    data_e['carState'].vEgo = 30.0
    data_e['carState'].vCruise = 120.0
    data_e['carControl'].longActive = True
    data_e['selfdriveState'].personality = Personality.aggressive
    data_e['radarState'].leadOne.dRel = 20.0
    data_e['radarState'].leadOne.vLead = 22.0
    data_e['radarState'].leadOne.vLeadK = 22.0
    data_e['radarState'].leadOne.vRel = -8.0
    data_e['radarState'].leadOne.aLeadK = -2.5
    data_e['radarState'].leadTwo.present = False
    planner_emerg.update(FrameSM(data_e))
    # Frame 1 immediately bypasses coasting (vs feathered ~-0.06 m/s^2) and ramps hard within 0.25 s
    self.assertLess(planner_emerg.output_a_target, -0.80)
    for _ in range(4):
      planner_emerg.update(FrameSM(data_e))
    self.assertLess(planner_emerg.output_a_target, -2.0)

    # 3. Vision-only car (22 Bolt EUV, radarUnavailable=True): Aggressive gets +0.10 s safety margin (0.95 s highway)
    cp_euv = GMInterface.get_non_essential_params(GM_CAR.CHEVROLET_BOLT_EUV)
    cp_euv.openpilotLongitudinalControl = True
    cp_euv.radarUnavailable = True
    planner_v = LongitudinalPlanner(cp_euv, init_v=30.0)
    planner_v.update(sm)
    self.assertAlmostEqual(float(planner_v.mpc.params[0, 4]), 0.95, places=3)

    # 4. Standard (Bar 2) & Relaxed (Bar 3) match factory 2-bar (1.15 s) / 3-bar (1.45 s) on radar,
    #    and 1.25 s / 1.55 s on vision-only Bolt EUV!
    data['selfdriveState'].personality = Personality.standard
    planner_r.update(FrameSM(data))
    self.assertAlmostEqual(float(planner_r.mpc.params[0, 4]), 1.15, places=3)
    planner_v.update(FrameSM(data))
    self.assertAlmostEqual(float(planner_v.mpc.params[0, 4]), 1.25, places=3)
    data['selfdriveState'].personality = Personality.relaxed
    planner_r.update(FrameSM(data))
    self.assertAlmostEqual(float(planner_r.mpc.params[0, 4]), 1.45, places=3)
    planner_v.update(FrameSM(data))
    self.assertAlmostEqual(float(planner_v.mpc.params[0, 4]), 1.55, places=3)

  def test_moving_stopped_gap_trim_scale_protects_stopped_leads_and_preserves_moving_traffic(self):
    import numpy as np
    # Moving city/suburban traffic (5-15 m/s, d >= 8 m) gets full low-speed trim
    s_moving = moving_stopped_gap_trim_scale(np.array([10.0]), d_rel=14.0)
    self.assertAlmostEqual(float(s_moving[0]), 0.50, places=3)
    s_slow_move = moving_stopped_gap_trim_scale(np.array([4.0]), d_rel=9.0)
    self.assertAlmostEqual(float(s_slow_move[0]), 0.80, places=3)
    # Stopped lead (v_lead = 0 m/s) or close bumper gap (d <= 5.0 m) MUST taper cleanly to 0.0
    self.assertEqual(float(moving_stopped_gap_trim_scale(np.array([0.0]), d_rel=12.0)[0]), 0.0)
    self.assertEqual(float(moving_stopped_gap_trim_scale(np.array([0.3]), d_rel=3.5)[0]), 0.0)
    self.assertEqual(float(moving_stopped_gap_trim_scale(np.array([5.0]), d_rel=4.8)[0]), 0.0)

  def test_close_stopped_lead_guard_blocks_truck_creep_across_radar_bounce_and_releases_on_go(self):
    guard = CloseStoppedLeadGuard(dt=0.05)
    # Replay 0000001d--13 white truck approach: radar bounces between bumper (1.81 m) and axle (3.85 m)
    # while ego is still creeping at 0.32-0.69 m/s with fading MPC target (-0.25) and shouldStop=False.
    bumper = SimpleNamespace(present=True, dRel=1.81, vLead=0.0, yRel=-0.26, radar=True, modelProb=0.99)
    axle = SimpleNamespace(present=True, dRel=3.85, vLead=0.0, yRel=0.05, radar=True, modelProb=0.99)
    out_a, out_stop = guard.update(_radar(bumper), v_ego=0.50, target=-0.43, stopping=False, active=True)
    self.assertTrue(out_stop)
    self.assertLessEqual(out_a, -0.95)
    # Next frame bounces to rear axle (3.85 m): 1 s min-d memory MUST still hold firm braking + stop!
    out_a2, out_stop2 = guard.update(_radar(axle), v_ego=0.32, target=-0.25, stopping=False, active=True)
    self.assertTrue(out_stop2)
    self.assertLessEqual(out_a2, -0.95)
    # The moment the truck pulls away (vLead = 0.80 m/s), guard clears immediately without holding back takeoff!
    depart = SimpleNamespace(present=True, dRel=2.8, vLead=0.80, yRel=0.0, radar=True, modelProb=0.99)
    out_a3, out_stop3 = guard.update(_radar(depart), v_ego=0.20, target=0.50, stopping=False, active=True)
    self.assertFalse(out_stop3)
    self.assertEqual(out_a3, 0.50)

  def test_unhurried_stopped_lead_approach_smoothing_and_fail_closed(self):
    """Standard/Relaxed soften unhurried stoplight/stopped-lead MPC jerk with strict fail-closed bounds."""
    rs_stop = _radar(_lead(d_rel=40.0, v_lead=0.0, a_lead=0.0))
    self.assertEqual(mild_lead_slowdown_context(rs_stop, 8.2, 1.10), (False, 1.0))

    a_std, s_std = smooth_decel_jerk_override(Personality.standard, rs_stop, 8.2, 1.10)
    self.assertIsNotNone(a_std)
    self.assertGreater(a_std, 1.05)
    self.assertLessEqual(a_std, 1.30)
    self.assertEqual(a_std, s_std)
    a_rel, _ = smooth_decel_jerk_override(Personality.relaxed, rs_stop, 8.2, 1.40)
    self.assertIsNotNone(a_rel)
    self.assertGreater(a_rel, 1.05)

    self.assertEqual(smooth_decel_jerk_override(Personality.aggressive, rs_stop, 8.2, 0.80), (None, None))
    self.assertEqual(
      smooth_decel_jerk_override(Personality.standard, rs_stop, 8.2, 1.10, has_custom_profile=True),
      (None, None),
    )
    self.assertEqual(
      smooth_decel_jerk_override(Personality.standard, _radar(_lead(d_rel=16.0, v_lead=0.0, a_lead=0.0)), 8.2, 1.10),
      (None, None),
    )
    self.assertEqual(
      smooth_decel_jerk_override(Personality.standard, _radar(_lead(d_rel=25.0, v_lead=0.0, a_lead=0.0)), 8.2, 1.10),
      (None, None),
    )
    self.assertEqual(
      smooth_decel_jerk_override(Personality.standard, _radar(_lead(d_rel=60.0, v_lead=0.0, a_lead=0.0)), 14.0, 1.10),
      (None, None),
    )
    self.assertEqual(
      smooth_decel_jerk_override(Personality.standard, _radar(_lead(d_rel=45.0, v_lead=5.0, a_lead=-2.2)), 10.0, 1.10),
      (None, None),
    )
    rs_two = _radar(_lead(d_rel=45.0, v_lead=0.0, a_lead=0.0), _lead(d_rel=14.0, v_lead=0.0, a_lead=0.0))
    self.assertEqual(smooth_decel_jerk_override(Personality.standard, rs_two, 8.2, 1.10), (None, None))
    rs_nan = _radar(_lead(d_rel=float("nan"), v_lead=0.0, a_lead=0.0))
    self.assertEqual(smooth_decel_jerk_override(Personality.standard, rs_nan, 8.2, 1.10), (None, None))


if __name__ == "__main__":
  unittest.main()
