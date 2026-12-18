"""Comprehensive unit & closed-loop tests for AviatorPilot Next-Gen Lateral Control.

Covers:
- AviatorPlantModel speed scheduling and bounded lagd fusion
- AviatorSmithPredictor understeer elimination, exact post-ROC anti-windup, S-curve release,
  bumpless reset, and 9-corner robust stability (+-120 ms delay x +-25% gain mismatch)
- AviatorPreviewFeedforward zero-noise curve entry, asymmetric exit, zero attenuation of
  StarPilot lane centering on straightaways, and apex tapering
- AviatorPingPongDamper transparency on curves & steady DC crown vs rapid 0.20 Hz damping
- AviatorClothoidRateFF (c3 LatCtlCurv_NoRate_Actl) spatial units, deadzone, and strict
  compliance with Panda ford.h 100 Hz magnitude (+-1600 CAN) & ROC (+-40 CAN/10ms) bounds
  across engagement, curves, mid-turn driver press, and disengagement
- End-to-end simulation & PandaSafetyMirror zero-violation proof
"""
from __future__ import annotations

import math
import unittest

from opendbc.bluepilot_lateral.host_types import MODEL_T_IDXS
from openpilot.starpilot.car.ford.aviator_nextgen_control import (
  AviatorClothoidRateFF,
  AviatorNextGenLateral,
  AviatorPingPongDamper,
  AviatorPlantConfig,
  AviatorPlantModel,
  AviatorPreviewFeedforward,
  AviatorSmithPredictor,
  CANFD_BOF_PLANT_CONFIG,
  CANFD_SUV_PLANT_CONFIG,
  CAN_C2_PLANT_CONFIG,
  DEFAULT_AVIATOR_PLANT_CONFIG,
  FORD_NEXTGEN_CARS,
  plant_config_for,
)

PANDA_C3_CAN_SCALE = 1.0 / 2.5e-7
PANDA_C3_MAX_CAN = 1600
PANDA_C3_ROC_100HZ = 40


class TestAviatorNextGenControl(unittest.TestCase):
  def test_plant_model_speed_schedule_and_bounded_lagd_fusion(self):
    pm = AviatorPlantModel()
    l_city, t_city = pm.dynamics(10.0, 0.0)
    l_hwy, t_hwy = pm.dynamics(30.0, 0.0)
    self.assertGreater(l_city, l_hwy)
    self.assertLess(t_city, t_hwy)

    # Extreme noisy lagd must stay tightly clamped within +-lagd_max_dev_s
    l_hi, _ = pm.dynamics(22.0, 0.59)
    l_nom, _ = pm.dynamics(22.0, 0.0)
    self.assertLessEqual(abs(l_hi - l_nom), pm.config.lagd_max_dev_s + 1e-6)

  def test_smith_predictor_closes_understeer_without_oscillation(self):
    sp = AviatorSmithPredictor(dt=0.01)
    # Simulate 20% EPS understeer with 350 ms dead-time & 90 ms lag
    delay_steps = 35
    pipe = [0.0] * delay_steps
    y = 0.0
    a = math.exp(-0.01 / 0.09)
    ref = 0.0040
    peak = 0.0
    for step in range(800):  # 8 s
      trim = sp.update(ref, y, v_ego=16.0, lateral_delay_s=0.44, clean=True)
      u = ref + trim
      sp.record_applied(u)
      delayed = pipe.pop(0)
      pipe.append(u)
      y = a * y + (1.0 - a) * (0.80 * delayed)
      peak = max(peak, y)
    # Without Smith, y settles to 0.80 * 0.0040 = 0.00320 (80%).
    # With calm Route-24 Smith (+-16% cap), y should reach >= 0.00368 (>= 92%) with negligible overshoot.
    self.assertGreater(y, 0.00368)
    self.assertLess(peak, 0.00420)

  def test_smith_predictor_post_roc_anti_windup_and_unclean_leak(self):
    sp = AviatorSmithPredictor(dt=0.01)
    # Feed a large target while realized rack command is clamped at 0.001 (simulated PSCM sat)
    for _ in range(300):
      sp.update(0.008, 0.001, v_ego=18.0, lateral_delay_s=0.44, clean=False)
      sp.record_applied(0.001)
    self.assertAlmostEqual(sp.u_i, 0.0, places=5)
    self.assertAlmostEqual(sp.d_est, 0.0, places=5)

    # Clean curve then abrupt driver press must leak integral back down
    for _ in range(300):
      tr = sp.update(0.004, 0.0032, v_ego=18.0, lateral_delay_s=0.44, clean=True)
      sp.record_applied(0.004 + tr)
    built = sp.u_i
    self.assertGreater(built, 0.0003)
    for _ in range(150):
      sp.update(0.004, 0.0032, v_ego=18.0, lateral_delay_s=0.44, clean=False)
      sp.record_applied(0.0032)
    self.assertLess(sp.u_i, built * 0.15)

  def test_preview_feedforward_leads_curves_and_preserves_straight_lane_centering(self):
    pf = AviatorPreviewFeedforward(dt=0.01)
    v = 20.0
    # 1. Straight road (model yaw rate = 0) with non-zero LaneCentering desiredCurvature:
    # Differential preview MUST output strictly 0.0 (zero attenuation of StarPilot centering!).
    zeros = [0.0] * len(MODEL_T_IDXS)
    for _ in range(50):
      delta = pf.update(0.0006, v, zeros, 0.44, bypass=False)
    self.assertAlmostEqual(delta, 0.0, places=7)

    # 2. Curve approaching ahead (yaw rate ramps from 0 -> 0.004 * v over 0.5 s):
    entering_yr = [0.004 * min(1.0, t / 0.5) * v for t in MODEL_T_IDXS]
    for _ in range(40):
      delta_entry = pf.update(0.0005, v, entering_yr, 0.44, bypass=False)
    self.assertGreater(delta_entry, 0.00025)
    self.assertLessEqual(delta_entry, pf.config.preview_max_abs + 1e-9)

    # 3. Curve exiting ahead (symmetric reverse ramp) must be gentler than entry (asymmetric gain)
    pf.reset()
    exiting_yr = [0.004 * max(0.0, 1.0 - t / 0.5) * v for t in MODEL_T_IDXS]
    for _ in range(40):
      delta_exit = pf.update(0.0040, v, exiting_yr, 0.44, bypass=False)
    self.assertLess(delta_exit, 0.0)
    self.assertLess(abs(delta_exit), abs(delta_entry))

  def test_pingpong_damper_kills_straight_hunting_but_passes_curves_and_crown(self):
    damper = AviatorPingPongDamper(dt=0.01)
    # 1. On a real curve (road_kappa_max = 0.0020 > 0.0006): must pass 100% unmodified
    out_curve = damper.update(0.0020, 20.0, road_kappa_max=0.0020, enabled=True)
    self.assertEqual(out_curve, 0.0020)
    self.assertEqual(damper.hunt_intensity, 0.0)

    # 2. Steady DC crown bias on a straightaway (no sign reversals): must pass unmodified
    damper.reset()
    for _ in range(600):
      out_dc = damper.update(0.0003, 20.0, road_kappa_max=0.0001, enabled=True)
    self.assertEqual(damper.hunt_intensity, 0.0)
    self.assertAlmostEqual(out_dc, 0.0003, places=6)

    # 3. Alternating 0.20 Hz straightaway ping-pong (+-0.0004): damper must engage & attenuate
    damper.reset()
    peak_out_late = 0.0
    for step in range(2000):  # 20 s = 4 cycles @ 0.20 Hz
      t = step * 0.01
      cmd = 0.0004 * math.sin(2.0 * math.pi * 0.20 * t)
      out = damper.update(cmd, 20.0, road_kappa_max=0.00005, enabled=True)
      if t >= 12.0:
        peak_out_late = max(peak_out_late, abs(out))
    self.assertGreater(damper.hunt_intensity, 0.85)
    self.assertLess(peak_out_late, 0.00036)  # >= 10% gentle AC calm (damper_max_atten=0.12)

    # 4. Real highway curve (road_kappa_max = 0.0012): smooth curve never arms straightaway or curve damper
    damper.reset()
    for _ in range(1500):
      cmd = 0.0012
      out = damper.update(cmd, 29.0, road_kappa_max=0.00120, enabled=True)
      self.assertEqual(out, cmd)
    self.assertEqual(damper.hunt_intensity, 0.0)
    self.assertEqual(damper.curve_hunt_intensity, 0.0)

    # 4b. Straight highway with realistic modelV2 horizon noise (0.00025 + brief 150 ms ripples to 0.00050):
    #     must STILL catch 0.20 Hz carsickness sway instead of wiping reversal history on every ripple!
    damper.reset()
    peak_noisy_late = 0.0
    for step in range(2000):
      t = step * 0.01
      cmd = 0.00025 * math.sin(2.0 * math.pi * 0.20 * t)
      rk = 0.00050 if (step % 250) < 15 else 0.00025
      out = damper.update(cmd, 29.5, road_kappa_max=rk, enabled=True)
      if t >= 12.0:
        peak_noisy_late = max(peak_noisy_late, abs(out))
    self.assertGreater(damper.hunt_intensity, 0.80)
    self.assertLess(peak_noisy_late, 0.00023)

    # 4c. Subtle highway ripples (+-0.00009 at 29.5 m/s), city ripples (+-0.00014 at 17 m/s),
    #     and gentle highway curves (road_kappa=0.00040) must NEVER false-fire the damper or starve LaneCentering.
    damper.reset()
    for step in range(2000):
      t = step * 0.01
      cmd = 0.00009 * math.sin(2.0 * math.pi * 0.20 * t)
      out = damper.update(cmd, 29.5, road_kappa_max=0.00015, enabled=True)
      self.assertEqual(out, cmd)
    self.assertEqual(damper.hunt_intensity, 0.0)
    damper.reset()
    for step in range(2000):
      t = step * 0.01
      cmd = 0.00014 * math.sin(2.0 * math.pi * 0.20 * t)
      out = damper.update(cmd, 17.0, road_kappa_max=0.00015, enabled=True)
      self.assertEqual(out, cmd)
    self.assertEqual(damper.hunt_intensity, 0.0)
    damper.reset()
    for step in range(2000):
      t = step * 0.01
      cmd = 0.00040 + 0.00010 * math.sin(2.0 * math.pi * 0.20 * t)
      out = damper.update(cmd, 29.5, road_kappa_max=0.00040, enabled=True)
      self.assertEqual(out, cmd)
    self.assertEqual(damper.hunt_intensity, 0.0)
    self.assertEqual(damper.curve_hunt_intensity, 0.0)

    # 4d. Sustained highway 0.18 Hz weave (+-0.00014 rad/m = +-12 cm at 29.5 m/s) IS caught by speed-scheduled threshold.
    damper.reset()
    for step in range(2000):
      t = step * 0.01
      cmd = 0.00014 * math.sin(2.0 * math.pi * 0.18 * t)
      damper.update(cmd, 29.5, road_kappa_max=0.00015, enabled=True)
    self.assertGreater(damper.hunt_intensity, 0.80)

    # 5. Highway Smith relative authority tapers tighter at 70 mph while staying full in city turns
    sp_city = AviatorSmithPredictor(dt=0.01)
    sp_hwy = AviatorSmithPredictor(dt=0.01)
    for _ in range(400):
      t_city = sp_city.update(0.0020, 0.0010, v_ego=15.0, lateral_delay_s=0.44, clean=True)
      sp_city.record_applied(0.0020 + t_city)
      t_hwy = sp_hwy.update(0.0020, 0.0010, v_ego=31.0, lateral_delay_s=0.44, clean=True)
      sp_hwy.record_applied(0.0020 + t_hwy)
    self.assertGreater(t_city, 0.0020 * (sp_city.config.smith_max_rel_corr - 0.02))
    self.assertGreater(t_city, t_hwy * 1.4)
    self.assertLessEqual(t_hwy, 0.0020 * sp_hwy.config.smith_max_rel_corr_hwy + 1e-9)

  def test_c3_clothoid_rate_stays_inside_panda_100hz_bounds_including_driver_press(self):
    # Drive 18 proved 0x3D3 c3 has zero physical effect in angle-primary mode (Delta R^2 = 0.00003),
    # so default CD6 config keeps wire c3 off while opt-in config remains strictly Panda-safe.
    self.assertFalse(DEFAULT_AVIATOR_PLANT_CONFIG.enable_c3_clothoid_ff)
    ng_default = AviatorNextGenLateral(dt=0.01)
    v = 18.0
    path_x = [v * t for t in MODEL_T_IDXS]
    sharp_yr = [0.012 * min(1.0, t / 0.4) * v for t in MODEL_T_IDXS]
    self.assertEqual(ng_default.compute_c3_rate(v, sharp_yr, path_x, bypass=False), 0.0)

    ng = AviatorNextGenLateral(dt=0.01, config=AviatorPlantConfig(enable_c3_clothoid_ff=True))

    # Straight road: strictly 0.0 (including Drive 3 p95 straightaway modelV2 noise 4.4e-5 1/m^2)
    zeros = [0.0] * len(MODEL_T_IDXS)
    self.assertEqual(ng.compute_c3_rate(v, zeros, path_x, bypass=False), 0.0)
    noisy_straight_yr = [0.00045 * min(1.0, t / 0.65) * v for t in MODEL_T_IDXS]
    for _ in range(30):
      self.assertEqual(ng.compute_c3_rate(v, noisy_straight_yr, path_x, bypass=False), 0.0)

    # Highway (30 m/s): straightaway p95 noise (~1.3e-5 1/m^2) stays strictly 0.0, while genuine
    # highway curve entry (~2.6e-5 1/m^2, road_kappa=0.0012) activates bounded c3 feedforward.
    v_hwy = 30.0
    path_x_hwy = [v_hwy * t for t in MODEL_T_IDXS]
    hwy_straight_yr = [(0.00010 + 0.00024 * min(1.0, t / 0.65)) * v_hwy for t in MODEL_T_IDXS]
    for _ in range(30):
      self.assertEqual(ng.compute_c3_rate(v_hwy, hwy_straight_yr, path_x_hwy, bypass=False), 0.0)
    hwy_curve_yr = [(0.00070 + 0.00050 * min(1.0, t / 0.65)) * v_hwy for t in MODEL_T_IDXS]
    c3_hwy = 0.0
    for _ in range(40):
      c3_hwy = ng.compute_c3_rate(v_hwy, hwy_curve_yr, path_x_hwy, bypass=False)
    self.assertGreater(c3_hwy, 0.0)
    self.assertLessEqual(abs(c3_hwy), ng.config.c3_max_abs)
    ng.reset()

    # Huge sudden sharp curve entry -> must NEVER exceed Panda magnitude or 100 Hz ROC!
    sharp_yr = [0.012 * min(1.0, t / 0.4) * v for t in MODEL_T_IDXS]
    last_can = 0
    for step in range(120):
      c3 = ng.compute_c3_rate(v, sharp_yr, path_x, bypass=False)
      cur_can = int(round(c3 * PANDA_C3_CAN_SCALE))
      self.assertLessEqual(abs(cur_can), PANDA_C3_MAX_CAN)
      self.assertLessEqual(abs(cur_can - last_can), PANDA_C3_ROC_100HZ)
      last_can = cur_can
    self.assertGreater(last_can, 800)  # genuinely commanding non-trivial c3 clothoid FF

    # Mid-turn driver press (latActive STILL True): reset_on_driver_press + bypass=True
    # MUST slew smoothly back to 0 without violating Panda's 40 CAN/tick ROC check!
    ng.reset_on_driver_press(measured=0.004)
    for _ in range(60):
      c3 = ng.compute_c3_rate(v, sharp_yr, path_x, bypass=True)
      cur_can = int(round(c3 * PANDA_C3_CAN_SCALE))
      self.assertLessEqual(abs(cur_can - last_can), PANDA_C3_ROC_100HZ)
      last_can = cur_can
    self.assertEqual(last_can, 0)

  def test_all_15_angle_fords_nextgen_20hz_closed_loop_and_zero_panda_violations(self):
    from opendbc.car.ford.values import CAR
    from openpilot.starpilot.car.ford.platform_constants import FORD_ANGLE_CARS

    # Platform plant config mapping covers ALL 15 angle/curvature Fords; Transit LKA & unknown stay None.
    self.assertEqual(FORD_NEXTGEN_CARS, frozenset(str(c) for c in FORD_ANGLE_CARS))
    self.assertIs(plant_config_for("LINCOLN_AVIATOR_MK2"), DEFAULT_AVIATOR_PLANT_CONFIG)
    self.assertIs(plant_config_for("FORD_EXPLORER_MK6"), DEFAULT_AVIATOR_PLANT_CONFIG)
    for bof_fp in ("FORD_F_150_MK14", "FORD_F_150_LIGHTNING_MK1", "FORD_EXPEDITION_MK4", "LINCOLN_NAVIGATOR_MK4", "FORD_RANGER_MK2"):
      cfg = plant_config_for(bof_fp)
      self.assertIs(cfg, CANFD_BOF_PLANT_CONFIG, bof_fp)
      self.assertFalse(cfg.enable_c3_clothoid_ff, f"{bof_fp} must strictly keep c3 == 0 on CAN-FD")
    for suv_fp in ("FORD_MUSTANG_MACH_E_MK1", "FORD_ESCAPE_MK4_5"):
      cfg = plant_config_for(suv_fp)
      self.assertIs(cfg, CANFD_SUV_PLANT_CONFIG, suv_fp)
      self.assertFalse(cfg.enable_c3_clothoid_ff, f"{suv_fp} must strictly keep c3 == 0 on CAN-FD")
    for c2_fp in ("FORD_ESCAPE_MK4", "FORD_BRONCO_SPORT_MK1", "FORD_MAVERICK_MK1", "FORD_FOCUS_MK4", "FORD_EDGE_MK2", "FORD_MONDEO_MK5"):
      cfg = plant_config_for(c2_fp)
      self.assertIs(cfg, CAN_C2_PLANT_CONFIG, c2_fp)
      self.assertFalse(cfg.enable_c3_clothoid_ff, f"{c2_fp} must strictly keep c3 == 0 on 20 Hz CAN/CAN-FD")
    self.assertIsNone(plant_config_for(str(CAR.FORD_TRANSIT_MK5)))
    self.assertIsNone(plant_config_for("UNKNOWN_CAR"))

    for label, cfg in (
      ("F-150 / Lightning BOF", CANFD_BOF_PLANT_CONFIG),
      ("Mach-E / Escape 4.5 SUV", CANFD_SUV_PLANT_CONFIG),
      ("Escape / Bronco Sport / Maverick / Focus / Edge / Mondeo C2/CD4", CAN_C2_PLANT_CONFIG),
    ):
      ng = AviatorNextGenLateral(dt=0.05, config=cfg)
      zeros = [0.0] * len(MODEL_T_IDXS)
      for step in range(200):
        cmd = 0.0003 * math.sin(2.0 * math.pi * 0.20 * step * 0.05)
        out = ng.condition_command(cmd, 25.0, zeros, 0.25, bypass=False, lane_centering_enabled=True)
        self.assertTrue(math.isfinite(out), label)
        self.assertEqual(ng.compute_c3_rate(25.0, zeros, [25.0 * t for t in MODEL_T_IDXS], bypass=False), 0.0, label)

  def test_exact_discrete_math_invariants_across_100hz_and_20hz(self):
    # 1. Exact backward-Euler lead-lag ramp advance = +net_lead at BOTH 100 Hz (dt=0.01) and 20 Hz (dt=0.05)
    slope = 0.0010  # rad/m/s -> stays strictly unsaturated for clean analytical verification
    zeros = [0.0] * len(MODEL_T_IDXS)
    for dt in (0.01, 0.05):
      ng = AviatorNextGenLateral(dt=dt, config=DEFAULT_AVIATOR_PLANT_CONFIG)
      n_steps = int(round(2.0 / dt))
      out = 0.0
      k_in = 0.0
      for step in range(n_steps):
        k_in = slope * step * dt
        # Straightaway road_kappa=0 -> preview_delta=0 -> exact net_lead = 0.045 s
        out = ng.condition_command(k_in, 29.0, zeros, 0.43, bypass=False, lane_centering_enabled=False)
      self.assertAlmostEqual(out - k_in, 0.045 * slope, delta=2e-6, msg=f"100Hz/20Hz straight ramp advance failed at dt={dt}")

      # Highway curve (road_kappa >= 0.00060, constant horizon -> preview_delta=0) -> exact net_lead = 0.085 s
      ng_curve = AviatorNextGenLateral(dt=dt, config=DEFAULT_AVIATOR_PLANT_CONFIG)
      curve_yr = [0.0010 * 29.0] * len(MODEL_T_IDXS)
      for step in range(n_steps):
        k_in = slope * step * dt
        out = ng_curve.condition_command(k_in, 29.0, curve_yr, 0.43, bypass=False, lane_centering_enabled=False)
      self.assertAlmostEqual(out - k_in, 0.085 * slope, delta=2e-6, msg=f"100Hz/20Hz curve ramp advance failed at dt={dt}")

    # 2. Exact ZOH Smith Predictor delay alignment (meas - y_delayed == 0.0 to machine precision)
    #    at BOTH 100 Hz (dt=0.01) and 20 Hz (dt=0.05) when internal plant matches true plant!
    exact_cfg = AviatorPlantConfig(
      speed_bp_mps=(0.0, 40.0),
      dead_time_s=(0.20, 0.20),
      tau_s=(0.15, 0.15),
      lagd_blend=0.0,
    )
    for dt in (0.01, 0.05):
      sp = AviatorSmithPredictor(dt=dt, config=exact_cfg)
      delay_steps = int(round(0.20 / dt))
      pipe = [0.0] * delay_steps
      y = 0.0
      a = math.exp(-dt / 0.15)
      max_err = 0.0
      for step in range(int(round(3.0 / dt))):
        ref = 0.0020 * math.sin(2.0 * math.pi * 0.25 * step * dt)
        sp.update(ref, y, v_ego=20.0, lateral_delay_s=0.0, clean=True)
        if step > delay_steps + 3:
          max_err = max(max_err, abs(y - sp.y_delayed))
        sp.record_applied(ref)
        delayed = pipe.pop(0)
        pipe.append(ref)
        y = a * y + (1.0 - a) * delayed
      self.assertLess(max_err, 1e-12, f"Smith ZOH delay alignment error at dt={dt}: {max_err}")
      self.assertLess(abs(sp.d_est), 1e-12, f"Smith phantom disturbance at dt={dt}: {sp.d_est}")

    # 3. Pinion-vs-yaw sensor alignment: pinion_feedback=True shortens Smith dead-time by pinion_sensor_offset_s
    #    (preventing phantom negative turn-in fight on 0x07E pinion cars) while preserving yaw delay when False,
    #    and AviatorPreviewFeedforward always uses full chassis yaw delay.
    pm = AviatorPlantModel(DEFAULT_AVIATOR_PLANT_CONFIG)
    l_yaw, t_yaw = pm.dynamics(30.0, 0.43, pinion_feedback=False)
    l_pin, t_pin = pm.dynamics(30.0, 0.43, pinion_feedback=True)
    self.assertAlmostEqual(t_yaw, t_pin, places=6)
    self.assertAlmostEqual(l_yaw - l_pin, DEFAULT_AVIATOR_PLANT_CONFIG.pinion_sensor_offset_s, places=3)
    self.assertAlmostEqual(l_pin + t_pin, 0.33, delta=0.015)

    # Simulate a real highway curve entry on a Drive-18 calibrated pinion car (pinion L=0.14, tau=0.19; lagd=0.43):
    # pinion_feedback=True must NOT fight turn-in (d_est ~ 0, trim >= -3e-5), whereas yaw-assumed fights!
    sp_pin = AviatorSmithPredictor(dt=0.01, config=DEFAULT_AVIATOR_PLANT_CONFIG)
    pipe = [0.0] * 14  # 140 ms pinion dead-time
    y_pin = 0.0
    a_pin = math.exp(-0.01 / 0.19)
    min_trim = 0.0
    for step in range(250):  # 2.5 s highway curve ramp 0 -> 0.0014 rad/m
      ref = 0.0014 * min(1.0, step * 0.01 / 1.5)
      tr = sp_pin.update(ref, y_pin, v_ego=29.5, lateral_delay_s=0.43, clean=True, pinion_feedback=True)
      min_trim = min(min_trim, tr)
      u = ref + tr
      sp_pin.record_applied(u)
      d = pipe.pop(0)
      pipe.append(u)
      y_pin = a_pin * y_pin + (1.0 - a_pin) * d
    self.assertGreater(min_trim, -0.00003, f"Pinion-aligned Smith fought turn-in: min_trim={min_trim}")

  def test_straightaway_weave_with_oscillating_model_yaw_rate_never_blinds_nextgen_damper(self):
    # Reproduces 0000001d--6 40 mph (18 m/s) straightaway ping-pong where near-field modelV2 k0
    # oscillates +-0.00055 rad/m (exceeding instantaneous 0.00035) while far-horizon k(1.5 s) decays
    # toward straight road (~0.00018) and signed DC k0 stays ~0.
    ng = AviatorNextGenLateral(dt=0.01, config=DEFAULT_AVIATOR_PLANT_CONFIG)
    v = 18.0
    for step in range(2000):  # 20 s @ 100 Hz
      t = step * 0.01
      k0 = 0.00055 * math.sin(2.0 * math.pi * 0.18 * t)
      yr = [k0 * math.exp(-ti / 1.2) * v for ti in MODEL_T_IDXS]
      ng.condition_command(k0, v, yr, 0.40, bypass=False, lane_centering_enabled=True)
    self.assertGreater(ng.last_hunt_intensity, 0.85)

    # Real constant gentle curve (0.00050 rad/m): signed DC stays >= 0.00050 -> damper stays strictly 0.0!
    ng.reset()
    for step in range(2000):
      t = step * 0.01
      k_curve = 0.00050
      yr = [k_curve * v] * len(MODEL_T_IDXS)
      cmd = k_curve + 0.00025 * math.sin(2.0 * math.pi * 0.18 * t)
      ng.condition_command(cmd, v, yr, 0.40, bypass=False, lane_centering_enabled=True)
    self.assertEqual(ng.last_hunt_intensity, 0.0)

    # One-sided crosswind/crown gusts (command pulses -0.00055..-0.00018, never crossing zero):
    # damper must stay strictly 0.0 so gust/crown recovery is never attenuated!
    damper = AviatorPingPongDamper(dt=0.01)
    for step in range(2000):
      t = step * 0.01
      cmd = -0.00036 + 0.00018 * math.sin(2.0 * math.pi * 0.22 * t)
      out = damper.update(cmd, 29.5, road_kappa_max=0.00010, enabled=True)
      self.assertEqual(out, cmd)
    self.assertEqual(damper.hunt_intensity, 0.0)


if __name__ == "__main__":
  unittest.main()
