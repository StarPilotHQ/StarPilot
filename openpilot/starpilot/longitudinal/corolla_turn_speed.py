"""Speed ceiling for planned turns tighter than Corolla TSS2 steering torque can hold."""

import math

import numpy as np

MAX_LATERAL_ACCEL = 2.5
MIN_CURVATURE = 0.03
HOLD_SPEEDS = (5.5, 8.3, 12.5, 15.0)
HOLD_LATERAL_ACCEL = (1.2, 1.6, 1.9, 2.0)


def holdable_speed(curvature: float, limit: float) -> float:
  speed = math.sqrt(limit / curvature)
  for _ in range(6):
    speed = math.sqrt(min(limit, float(np.interp(speed, HOLD_SPEEDS, HOLD_LATERAL_ACCEL))) / curvature)
  return speed
