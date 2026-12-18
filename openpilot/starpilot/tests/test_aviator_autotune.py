"""Unit tests for Lincoln Aviator continuous online angle auto-tuner and Galaxy compatibility."""
import math
import unittest

from openpilot.starpilot.car.ford.aviator_autotune import (
  AUTOTUNE_KEYS,
  KEY_HIGH_DAMPENING,
  KEY_HIGH_SPEED,
  KEY_LANE_CHANGE,
  KEY_LANE_STRENGTH,
  KEY_LOW_SPEED,
  SPECS,
  STEER_DT,
  AviatorAngleAutoTuner,
  snap_to_step,
)


def _feed(tuner: AviatorAngleAutoTuner, *, seconds: float, v_ego: float, cmd_fn, meas_fn,
          delay_s: float = 0.25, lane_change: bool = False, dt: float = STEER_DT, **overrides):
  steps = int(round(seconds / dt))
  for i in range(steps):
    t = i * dt
    cmd = cmd_fn(t)
    meas = meas_fn(t)
    kwargs = dict(
      dt=dt,
      lat_active=True,
      v_ego=v_ego,
      kappa_cmd=cmd,
      measured_curvature=meas,
      lateral_delay_s=delay_s,
      steering_pressed=False,
      steering_torque=0.1,
      human_turn=False,
      stall_blip=False,
      pscm_lim=0,
      hard_sat=False,
      angle_rate_limited=False,
      deviation_limited=False,
      lane_change=lane_change,
      eps_current_amps=2.0,
      chassis_drive_mode=0,
    )
    kwargs.update(overrides)
    tuner.observe(**kwargs)


class AviatorAutoTuneTest(unittest.TestCase):
  def test_snap_to_step_matches_galaxy_grid(self):
    for key, spec in SPECS.items():
      origin = spec.ui_min if spec.grid_origin is None else spec.grid_origin
      for probe in (spec.auto_min - 0.5, spec.auto_min, spec.default, 1.037, 1.124, spec.auto_max, spec.auto_max + 0.5):
        snapped = snap_to_step(probe, spec, clamp_auto=True)
        self.assertGreaterEqual(snapped, spec.auto_min - 1e-9, key)
        self.assertLessEqual(snapped, spec.auto_max + 1e-9, key)
        steps = (snapped - origin) / spec.step
        self.assertTrue(math.isclose(steps, round(steps), rel_tol=0, abs_tol=1e-7), (key, snapped))

  def test_low_speed_understeer_adapts_upward_and_persists(self):
    tuner = AviatorAngleAutoTuner()
    # Car achieves only 80% of requested curvature in a 14 m/s curve -> should nudge UP.
    _feed(tuner, seconds=5.5, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.0032)
    self.assertGreater(tuner.get_targets()[KEY_LOW_SPEED], 1.0)
    self.assertEqual(tuner.get_targets()[KEY_HIGH_SPEED], 1.0)
    pending = tuner.consume_pending_writes()
    self.assertIn(KEY_LOW_SPEED, pending)
    old_val, new_val = pending[KEY_LOW_SPEED]
    self.assertEqual(old_val, 1.0)
    self.assertEqual(new_val, tuner.get_targets()[KEY_LOW_SPEED])

  def test_high_speed_oversteer_adapts_downward(self):
    tuner = AviatorAngleAutoTuner()
    # Car overshoots requested highway curve by 20% -> should nudge DOWN.
    _feed(tuner, seconds=5.5, v_ego=28.0, cmd_fn=lambda _: 0.002, meas_fn=lambda _: 0.0024)
    self.assertLess(tuner.get_targets()[KEY_HIGH_SPEED], 1.0)
    self.assertEqual(tuner.get_targets()[KEY_LOW_SPEED], 1.0)

  def test_highway_ping_pong_oscillation_reduces_dampening(self):
    tuner = AviatorAngleAutoTuner()
    # 0.75 Hz oscillating tracking error on straight highway -> should step dampening DOWN.
    _feed(
      tuner,
      seconds=6.0,
      v_ego=30.0,
      cmd_fn=lambda _: 0.0003,
      meas_fn=lambda t: 0.0003 + 0.00025 * math.sin(2.0 * math.pi * 0.75 * t),
    )
    self.assertLess(tuner.get_targets()[KEY_HIGH_DAMPENING], 1.0)

    # Phase-lagged 0.20 Hz straightaway over-gain (1.20x amplitude with 200 ms extra lag)
    # MUST step FordHighSpeedDampening_ang DOWN, never UP!
    tuner_lag = AviatorAngleAutoTuner()
    _feed(
      tuner_lag,
      seconds=14.0,
      v_ego=29.5,
      delay_s=0.24,
      cmd_fn=lambda t: 0.00030 * math.sin(2.0 * math.pi * 0.20 * t),
      meas_fn=lambda t: 1.20 * 0.00030 * math.sin(2.0 * math.pi * 0.20 * (t - 0.44)),
    )
    self.assertLess(tuner_lag.get_targets()[KEY_HIGH_DAMPENING], 1.0)

    # Even when AviatorPingPongDamper is actively damping (damper_active=True), auto-tune must
    # NOT be blinded: severe phase-lagged 0.25 Hz hunting (+420 ms excess lag beyond FOPDT -> ~38 deg
    # phase error) still fires oscillation backoff while open-loop gain-ratio increases stay paused.
    tuner_damp = AviatorAngleAutoTuner({KEY_LANE_STRENGTH: 1.50})
    _feed(
      tuner_damp,
      seconds=14.0,
      v_ego=29.5,
      delay_s=0.16,
      cmd_fn=lambda t: 0.00035 * math.sin(2.0 * math.pi * 0.25 * t),
      meas_fn=lambda t: 0.00035 * math.sin(2.0 * math.pi * 0.25 * (t - 0.75)),
      damper_active=True,
      lane_centering_enabled=True,
      lane_error_m=0.0,
    )
    self.assertLess(tuner_damp.get_targets()[KEY_HIGH_DAMPENING], 1.0)
    self.assertEqual(tuner_damp.get_last_reason(KEY_HIGH_DAMPENING), "oscillation")
    # And steady understeer while damper_active=True must NOT ratchet dampening upward.
    tuner_damp_up = AviatorAngleAutoTuner()
    _feed(
      tuner_damp_up,
      seconds=6.0,
      v_ego=29.5,
      delay_s=0.24,
      cmd_fn=lambda _: 0.00040,
      meas_fn=lambda _: 0.00028,
      damper_active=True,
    )
    self.assertEqual(tuner_damp_up.get_targets()[KEY_HIGH_DAMPENING], 1.0)

  def test_lane_change_understeer_adapts_on_0_05_grid(self):
    tuner = AviatorAngleAutoTuner()
    _feed(tuner, seconds=4.0, v_ego=24.0, cmd_fn=lambda _: 0.0012, meas_fn=lambda _: 0.0009, lane_change=True)
    target = tuner.get_targets()[KEY_LANE_CHANGE]
    self.assertEqual(target, 1.05)
    # Oversteer during lane change must never pull auto-tune below 1.00 (no stalled lane changes).
    tuner_over = AviatorAngleAutoTuner()
    _feed(tuner_over, seconds=4.0, v_ego=24.0, cmd_fn=lambda _: 0.0012, meas_fn=lambda _: 0.0016, lane_change=True)
    self.assertGreaterEqual(tuner_over.get_targets()[KEY_LANE_CHANGE], 1.0)

  def test_anti_windup_blocks_learning_under_saturation_and_override(self):
    for flag in (
      {"pscm_lim": 1},
      {"hard_sat": True},
      {"angle_rate_limited": True},
      {"deviation_limited": True},
      {"steering_pressed": True},
      {"steering_torque": 1.5},
      {"lat_active": False},
    ):
      tuner = AviatorAngleAutoTuner()
      _feed(tuner, seconds=5.0, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.002, **flag)
      for key in AUTOTUNE_KEYS:
        self.assertEqual(tuner.get_targets()[key], SPECS[key].default, flag)
      self.assertEqual(tuner.consume_pending_writes(), {}, flag)

  def test_manual_galaxy_override_wins_and_starts_grace_period(self):
    tuner = AviatorAngleAutoTuner()
    _feed(tuner, seconds=5.5, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.003)
    self.assertGreater(tuner.get_targets()[KEY_LOW_SPEED], 1.0)
    # User sets slider to 0.92 in Galaxy -> tuner adopts 0.92 immediately and clears pending writes.
    tuner.sync_saved({KEY_LOW_SPEED: 0.92})
    self.assertEqual(tuner.get_targets()[KEY_LOW_SPEED], 0.92)
    self.assertEqual(tuner.get_factor(KEY_LOW_SPEED), 0.92)
    self.assertEqual(tuner.consume_pending_writes(), {})
    # During 60 s grace period, further understeer does not overwrite user's slider.
    _feed(tuner, seconds=10.0, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.003)
    self.assertEqual(tuner.get_targets()[KEY_LOW_SPEED], 0.92)

  def test_auto_learn_off_locks_all_sliders(self):
    tuner = AviatorAngleAutoTuner()
    tuner.set_enabled(False)
    _feed(tuner, seconds=5.5, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.0025)
    self.assertEqual(tuner.get_targets()[KEY_LOW_SPEED], 1.0)
    self.assertEqual(tuner.consume_pending_writes(), {})

  def test_100hz_cadence_and_real_aviator_delay_matches_20hz(self):
    tuner_20 = AviatorAngleAutoTuner()
    tuner_100 = AviatorAngleAutoTuner()
    _feed(tuner_20, seconds=5.5, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.0032, delay_s=0.45, dt=0.05)
    _feed(tuner_100, seconds=5.5, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.0032, delay_s=0.45, dt=0.01)
    self.assertGreater(tuner_100.get_targets()[KEY_LOW_SPEED], 1.0)
    self.assertEqual(tuner_100.get_targets()[KEY_LOW_SPEED], tuner_20.get_targets()[KEY_LOW_SPEED])

  def test_high_eps_current_blocks_learning_anti_windup(self):
    tuner = AviatorAngleAutoTuner()
    _feed(tuner, seconds=5.0, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.0025,
          eps_current_amps=35.0, dt=0.01)
    self.assertEqual(tuner.get_targets()[KEY_LOW_SPEED], 1.0)
    self.assertEqual(tuner.consume_pending_writes(), {})

  def test_drive_mode_change_resets_episode_without_mixing(self):
    tuner = AviatorAngleAutoTuner()
    # 1.8 s in Conserve (2) — below 2.0 s bucket threshold after 1.5 s settle
    _feed(tuner, seconds=3.0, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.0025,
          chassis_drive_mode=2, dt=0.01)
    self.assertEqual(tuner.get_targets()[KEY_LOW_SPEED], 1.0)
    # Switch to Excite (3) for 1.8 s — episode resets so combined 3.6 s does NOT mix modes
    _feed(tuner, seconds=3.0, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.0025,
          chassis_drive_mode=3, dt=0.01)
    self.assertEqual(tuner.get_targets()[KEY_LOW_SPEED], 1.0)
    # Staying in Excite (3) for another 2.5 s cleanly adapts
    _feed(tuner, seconds=2.5, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.0025,
          chassis_drive_mode=3, dt=0.01)
    self.assertGreater(tuner.get_targets()[KEY_LOW_SPEED], 1.0)

  def test_load_initial_warm_loads_without_grace_period_and_logs_reason(self):
    tuner = AviatorAngleAutoTuner()
    tuner.load_initial({KEY_LOW_SPEED: 1.08})
    self.assertEqual(tuner.get_targets()[KEY_LOW_SPEED], 1.08)
    self.assertEqual(tuner.get_factor(KEY_LOW_SPEED), 1.08)
    self.assertEqual(tuner.consume_pending_writes(), {})
    # Immediate clean understeer adapts without waiting 60 s grace period
    _feed(tuner, seconds=5.5, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.0032, dt=0.01)
    self.assertGreater(tuner.get_targets()[KEY_LOW_SPEED], 1.08)
    self.assertTrue(tuner.get_last_reason(KEY_LOW_SPEED).startswith("gain_ratio="))

  def test_mark_persisted_survives_when_params_thread_is_sole_sync_owner(self):
    tuner = AviatorAngleAutoTuner()
    _feed(tuner, seconds=5.5, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.0032, dt=0.01)
    pending = tuner.consume_pending_writes()
    self.assertIn(KEY_LOW_SPEED, pending)
    _, new_val = pending[KEY_LOW_SPEED]
    tuner.mark_persisted(KEY_LOW_SPEED, new_val)
    # params_thread reads fresh disk right after commit -> matches new_val, no revert or grace
    tuner.sync_saved({KEY_LOW_SPEED: new_val})
    self.assertEqual(tuner.get_targets()[KEY_LOW_SPEED], new_val)
    self.assertEqual(tuner.consume_pending_writes(), {})

  def test_100hz_quantized_speed_steps_learn_cleanly_with_kalman_a_ego(self):
    tuner = AviatorAngleAutoTuner()
    # Simulate 50 Hz 0.03 m/s speed quantization on a 100 Hz tick (which used to look like 3.0 m/s^2!)
    for i in range(550):
      v = 14.0 + 0.03 * ((i // 2) % 2)
      tuner.observe(
        dt=0.01, lat_active=True, v_ego=v, a_ego=0.15, kappa_cmd=0.004, measured_curvature=0.0032,
        lateral_delay_s=0.45, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=3.0, chassis_drive_mode=1,
      )
    self.assertGreater(tuner.get_targets()[KEY_LOW_SPEED], 1.0)

  def test_eps_current_0xfff_sentinel_does_not_block_learning(self):
    tuner = AviatorAngleAutoTuner()
    _feed(tuner, seconds=5.5, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.0032,
          eps_current_amps=140.75, a_ego=0.1, dt=0.01)
    self.assertGreater(tuner.get_targets()[KEY_LOW_SPEED], 1.0)

  def test_lane_ping_pong_reduces_lane_centering_strength_on_galaxy_grid(self):
    tuner = AviatorAngleAutoTuner({KEY_LANE_STRENGTH: 1.65})
    # 0.4 Hz +/-0.18 m lane ping-pong on highway with LaneCentering enabled -> steps down -5% (1.65 -> 1.575)
    for i in range(900):
      t = i * 0.01
      err = 0.18 * math.sin(2.0 * math.pi * 0.4 * t)
      tuner.observe(
        dt=0.01, lat_active=True, v_ego=28.0, a_ego=0.0, kappa_cmd=0.0002, measured_curvature=0.0002,
        lateral_delay_s=0.42, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
        lane_centering_enabled=True, lane_error_m=err,
      )
    self.assertEqual(tuner.get_targets()[KEY_LANE_STRENGTH], 1.575)
    self.assertEqual(tuner.get_last_reason(KEY_LANE_STRENGTH), "lane_pingpong")
    self.assertIn(KEY_LANE_STRENGTH, tuner.consume_pending_writes())

  def test_lane_persistent_drift_boosts_lane_centering_strength(self):
    tuner = AviatorAngleAutoTuner({KEY_LANE_STRENGTH: 1.50})
    # Persistent +0.20 m one-side offset for 8 s with zero oscillation -> steps up +3% (1.50 -> 1.545)
    for i in range(850):
      tuner.observe(
        dt=0.01, lat_active=True, v_ego=28.0, a_ego=0.0, kappa_cmd=0.0002, measured_curvature=0.0002,
        lateral_delay_s=0.42, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
        lane_centering_enabled=True, lane_error_m=0.20,
      )
    self.assertEqual(tuner.get_targets()[KEY_LANE_STRENGTH], 1.545)
    self.assertTrue(tuner.get_last_reason(KEY_LANE_STRENGTH).startswith("lane_drift="))

  def test_lane_centering_disabled_never_touches_strength(self):
    tuner = AviatorAngleAutoTuner({KEY_LANE_STRENGTH: 1.65})
    for i in range(900):
      t = i * 0.01
      tuner.observe(
        dt=0.01, lat_active=True, v_ego=28.0, a_ego=0.0, kappa_cmd=0.0002, measured_curvature=0.0002,
        lateral_delay_s=0.42, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
        lane_centering_enabled=False, lane_error_m=0.20 * math.sin(2.0 * math.pi * 0.4 * t),
      )
    self.assertEqual(tuner.get_targets()[KEY_LANE_STRENGTH], 1.65)

  def test_slow_0_20hz_lane_ping_pong_with_brief_line_dropouts_reduces_strength(self):
    tuner = AviatorAngleAutoTuner({KEY_LANE_STRENGTH: 1.65})
    # Exact Drive 2 scenario: 0.20 Hz (5.0 s period) +/-11 cm hunting at 42 mph with brief 0.6 s dashed-line dropouts
    for i in range(300):  # 15 s at 20 Hz
      t = i * 0.05
      # 0.6 s dropout every 4 s (simulating dashed lane line dipping below prob gate)
      err = None if (2.5 <= (t % 4.0) <= 3.1) else 0.11 * math.sin(2.0 * math.pi * 0.20 * t)
      tuner.observe(
        dt=0.05, lat_active=True, v_ego=18.8, a_ego=0.0, kappa_cmd=0.0003, measured_curvature=0.0003,
        lateral_delay_s=0.42, steering_pressed=False, steering_torque=0.2, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
        lane_centering_enabled=True, lane_error_m=err,
      )
    self.assertEqual(tuner.get_targets()[KEY_LANE_STRENGTH], 1.575)
    self.assertEqual(tuner.get_last_reason(KEY_LANE_STRENGTH), "lane_pingpong")

  def test_prolonged_lane_dropout_clears_ping_pong_history(self):
    tuner = AviatorAngleAutoTuner({KEY_LANE_STRENGTH: 1.65})
    # 2 reversals before a 2.5 s dropout + 2 reversals after -> should NOT falsely combine into 4
    for i in range(160):  # 8 s settle + 2 reversals
      t = i * 0.05
      err = 0.12 * math.sin(2.0 * math.pi * 0.25 * t) if t < 6.0 else None
      tuner.observe(
        dt=0.05, lat_active=True, v_ego=18.8, a_ego=0.0, kappa_cmd=0.0002, measured_curvature=0.0002,
        lateral_delay_s=0.42, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
        lane_centering_enabled=True, lane_error_m=err,
      )
    for i in range(60):  # 3 s with only 2 half-cycles after prolonged dropout
      t = i * 0.05
      tuner.observe(
        dt=0.05, lat_active=True, v_ego=18.8, a_ego=0.0, kappa_cmd=0.0002, measured_curvature=0.0002,
        lateral_delay_s=0.42, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
        lane_centering_enabled=True, lane_error_m=0.12 * math.sin(2.0 * math.pi * 0.25 * t),
      )
    self.assertEqual(tuner.get_targets()[KEY_LANE_STRENGTH], 1.65)

  def test_persist_interval_throttles_repeat_writes_to_120s(self):
    tuner = AviatorAngleAutoTuner()
    _feed(tuner, seconds=5.5, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.0032)
    pending = tuner.consume_pending_writes()
    self.assertIn(KEY_LOW_SPEED, pending)
    tuner.mark_persisted(KEY_LOW_SPEED, pending[KEY_LOW_SPEED][1])
    # Second adaptation after 40 s cooldown updates target in memory, but holds disk write until 120 s
    _feed(tuner, seconds=45.0, v_ego=14.0, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.0032)
    self.assertGreater(tuner.get_targets()[KEY_LOW_SPEED], pending[KEY_LOW_SPEED][1])
    self.assertEqual(tuner.consume_pending_writes(), {})
    # After >= 120 s elapsed since last persist, write becomes ready
    _feed(tuner, seconds=80.0, v_ego=14.0, cmd_fn=lambda _: 0.0001, meas_fn=lambda _: 0.0001)
    self.assertIn(KEY_LOW_SPEED, tuner.consume_pending_writes())

  def test_low_speed_bucket_ignores_sub_28mph_and_lane_pingpong_ignores_curves(self):
    # Sub-28 mph (<12.5 m/s) turns must NOT wind up FordLowSpeedFactor_ang and oversteer 30-45 mph corners.
    tuner = AviatorAngleAutoTuner()
    _feed(tuner, seconds=6.0, v_ego=10.5, cmd_fn=lambda _: 0.004, meas_fn=lambda _: 0.0025)
    self.assertEqual(tuner.get_targets()[KEY_LOW_SPEED], 1.0)
    # Curve apex wobble (|kappa|=0.0015 > LANE_MAX_CURV=0.0008) must NOT trigger LaneCenteringStrength backoff.
    tuner2 = AviatorAngleAutoTuner({KEY_LANE_STRENGTH: 1.50})
    for i in range(900):
      t = i * 0.01
      tuner2.observe(
        dt=0.01, lat_active=True, v_ego=18.0, a_ego=0.0, kappa_cmd=0.0015, measured_curvature=0.0015,
        lateral_delay_s=0.40, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
        lane_centering_enabled=True, lane_error_m=0.18 * math.sin(2.0 * math.pi * 0.4 * t),
      )
    self.assertEqual(tuner2.get_targets()[KEY_LANE_STRENGTH], 1.50)

  def test_oscillation_cooldown_blocks_immediate_upward_bounce_and_preserves_down_reason(self):
    tuner = AviatorAngleAutoTuner({KEY_HIGH_DAMPENING: 0.96})
    # Severe phase-lagged 0.25 Hz straightaway hunting (+420 ms excess lag beyond L=0.16 + tau=0.18 = 0.34 s,
    # unit amplitude -> ~38 deg phase error, so oscillation detector triggers backoff 0.96 -> 0.95).
    _feed(
      tuner,
      seconds=14.0,
      v_ego=29.5,
      delay_s=0.16,
      cmd_fn=lambda t: 0.00035 * math.sin(2.0 * math.pi * 0.25 * t),
      meas_fn=lambda t: 0.00035 * math.sin(2.0 * math.pi * 0.25 * (t - 0.75)),
    )
    self.assertEqual(tuner.get_targets()[KEY_HIGH_DAMPENING], 0.95)
    self.assertEqual(tuner.get_last_reason(KEY_HIGH_DAMPENING, old_val=0.96, new_val=0.95), "oscillation")
    # During the 900 s (15 min) post-oscillation settle window, understeer on straightaways must NOT bounce it back up!
    _feed(
      tuner,
      seconds=20.0,
      v_ego=29.5,
      delay_s=0.24,
      cmd_fn=lambda _: 0.00040,
      meas_fn=lambda _: 0.00024,
    )
    self.assertEqual(tuner.get_targets()[KEY_HIGH_DAMPENING], 0.95)
    # After 900 s settling passes, upward gain_ratio can step once, yet a net-downward persist still reports 'oscillation'.
    tuner._t += 885.0
    _feed(
      tuner,
      seconds=16.0,
      v_ego=29.5,
      delay_s=0.24,
      cmd_fn=lambda _: 0.00040,
      meas_fn=lambda _: 0.00024,
    )
    self.assertEqual(tuner.get_targets()[KEY_HIGH_DAMPENING], 0.96)
    self.assertEqual(tuner.get_last_reason(KEY_HIGH_DAMPENING, old_val=0.98, new_val=0.96), "oscillation")
    self.assertTrue(tuner.get_last_reason(KEY_HIGH_DAMPENING, old_val=0.95, new_val=0.96).startswith("gain_ratio="))

  def test_rack_lpf_eliminates_dynamic_phase_lead_bias_on_nominal_car(self):
    # Realistic 1.00x FOPDT Ford EPS (L=0.16 s, tau=0.18 s) driven by curves with +0.10 s derivative lead:
    # RACK_LPF_TAU_S=0.18 s must eliminate the 8-15% downward gain_ratio bias that caused Drive 18 thrashing,
    # while a genuine 0.80x understeering FOPDT car still adapts upward cleanly.
    dt = 0.05
    a_plant = math.exp(-dt / 0.18)
    for plant_gain, expect_up in ((1.00, False), (0.80, True)):
      tuner = AviatorAngleAutoTuner()
      pipe = [0.0] * 3  # 150 ms dead-time
      meas = 0.0
      for i in range(400):  # 20 s of dynamic city S-curves with derivative lead spikes
        t = i * dt
        base = 0.0025 * math.sin(2.0 * math.pi * 0.22 * t)
        deriv = 0.0025 * (2.0 * math.pi * 0.22) * math.cos(2.0 * math.pi * 0.22 * t)
        cmd = base + 0.10 * deriv
        delayed = pipe.pop(0)
        pipe.append(cmd)
        meas = a_plant * meas + (1.0 - a_plant) * (plant_gain * delayed)
        tuner.observe(
          dt=dt, lat_active=True, v_ego=15.0, a_ego=0.0, kappa_cmd=cmd, measured_curvature=meas,
          lateral_delay_s=0.16, steering_pressed=False, steering_torque=0.1, human_turn=False,
          stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
          deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
        )
      if expect_up:
        self.assertGreater(tuner.get_targets()[KEY_LOW_SPEED], 1.0)
      else:
        self.assertEqual(tuner.get_targets()[KEY_LOW_SPEED], 1.0)

    # Normal 1.00x FOPDT highway straightaway sway (L=0.16 s, tau=0.18 s) must NOT false-fire oscillation!
    tuner_hwy = AviatorAngleAutoTuner()
    pipe_h = [0.0] * 3
    meas_h = 0.0
    for i in range(400):
      t = i * dt
      cmd = 0.00032 * math.sin(2.0 * math.pi * 0.20 * t)
      delayed = pipe_h.pop(0)
      pipe_h.append(cmd)
      meas_h = a_plant * meas_h + (1.0 - a_plant) * delayed
      tuner_hwy.observe(
        dt=dt, lat_active=True, v_ego=29.5, a_ego=0.0, kappa_cmd=cmd, measured_curvature=meas_h,
        lateral_delay_s=0.16, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
      )
    self.assertEqual(tuner_hwy.get_targets()[KEY_HIGH_DAMPENING], 1.0)

  def test_straightaway_understeer_never_triggers_oscillation_and_legacy_050_recovers_smoothly(self):
    # Reproduces Issue #4 Mach-E bug: 55% straightaway understeer (meas = 0.55 * cmd on gentle
    # alternating lane nudges) previously generated alternating err = meas - cmd reversals and
    # falsely triggered oscillation backoff all the way to 0.50x!
    tuner = AviatorAngleAutoTuner({KEY_HIGH_DAMPENING: 0.80})
    _feed(
      tuner,
      seconds=16.0,
      v_ego=29.0,
      delay_s=0.22,
      cmd_fn=lambda t: 0.00032 * math.sin(2.0 * math.pi * 0.25 * t),
      meas_fn=lambda t: 0.55 * 0.00032 * math.sin(2.0 * math.pi * 0.25 * max(0.0, t - 0.35)),
    )
    self.assertGreater(tuner.get_targets()[KEY_HIGH_DAMPENING], 0.80)
    self.assertTrue(tuner.get_last_reason(KEY_HIGH_DAMPENING).startswith("gain_ratio="))

    # Raised auto_min floor (0.75x) prevents oscillation from ever starving straightaways below 0.75x
    tuner_floor = AviatorAngleAutoTuner({KEY_HIGH_DAMPENING: 0.75})
    _feed(
      tuner_floor,
      seconds=14.0,
      v_ego=29.5,
      delay_s=0.16,
      cmd_fn=lambda t: 0.00032 * math.sin(2.0 * math.pi * 0.20 * t),
      meas_fn=lambda t: 1.25 * 0.00032 * math.sin(2.0 * math.pi * 0.20 * (t - 0.55)),
    )
    self.assertEqual(tuner_floor.get_targets()[KEY_HIGH_DAMPENING], 0.75)

    # Device previously stranded at legacy 0.50x auto_min smoothly steps upward (+0.03) under understeer
    # without snapping abruptly to 0.75x, while manual <0.50x edits (e.g. 0.40x) stay strictly respected.
    tuner_stranded = AviatorAngleAutoTuner({KEY_HIGH_DAMPENING: 0.50})
    _feed(tuner_stranded, seconds=8.0, v_ego=29.0, delay_s=0.22,
          cmd_fn=lambda _: 0.00035, meas_fn=lambda _: 0.00018)
    self.assertEqual(tuner_stranded.get_targets()[KEY_HIGH_DAMPENING], 0.53)

    tuner_manual_low = AviatorAngleAutoTuner({KEY_HIGH_DAMPENING: 0.40})
    _feed(tuner_manual_low, seconds=8.0, v_ego=29.0, delay_s=0.22,
          cmd_fn=lambda _: 0.00035, meas_fn=lambda _: 0.00018)
    self.assertEqual(tuner_manual_low.get_targets()[KEY_HIGH_DAMPENING], 0.40)

  def test_turns_beyond_ford_lkas_authority_never_cause_understeer_windup(self):
    # Sharp city turn > 10 /km (0.012 rad/m @ 13 m/s = 2.03 m/s^2) where Ford EPS hits its physical wall
    tuner_lo = AviatorAngleAutoTuner()
    _feed(tuner_lo, seconds=8.0, v_ego=13.0, delay_s=0.22,
          cmd_fn=lambda _: 0.0120, meas_fn=lambda _: 0.0075)
    self.assertEqual(tuner_lo.get_targets()[KEY_LOW_SPEED], 1.0)

    # Highway ramp > 2.0 m/s^2 (0.0032 rad/m @ 28 m/s = 2.51 m/s^2) where Ford EPS physically saturates
    tuner_hi = AviatorAngleAutoTuner()
    _feed(tuner_hi, seconds=8.0, v_ego=28.0, delay_s=0.22,
          cmd_fn=lambda _: 0.0032, meas_fn=lambda _: 0.0022)
    self.assertEqual(tuner_hi.get_targets()[KEY_HIGH_SPEED], 1.0)

  def test_correlation_gate_crown_removal_damper_pause_and_two_window_confirmation(self):
    # 1. Uncorrelated / quadrature-noise curve (r < 0.80) must be rejected and counted in diagnostics
    tuner_noise = AviatorAngleAutoTuner()
    _feed(
      tuner_noise, seconds=14.0, v_ego=15.0, delay_s=0.20,
      cmd_fn=lambda t: 0.0030 * math.sin(2.0 * math.pi * 0.25 * t),
      meas_fn=lambda t: 0.0022 * math.cos(2.0 * math.pi * 0.25 * t),
    )
    self.assertEqual(tuner_noise.get_targets()[KEY_LOW_SPEED], 1.0)
    self.assertGreater(tuner_noise.get_diagnostics()[KEY_LOW_SPEED]["rejectedLowCorr"], 0)

    # 2. Constant highway road-crown DC offset (+0.00018) on a nominal 1.00x AC car must NOT chatter dampening
    tuner_crown = AviatorAngleAutoTuner()
    _feed(
      tuner_crown, seconds=14.0, v_ego=29.0, delay_s=0.20,
      cmd_fn=lambda t: 0.00018 + 0.00028 * math.sin(2.0 * math.pi * 0.18 * t),
      meas_fn=lambda t: 0.00028 * math.sin(2.0 * math.pi * 0.18 * max(0.0, t - 0.35)),
    )
    self.assertEqual(tuner_crown.get_targets()[KEY_HIGH_DAMPENING], 1.0)

    # 3. Active ping-pong damper must pause low-speed curve gain learning too
    tuner_dmp = AviatorAngleAutoTuner()
    _feed(tuner_dmp, seconds=6.0, v_ego=15.0, delay_s=0.20,
          cmd_fn=lambda _: 0.0030, meas_fn=lambda _: 0.0040, damper_active=True)
    self.assertEqual(tuner_dmp.get_targets()[KEY_LOW_SPEED], 1.0)

    # 4. Mild 14% single-corner error (gain_ratio=1.14 < 1.195 fast threshold) requires 2 agreeing windows;
    #    1 single corner holds steady, and 2 consecutive agreeing 3.5s windows adapt smoothly by 0.01.
    tuner_mild = AviatorAngleAutoTuner()
    _feed(tuner_mild, seconds=5.2, v_ego=15.0, delay_s=0.20,
          cmd_fn=lambda _: 0.0030, meas_fn=lambda _: 0.00342)  # 1.14x for 1st 3.5s window
    self.assertEqual(tuner_mild.get_targets()[KEY_LOW_SPEED], 1.0)
    self.assertEqual(tuner_mild.get_diagnostics()[KEY_LOW_SPEED]["streakCount"], 1)
    # 2nd consecutive agreeing 3.5s window confirms persistent +14% oversteer -> steps down by 0.01
    _feed(tuner_mild, seconds=3.6, v_ego=15.0, delay_s=0.20,
          cmd_fn=lambda _: 0.0030, meas_fn=lambda _: 0.00342)
    self.assertEqual(tuner_mild.get_targets()[KEY_LOW_SPEED], 0.99)
    self.assertIn(",r=", tuner_mild.get_last_reason(KEY_LOW_SPEED))

  def test_highway_straight_ac_ols_rejects_rms_inflation_dc_crown_and_understeer_osc(self):
    # 1. Reproduces 0000001e seg 15/18/21 bug: noisy highway AC straightaway with true OLS gain=0.96
    #    and uncorrelated road-bump noise dropping r to ~0.83 previously inflated sqrt(var_m/var_c)
    #    to ~1.16 and falsely ratcheted FordHighSpeedDampening_ang down! Unbiased AC OLS must hold 1.00
    #    and report lastGainRatio near 0.96 (inside deadband), never > 1.08.
    tuner_rms = AviatorAngleAutoTuner()
    dt = 0.05
    a_rack = 1.0 - math.exp(-dt / 0.18)
    pipe_rms = [0.0] * 3  # 150 ms dead-time matching lateral_delay_s=0.16
    cmd_f_ref = 0.0
    for i in range(400):  # 20 s
      t = i * dt
      cmd = 0.00019 * math.sin(2.0 * math.pi * 0.22 * t)
      delayed_c = pipe_rms.pop(0)
      pipe_rms.append(cmd)
      cmd_f_ref += a_rack * (delayed_c - cmd_f_ref)
      # 3rd-harmonic uncorrelated road-bump residual (< OSC_ERROR_AMP), strictly orthogonal to cmd_f_ref:
      # r ~ 0.86, true OLS = 0.96 (inside deadband), while old RMS sqrt(var_m/var_c) = 0.96/0.86 = 1.12!
      bump = 0.000085 * math.sin(2.0 * math.pi * 0.66 * t)
      meas = 0.96 * cmd_f_ref + bump
      tuner_rms.observe(
        dt=dt, lat_active=True, v_ego=30.0, a_ego=0.0, kappa_cmd=cmd, measured_curvature=meas,
        lateral_delay_s=0.16, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
      )
    self.assertEqual(tuner_rms.get_targets()[KEY_HIGH_DAMPENING], 1.0)
    diag_rms = tuner_rms.get_diagnostics()[KEY_HIGH_DAMPENING]
    self.assertIsNotNone(diag_rms["lastGainRatio"])
    self.assertLess(diag_rms["lastGainRatio"], 1.05)

    # 2. Pure-DC highway road-crown / angleOffsetDeg drift (mean_c=-0.18, mean_m=-0.22 -> 1.22x apparent;
    #    or mean_c=+0.35, mean_m=+0.24 -> 0.69x apparent) must NEVER chatter FordHighSpeedDampening_ang!
    for dc_c, dc_m in ((-0.00019, -0.00023), (0.00035, 0.00024)):
      tuner_dc = AviatorAngleAutoTuner()
      _feed(tuner_dc, seconds=16.0, v_ego=30.5, delay_s=0.16,
            cmd_fn=lambda _t, c=dc_c: c, meas_fn=lambda _t, m=dc_m: m)
      self.assertEqual(tuner_dc.get_targets()[KEY_HIGH_DAMPENING], 1.0, (dc_c, dc_m))

    # 3. Mild straightaway understeer (0.88x AC with slight lag) must NEVER falsely fire oscillation backoff!
    tuner_us = AviatorAngleAutoTuner()
    _feed(
      tuner_us, seconds=16.0, v_ego=30.5, delay_s=0.16,
      cmd_fn=lambda t: 0.00034 * math.sin(2.0 * math.pi * 0.22 * t),
      meas_fn=lambda t: 0.88 * 0.00034 * math.sin(2.0 * math.pi * 0.22 * max(0.0, t - 0.48)),
    )
    self.assertGreaterEqual(tuner_us.get_targets()[KEY_HIGH_DAMPENING], 1.0)

    # 4. Single bumpy 5s highway window (1.18x) followed by nominal 1.00x must NOT drop dampening!
    tuner_1w = AviatorAngleAutoTuner()
    _feed(
      tuner_1w, seconds=7.2, v_ego=30.5, delay_s=0.16,
      cmd_fn=lambda t: 0.00028 * math.sin(2.0 * math.pi * 0.20 * t),
      meas_fn=lambda t: 1.18 * 0.00028 * math.sin(2.0 * math.pi * 0.20 * max(0.0, t - 0.32)),
    )
    self.assertEqual(tuner_1w.get_targets()[KEY_HIGH_DAMPENING], 1.0)

    # 5. Calm real-world 70 mph highway tracking with ~100 ms stiction lag (r ~ 0.94, rms_e ~ 0.07/km,
    #    reproducing 0000001e segs 15/18/20/21) must NEVER false-fire straightaway oscillation backoff!
    tuner_calm = AviatorAngleAutoTuner()
    _feed(
      tuner_calm, seconds=20.0, v_ego=30.9, delay_s=0.13,
      cmd_fn=lambda t: 0.00030 * math.sin(2.0 * math.pi * 0.20 * t),
      meas_fn=lambda t: 0.00030 * math.sin(2.0 * math.pi * 0.20 * max(0.0, t - 0.50)),
    )
    self.assertEqual(tuner_calm.get_targets()[KEY_HIGH_DAMPENING], 1.0)

  def test_non_cd6_mache_curve_isolation_cap_and_low_dampening_lock(self):
    # Reproduces Issues #5/#6 (Mach-E):
    # 1. Non-CD6 (is_cd6=False) must NOT learn FordLowSpeedFactor_ang from gentle 1.5/km sweepers
    #    (where low_gain_calc still owns >50% of gain) or FordHighSpeedFactor_ang from 1.2/km sweepers.
    tuner_me = AviatorAngleAutoTuner(is_cd6=False)
    _feed(tuner_me, seconds=8.0, v_ego=15.0, delay_s=0.20,
          cmd_fn=lambda _: 0.0015, meas_fn=lambda _: 0.0010)
    self.assertEqual(tuner_me.get_targets()[KEY_LOW_SPEED], 1.0)
    _feed(tuner_me, seconds=8.0, v_ego=27.0, delay_s=0.20,
          cmd_fn=lambda _: 0.0012, meas_fn=lambda _: 0.0008)
    self.assertEqual(tuner_me.get_targets()[KEY_HIGH_SPEED], 1.0)

    # 2. Genuine >=2.2/km city curve and >=1.5/km highway curve DO adapt cleanly, and non-CD6
    #    FordLowSpeedFactor_ang caps at 1.15x (preventing 1.30 * 1.25 = 1.625x sharp-turn oversteer).
    tuner_cap = AviatorAngleAutoTuner({KEY_LOW_SPEED: 1.15}, is_cd6=False)
    _feed(tuner_cap, seconds=8.0, v_ego=15.0, delay_s=0.20,
          cmd_fn=lambda _: 0.0030, meas_fn=lambda _: 0.0020)
    self.assertEqual(tuner_cap.get_targets()[KEY_LOW_SPEED], 1.15)
    # Previously over-tuned non-CD6 device at 1.25x smoothly walks back down on oversteer!
    tuner_walk = AviatorAngleAutoTuner({KEY_LOW_SPEED: 1.25}, is_cd6=False)
    _feed(tuner_walk, seconds=8.0, v_ego=15.0, delay_s=0.20,
          cmd_fn=lambda _: 0.0030, meas_fn=lambda _: 0.0038)
    self.assertEqual(tuner_walk.get_targets()[KEY_LOW_SPEED], 1.24)

    # 3. Stranded FordHighSpeedDampening_ang (<0.75) blocks upward curve-factor cross-contamination.
    tuner_lock = AviatorAngleAutoTuner({KEY_HIGH_DAMPENING: 0.52}, is_cd6=False)
    _feed(tuner_lock, seconds=8.0, v_ego=15.0, delay_s=0.20,
          cmd_fn=lambda _: 0.0030, meas_fn=lambda _: 0.0020)
    _feed(tuner_lock, seconds=8.0, v_ego=27.0, delay_s=0.20,
          cmd_fn=lambda _: 0.0020, meas_fn=lambda _: 0.0014)
    self.assertEqual(tuner_lock.get_targets()[KEY_LOW_SPEED], 1.0)
    self.assertEqual(tuner_lock.get_targets()[KEY_HIGH_SPEED], 1.0)


  def test_curved_highway_transition_never_ratchets_straight_dampening_up(self):
    # Reproduces Route 22 seg 16/32/34: gentle highway sweepers (road_straight=False or cmd > 0.00042)
    # where M_plant transitions upward must NEVER push FordHighSpeedDampening_ang above 1.00.
    tuner = AviatorAngleAutoTuner()
    _feed(
      tuner,
      seconds=14.0,
      v_ego=29.0,
      delay_s=0.20,
      cmd_fn=lambda t: 0.00035 * math.sin(2.0 * math.pi * 0.15 * t),
      meas_fn=lambda t: 0.70 * 0.00035 * math.sin(2.0 * math.pi * 0.15 * max(0.0, t - 0.35)),
      road_straight=False,
    )
    self.assertEqual(tuner.get_targets()[KEY_HIGH_DAMPENING], 1.0)
    self.assertLessEqual(SPECS[KEY_HIGH_DAMPENING].auto_max, 1.05)

  def test_lane_strength_115_cap_legacy_130_walkdown_and_osc_up_block(self):
    # Issue #10 regression: auto-tune caps LaneCenteringStrength at 115% (1.725), walks legacy
    # 130% (1.95) devices smoothly down on ping-pong, and blocks upward drift during osc cooldown.
    self.assertAlmostEqual(SPECS[KEY_LANE_STRENGTH].auto_max, 1.725, places=4)

    # 1. At 115% (1.725), persistent drift cannot push LaneCenteringStrength any higher
    tuner_cap = AviatorAngleAutoTuner({KEY_LANE_STRENGTH: 1.725})
    for _ in range(900):
      tuner_cap.observe(
        dt=0.01, lat_active=True, v_ego=25.0, a_ego=0.0, kappa_cmd=0.0002, measured_curvature=0.0002,
        lateral_delay_s=0.35, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
        lane_centering_enabled=True, lane_error_m=0.22,
      )
    self.assertEqual(tuner_cap.get_targets()[KEY_LANE_STRENGTH], 1.725)

    # 2. Legacy device stranded at 130% (1.95) walks smoothly downward on lane ping-pong
    tuner_leg = AviatorAngleAutoTuner({KEY_LANE_STRENGTH: 1.95})
    for i in range(900):
      t = i * 0.01
      tuner_leg.observe(
        dt=0.01, lat_active=True, v_ego=24.0, a_ego=0.0, kappa_cmd=0.0002, measured_curvature=0.0002,
        lateral_delay_s=0.35, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
        lane_centering_enabled=True, lane_error_m=0.18 * math.sin(2.0 * math.pi * 0.35 * t),
      )
    self.assertEqual(tuner_leg.get_targets()[KEY_LANE_STRENGTH], 1.875)
    self.assertEqual(tuner_leg.get_last_reason(KEY_LANE_STRENGTH), "lane_pingpong")

    # 3. During post-oscillation cooldown (_osc_up_block_until), persistent drift does NOT push strength up
    tuner_blk = AviatorAngleAutoTuner({KEY_LANE_STRENGTH: 1.50})
    tuner_blk._osc_up_block_until = 100.0
    for _ in range(900):
      tuner_blk.observe(
        dt=0.01, lat_active=True, v_ego=25.0, a_ego=0.0, kappa_cmd=0.0002, measured_curvature=0.0002,
        lateral_delay_s=0.35, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
        lane_centering_enabled=True, lane_error_m=0.22,
      )
    self.assertEqual(tuner_blk.get_targets()[KEY_LANE_STRENGTH], 1.50)

  def test_issue14_curved_freeway_never_triggers_straight_oscillation_backoff(self):
    """Issue #14: gentle freeway curves (road_straight=False) must never drop FordHighSpeedDampening_ang."""
    tuner = AviatorAngleAutoTuner(is_cd6=False, rack_lpf_tau_s=0.06)
    _feed(
      tuner,
      seconds=16.0,
      v_ego=29.5,
      delay_s=0.18,
      cmd_fn=lambda t: 0.00050 + 0.00014 * math.sin(2.0 * math.pi * 0.25 * t),
      meas_fn=lambda t: 0.00050 + 0.00022 * math.sin(2.0 * math.pi * 0.25 * (t - 0.55)),
      road_straight=False,
    )
    self.assertEqual(tuner.get_targets()[KEY_HIGH_DAMPENING], 1.0)

  def test_route2e_seg21_brief_10cm_jitter_never_triggers_lane_pingpong(self):
    """Route 2e Seg 21: brief 0.10 s 11 cm lane-line jitter blips must not drop LaneCenteringStrength."""
    tuner = AviatorAngleAutoTuner({KEY_LANE_STRENGTH: 1.50})
    for i in range(400):  # 20 s @ 20 Hz
      phase = i % 50
      if phase in (10, 11):
        err = +0.11  # 0.10 s (2 frames) brief jitter spike
      elif 20 <= phase <= 35:
        err = -0.18  # steady right bias
      else:
        err = -0.06
      tuner.observe(
        dt=0.05, lat_active=True, v_ego=30.8, a_ego=0.0, kappa_cmd=0.0001, measured_curvature=0.0001,
        lateral_delay_s=0.35, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
        lane_centering_enabled=True, lane_error_m=err,
      )
    self.assertEqual(tuner.get_targets()[KEY_LANE_STRENGTH], 1.50)

  def test_straightaway_phase_lag_and_lane_pingpong_anti_yoyo(self):
    """Straightaway phase lag must not ratchet FordHighSpeedDampening_ang UP, and
    lane_pingpong must block lane_drift step-up for 10 min."""
    from openpilot.starpilot.car.ford.aviator_autotune import (
      LANE_OSC_UP_BLOCK_S,
      OSC_UP_BLOCK_S,
      STRAIGHT_UPWARD_MAX_RMS_RATIO,
      STRAIGHT_UPWARD_MIN_CORRELATION,
    )

    self.assertEqual(OSC_UP_BLOCK_S, 900.0)
    self.assertEqual(LANE_OSC_UP_BLOCK_S, 600.0)
    self.assertLessEqual(STRAIGHT_UPWARD_MAX_RMS_RATIO, 0.85)
    self.assertGreaterEqual(STRAIGHT_UPWARD_MIN_CORRELATION, 0.90)

    tuner = AviatorAngleAutoTuner({KEY_HIGH_DAMPENING: 0.94}, is_cd6=False)
    _feed(
      tuner,
      seconds=22.0,
      v_ego=29.0,
      delay_s=0.34,
      cmd_fn=lambda t: 0.00028 * math.sin(2.0 * math.pi * 0.25 * t),
      meas_fn=lambda t: 0.90 * 0.00028 * math.sin(2.0 * math.pi * 0.25 * max(0.0, t - 0.60)),
      road_straight=True,
    )
    self.assertLessEqual(tuner.get_targets()[KEY_HIGH_DAMPENING], 0.94)

    tuner_lane = AviatorAngleAutoTuner({KEY_LANE_STRENGTH: 1.56})
    for i in range(900):
      t = i * 0.01
      tuner_lane.observe(
        dt=0.01, lat_active=True, v_ego=29.0, a_ego=0.0, kappa_cmd=0.0001, measured_curvature=0.0001,
        lateral_delay_s=0.35, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
        lane_centering_enabled=True, lane_error_m=0.16 * math.sin(2.0 * math.pi * 0.35 * t),
      )
    after_pp = tuner_lane.get_targets()[KEY_LANE_STRENGTH]
    self.assertAlmostEqual(after_pp, 1.485, places=4)
    for _ in range(900):
      tuner_lane.observe(
        dt=0.05, lat_active=True, v_ego=29.0, a_ego=0.0, kappa_cmd=0.0001, measured_curvature=0.0001,
        lateral_delay_s=0.35, steering_pressed=False, steering_torque=0.1, human_turn=False,
        stall_blip=False, pscm_lim=0, hard_sat=False, angle_rate_limited=False,
        deviation_limited=False, lane_change=False, eps_current_amps=2.0, chassis_drive_mode=1,
        lane_centering_enabled=True, lane_error_m=0.20,
      )
    self.assertAlmostEqual(tuner_lane.get_targets()[KEY_LANE_STRENGTH], after_pp, places=4)


if __name__ == "__main__":
  unittest.main()
