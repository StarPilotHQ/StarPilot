"""Speed ceiling for planned turns tighter than Corolla TSS2 steering torque can hold."""

import math

from opendbc.car.toyota.values import CAR
from openpilot.selfdrive.modeld.constants import ModelConstants

MAX_LATERAL_ACCEL = 1.4
MIN_CURVATURE = 0.03
MIN_SPEED = 4.0
MAX_EGO_SPEED = 14.0
HORIZON_SECONDS = 4.0
HOLD_SECONDS = 0.5
APEX_FRACTION = 0.95


def supported(cp) -> bool:
  return bool(getattr(cp, 'carFingerprint', None) == CAR.TOYOTA_COROLLA_TSS2 and getattr(cp, 'openpilotLongitudinalControl', False))


def planned_curvatures(model) -> tuple[float, float] | None:
  """Largest and present curvature, each held over two neighbouring model steps inside the horizon."""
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

  def reset(self):
    self.ceiling, self.hold, self.released = None, 0.0, False

  def update(self, model, v_ego: float, dt: float, active: bool) -> float | None:
    planned = planned_curvatures(model) if active and math.isfinite(v_ego) and 0.0 <= v_ego <= MAX_EGO_SPEED else None
    curvature, present = planned if planned is not None else (None, 0.0)
    if curvature is not None and curvature >= MIN_CURVATURE:
      self.hold = HOLD_SECONDS
      if self.released or present >= APEX_FRACTION * curvature:
        self.ceiling, self.released = None, True
      else:
        target = max(math.sqrt(MAX_LATERAL_ACCEL / curvature), MIN_SPEED)
        self.ceiling = target if self.ceiling is None else min(self.ceiling, target)
    elif self.hold > 0.0 and active:
      self.hold = max(self.hold - dt, 0.0)
      if self.hold == 0.0:
        self.ceiling, self.released = None, False
    else:
      self.reset()
    return self.ceiling
