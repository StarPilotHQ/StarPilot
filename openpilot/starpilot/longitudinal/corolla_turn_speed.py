"""Speed ceiling for planned turns tighter than Corolla TSS2 steering torque can hold."""

import math

import numpy as np

from openpilot.starpilot.longitudinal.toyota_output_policy import corolla_eligible
from openpilot.selfdrive.modeld.constants import ModelConstants

MAX_LATERAL_ACCEL = 2.5
MIN_CURVATURE = 0.03
MIN_SPEED = 3.5
ENTRY_DECEL = 1.5
MAX_EGO_SPEED = 14.0
HORIZON_SECONDS = 4.0
HOLD_SECONDS = 0.5
APEX_FRACTION = 0.95
SUSTAINED_LATERAL_ACCEL = 2.0
SUSTAINED_MIN_CURVATURE = 0.008
SUSTAINED_MAX_EGO_SPEED = 25.0
HOLD_SPEEDS = (5.5, 8.3, 12.5, 15.0)
HOLD_LATERAL_ACCEL = (1.2, 1.6, 1.9, 2.0)


def supported(cp) -> bool:
  return corolla_eligible(cp)


def holdable_speed(curvature: float, limit: float) -> float:
  speed = math.sqrt(limit / curvature)
  for _ in range(6):
    speed = math.sqrt(min(limit, float(np.interp(speed, HOLD_SPEEDS, HOLD_LATERAL_ACCEL))) / curvature)
  return speed


def planned_curvatures(model) -> tuple[float, float] | None:
  """Largest and present curvature, each held over two neighboring model steps inside the horizon."""
  try:
    speeds, rates = list(model.velocity.x), list(model.orientationRate.z)
    if len(speeds) != ModelConstants.IDX_N or len(rates) != ModelConstants.IDX_N:
      return None
    values = []
    for stamp, speed, rate in zip(ModelConstants.T_IDXS, speeds, rates, strict=True):
      if stamp > HORIZON_SECONDS:
        break
      if not math.isfinite(speed) or not math.isfinite(rate):
        return None
      values.append(abs(rate) / max(speed, 2.0))
    held = [min(a, b) for a, b in zip(values, values[1:], strict=False)]
    return (max(held), held[0]) if held else None
  except (AttributeError, TypeError, ValueError):
    return None


def planned_curvature(model) -> float | None:
  planned = planned_curvatures(model)
  return planned[0] if planned is not None else None


class CorollaTurnSpeed:
  def __init__(self):
    self.ceiling = None
    self.hold = 0.0
    self.released = False
    self.sustained = None
    self.applied = None

  def reset(self):
    self.ceiling, self.hold, self.released, self.sustained, self.applied = None, 0.0, False, None, None

  def update(self, model, v_ego: float, dt: float, active: bool) -> float | None:
    tight = self._tight(model, v_ego, dt, active)
    sustained = self._sustained(model, v_ego, dt, active)
    return tight if sustained is None else sustained if tight is None else min(tight, sustained)

  def _sustained(self, model, v_ego: float, dt: float, active: bool) -> float | None:
    """Keep a long bend, such as a loop ramp, inside the lateral acceleration the steering can hold."""
    planned = planned_curvatures(model) if active and math.isfinite(v_ego) and 0.0 <= v_ego <= SUSTAINED_MAX_EGO_SPEED else None
    if planned is None:
      self.sustained = None
      return None
    curvature = planned[0]
    self.sustained = holdable_speed(curvature, SUSTAINED_LATERAL_ACCEL) if SUSTAINED_MIN_CURVATURE <= curvature < MIN_CURVATURE else None
    return self.sustained

  def _tight(self, model, v_ego: float, dt: float, active: bool) -> float | None:
    planned = planned_curvatures(model) if active and math.isfinite(v_ego) and 0.0 <= v_ego <= MAX_EGO_SPEED else None
    curvature, present = planned if planned is not None else (None, 0.0)
    if curvature is not None and curvature >= MIN_CURVATURE:
      self.hold = HOLD_SECONDS
      if self.released or present >= APEX_FRACTION * curvature:
        self.ceiling, self.released = None, True
      else:
        target = max(holdable_speed(curvature, MAX_LATERAL_ACCEL), MIN_SPEED)
        self.ceiling = target if self.ceiling is None else min(self.ceiling, target)
        self.applied = max(self.ceiling, (max(v_ego, self.ceiling) if self.applied is None else self.applied) - ENTRY_DECEL * dt)
    elif self.hold > 0.0 and active:
      self.hold = max(self.hold - dt, 0.0)
      if self.hold == 0.0:
        self.ceiling, self.released = None, False
    else:
      self.ceiling, self.hold, self.released = None, 0.0, False
    if self.ceiling is None:
      self.applied = None
    return self.applied
