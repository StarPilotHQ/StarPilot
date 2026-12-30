"""Shared StarPilot torque shaping using the vehicle's own calibration and conversion."""

from math import copysign

from numpy import interp

from opendbc.car.chrysler.values import CAR as CHRYSLER
from opendbc.car.honda.values import CAR as HONDA, HondaFlags
from opendbc.car.hyundai.values import CAR, HyundaiFlags
from opendbc.car.subaru.values import crosstrek_oscillation_eps
from opendbc.car.toyota import legacy_advert_filter
from opendbc.car.toyota.values import CAR as TOYOTA

from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.scalar_clip import clip_scalar
from openpilot.starpilot.lateral.controller_selection import generic_torque_supported
from openpilot.starpilot.lateral.hkg_torque_policy import HKGShapedTorquePolicy
from openpilot.starpilot.lateral.hkg_vehicle_shaping import get_hkg_canfd_base_friction_threshold
from openpilot.starpilot.lateral.torque_shaping import get_standard_friction_threshold


class GenericTorquePolicy(HKGShapedTorquePolicy):
  supported_cp = staticmethod(generic_torque_supported)

  def __init__(self, parent, cp):
    super().__init__(parent, cp)
    self.hkg_canfd = bool(cp.brand == 'hyundai' and cp.flags & HyundaiFlags.CANFD and
                          not cp.flags & HyundaiFlags.CANFD_ANGLE_STEERING)
    self.sportage_hda1 = bool(self.hkg_canfd and cp.carFingerprint == CAR.KIA_SPORTAGE_5TH_GEN and
                             cp.flags & HyundaiFlags.CANFD_CAMERA_SCC and not cp.flags & HyundaiFlags.CANFD_LKA_STEER_MSG)
    self.santa_fe_hybrid = cp.brand == 'hyundai' and cp.carFingerprint == CAR.HYUNDAI_SANTA_FE_HEV_2022
    self.santa_fe_demand = None
    self.santa_fe_error = FirstOrderFilter(0., .25, self.dt) if self.santa_fe_hybrid else None
    self.crosstrek_city = bool(cp.pcmCruise and not cp.openpilotLongitudinalControl and
                               crosstrek_oscillation_eps(cp.carFingerprint, cp.carFw))
    self.crosstrek_demand = None
    self.sportage_demand = 0.0
    self.sportage_driver_steering = False
    self.feedback_scale = 1.0
    self.sportage_excess_time = 0.0
    self.sportage_feedforward = FirstOrderFilter(0.0, .14, self.dt, initialized=False) if self.sportage_hda1 else None
    self.sportage_shallow_highway = False
    self.odyssey_modified = cp.carFingerprint == HONDA.HONDA_ODYSSEY and bool(cp.flags & HondaFlags.EPS_MODIFIED)
    self.odyssey_demand = None
    self.odyssey_mean = FirstOrderFilter(0., .10, self.dt, initialized=False) if self.odyssey_modified else None
    self.odyssey_activity = FirstOrderFilter(0., .16, self.dt) if self.odyssey_modified else None
    self.odyssey_previous = None
    self.ram_1500 = cp.carFingerprint == CHRYSLER.RAM_1500_5TH_GEN
    self.ram_demand = None
    self.sienna_ramp = (FirstOrderFilter(0.0, .08, self.dt) if cp.carFingerprint == TOYOTA.TOYOTA_SIENNA
                        and legacy_advert_filter.enabled(cp) else None)
    self.sienna_demand = None
    self.prius_path = (FirstOrderFilter(0., .18, self.dt, initialized=False)
                       if cp.carFingerprint == TOYOTA.TOYOTA_PRIUS_TSS2 else None)
    self.prius_motion = FirstOrderFilter(0., .12, self.dt, initialized=False) if self.prius_path is not None else None
    self.prius_demand = None
    self.prius_center_weight = 0.

  def update(self, active, cs, vm, params, safety_limited, curvature, curvature_limited, delay):
    if self.crosstrek_city:
      hands_off = not (cs.steeringPressed or self.previous_pressed or cs.leftBlinker or cs.rightBlinker)
      self.crosstrek_demand = abs(curvature) * cs.vEgo ** 2 if (
        active and hands_off and not (safety_limited or curvature_limited or cs.brakePressed)) else None
    if self.santa_fe_error is not None:
      hands_off = not (cs.steeringPressed or self.previous_pressed or cs.leftBlinker or cs.rightBlinker)
      self.santa_fe_demand = abs(curvature) * cs.vEgo ** 2 if active and hands_off and not curvature_limited else None
      if self.santa_fe_demand is None or safety_limited:
        self.santa_fe_error.x = 0.
    if self.odyssey_modified:
      hands_off = not (cs.steeringPressed or self.previous_pressed or cs.leftBlinker or cs.rightBlinker)
      self.odyssey_demand = abs(curvature) * cs.vEgo ** 2 if active and hands_off and not curvature_limited else None
      if self.odyssey_demand is None or cs.brakePressed:
        self.odyssey_previous = None
      elif self.odyssey_previous is None:
        self.odyssey_mean.initialized = False
        self.odyssey_activity.x = 0.
        self.odyssey_previous = 0.
    if self.ram_1500:
      self.ram_demand = None
      if (active and not safety_limited and not curvature_limited and
          not (cs.steeringPressed or self.previous_pressed or cs.leftBlinker or cs.rightBlinker)):
        self.ram_demand = curvature * cs.vEgo ** 2
    if self.sportage_hda1:
      self.sportage_demand = curvature * cs.vEgo ** 2
      self.sportage_driver_steering = cs.steeringPressed or self.previous_pressed
      self.sportage_shallow_highway = (active and not curvature_limited and
                                      not (self.sportage_driver_steering or cs.leftBlinker or cs.rightBlinker) and cs.vEgo > 27.5)
      if not self.sportage_shallow_highway:
        assert self.sportage_feedforward is not None
        self.sportage_feedforward.initialized = False
      if not active or safety_limited or curvature_limited:
        self.sportage_excess_time = 0.0
    if self.sienna_ramp is not None:
      self.sienna_demand = None
      if (active and not curvature_limited and not (cs.steeringPressed or self.previous_pressed or cs.leftBlinker or cs.rightBlinker)):
        self.sienna_demand = abs(curvature) * cs.vEgo ** 2
      else:
        self.sienna_ramp.x = 0.0
    if self.prius_path is not None:
      hands_off = not (cs.steeringPressed or self.previous_pressed or cs.leftBlinker or cs.rightBlinker)
      self.prius_center_weight = 0.
      if active and hands_off and not curvature_limited:
        self.prius_demand = curvature * cs.vEgo ** 2
      else:
        self.prius_demand = None
        self.prius_path.initialized = False
    return super().update(active, cs, vm, params, safety_limited, curvature, curvature_limited, delay)

  def friction_context(self, setpoint, jerk, measurement, speed):
    threshold, scale = self.friction(setpoint, jerk, speed)
    self.feedback_scale = 1.0
    if self.crosstrek_demand is not None:
      demand = max(abs(setpoint), self.crosstrek_demand)
      weight = interp(speed, (3., 4.5, 8.5, 11.), (0., 1., 1., 0.)) * interp(demand, (.18, .40), (1., 0.))
      self.feedback_scale = 1. - .20 * weight
      # The amplified low-speed angle error can saturate the friction term on each reversal.
      return threshold, scale * (1. - .45 * weight)
    if self.santa_fe_demand is not None:
      demand = max(abs(setpoint), self.santa_fe_demand)
      crawl = interp(speed, (.3, 1., 8., 13.), (0., 1., 1., 0.)) * interp(demand, (.15, .5), (1., 0.))
      road = interp(speed, (16., 26.), (0., 1.)) * interp(demand, (.42, .9), (1., 0.))
      self.feedback_scale = 1. - .55 * crawl - .38 * road
      return threshold, scale * (1. - .64 * crawl - .52 * road)
    if self.prius_demand is not None:
      self.feedback_scale = 1. - .45 * self.prius_center_weight
      return threshold, scale * (1. - .55 * self.prius_center_weight)
    if self.ram_demand is not None:
      demand = max(abs(self.ram_demand), abs(setpoint))
      center = interp(speed, (8., 12.), (0., 1.)) * interp(demand, (.20, .85), (1., 0.))
      center *= interp(abs(setpoint - measurement), (.25, .65), (1., 0.))
      self.feedback_scale = 1. - .60 * center
      return threshold, scale * (1. - .48 * center)
    if not self.sportage_hda1 or self.sportage_driver_steering:
      return threshold, scale
    demand = max(abs(setpoint), abs(self.sportage_demand))
    jerk = abs(jerk)
    crawl = (interp(speed, (1., 3., 8., 12.), (0., 1., 1., 0.)) *
             interp(demand, (.15, .45), (1., 0.)) * interp(jerk, (.45, .80), (1., 0.)))
    highway = (interp(speed, (27.5, 29., 31., 34.), (0., 1., 1., 0.)) *
               interp(demand, (.25, .60), (1., 0.)) * interp(jerk, (.55, 1.), (1., 0.)))
    self.feedback_scale = 1. - .45 * crawl - .25 * highway
    return threshold, scale * (1. - .45 * crawl - .20 * highway)

  def jerk_deadzone(self, setpoint, jerk, measurement, speed):
    if self.santa_fe_demand is None or speed <= 16. or abs(setpoint) <= .20:
      return super().jerk_deadzone(setpoint, jerk, measurement, speed)

    # Ease the friction preview once steering has caught up, including on curve exit.
    lag = (setpoint - measurement) * copysign(1., jerk)
    bend = interp(abs(setpoint), (.20, .40, .90, 1.20), (0., 1., 1., 0.))
    return min(.12, .3 * abs(jerk)) * bend * interp(speed, (16., 21.), (0., 1.)) * interp(lag, (-.04, .025), (1., 0.))

  def pid_error_context(self, error, setpoint, speed):
    return error * self.feedback_scale

  def feedforward_context(self, value, setpoint, jerk, measurement, speed):
    if self.santa_fe_error is not None and self.santa_fe_demand is not None:
      # Trim persistent tracking error without winding up the integrator or chasing reversals.
      error = setpoint - measurement
      demand = max(abs(setpoint), self.santa_fe_demand)
      eligible = speed > 16. and demand < .9 and abs(jerk) < .35
      if not eligible or self.santa_fe_error.x * error <= 0.:
        self.santa_fe_error.x = 0.
      if eligible:
        sustained = min(abs(error), abs(self.santa_fe_error.update(clip_scalar(error, -.12, .12))))
        weight = interp(speed, (16., 26.), (0., 1.)) * interp(demand, (.42, .9), (1., 0.))
        weight *= interp(abs(jerk), (.12, .35), (1., 0.))
        value += copysign(weight * clip_scalar(.32 * (sustained - .035), 0., .010), error)
    demand = self.prius_demand
    if demand is None:
      return super().feedforward_context(value, setpoint, jerk, measurement, speed)
    weight = interp(speed, (3., 7.), (0., 1.)) * interp(max(abs(demand), abs(setpoint)), (.23, .65), (1., 0.))
    weight *= interp(abs(setpoint - measurement), (.20, .45), (1., 0.))
    self.prius_center_weight = weight
    path = self.prius_path
    assert path is not None
    if weight == 0.:
      path.initialized = False
      return value
    # Smooth the path component while leaving static bank and steering-offset compensation intact.
    motion = self.prius_motion
    assert motion is not None
    motion.initialized = path.initialized
    smoothed = path.update(demand)
    if demand * smoothed <= 0.:
      smoothed = 0.
    # Filter discrete steering-angle steps before damping rack motion, without delaying path changes.
    motion_correction = clip_scalar(.55 * jerk - .80 * motion.update(self.measurement_filter.x), -.12, .12)
    return float(value + weight * (clip_scalar(smoothed - demand, -.14, .14) + motion_correction))

  def feedforward(self, value, setpoint, jerk, speed):
    if not self.sportage_shallow_highway:
      return value
    speed_weight = interp(speed, (27.5, 30.), (0., 1.))
    curve_weight = interp(max(abs(setpoint), abs(self.sportage_demand)), (.35, .65), (1., 0.))
    smoother = self.sportage_feedforward
    assert smoother is not None
    if curve_weight == 0:
      smoother.initialized = False
      return value
    correction = clip_scalar((smoother.update(value) - value) * speed_weight * curve_weight, -.18, .18)
    shaped = value + correction
    return shaped if shaped * value > 0. else 0.

  def friction(self, setpoint, jerk, speed):
    threshold = get_hkg_canfd_base_friction_threshold if self.hkg_canfd else get_standard_friction_threshold
    return threshold(speed), 1.0

  def output_context(self, value, setpoint, jerk, measurement, speed):
    value = clip_scalar(value, -self.parent.steer_max, self.parent.steer_max)
    if self.odyssey_demand is not None:
      # The modified rack hunts on shallow bends. Ease off through center without delaying a reversal.
      error = setpoint - measurement
      city = interp(speed, (3.5, 5., 9., 16., 19.), (0., .5, 1., 1., 0.))
      shallow = interp(max(self.odyssey_demand, abs(setpoint)), (.55, 1.), (1., 0.))
      # Restore normal authority sooner when this command is correcting a tracking error.
      correcting = copysign(1., value) * error
      weight = interp(correcting, (-.55, -.25, .045, .26), (0., 1., 1., 0.))
      value *= 1. - .50 * city * shallow * weight
      if self.odyssey_previous is not None:
        value = self._odyssey_damping(value, max(self.odyssey_demand, abs(setpoint)), correcting, jerk, speed)
    if self.ram_demand is not None and self.ram_demand * value < 0. and measurement * value > 0.:
      # Let go of the old correction while the wheel is still carrying it into the next one.
      unwind = (interp(speed, (5., 7., 11., 14.), (0., 1., 1., 0.)) *
                interp(abs(self.ram_demand), (.035, .10, .32, .50), (0., 1., 1., 0.)) *
                interp(abs(measurement), (.015, .05), (0., 1.)) *
                interp(copysign(1., self.ram_demand) * jerk, (.01, .11), (0., 1.)))
      value = copysign(max(0., abs(value) - .06 * unwind), value)
    if self.sienna_ramp is not None:
      return self._sienna_output(value, setpoint, speed)
    excess_time, self.sportage_excess_time = self.sportage_excess_time, 0.0
    if (self.sportage_hda1 and not self.sportage_driver_steering and 5.0 < speed < 17.0 and
        value * setpoint > 0.0 and self.sportage_demand * setpoint > 0.0):
      direction = copysign(1.0, setpoint)
      excess = direction * measurement - max(abs(setpoint), abs(self.sportage_demand))
      if excess > 0.06:
        speed_weight = interp(speed, (5., 7., 14., 17.), (0., 1., 1., 0.))
        curve_weight = interp(abs(setpoint), (.30, .65), (0., 1.))
        release_weight = interp(-direction * jerk, (-.25, 0., .65), (0., .5, 1.))
        strength = release_weight * interp(excess, (.06, .35), (0., 1.))
        if excess >= .10 and abs(setpoint) >= .6 and abs(jerk) <= .36:
          self.sportage_excess_time = min(.40, excess_time + self.dt)
          duration_weight = interp(self.sportage_excess_time, (.20, .40), (0., 1.))
          steady_weight = interp(abs(jerk), (.24, .36), (1., 0.))
          strength = max(strength, duration_weight * steady_weight * interp(excess, (.10, .22), (0., 1.)))
        value *= 1.0 - .50 * speed_weight * curve_weight * strength
    return float(value)

  def _odyssey_damping(self, value, demand, correcting, jerk, speed):
    step = abs(value - self.odyssey_previous) if self.odyssey_mean.initialized else 0.
    self.odyssey_previous = value
    activity = self.odyssey_activity.update(step / self.dt)
    mean = self.odyssey_mean.update(value)
    # Trim rapid growth only. Never carry torque through a release or reversal.
    growth = abs(value) - max(0., copysign(1., value) * mean)
    if growth <= 0. or activity <= .4:
      return value
    low = (interp(speed, (1., 2.2, 4.5, 7.), (0., 1., 1., 0.)) * interp(demand, (.08, .30), (1., 0.)) *
           interp(correcting, (-.003, .006), (1., 0.)))
    shallow = interp(demand, (.90, 1.45), (1., 0.))
    # The modified rack also hunts on sustained highway bends, before the high-demand cutoff.
    if speed > 24.:
      shallow += interp(speed, (24., 26.), (0., 1.)) * (interp(demand, (1.30, 1.50), (1., 0.)) - shallow)
    road = interp(speed, (14., 18., 24., 27.), (0., 1., 1., 0.)) * shallow
    trim = min(.85 * growth, .12) * (low + road) * interp(activity, (.4, 1.2), (0., 1.))
    # Crossfade to stronger damping only for rapid highway corrections.
    highway = interp(speed, (24., 27., 36., 38.), (0., 1., 1., 0.)) * shallow
    trim += min(.85 * growth, .18) * highway * interp(activity, (.9, 1.25), (0., 1.))
    weight = interp(abs(correcting), (.18, .36), (1., 0.)) * interp(abs(jerk), (.35, .85), (1., 0.))
    return value - copysign(trim * weight, value)

  def _sienna_output(self, value, setpoint, speed):
    ramp = self.sienna_ramp
    if self.sienna_demand is None or ramp is None:
      return value
    speed_weight = interp(speed * CV.MS_TO_MPH, (46., 52., 58., 64.), (0., 1., 1., 0.))
    center_weight = interp(max(self.sienna_demand, abs(setpoint)), (.22, .58), (1., 0.))
    # Smooth growth without adding torque on release or across a direction change.
    if speed_weight == 0 or center_weight == 0 or ramp.x * value <= 0 or abs(value) <= abs(ramp.x):
      ramp.x = value
      return value
    return float(value + clip_scalar(ramp.update(value) - value, -.06, .06) * speed_weight * center_weight)
