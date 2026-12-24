"""The Clarity's brake command, from its measured brake curve."""
import numpy as np

from opendbc.car.honda.values import CAR, HondaFlags

# Decel (m/s2) against COMPUTER_BRAKE_HYBRID, measured at 5-35 mph with openpilot braking alone. Regen carries it
# linearly to ~52, then saturates, and friction does the rest. The last point is extrapolated from the fit.
DECEL_BP = [0.0, 0.3, 0.7, 1.0, 1.27, 1.5, 1.7, 1.85, 2.2, 2.55, 2.7, 3.3]
COMMAND_V = [0.0, 8.0, 22.0, 38.0, 52.0, 95.0, 112.0, 130.0, 150.0, 170.0, 200.0, 320.0]
BRAKE_MAX = 320  # the stock ACC camera's own maximum, and the panda's limit


def hybrid_brake(CP) -> bool:
  return CP.carFingerprint == CAR.HONDA_CLARITY and bool(CP.flags & HondaFlags.HYBRID)


def brake_command(brake_fraction: float, v_ego: float) -> int:
  """brake_fraction is decel / 4.8, as compute_gb_honda_nidec gives it, with the wind already taken off."""
  measured = float(np.interp(brake_fraction * 4.8, DECEL_BP, COMMAND_V))
  # The curve was not measured below 5 mph, where regen fades out. The linear command stays the minimum there.
  linear = brake_fraction * 256.0 * float(np.interp(v_ego, [1.3, 3.0], [1.0, 0.0]))
  return int(np.clip(max(measured, linear), 0, BRAKE_MAX))
