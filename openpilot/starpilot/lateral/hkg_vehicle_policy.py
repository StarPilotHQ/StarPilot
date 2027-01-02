import numpy as np

from opendbc.car.hyundai.values import CAR, HyundaiFlags

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.starpilot.lateral import hkg_vehicle_shaping as shaping

from openpilot.starpilot.lateral.hkg_torque_policy import HKGShapedTorquePolicy, supported_torque_cp

EV6_HDA2_EXTRA_CENTER_DAMPING = 0.26
EV6_HDA2_HIGHWAY_PHASE_BLEND = .88


PROFILES = {
  'ioniq_5': (frozenset((CAR.HYUNDAI_IONIQ_5,)), shaping.IONIQ_5_BASE_LAT_ACCEL_FACTOR_MULT),
  'ioniq_ev_old': (
    frozenset(
      (
        CAR.HYUNDAI_IONIQ_EV_LTD,
        CAR.HYUNDAI_IONIQ_EV_2020,
      )
    ),
    shaping.IONIQ_EV_OLD_BASE_LAT_ACCEL_FACTOR_MULT,
  ),
  'sonata': (frozenset((CAR.HYUNDAI_SONATA,)), 1),
  'elantra_non_scc': (
    frozenset(
      (
        CAR.HYUNDAI_ELANTRA_2022_NON_SCC,
        CAR.HYUNDAI_ELANTRA_HEV_2022_NON_SCC,
      )
    ),
    1,
  ),
  'kia_xceed': (frozenset((CAR.KIA_XCEED_PHEV,)), 1),
  'kia_niro_ev': (frozenset((CAR.KIA_NIRO_EV,)), 1),
  'kia_niro_phev_2022': (frozenset((CAR.KIA_NIRO_PHEV_2022,)), 1),
  'kia_stinger_2022': (frozenset((CAR.KIA_STINGER_2022,)), 1),
  'kia_forte': (
    frozenset(
      (
        CAR.KIA_FORTE,
        CAR.KIA_FORTE_2019_NON_SCC,
        CAR.KIA_FORTE_2021_NON_SCC,
      )
    ),
    shaping.KIA_FORTE_BASE_LAT_ACCEL_FACTOR_MULT,
  ),
  'kia_ev6': (frozenset((CAR.KIA_EV6,)), 1),
  'kia_carnival': (
    frozenset(
      (
        CAR.KIA_CARNIVAL_2025,
        CAR.KIA_CARNIVAL_HEV_4TH_GEN,
      )
    ),
    1,
  ),
  'tucson_4th_gen': (frozenset((CAR.HYUNDAI_TUCSON_4TH_GEN,)), 1),
  'kona_non_scc': (frozenset((CAR.HYUNDAI_KONA_NON_SCC,)), 1),
  'kona_ev_2022': (frozenset((CAR.HYUNDAI_KONA_EV_2022,)), 1),
}


def policy_for(cp):
  return next((key for key, (cars, _) in PROFILES.items() if supported_torque_cp(cp, cars)), None)


class HKGVehicleTorquePolicy(HKGShapedTorquePolicy):
  def __init__(self, parent, cp):
    self.profile = policy_for(cp)
    if self.profile is None:
      raise ValueError("Unsupported HKG vehicle torque profile")
    self.FACTOR_MULT = PROFILES[self.profile][1]
    self.canfd = bool(cp.flags & HyundaiFlags.CANFD)
    self.ioniq_5_hda2 = self.profile == 'ioniq_5' and bool(cp.flags & HyundaiFlags.CANFD_LKA_STEER_MSG)
    self.ioniq_5_low_speed_feedback = False
    self.ioniq_5_center = 0.
    self.ioniq_5_center_active = False
    self.ioniq_5_activity = FirstOrderFilter(0., .75, parent.dt) if self.ioniq_5_hda2 else None
    self.ioniq_5_limit_fraction = FirstOrderFilter(0., .45, parent.dt) if self.ioniq_5_hda2 else None
    self.ioniq_5_arc = 0.
    self.ev6_hda2 = self.profile == 'kia_ev6' and bool(cp.flags & HyundaiFlags.CANFD_LKA_STEER_MSG)
    ev6_hda1 = self.profile == 'kia_ev6' and not self.ev6_hda2 and bool(cp.flags & HyundaiFlags.CANFD_CAMERA_SCC)
    self.ev6_curve_active = False
    self.ev6_stock_curve = ev6_hda1 and cp.pcmCruise and not cp.openpilotLongitudinalControl
    self.ev6_curve_relief = 0.
    self.ev6_tracking_active = False
    self.ev6_tracking_trim = FirstOrderFilter(0., .08, parent.dt) if ev6_hda1 else None
    self.ev6_low_speed_trim = FirstOrderFilter(0., .12, parent.dt) if ev6_hda1 else None
    self.ev6_road_path = FirstOrderFilter(0., .06, parent.dt, initialized=False) if ev6_hda1 else None
    self.ev6_hda1_path = FirstOrderFilter(0., .40, parent.dt, initialized=False) if ev6_hda1 else None
    self.ev6_hda1_weight = 0.
    self.carnival_hev = cp.carFingerprint == CAR.KIA_CARNIVAL_HEV_4TH_GEN
    self.requested_curvature = 0.0
    self.future_lateral_accel = 0.0
    self.steering_pressed = False
    self.hev_center_weight = 0.0
    super().__init__(parent, cp)
    hda1_camera = self.profile == 'ioniq_5' and bool(cp.flags & HyundaiFlags.CANFD_CAMERA_SCC) and not self.ioniq_5_hda2
    self.ioniq_5_hda1_ff = FirstOrderFilter(0.0, 0.20, self.dt, initialized=False) if hda1_camera else None
    self.ev6_ff = FirstOrderFilter(0., .16, self.dt, initialized=False) if self.ev6_hda2 else None
    self.ev6_ff_active = False
    self.tucson_stock_camera = (self.profile == 'tucson_4th_gen' and cp.pcmCruise and not cp.openpilotLongitudinalControl and
                                bool(cp.flags & HyundaiFlags.CANFD_CAMERA_SCC) and not cp.flags & HyundaiFlags.CANFD_LKA_STEER_MSG)
    tucson_time_constant = .34 if self.tucson_stock_camera else .23
    self.tucson_output = (FirstOrderFilter(0., tucson_time_constant, self.dt, initialized=False)
                          if self.profile == 'tucson_4th_gen' else None)
    self.tucson_output_active = False

  supported_cp = staticmethod(lambda cp: policy_for(cp) is not None)

  def update(self, active, cs, vm, params, safety_limited, curvature, curvature_limited, delay):
    self.requested_curvature = curvature
    self.future_lateral_accel = curvature * cs.vEgo ** 2
    self.steering_pressed = bool(cs.steeringPressed)
    self.ioniq_5_low_speed_feedback = (
      self.ioniq_5_hda2 and active and 2.5 < cs.vEgo < 12. and not (curvature_limited or self.steering_pressed or
                                                               self.previous_pressed or cs.leftBlinker or cs.rightBlinker)
    )
    if self.ioniq_5_hda2:
      self.ioniq_5_center = 0.
      self.ioniq_5_center_active = (active and not curvature_limited and cs.vEgo > 12. and
                                    not (self.steering_pressed or self.previous_pressed or cs.leftBlinker or cs.rightBlinker))
      if not self.ioniq_5_center_active:
        self.ioniq_5_activity.x = 0.
      self.ioniq_5_arc = 0.
      if (not active or cs.vEgo <= 22. or abs(self.future_lateral_accel) <= .4 or
          self.steering_pressed or self.previous_pressed or cs.leftBlinker or cs.rightBlinker):
        self.ioniq_5_limit_fraction.x = 0.
      else:
        self.ioniq_5_limit_fraction.update(float(safety_limited))
    if self.ioniq_5_hda1_ff is not None:
      if not active or self.steering_pressed or self.previous_pressed or cs.vEgo <= 12.0:
        self.ioniq_5_hda1_ff.initialized = False
      if active:
        self.ioniq_5_hda1_ff.update(self.future_lateral_accel)
    if self.ev6_ff is not None:
      self.ev6_ff_active = (active and not (safety_limited or curvature_limited or self.steering_pressed or
                                            self.previous_pressed or cs.leftBlinker or cs.rightBlinker))
      if not self.ev6_ff_active:
        self.ev6_ff.initialized = False
    self.ev6_curve_active = False
    self.ev6_hda1_weight = 0.
    if self.ev6_hda1_path is not None and (not active or curvature_limited or self.steering_pressed or
                                         self.previous_pressed or cs.leftBlinker or cs.rightBlinker):
      self.ev6_hda1_path.initialized = self.ev6_road_path.initialized = False
      self.ev6_tracking_trim.x = self.ev6_low_speed_trim.x = 0.
      self.ev6_curve_relief = 0.
    elif self.ev6_hda1_path is not None:
      self.ev6_hda1_weight = 1.
      self.ev6_curve_active = True
      self.ev6_tracking_active = not safety_limited
    if self.tucson_output is not None:
      self.tucson_output_active = (active and not (curvature_limited or self.steering_pressed or
                                                    self.previous_pressed or cs.leftBlinker or cs.rightBlinker))
      if not self.tucson_output_active:
        self.tucson_output.initialized = False
    return super().update(active, cs, vm, params, safety_limited, curvature, curvature_limited, delay)

  def feedforward_context(self, value, setpoint, jerk, measurement, speed):
    if self.profile == 'ioniq_5':
      if self.ioniq_5_hda1_ff is not None and speed > 12.0:
        weight = min((speed - 12.0) / 4.0, 1.0)
        correction = float(np.clip(self.ioniq_5_hda1_ff.x - self.future_lateral_accel, -0.24, 0.24))
        value += weight * correction
      # Ease repeated small corrections without filtering the requested path or road roll.
      if self.ioniq_5_hda2 and self.ioniq_5_center_active:
        demand = max(abs(setpoint), abs(self.future_lateral_accel))
        if demand >= .40:
          self.ioniq_5_activity.x = 0.
        else:
          activity = self.ioniq_5_activity.update(min(abs(jerk), .4))
          self.ioniq_5_center = (min(1., max(0., (activity - .08) / .16)) *
                                 min(1., (speed - 12.) / 5.) * min(1., (.40 - demand) / .18))
          # Ease a recurring correction as it levels off, preserving the initial response and road bank.
          future = self.future_lateral_accel
          if speed > 22. and future * setpoint > 0.:
            shared = min(abs(setpoint), abs(future), .18)
            growing = max(0., jerk if future > 0. else -jerk)
            relief = max(0., shared - .48 * growing) * min(1., (speed - 22.) / 4.)
            weight = min(.85, 1.4 * self.ioniq_5_center)
            value -= weight * np.copysign(relief, future)
      ff_scale = shaping.get_ioniq_5_ff_scale(setpoint, jerk, speed)
      # Repeated rate limiting can put alternating turn-in and unwind gains out of phase with the rack.
      # Blend the gain, never the command, so a changing path still gets an immediate response.
      if self.ioniq_5_hda2 and self.ioniq_5_limit_fraction.x > .35 and setpoint * self.future_lateral_accel > 0.:
        demand = min(abs(setpoint), abs(self.future_lateral_accel))
        self.ioniq_5_arc = (np.interp(self.ioniq_5_limit_fraction.x, (.35, .75), (0., 1.)) *
                            np.interp(speed, (22., 25.), (0., 1.)) * np.interp(demand, (.4, .85), (0., 1.)))
        ff_scale += self.ioniq_5_arc * (.86 - ff_scale)
      if (self.ioniq_5_hda2 and 17.0 < speed < 23.0 and 1.25 < abs(setpoint) < 2.65
          and jerk != 0.0 and not (self.steering_pressed or self.previous_pressed)):
        ramp_speed = float(np.interp(speed, [17.0, 18.5, 21.0, 23.0], [0.0, 1.0, 1.0, 0.0]))
        tight_arc = float(np.interp(abs(setpoint), [1.25, 1.6, 2.25, 2.65], [0.0, 1.0, 1.0, 0.0]))
        ff_scale += 0.25 * ramp_speed * tight_arc * (shaping.get_ioniq_5_ff_scale(setpoint, 0.0, speed) - ff_scale)
      return value * ff_scale * shaping.get_ioniq_5_center_taper_scale(setpoint, speed)
    if self.profile == 'ioniq_ev_old':
      return value * shaping.get_ioniq_ev_old_ff_scale(setpoint, jerk, speed) * shaping.get_ioniq_ev_old_center_taper_scale(setpoint, speed)
    if self.profile == 'sonata':
      return value * shaping.get_sonata_ff_scale(setpoint, jerk, speed) * shaping.get_sonata_center_taper_scale(setpoint, speed)
    if self.profile == 'elantra_non_scc':
      return value * shaping.get_elantra_non_scc_ff_scale(setpoint, jerk, speed)
    if self.profile == 'kia_xceed':
      return value * shaping.get_kia_xceed_ff_scale(setpoint, jerk, speed) * shaping.get_kia_xceed_center_taper_scale(setpoint, speed)
    if self.profile == 'kia_forte':
      return value * shaping.get_kia_forte_ff_scale(setpoint, jerk, speed) * shaping.get_kia_forte_center_taper_scale(setpoint, speed)
    if self.profile == 'kia_ev6':
      path = self.ev6_hda1_path
      if path is not None and self.ev6_hda1_weight:
        demand = max(abs(setpoint), abs(self.future_lateral_accel))
        self.ev6_hda1_weight = float(np.interp(speed, (14.5, 21.), (0., 1.)) * np.interp(demand, (.35, .85), (1., 0.)))
        if self.ev6_hda1_weight > 0.:
          # Smooth the path component while preserving road-bank and steering-offset compensation.
          future = self.future_lateral_accel
          # Shorten buildup on highway bends without carrying torque through a reversal.
          path.update_alpha(.40 - .10 * min(1., max(0., (speed - 23.) / 4.)))
          filtered = path.update(future)
          # Respond earlier on secondary roads without changing the highway filter's history.
          road = self.ev6_road_path.update(future)
          if 15. < speed < 22.35:
            blend = min(1., (speed - 15.) / 3., (22.35 - speed) / 1.85)
            filtered += blend * float(np.clip(road - filtered, -.08, .08))
          # Smooth buildup without carrying a larger correction through an unwind or reversal.
          limited = min(max(filtered, 0.), future) if future >= 0. else max(min(filtered, 0.), future)
          if self.ev6_stock_curve and self.ev6_curve_active and 15. < speed < 23. and demand < .35 and future * jerk < 0.:
            # Release small corrections earlier without adding torque or reversing the request.
            blend = min(1., (speed - 15.) / 2., (23. - speed) / 2., (.35 - demand) / .12)
            release = blend * min(.12, .65 * abs(jerk))
            limited = max(0., limited - release) if future > 0. else min(0., limited + release)
          correction = limited - future
          value += self.ev6_hda1_weight * float(np.clip(correction, -.22, .22))
        else:
          path.initialized = self.ev6_road_path.initialized = False
          self.ev6_tracking_trim.x = 0.
      ff_scale = shaping.get_kia_ev6_ff_scale(setpoint, jerk, speed)
      # Stock HDA I can overtrack sustained highway curves in either direction.
      if self.ev6_stock_curve and self.ev6_curve_active and speed > 23. and value * setpoint > 0. and ff_scale > 1.:
        demand = min(abs(setpoint), abs(self.future_lateral_accel))
        if demand > .65 and setpoint * self.future_lateral_accel > 0.:
          weight = min(1., (speed - 23.) / 4., (demand - .65) / .55)
          ff_scale -= weight * (ff_scale - 1.)
      if (17.0 < speed < 23.0 and 0.65 < abs(setpoint) < 3.1 and jerk != 0.0 and
          not (self.steering_pressed or self.previous_pressed)):
        road_speed = float(np.interp(speed, (17., 18.5, 21., 23.), (0., 1., 1., 0.)))
        curve_weight = float(np.interp(abs(setpoint), (.65, 1., 2.5, 3.1), (0., 1., 1., 0.)))
        steady_scale = shaping.get_kia_ev6_ff_scale(setpoint, 0.0, speed)
        ff_scale += .60 * road_speed * curve_weight * (steady_scale - ff_scale)
      if (self.ev6_hda2 and speed > 27. and .45 < abs(setpoint) < 1.45 and jerk != 0. and
          not (self.steering_pressed or self.previous_pressed)):
        highway = np.interp(speed, (27., 31.), (0., 1.))
        arc = np.interp(abs(setpoint), (.45, .65, 1.15, 1.45), (0., 1., 1., 0.))
        steady_scale = shaping.get_kia_ev6_ff_scale(setpoint, 0., speed)
        ff_scale += EV6_HDA2_HIGHWAY_PHASE_BLEND * highway * arc * (steady_scale - ff_scale)
      value *= ff_scale * shaping.get_kia_ev6_center_taper_scale(setpoint, speed)
      ev6_ff = self.ev6_ff
      if ev6_ff is not None and self.ev6_ff_active:
        speed_weight = min(1., max(0., (speed - 27.) / 3.))
        demand = max(abs(setpoint), abs(self.future_lateral_accel))
        curve_weight = min(1., max(0., (.45 - demand) / .25))
        if speed_weight > 0. and curve_weight > 0. and np.isfinite(value):
          adjustment = (ev6_ff.update(value) - value) * .8 * speed_weight * curve_weight
          shaped = value + min(.12, max(-.12, adjustment))
          return shaped if shaped * value > 0. else 0.
        ev6_ff.initialized = False
      return value
    if self.profile == 'kia_carnival':
      return value * shaping.get_kia_carnival_unwind_ff_scale(setpoint, measurement, jerk, speed)
    return value

  def friction_context(self, setpoint, jerk, measurement, speed):
    base = shaping.get_hkg_canfd_base_friction_threshold(speed) if self.canfd else shaping.get_standard_friction_threshold(speed)
    if self.profile == 'ioniq_5':
      threshold = shaping.get_ioniq_5_friction_threshold(speed, setpoint, jerk)
      if self.ioniq_5_hda2 and speed > 27.0 and not (self.steering_pressed or self.previous_pressed):
        highway = float(np.interp(speed, [27.0, 29.0], [0.0, 1.0]))
        arc = float(np.interp(abs(setpoint), [0.45, 0.65, 1.25, 1.6], [0.0, 1.0, 1.0, 0.0]))
        threshold += 0.18 * highway * arc
        high_speed = float(np.interp(speed, (28., 30., 33., 36.), (0., 1., 1., 0.)))
        shallow_arc = float(np.interp(abs(setpoint), (.35, .45, .70, .90), (0., 1., 1., 0.)))
        threshold += .80 * high_speed * shallow_arc
      threshold += .75 * self.ioniq_5_center
      return threshold, 1 + (
        shaping.get_ioniq_5_friction_scale(speed, setpoint, jerk) - 1
      ) * shaping.get_ioniq_5_center_taper_scale(setpoint, speed)
    if self.profile == 'kia_niro_ev' and not self.steering_pressed:
      return shaping.get_kia_niro_ev_friction_threshold(speed, setpoint, jerk, self.future_lateral_accel), 1
    if self.profile == 'kia_niro_phev_2022':
      return shaping.get_kia_niro_phev_2022_friction_threshold(speed, setpoint, jerk), 1
    if self.profile == 'kia_stinger_2022':
      return shaping.get_kia_stinger_2022_friction_threshold(
        speed, setpoint, jerk, self.future_lateral_accel, self.steering_pressed or self.previous_pressed), 1
    if self.profile == 'kia_forte':
      return shaping.get_kia_forte_friction_threshold(speed, setpoint, jerk), 1
    if self.profile == 'kia_ev6':
      return shaping.get_kia_ev6_friction_threshold(speed, setpoint, jerk), 1 + (
        shaping.get_kia_ev6_friction_scale(speed, setpoint, jerk) - 1
      ) * shaping.get_kia_ev6_center_taper_scale(setpoint, speed)
    if self.profile == 'kia_carnival':
      self.hev_center_weight = (shaping.get_kia_carnival_hev_center_weight(
        speed, setpoint, measurement, jerk, self.future_lateral_accel)
        if self.carnival_hev and not self.steering_pressed and not self.previous_pressed else 0.0)
      if not self.steering_pressed and not self.previous_pressed:
        self.hev_center_weight = max(self.hev_center_weight,
          shaping.get_kia_carnival_crawl_center_weight(speed, setpoint, self.future_lateral_accel))
      threshold = shaping.get_kia_carnival_friction_threshold(speed, setpoint, jerk)
      return (threshold + shaping.KIA_CARNIVAL_HEV_CENTER_FRICTION_INCREMENT * self.hev_center_weight,
              shaping.get_kia_carnival_friction_center_fade_scale(setpoint, speed))
    if self.profile == 'tucson_4th_gen':
      threshold = shaping.get_tucson_4th_gen_friction_threshold(speed, setpoint, jerk)
      if self.steering_pressed or self.previous_pressed:
        return threshold, 1.0
      road_speed = np.interp(speed, (4., 10.), (0., 1.))
      shallow_turn = np.interp(abs(setpoint), (.30, .85), (1., 0.))
      friction_scale = 1.0 - .45 * road_speed * shallow_turn
      if self.tucson_stock_camera and self.tucson_output_active:
        speed_weight = np.interp(speed, (13., 20., 28., 32.), (0., 1., 1., 0.))
        demand = max(abs(setpoint), abs(self.future_lateral_accel))
        arc_weight = np.interp(demand, (.85, 1.65), (1., 0.))
        corrections = np.interp(abs(setpoint - measurement), (.08, .35), (0., 1.))
        shallow = np.interp(demand, (.40, 1.15), (1., 0.))
        shallow_damping = np.interp(speed, (18., 22.), (.68, .90))
        friction_scale *= 1.0 - speed_weight * max(.55 * arc_weight * corrections, shallow_damping * shallow)
      return threshold, friction_scale
    if self.profile == 'kona_non_scc':
      return shaping.get_kona_non_scc_friction_threshold(speed, setpoint, jerk), 1
    if self.profile == 'kona_ev_2022':
      return shaping.get_kona_ev_2022_friction_threshold(speed, setpoint), 1
    return (base, 1.0)

  def pid_error_context(self, error, setpoint, speed):
    if self.ioniq_5_center or self.ioniq_5_arc:
      return error * (1. - max(.60 * self.ioniq_5_arc, .45 * self.ioniq_5_center))
    if self.ioniq_5_low_speed_feedback:
      speed_weight = np.interp(speed, (2.5, 5., 9.5, 12.), (0., 1., 1., 0.))
      demand = max(abs(setpoint), abs(self.future_lateral_accel))
      straight_weight = np.interp(demand, (.18, .45), (1., 0.))
      return error * (1. - .55 * speed_weight * straight_weight)
    if self.ev6_hda1_weight:
      return error * (1. - .42 * self.ev6_hda1_weight)
    if self.profile == 'tucson_4th_gen' and not (self.steering_pressed or self.previous_pressed):
      speed_weight = np.interp(speed, (4., 7., 18., 22.), (0., 1., 1., 0.))
      shallow_curve = np.interp(abs(setpoint), (.65, 1.15), (1., 0.))
      steady_speed = np.interp(speed, (8., 10., 15., 18.), (0., 1., 1., 0.))
      steady_curve = np.interp(abs(setpoint), (.5, .85), (1., 0.))
      steady_demand = np.interp(abs(self.jerk_filter.x), (.5, 1.0), (1., 0.))
      damping = .15 * speed_weight * shallow_curve + .30 * steady_speed * steady_curve * steady_demand
      if 21. < speed < 31. and abs(error) > .14:
        highway = np.interp(speed, (21., 24., 27., 31.), (0., 1., 1., 0.))
        curve = np.interp(abs(setpoint), (.9, 1.7), (1., 0.))
        transition = np.interp(abs(self.jerk_filter.x), (.8, 1.5), (1., 0.))
        feedback = np.interp(abs(error), (.14, .38), (0., 1.))
        damping += .35 * highway * curve * transition * feedback
      feedback = error * (1.0 - damping)
      if abs(error) > .12 and abs(setpoint) < 1.55 and (1. < speed < 5. or 15. < speed < 31.):
        road_weight = np.interp(speed, (15., 18., 27., 31.), (0., 1., 1., 0.))
        crawl_weight = np.interp(speed, (1., 2., 3.5, 5.), (0., 1., 1., 0.))
        turn_weight = np.interp(abs(setpoint), (.62, 1.55), (1., 0.))
        steady_weight = np.interp(abs(self.jerk_filter.x), (.65, 1.5), (1., 0.))
        error_weight = np.interp(abs(error), (.12, .38), (0., 1.))
        feedback *= 1.0 - (.42 * road_weight + .22 * crawl_weight) * turn_weight * steady_weight * error_weight
      return feedback
    return error * (1.0 - shaping.KIA_CARNIVAL_HEV_CENTER_ERROR_REDUCTION * self.hev_center_weight)

  def jerk_deadzone(self, setpoint, jerk, measurement, speed):
    if self.profile == 'ioniq_5':
      return shaping.get_ioniq_5_friction_jerk_deadzone(speed, setpoint)
    if self.profile == 'kia_carnival':
      return shaping.get_kia_carnival_friction_jerk_deadzone(speed, setpoint, jerk)
    return 0.0

  def output_context(self, value, setpoint, jerk, measurement, speed):
    if self.profile == 'sonata' and 2.0 < speed < 12.0 and not (self.steering_pressed or self.previous_pressed):
      return value * shaping.get_sonata_low_speed_center_output_scale(setpoint, self.future_lateral_accel, speed)
    if self.profile == 'ioniq_5':
      limit = shaping.get_ioniq_5_low_speed_output_limit(
        setpoint, jerk, speed, self.requested_curvature if not self.steering_pressed and not self.previous_pressed else 0.0, value)
      return float(np.clip(value, -limit, limit))
    if self.profile == 'kia_niro_phev_2022':
      return value * shaping.get_kia_niro_phev_2022_center_taper_scale(setpoint, speed)
    if self.profile == 'kia_stinger_2022':
      return value * shaping.get_kia_stinger_2022_center_taper_scale(setpoint, speed)
    if self.profile == 'kia_ev6':
      scale = (shaping.get_kia_ev6_low_speed_center_taper_scale(setpoint, speed) *
               shaping.get_kia_ev6_center_output_scale(setpoint, speed, self.future_lateral_accel))
      if self.ev6_hda1_weight:
        # Restore some feedback on persistent drift, backing off as the car catches up.
        taper = .36
        if self.ev6_curve_active:
          error = self.future_lateral_accel - measurement
          predicted = error - .14 * self.measurement_filter.x if self.ev6_tracking_active else 0.
          limit = min(.12 * abs(value), .14 * abs(error), .0224)
          correction = self.ev6_tracking_trim.update(max(-limit, min(limit, .07 * predicted)))
          self.ev6_tracking_trim.x = max(-limit, min(limit, correction))
          if correction * error > 0. and value:
            taper -= self.ev6_tracking_trim.x / value
        scale *= 1. - taper * self.ev6_hda1_weight
      if self.ev6_stock_curve:
        # Ease into the turn less when measured acceleration already exceeds
        # both the delayed target and the upcoming request. Never add torque.
        future = self.future_lateral_accel
        if (self.ev6_curve_active and speed > 18. and value * setpoint > 0. and setpoint * future > 0. and
            min(abs(future), abs(setpoint)) > 1.2):
          excess = np.sign(setpoint) * measurement - max(abs(setpoint), abs(future))
          weight = min(1., (speed - 18.) / 4., (min(abs(future), abs(setpoint)) - 1.2) / .6)
          # Reach full relief at 0.25 m/s² excess while retaining the same slew limit.
          relief = .10 * weight * min(1., max(0., (excess - .03) / .22))
          # Smooth small tracking fluctuations but release completely at the target.
          limit = .10 * weight * min(1., max(0., excess / .14))
          self.ev6_curve_relief = min(limit, self.ev6_curve_relief + np.clip(relief - self.ev6_curve_relief, -.4 * self.dt, .4 * self.dt))
          scale *= 1. - self.ev6_curve_relief
        else:
          self.ev6_curve_relief = 0.
      if self.ev6_low_speed_trim is not None:
        # Release residual torque opposing a shallow correction as speed changes.
        if self.ev6_curve_active and self.ev6_tracking_active and speed < 22.35:
          demand = max(abs(setpoint), abs(self.future_lateral_accel))
          weight = min(1., (.40 - demand) / .22, (.012 - abs(self.requested_curvature)) / .008, (22.35 - speed) / 4.)
          error = setpoint - measurement
          trim = self.ev6_low_speed_trim.update(max(-.035, min(.035, .25 * error)))
          if weight > 0. and value * error < 0. and trim * error > 0.:
            scale *= 1. - weight * min(.35, min(abs(trim), .45 * abs(error)) / abs(value))
        else:
          self.ev6_low_speed_trim.x = 0.
      if self.ev6_hda2 and 7.5 < speed < 23.0 and not (self.steering_pressed or self.previous_pressed):
        speed_weight = np.interp(speed, (7.5, 10.5, 16.0, 23.0), (0.0, 1.0, 1.0, 0.0))
        demand = max(abs(setpoint), abs(self.future_lateral_accel))
        center_weight = np.interp(demand, (0.17, 0.45), (1.0, 0.0))
        scale *= 1.0 - speed_weight * (0.20 * center_weight +
                                       EV6_HDA2_EXTRA_CENTER_DAMPING * np.interp(demand, (0.30, 0.45), (1.0, 0.0)))
      return float(value * scale)
    if self.profile == 'kia_carnival':
      return (
        value
        * shaping.get_kia_carnival_center_taper_scale(setpoint, speed)
        * shaping.get_kia_carnival_unwind_output_scale(
          setpoint, measurement, jerk, speed,
          output_torque=value if self.carnival_hev and not self.steering_pressed and not self.previous_pressed else None)
        * shaping.get_kia_carnival_highway_transition_output_scale(setpoint, jerk, speed)
      )
    if self.profile == 'tucson_4th_gen':
      value *= shaping.get_tucson_4th_gen_center_taper_scale(setpoint, speed)
      if 5.0 < speed < 21.0 and abs(setpoint) < 1.25 and abs(setpoint - measurement) > .16:
        speed_weight = np.interp(speed, (5., 7., 16., 21.), (0., 1., 1., 0.))
        turn_weight = np.interp(abs(setpoint), (.75, 1.25), (1., 0.))
        error_weight = np.interp(abs(setpoint - measurement), (.16, .60), (0., 1.))
        value *= 1.0 - .35 * speed_weight * turn_weight * error_weight
      if (16.0 < speed < 31.0 and abs(setpoint) < 1.35 and abs(setpoint - measurement) > .16 and
          not (self.steering_pressed or self.previous_pressed)):
        speed_weight = np.interp(speed, (16., 20., 27., 31.), (0., 1., 1., 0.))
        turn_weight = np.interp(abs(setpoint), (.85, 1.35), (1., 0.))
        error_weight = np.interp(abs(setpoint - measurement), (.16, .52), (0., 1.))
        value *= 1.0 - .28 * speed_weight * turn_weight * error_weight
      if self.tucson_output_active and self.tucson_output is not None:
        demand = max(abs(setpoint), abs(self.future_lateral_accel))
        gradual_curve = np.interp(speed, (12., 18.), (0., .85)) * np.interp(abs(jerk), (.7, 1.5), (1., 0.))
        blend = .92 * np.interp(speed, (3.5, 9.), (0., 1.)) * np.interp(demand, (.9, 1.75 + gradual_curve), (1., 0.))
        road_weight = arc_weight = 0.
        if self.tucson_stock_camera:
          road_weight = np.interp(speed, (13., 20., 28., 32.), (0., 1., 1., 0.))
          arc_weight = np.interp(demand, (.85, 1.65), (1., 0.))
          blend += road_weight * arc_weight * (1.0 - blend)
        if blend > 0. and np.isfinite(value):
          adjustment = float(np.clip(blend * (self.tucson_output.update(value) - value), -.24, .24))
          if adjustment * value > 0.:
            adjustment *= np.interp(demand, (.55, 1.4), (1., 0.))
          output = value + adjustment
          if road_weight and arc_weight:
            small = np.interp(abs(output), (.13, .34), (1., 0.))
            output *= 1. - .18 * road_weight * arc_weight * small
          return output if output * value > 0. else 0.
        self.tucson_output.initialized = False
      return value
    if self.profile == 'kona_non_scc':
      value *= shaping.get_kona_non_scc_center_taper_scale(setpoint, speed)
      if value * setpoint > 0 or setpoint * jerk < 0:
        value *= shaping.get_kona_non_scc_highway_transition_output_scale(setpoint, jerk, speed)
      return value
    if self.profile == 'kona_ev_2022':
      return value * shaping.get_kona_ev_2022_center_output_scale(setpoint, speed)
    return value
