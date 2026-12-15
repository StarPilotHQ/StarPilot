"""Virtual DAS — delay-compensated PI + 2D inverse feedforward pedal controller.

NotAutopilot naponsp-dev (opendbc 9908716, "simplify VirtualDAS to empirical 2D FF + delay-compensated PI"), with this
port's imports and the panda-matched pedal ceiling.
"""

import math

import numpy as np
from numpy import clip, interp

from opendbc.car.common.filter_simple import FirstOrderFilter, HighPassFilter
from opendbc.car.common.pid import PIDController
from opendbc.car.tesla.preap.constants import (
  VDAS_ACCEL_PID_UNWIND,
  VDAS_AEGO_FILTER_RC, VDAS_EGO_JERK_MAX, VDAS_FUTURE_T_BP, VDAS_FUTURE_T_V,
  VDAS_INNER_K_BP, VDAS_INNER_KI_V, VDAS_INNER_KP_V,
)
from opendbc.car.tesla.preap.ff_table_default import (
  ACCEL_BP as FF_ACCEL_BP, DEFAULT_TABLE as FF_DEFAULT_TABLE, SPEED_BP as FF_SPEED_BP,
)
from opendbc.car.tesla.preap.pedal_contract import pedal_max as profile_pedal_max
from opendbc.car.tesla.preap.pedal_dynamics import (
  ACCEL_MAX, PEDAL_DI_MIN, PEDAL_RAMP_RATE_DOWN, PEDAL_RAMP_RATE_UP, REGEN_MAX,
)

GRAVITY = 9.81
PITCH_HP_RC1 = 0.1
PITCH_HP_RC2 = 1.0
MAX_PITCH_COMPENSATION = 1.5
TRANSIENT_GRADE_GAIN = 0.85
REGEN_RELEASE_PEDAL_RATE = 12.5  # pedal DI per second

_MAX_PITCH_RAD = math.asin(MAX_PITCH_COMPENSATION / GRAVITY)
_FF_SPEED_BP = np.asarray(FF_SPEED_BP, dtype=float)
_FF_SPEED_IDXS = np.arange(len(FF_SPEED_BP), dtype=float)
_FF_ACCEL_BP = np.asarray(FF_ACCEL_BP, dtype=float)
_FF_TABLE = np.asarray(FF_DEFAULT_TABLE, dtype=float)


def feedforward_di(a_effort: float, v_ego: float) -> float:
  """Bilinear lookup over FF_SPEED_BP x FF_ACCEL_BP -> pedal DI."""
  si = float(interp(v_ego, _FF_SPEED_BP, _FF_SPEED_IDXS))
  si_lo = int(si)
  sf = si - si_lo
  di_lo = float(interp(a_effort, _FF_ACCEL_BP, _FF_TABLE[si_lo]))
  if sf == 0.0 or si_lo + 1 >= len(_FF_SPEED_BP):
    return di_lo
  di_hi = float(interp(a_effort, _FF_ACCEL_BP, _FF_TABLE[si_lo + 1]))
  return di_lo + sf * (di_hi - di_lo)


def coast_di(v_ego: float) -> float:
  """Zero-net-acceleration pedal DI at v_ego."""
  return feedforward_di(0.0, v_ego)


class GradeEstimator:
  """High-pass pitch transient feedforward, immune to DC pitch bias."""

  def __init__(self, dt: float = 0.02):
    self.dt = dt
    self.pitch_hp = HighPassFilter(0.0, PITCH_HP_RC1, PITCH_HP_RC2, dt)

  def update(self, orientation_ned: list | None) -> float:
    if orientation_ned is None or len(orientation_ned) < 2 or not math.isfinite(orientation_ned[1]):
      self.reset()
      return 0.0
    pitch = float(clip(orientation_ned[1], -_MAX_PITCH_RAD, _MAX_PITCH_RAD))
    self.pitch_hp.update(pitch)
    return float(clip(
      math.sin(self.pitch_hp.x) * GRAVITY * TRANSIENT_GRADE_GAIN,
      -MAX_PITCH_COMPENSATION,
      MAX_PITCH_COMPENSATION,
    ))

  def reset(self) -> None:
    self.pitch_hp.x = 0.0
    self.pitch_hp._f1.x = 0.0
    self.pitch_hp._f2.x = 0.0


class VirtualDAS:
  """Acceleration-feedback pedal controller for Pre-AP Tesla."""

  def __init__(self, dt: float = 0.02):
    self.dt = dt
    self.grade_estimator = GradeEstimator(dt=dt)
    self.inner_pid = PIDController(
      k_p=(VDAS_INNER_K_BP, VDAS_INNER_KP_V),
      k_i=(VDAS_INNER_K_BP, VDAS_INNER_KI_V),
      k_f=0.0,
      pos_limit=ACCEL_MAX,
      neg_limit=REGEN_MAX,
      rate=1.0 / dt,
    )
    self.a_ego_filter = FirstOrderFilter(0.0, VDAS_AEGO_FILTER_RC, dt)
    self.prev_a_ego_filtered = 0.0
    self.a_ego_initialized = False
    self.last_a_cmd = 0.0
    self.pedal_ramp_limited_up = False

  def update(self, a_cmd: float, v_ego: float, prev_pedal_di: float,
             a_ego: float = 0.0, freeze_integrator: bool = False,
             orientation_ned: list | None = None,
             accel_effort_limits: tuple[float, float] | None = None,
             pedal_ramp_rate_up: float = PEDAL_RAMP_RATE_UP) -> float:
    effort_min, effort_max = accel_effort_limits if accel_effort_limits is not None else (REGEN_MAX, ACCEL_MAX)
    if not (math.isfinite(effort_min) and math.isfinite(effort_max)
            and REGEN_MAX <= effort_min <= effort_max <= ACCEL_MAX):
      raise ValueError("acceleration-effort limits exceed the physical control range")
    if not (math.isfinite(pedal_ramp_rate_up) and 0.0 <= pedal_ramp_rate_up <= PEDAL_RAMP_RATE_UP):
      raise ValueError("pedal ramp limit exceeds the physical control range")

    self.last_a_cmd = float(clip(a_cmd, effort_min, effort_max))
    pitch_comp = self.grade_estimator.update(orientation_ned)
    base_effort = float(clip(self.last_a_cmd + pitch_comp, effort_min, effort_max))

    a_ego_filt = self.a_ego_filter.update(a_ego)
    if not self.a_ego_initialized:
      self.prev_a_ego_filtered = a_ego_filt
      self.a_ego_initialized = True
    j_ego = float(clip((a_ego_filt - self.prev_a_ego_filtered) / self.dt, -VDAS_EGO_JERK_MAX, VDAS_EGO_JERK_MAX))
    self.prev_a_ego_filtered = a_ego_filt
    future_t = float(interp(v_ego, VDAS_FUTURE_T_BP, VDAS_FUTURE_T_V))
    a_ego_future = a_ego_filt + j_ego * future_t

    error = self.last_a_cmd - a_ego_future
    if not freeze_integrator and self.inner_pid.i != 0.0:
      self.inner_pid.i -= min(abs(self.inner_pid.i), VDAS_ACCEL_PID_UNWIND) * math.copysign(1.0, self.inner_pid.i)

    self.inner_pid.neg_limit = effort_min - base_effort
    self.inner_pid.pos_limit = effort_max - base_effort
    self.inner_pid.i = float(clip(self.inner_pid.i, self.inner_pid.neg_limit, self.inner_pid.pos_limit))
    integral_before = self.inner_pid.i
    accel_trim = float(self.inner_pid.update(error, speed=v_ego, freeze_integrator=freeze_integrator))
    accel_effort = float(clip(base_effort + accel_trim, effort_min, effort_max))

    pedal_di_unclipped = feedforward_di(accel_effort, v_ego)
    # The same speed table the panda bounds every enabled frame by (pedal_contract.pedal_max).
    max_pedal_value = float(profile_pedal_max(v_ego))
    pedal_di_bounded = float(clip(pedal_di_unclipped, PEDAL_DI_MIN, max_pedal_value))
    # A deceleration request can still add pedal as the table backs out of regen.
    # Limit that release while the request is negative to avoid a sudden drop in deceleration.
    if self.last_a_cmd < 0.0:
      pedal_ramp_rate_up = min(pedal_ramp_rate_up, REGEN_RELEASE_PEDAL_RATE * self.dt)
    pedal_di = float(clip(pedal_di_bounded, prev_pedal_di - PEDAL_RAMP_RATE_DOWN, prev_pedal_di + pedal_ramp_rate_up))
    pedal_di = float(clip(pedal_di, PEDAL_DI_MIN, max_pedal_value))

    if ((pedal_di_bounded < pedal_di_unclipped and error > 0.0)
        or (pedal_di_bounded > pedal_di_unclipped and error < 0.0)
        or (pedal_di < pedal_di_bounded and error > 0.0)
        or (pedal_di > pedal_di_bounded and error < 0.0)):
      self.inner_pid.i = integral_before

    self.pedal_ramp_limited_up = pedal_di < pedal_di_bounded
    return pedal_di

  def observe(self, a_ego: float, orientation_ned: list | None = None) -> None:
    self.grade_estimator.update(orientation_ned)
    a_ego_filt = self.a_ego_filter.update(a_ego)
    self.prev_a_ego_filtered = a_ego_filt
    self.a_ego_initialized = True
    self.inner_pid.reset()

  def reset(self, measured_accel: float = 0.0, commanded_accel: float = 0.0,
            preserve_grade: bool = False) -> None:
    self.inner_pid.reset()
    self.last_a_cmd = commanded_accel
    self.pedal_ramp_limited_up = False
    if not preserve_grade:
      self.grade_estimator.reset()
    if not preserve_grade or not self.a_ego_initialized:
      self.a_ego_filter.x = measured_accel
      self.prev_a_ego_filtered = measured_accel
    self.a_ego_initialized = True
