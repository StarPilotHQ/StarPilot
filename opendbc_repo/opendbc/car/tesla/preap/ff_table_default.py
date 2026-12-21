"""Default feedforward lookup table for VirtualDAS.

Monotonic 2D table mapping (speed, accel effort) -> pedal_di. The a = 0.0 column is the zero-net-acceleration pedal
(aero and rolling drag included), so no runtime zero-torque shift is applied.

Rows 5, 12 and 20 m/s are fitted on this car (2014 Model S P85, standard regen): about 19,000 steady 10 Hz samples
from routes 00000070, 0000007b-0000007e (2026-12-19/20), DI_pedalPos (0x108) against aEgo 0.4 s later plus the grade
from deviceMotion pitch, median per 0.25 m/s^2 bin (5 m/s positive side smoothed where neighbouring bins disagreed).
The interceptor calibration in use maps a commanded DI to DI_pedalPos within about 1 DI, so the car's own pedal map is
the table. Spread around the fit is about 1 DI at 12-20 m/s. Above 1.25 m/s^2 the 12 and 20 m/s rows are extrapolated
(few samples). The 30 m/s row is the 20 m/s row plus 4 DI (230 samples at 26-34 m/s agree to 0.6 DI); 40 m/s adds 3
more and is not measured. The 0 m/s row and the -1.5 column (full regen) are NotAutopilot's, unchanged.

The previous table (NotAutopilot's, with a 20 m/s row edited in the 2026-12-15 merge) asked for 7.3 DI to hold speed
at 20 m/s, where this car needs about 17.6: about -0.9 m/s^2 of regen when the plan asked for none.
"""

# Speed breakpoints (m/s) — matches PEDAL_BP in pedal_dynamics
SPEED_BP = [0.0, 5.0, 12.0, 20.0, 30.0, 40.0]

# Acceleration breakpoints (m/s²) — from REGEN_MAX to ACCEL_MAX
ACCEL_BP = [-1.5, -1.0, -0.5, 0.0, 0.5, 1.0, 1.5, 2.0, 2.5]

# pedal_di values: DEFAULT_TABLE[speed_idx][accel_idx]
#          -1.5  -1.0  -0.5   0.0   0.5   1.0   1.5   2.0   2.5
DEFAULT_TABLE = [
  [-5.0, -3.5, -2.0,  0.0,  4.0,  8.0, 12.0, 16.0, 20.0],  #  0 m/s (NotAutopilot)
  [-5.0,  2.8,  5.2, 10.8, 17.0, 22.2, 24.5, 27.5, 30.5],  #  5 m/s
  [-5.0,  5.2,  9.6, 16.0, 22.0, 26.0, 29.6, 33.0, 36.5],  # 12 m/s
  [-5.0,  6.8, 10.8, 17.6, 22.0, 26.0, 29.6, 33.2, 36.8],  # 20 m/s
  [-5.0,  8.8, 14.8, 21.6, 26.0, 30.0, 33.6, 37.2, 40.8],  # 30 m/s (20 m/s + 4)
  [-5.0, 10.8, 17.8, 24.6, 29.0, 33.0, 36.6, 40.2, 43.8],  # 40 m/s (extrapolated)
]
