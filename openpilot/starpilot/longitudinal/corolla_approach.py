"""Curve approach tuning for the gas Corolla TSS2."""

from openpilot.starpilot.curve_speed.target import ComfortShape
from openpilot.starpilot.longitudinal.toyota_output_policy import corolla_eligible

# The steering torque limit is reached near 2.2 m/s^2 of lateral acceleration.
COMFORT_CURVATURES = (0.0026, 0.006)
COMFORT_LATERAL_ACCEL = (2.0, 1.8)


def comfort_shape(cp) -> ComfortShape | None:
  return ComfortShape(COMFORT_CURVATURES, COMFORT_LATERAL_ACCEL) if corolla_eligible(cp) else None
