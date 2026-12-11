"""Default feedforward lookup table for VirtualDAS.

Empirically fitted monotonic 2D table mapping (speed, accel) -> pedal_di.
The a = 0.0 column encodes zero-net-acceleration pedal DI (including aero and
rolling drag at each speed), so no runtime zero-torque shift is applied.
"""

# Speed breakpoints (m/s) — matches PEDAL_BP in pedal_dynamics
SPEED_BP = [0.0, 5.0, 12.0, 20.0, 30.0, 40.0]

# Acceleration breakpoints (m/s²) — from REGEN_MAX to ACCEL_MAX
ACCEL_BP = [-1.5, -1.0, -0.5, 0.0, 0.5, 1.0, 1.5, 2.0, 2.5]

# pedal_di values: DEFAULT_TABLE[speed_idx][accel_idx]
#          -1.5  -1.0  -0.5   0.0   0.5   1.0   1.5   2.0   2.5
DEFAULT_TABLE = [
  [-5.0, -3.5, -2.0,  0.0,  4.0,  8.0, 12.0, 16.0, 20.0],  #  0 m/s
  [-5.0, -0.5,  3.5,  8.0, 12.0, 15.5, 19.0, 22.5, 26.0],  #  5 m/s
  [-5.0,  1.5,  7.0, 13.0, 17.5, 21.0, 24.5, 28.0, 31.5],  # 12 m/s
  [-5.0,  1.5,  7.5, 13.4, 18.0, 21.7, 25.2, 28.7, 32.2],  # 20 m/s
  [-5.0,  3.0,  9.5, 15.4, 20.5, 25.0, 28.5, 32.0, 35.5],  # 30 m/s
  [-5.0,  5.0, 11.5, 17.4, 22.5, 27.0, 30.5, 34.0, 37.5],  # 40 m/s
]
