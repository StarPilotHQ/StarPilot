"""Unit tests for UncommandedTurnGuard (preventing no-blinker turning-lead pulls)."""
from __future__ import annotations

from types import SimpleNamespace
import unittest

from openpilot.starpilot.lateral.uncommanded_turn_guard import (
  GUARD_MARGIN_K,
  UncommandedTurnGuard,
  _lane_geometry,
)


def _desire_pred(
  *,
  turn_left: float = 0.0,
  turn_right: float = 0.0,
  lc_left: float = 0.0,
  lc_right: float = 0.0,
) -> list[float]:
  none_p = max(0.0, 1.0 - turn_left - turn_right - lc_left - lc_right)
  step = [none_p, turn_left, turn_right, lc_left, lc_right, 0.0, 0.0, 0.0]
  return step * 4


def _make_model(
  *,
  p_tl: float = 0.0,
  p_tr: float = 0.0,
  p_lcl: float = 0.0,
  p_lcr: float = 0.0,
  lane_k: float = 0.0,
  lane_psi: float = 0.0,
  path_k: float = 0.0,
  p_l: float = 0.85,
  p_r: float = 0.85,
  lead: tuple[float, float, float, float] | None = None,  # (x, y, v, prob)
  div_y: float = 0.0,
):
  xs = [float(i) for i in range(0, 40, 2)]
  l_y = [lane_psi * x + 0.5 * lane_k * x * x - 1.7 for x in xs]
  r_y = [lane_psi * x + 0.5 * lane_k * x * x + 1.7 for x in xs]
  # Add linear div_y ramp at 15 m if requested
  p_y = [lane_psi * x + 0.5 * path_k * x * x + div_y * min(1.0, x / 15.0) for x in xs]
  leads = []
  if lead is not None:
    lx, ly, lv, lp = lead
    leads.append(SimpleNamespace(x=[lx], y=[ly], v=[lv], prob=lp))
  return SimpleNamespace(
    meta=SimpleNamespace(desirePrediction=_desire_pred(turn_left=p_tl, turn_right=p_tr, lc_left=p_lcl, lc_right=p_lcr)),
    laneLines=[
      SimpleNamespace(x=xs, y=[y - 3.4 for y in l_y]),
      SimpleNamespace(x=xs, y=l_y),
      SimpleNamespace(x=xs, y=r_y),
      SimpleNamespace(x=xs, y=[y + 3.4 for y in r_y]),
    ],
    laneLineProbs=[0.0, p_l, p_r, 0.0],
    position=SimpleNamespace(x=xs, y=p_y),
    leadsV3=leads,
  )


class TestUncommandedTurnGuard(unittest.TestCase):
  def test_blocks_uncommanded_right_turn_following_turning_lead_seg10_and_seg8(self):
    guard = UncommandedTurnGuard()
    # 1.5 s straight approach behind lead (p_tr low)
    m_straight = _make_model(p_tr=0.05, lane_k=-0.0001, lead=(16.0, 0.1, 6.5, 1.0))
    for _ in range(150):
      out = guard.update(
        desired_curvature=-0.0002, v_ego=8.0, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.1, steering_angle_deg=0.0, lane_change_active=False,
        model_v2=m_straight, model_valid=True,
      )
      self.assertEqual(out, -0.0002)

    # Lead turns right; desirePrediction[turnRight] spikes to 0.80; lane lines drop at opening;
    # modelV2 tries to yank +16.5 /km right (exact seg 10 @ t=47.6..48.6s fingerprint!)
    m_turn = _make_model(p_tr=0.80, lane_k=-0.0005, p_l=0.12, p_r=0.02, lead=(17.2, 1.82, 5.8, 1.0))
    out = 0.0
    for _ in range(80):  # 0.8 s
      out = guard.update(
        desired_curvature=0.0165, v_ego=7.0, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.5, steering_angle_deg=-5.0, lane_change_active=False,
        model_v2=m_turn, model_valid=True,
      )
    self.assertTrue(guard.last_clamped)
    self.assertLessEqual(out, GUARD_MARGIN_K + 0.00015)

    # Even if lead exits FOV and desirePrediction flickers down while mK stays huge and driver
    # fights LEFT (+tq opposes RIGHT pull), latch holds and keeps clamping!
    m_flicker = _make_model(p_tr=0.06, lane_k=-0.0006, p_l=0.40, p_r=0.05, lead=None)
    for _ in range(80):
      out = guard.update(
        desired_curvature=0.0120, v_ego=7.0, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=True,
        steering_torque=2.1,  # driver fighting LEFT (+tq opposes RIGHT pull!) -> guard keeps helping!
        steering_angle_deg=-10.0, lane_change_active=False,
        model_v2=m_flicker, model_valid=True,
      )
    self.assertTrue(guard.last_clamped)
    self.assertLessEqual(out, GUARD_MARGIN_K + 0.00015)

  def test_blocks_visible_lane_lead_pull_even_without_high_desire_prediction(self):
    guard = UncommandedTurnGuard()
    # Lead starts centered, then exits left while slowing (trigger B, p_tl stays 0.15 < 0.45)
    for _ in range(100):
      m = _make_model(p_tl=0.05, lane_k=0.0, lead=(18.0, -0.05, 10.0, 1.0))
      guard.update(
        desired_curvature=0.0, v_ego=10.0, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=0.0, lane_change_active=False,
        model_v2=m, model_valid=True,
      )
    out = 0.0
    for _ in range(80):
      m = _make_model(p_tl=0.15, lane_k=0.0001, p_l=0.80, p_r=0.80, div_y=-0.60, lead=(16.0, -1.25, 6.0, 1.0))
      out = guard.update(
        desired_curvature=-0.0040, v_ego=10.0, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=2.0, lane_change_active=False,
        model_v2=m, model_valid=True,
      )
    self.assertTrue(guard.last_clamped)
    self.assertGreaterEqual(out, -(GUARD_MARGIN_K + 0.00015))

  def test_blinker_and_post_blinker_unwind_never_clamped(self):
    guard = UncommandedTurnGuard()
    m_turn = _make_model(p_tr=0.85, lane_k=0.002, p_l=0.1, p_r=0.0, lead=(18.0, 1.8, 5.0, 1.0))
    # Right blinker ON -> zero clamping
    for _ in range(100):
      out = guard.update(
        desired_curvature=0.030, v_ego=7.5, lat_active=True,
        left_blinker=False, right_blinker=True, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=-80.0, lane_change_active=False,
        model_v2=m_turn, model_valid=True,
      )
      self.assertEqual(out, 0.030)
    # Blinker auto-cancels mid-exit -> 3.5 s post-blinker grace allows smooth unwind!
    for _ in range(250):
      out = guard.update(
        desired_curvature=0.020, v_ego=8.0, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=-50.0, lane_change_active=False,
        model_v2=m_turn, model_valid=True,
      )
      self.assertEqual(out, 0.020)

  def test_intentional_driver_turn_yields_fast_without_steering_pressed_and_smoothly(self):
    guard = UncommandedTurnGuard()
    m_turn_l = _make_model(p_tl=0.69, lane_k=0.0002, p_l=0.10, p_r=0.10, lead=(20.0, -2.0, 5.5, 1.0))
    # First 0.5 s hands-free -> guard blocks premature pull left
    out = 0.0
    for _ in range(50):
      out = guard.update(
        desired_curvature=-0.0040, v_ego=8.5, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=0.0, lane_change_active=False,
        model_v2=m_turn_l, model_valid=True,
      )
    self.assertTrue(guard.last_clamped)
    self.assertGreater(out, -0.0012)
    # Driver applies gentle +0.70 Nm LEFT torque WITHOUT steeringPressed latching yet -> yields within 0.1 s
    # and releases smoothly (no single-frame jump!)
    prev_out = out
    max_step = 0.0
    for _ in range(12):
      out2 = guard.update(
        desired_curvature=-0.0090, v_ego=8.5, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.70, steering_angle_deg=8.0, lane_change_active=False,
        model_v2=m_turn_l, model_valid=True,
      )
      max_step = max(max_step, abs(out2 - prev_out))
      prev_out = out2
    self.assertFalse(guard.last_clamped)
    self.assertEqual(guard._guarded_dir, 0)
    self.assertLess(max_step, 0.0008)  # smooth release, zero snap!
    # Converges cleanly to desired_curvature over ~0.6 s
    for _ in range(60):
      out2 = guard.update(
        desired_curvature=-0.0090, v_ego=8.5, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.70, steering_angle_deg=14.0, lane_change_active=False,
        model_v2=m_turn_l, model_valid=True,
      )
    self.assertAlmostEqual(out2, -0.0090, places=3)

  def test_empty_road_unsignaled_turn_and_stopped_centered_lead_never_clamped(self):
    # Reproduces 00000018 seg 29/44/58 & 0000001a seg 24: intentional unsignaled turns with NO turning lead
    guard = UncommandedTurnGuard()
    m_empty = _make_model(p_tl=0.80, lane_k=-0.005, p_l=0.05, p_r=0.05, lead=None)
    for _ in range(100):
      out = guard.update(
        desired_curvature=-0.0150, v_ego=11.0, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.3, steering_angle_deg=15.0, lane_change_active=False,
        model_v2=m_empty, model_valid=True,
      )
      self.assertEqual(out, -0.0150)
      self.assertFalse(guard.last_clamped)

    # Reproduces 00000019 seg 1: stationary lead sitting straight ahead (y=-0.45 m, not turning out)
    guard.reset()
    m_stop_a = _make_model(p_tl=0.15, lane_k=0.0, p_l=0.05, p_r=0.05, lead=(24.0, -0.15, 0.2, 0.98))
    m_stop_b = _make_model(p_tl=0.55, lane_k=0.0, p_l=0.05, p_r=0.05, lead=(21.0, -0.45, 0.1, 0.95))
    for _ in range(100):
      guard.update(
        desired_curvature=0.0, v_ego=6.5, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.1, steering_angle_deg=0.0, lane_change_active=False,
        model_v2=m_stop_a, model_valid=True,
      )
    for _ in range(60):
      out = guard.update(
        desired_curvature=-0.0025, v_ego=6.3, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.4, steering_angle_deg=5.0, lane_change_active=False,
        model_v2=m_stop_b, model_valid=True,
      )
      self.assertEqual(out, -0.0025)
      self.assertFalse(guard.last_clamped)

  def test_heading_angled_lane_geometry_is_heading_invariant(self):
    # Car angled +2 deg (+0.035 rad) relative to a -4.5 /km left curve:
    # old 2-point formula gave positive curvature (+2.5 /km); 3-point formula must give exact -4.5 /km!
    m = _make_model(lane_k=-0.0045, lane_psi=0.035, p_l=0.80, p_r=0.80)
    _, _, lk, _ = _lane_geometry(m, v_ego=12.0)
    self.assertIsNotNone(lk)
    self.assertAlmostEqual(lk, -0.0045, places=6)

  def test_max_continuous_hold_locks_out_rearm_and_releases_smoothly(self):
    guard = UncommandedTurnGuard()
    m_turn = _make_model(p_tr=0.80, lane_k=0.0, p_l=0.1, p_r=0.1, lead=(18.0, 1.9, 5.0, 1.0))
    prev_out = 0.0
    max_release_step = 0.0
    # Hold for 7.0 s (> MAX_CONTINUOUS_HOLD_S = 6.0 s): must disarm at 6.0 s, NOT re-arm on 6.01 s,
    # and release smoothly without any single-frame jump!
    for i in range(700):
      out = guard.update(
        desired_curvature=0.0080, v_ego=8.0, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=0.0, lane_change_active=False,
        model_v2=m_turn, model_valid=True,
      )
      if i >= 601:
        self.assertFalse(guard.last_clamped, f"Re-armed after MAX_CONTINUOUS_HOLD_S at frame {i}!")
        self.assertEqual(guard._guarded_dir, 0)
        max_release_step = max(max_release_step, abs(out - prev_out))
      prev_out = out
    self.assertLess(max_release_step, 0.0005)
    self.assertGreater(prev_out, 0.0060)

  def test_speed_hysteresis_holds_through_braking_and_releases_smoothly(self):
    guard = UncommandedTurnGuard()
    m_turn = _make_model(p_tr=0.80, lane_k=0.0, p_l=0.1, p_r=0.1, lead=(18.0, 1.8, 4.0, 1.0))
    # Arm at 7.0 m/s
    for _ in range(50):
      out = guard.update(
        desired_curvature=0.0100, v_ego=7.0, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.5, steering_angle_deg=-5.0, lane_change_active=False,
        model_v2=m_turn, model_valid=True,
      )
    self.assertTrue(guard.last_clamped)
    # Slowing to 3.8 m/s (between DISARM=3.0 and ARM=5.0) must keep guarding!
    for _ in range(50):
      out = guard.update(
        desired_curvature=0.0100, v_ego=3.8, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.5, steering_angle_deg=-5.0, lane_change_active=False,
        model_v2=m_turn, model_valid=True,
      )
    self.assertTrue(guard.last_clamped)
    self.assertLess(out, 0.0012)
    # Slowing below 3.0 m/s disarms with smooth release (zero snap!)
    prev_out = out
    out_slow = guard.update(
      desired_curvature=0.0100, v_ego=2.5, lat_active=True,
      left_blinker=False, right_blinker=False, steering_pressed=False,
      steering_torque=0.5, steering_angle_deg=-5.0, lane_change_active=False,
      model_v2=m_turn, model_valid=True,
    )
    self.assertFalse(guard.last_clamped)
    self.assertLess(abs(out_slow - prev_out), 0.0005)

  def test_genuine_sharp_road_curves_pass_bit_for_bit_unchanged(self):
    guard = UncommandedTurnGuard()
    # 1. Normal sharp curve (-7 /km, desirePrediction stays none)
    m_curve = _make_model(p_tl=0.01, p_tr=0.01, lane_k=-0.0070, p_l=0.90, p_r=0.85, lead=(25.0, -2.0, 12.0, 1.0))
    for _ in range(200):
      out = guard.update(
        desired_curvature=-0.0070, v_ego=13.0, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=24.0, lane_change_active=False,
        model_v2=m_curve, model_valid=True,
      )
      self.assertEqual(out, -0.0070)
    # 2. Even if desirePrediction flickers mid-curve while both lane lines clearly curve -> untouched!
    m_curve_flicker = _make_model(p_tl=0.60, p_tr=0.0, lane_k=-0.0050, p_l=0.80, p_r=0.80, lead=(22.0, -2.0, 10.0, 1.0))
    out2 = guard.update(
      desired_curvature=-0.0050, v_ego=13.0, lat_active=True,
      left_blinker=False, right_blinker=False, steering_pressed=False,
      steering_torque=0.0, steering_angle_deg=18.0, lane_change_active=False,
      model_v2=m_curve_flicker, model_valid=True,
    )
    self.assertEqual(out2, -0.0050)
    # 3. Harmless straight-road p_tr flicker while mK is straight (+0.15 /km) -> untouched!
    guard.reset()
    m_harmless = _make_model(p_tr=0.55, lane_k=0.0, p_l=0.20, p_r=0.05, lead=(20.0, 1.5, 5.0, 1.0))
    out3 = guard.update(
      desired_curvature=0.00015, v_ego=10.0, lat_active=True,
      left_blinker=False, right_blinker=False, steering_pressed=False,
      steering_torque=0.0, steering_angle_deg=0.0, lane_change_active=False,
      model_v2=m_harmless, model_valid=True,
    )
    self.assertEqual(out3, 0.00015)

  def test_blocks_stoplight_low_speed_turning_lead_without_blinker_or_lane_lines(self):
    # Reproduces Drive 21 seg 10 (t=18.5..23.3s): rolling off a stoplight at 2.5-3.0 m/s
    # inside an unmarked intersection (pL=0, pR=0, pTR=0) behind a close lead that sweeps right
    # without signaling while driver has no blinker on.
    guard = UncommandedTurnGuard()
    for i in range(250):  # 2.5 s launch from 0.6 -> 2.7 m/s directly behind centered lead
      v = 0.6 + 2.1 * (i / 250.0)
      m_launch = _make_model(p_tr=0.0, lane_k=0.0, p_l=0.01, p_r=0.01, lead=(8.0, 0.0, v + 0.3, 1.0))
      out = guard.update(
        desired_curvature=-0.0004, v_ego=v, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.45, steering_angle_deg=1.0, lane_change_active=False,
        model_v2=m_launch, model_valid=True,
      )
      self.assertEqual(out, -0.0004)

    # Lead sweeps right (y: +0.2 -> +1.2 m at x=8 m); modelV2 bends +0.0049 right with pTR=0!
    out = 0.0
    for i in range(110):  # 0.8 s sweep + 0.3 s sustained pull
      frac = min(1.0, i / 79.0)
      ly = 0.2 + 1.0 * frac
      des = 0.0008 + 0.0041 * frac
      m_sweep = _make_model(p_tr=0.0, lane_k=0.0, p_l=0.01, p_r=0.01, lead=(8.0, ly, 3.8, 1.0))
      out = guard.update(
        desired_curvature=des, v_ego=2.9, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.50, steering_angle_deg=-1.0, lane_change_active=False,
        model_v2=m_sweep, model_valid=True,
      )
    self.assertTrue(guard.last_clamped)
    self.assertLessEqual(out, max(guard._frozen_ref_k, 0.0) + GUARD_MARGIN_K + 0.00015)
    self.assertLess(out, 0.0016)  # +49 /10km right yank clamped cleanly down near straight-through baseline

    # If the driver intentionally turns right (-0.95 Nm RIGHT torque) at low speed, guard yields immediately!
    m_sweep_end = _make_model(p_tr=0.0, lane_k=0.0, p_l=0.01, p_r=0.01, lead=(8.5, 1.2, 4.0, 1.0))
    guard.update(
      desired_curvature=0.0049, v_ego=2.9, lat_active=True,
      left_blinker=False, right_blinker=False, steering_pressed=False,
      steering_torque=-0.95, steering_angle_deg=-5.0, lane_change_active=False,
      model_v2=m_sweep_end, model_valid=True,
    )
    self.assertFalse(guard.last_clamped)
    self.assertEqual(guard._guarded_dir, 0)

    # Empty unmarked intersection at 2.9 m/s (no departing lead): NEVER resisted!
    guard.reset()
    m_empty = _make_model(p_tr=0.0, lane_k=0.0, p_l=0.01, p_r=0.01, lead=None)
    for _ in range(50):
      out_e = guard.update(
        desired_curvature=0.0060, v_ego=2.9, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=0.0, lane_change_active=False,
        model_v2=m_empty, model_valid=True,
      )
      self.assertEqual(out_e, 0.0060)
      self.assertFalse(guard.last_clamped)

  def test_route2b_seg33_26mph_left_curve_behind_in_lane_lead_never_clamped(self):
    # Exact Route 2b Seg 33 Bookmark #2 regression: 22 -> 28 mph entering a real sharp left bend
    # (-2.7 -> -8.5 /km) behind an in-lane lead at 19.5 m while left line prob briefly dips to 0.23
    # and right line is missing (rp=0.04). Must pass desired_curvature 100% unchanged!
    guard = UncommandedTurnGuard()
    for i in range(200):  # 2.0 s straight approach at 22 mph behind centered lead
      m_str = _make_model(p_tl=0.0, p_tr=0.01, lane_k=-0.0001, p_l=0.75, p_r=0.03, lead=(18.5, 0.10, 10.0, 1.0))
      out = guard.update(
        desired_curvature=0.0002, v_ego=10.0, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.4, steering_angle_deg=0.0, lane_change_active=False,
        model_v2=m_str, model_valid=True,
      )
      self.assertEqual(out, 0.0002)

    # Curve entry: lp briefly dips to 0.23 while lk and md ramp to -3.5..-8.5 /km; lead follows the curve
    for i in range(250):  # 2.5 s through curve
      frac = min(1.0, i / 200.0)
      k = -(0.0010 + 0.0075 * frac)
      v = 11.2 + 1.5 * frac
      lp = 0.23 if i < 60 else 0.70
      lead_y = 0.5 * k * (19.5 ** 2) - 0.10
      m_crv = _make_model(p_tl=0.0, p_tr=0.01, lane_k=k, p_l=lp, p_r=0.04, lead=(19.5, lead_y, v + 0.2, 1.0))
      out = guard.update(
        desired_curvature=k, v_ego=v, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.2, steering_angle_deg=10.0 + 30.0 * frac, lane_change_active=False,
        model_v2=m_crv, model_valid=True,
      )
      self.assertFalse(guard.last_clamped, f"False clamp on real 26 mph left curve at frame {i} (k={k:.4f}, out={out:.4f})")
      self.assertEqual(out, k)

  def test_mid_hold_lane_or_road_edge_curve_confirmation_immediately_disarms(self):
    # Even if guard armed on a straight approach, the instant visible lane lines or roadEdges
    # confirm a genuine sharp curve in the guarded direction, it must immediately disarm!
    guard = UncommandedTurnGuard()
    m_arm = _make_model(p_tr=0.75, lane_k=0.0, p_l=0.10, p_r=0.10, lead=(16.0, 1.6, 5.0, 1.0))
    for _ in range(40):
      guard.update(
        desired_curvature=0.0080, v_ego=7.5, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=-3.0, lane_change_active=False,
        model_v2=m_arm, model_valid=True,
      )
    self.assertTrue(guard.last_clamped)
    # Real curve comes into view on single confident line (p_l=0.60, lane_k=+0.0045)
    m_real_curve = _make_model(p_tr=0.75, lane_k=0.0045, p_l=0.60, p_r=0.05, lead=(16.0, 1.6, 5.0, 1.0))
    guard.update(
      desired_curvature=0.0080, v_ego=7.5, lat_active=True,
      left_blinker=False, right_blinker=False, steering_pressed=False,
      steering_torque=0.0, steering_angle_deg=-6.0, lane_change_active=False,
      model_v2=m_real_curve, model_valid=True,
    )
    self.assertFalse(guard.last_clamped)
    self.assertEqual(guard._guarded_dir, 0)

  def test_issue17_post_left_turn_10mph_unblinkered_right_swerve_around_slow_lead_blocked(self):
    """Issue #17 regression: 10 mph left turn followed 2 car lengths later by a sudden unblinkered
    right swerve around a slow in-lane lead on a straight 2-lane road must be clamped cleanly."""
    guard = UncommandedTurnGuard()

    # 1. Driver completes a left turn (left blinker + left torque) -> sets LEFT-only grace (3.0 s)
    m_left_turn = _make_model(p_tl=0.80, lane_k=-0.0080, p_l=0.20, p_r=0.20, lead=(14.0, -0.8, 4.2, 1.0))
    for _ in range(80):  # 0.8 s finishing left turn
      guard.update(
        desired_curvature=-0.0080, v_ego=4.5, lat_active=True,
        left_blinker=True, right_blinker=False, steering_pressed=True,
        steering_torque=1.2, steering_angle_deg=45.0, lane_change_active=False,
        model_v2=m_left_turn, model_valid=True,
      )
      self.assertFalse(guard.last_clamped)

    # 2. Straighten out for ~1.5 s (~7 m = ~1.5-2 car lengths) at 10 mph (4.5 m/s) in left lane behind slow lead.
    #    Left-turn grace (~1.5 s remaining) is STILL active for LEFT unwinds!
    m_straight = _make_model(lane_k=0.0, p_l=0.85, p_r=0.85, lead=(14.0, 0.05, 3.8, 1.0))
    for _ in range(150):  # 1.5 s
      out = guard.update(
        desired_curvature=-0.0005, v_ego=4.5, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=2.0, lane_change_active=False,
        model_v2=m_straight, model_valid=True,
      )
      self.assertEqual(out, -0.0005)
      self.assertFalse(guard.last_clamped)

    # 2b. Verify a gentle left unwind (-0.0060) during left grace is NOT blocked (direction-specific grace!)
    out_left_unwind = guard.update(
      desired_curvature=-0.0060, v_ego=4.5, lat_active=True,
      left_blinker=False, right_blinker=False, steering_pressed=False,
      steering_torque=0.0, steering_angle_deg=10.0, lane_change_active=False,
      model_v2=m_straight, model_valid=True,
    )
    self.assertEqual(out_left_unwind, -0.0060)
    self.assertFalse(guard.last_clamped)

    # 3. Suddenly model tries to swerve hard RIGHT (+0.0085 /m) around the slow lead with NO blinker!
    #    Trigger D MUST clamp it immediately despite left-turn grace still active!
    m_swerve = _make_model(p_lcr=0.45, lane_k=0.0, p_l=0.85, p_r=0.85, lead=(13.5, 0.05, 3.5, 1.0), div_y=0.65)
    out = 0.0
    for _ in range(40):
      out = guard.update(
        desired_curvature=0.0085, v_ego=4.5, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=-1.0, lane_change_active=False,
        model_v2=m_swerve, model_valid=True,
      )
    self.assertTrue(guard.last_clamped)
    self.assertLess(out, 0.0016)

    # 4. Gentle sustained driver right assist (-0.75 Nm for 0.20 s) yields smoothly!
    out_yield = out
    for _ in range(20):
      out_yield = guard.update(
        desired_curvature=0.0085, v_ego=4.5, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=-0.75, steering_angle_deg=-4.0, lane_change_active=False,
        model_v2=m_swerve, model_valid=True,
      )
    self.assertFalse(guard.last_clamped)
    self.assertEqual(guard._guarded_dir, 0)
    self.assertGreater(out_yield, out)

    # 5. Confirmed real right curve at 10 mph behind slow lead (+0.0065 /m lane lines) is NEVER clamped!
    guard.reset()
    m_real_crv = _make_model(lane_k=0.0065, p_l=0.80, p_r=0.80, lead=(14.0, 0.5 * 0.0065 * 14.0 * 14.0, 4.0, 1.0))
    for _ in range(60):
      out_c = guard.update(
        desired_curvature=0.0065, v_ego=4.5, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=-12.0, lane_change_active=False,
        model_v2=m_real_crv, model_valid=True,
      )
      self.assertEqual(out_c, 0.0065)
      self.assertFalse(guard.last_clamped)

  def test_issue20_post_left_turn_lane_change_grace_and_residual_curve_blocks_right_swerve(self):
    """Issue #20 regression: a blinkered left turn (>5 mph minSpeedMph setting lane_change_active=True
    with lane_change_direction=-1) must NOT blind right-swerve protection for 1.5 s, and residual
    left curvature (-0.0030 /m) must not hide a +0.0032 /m unblinkered right pull behind a slow lead."""
    guard = UncommandedTurnGuard()

    # 1. Blinkered left turn with lane_change_active=True, lane_change_direction=-1 (LEFT only)
    m_left_turn = _make_model(p_tl=0.70, lane_k=-0.0075, p_l=0.35, p_r=0.35, lead=(20.0, -0.5, 4.0, 1.0))
    for _ in range(60):  # 0.6 s left turn
      guard.update(
        desired_curvature=-0.0075, v_ego=6.7, lat_active=True,
        left_blinker=True, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=30.0,
        lane_change_active=True, lane_change_direction=-1,
        model_v2=m_left_turn, model_valid=True,
      )
      self.assertFalse(guard.last_clamped)

    # 2. Blinker turns off while laneChangeState briefly lingers one frame in left direction
    guard.update(
      desired_curvature=-0.0040, v_ego=6.7, lat_active=True,
      left_blinker=False, right_blinker=False, steering_pressed=False,
      steering_torque=0.0, steering_angle_deg=12.0,
      lane_change_active=True, lane_change_direction=-1,
      model_v2=m_left_turn, model_valid=True,
    )

    # 3. 0.4 s later, road still carries residual left curvature (-0.0030 /m) behind close slow lead
    #    (17.6 m ahead at 2.8 m/s vs 6.7 m/s ego). Normal gentle straightening (+0.0005) stays untouched!
    m_residual_left = _make_model(
      lane_k=-0.0030, p_l=0.80, p_r=0.80,
      lead=(17.6, 0.5 * (-0.0030) * 17.6 * 17.6, 2.8, 1.0),
    )
    for _ in range(40):
      out_unwind = guard.update(
        desired_curvature=0.0005, v_ego=6.7, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=2.0,
        lane_change_active=False, lane_change_direction=0,
        model_v2=m_residual_left, model_valid=True,
      )
      self.assertEqual(out_unwind, 0.0005)
      self.assertFalse(guard.last_clamped)

    # 4. Model suddenly pulls RIGHT (+0.0032 /m) around the slow lead with NO blinker (still within 1.5 s of left turn!).
    #    Trigger D MUST clamp it immediately because lane_change_direction=-1 only graced LEFT!
    out = 0.0
    for _ in range(40):
      out = guard.update(
        desired_curvature=0.0032, v_ego=6.7, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=-3.0,
        lane_change_active=False, lane_change_direction=0,
        model_v2=m_residual_left, model_valid=True,
      )
    self.assertTrue(guard.last_clamped)
    self.assertLess(out, 0.0014)

    # 5. A genuine right curve (+0.0040 /m) behind the same slow lead is NEVER clamped.
    guard.reset()
    m_real_right = _make_model(
      lane_k=0.0040, p_l=0.80, p_r=0.80,
      lead=(17.6, 0.5 * 0.0040 * 17.6 * 17.6, 2.8, 1.0),
    )
    for _ in range(40):
      out_r = guard.update(
        desired_curvature=0.0040, v_ego=6.7, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=-8.0,
        lane_change_active=False, lane_change_direction=0,
        model_v2=m_real_right, model_valid=True,
      )
      self.assertEqual(out_r, 0.0040)
      self.assertFalse(guard.last_clamped)

  def test_issue27_approaching_curve_behind_normal_lead_never_clamps_trigger_d(self):
    """Issue #27 regression: anticipating a real curve starting 20 m ahead (straight 0..18 m, curving -5.5 /km
    over 20..55 m) behind a normal lead driving at ego speed must NEVER arm Trigger D or clamp steering."""
    guard = UncommandedTurnGuard()
    xs = [float(i) for i in range(0, 62, 2)]
    # Straight for 0..18 m, smooth -0.0055 /m left curve beyond 18 m
    l_y = [(-0.0055 * 0.5 * max(0.0, x - 18.0) ** 2) - 1.7 for x in xs]
    r_y = [(-0.0055 * 0.5 * max(0.0, x - 18.0) ** 2) + 1.7 for x in xs]
    # Model anticipates the curve early: bends left by 0.65 m already at x=14 m
    p_y = [(-0.0055 * 0.5 * max(0.0, x - 6.0) ** 2) for x in xs]
    m_approach = SimpleNamespace(
      meta=SimpleNamespace(desirePrediction=_desire_pred(turn_left=0.40)),
      laneLines=[
        SimpleNamespace(x=xs, y=[y - 3.4 for y in l_y]),
        SimpleNamespace(x=xs, y=l_y),
        SimpleNamespace(x=xs, y=r_y),
        SimpleNamespace(x=xs, y=[y + 3.4 for y in r_y]),
      ],
      laneLineProbs=[0.0, 0.85, 0.85, 0.0],
      position=SimpleNamespace(x=xs, y=p_y),
      leadsV3=[SimpleNamespace(x=[22.0], y=[-0.2], v=[13.8], prob=0.95)],
    )
    for _ in range(80):
      out = guard.update(
        desired_curvature=-0.0050, v_ego=14.0, lat_active=True,
        left_blinker=False, right_blinker=False, steering_pressed=False,
        steering_torque=0.0, steering_angle_deg=2.0,
        lane_change_active=False, lane_change_direction=0,
        model_v2=m_approach, model_valid=True,
      )
      self.assertEqual(out, -0.0050)
      self.assertFalse(guard.last_clamped)


if __name__ == "__main__":
  unittest.main()
