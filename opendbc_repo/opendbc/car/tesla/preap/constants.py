# Safety-param words of the preAP mode (tesla_preap.h): bit 1 pedal, bit 2 radar, bit 4 radar position 1, bit 8 no-pedal
# ACC (aol.NO_PEDAL_ACC), bit 16 host radar config (radar position, EPAS type and donor VIN streamed on 0x560; the position
# bit is unused then). Host radar config is not combined with no-pedal ACC.
HOST_RADAR_CONFIG = 16
STOCK_WORDS = (0, 2, 6, 18)
RADAR_STOCK_WORDS = (2, 6, 18)
PEDAL_WORDS = (1, 3, 7, 19)
NO_PEDAL_ACC_WORDS = (8, 10, 14)
RADAR_WORDS = (2, 3, 6, 7, 10, 14, 18, 19)

# Pre-AP pedal accel envelopes, mapped to openpilot Driving Personality toggle.
# Breakpoints are speed in m/s; values are max accel in m/s².
# Aggressive matches Tinkla's Pre-AP pedal MadMax curve. Its extra 30 m/s
# point lies one third of the way from 1.2 at 25 m/s to 1.0 at 40 m/s.
ACCEL_PREAP_BP = [0.0, 1.3, 7.5, 15.0, 25.0, 30.0, 40.0]  # m/s
#                  0    3    17    33    56    67    90  mph
ACCEL_PREAP_PROFILES = {
  0: [0.3, 0.8, 1.1, 1.0, 0.85, 0.70, 0.70],  # aggressive
  1: [0.9, 0.9, 1.0, 0.9, 0.8, 0.6, 0.5],  # standard
  2: [0.8, 0.8, 0.9, 0.8, 0.7, 0.5, 0.45],  # relaxed
}

# When following a lead car, cap positive accel to these values regardless
# of personality. Prevents overshoot → regen → overshoot oscillation.
# Open road uses the full profile above; this only limits follow mode.
ACCEL_PREAP_FOLLOW = [0.8, 0.8, 0.9, 0.8, 0.7, 0.5, 0.45]

# Generic LongControl passes the planner acceleration target through with
# kf=1.0 and no feedback. VirtualDAS owns acceleration feedback and converts
# the target into pedal DI.
PEDAL_LONG_K_BP = [0.0, 3.0, 6.0, 35.0]
PEDAL_LONG_KP_V = [0.0, 0.0, 0.0, 0.0]
PEDAL_LONG_KI_V = [0.0, 0.0, 0.0, 0.0]

# Virtual DAS inner PI corrects residual acceleration tracking error before
# the acceleration-to-DI feedforward map. Error input and output trim are both
# m/s²: KP is dimensionless and KI is 1/s.
VDAS_INNER_K_BP = [0.0, 5.0, 25.0, 30.0, 35.0]
VDAS_INNER_KP_V = [0.25, 0.25, 0.25 - 0.05 * 20 / 30, 0.25 - 0.05 * 25 / 30, 0.20]
VDAS_INNER_KI_V = [0.40, 0.40, 0.38, 0.48, 0.45]

# Slow integral bleed toward zero (0.02 m/s²/s at 50 Hz).
VDAS_ACCEL_PID_UNWIND = 0.0004

# Delay compensation: predict a_ego this far into the future using
# estimated jerk. Longer at highway speed where powertrain is slower.
VDAS_FUTURE_T_BP = [2.0, 5.0]
VDAS_FUTURE_T_V = [0.25, 0.40]

# a_ego low-pass filter time constant (seconds). Smooths IMU noise
# without adding too much phase lag. Matches Toyota's 0.25s RC.
VDAS_AEGO_FILTER_RC = 0.25

# Physical bound on measured acceleration derivative used by delay prediction.
# Limits one-frame sensor/source discontinuities.
VDAS_EGO_JERK_MAX = 5.0  # m/s³
