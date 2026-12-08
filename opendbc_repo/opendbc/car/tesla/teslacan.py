from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.tesla.values import CANBUS, CarControllerParams


# Gentle slowing. The car holds its speed while it is less than about 1.9 % over DAS_setSpeed (0.10 m/s at 13-15 mph,
# 0.25 at 30 mph, 0.43 at 50 mph, 0.58 at 67 mph; a Model 3 over five drives), so with the set speed at v_ego + accel a
# request between -0.08 and -0.35 m/s^2 came out as about -0.05. While slowing is asked the set speed is kept under the
# current speed by the larger of two gaps, so DAS_accelMin is what sets how hard the car slows:
# - 0.75 m/s, built up from nothing at 15 mph to the whole 0.75 m/s at 30 mph;
# - 2.5 % of the speed (1.3 times the band, the margin that worked at 60-74 mph: -0.15 asked, -0.17 delivered), built up
#   from nothing at 9 mph to the whole 2.5 % at 13 mph. A fixed 0.75 m/s alone would run out at about 88 mph.
# The 0.75 m/s gap is the larger from 19 to 67 mph. At or below 9 mph there is no gap: weak requests were already
# followed there (-0.19 asked, -0.19 delivered), and stop-start traffic gets v_ego + accel as before. The gap builds over
# the first 0.05 m/s^2 of a request and with speed, so the set speed never steps.
SLOWING_SET_SPEED_GAP = 0.75  # m/s
SLOWING_FULL_GAP_ACCEL = -0.05  # m/s^2
SLOWING_GAP_START_SPEED = 15 * CV.MPH_TO_MS  # the 0.75 m/s gap starts building here
SLOWING_GAP_FULL_SPEED = 30 * CV.MPH_TO_MS  # the full 0.75 m/s from this speed up
SLOWING_GAP_FRACTION = 0.025  # of the current speed, at least
SLOWING_FRACTION_START_SPEED = 9 * CV.MPH_TO_MS  # no gap at or below this speed
SLOWING_FRACTION_FULL_SPEED = 13 * CV.MPH_TO_MS  # the whole 2.5 % from this speed up


def slowing_speed_share(v_ego: float) -> float:
  return min(1.0, max(0.0, (v_ego - SLOWING_GAP_START_SPEED) / (SLOWING_GAP_FULL_SPEED - SLOWING_GAP_START_SPEED)))


def slowing_gap(v_ego: float) -> float:
  """How far under the current speed (m/s) the set speed goes for a slowing request of 0.05 m/s^2 or more."""
  fraction_share = min(1.0, max(0.0, (v_ego - SLOWING_FRACTION_START_SPEED) / (SLOWING_FRACTION_FULL_SPEED - SLOWING_FRACTION_START_SPEED)))
  return max(SLOWING_SET_SPEED_GAP * slowing_speed_share(v_ego), SLOWING_GAP_FRACTION * v_ego * fraction_share)


def slowing_set_speed_offset(accel: float, v_ego: float) -> float:
  """The set speed relative to the current speed (m/s) for this request; equal to accel except for gentle slowing."""
  if not accel < 0:
    return accel
  gap = slowing_gap(v_ego) * min(1.0, accel / SLOWING_FULL_GAP_ACCEL)
  return min(accel, -gap)


class TeslaCAN:
  def __init__(self, CP, packer):
    self.CP = CP
    self.packer = packer

  def create_steering_control(self, angle, enabled):
    values = {
      "DAS_steeringAngleRequest": -angle,
      "DAS_steeringHapticRequest": 0,
      "DAS_steeringControlType": 1 if enabled else 0,  # ANGLE_CONTROL
    }

    return self.packer.make_can_msg("DAS_steeringControl", CANBUS.party, values)

  def create_longitudinal_command(self, acc_state, accel, counter, v_ego, active, *, gas_pressed=False, cruise_override=False):
    # Gentle slowing: while openpilot controls the speed, the set speed is kept clear of the car's hold band, so the car
    # follows DAS_accelMin (Model 3, Model Y and Model X: every car that sends this message).
    offset = slowing_set_speed_offset(accel, v_ego) if active else accel
    set_speed = min(max(v_ego + offset, 0) * CV.MS_TO_KPH, 400)

    # Jerk limits around the accelerator: both are 0 while the pedal is down or the Tesla reports OVERRIDE, and full
    # at all other times. With full limits under the pedal the Tesla sometimes stayed in OVERRIDE
    # 0.5-0.7 s after the pedal was fully up and regen-braked in that time (Model 3: -2.1 m/s^2 for -0.6 asked); with
    # zero limits it handed back within 0.2 s, close to zero torque, and then followed the request. The comma can't
    # brake under the pedal anyway, and nothing is held back after the hand-back, so braking is never slowed (the
    # 1 s ramp of commaai/opendbc#3249 is not used: the dip formed during it).
    jerk = 0. if gas_pressed or cruise_override else CarControllerParams.JERK_LIMIT_MAX

    values = {
      "DAS_setSpeed": set_speed,
      "DAS_accState": acc_state,
      "DAS_aebEvent": 0,
      "DAS_jerkMin": -jerk,
      "DAS_jerkMax": jerk,
      "DAS_accelMin": accel,
      "DAS_accelMax": max(accel, 0),
      "DAS_controlCounter": counter,
    }
    return self.packer.make_can_msg("DAS_control", CANBUS.party, values)

  def create_steering_allowed(self):
    values = {
      "APS_eacAllow": 1,
    }

    return self.packer.make_can_msg("APS_eacMonitor", CANBUS.party, values)


def tesla_checksum(address: int, sig, d: bytearray) -> int:
  checksum = (address & 0xFF) + ((address >> 8) & 0xFF)
  checksum_byte = sig.start_bit // 8
  for i in range(len(d)):
    if i != checksum_byte:
      checksum += d[i]
  return checksum & 0xFF
