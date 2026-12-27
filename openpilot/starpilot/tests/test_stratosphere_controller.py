"""Unit tests for the clean-sheet Ford/Lincoln StratosphereController (exact FOPDT + Pure-Pursuit inverse)."""
from __future__ import annotations

import math
from types import SimpleNamespace
import unittest

from opendbc.bluepilot_lateral.core.carcontroller_ext import SharedLateralState
from opendbc.bluepilot_lateral.host_types import MODEL_T_IDXS
from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.ford.interface import CarInterface
from opendbc.car.ford.values import CAR
from openpilot.starpilot.car.ford.platform_constants import FORD_ANGLE_CARS, FORD_CD6_CARS
from openpilot.starpilot.car.ford.stratosphere_controller import (
  ExactFopdtInverseFF,
  MODEL_CANFD_MACHE_20HZ,
  MODEL_CD6_100HZ,
  StratosphereController,
  _CD6_STEP_KNEE_SLOPE,
  _CD6_STEP_KNEE_V_BP,
  _CD6_STEP_KNEE_VALS,
  _interp_1d,
  platform_model_for,
)


def _make_model(yaw_rates, *, lc_state: int = 0, lc_dir: int = 0):
  return SimpleNamespace(
    meta=SimpleNamespace(laneChangeState=lc_state, laneChangeDirection=lc_dir),
    orientationRate=SimpleNamespace(z=list(yaw_rates)),
    position=SimpleNamespace(x=[float(i) for i in range(len(yaw_rates))]),
    laneLines=[],
    laneLineProbs=[],
  )


def _make_ctrl(car_fp: str, *, yaw_rates=None, delay: float = 0.43, pinion: bool = True,
               measured_fn=None, lc_state: int = 0, lc_dir: int = 0):
  cp = CarInterface.get_params(car_fp, gen_empty_fingerprint(), [], True, False, False)
  yr = yaw_rates if yaw_rates is not None else [0.0] * len(MODEL_T_IDXS)
  inputs = SimpleNamespace(
    model=_make_model(yr, lc_state=lc_state, lc_dir=lc_dir),
    lp=SimpleNamespace(steerRatio=cp.steerRatio, steeringAngleOffsetDeg=0.0),
    lateral_delay=delay,
    bp_pinion_curvature_enabled=pinion,
    get_current_curvature=(measured_fn if measured_fn is not None else (lambda _cs: 0.0)),
  )
  return StratosphereController(cp, inputs, SharedLateralState())


class TestStratosphereController(unittest.TestCase):
  def test_all_15_angle_fords_platform_models_and_cadence(self):
    for fp in sorted(c for c in FORD_ANGLE_CARS if c in {str(x) for x in CAR}):
      ctrl = _make_ctrl(fp)
      if fp in FORD_CD6_CARS:
        self.assertTrue(ctrl._is_cd6, str(fp))
      else:
        self.assertFalse(ctrl._is_cd6, str(fp))
      # Pristine Panda safety cadence (20 Hz STEER_STEP=5 across all Ford platforms).
      self.assertEqual(ctrl._steer_step, 5, str(fp))
      self.assertAlmostEqual(ctrl._steer_dt, 0.05, places=4)
      self.assertIsNotNone(ctrl.autotuner, str(fp))
      self.assertEqual(ctrl.autotuner._is_cd6, fp in FORD_CD6_CARS)

  def test_exact_fopdt_inverse_leads_curve_entry_shapes_exit_and_calms_20hz_steps(self):
    ff = ExactFopdtInverseFF(dt=0.01, model=MODEL_CD6_100HZ)
    v = 29.0
    # 1. Calm on 20 Hz straightaway step (no overshoot spike)
    zeros = [0.0] * len(MODEL_T_IDXS)
    for _ in range(20):
      ff.update(0.0, v, zeros, 0.43, lane_centering_enabled=True)
    peak = max(ff.update(0.0002, v, zeros, 0.43, lane_centering_enabled=True) for _ in range(5))
    self.assertGreater(peak, 0.00020)
    self.assertLess(peak, 0.00048)

    # 2. Curve entry ramp: positive dead-time + tau*dk/dt lead (ahead of current desired curvature!)
    ff_ent = ExactFopdtInverseFF(dt=0.01, model=MODEL_CD6_100HZ)
    out_entry = 0.0
    for step in range(30):
      t = step * 0.01
      k_now = 0.0020 * min(1.0, (t + 0.15) / 0.8)
      yr = [0.0020 * min(1.0, (t + 0.15 + tt) / 0.8) * v for tt in MODEL_T_IDXS]
      out_entry = ff_ent.update(k_now, v, yr, 0.43, lane_centering_enabled=True)
    self.assertGreater(out_entry, k_now + 0.00010)
    self.assertGreater(ff_ent.last_pole_ff, 0.00010)

    # 3. Curve exit ramp: asymmetric exit magnitude < entry magnitude (prevents opposite-lane overshoot!)
    ff_ext = ExactFopdtInverseFF(dt=0.01, model=MODEL_CD6_100HZ)
    for step in range(30):
      t = step * 0.01
      k_now = 0.0020 * max(0.0, 1.0 - t / 0.8)
      yr = [0.0020 * max(0.0, 1.0 - (t + tt) / 0.8) * v for tt in MODEL_T_IDXS]
      ff_ext.update(k_now, v, yr, 0.43, lane_centering_enabled=True)
    self.assertLess(abs(ff_ext.last_pole_ff), abs(ff_ent.last_pole_ff) * 0.70)

  def test_cd6_lookahead_and_uniform_dampening_isolation(self):
    pm_cd6 = platform_model_for(CAR.FORD_EXPLORER_MK6)
    # Highway straight & curve decoded lookahead values (Dec 25-27 874-mile 100 Hz system-ID calibrated)
    lk_str, _, _, _ = pm_cd6.lookahead_m(29.5, 0.00025)
    lk_crv, _, _, _ = pm_cd6.lookahead_m(29.5, 0.00150)
    lk_crv2, _, _, _ = pm_cd6.lookahead_m(29.5, 0.00250)
    self.assertAlmostEqual(lk_str, 28.13, delta=0.25)
    self.assertAlmostEqual(lk_crv, 31.02, delta=0.35)
    # Exact marginal slope d(k*look_m)/dk on curves >= 0.8 /km equals m_hi (~32.67 m @ 29.5 m/s) with zero mid-curve cliff
    marg_hwy = (0.00250 * lk_crv2 - 0.00150 * lk_crv) / (0.00250 - 0.00150)
    self.assertAlmostEqual(marg_hwy, 32.67, delta=0.20)
    # High-speed saturation (79-85 mph / 35-38 m/s): flattens gently instead of blowing up linearly at 1.01*v!
    lk_fast_str, _, _, _ = pm_cd6.lookahead_m(38.0, 0.00020)
    lk_fast_c1, _, _, _ = pm_cd6.lookahead_m(38.0, 0.00150)
    lk_fast_c2, _, _, _ = pm_cd6.lookahead_m(38.0, 0.00250)
    self.assertAlmostEqual(lk_fast_str, 30.88, delta=0.25)
    marg_fast = (0.00250 * lk_fast_c2 - 0.00150 * lk_fast_c1) / (0.00250 - 0.00150)
    self.assertAlmostEqual(marg_fast, 34.53, delta=0.25)
    self.assertLess(marg_fast, 35.5)  # strictly below old 38.4 m linear overshoot!
    # Highway dampening strictly isolated above 18.5 m/s on BOTH CD6 and non-CD6!
    for fp in (CAR.FORD_EXPLORER_MK6, CAR.FORD_MUSTANG_MACH_E_MK1, CAR.FORD_F_150_MK14, CAR.FORD_ESCAPE_MK4):
      pm = platform_model_for(fp)
      lk_city_1, _, _, _ = pm.lookahead_m(16.0, 0.0002, dampening_factor=1.00)
      lk_city_d, _, _, _ = pm.lookahead_m(16.0, 0.0002, dampening_factor=0.70)
      self.assertAlmostEqual(lk_city_1, lk_city_d, places=6, msg=f"Dampening bled into city on {fp}!")
      lk_hwy_1, _, _, _ = pm.lookahead_m(29.5, 0.0002, dampening_factor=1.00)
      lk_hwy_d, _, _, _ = pm.lookahead_m(29.5, 0.0002, dampening_factor=0.70)
      self.assertAlmostEqual(lk_hwy_d, lk_hwy_1 * 0.70, places=3, msg=f"Highway dampening missing on {fp}!")

  def test_opposing_torque_sign_lane_change_preservation_and_invalid_reset(self):
    # 1. Opposing torque throttles ROC, helping torque does not
    def run_tq(direction: float, tq: float) -> float:
      ctrl = _make_ctrl(CAR.FORD_EXPLORER_MK6)
      ctrl.autotuner = None
      cc = structs.CarControl.new_message(enabled=True, latActive=True)
      cc.actuators.curvature = direction * 0.0015
      cs = SimpleNamespace(
        out=structs.CarState.new_message(canValid=True, vEgo=28.0, vEgoRaw=28.0, steeringTorque=tq).as_reader(),
        eps_current_amps=5.0, eps_module_stat=2, eps_voltage_v=14.2, la_act_deny=False,
        lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=1,
      )
      return abs(ctrl.update_angle_strategy(cc.as_reader(), cs, cc.as_reader().actuators).path_angle)

    self.assertLess(run_tq(+1.0, +3.5), run_tq(+1.0, -3.5) * 0.85)
    self.assertLess(run_tq(-1.0, -3.5), run_tq(-1.0, +3.5) * 0.85)

    # 2. Curve lane change preserves 100% of road curve + precision=1
    v = 27.0
    ctrl_lc = _make_ctrl(
      CAR.FORD_EXPLORER_MK6,
      yaw_rates=[0.0012 * v] * len(MODEL_T_IDXS),
      measured_fn=lambda _cs: 0.0012,
      lc_state=2, lc_dir=2,
    )
    ctrl_lc.lane_change_factor_high_ang = 0.85
    cc_lc = structs.CarControl.new_message(enabled=True, latActive=True)
    cc_lc.actuators.curvature = 0.0017
    cs_lc = SimpleNamespace(
      out=structs.CarState.new_message(canValid=True, vEgo=v, vEgoRaw=v).as_reader(),
      eps_current_amps=5.0, eps_module_stat=2, eps_voltage_v=14.2, la_act_deny=False,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=1,
    )
    res_lc = ctrl_lc.update_angle_strategy(cc_lc.as_reader(), cs_lc, cc_lc.as_reader().actuators)
    self.assertEqual(res_lc.precision_type, 1)
    self.assertGreater(ctrl_lc.bp_kappa_cmd, 0.00160)

    # 3. Inactive frame cleanly resets FOPDT inverse & path_angle
    cc_off = structs.CarControl.new_message(enabled=False, latActive=False)
    res_off = ctrl_lc.update_angle_strategy(cc_off.as_reader(), cs_lc, cc_off.as_reader().actuators)
    self.assertEqual(res_off.path_angle, 0.0)
    self.assertTrue(ctrl_lc.fopdt_inverse.is_reset)

  def test_autotune_accepts_fast_rack_delay_0p20s(self):
    seen = []
    ctrl = _make_ctrl(CAR.FORD_MUSTANG_MACH_E_MK1, delay=0.21, pinion=False)
    ctrl.autotuner = SimpleNamespace(observe=lambda **kw: seen.append(kw["lateral_delay_s"]), enabled=False)
    cc = structs.CarControl.new_message(enabled=True, latActive=True)
    cs = SimpleNamespace(
      out=structs.CarState.new_message(canValid=True, vEgo=25.0, vEgoRaw=25.0).as_reader(),
      eps_current_amps=5.0, eps_module_stat=2, eps_voltage_v=14.2, la_act_deny=False,
      lat_ctl_telemetry_seen=False, lat_ctl_ste_stat=0, lat_ctl_lim_stat=0, chassis_drive_mode=0,
    )
    ctrl.update_angle_strategy(cc.as_reader(), cs, cc.as_reader().actuators)
    self.assertTrue(seen)
    # 0.21 s raw_lat_delay on Mach-E -> FOPDT dead-time ~0.112 s (paired with tau ~0.11 s -> ~0.22 s total,
    # accepted and never rejected to CD6's 0.28 s fallback!)
    self.assertGreaterEqual(seen[-1], 0.08)
    self.assertLessEqual(seen[-1], 0.15)

  def test_straightaway_pingpong_calming_preserves_curve_authority(self):
    # 1. CD6 lookahead closely matches physical ~19.5-20 m low-speed floor, Route 27 calibrated
    #    18.0 m 30-39 mph straightaway plant (eliminating residual +4-16% 40 mph ping-pong overgain),
    #    and smooth straight-to-curve progression into 28.0-30.8 m highway speed.
    m_cd6 = platform_model_for(CAR.FORD_EXPLORER_MK6)
    lo_10, _, _, _ = m_cd6.lookahead_m(4.5, 0.0010)
    lo_35, _, _, _ = m_cd6.lookahead_m(15.5, 0.0001)
    lo_55, _, _, _ = m_cd6.lookahead_m(24.5, 0.0001)
    hi_35, _, _, _ = m_cd6.lookahead_m(15.5, 0.0030)
    hi_65, _, _, _ = m_cd6.lookahead_m(29.0, 0.0030)
    self.assertGreaterEqual(lo_10, 19.5)
    self.assertAlmostEqual(lo_35, 18.28, delta=0.25)
    self.assertAlmostEqual(lo_55, 23.60, delta=0.25)
    self.assertAlmostEqual(hi_35, 20.76, delta=0.25)
    self.assertAlmostEqual(hi_65, 31.65, delta=0.30)
    # Smooth straight->curve transition at suburban speed (matches measured M_plant curve/straight split)
    self.assertLess(hi_35 - lo_35, 3.0)

    # 2. Dead-straight highway road: FOPDT inverse FF and Smith trim stay strictly 0.0 (no jitter injection)
    v = 28.0
    ctrl = _make_ctrl(CAR.FORD_EXPLORER_MK6, yaw_rates=[0.00008 * v] * len(MODEL_T_IDXS), measured_fn=lambda _cs: 0.00005)
    cc = structs.CarControl.new_message(enabled=True, latActive=True)
    cc.actuators.curvature = 0.00015
    cs = SimpleNamespace(
      out=structs.CarState.new_message(canValid=True, vEgo=v, vEgoRaw=v).as_reader(),
      eps_current_amps=5.0, eps_module_stat=2, eps_voltage_v=14.2, la_act_deny=False,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=1,
    )
    for _ in range(40):
      ctrl.update_angle_strategy(cc.as_reader(), cs, cc.as_reader().actuators)
    self.assertEqual(ctrl.last_fopdt_ff, 0.0)
    self.assertEqual(ctrl.last_smith_trim, 0.0)

    # 3. Low-speed (10 m/s / 22 mph) straightaway oscillation engages damper
    ctrl.reset_control_state()
    v_lo = 10.0
    ctrl.inputs.model.orientationRate.z = [0.0] * len(MODEL_T_IDXS)
    cs_lo = SimpleNamespace(
      out=structs.CarState.new_message(canValid=True, vEgo=v_lo, vEgoRaw=v_lo).as_reader(),
      eps_current_amps=5.0, eps_module_stat=2, eps_voltage_v=14.2, la_act_deny=False,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=1,
    )
    for step in range(int(round(12.0 / ctrl._steer_dt))):  # 12 s, 0.25 Hz +-0.0005 wave
      cc_lo = structs.CarControl.new_message(enabled=True, latActive=True)
      cc_lo.actuators.curvature = 0.0005 * math.sin(2.0 * math.pi * 0.25 * (step * ctrl._steer_dt))
      ctrl.update_angle_strategy(cc_lo.as_reader(), cs_lo, cc_lo.as_reader().actuators)
    self.assertGreater(ctrl.last_hunt_intensity, 0.5)

  def test_highway_curve_ff_is_lat_accel_bounded_and_straight_weave_never_misfires_ff(self):
    v = 30.5  # 68 mph
    # 1. Highway alternating weave (opposite near vs far horizon sign): FOPDT FF must stay strictly 0.0
    ff_str = ExactFopdtInverseFF(dt=0.01, model=MODEL_CD6_100HZ)
    yr_weave = [
      (0.00032 if tt < 0.5 else -0.00025) * v
      for tt in MODEL_T_IDXS
    ]
    for _ in range(30):
      ff_str.update(0.00030, v, yr_weave, 0.43, lane_centering_enabled=True)
    self.assertEqual(ff_str.last_total_ff, 0.0)

    # 2. Highway curve entry ramp: FOPDT FF stays smoothly bounded below 0.28 m/s^2 and straight_lead stays 0 on curves
    ff_crv = ExactFopdtInverseFF(dt=0.01, model=MODEL_CD6_100HZ)
    max_ff = 0.0
    for step in range(80):
      t = step * 0.01
      k_now = 0.0014 * min(1.0, (t + 0.20) / 0.6)
      yr = [0.0014 * min(1.0, (t + 0.20 + tt) / 0.6) * v for tt in MODEL_T_IDXS]
      ff_crv.update(k_now, v, yr, 0.43, hunt_intensity=0.8, lane_centering_enabled=True)
      max_ff = max(max_ff, abs(ff_crv.last_total_ff))
    self.assertGreater(max_ff, 0.00010)
    self.assertLessEqual(max_ff, 0.28 / (v * v) + 1e-6)
    self.assertEqual(ff_crv.last_straight_lead, 0.0)

    # 3. Highway 0.18 Hz +/-0.00013 rad/m weave engages speed-scheduled highway damper threshold (0.00011)
    ctrl = _make_ctrl(CAR.FORD_EXPLORER_MK6, yaw_rates=[0.0] * len(MODEL_T_IDXS), measured_fn=lambda _cs: 0.0)
    ctrl.autotuner = None
    cs_hwy = SimpleNamespace(
      out=structs.CarState.new_message(canValid=True, vEgo=v, vEgoRaw=v).as_reader(),
      eps_current_amps=5.0, eps_module_stat=2, eps_voltage_v=14.2, la_act_deny=False,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=1,
    )
    for step in range(int(round(14.0 / ctrl._steer_dt))):  # 14 s, 0.18 Hz +-0.00013 rad/m weave
      cc = structs.CarControl.new_message(enabled=True, latActive=True)
      cc.actuators.curvature = 0.00013 * math.sin(2.0 * math.pi * 0.18 * (step * ctrl._steer_dt))
      ctrl.update_angle_strategy(cc.as_reader(), cs_hwy, cc.as_reader().actuators)
    self.assertGreater(ctrl.last_hunt_intensity, 0.5)

  def test_lightning_pscm_lim_never_freezes_straight_or_locks_opposite_sign(self):
    """Issue #7 regression: CAN-FD RL38 LatCtlLim_D_Stat (1/2/3) must never freeze straight steering or lock sign."""
    ctrl = _make_ctrl(CAR.FORD_F_150_LIGHTNING_MK1)
    ctrl.autotuner = None
    v_ego = 15.65  # 35 mph

    # 1. Straight road (last_pa == 0.0): LimitWithDriverActive (3), LimitReached (2), and LimitClose (1)
    #    must all allow corrective steering away from a lane line instead of freezing at 0.0.
    for lim_stat in (1, 2, 3):
      ctrl.shared.path_angle_last = 0.0
      cs_out = structs.CarState.new_message(
        vEgo=v_ego, vEgoRaw=v_ego, yawRate=0.0, steeringAngleDeg=0.0,
        steeringTorque=0.2, steeringPressed=False, canValid=True,
      )
      cs = SimpleNamespace(
        out=cs_out.as_reader(), eps_current_amps=8.0, eps_module_stat=2, eps_voltage_v=14.1,
        lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=lim_stat, chassis_drive_mode=0,
      )
      cc = structs.CarControl.new_message(enabled=True, latActive=True)
      cc.actuators.curvature = 0.0012  # corrective right steer
      res = ctrl.update_angle_strategy(cc.as_reader(), cs, cc.as_reader().actuators)
      self.assertGreater(res.path_angle, 0.003, f"lim_stat={lim_stat} froze straightaway right correction")

    # 2. Opposite-sign correction from slight left trim (-0.015 rad -> steer right +0.0015 /m):
    #    must never lock path_angle at -0.015 (left)!
    for lim_stat in (1, 2, 3):
      ctrl.shared.path_angle_last = -0.015
      cs_out = structs.CarState.new_message(
        vEgo=v_ego, vEgoRaw=v_ego, yawRate=0.0, steeringAngleDeg=0.0,
        steeringTorque=0.2, steeringPressed=False, canValid=True,
      )
      cs = SimpleNamespace(
        out=cs_out.as_reader(), eps_current_amps=8.0, eps_module_stat=2, eps_voltage_v=14.1,
        lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=lim_stat, chassis_drive_mode=0,
      )
      cc = structs.CarControl.new_message(enabled=True, latActive=True)
      cc.actuators.curvature = 0.0015
      res = ctrl.update_angle_strategy(cc.as_reader(), cs, cc.as_reader().actuators)
      self.assertGreater(res.path_angle, -0.014, f"lim_stat={lim_stat} locked opposite-sign left steering")

    # 3. Genuine high-angle hard saturation (pscm_lim == 2 at last_pa = 0.30 rad):
    #    blocks deeper same-sign windup AND smoothly unwinds without snap on exit.
    ctrl.shared.path_angle_last = 0.30
    cs_sat = SimpleNamespace(
      out=structs.CarState.new_message(
        vEgo=v_ego, vEgoRaw=v_ego, yawRate=-0.018 * v_ego, steeringAngleDeg=-120.0,
        steeringTorque=0.2, steeringPressed=False, canValid=True,
      ).as_reader(),
      eps_current_amps=25.0, eps_module_stat=2, eps_voltage_v=14.0,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=2, chassis_drive_mode=0,
    )
    cc_deep = structs.CarControl.new_message(enabled=True, latActive=True)
    cc_deep.actuators.curvature = 0.025  # deeper same-sign request
    res_deep = ctrl.update_angle_strategy(cc_deep.as_reader(), cs_sat, cc_deep.as_reader().actuators)
    self.assertLessEqual(res_deep.path_angle, 0.30 + 1e-6)

    ctrl.shared.path_angle_last = 0.30
    cc_exit = structs.CarControl.new_message(enabled=True, latActive=True)
    cc_exit.actuators.curvature = 0.002  # abrupt exit drop -> bounded unwind (0.30 - 0.02 = 0.28)
    res_exit = ctrl.update_angle_strategy(cc_exit.as_reader(), cs_sat, cc_exit.as_reader().actuators)
    self.assertAlmostEqual(res_exit.path_angle, 0.28, delta=0.002)

  def test_canfd_proactive_handoff_blip_and_straightaway_attenuation_recovery(self):
    """Issue #8 regression: CAN-FD Lightning emits 300 ms Mode-0 hand-off blip after >=0.5 s press or silent stall."""
    ctrl = _make_ctrl(CAR.FORD_F_150_LIGHTNING_MK1)
    ctrl.autotuner = None
    v_ego = 17.0  # 38 mph

    # 1. Sustained sub-45-deg press (0.6 s = 12 frames @ 20 Hz) -> release while straight fires Mode-0 reset blip
    for _ in range(12):
      cs = SimpleNamespace(
        out=structs.CarState.new_message(
          vEgo=v_ego, vEgoRaw=v_ego, yawRate=0.0, steeringAngleDeg=5.0,
          steeringTorque=1.4, steeringPressed=True, canValid=True,
        ).as_reader(),
        eps_current_amps=8.0, eps_module_stat=2, eps_voltage_v=14.1,
        lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=3, chassis_drive_mode=0,
      )
      cc = structs.CarControl.new_message(enabled=True, latActive=True)
      cc.actuators.curvature = 0.0005
      ctrl.update_angle_strategy(cc.as_reader(), cs, cc.as_reader().actuators)
      self.assertFalse(ctrl.angle_stall_blip_active)

    # Falling edge (driver releases wheel while straight): Mode-0 blip MUST fire for 6 frames (300 ms)
    cs_rel = SimpleNamespace(
      out=structs.CarState.new_message(
        vEgo=v_ego, vEgoRaw=v_ego, yawRate=0.0, steeringAngleDeg=2.0,
        steeringTorque=0.0, steeringPressed=False, canValid=True,
      ).as_reader(),
      eps_current_amps=5.0, eps_module_stat=2, eps_voltage_v=14.1,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=0,
    )
    cc_rel = structs.CarControl.new_message(enabled=True, latActive=True)
    cc_rel.actuators.curvature = 0.0005
    res_blip = ctrl.update_angle_strategy(cc_rel.as_reader(), cs_rel, cc_rel.as_reader().actuators)
    self.assertTrue(ctrl.angle_stall_blip_active)
    self.assertEqual(res_blip.path_angle, 0.0)
    for _ in range(5):
      ctrl.update_angle_strategy(cc_rel.as_reader(), cs_rel, cc_rel.as_reader().actuators)
    # Next frame after 300 ms blip completes: active steering resumes smoothly
    res_resume = ctrl.update_angle_strategy(cc_rel.as_reader(), cs_rel, cc_rel.as_reader().actuators)
    self.assertFalse(ctrl.angle_stall_blip_active)
    self.assertGreater(res_resume.path_angle, 0.0)

    # 2. Straightaway silent PSCM attenuation (desired=+0.0012 /m ignored at actual=0.0 for >=0.70 s hands-free):
    #    fires Mode-0 wake-up blip before truck drifts across the dotted line.
    ctrl2 = _make_ctrl(CAR.FORD_F_150_LIGHTNING_MK1)
    ctrl2.autotuner = None
    fired = False
    for _ in range(20):  # 1.0 s @ 20 Hz
      cc_rec = structs.CarControl.new_message(enabled=True, latActive=True)
      cc_rec.actuators.curvature = 0.0012
      ctrl2.update_angle_strategy(cc_rec.as_reader(), cs_rel, cc_rec.as_reader().actuators)
      if ctrl2.angle_stall_blip_active:
        fired = True
        break
    self.assertTrue(fired, "CAN-FD straightaway attenuation backstop failed to pulse Mode 0")

  def test_mache_curve_exit_never_pulls_opposite_and_override_release_fades_ff(self):
    """Issues #9 & #10 regression: fast CAN-FD Mach-E rack never kicks opposite on curve exit or release."""
    from openpilot.starpilot.car.ford.aviator_nextgen_control import CANFD_SUV_PLANT_CONFIG
    from openpilot.starpilot.car.ford.stratosphere_controller import MODEL_CANFD_MACHE_20HZ

    # 1. Mach-E LJ9C-14D003-GA PlantSysId + 13-vehicle commaCarSegments yaw-frame calibrated rack
    #    (Issues #10 & #17 + Cycle-15: 140-160 ms yaw dead-time, 80 ms tire lag -> 60-80 ms pinion lag,
    #    110-120 ms rack pole, and decoded lookahead table 9.8-10.2 m @ 10 m/s, 17.6-17.8 m @ 14.5 m/s)
    self.assertLessEqual(CANFD_SUV_PLANT_CONFIG.dead_time_s[0], 0.17)
    self.assertLessEqual(CANFD_SUV_PLANT_CONFIG.tau_s[0], 0.12)
    self.assertAlmostEqual(CANFD_SUV_PLANT_CONFIG.pinion_sensor_offset_s, 0.08, places=4)
    self.assertLessEqual(MODEL_CANFD_MACHE_20HZ.inv_entry_scale, 0.50)
    self.assertLessEqual(MODEL_CANFD_MACHE_20HZ.inv_exit_scale, 0.25)
    self.assertTrue(MODEL_CANFD_MACHE_20HZ.use_decoded_lookahead_table)
    me_lo22, _, _, _ = MODEL_CANFD_MACHE_20HZ.lookahead_m(10.0, 0.0003)
    me_hi22, _, _, _ = MODEL_CANFD_MACHE_20HZ.lookahead_m(10.0, 0.0040)
    me_lo32, _, _, _ = MODEL_CANFD_MACHE_20HZ.lookahead_m(14.5, 0.0003)
    me_hi32, _, _, _ = MODEL_CANFD_MACHE_20HZ.lookahead_m(14.5, 0.0040)
    me_hwy_lo, _, _, _ = MODEL_CANFD_MACHE_20HZ.lookahead_m(29.0, 0.0002)
    me_hwy_hi, _, _, _ = MODEL_CANFD_MACHE_20HZ.lookahead_m(29.0, 0.0020)
    me_hwy_hi2, _, _, _ = MODEL_CANFD_MACHE_20HZ.lookahead_m(29.0, 0.0030)
    self.assertAlmostEqual(me_lo22, 10.2, delta=0.25)
    self.assertAlmostEqual(me_hi22, 9.8, delta=0.25)
    self.assertAlmostEqual(me_lo32, 17.6, delta=0.25)
    self.assertAlmostEqual(me_hi32, 17.8, delta=0.25)
    self.assertAlmostEqual(me_hwy_lo / 29.0, 0.92, delta=0.01)
    me_hwy_marg = (0.0030 * me_hwy_hi2 - 0.0020 * me_hwy_hi) / (0.0030 - 0.0020)
    self.assertAlmostEqual(me_hwy_marg / 29.0, 1.10, delta=0.01)

    # F-150 / Lightning CAN-FD BOF decoded lookahead matches Issues #8 & #12 PlantSysId
    # (9.8/10.6 m @ 22 mph neighborhood + 15.8/17.6 m @ 34 mph marginal curve slope)
    pm_bof = platform_model_for(CAR.FORD_F_150_LIGHTNING_MK1)
    self.assertTrue(pm_bof.use_decoded_lookahead_table)
    bof_lo22, _, _, _ = pm_bof.lookahead_m(10.0, 0.0003)
    bof_hi22, _, _, _ = pm_bof.lookahead_m(10.0, 0.0035)
    bof_lo34, _, _, _ = pm_bof.lookahead_m(15.0, 0.0003)
    bof_hi34, _, _, _ = pm_bof.lookahead_m(15.0, 0.0035)
    bof_hi34_2, _, _, _ = pm_bof.lookahead_m(15.0, 0.0045)
    self.assertAlmostEqual(bof_lo22, 9.8, delta=0.25)
    self.assertAlmostEqual(bof_hi22, 10.4, delta=0.30)
    self.assertAlmostEqual(bof_lo34, 15.8, delta=0.25)
    bof_marg34 = (0.0045 * bof_hi34_2 - 0.0035 * bof_hi34) / (0.0045 - 0.0035)
    self.assertAlmostEqual(bof_marg34, 17.6, delta=0.25)

    # 2. Curve exit (both left & right curves unwinding toward straight at 25 mph):
    #    kappa_ref + FF MUST NEVER cross zero into the opposite direction (no pull into curb)!
    v = 11.2  # 25 mph
    for sign in (-1.0, 1.0):
      ff = ExactFopdtInverseFF(dt=0.05, model=MODEL_CANFD_MACHE_20HZ)
      # Steady mid-curve at sign * 0.0060 /m
      yr_hold = [sign * 0.0060 * v] * len(MODEL_T_IDXS)
      for _ in range(10):
        ff.update(sign * 0.0060, v, yr_hold, 0.29, lane_centering_enabled=True)
      # Abrupt curve exit where horizon decays to 0.0001 -> 0.0 while k_now is still sign * 0.0030..0.0006
      for step in range(12):
        k_now = sign * max(0.0004, 0.0060 - 0.0005 * step)
        yr_exit = [sign * max(0.0, abs(k_now) - 0.015 * tt) * v for tt in MODEL_T_IDXS]
        out = ff.update(k_now, v, yr_exit, 0.29, lane_centering_enabled=True)
        # Never crosses zero opposite to k_now!
        self.assertGreaterEqual(sign * out, -1e-9, f"Opposite pull on curve exit sign={sign} step={step}: out={out}")

    # 3. Mid-curve manual assist & release (Issue #10 exact scenario):
    #    Driver helps car through left curve (steeringPressed=True) then releases near exit ->
    #    post-override FF soft-fade prevents instant opposite-sign curb pull!
    ctrl = _make_ctrl(CAR.FORD_MUSTANG_MACH_E_MK1, delay=0.29, pinion=True, measured_fn=lambda _cs: -0.0040)
    ctrl.autotuner = None
    ctrl.inputs.model.orientationRate.z = [-0.0055 * v] * len(MODEL_T_IDXS)
    for _ in range(10):  # 0.5 s helping left curve
      cs_help = SimpleNamespace(
        out=structs.CarState.new_message(
          vEgo=v, vEgoRaw=v, yawRate=0.0050 * v, steeringAngleDeg=55.0,
          steeringTorque=2.5, steeringPressed=True, canValid=True,
        ).as_reader(),
        eps_current_amps=10.0, eps_module_stat=2, eps_voltage_v=14.1,
        lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=3, chassis_drive_mode=0,
      )
      cc_help = structs.CarControl.new_message(enabled=True, latActive=True)
      cc_help.actuators.curvature = -0.0055
      ctrl.update_angle_strategy(cc_help.as_reader(), cs_help, cc_help.as_reader().actuators)

    # Driver releases wheel as curve begins to unwind: path_angle must stay <= 0.0 (never yank right into curb!)
    ctrl.inputs.model.orientationRate.z = [max(-0.0040, -0.0040 + 0.012 * tt) * v if (-0.0040 + 0.012 * tt) < 0.0 else 0.0 for tt in MODEL_T_IDXS]
    cs_rel = SimpleNamespace(
      out=structs.CarState.new_message(
        vEgo=v, vEgoRaw=v, yawRate=0.0040 * v, steeringAngleDeg=40.0,
        steeringTorque=0.1, steeringPressed=False, canValid=True,
      ).as_reader(),
      eps_current_amps=6.0, eps_module_stat=2, eps_voltage_v=14.1,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=0,
    )
    cc_rel = structs.CarControl.new_message(enabled=True, latActive=True)
    cc_rel.actuators.curvature = -0.0035
    res_rel = ctrl.update_angle_strategy(cc_rel.as_reader(), cs_rel, cc_rel.as_reader().actuators)
    self.assertLessEqual(res_rel.path_angle, 0.0)
    self.assertGreater(ctrl._post_override_fade_s, 0.45)

  def test_route2a_no_wire_hold_lag_and_straightaway_antihunt_phase_lead(self):
    """Route 2a regression: zero closed-loop wire-hold deadzone, symmetric |kappa| filter, and real straightaway lead."""
    v = 18.0  # 40 mph
    ctrl = _make_ctrl(CAR.FORD_EXPLORER_MK6, yaw_rates=[0.0] * len(MODEL_T_IDXS), measured_fn=lambda _cs: 0.0)
    ctrl.autotuner = None
    ctrl._lane_centering_enabled = True
    cs = SimpleNamespace(
      out=structs.CarState.new_message(canValid=True, vEgo=v, vEgoRaw=v).as_reader(),
      eps_current_amps=5.0, eps_module_stat=2, eps_voltage_v=14.2, la_act_deny=False,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=1,
    )
    # 1. No closed-loop wire hysteresis hold: smooth micro-corrections pass cleanly without freezing/snapping
    cc0 = structs.CarControl.new_message(enabled=True, latActive=True)
    cc0.actuators.curvature = 0.0
    ctrl.update_angle_strategy(cc0.as_reader(), cs, cc0.as_reader().actuators)
    cc_small = structs.CarControl.new_message(enabled=True, latActive=True)
    cc_small.actuators.curvature = 0.000025
    res_small = ctrl.update_angle_strategy(cc_small.as_reader(), cs, cc_small.as_reader().actuators)
    self.assertGreater(res_small.path_angle, 0.0002)

    # 2. Symmetric |kappa| filter releases cleanly back down after curve exit (no slow-release M_hi latching)
    ctrl.reset_control_state()
    cc_crv = structs.CarControl.new_message(enabled=True, latActive=True)
    cc_crv.actuators.curvature = 0.0020
    for _ in range(30):
      ctrl.update_angle_strategy(cc_crv.as_reader(), cs, cc_crv.as_reader().actuators)
    peak_sched = ctrl._look_kappa_filt
    for _ in range(30):
      ctrl.update_angle_strategy(cc0.as_reader(), cs, cc0.as_reader().actuators)
    self.assertLess(ctrl._look_kappa_filt, peak_sched * 0.35)

    # 3. Dead-straight 0.20 Hz ping-pong wave (+-0.55 /km on straight road_k=0) keeps full straightaway
    #    phase lead (+8 deg or more when damper hunt_intensity engages), while real curves keep lead == 0.0!
    ctrl.reset_control_state()
    phase_lead_seen = 0.0
    n_ticks = int(round(15.0 / ctrl._steer_dt))
    for tick in range(n_ticks):  # 15 s (3 full 0.20 Hz cycles)
      t = tick * ctrl._steer_dt
      cc_w = structs.CarControl.new_message(enabled=True, latActive=True)
      cc_w.actuators.curvature = 0.00055 * math.sin(2.0 * math.pi * 0.20 * t)
      ctrl.update_angle_strategy(cc_w.as_reader(), cs, cc_w.as_reader().actuators)
      if t > 10.0:
        phase_lead_seen = max(phase_lead_seen, abs(ctrl.fopdt_inverse.last_straight_lead))
    self.assertGreater(ctrl.last_hunt_intensity, 0.5)
    self.assertGreater(phase_lead_seen, 0.00008)

    # Real road curve (road_k = 0.0015 /m): straightaway lead stays strictly 0.0 (zero curve-entry kick)
    ctrl_c = _make_ctrl(CAR.FORD_EXPLORER_MK6, yaw_rates=[v * 0.0015] * len(MODEL_T_IDXS), measured_fn=lambda _cs: 0.0015)
    ctrl_c.autotuner = None
    ctrl_c._lane_centering_enabled = True
    cc_c = structs.CarControl.new_message(enabled=True, latActive=True)
    cc_c.actuators.curvature = 0.0015
    for _ in range(20):
      ctrl_c.update_angle_strategy(cc_c.as_reader(), cs, cc_c.as_reader().actuators)
    self.assertAlmostEqual(ctrl_c.fopdt_inverse.last_straight_lead, 0.0, places=9)

  def test_coming_to_stop_and_missing_model_yaw_never_crash_wire_hold(self):
    """Issue #11 P0 regression: road_k_damper is None below 3 m/s (or with empty modelV2); must never raise TypeError."""
    for fp in (CAR.FORD_MUSTANG_MACH_E_MK1, CAR.FORD_EXPLORER_MK6, CAR.FORD_F_150_LIGHTNING_MK1):
      for v_stop, yr in ((2.5, [0.0] * len(MODEL_T_IDXS)), (0.5, [0.0] * len(MODEL_T_IDXS)), (0.0, []), (18.0, [])):
        ctrl = _make_ctrl(fp, yaw_rates=yr, measured_fn=lambda _cs: 0.0)
        ctrl.autotuner = None
        cs = SimpleNamespace(
          out=structs.CarState.new_message(canValid=True, vEgo=v_stop, vEgoRaw=v_stop).as_reader(),
          eps_current_amps=5.0, eps_module_stat=2, eps_voltage_v=14.2, la_act_deny=False,
          lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=1,
        )
        cc = structs.CarControl.new_message(enabled=True, latActive=True)
        cc.actuators.curvature = 0.0001
        res = ctrl.update_angle_strategy(cc.as_reader(), cs, cc.as_reader().actuators)
        self.assertTrue(math.isfinite(res.path_angle), (fp, v_stop))

  def test_cd6_continuous_straightaway_pole_cancellation(self):
    """Permanent ping-pong fix: CD6 cancels 280-360 ms straightaway rack pole on cycle 0."""
    # Cycle-0 straightaway phase lead (hunt_intensity == 0.0) for BOTH LaneCentering and pure E2E!
    v = 18.0
    zeros = [0.0] * len(MODEL_T_IDXS)
    for lc_on, min_lead in ((True, 0.000075), (False, 0.000055)):
      ff = ExactFopdtInverseFF(dt=0.01, model=MODEL_CD6_100HZ)
      peak_lead = 0.0
      for step in range(150):  # just 1.5 s (cycle 0, before any reactive damper could ever trigger!)
        t = step * 0.01
        k_wave = 0.00050 * math.sin(2.0 * math.pi * 0.18 * t)
        ff.update(k_wave, v, zeros, 0.48, hunt_intensity=0.0, lane_centering_enabled=lc_on)
        if step >= 30:
          peak_lead = max(peak_lead, abs(ff.last_straight_lead))
      self.assertGreater(peak_lead, min_lead, f"lc_on={lc_on}")

  def test_cd6_human_turn_release_hold_and_silent_attenuation_recovery(self):
    """Route 2b Seg 12/13 regression: CD6 holds Mode 0 through manual unwind & wakes silent PSCM lockout."""
    ctrl = _make_ctrl(CAR.FORD_EXPLORER_MK6)
    ctrl.autotuner = None
    v_ego = 16.0
    cc = structs.CarControl.new_message(enabled=True, latActive=True)
    cc.actuators.curvature = 0.0080

    # 1. Sustained manual turn: press starts below 45 deg (-10 deg), winds to -120 deg for 1.8 s @ 100 Hz
    for idx in range(180):
      cs = SimpleNamespace(
        out=structs.CarState.new_message(
          vEgo=v_ego, vEgoRaw=v_ego, yawRate=0.0, steeringAngleDeg=(-10.0 if idx == 0 else -120.0),
          steeringTorque=-2.5, steeringPressed=True, canValid=True,
        ).as_reader(),
        eps_current_amps=10.0, eps_module_stat=2, eps_voltage_v=14.1,
        lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=0, lat_ctl_lim_stat=0, chassis_drive_mode=0,
      )
      res = ctrl.update_angle_strategy(cc.as_reader(), cs, cc.as_reader().actuators)
    self.assertTrue(ctrl.angle_human_turn_active)
    self.assertEqual(res.path_angle, 0.0)

    # 2. Wheel unwinds past -45 deg (-34 deg) while driver is STILL pressing (-1.6 Nm):
    #    MUST stay in Mode 0 instead of slamming LatCtl_D_Rq=1 into driver's hands mid-unwind!
    cs_unwind = SimpleNamespace(
      out=structs.CarState.new_message(
        vEgo=v_ego, vEgoRaw=v_ego, yawRate=0.0, steeringAngleDeg=-34.0,
        steeringTorque=-1.6, steeringPressed=True, canValid=True,
      ).as_reader(),
      eps_current_amps=10.0, eps_module_stat=2, eps_voltage_v=14.1,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=0, lat_ctl_lim_stat=0, chassis_drive_mode=0,
    )
    res_unwind = ctrl.update_angle_strategy(cc.as_reader(), cs_unwind, cc.as_reader().actuators)
    self.assertTrue(ctrl.angle_human_turn_active)
    self.assertEqual(res_unwind.path_angle, 0.0)

    # 3. Driver finishes unwinding and releases wheel (sp=False, tq=0.2 Nm) -> cleanly resumes with ramp_type=3
    cs_free = SimpleNamespace(
      out=structs.CarState.new_message(
        vEgo=v_ego, vEgoRaw=v_ego, yawRate=0.0, steeringAngleDeg=-4.0,
        steeringTorque=0.2, steeringPressed=False, canValid=True,
      ).as_reader(),
      eps_current_amps=6.0, eps_module_stat=2, eps_voltage_v=14.1,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=0,
    )
    res_free = ctrl.update_angle_strategy(cc.as_reader(), cs_free, cc.as_reader().actuators)
    self.assertFalse(ctrl.angle_human_turn_active)
    self.assertEqual(res_free.ramp_type, 3)

    # 4. CD6 silent PSCM attenuation backstop (Seg 13): hands-free desired=-1.27 /km ignored at actual=0.0
    #    for >= 0.70 s while straight -> automatically pulses Mode 0 to wake the Nexteer T3T6 PSCM!
    ctrl2 = _make_ctrl(CAR.FORD_EXPLORER_MK6)
    ctrl2.autotuner = None
    fired = False
    for _ in range(100):  # 1.0 s @ 100 Hz
      cc_rec = structs.CarControl.new_message(enabled=True, latActive=True)
      cc_rec.actuators.curvature = -0.00127
      ctrl2.update_angle_strategy(cc_rec.as_reader(), cs_free, cc_rec.as_reader().actuators)
      if ctrl2.angle_stall_blip_active:
        fired = True
        break
    self.assertTrue(fired, "CD6 straightaway silent-attenuation backstop failed to pulse Mode 0")

  def test_cross_ford_transfers_c2_silent_attenuation_and_scaled_straightaway_lead(self):
    """Cross-Ford transfer: C2/CD4 gets silent-attenuation wake pulse & all Ford families get scaled straight lead."""
    from openpilot.starpilot.car.ford.stratosphere_controller import (
      MODEL_CANFD_BOF_20HZ,
      MODEL_CANFD_MACHE_20HZ,
      MODEL_CAN_C2_CD4_20HZ,
    )

    # 1. C2 Classic CAN (Escape MK4 / Bronco Sport) now also gets closed-loop silent-attenuation wake pulse
    for fp in (CAR.FORD_ESCAPE_MK4, CAR.FORD_BRONCO_SPORT_MK1):
      ctrl = _make_ctrl(fp)
      ctrl.autotuner = None
      cs_free = SimpleNamespace(
        out=structs.CarState.new_message(
          vEgo=16.0, vEgoRaw=16.0, yawRate=0.0, steeringAngleDeg=0.0,
          steeringTorque=0.1, steeringPressed=False, canValid=True,
        ).as_reader(),
        eps_current_amps=0.0, eps_module_stat=2, eps_voltage_v=0.0,
        lat_ctl_telemetry_seen=False, lat_ctl_ste_stat=0, lat_ctl_lim_stat=0, chassis_drive_mode=0,
      )
      fired = False
      for _ in range(25):  # 1.25 s @ 20 Hz
        cc_rec = structs.CarControl.new_message(enabled=True, latActive=True)
        cc_rec.actuators.curvature = -0.0012
        ctrl.update_angle_strategy(cc_rec.as_reader(), cs_free, cc_rec.as_reader().actuators)
        if ctrl.angle_stall_blip_active:
          fired = True
          break
      self.assertTrue(fired, f"{fp} silent-attenuation backstop failed to pulse Mode 0")

    # 2. Continuous cycle-0 straightaway rack-pole lead scales cleanly across all Ford families (CD6 > C2 > BOF > Mach-E)
    v = 18.0
    zeros = [0.0] * len(MODEL_T_IDXS)
    peaks = {}
    for name, mdl, dt in (
      ("cd6", MODEL_CD6_100HZ, 0.01),
      ("c2", MODEL_CAN_C2_CD4_20HZ, 0.05),
      ("bof", MODEL_CANFD_BOF_20HZ, 0.05),
      ("mache", MODEL_CANFD_MACHE_20HZ, 0.05),
    ):
      ff = ExactFopdtInverseFF(dt=dt, model=mdl)
      peak = 0.0
      steps = int(round(1.5 / dt))
      for s in range(steps):
        k_wave = 0.00050 * math.sin(2.0 * math.pi * 0.18 * (s * dt))
        ff.update(k_wave, v, zeros, 0.35, hunt_intensity=0.0, lane_centering_enabled=True)
        if s * dt >= 0.30:
          peak = max(peak, abs(ff.last_straight_lead))
      peaks[name] = peak
    self.assertGreater(peaks["cd6"], peaks["c2"])
    self.assertGreater(peaks["c2"], peaks["bof"])
    # Issue #32: fast 60 ms Lightning RL38 rack disables sub-highway straightaway derivative lead (0.0)
    self.assertEqual(peaks["bof"], 0.0)
    self.assertGreater(peaks["mache"], 0.000015)

  def test_issue12_lightning_delay_overcomp_guard_and_autotune_alignment(self):
    """Issue #12 regression: CAN-FD BOF over-compensated FF guard and 60ms AutoTune alignment."""
    from openpilot.starpilot.car.ford.stratosphere_controller import MODEL_CANFD_BOF_20HZ

    # 1. Over-compensation guard: when lagd=0.42 s already exceeds BOF plant lag (0.22 s), FOPDT curve FF
    #    must attenuate to 0.0 (no extra early inside-line cutting), while staying active at 0.24 s.
    v = 15.0
    ff_over = ExactFopdtInverseFF(dt=0.05, model=MODEL_CANFD_BOF_20HZ)
    ff_nom = ExactFopdtInverseFF(dt=0.05, model=MODEL_CANFD_BOF_20HZ)
    peak_over = 0.0
    peak_nom = 0.0
    for step in range(24):
      t = step * 0.05
      k_now = 0.0045 * min(1.0, (t + 0.10) / 0.5)
      yr = [0.0045 * min(1.0, (t + 0.10 + tt) / 0.5) * v for tt in MODEL_T_IDXS]
      ff_over.update(k_now, v, yr, 0.42, lane_centering_enabled=True)
      ff_nom.update(k_now, v, yr, 0.24, lane_centering_enabled=True)
      peak_over = max(peak_over, abs(ff_over.last_total_ff))
      peak_nom = max(peak_nom, abs(ff_nom.last_total_ff))
    self.assertEqual(peak_over, 0.0)
    self.assertGreater(peak_nom, 0.00005)

    # 3. AutoTune on Lightning uses its 60 ms rack LPF & FOPDT dead-time (NOT CD6's 180 ms + lagd=0.42 s):
    #    on a +3% oversteering 160/60 ms plant with lagd=0.42 s, FordLowSpeedFactor_ang MUST NOT increase!
    ctrl = _make_ctrl(CAR.FORD_F_150_LIGHTNING_MK1)
    self.assertIsNotNone(ctrl.autotuner)
    self.assertAlmostEqual(ctrl.autotuner._rack_lpf_tau_s, 0.06, places=3)
    ctrl.inputs.lateral_delay = 0.42
    dt = 0.05
    cmd_hist: list[tuple[float, float]] = []
    k_meas = 0.0
    ctrl.inputs.get_current_curvature = lambda _cs: k_meas
    for step in range(260):  # 13 s @ 20 Hz (> 2 full low-speed curve windows)
      t = step * dt
      k_des = 0.0035 * math.sin(2.0 * math.pi * 0.18 * t)
      # Simulate real Lightning RL38 plant (L=160 ms, tau=60 ms) oversteering by +3%
      u_del = next((val for tt, val in reversed(cmd_hist) if tt <= t - 0.16 + 1e-6), 0.0)
      k_meas += (1.0 - math.exp(-dt / 0.06)) * (1.03 * u_del - k_meas)
      cs = SimpleNamespace(
        out=structs.CarState.new_message(
          vEgo=v, vEgoRaw=v, yawRate=-k_meas * v, steeringAngleDeg=-math.degrees(k_meas * 77.0),
          steeringTorque=0.1, steeringPressed=False, canValid=True, aEgo=0.0,
        ).as_reader(),
        eps_current_amps=10.0, eps_module_stat=2, eps_voltage_v=14.6,
        lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=0,
      )
      cc = structs.CarControl.new_message(enabled=True, latActive=True)
      cc.actuators.curvature = k_des
      res = ctrl.update_angle_strategy(cc.as_reader(), cs, cc.as_reader().actuators)
      realized = res.path_angle / max(ctrl.last_lookahead_m, 0.1)
      cmd_hist.append((t, realized))
    self.assertLessEqual(ctrl.autotuner.get_targets()["FordLowSpeedFactor_ang"], 1.00)

  def test_route2c_freeway_curve_ff_and_curved_lane_change_responsiveness(self):
    """Route 2c regression: curved lane-change delta boost + active FOPDT FF with straight_lead=0."""
    # Curved lane change against a right curve (road_k=+1.5/km, lc_dir=left(1), desired=+0.8/km):
    # boosts the left lane-change delta (-0.7 -> -0.77 -> +0.73/km) AND keeps FOPDT FF active while straight_lead=0.
    v = 28.0
    yr_lc = [(0.0015 - 0.0009 * min(1.0, tt / 0.5)) * v for tt in MODEL_T_IDXS]
    ctrl = _make_ctrl(
      CAR.FORD_EXPLORER_MK6,
      yaw_rates=yr_lc,
      measured_fn=lambda _cs: 0.0012,
      lc_state=2, lc_dir=1,
    )
    ctrl.autotuner = None
    ctrl.lane_change_factor_high_ang = 1.10
    cs = SimpleNamespace(
      out=structs.CarState.new_message(canValid=True, vEgo=v, vEgoRaw=v).as_reader(),
      eps_current_amps=5.0, eps_module_stat=2, eps_voltage_v=14.2, la_act_deny=False,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=1,
    )
    cc = structs.CarControl.new_message(enabled=True, latActive=True)
    cc.actuators.curvature = 0.0008
    for _ in range(15):
      ctrl.update_angle_strategy(cc.as_reader(), cs, cc.as_reader().actuators)
    # Must steer MORE left (< 0.0008) thanks to delta boost + active FOPDT FF (and straight_lead must stay 0.0)
    self.assertLess(ctrl.bp_kappa_cmd, 0.00073)
    self.assertLess(ctrl.last_fopdt_ff, -0.00003)
    self.assertEqual(ctrl.fopdt_inverse.last_straight_lead, 0.0)

  def test_route2d_cd6_mid_speed_lookahead_and_sub_highway_oscillation_fopdt_gate(self):
    # 1. CD6 44 mph lookahead matches Dec 25-27 874-mile empirical PlantFit (24.5 m @ 20.6 m/s, R=0.996)
    look_mid, _, _, _ = MODEL_CD6_100HZ.lookahead_m(19.8, 0.0014)
    look_crv, _, _, _ = MODEL_CD6_100HZ.lookahead_m(19.8, 0.0030)
    self.assertLess(look_mid, 23.2)
    self.assertGreater(look_crv, 23.0)

    # 2. Sub-highway (40 mph) transient opposite-sign oscillation (k_adv=-1.5/km, k_far=+0.3/km):
    #    FOPDT inverse FF stays strictly 0.0 instead of amplifying oscillation, while real curve
    #    entry (same-sign k_mid & k_far) fires full crisp turn-in FF.
    v = 18.0
    ff_osc = ExactFopdtInverseFF(dt=0.01, model=MODEL_CD6_100HZ)
    yr_osc = [(-0.0015 if tt < 0.65 else 0.0003) * v for tt in MODEL_T_IDXS]
    for _ in range(25):
      ff_osc.update(-0.0015, v, yr_osc, 0.42, lane_centering_enabled=True)
    self.assertEqual(ff_osc.last_total_ff, 0.0)

    ff_crv = ExactFopdtInverseFF(dt=0.01, model=MODEL_CD6_100HZ)
    max_ff = 0.0
    for step in range(40):
      t = step * 0.01
      k_now = 0.0020 * min(1.0, (t + 0.15) / 0.6)
      yr = [0.0020 * min(1.0, (t + 0.15 + tt) / 0.6) * v for tt in MODEL_T_IDXS]
      ff_crv.update(k_now, v, yr, 0.42, lane_centering_enabled=True)
      max_ff = max(max_ff, abs(ff_crv.last_total_ff))
    self.assertGreater(max_ff, 0.00014)

    # 3. Highway anti-hunt straight_lead tapers extra_lead at 69 mph vs 40 mph to keep reversals calm.
    ff_sub = ExactFopdtInverseFF(dt=0.01, model=MODEL_CD6_100HZ)
    ff_hwy = ExactFopdtInverseFF(dt=0.01, model=MODEL_CD6_100HZ)
    yr_zero = [0.0] * len(MODEL_T_IDXS)
    max_sub = max_hwy = 0.0
    for step in range(200):
      k = 0.00025 * math.sin(2.0 * math.pi * 0.25 * (step * 0.01))
      ff_sub.update(k, 18.0, yr_zero, 0.42, hunt_intensity=1.0, lane_centering_enabled=True)
      ff_hwy.update(k, 30.8, yr_zero, 0.42, hunt_intensity=1.0, lane_centering_enabled=True)
      max_sub = max(max_sub, abs(ff_sub.last_straight_lead))
      max_hwy = max(max_hwy, abs(ff_hwy.last_straight_lead))
    self.assertLess(max_hwy, max_sub * 0.75)

  def test_issue14_low_dampening_smooth_curve_slope_without_midcurve_cliff(self):
    """Issue #14: low FordHighSpeedDampening_ang (0.86x) must transition smoothly across freeway curves."""
    for fp in (CAR.FORD_F_150_LIGHTNING_MK1, CAR.FORD_EXPLORER_MK6, CAR.FORD_MUSTANG_MACH_E_MK1):
      pm = platform_model_for(fp)
      v = 29.0
      ks = [i * 0.0001 for i in range(18)]
      m_nom = [pm.lookahead_m(v, k, dampening_factor=1.00)[0] for k in ks]
      m_low = [pm.lookahead_m(v, k, dampening_factor=0.86)[0] for k in ks]
      # Full dampening remains active on dead-straightaways (<= 0.25 /km)
      self.assertAlmostEqual(m_low[2], m_nom[2] * 0.86, places=4, msg=fp)
      # Incremental slope d(path_angle)/dk must stay strictly smooth (no +42.8% digital mid-curve cliff!)
      pas_low = [k * m for k, m in zip(ks, m_low)]
      max_slope_low = max((pas_low[i + 1] - pas_low[i]) / (ks[i + 1] - ks[i]) for i in range(len(ks) - 1))
      pas_nom = [k * m for k, m in zip(ks, m_nom)]
      max_slope_nom = max((pas_nom[i + 1] - pas_nom[i]) / (ks[i + 1] - ks[i]) for i in range(len(ks) - 1))
      self.assertLessEqual(max_slope_low, max(max_slope_nom, m_nom[-1]) * 1.02, msg=f"Mid-curve gain cliff on {fp}")

  def test_cycle8_scurve_ff_smoothness_and_cd6_soft_knee_step_rounder(self):
    """Cycle-8 / Route 32: C1 2nd-order S-curve FOPDT LPF, straight_lead 2nd pole, and CD6 soft-knee step rounder."""
    # 1. ExactFopdtInverseFF 2nd-order S-curve LPF eliminates tick-1 step impulse while converging cleanly
    #    on BOTH CD6 (100 Hz) and CAN-FD Mach-E / trucks / SUVs (20 Hz).
    for model, dt, delay in ((MODEL_CD6_100HZ, 0.01, 0.42), (MODEL_CANFD_MACHE_20HZ, 0.05, 0.05)):
      ff = ExactFopdtInverseFF(dt=dt, model=model)
      v = 16.0
      yr = [0.0032 * min(1.0, (0.15 + tt) / 0.5) * v for tt in MODEL_T_IDXS]
      vals = []
      steps = int(round(0.35 / dt))
      for _ in range(steps):
        ff.update(0.00095, v, yr, delay, lane_centering_enabled=True)
        vals.append(abs(ff.last_total_ff))
      # C1 S-curve: tick-1 impulse is a small fraction of settled FF (vs 1st-order instant jump)
      self.assertGreater(vals[-1], 0.00010, msg=model.family)
      self.assertLess(vals[0], vals[-1] * 0.35, msg=f"Tick-1 FF impulse too sharp on {model.family}")

    # 2. straight_lead 35 ms C1 output pole smoothly shapes discrete steps & decays continuously on curve entry
    ff_sl = ExactFopdtInverseFF(dt=0.01, model=MODEL_CD6_100HZ)
    yr_zero = [0.0] * len(MODEL_T_IDXS)
    for _ in range(20):
      ff_sl.update(0.0, 28.0, yr_zero, 0.42, lane_centering_enabled=True)
    sl_vals = []
    for _ in range(25):
      ff_sl.update(0.00025, 28.0, yr_zero, 0.42, lane_centering_enabled=True)
      sl_vals.append(abs(ff_sl.last_straight_lead))
    peak_sl = max(sl_vals)
    self.assertGreater(peak_sl, 5e-5)
    self.assertLess(sl_vals[0], peak_sl * 0.50)
    # When road curvature rises and gates straight_lead off, output decays smoothly (no 1-tick cliff to 0)
    lead_before = abs(ff_sl.last_straight_lead)
    ff_sl.update(0.00025, 28.0, yr_zero, 0.42, lane_centering_enabled=True, road_k_damper=0.0015)
    lead_after = abs(ff_sl.last_straight_lead)
    self.assertGreater(lead_after, 0.0)
    self.assertLess(lead_after, lead_before)

    # 3. CD6 stateless soft-knee step-edge rounder (scaled to active cadence):
    #    - Micro-corrections (<= pa_knee) pass at 1.000x ZERO lag.
    #    - Sudden > pa_knee step spikes attenuate monotonically without overshoot.
    #    - Inactive during steeringPressed or hard saturation (lat_ctl_lim_stat=2).
    v_hwy = 30.0
    ctrl_micro = _make_ctrl(CAR.FORD_EXPLORER_MK6)
    ctrl_micro.autotuner = None
    knee_hwy = _interp_1d(v_hwy, _CD6_STEP_KNEE_V_BP, _CD6_STEP_KNEE_VALS) * (ctrl_micro._steer_dt / 0.01)
    cc_m = structs.CarControl.new_message(enabled=True, latActive=True)
    cc_m.actuators.curvature = 0.000015  # ~0.00043 rad < knee_hwy
    cs_m = SimpleNamespace(
      out=structs.CarState.new_message(canValid=True, vEgo=v_hwy, vEgoRaw=v_hwy).as_reader(),
      eps_current_amps=5.0, eps_module_stat=2, eps_voltage_v=14.2, la_act_deny=False,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=1,
    )
    res_m = ctrl_micro.update_angle_strategy(cc_m.as_reader(), cs_m, cc_m.as_reader().actuators)
    expected_unrounded = (ctrl_micro.bp_kappa_cmd + ctrl_micro.last_smith_trim) * ctrl_micro.last_lookahead_m
    self.assertLess(abs(expected_unrounded), knee_hwy)
    self.assertAlmostEqual(res_m.path_angle, expected_unrounded, places=6)

    ctrl_spike = _make_ctrl(CAR.FORD_EXPLORER_MK6)
    ctrl_spike.autotuner = None
    cc_s = structs.CarControl.new_message(enabled=True, latActive=True)
    cc_s.actuators.curvature = 0.00028  # > 2x knee_hwy, below 20 Hz soft_roc after rounding
    res_s = ctrl_spike.update_angle_strategy(cc_s.as_reader(), cs_m, cc_s.as_reader().actuators)
    raw_spike = (ctrl_spike.bp_kappa_cmd + ctrl_spike.last_smith_trim) * ctrl_spike.last_lookahead_m
    expected_rounded = knee_hwy + _CD6_STEP_KNEE_SLOPE * (raw_spike - knee_hwy)
    self.assertGreater(raw_spike, knee_hwy * 2.0)
    self.assertAlmostEqual(res_s.path_angle, expected_rounded, places=6)
    self.assertLess(res_s.path_angle, raw_spike)

    # Bypassed during driver override (steeringPressed=True)
    ctrl_ov = _make_ctrl(CAR.FORD_EXPLORER_MK6)
    ctrl_ov.autotuner = None
    cs_ov = SimpleNamespace(
      out=structs.CarState.new_message(canValid=True, vEgo=v_hwy, vEgoRaw=v_hwy, steeringPressed=True).as_reader(),
      eps_current_amps=5.0, eps_module_stat=2, eps_voltage_v=14.2, la_act_deny=False,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=1,
    )
    res_ov = ctrl_ov.update_angle_strategy(cc_s.as_reader(), cs_ov, cc_s.as_reader().actuators)
    self.assertGreater(res_ov.path_angle, res_s.path_angle)

    # 4. Post-lane-change 1.5 s settle tail keeps crisp LC counter-steer active after laneChangeState -> off
    ctrl_lc_s = _make_ctrl(CAR.FORD_EXPLORER_MK6, lc_state=3, lc_dir=2)
    ctrl_lc_s.autotuner = None
    ctrl_lc_s.update_angle_strategy(cc_s.as_reader(), cs_m, cc_s.as_reader().actuators)
    self.assertAlmostEqual(ctrl_lc_s._lc_settle_s, 1.50, places=2)
    ctrl_lc_s.inputs.model.meta.laneChangeState = 0
    res_settle = ctrl_lc_s.update_angle_strategy(cc_s.as_reader(), cs_m, cc_s.as_reader().actuators)
    self.assertGreater(ctrl_lc_s._lc_settle_s, 1.40)
    self.assertGreater(res_settle.path_angle, res_s.path_angle)

  def test_cycle13_c2_marginal_integral_and_steady_curve_weave_damping(self):
    """Route 38 regression: zero mid-curve marginal gain cliff across all Ford families + AC-around-DC curve-weave damping."""
    from openpilot.starpilot.car.ford.aviator_nextgen_control import AviatorPingPongDamper, AviatorSmithPredictor

    # 1. Exact C2 marginal-gain slope bound AND smooth 2nd derivative across ALL 5 Ford platform families
    #    (CD6, CAN-FD BOF, Mach-E, CAN-FD SUV Escape MK4.5, and Classic CAN C2/CD4).
    for fp in (
      CAR.FORD_EXPLORER_MK6,
      CAR.FORD_F_150_LIGHTNING_MK1,
      CAR.FORD_MUSTANG_MACH_E_MK1,
      CAR.FORD_ESCAPE_MK4_5,
      CAR.FORD_ESCAPE_MK4,
      CAR.FORD_BRONCO_SPORT_MK1,
    ):
      pm = platform_model_for(fp)
      for v, lo_f, hi_f, dmp_f in ((12.0, 1.00, 1.00, 1.00), (18.8, 1.07, 1.00, 1.00), (29.5, 1.00, 1.05, 0.86), (29.5, 1.00, 1.00, 1.00)):
        ks = [i * 0.0001 for i in range(65)]
        pas = [k * pm.lookahead_m(v, k, low_speed_factor=lo_f, high_speed_factor=hi_f, dampening_factor=dmp_f)[0] for k in ks]
        _, low_g, _, high_g = pm.lookahead_m(v, 0.0065, low_speed_factor=lo_f, high_speed_factor=hi_f, dampening_factor=dmp_f)
        min_bound = min(low_g, high_g) * v
        max_bound = max(low_g, high_g) * v
        slopes = [(pas[i + 1] - pas[i]) / (ks[i + 1] - ks[i]) for i in range(len(ks) - 1)]
        self.assertLessEqual(max(slopes), max_bound * 1.005, f"Mid-curve cliff on {fp} v={v}: {max(slopes):.2f} > {max_bound:.2f}")
        self.assertGreaterEqual(min(slopes), min_bound * 0.995, f"Slope undershoot on {fp} v={v}: {min(slopes):.2f} < {min_bound:.2f}")
        # C2 smoothness: 2nd-derivative step across adjacent grid cells stays strictly bounded (zero sharp slope kink)
        max_slope_jump = max(abs(slopes[i + 1] - slopes[i]) for i in range(len(slopes) - 1))
        self.assertLess(max_slope_jump, max(1.5, abs(max_bound - min_bound) * 0.45), f"Non-C2 kink on {fp} v={v}")

    # 2. Monotone curve entry & exit keep curve_hunt_intensity == 0.0 (zero added curve-entry lag!)
    damper_mono = AviatorPingPongDamper(dt=0.01)
    for step in range(400):
      t = step * 0.01
      k = 0.0018 * min(1.0, t / 1.5) if t < 2.5 else 0.0018 * max(0.0, 1.0 - (t - 2.5) / 1.5)
      damper_mono.update(k, 19.0, max(abs(k), 0.0006), enabled=True)
      self.assertEqual(damper_mono.curve_hunt_intensity, 0.0)

    # 3. Sustained 0.30 Hz steady-curve pumping (Seg 55: +1.7 +- 0.5 /km @ 42 mph, Seg 22: -1.0 +- 0.35 /km @ 66 mph)
    #    activates curve_hunt_intensity, damps ONLY AC swing (DC preserved 100%!), tapers FOPDT FF & Smith u_p.
    for v, k_dc, k_amp in ((18.8, 0.0017, 0.00050), (29.5, -0.0010, 0.00035)):
      damper = AviatorPingPongDamper(dt=0.01)
      outs = []
      for step in range(900):  # 9.0 s (~2.7 cycles at 0.30 Hz)
        t = step * 0.01
        k_in = k_dc + k_amp * math.sin(2.0 * math.pi * 0.30 * t)
        k_out = damper.update(k_in, v, abs(k_dc), enabled=True)
        if step >= 550:
          outs.append(k_out)
      self.assertGreater(damper.curve_hunt_intensity, 0.55)
      # DC curvature is preserved within 3% while peak-to-peak AC oscillation shrinks meaningfully
      mean_out = sum(outs) / len(outs)
      self.assertAlmostEqual(mean_out, k_dc, delta=abs(k_dc) * 0.04)
      pp_out = max(outs) - min(outs)
      self.assertLess(pp_out, 2.0 * k_amp * 0.85)

    # 4. ExactFopdtInverseFF tapers cleanly to 0 when curve_hunt_intensity == 1.0, stays full at 0.0
    v = 19.0
    ff_clean = ExactFopdtInverseFF(dt=0.01, model=MODEL_CD6_100HZ)
    ff_hunt = ExactFopdtInverseFF(dt=0.01, model=MODEL_CD6_100HZ)
    peak_clean = 0.0
    peak_hunt = 0.0
    for step in range(30):
      t = step * 0.01
      k_now = 0.0015 + 0.0018 * min(1.0, t / 0.60)
      yr = [(0.0015 + 0.0018 * min(1.0, (t + tt) / 0.60)) * v for tt in MODEL_T_IDXS]
      ff_clean.update(k_now, v, yr, 0.42, curve_hunt_intensity=0.0, lane_centering_enabled=True)
      ff_hunt.update(k_now, v, yr, 0.42, curve_hunt_intensity=1.0, lane_centering_enabled=True)
      peak_clean = max(peak_clean, abs(ff_clean.last_total_ff))
      peak_hunt = max(peak_hunt, abs(ff_hunt.last_total_ff))
    self.assertGreater(peak_clean, 0.00010)
    self.assertAlmostEqual(peak_hunt, 0.0, places=6)

    # 5. AviatorSmithPredictor tapers proportional u_p by 70% during curve weave without wiping DC integral
    sp_0 = AviatorSmithPredictor(dt=0.01)
    sp_1 = AviatorSmithPredictor(dt=0.01)
    for _ in range(50):
      sp_0.record_applied(0.0015); sp_1.record_applied(0.0015)
      sp_0.update(0.0018, 0.0013, 29.0, 0.42, clean=True, road_kappa_max=0.0015, curve_hunt_intensity=0.0)
      sp_1.update(0.0018, 0.0013, 29.0, 0.42, clean=True, road_kappa_max=0.0015, curve_hunt_intensity=1.0)
    self.assertLess(abs(sp_1.u_p), abs(sp_0.u_p) * 0.40)
    self.assertGreater(abs(sp_1.u_i), 0.0)

  def test_issue22_lightning_calm_straight_lookahead_and_soft_knee_step_rounder(self):
    """Issue #22 regression: Lightning RL38 54 mph straightaway/gentle lookahead + 20 Hz soft-knee step rounder."""
    from openpilot.starpilot.car.ford.stratosphere_controller import (
      _CANFD_BOF_STEP_KNEE_SLOPE,
      _CANFD_BOF_STEP_KNEE_V_BP,
      _CANFD_BOF_STEP_KNEE_VALS,
    )

    # 1. Calibrated RL38 lookahead at 54 mph (24.5 m/s): ~20.6 m calm straight/gentle vs ~23.3 m curve slope
    pm = platform_model_for(CAR.FORD_F_150_LIGHTNING_MK1)
    lo54, _, _, _ = pm.lookahead_m(24.5, 0.0002)
    hi54_1, _, _, _ = pm.lookahead_m(24.5, 0.0020)
    hi54_2, _, _, _ = pm.lookahead_m(24.5, 0.0030)
    marg54 = (0.0030 * hi54_2 - 0.0020 * hi54_1) / (0.0030 - 0.0020)
    self.assertAlmostEqual(lo54, 20.6, delta=0.25)
    self.assertAlmostEqual(marg54, 23.3, delta=0.25)

    # 2. Stateless CAN-FD BOF soft-knee step-edge rounder at 35 mph (15.6 m/s):
    #    - Small smooth commands (<= knee) pass at 1.000x zero lag.
    #    - Sudden large 20 Hz step spikes (> knee) round smoothly without yanking the fast 60 ms RL38 rack.
    #    - Bypassed cleanly during driver override (steeringPressed=True).
    v = 15.6
    knee = _interp_1d(v, _CANFD_BOF_STEP_KNEE_V_BP, _CANFD_BOF_STEP_KNEE_VALS)
    cs_ok = SimpleNamespace(
      out=structs.CarState.new_message(canValid=True, vEgo=v, vEgoRaw=v).as_reader(),
      eps_current_amps=8.0, eps_module_stat=2, eps_voltage_v=14.6, la_act_deny=False,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=0,
    )
    ctrl_small = _make_ctrl(CAR.FORD_F_150_LIGHTNING_MK1)
    ctrl_small.autotuner = None
    cc_small = structs.CarControl.new_message(enabled=True, latActive=True)
    cc_small.actuators.curvature = 0.0004  # ~0.0065 rad < knee (~0.0109 rad)
    res_small = ctrl_small.update_angle_strategy(cc_small.as_reader(), cs_ok, cc_small.as_reader().actuators)
    raw_small = (ctrl_small.bp_kappa_cmd + ctrl_small.last_smith_trim) * ctrl_small.last_lookahead_m
    self.assertLess(abs(raw_small), knee)
    self.assertAlmostEqual(res_small.path_angle, raw_small, places=6)

    ctrl_jump = _make_ctrl(CAR.FORD_F_150_LIGHTNING_MK1)
    ctrl_jump.autotuner = None
    cc_jump = structs.CarControl.new_message(enabled=True, latActive=True)
    cc_jump.actuators.curvature = 0.0018  # ~0.029 rad > 2.5x knee (well below 0.042 rad soft_roc)
    res_jump = ctrl_jump.update_angle_strategy(cc_jump.as_reader(), cs_ok, cc_jump.as_reader().actuators)
    raw_jump = (ctrl_jump.bp_kappa_cmd + ctrl_jump.last_smith_trim) * ctrl_jump.last_lookahead_m
    expected_jump = knee + _CANFD_BOF_STEP_KNEE_SLOPE * (raw_jump - knee)
    self.assertGreater(raw_jump, knee * 2.0)
    self.assertAlmostEqual(res_jump.path_angle, expected_jump, places=6)
    self.assertLess(res_jump.path_angle, raw_jump)

    ctrl_ov = _make_ctrl(CAR.FORD_F_150_LIGHTNING_MK1)
    ctrl_ov.autotuner = None
    cs_ov = SimpleNamespace(
      out=structs.CarState.new_message(canValid=True, vEgo=v, vEgoRaw=v, steeringPressed=True).as_reader(),
      eps_current_amps=8.0, eps_module_stat=2, eps_voltage_v=14.6, la_act_deny=False,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=0,
    )
    res_ov = ctrl_ov.update_angle_strategy(cc_jump.as_reader(), cs_ov, cc_jump.as_reader().actuators)
    self.assertGreater(res_ov.path_angle, res_jump.path_angle)

  def test_cycle15_multivehicle_ford_eps_calibrations_and_canfd_ste_gating(self):
    """Cycle-15 regression: 167-vehicle Ford EPS System-ID schedules & CAN-FD LatCtlSte_D_Stat==2 gating."""
    from openpilot.starpilot.car.ford.aviator_nextgen_control import (
      CANFD_BOF_PLANT_CONFIG,
      CANFD_SUV_PLANT_CONFIG,
      CAN_C2_PLANT_CONFIG,
    )
    from openpilot.starpilot.car.ford.stratosphere_controller import MODEL_CAN_C2_CD4_20HZ

    # 1. 55-vehicle C2 (Maverick/Escape/Bronco Sport) faster yaw-frame schedule & calm straight lead
    self.assertEqual(CAN_C2_PLANT_CONFIG.dead_time_s, (0.16, 0.15, 0.15, 0.14, 0.14))
    self.assertEqual(CAN_C2_PLANT_CONFIG.tau_s, (0.14, 0.13, 0.12, 0.12, 0.13))
    self.assertAlmostEqual(CAN_C2_PLANT_CONFIG.pinion_sensor_offset_s, 0.10, places=4)
    self.assertAlmostEqual(MODEL_CAN_C2_CD4_20HZ.straight_lead_tau_s, 0.085, places=4)

    # 2. 44-vehicle CAN-FD BOF keeps proven 15-30 m/s locked while widening 6-10 m/s low-speed city rack lag
    self.assertEqual(CANFD_BOF_PLANT_CONFIG.dead_time_s[2:], (0.16, 0.15, 0.15))
    self.assertEqual(CANFD_BOF_PLANT_CONFIG.tau_s[2:], (0.06, 0.07, 0.08))
    self.assertGreater(CANFD_BOF_PLANT_CONFIG.dead_time_s[0], CANFD_BOF_PLANT_CONFIG.dead_time_s[2])
    self.assertGreater(CANFD_BOF_PLANT_CONFIG.tau_s[0], CANFD_BOF_PLANT_CONFIG.tau_s[2])

    # 3. 13-vehicle Mach-E yaw-frame alignment + 80 ms tire relaxation lag
    self.assertEqual(CANFD_SUV_PLANT_CONFIG.dead_time_s, (0.16, 0.15, 0.14, 0.14, 0.14))
    self.assertAlmostEqual(CANFD_SUV_PLANT_CONFIG.pinion_sensor_offset_s, 0.08, places=4)

    # 4. CAN-FD LatCtlSte_D_Stat != 2 blocks SmithPredictor windup & marks AutoTune dirty (no learning!)
    ctrl_standby = _make_ctrl(CAR.FORD_F_150_LIGHTNING_MK1)
    ctrl_active = _make_ctrl(CAR.FORD_F_150_LIGHTNING_MK1)
    v = 20.0
    md_curve = SimpleNamespace(
      orientationRate=SimpleNamespace(z=[0.0015 * v] * 33),
      meta=SimpleNamespace(laneChangeState=0, laneChangeDirection=0),
      laneLines=[], laneLineProbs=[],
    )
    ctrl_standby.inputs.model = md_curve
    ctrl_active.inputs.model = md_curve
    cc = structs.CarControl.new_message(enabled=True, latActive=True)
    cc.actuators.curvature = 0.0015
    cs_standby = SimpleNamespace(
      out=structs.CarState.new_message(canValid=True, vEgo=v, vEgoRaw=v, yawRate=-0.016).as_reader(),
      eps_current_amps=5.0, eps_module_stat=2, eps_voltage_v=14.6, la_act_deny=False,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=0, lat_ctl_lim_stat=0, chassis_drive_mode=0,
    )
    cs_active = SimpleNamespace(
      out=structs.CarState.new_message(canValid=True, vEgo=v, vEgoRaw=v, yawRate=-0.016).as_reader(),
      eps_current_amps=5.0, eps_module_stat=2, eps_voltage_v=14.6, la_act_deny=False,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=0, chassis_drive_mode=0,
    )
    for _ in range(40):
      ctrl_standby.update_angle_strategy(cc.as_reader(), cs_standby, cc.as_reader().actuators)
      ctrl_active.update_angle_strategy(cc.as_reader(), cs_active, cc.as_reader().actuators)
    self.assertAlmostEqual(ctrl_standby.last_smith_trim, 0.0, delta=1e-6)
    self.assertGreater(abs(ctrl_active.last_smith_trim), 0.00005)

  def test_cycle16_pingpong_damper_rejects_one_sided_crosswind_lulls_near_zero(self):
    """Cycle-16: sustained DC crosswind lean (-0.30 mrad) with gust lulls brushing +0.04 mrad must not trip ping-pong."""
    from openpilot.starpilot.car.ford.aviator_nextgen_control import AviatorPingPongDamper

    damper = AviatorPingPongDamper(dt=0.01)
    for step in range(1800):  # 18 s of 35 mph crosswind + 16 mph gusts
      t = step * 0.01
      cmd = -0.00026 + 0.00030 * math.sin(2.0 * math.pi * 0.22 * t)  # oscillates -0.56 .. +0.04 mrad (DC=-0.26)
      damper.update(cmd, 31.5, road_kappa_max=0.00005, enabled=True)
    self.assertEqual(damper.hunt_intensity, 0.0)

  def test_issue27_lightning_curve_authority_no_lim1_freeze_and_live_delay_ff(self):
    """Issue #27 regression: Lightning CAN-FD keeps full curve authority at lim=1, active FOPDT FF at 0.364 s, and ramp_type=2."""
    from openpilot.starpilot.car.ford.stratosphere_controller import MODEL_CANFD_BOF_20HZ

    # 1. At Lightning's typical liveDelayS=0.364 s, FOPDT inverse FF stays active (was 0.0 in Cycle-16/17!)
    v = 18.0
    ff = ExactFopdtInverseFF(dt=0.05, model=MODEL_CANFD_BOF_20HZ)
    peak_364 = 0.0
    for step in range(24):
      t = step * 0.05
      k_now = 0.0045 * min(1.0, (t + 0.10) / 0.5)
      yr = [0.0045 * min(1.0, (t + 0.10 + tt) / 0.5) * v for tt in MODEL_T_IDXS]
      ff.update(k_now, v, yr, 0.364, lane_centering_enabled=True)
      peak_364 = max(peak_364, abs(ff.last_total_ff))
    self.assertGreater(peak_364, 0.00002)

    # 2. LatCtlLim_D_Stat == 1 (LimitClose) on Lightning must NOT hard-freeze path_angle at >= 0.15 rad!
    ctrl = _make_ctrl(CAR.FORD_F_150_LIGHTNING_MK1, measured_fn=lambda _cs: 0.0085)
    ctrl.autotuner = None
    ctrl.shared.path_angle_last = 0.16
    ctrl.recovery_ramp_frames_left = 4
    cs_lim1 = SimpleNamespace(
      out=structs.CarState.new_message(
        vEgo=18.0, vEgoRaw=18.0, yawRate=-0.0085 * 18.0, steeringAngleDeg=-40.0,
        steeringTorque=0.1, steeringPressed=False, canValid=True,
      ).as_reader(),
      eps_current_amps=42.0, eps_module_stat=2, eps_voltage_v=14.5, la_act_deny=False,
      lat_ctl_telemetry_seen=True, lat_ctl_ste_stat=2, lat_ctl_lim_stat=1, chassis_drive_mode=0,
    )
    cc_crv = structs.CarControl.new_message(enabled=True, latActive=True)
    cc_crv.actuators.curvature = 0.0105  # demands ~0.205 rad (> 0.16)
    res = ctrl.update_angle_strategy(cc_crv.as_reader(), cs_lim1, cc_crv.as_reader().actuators)
    self.assertGreater(res.path_angle, 0.175)
    self.assertEqual(res.ramp_type, 2)  # CAN-FD always uses proven ramp_type=2 (Fast), never CD6 ramp_type=3


if __name__ == "__main__":
  unittest.main()
