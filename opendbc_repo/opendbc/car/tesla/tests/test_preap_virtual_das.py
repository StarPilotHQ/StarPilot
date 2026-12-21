"""Tests for VirtualDAS: 2D feedforward table, inner PI with delay compensation, and the pitch-transient estimator.

The controller is NAP's simplified VirtualDAS (virtual_das.py docstring): the JerkLimiter, FeedforwardModel class,
runtime zero-torque shift, error deadband, negative-command handoff and steady-grade low-pass are gone, and so are
their tests. What is left is ported to the current API: VirtualDAS() takes no zero-torque object or pedal profile,
keeps no prev_pedal_di (the caller passes it), exposes the clipped command as last_a_cmd, and the feedforward is the
module function feedforward_di() whose a = 0 column is the coast point (coast_di()).
"""

import math
from types import SimpleNamespace

import numpy as np
import pytest

from opendbc.car.tesla.preap import virtual_das
from opendbc.car.tesla.preap.constants import (
  VDAS_ACCEL_PID_UNWIND, VDAS_EGO_JERK_MAX, VDAS_FUTURE_T_BP, VDAS_FUTURE_T_V,
)
from opendbc.car.tesla.preap.ff_table_default import ACCEL_BP, DEFAULT_TABLE, SPEED_BP
from opendbc.car.tesla.preap.virtual_das import (
  GradeEstimator, MAX_PITCH_COMPENSATION, VirtualDAS, coast_di, feedforward_di,
)
from opendbc.car.tesla.preap.pedal_dynamics import (
  PEDAL_DI_MIN, ACCEL_MAX, REGEN_MAX,
  PEDAL_BP, PEDAL_MAX_VALUES,
)
from opendbc.car.tesla.preap.pedal_dynamics import (
  PEDAL_RAMP_RATE_UP, PEDAL_RAMP_RATE_DOWN,
)


def _run(vdas, a_cmd, v_ego, steps, prev_pedal_di=0.0, **kwargs):
  """Step the controller, feeding its own output back as the previous pedal DI (the caller's job since the rework)."""
  pedal_di = prev_pedal_di
  for _ in range(steps):
    pedal_di = vdas.update(a_cmd, v_ego=v_ego, prev_pedal_di=pedal_di, **kwargs)
  return pedal_di


def _record_feedforward(monkeypatch, result=None):
  """Record every acceleration effort handed to the feedforward map; optionally replace its output."""
  inputs = []
  real_feedforward = virtual_das.feedforward_di

  def record(acceleration_effort_mps2, v_ego):
    inputs.append(acceleration_effort_mps2)
    if result is None:
      return real_feedforward(acceleration_effort_mps2, v_ego)
    return result(acceleration_effort_mps2, v_ego) if callable(result) else result

  monkeypatch.setattr(virtual_das, 'feedforward_di', record)
  return inputs


# --- Phase 1: VirtualDAS feedforward ---

class TestVirtualDAS:

  def test_steady_state_zero_accel(self):
    # The table's a = 0 column is the zero-net-acceleration pedal (was PEDAL_DI_ZERO plus a learned shift).
    vdas = VirtualDAS(dt=0.02)
    di = _run(vdas, 0.0, 15.0, 200)
    assert di == pytest.approx(coast_di(15.0), abs=1e-3)

  def test_steady_state_max_accel(self):
    vdas = VirtualDAS(dt=0.02)
    physical_max = float(np.interp(15.0, PEDAL_BP, PEDAL_MAX_VALUES))
    di = _run(vdas, ACCEL_MAX, 15.0, 500)
    assert di == pytest.approx(feedforward_di(ACCEL_MAX, 15.0), abs=0.01)
    assert di < physical_max

  def test_steady_state_max_regen(self):
    vdas = VirtualDAS(dt=0.02)
    di = _run(vdas, REGEN_MAX, 15.0, 500)
    assert abs(di - PEDAL_DI_MIN) < 0.5

  def test_rate_limit_backstop(self):
    vdas = VirtualDAS(dt=0.02)
    prev = 0.0
    for _ in range(100):
      di = vdas.update(ACCEL_MAX, v_ego=15.0, prev_pedal_di=prev)
      assert di - prev <= PEDAL_RAMP_RATE_UP + 1e-9
      assert prev - di <= PEDAL_RAMP_RATE_DOWN + 1e-9
      prev = di

  def test_reset_clears_state(self):
    vdas = VirtualDAS(dt=0.02)
    _run(vdas, 2.0, 20.0, 50)
    assert vdas.last_a_cmd == 2.0

    vdas.reset(measured_accel=0.0, commanded_accel=0.0)
    assert vdas.last_a_cmd == 0.0
    assert vdas.inner_pid.i == 0.0
    assert not vdas.pedal_ramp_limited_up

  @pytest.mark.parametrize("measured_accel", [-0.176, 2.041])
  def test_reset_neutral_command_does_not_replay_measured_acceleration(self, measured_accel):
    vdas = VirtualDAS(dt=0.02)

    vdas.reset(measured_accel=measured_accel, commanded_accel=0.0)

    assert vdas.a_ego_filter.x == pytest.approx(measured_accel)
    assert vdas.prev_a_ego_filtered == pytest.approx(measured_accel)
    assert vdas.last_a_cmd == pytest.approx(0.0)

  def test_observe_does_not_mutate_commanded_state(self):
    vdas = VirtualDAS(dt=0.02)
    _run(vdas, 1.0, 15.0, 10)
    command_before_observation = vdas.last_a_cmd

    vdas.observe(-0.8)

    assert vdas.last_a_cmd == command_before_observation == 1.0

  def test_positive_measurement_does_not_make_first_negative_command_positive(self):
    vdas = VirtualDAS(dt=0.02)
    vdas.reset(measured_accel=2.041, commanded_accel=0.0)
    coast = coast_di(15.0)

    di = vdas.update(
      -0.487,
      v_ego=15.0,
      prev_pedal_di=coast,
      a_ego=2.041,
      freeze_integrator=True,
    )

    assert vdas.last_a_cmd < 0.0
    assert di < coast

  def test_small_accel_near_zero(self):
    """Small accel produces a small positive DI step from the coast point (smooth interp, no cliff)."""
    vdas = VirtualDAS(dt=0.02)
    di = _run(vdas, 0.05, 15.0, 200)
    assert di > coast_di(15.0) - 1.0
    assert di < coast_di(15.0) + 3.0

  def test_negative_accel_produces_regen(self):
    vdas = VirtualDAS(dt=0.02)
    di = _run(vdas, -1.0, 15.0, 200)
    assert di < coast_di(15.0)


# --- Phase 2: Inner PI + delay compensation ---

def _simulate_plant(vdas, a_cmd, v_ego, dt, n_steps, plant_delay_steps=15, plant_tau=0.2):
  """Simulate VirtualDAS driving a first-order plant with delay.

  Plant model: a_actual follows pedal_di through a first-order lag (tau)
  with a pure transport delay. This is a simplified model of the
  pedal → inverter → motor → acceleration chain. The plant is linear around
  the table's coast point, so it does not match the feedforward table exactly.
  """
  coast = coast_di(v_ego)
  delay_buffer = [coast] * plant_delay_steps
  a_actual = 0.0
  alpha = dt / (plant_tau + dt)

  di_to_accel = ACCEL_MAX / (feedforward_di(ACCEL_MAX, v_ego) - coast)

  history = []
  pedal_di = coast
  for _ in range(n_steps):
    pedal_di = vdas.update(
      a_cmd, v_ego, pedal_di,
      a_ego=a_actual, freeze_integrator=False)

    delayed_di = delay_buffer.pop(0)
    delay_buffer.append(pedal_di)

    target_accel = (delayed_di - coast) * di_to_accel
    a_actual += alpha * (target_accel - a_actual)

    history.append({'pedal_di': pedal_di, 'a_actual': a_actual, 'a_cmd': a_cmd})

  return history


class TestInnerPID:

  def test_pid_correction_reduces_steady_state_error(self):
    """With feedback from the plant, system should settle near the target."""
    vdas = VirtualDAS(dt=0.02)
    hist = _simulate_plant(vdas, a_cmd=1.0, v_ego=15.0, dt=0.02, n_steps=500)
    final_error = abs(hist[-1]['a_actual'] - 1.0)
    assert final_error < 0.5, f"Steady-state error too large: {final_error}"

  def test_settling_time(self):
    """System should settle within 3 seconds for a 1 m/s² step."""
    vdas = VirtualDAS(dt=0.02)
    hist = _simulate_plant(vdas, a_cmd=1.0, v_ego=15.0, dt=0.02, n_steps=300)

    settled = False
    for i in range(len(hist) - 10):
      window = hist[i:i+10]
      if all(abs(h['a_actual'] - 1.0) < 0.3 for h in window):
        settle_time = i * 0.02
        settled = True
        break

    assert settled, "System did not settle within 6 seconds"
    assert settle_time < 3.0, f"Settled at {settle_time:.2f}s, expected < 3.0s"

  def test_inner_feedback_holds_cruise_against_sustained_road_load(self, monkeypatch):
    accel_per_di_mps2 = 0.11  # this car near coast: about 9 DI per m/s^2 at 20-30 m/s (ff_table_default)
    road_load_accel_mps2 = -0.40
    steady_error_bound_mps2 = 0.105
    settling_time_bound_s = 7.0
    simulation_dt_s = 0.02
    simulation_steps = round(30.0 / simulation_dt_s)
    steady_window_steps = round(2.0 / simulation_dt_s)
    delay_steps = round(0.40 / simulation_dt_s)
    plant_tau_s = 0.25
    plant_alpha = simulation_dt_s / (plant_tau_s + simulation_dt_s)
    initial_speed_mps = 30.0
    # The plant's zero-torque pedal is the table's coast point at its speed (was a fixed 3 DI given to both the
    # plant and, through the injected zero-torque object, the controller).
    coast_pedal_di = coast_di(initial_speed_mps)

    vdas = VirtualDAS(dt=simulation_dt_s)
    vdas.reset(measured_accel=0.0, commanded_accel=0.0)
    acceleration_efforts_mps2 = _record_feedforward(monkeypatch)
    delayed_pedal_di = [coast_pedal_di] * delay_steps
    v_ego = initial_speed_mps
    a_ego = 0.0
    acceleration_errors_mps2 = []
    pedal_commands_di = []
    integrated_speed_change_mps = 0.0
    pedal_di = coast_pedal_di

    for _ in range(simulation_steps):
      pedal_di = vdas.update(
        0.0,
        v_ego=v_ego,
        prev_pedal_di=pedal_di,
        a_ego=a_ego,
        freeze_integrator=False,
      )
      applied_pedal_di = delayed_pedal_di.pop(0)
      delayed_pedal_di.append(pedal_di)
      plant_target_accel_mps2 = (
        (applied_pedal_di - coast_di(v_ego)) * accel_per_di_mps2
        + road_load_accel_mps2
      )
      a_ego += plant_alpha * (plant_target_accel_mps2 - a_ego)
      integrated_speed_change_mps += a_ego * simulation_dt_s
      v_ego += a_ego * simulation_dt_s
      acceleration_errors_mps2.append(abs(a_ego))
      pedal_commands_di.append(pedal_di)

    steady_errors_mps2 = acceleration_errors_mps2[-steady_window_steps:]
    post_settling_errors_mps2 = acceleration_errors_mps2[
      round(settling_time_bound_s / simulation_dt_s):
    ]
    steady_efforts_mps2 = acceleration_efforts_mps2[-steady_window_steps:]
    steady_pedals_di = pedal_commands_di[-steady_window_steps:]
    max_pedal_di = float(np.interp(v_ego, PEDAL_BP, PEDAL_MAX_VALUES))
    assert v_ego > 0.0
    assert v_ego == pytest.approx(initial_speed_mps + integrated_speed_change_mps)
    assert min(steady_efforts_mps2) > REGEN_MAX
    assert max(steady_efforts_mps2) < ACCEL_MAX
    assert min(steady_pedals_di) > PEDAL_DI_MIN
    assert max(steady_pedals_di) < max_pedal_di
    assert max(steady_errors_mps2) <= steady_error_bound_mps2, (
      f"cruise-hold error reached {max(steady_errors_mps2):.3f} m/s^2 under "
      + f"{abs(road_load_accel_mps2):.2f} m/s^2 sustained road load; "
      + f"speed fell to {v_ego:.2f} m/s with {vdas.inner_pid.i:.3f} m/s^2 integral correction"
    )
    assert max(post_settling_errors_mps2) <= steady_error_bound_mps2, (
      f"cruise-hold error had not settled below {steady_error_bound_mps2:.2f} m/s^2 "
      + f"within {settling_time_bound_s:.1f}s; max later error was "
      + f"{max(post_settling_errors_mps2):.3f} m/s^2"
    )

  def test_integrator_freeze_during_grace(self):
    """Integrator should not accumulate during engage grace period."""
    vdas = VirtualDAS(dt=0.02)

    _run(vdas, 1.0, 15.0, 50, a_ego=0.0, freeze_integrator=True)

    assert abs(vdas.inner_pid.i) < 1e-9

  def test_integrator_accumulates_after_grace(self):
    """After grace period ends, integrator should start correcting."""
    vdas = VirtualDAS(dt=0.02)

    # Grace period: frozen
    di = _run(vdas, 1.0, 15.0, 50, a_ego=0.0, freeze_integrator=True)
    assert abs(vdas.inner_pid.i) < 1e-9

    # After grace: should accumulate
    _run(vdas, 1.0, 15.0, 100, prev_pedal_di=di, a_ego=0.0, freeze_integrator=False)
    assert abs(vdas.inner_pid.i) > 0.01

  # The 1 s error-deadband dwell is gone; the integral now bleeds VDAS_ACCEL_PID_UNWIND per update instead, so a
  # persistent error earns authority only above unwind / (k_i * dt) = 0.05 m/s² at this speed. The old 0.0196 m/s²
  # cases are below that by design and were dropped.
  @pytest.mark.parametrize("persistent_error_mps2", [-0.09, 0.09])
  def test_persistent_small_error_earns_residual_authority(self, persistent_error_mps2):
    vdas = VirtualDAS(dt=0.02)

    _run(vdas, persistent_error_mps2, 25.0, round(5.0 / vdas.dt), prev_pedal_di=coast_di(25.0),
         a_ego=0.0, freeze_integrator=False)

    assert abs(vdas.inner_pid.i) > 0.005
    assert vdas.inner_pid.i * persistent_error_mps2 > 0.0

  def test_small_sign_changing_noise_does_not_accumulate_residual_authority(self):
    # Without the deadband the integral follows each half cycle, but it must not ratchet: over 10 s of ±0.09 m/s²
    # noise it stays under one half cycle of net integration (25 updates of k_i * e * dt less the bleed).
    vdas = VirtualDAS(dt=0.02)
    maximum_integral_mps2 = 0.0
    pedal_di = coast_di(25.0)
    half_cycle_updates = 25
    half_cycle_bound_mps2 = half_cycle_updates * (0.40 * 0.09 * vdas.dt - VDAS_ACCEL_PID_UNWIND)

    for step in range(round(10.0 / vdas.dt)):
      noisy_command_mps2 = 0.09 if (step // half_cycle_updates) % 2 == 0 else -0.09
      pedal_di = vdas.update(
        noisy_command_mps2,
        v_ego=25.0,
        prev_pedal_di=pedal_di,
        a_ego=0.0,
        freeze_integrator=False,
      )
      maximum_integral_mps2 = max(maximum_integral_mps2, abs(vdas.inner_pid.i))

    assert maximum_integral_mps2 <= half_cycle_bound_mps2 + 1e-9

  def test_integral_bleeds_toward_zero_without_error(self):
    vdas = VirtualDAS(dt=0.02)
    vdas.reset(measured_accel=0.0, commanded_accel=0.0)
    vdas.inner_pid.i = 0.1

    _run(vdas, 0.0, 25.0, 10, prev_pedal_di=coast_di(25.0), a_ego=0.0, freeze_integrator=False)
    assert vdas.inner_pid.i == pytest.approx(0.1 - 10 * VDAS_ACCEL_PID_UNWIND)

    _run(vdas, 0.0, 25.0, 10, prev_pedal_di=coast_di(25.0), a_ego=0.0, freeze_integrator=True)
    assert vdas.inner_pid.i == pytest.approx(0.1 - 10 * VDAS_ACCEL_PID_UNWIND), 'no bleed while frozen'

  def test_anti_windup(self):
    """Integrator should be bounded by acceleration-map authority."""
    vdas = VirtualDAS(dt=0.02)

    _run(vdas, ACCEL_MAX, 15.0, 2000, a_ego=-1.0, freeze_integrator=False)

    assert vdas.inner_pid.i <= ACCEL_MAX + 1e-9
    assert vdas.inner_pid.i >= REGEN_MAX - 1e-9

  def test_reset_clears_pid_state(self):
    """Reset should zero out the inner PID and filter state."""
    vdas = VirtualDAS(dt=0.02)

    _run(vdas, 2.0, 15.0, 100, a_ego=0.5)

    assert abs(vdas.inner_pid.i) > 0.01
    assert abs(vdas.a_ego_filter.x) > 0

    vdas.reset()
    assert vdas.inner_pid.i == 0.0
    assert vdas.inner_pid.p == 0.0
    assert vdas.a_ego_filter.x == 0.0
    assert vdas.prev_a_ego_filtered == 0.0

  def test_no_feedback_graceful(self):
    """With a_ego=0 (no sensor), VirtualDAS still produces valid output."""
    vdas = VirtualDAS(dt=0.02)
    di = _run(vdas, 1.0, 15.0, 200, a_ego=0.0)
    assert di > coast_di(15.0)
    assert np.isfinite(di)

  def test_matched_feedback_no_correction(self):
    """When a_ego matches a_cmd, PID correction should be near zero."""
    vdas = VirtualDAS(dt=0.02)
    _run(vdas, 1.0, 15.0, 200, a_ego=1.0)
    assert abs(vdas.inner_pid.i) < 0.5

  def test_backward_compat_no_a_ego_arg(self):
    """Calling update() without a_ego still works (defaults to 0.0)."""
    vdas = VirtualDAS(dt=0.02)
    di = vdas.update(1.0, v_ego=15.0, prev_pedal_di=0.0)
    assert np.isfinite(di)

  def test_prediction_clamps_one_frame_acceleration_spike(self):
    vdas = VirtualDAS(dt=0.02)
    # A running estimator (the very first update only seeds the derivative).
    vdas.reset(measured_accel=0.0, commanded_accel=0.0)

    vdas.update(
      0.0, v_ego=15.0, prev_pedal_di=coast_di(15.0),
      a_ego=100.0, freeze_integrator=False,
    )

    future_time_s = float(np.interp(15.0, VDAS_FUTURE_T_BP, VDAS_FUTURE_T_V))
    assert vdas.a_ego_filter.x / vdas.dt > VDAS_EGO_JERK_MAX, 'the unclamped derivative is far above the bound'
    expected_future_accel_mps2 = vdas.a_ego_filter.x + VDAS_EGO_JERK_MAX * future_time_s
    # The proportional term is the predicted error itself (the trim saturates, so the integral is not comparable).
    assert vdas.inner_pid.p == pytest.approx(-expected_future_accel_mps2 * vdas.inner_pid.k_p)

  def test_first_update_does_not_differentiate_the_filter_seed(self):
    vdas = VirtualDAS(dt=0.02)

    vdas.update(0.0, v_ego=15.0, prev_pedal_di=coast_di(15.0), a_ego=1.0, freeze_integrator=True)

    assert vdas.inner_pid.p == pytest.approx(-vdas.a_ego_filter.x * vdas.inner_pid.k_p)


# --- Phase 3: feedforward table ---

class TestFeedforwardTable:

  def test_lookup_reproduces_the_table_at_its_breakpoints(self):
    for speed, row in zip(SPEED_BP, DEFAULT_TABLE, strict=True):
      for accel, expected in zip(ACCEL_BP, row, strict=True):
        got = feedforward_di(accel, speed)
        assert got == pytest.approx(expected, abs=1e-9), (
          f"Mismatch at speed={speed}, accel={accel}: got={got:.2f}, expected={expected:.2f}"
        )

  def test_lookup_is_bilinear_between_breakpoints_and_clamped_outside(self):
    assert feedforward_di(0.25, 8.5) == pytest.approx((10.8 + 17.0 + 16.0 + 22.0) / 4)
    assert feedforward_di(ACCEL_MAX + 1.0, 60.0) == DEFAULT_TABLE[-1][-1]
    assert feedforward_di(REGEN_MAX - 1.0, -3.0) == DEFAULT_TABLE[0][0]

  def test_coast_point_is_the_zero_acceleration_column(self):
    zero_column = ACCEL_BP.index(0.0)
    for speed, row in zip(SPEED_BP, DEFAULT_TABLE, strict=True):
      assert coast_di(speed) == row[zero_column]

  def test_table_stays_inside_the_pedal_domain_at_every_speed(self):
    for speed, row in zip(SPEED_BP, DEFAULT_TABLE, strict=True):
      assert min(row) >= PEDAL_DI_MIN
      assert max(row) <= float(np.interp(speed, PEDAL_BP, PEDAL_MAX_VALUES))

  def test_table_is_monotonic_in_acceleration_across_speeds(self):
    for speed in np.linspace(0.0, 40.0, 81):
      samples = [feedforward_di(accel, speed) for accel in np.linspace(REGEN_MAX, ACCEL_MAX, 161)]
      assert all(right >= left for left, right in zip(samples, samples[1:], strict=False)), speed
      near_zero = [feedforward_di(accel, speed) for accel in np.linspace(-0.3, 0.3, 121)]
      assert all(right > left for left, right in zip(near_zero, near_zero[1:], strict=False)), speed

  def test_vdas_uses_the_table(self, monkeypatch):
    inputs = _record_feedforward(monkeypatch, result=7.0)
    vdas = VirtualDAS(dt=0.02)
    vdas.reset(measured_accel=1.0, commanded_accel=1.0)

    di = vdas.update(1.0, v_ego=15.0, prev_pedal_di=6.0, a_ego=1.0, freeze_integrator=True)

    assert inputs == [pytest.approx(1.0)]
    assert di == 7.0


# --- Phase 4: Grade Estimation ---

class TestGradeEstimator:

  def test_flat_road_zero_compensation(self):
    ge = GradeEstimator(dt=0.02)
    for _ in range(100):
      pitch_comp = ge.update([0.0, 0.0, 0.0])
    assert abs(pitch_comp) < 0.01

  @pytest.mark.parametrize("pitch_deg", [3.0, -3.0])
  def test_grade_onset_compensates_in_the_grade_direction_then_washes_out(self, pitch_deg):
    """Entering a grade gives a transient bump with the sign of the pitch (uphill: more pedal); a sustained pitch,
    like a DC pitch bias, washes out and is left to the inner PI."""
    ge = GradeEstimator(dt=0.02)
    pitch = math.radians(pitch_deg)
    ge.update([0.0, 0.0, 0.0])
    compensations = [ge.update([0.0, pitch, 0.0]) for _ in range(1000)]

    peak = max(compensations, key=abs)
    assert math.copysign(1.0, peak) == math.copysign(1.0, pitch)
    assert all(comp * pitch >= 0.0 for comp in compensations)
    assert 0.1 < abs(peak) < abs(math.sin(pitch)) * 9.81
    assert abs(compensations[-1]) < 0.01

  def test_empty_orientation_graceful(self):
    ge = GradeEstimator(dt=0.02)
    assert ge.update([]) == 0.0
    assert ge.update(None) == 0.0
    assert ge.update([0.0, float('nan'), 0.0]) == 0.0

  def test_none_orientation_graceful(self):
    """VirtualDAS with orientation_ned=None should not crash."""
    vdas = VirtualDAS(dt=0.02)
    di = vdas.update(0.5, v_ego=15.0, prev_pedal_di=0.0, orientation_ned=None)
    assert np.isfinite(di)

  def test_pitch_compensation_clamped(self):
    """Transient pitch compensation should be clamped."""
    ge = GradeEstimator(dt=0.02)
    # Sudden large pitch change
    ge.update([0.0, 0.0, 0.0])
    for _ in range(100):
      pitch_comp = ge.update([0.0, math.radians(80.0), 0.0])
      assert abs(pitch_comp) <= MAX_PITCH_COMPENSATION + 1e-9

  def test_orientation_dropout_clears_the_transient(self):
    # The steady-grade hold-then-decay through a dropout went with the steady-grade term: a dropout now simply
    # clears the transient state, and reacquisition starts a new transient from the new pitch.
    ge = GradeEstimator(dt=0.02)
    for _ in range(5):
      before_dropout = ge.update([0.0, math.radians(4.45), 0.0])
    assert before_dropout > 0.1

    assert ge.update([]) == 0.0
    assert ge.pitch_hp.x == ge.pitch_hp._f1.x == ge.pitch_hp._f2.x == 0.0

    reacquired = ge.update([0.0, math.radians(-3.0), 0.0])
    assert -0.25 <= reacquired < 0.0

  def test_grade_does_not_change_net_acceleration_feedback(self):
    """Wheel-speed acceleration and planner targets remain in the net domain."""
    vdas = VirtualDAS(dt=0.02)
    pitch = math.radians(-3.0)  # downhill

    _run(vdas, 0.0, 15.0, 100, a_ego=0.5, orientation_ned=[0.0, pitch, 0.0])

    assert vdas.a_ego_filter.x == pytest.approx(0.5, abs=0.01)

  def test_reset_clears_grade(self):
    ge = GradeEstimator(dt=0.02)
    for _ in range(100):
      ge.update([0.0, math.radians(5.0), 0.0])
    assert abs(ge.pitch_hp._f2.x) > 0.01

    ge.reset()

    assert ge.pitch_hp.x == ge.pitch_hp._f1.x == ge.pitch_hp._f2.x == 0.0
    assert ge.update([]) == 0.0
    assert ge.update([0.0, 0.0, 0.0]) == 0.0


class TestVDASDomainBoundaries:

  def test_residual_feedback_enters_feedforward_in_acceleration_domain(self, monkeypatch):
    desired_acceleration_mps2 = 0.4
    feedforward_sentinel_di = 10.0
    pedal_outputs_di = []
    vdas = VirtualDAS(dt=0.02)
    vdas.reset(
      measured_accel=0.0,
      commanded_accel=desired_acceleration_mps2,
    )
    feedforward_inputs_mps2 = _record_feedforward(monkeypatch, result=feedforward_sentinel_di)

    for _ in range(100):
      pedal_outputs_di.append(vdas.update(
        desired_acceleration_mps2,
        v_ego=20.0,
        prev_pedal_di=feedforward_sentinel_di,
        a_ego=0.0,
        freeze_integrator=False,
      ))

    assert len(feedforward_inputs_mps2) == 100
    assert feedforward_inputs_mps2[-1] > desired_acceleration_mps2 + 0.05, (
      "sustained acceleration error did not move the feedforward input: "
      + f"got {feedforward_inputs_mps2[-1]:.3f} m/s^2"
    )
    assert pedal_outputs_di == [feedforward_sentinel_di] * 100

  def test_engage_effort_limits_include_grade_compensation(self, monkeypatch):
    vdas = VirtualDAS(dt=0.02)
    for _ in range(200):
      vdas.observe(0.0, [0.0, 0.0, 0.0])
    vdas.reset(
      measured_accel=0.0,
      commanded_accel=0.0,
      preserve_grade=True,
    )
    feedforward_inputs_mps2 = _record_feedforward(monkeypatch, result=0.0)
    # Cresting onto a 3° grade on the engage frame: the transient compensation is positive ...
    orientation_ned = [0.0, math.radians(3.0), 0.0]
    probe = GradeEstimator(dt=0.02)
    probe.update([0.0, 0.0, 0.0])
    assert probe.update(orientation_ned) > 0.02

    pedal_di = vdas.update(
      0.0,
      v_ego=15.0,
      prev_pedal_di=0.0,
      a_ego=0.0,
      freeze_integrator=True,
      orientation_ned=orientation_ned,
      accel_effort_limits=(0.0, 0.0),
    )

    # ... and still inside the engage limits.
    assert feedforward_inputs_mps2 == [0.0]
    assert pedal_di == pytest.approx(0.0)

  def test_engage_pedal_ramp_limit_applies_after_feedforward(self, monkeypatch):
    vdas = VirtualDAS(dt=0.02)
    _record_feedforward(monkeypatch, result=20.0)

    pedal_di = vdas.update(
      0.0,
      v_ego=15.0,
      prev_pedal_di=0.0,
      a_ego=0.0,
      freeze_integrator=True,
      pedal_ramp_rate_up=0.9,
    )

    assert pedal_di == pytest.approx(0.9)
    assert vdas.pedal_ramp_limited_up

  @pytest.mark.parametrize("limits", [(0.1, 0.0), (REGEN_MAX - 0.1, 0.0), (0.0, ACCEL_MAX + 0.1),
                                      (float('nan'), 0.0), (0.0, float('inf'))])
  def test_effort_limits_outside_the_physical_range_are_refused(self, limits):
    vdas = VirtualDAS(dt=0.02)
    with pytest.raises(ValueError):
      vdas.update(0.0, v_ego=15.0, prev_pedal_di=0.0, accel_effort_limits=limits)

  @pytest.mark.parametrize("ramp", [-0.1, PEDAL_RAMP_RATE_UP + 0.1, float('nan')])
  def test_pedal_ramp_limit_outside_the_physical_range_is_refused(self, ramp):
    vdas = VirtualDAS(dt=0.02)
    with pytest.raises(ValueError):
      vdas.update(0.0, v_ego=15.0, prev_pedal_di=0.0, pedal_ramp_rate_up=ramp)

  def test_pid_starts_with_acceleration_domain_limits(self):
    vdas = VirtualDAS(dt=0.02)

    assert vdas.inner_pid.pos_limit == ACCEL_MAX
    assert vdas.inner_pid.neg_limit == REGEN_MAX

  @pytest.mark.parametrize(("base_effort_mps2", "seeded_integral_mps2", "authority_rail_mps2"), [
    (ACCEL_MAX, 0.5, ACCEL_MAX),
    (REGEN_MAX, -0.5, REGEN_MAX),
  ])
  def test_retained_integral_is_clipped_to_remaining_acceleration_authority(
      self, base_effort_mps2, seeded_integral_mps2, authority_rail_mps2):
    vdas = VirtualDAS(dt=0.02)
    initial_pedal_di = feedforward_di(base_effort_mps2, v_ego=15.0)
    vdas.reset(
      measured_accel=base_effort_mps2,
      commanded_accel=base_effort_mps2,
    )
    vdas.inner_pid.i = seeded_integral_mps2

    vdas.update(
      base_effort_mps2,
      v_ego=15.0,
      prev_pedal_di=initial_pedal_di,
      a_ego=base_effort_mps2,
      freeze_integrator=True,
    )

    expected_retained_integral_mps2 = authority_rail_mps2 - base_effort_mps2
    assert vdas.inner_pid.i == pytest.approx(expected_retained_integral_mps2)

  def test_physical_pedal_rail_freezes_and_unwinds_acceleration_integral(self, monkeypatch):
    # A map steeper than the pedal profile (the fitted table never asks for more than the profile allows).
    def high_table(acceleration_effort_mps2, _v_ego):
      return float(np.interp(acceleration_effort_mps2, [REGEN_MAX, 0.0, ACCEL_MAX],
                             [PEDAL_DI_MIN, 0.0, max(PEDAL_MAX_VALUES)]))

    _record_feedforward(monkeypatch, result=high_table)
    vdas = VirtualDAS(dt=0.02)

    v_ego = 0.0
    desired_acceleration_mps2 = 1.5
    max_profile_pedal_di = float(np.interp(v_ego, PEDAL_BP, PEDAL_MAX_VALUES))
    assert high_table(desired_acceleration_mps2, v_ego) > max_profile_pedal_di

    initial_integral_mps2 = 0.2
    vdas.reset(
      measured_accel=0.0,
      commanded_accel=desired_acceleration_mps2,
    )
    vdas.inner_pid.i = initial_integral_mps2

    pedal_outputs_di = []
    for _ in range(20):
      pedal_outputs_di.append(vdas.update(
        desired_acceleration_mps2,
        v_ego=v_ego,
        prev_pedal_di=max_profile_pedal_di,
        a_ego=0.0,
        freeze_integrator=False,
      ))

    assert pedal_outputs_di == [max_profile_pedal_di] * 20
    # Frozen against the rail: only the slow bleed toward zero acts on it, it never grows.
    assert vdas.inner_pid.i == pytest.approx(initial_integral_mps2 - 20 * VDAS_ACCEL_PID_UNWIND), (
      f"integral grew against the physical pedal rail: {initial_integral_mps2:.3f} -> {vdas.inner_pid.i:.3f}"
    )
    frozen_integral_mps2 = vdas.inner_pid.i

    reversed_measurement_mps2 = 2.0
    vdas.a_ego_filter.x = reversed_measurement_mps2
    vdas.prev_a_ego_filtered = reversed_measurement_mps2
    vdas.update(
      desired_acceleration_mps2,
      v_ego=v_ego,
      prev_pedal_di=max_profile_pedal_di,
      a_ego=reversed_measurement_mps2,
      freeze_integrator=False,
    )

    assert vdas.inner_pid.i < frozen_integral_mps2 - VDAS_ACCEL_PID_UNWIND - 1e-6, 'more than the bleed alone'

  @pytest.mark.parametrize(("target_acceleration_mps2", "measured_acceleration_mps2"), [
    (ACCEL_MAX, -1.0),
    (REGEN_MAX, 1.0),
  ])
  def test_feedback_respects_remaining_acceleration_authority(
      self, monkeypatch, target_acceleration_mps2, measured_acceleration_mps2):
    vdas = VirtualDAS(dt=0.02)
    initial_pedal_di = feedforward_di(target_acceleration_mps2, v_ego=15.0)
    vdas.reset(
      measured_accel=measured_acceleration_mps2,
      commanded_accel=target_acceleration_mps2,
    )
    feedforward_inputs_mps2 = _record_feedforward(monkeypatch)

    _run(vdas, target_acceleration_mps2, 15.0, 300, prev_pedal_di=initial_pedal_di,
         a_ego=measured_acceleration_mps2, freeze_integrator=False)

    assert len(feedforward_inputs_mps2) == 300
    assert min(feedforward_inputs_mps2) >= REGEN_MAX
    assert max(feedforward_inputs_mps2) <= ACCEL_MAX
    if target_acceleration_mps2 == ACCEL_MAX:
      assert vdas.inner_pid.i <= 1e-12, (
        f"positive integral {vdas.inner_pid.i:.3f} exceeded zero remaining acceleration authority"
      )
    else:
      assert vdas.inner_pid.i >= -1e-12, (
        f"negative integral {vdas.inner_pid.i:.3f} exceeded zero remaining regen authority"
      )

  @pytest.mark.parametrize((
    "target_acceleration_mps2",
    "initial_integral_mps2",
    "forced_feedforward_di",
    "previous_pedal_di",
    "expected_pedal_di",
    "reversed_measurement_mps2",
    "blocked_direction",
  ), [
    (0.5, 0.2, 60.0, 0.0, PEDAL_RAMP_RATE_UP, 1.5, 1.0),
    (-0.5, -0.2, PEDAL_DI_MIN, 50.0, 50.0 - PEDAL_RAMP_RATE_DOWN, -1.5, -1.0),
  ])
  def test_final_di_slew_backstop_freezes_and_unwinds_acceleration_integral(
      self, monkeypatch, target_acceleration_mps2, initial_integral_mps2,
      forced_feedforward_di, previous_pedal_di, expected_pedal_di,
      reversed_measurement_mps2, blocked_direction):
    vdas = VirtualDAS(dt=0.02)
    vdas.reset(
      measured_accel=0.0,
      commanded_accel=target_acceleration_mps2,
    )
    vdas.inner_pid.i = initial_integral_mps2
    _record_feedforward(monkeypatch, result=forced_feedforward_di)

    pedal_di = vdas.update(
      target_acceleration_mps2,
      v_ego=20.0,
      prev_pedal_di=previous_pedal_di,
      a_ego=0.0,
      freeze_integrator=False,
    )

    assert pedal_di == pytest.approx(expected_pedal_di)
    # Frozen against the slew limit: one update of bleed toward zero, no growth into the blocked request.
    frozen_integral_mps2 = initial_integral_mps2 - blocked_direction * VDAS_ACCEL_PID_UNWIND
    assert vdas.inner_pid.i == pytest.approx(frozen_integral_mps2), (
      f"integral grew into a blocked DI request: {initial_integral_mps2:.3f} -> {vdas.inner_pid.i:.3f}"
    )

    vdas.a_ego_filter.x = reversed_measurement_mps2
    vdas.prev_a_ego_filtered = reversed_measurement_mps2
    vdas.update(
      target_acceleration_mps2,
      v_ego=20.0,
      prev_pedal_di=previous_pedal_di,
      a_ego=reversed_measurement_mps2,
      freeze_integrator=False,
    )

    assert (vdas.inner_pid.i - (frozen_integral_mps2 - blocked_direction * VDAS_ACCEL_PID_UNWIND)) * blocked_direction < -1e-6

  def test_transient_grade_compensation_enters_feedforward_in_acceleration_domain(self):
    class FixedGradeEstimator:
      def update(self, _orientation_ned):
        return 0.2

    vdas = VirtualDAS(dt=0.02)
    vdas.reset(measured_accel=0.4, commanded_accel=0.4)
    vdas.grade_estimator = FixedGradeEstimator()
    expected_di = feedforward_di(0.6, v_ego=20.0)

    pedal_di = vdas.update(
      0.4, v_ego=20.0, prev_pedal_di=expected_di,
      a_ego=0.4, freeze_integrator=False, orientation_ned=[0.0, 0.0, 0.0],
    )

    assert pedal_di == pytest.approx(expected_di)
    assert vdas.inner_pid.i == pytest.approx(0.0)

  def test_engage_reset_starts_estimator_from_measured_acceleration(self):
    # StarPilot port: PreAPPedalControl stands in for NAP's PreAPLongController; CarState/CarControl carry
    # the fields its gating reads and the pedal feedback is a healthy, commandable stand-in.
    from opendbc.car.tesla.preap.pedal_contract import PedalCalibration
    from opendbc.car.tesla.preap.pedal_control import PreAPPedalControl

    controller = PreAPPedalControl(PedalCalibration(1., 0., 2))
    measured_acceleration = 0.7
    cc = SimpleNamespace(
      actuators=SimpleNamespace(accel=0.0),
      enabled=True,
      longActive=False,
      orientationNED=[],
    )
    cs = SimpleNamespace(
      cruiseEnabled=True,
      enableLongControl=True,
      out=SimpleNamespace(vEgo=15.0, vEgoRaw=15.0, aEgo=measured_acceleration, gasPressed=False, brakePressed=False,
                          canValid=True, canTimeout=False, accFaulted=False, doorOpen=False,
                          steerFaultPermanent=False, steeringDisengage=False),
      cruise_buttons=0,
      prev_cruise_buttons=0,
      pedal_feedback=SimpleNamespace(ready=lambda _now_ns: True, commandable=lambda _now_ns: True, state=0,
      note_tx=lambda _enabled, _now_ns: None, echo_ns=2 ** 62,
                                     value=0.0, torque_level=0.0),
      preap_accel_max=0.9,
      pccEvent=None,
      preap_cc_cancel_needed=False,
    )

    controller.update(cc, cs, 1, 0)

    assert controller.vdas.a_ego_filter.x == pytest.approx(0.0)
    assert controller.vdas.prev_a_ego_filtered == pytest.approx(0.0)

    # NAP seeds the estimator with the measured acceleration when the first update is the engage itself. The port
    # always sends a disabled frame first and observes during it, so the estimator is already running at engage
    # (NAP's own behavior once it has observed): it must continue from there without a jump, and the commanded
    # acceleration still starts from zero.
    cc.longActive = True
    controller.update(cc, cs, 2, 0)
    warm = controller.vdas.a_ego_filter.x
    assert 0.0 < warm < measured_acceleration
    controller.update(cc, cs, 4, 0)

    assert warm < controller.vdas.a_ego_filter.x < measured_acceleration
    assert controller.vdas.last_a_cmd == pytest.approx(0.0)
    # The cold-start seeding itself is still NAP's:
    cold = VirtualDAS(dt=0.02)
    cold.reset(measured_accel=measured_acceleration, commanded_accel=0.0, preserve_grade=True)
    assert cold.a_ego_filter.x == pytest.approx(measured_acceleration)
    assert cold.prev_a_ego_filtered == pytest.approx(measured_acceleration)

  def test_preserved_grade_reset_keeps_acceleration_filter_in_net_domain(self):
    vdas = VirtualDAS(dt=0.02)
    measured_acceleration = 0.1
    orientation_ned = [0.0, math.radians(5.0), 0.0]
    for _ in range(300):
      vdas.observe(measured_acceleration, orientation_ned)

    assert vdas.a_ego_filter.x == pytest.approx(measured_acceleration, abs=0.01)
    warm_pitch_state = vdas.grade_estimator.pitch_hp._f2.x
    assert warm_pitch_state > 0.05

    vdas.reset(measured_accel=measured_acceleration, commanded_accel=0.0, preserve_grade=True)

    assert vdas.a_ego_filter.x == pytest.approx(measured_acceleration, abs=0.01)
    assert vdas.prev_a_ego_filtered == pytest.approx(measured_acceleration, abs=0.01)
    assert vdas.last_a_cmd == pytest.approx(0.0)
    assert vdas.grade_estimator.pitch_hp._f2.x == warm_pitch_state, 'the pitch filters are kept'

    vdas.reset(measured_accel=measured_acceleration, commanded_accel=0.0)
    assert vdas.grade_estimator.pitch_hp._f2.x == 0.0
