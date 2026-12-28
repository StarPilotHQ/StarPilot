import math

import numpy as np

from opendbc.car import ACCEL_MAX_TAKEOFF, structs
from opendbc.car.can_definitions import CanData
from opendbc.car.honda.values import CAR, CarControllerParams, HondaFlags, HondaSafetyFlags

LongCtrlState = structs.CarControl.Actuators.LongControlState
NIDEC_INTERCEPTOR_CARS = frozenset((
  CAR.ACURA_ILX,
  CAR.HONDA_CRV,
  CAR.HONDA_CRV_EU,
  CAR.HONDA_CRV_SA,
  CAR.HONDA_FIT,
  CAR.HONDA_FREED,
  CAR.HONDA_HRV,
  CAR.HONDA_CLARITY,
  CAR.HONDA_ODYSSEY,
  CAR.HONDA_ODYSSEY_TWN,
  CAR.ACURA_RDX,
  CAR.HONDA_PILOT,
  CAR.HONDA_RIDGELINE,
  CAR.HONDA_CIVIC,
  CAR.HONDA_ACCORD_9G,
  CAR.ACURA_MDX_3G,
  CAR.ACURA_MDX_3G_MMR,
  CAR.ACURA_TLX_1G,
))


def odyssey_pedal(cp):
  return getattr(cp, "carFingerprint", "") == CAR.HONDA_ODYSSEY and bool(getattr(cp, "flags", 0) & HondaFlags.GAS_INTERCEPTOR)


def qualified(cp):
  configs = [config for config in cp.safetyConfigs if config.safetyModel != structs.CarParams.SafetyModel.noOutput]
  expected = 36 if cp.flags & HondaFlags.NIDEC_ALT_SCM_MESSAGES else 32
  if cp.carFingerprint == CAR.HONDA_CLARITY and cp.flags & HondaFlags.HYBRID:
    expected |= int(HondaSafetyFlags.NIDEC_HYBRID)
  marked = expected | int(HondaSafetyFlags.NIDEC_PEDAL_AOL) | (256 if cp.carFingerprint == CAR.HONDA_ODYSSEY_TWN else 0)
  return (cp.brand == "honda" and cp.carFingerprint in NIDEC_INTERCEPTOR_CARS and
          not cp.flags & HondaFlags.BOSCH and cp.flags & HondaFlags.GAS_INTERCEPTOR and
          cp.openpilotLongitudinalControl and not cp.pcmCruise and
          not cp.passive and not cp.dashcamOnly and not cp.notCar and len(configs) == 1 and
          configs[0].safetyModel == structs.CarParams.SafetyModel.hondaNidec and
          (configs[0].safetyParam == expected or
           (len(cp.safetyConfigs) == 1 and cp.alternativeExperience == 32 and
            configs[0].safetyParam == marked)))


def create_command(packer, gas_amount, counter):
  enabled = gas_amount > 0.001
  values = {"ENABLE": enabled, "COUNTER_PEDAL": counter & 0xF}
  if enabled:
    values.update(GAS_COMMAND=gas_amount * 255.0, GAS_COMMAND2=gas_amount * 255.0)
  message = packer.make_can_msg("GAS_COMMAND", 0, values)
  data = bytearray(message[1])
  data[5] = pedal_crc(data)
  return CanData(0x200, bytes(data), 0)


def pedal_crc(data):
  crc = 0xFF
  for byte in reversed(data[:5]):
    crc ^= byte
    for _ in range(8):
      crc = ((crc << 1) ^ (0xD5 if crc & 0x80 else 0)) & 0xFF
  return crc


class NidecInterceptor:
  def __init__(self, cp):
    if not qualified(cp):
      raise ValueError("Honda interceptor requires its admitted Nidec profile")
    self.hybrid_brake = cp.carFingerprint == CAR.HONDA_CLARITY and bool(cp.flags & HondaFlags.HYBRID)
    self.odyssey = odyssey_pedal(cp)
    self.ridgeline = cp.carFingerprint == CAR.HONDA_RIDGELINE
    # At 31 m/s the Ridgeline needs about .37 pedal to hold speed.
    self.wind_limit = 3.75 if self.ridgeline else 5.0
    self.command = 0.0
    self.set_factors(1.0, 1.0)

  def set_factors(self, gas, wind):
    self.bosch_gas_factor = float(gas) if math.isfinite(gas) and 0.1 <= gas <= 3.0 else 1.0
    self.bosch_wind_factor = min(float(wind), self.wind_limit) if math.isfinite(wind) and 0.1 <= wind <= 5.0 else 1.0
    self.bosch_wind_factor_before_brake = self.bosch_wind_factor

  def update(self, CC, CS, gas, brake, wind_brake, *, brake_applied=False):
    # Brake hysteresis can hold a nonzero command after the raw request drops below drag.
    if ((self.hybrid_brake or self.ridgeline) and brake_applied) or ((self.odyssey or self.hybrid_brake or self.ridgeline) and
       (not CC.longActive or CS.out.gasPressed or CS.out.brakePressed or brake > wind_brake)):
      # Learned drag compensation must not command pedal against braking or driver override.
      self.command = 0.0
      return self.command
    gas_error = CC.actuators.accel - CS.out.aEgo
    # Engine lag during launch is not a pedal calibration error.
    launch = self.odyssey and CS.out.vEgo < 10.
    if not launch and not CS.out.gasPressed and CC.actuators.longControlState == LongCtrlState.pid:
      if gas_error != 0.0 and gas > 0.0:
        self.bosch_gas_factor = float(np.clip(self.bosch_gas_factor + gas_error / 150.0 * (gas * 4.8), 0.1, 3.0))
      # A negative request can still drive the pedal against drag. Learn down at steady
      # cruise, without treating a slowdown or a fully released pedal as excess drag.
      coast = self.ridgeline and gas <= 0.
      learn_coast = (coast and CS.out.vEgo >= 10. and abs(CS.out.aEgo) < .4 and gas_error < -.05 and
                     brake < min(wind_brake, wind_brake * self.bosch_wind_factor * .75))
      if gas_error != 0.0 and not CS.out.brakePressed and CS.out.vEgo > 0.0 and (not coast or learn_coast):
        wind_adjust = 1.0 + (wind_brake * 4.8) / (5000. if learn_coast else 1000.)
        if gas_error > 0.0:
          self.bosch_wind_factor = float(np.clip(self.bosch_wind_factor * wind_adjust, 0.1, self.wind_limit))
        else:
          self.bosch_wind_factor = float(np.clip(self.bosch_wind_factor / wind_adjust, 0.1, self.wind_limit))
      if gas <= 0.0 and not self.ridgeline:
        self.bosch_wind_factor = max(self.bosch_wind_factor, self.bosch_wind_factor_before_brake)
      else:
        self.bosch_wind_factor_before_brake = self.bosch_wind_factor
    gas_mult = float(np.interp(CS.out.vEgo, [0.0, 10.0], [0.4, 1.0]))
    gas_factor, wind_factor = self.bosch_gas_factor, self.bosch_wind_factor
    if self.odyssey and gas > 0.:
      # Once rolling, fill only the low-speed shortfall. Keep the breakaway
      # command unchanged and fade the extra pedal as the car responds.
      speed = CS.out.vEgo
      if 0. < speed < 5.:
        # Carry the bounded assist through the rolling deficit before PID headroom returns.
        demand = np.interp(gas, [.2, .3], [0., 1.]) * np.interp(speed, [2.3, 3.], [0., 1.])
        # Once moving, reach the existing cap sooner only for a large tracking error.
        ramp = speed
        if .25 < speed < 1. and not brake_applied and CC.actuators.longControlState == LongCtrlState.pid:
          ramp += (speed - .25) * np.interp(gas_error, [.5, .8], [0., 1.5])
        assist = .15 * min(ramp, 1., (5. - speed) / (4. - 2.5 * demand))
        ceiling = .9 + .5 * demand
        shortfall = np.clip(min(gas_error, ceiling - CS.out.aEgo) / .4, 0., 1.)
        gas += min(.025, gas * assist * shortfall) / gas_mult
      elif 5. <= speed < 14.:
        # Avoid stacking the speed ramp with restored learned gain and PID headroom.
        trim = np.interp(speed, [5., 8., 10., 14.], [0., .45, .45, 0.])
        gas -= trim * max(0., gas - .18)
    if launch:
      # Keep reductions and fade learned increases back in as the low-speed pedal map ends.
      weight = float(np.interp(CS.out.vEgo, [5., 10.], [1., 0.]))
      gas_factor -= weight * max(0., gas_factor - 1.)
      wind_factor -= weight * max(0., wind_factor - 1.)
      # Avoid adding pedal with rising speed once acceleration already exceeds the launch ceiling.
      if CS.out.aEgo > CarControllerParams.NIDEC_ACCEL_MAX:
        excess = np.interp(CS.out.aEgo, [CarControllerParams.NIDEC_ACCEL_MAX, ACCEL_MAX_TAKEOFF], [0., 1.])
        gas_mult *= 1. - weight * excess
    drag = wind_brake * wind_factor * .75
    if (self.odyssey or self.ridgeline) and gas <= 0.:
      # Fade learned drag compensation to zero at the brake cutoff, including brake hysteresis.
      drag = 0. if brake_applied else drag - brake * max(0., wind_factor * .75 - 1.)
    self.command = float(np.clip(gas_mult * (gas * gas_factor - brake + drag),
                                 0.0, 1.0)) if CC.longActive else 0.0
    return self.command
