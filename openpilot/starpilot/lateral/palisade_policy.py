import numpy as np

from opendbc.car.hyundai.values import CAR, HyundaiFlags
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.starpilot.lateral import palisade_shaping as shaping
from openpilot.starpilot.lateral.hkg_torque_policy import HKGShapedTorquePolicy, supported_torque_cp


PALISADE_HDA2_HIGHWAY_FRICTION_DAMPING = .80
PALISADE_CARS = frozenset((CAR.HYUNDAI_PALISADE, CAR.HYUNDAI_PALISADE_2023,))


def supported_cp(cp):
  return supported_torque_cp(cp, PALISADE_CARS)


class PalisadeTorquePolicy(HKGShapedTorquePolicy):
  FACTOR_MULT = shaping.PALISADE_BASE_LAT_ACCEL_FACTOR_MULT
  supported_cp = staticmethod(supported_cp)

  def __init__(self, parent, cp):
    super().__init__(parent, cp)
    self.classic = cp.carFingerprint == CAR.HYUNDAI_PALISADE
    self.hda2 = cp.carFingerprint == CAR.HYUNDAI_PALISADE_2023 and bool(cp.flags & HyundaiFlags.CANFD_LKA_STEER_MSG)
    self.center_output_taper = 0.27 if self.hda2 else shaping.PALISADE_CENTER_OUTPUT_TAPER_MAX
    self.driver_steering = False
    self.signaling = False
    self.feedforward_demand = 0.0
    self.feedforward_filter = FirstOrderFilter(0.0, 0.27, self.dt, initialized=False) if self.hda2 else None

  def update(self, active, cs, vm, params, safety_limited, curvature, curvature_limited, delay):
    self.driver_steering = cs.steeringPressed
    self.signaling = cs.leftBlinker or cs.rightBlinker
    if self.feedforward_filter is not None:
      if not active or cs.steeringPressed or self.previous_pressed or cs.vEgo <= 10.5:
        self.feedforward_filter.initialized = False
      self.feedforward_demand = curvature * cs.vEgo**2
      if active:
        demand = max(abs(self.feedforward_demand), abs(self.feedforward_filter.x))
        shallow = 0. if self.signaling else np.interp(demand, (.25, .65), (1., 0.))
        self.feedforward_filter.update_alpha(.27 + .18 * shallow)
        self.feedforward_filter.update(self.feedforward_demand)
    return super().update(active, cs, vm, params, safety_limited, curvature, curvature_limited, delay)

  def feedforward(self, value, setpoint, jerk, speed):
    if self.feedforward_filter is not None and speed > 10.5:
      weight = min(max((speed - 15.0) / 7.0, 0.0), 1.0)
      if speed < 22.0:
        mid_speed = min((speed - 10.5) / 5.5, 1.0)
        shallow = min(max((1.25 - abs(self.feedforward_demand)) / 0.7, 0.0), 1.0)
        transient = min(abs(jerk) / 0.35, 1.0)
        weight = max(weight, mid_speed * shallow * transient)
      correction = max(-0.28, min(self.feedforward_filter.x - self.feedforward_demand, 0.28))
      value += weight * correction
    return value * shaping.get_palisade_ff_scale(setpoint, jerk, speed) * shaping.get_palisade_center_taper_scale(setpoint, speed)

  def friction(self, setpoint, jerk, speed):
    taper = shaping.get_palisade_center_taper_scale(setpoint, speed)
    threshold = shaping.get_palisade_friction_threshold(speed, setpoint, jerk)
    if self.hda2 and speed > 24. and abs(setpoint) < 1.0 and not self.previous_pressed:
      highway = float(np.interp(speed, (24., 29.), (0., 1.)))
      shallow = float(np.interp(abs(setpoint), (.25, 1.0), (1., 0.)))
      damping = .20 if self.driver_steering or self.signaling else PALISADE_HDA2_HIGHWAY_FRICTION_DAMPING
      threshold += damping * highway * shallow
    return threshold, 1.0 + (shaping.get_palisade_friction_scale(speed, setpoint, jerk) - 1.0) * taper

  def friction_context(self, setpoint, jerk, measurement, speed):
    threshold, scale = self.friction(setpoint, jerk, speed)
    if self.classic and not (self.driver_steering or self.previous_pressed or self.signaling):
      highway = np.interp(speed, (28., 33.), (0., 1.))
      shallow = np.interp(abs(setpoint), (.30, .85), (1., 0.))
      threshold += .65 * highway * shallow
    if self.hda2 and not (self.driver_steering or self.previous_pressed):
      speed_weight = np.interp(speed, (10.5, 17.0), (0., 1.))
      curve_weight = np.interp(abs(setpoint), (.55, 1.65), (1., 0.))
      threshold += .28 * speed_weight * curve_weight
      ramp_speed = np.interp(speed, (10.5, 13.5, 20.5, 24.), (0., 1., 1., 0.))
      near_center = np.interp(abs(setpoint), (.12, .65), (1., 0.))
      threshold += .25 * ramp_speed * near_center
      if not self.signaling:
        city = np.interp(speed, (5., 6.5, 8.5, 10.5), (0., 1., 1., 0.))
        shallow = np.interp(max(abs(setpoint), abs(self.feedforward_demand)), (.25, .80), (1., 0.))
        scale *= 1.0 - .65 * city * shallow
    return threshold, scale

  def pid_error_context(self, error, setpoint, speed):
    if not self.hda2 or self.driver_steering or self.previous_pressed or self.signaling:
      return error
    speed_weight = np.interp(speed, (5., 13.), (0., 1.))
    shallow = np.interp(max(abs(setpoint), abs(self.feedforward_demand)), (.25, .75), (1., 0.))
    return error * (1.0 - .20 * speed_weight * shallow)

  def output(self, value, setpoint, speed):
    return value * shaping.get_palisade_center_output_scale(setpoint, speed, taper_max=self.center_output_taper)


  def output_context(self, value, setpoint, jerk, measurement, speed):
    output = self.output(value, setpoint, speed)
    if not self.hda2 or self.previous_pressed:
      return output
    highway = float(np.interp(speed, (24., 29.), (0., 1.)))
    transient = float(np.interp(abs(jerk), (.35, .9), (0., 1.)))
    small_curve = float(np.interp(abs(setpoint), (.18, .40, .55, .85), (0., 1., 1., 0.)))
    taper = .12 * highway * transient * small_curve
    if self.driver_steering:
      return output * (1.0 - taper)
    speed_weight = np.interp(speed, (10.5, 17.0), (0., 1.))
    curve_weight = np.interp(abs(setpoint), (.18, .45, 1.8, 2.5), (0., 1., 1., 0.))
    jerk_weight = np.interp(abs(jerk), (.20, .85), (0., 1.))
    return output * (1.0 - max(taper, .22 * speed_weight * curve_weight * jerk_weight))
