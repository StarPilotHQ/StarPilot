"""Speed ceiling for planned turns tighter than Corolla TSS2 steering torque can hold."""

import math

import numpy as np

from openpilot.starpilot.longitudinal.toyota_output_policy import corolla_eligible
from openpilot.selfdrive.modeld.constants import ModelConstants

MAX_LATERAL_ACCEL = 2.5
MIN_CURVATURE = 0.03
MIN_SPEED = 4.5
ENTRY_DECEL = 1.5
MAX_EGO_SPEED = 14.0
HORIZON_SECONDS = 4.0
HOLD_SECONDS = 0.5
SUSTAINED_MIN_CURVATURE = 0.008
SUSTAINED_MAX_EGO_SPEED = 25.0
HOLD_SPEEDS = (5.5, 8.3, 12.5, 15.0)
HOLD_LATERAL_ACCEL = (1.2, 1.6, 1.9, 2.0)
TURN_STARTED_FRACTION = 0.6
BEND_DECEL = 0.8
BEND_HORIZON_SECONDS = 8.0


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


def planned_bend_points(model) -> list[tuple[float, float]] | None:
  """Distance along the plan and curvature held over two neighboring steps, out to the bend horizon."""
  try:
    speeds, rates = list(model.velocity.x), list(model.orientationRate.z)
    xs, ys = list(model.position.x), list(model.position.y)
    if not (len(speeds) == len(rates) == len(xs) == len(ys) == ModelConstants.IDX_N):
      return None
    points, distance, prev = [], 0.0, (0.0, 0.0)
    for stamp, speed, rate, x, y in zip(ModelConstants.T_IDXS, speeds, rates, xs, ys, strict=True):
      if stamp > BEND_HORIZON_SECONDS:
        break
      if not all(math.isfinite(v) for v in (speed, rate, x, y)):
        return None
      distance += math.hypot(x - prev[0], y - prev[1])
      prev = (x, y)
      points.append((distance, abs(rate) / max(speed, 2.0)))
    return [(d, min(k, k_next)) for (d, k), (_, k_next) in zip(points, points[1:], strict=False)]
  except (AttributeError, TypeError, ValueError):
    return None


def bend_ceiling(model) -> float | None:
  """Speed now that still slows to what 1500 can hold by each bend point, braking at BEND_DECEL."""
  points = planned_bend_points(model)
  if not points:
    return None
  limits = [math.sqrt(max(holdable_speed(k, MAX_LATERAL_ACCEL), MIN_SPEED) ** 2 + 2.0 * BEND_DECEL * d)
            for d, k in points if k >= SUSTAINED_MIN_CURVATURE]
  return min(limits) if limits else None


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

  def update(self, model, v_ego: float, dt: float, active: bool, signaling: bool = False) -> float | None:
    if signaling:
      self.sustained = None
      return self._tight(model, v_ego, dt, active)
    self._tight(model, v_ego, dt, False)
    return self._sustained(model, v_ego, active)

  def _sustained(self, model, v_ego: float, active: bool) -> float | None:
    """Brake for a road bend early enough to reach what the steering can hold before the bend, not at its apex."""
    self.sustained = bend_ceiling(model) if active and math.isfinite(v_ego) and 0.0 <= v_ego <= SUSTAINED_MAX_EGO_SPEED else None
    return self.sustained

  def _tight(self, model, v_ego: float, dt: float, active: bool) -> float | None:
    planned = planned_curvatures(model) if active and math.isfinite(v_ego) and 0.0 <= v_ego <= MAX_EGO_SPEED else None
    curvature, present = planned if planned is not None else (None, 0.0)
    if curvature is not None and curvature >= MIN_CURVATURE:
      self.hold = HOLD_SECONDS
      if self.released or present >= TURN_STARTED_FRACTION * curvature:
        self.ceiling, self.released = None, True
      else:
        target = max(math.sqrt(MAX_LATERAL_ACCEL / curvature), MIN_SPEED)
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
