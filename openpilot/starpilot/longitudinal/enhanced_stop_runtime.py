"""Current-drive Enhanced Stop owner with bounded preference reads and live scene inputs."""

from dataclasses import replace
import math

from opendbc.car.gm.values import CAR as GM, is_bolt_euv_longitudinal, is_bolt_pedal_profile
from opendbc.car.honda.values import HondaFlags
from openpilot.starpilot.conditional_mode.curve import frozen_raw_curve
from openpilot.starpilot.conditional_mode.preferences import CEMOptions, decode_preferences, PreferenceError
from openpilot.starpilot.conditional_mode.projection import _horizon
from openpilot.starpilot.conditional_mode.stop import (
  FROZEN_RAW_STOP_DISTANCE_M, STOP_MODEL_RELEASE_MARGIN_M, StopFrame as LightFrame, StopLead, StopLightDetector,
)
from openpilot.starpilot.lead_tracking import LeadDetector
from openpilot.starpilot.longitudinal.enhanced_stop_hold import selected as always_hold_selected
from openpilot.starpilot.longitudinal.enhanced_stop import (
  MODEL_SIGN_FINISH_DISTANCE_M, EnhancedStop, StopFrame, StopPlan, vehicle_tune,
)
from openpilot.starpilot.model_geometry import normalized_origin, road_curvature, standstill_clear_horizon, standstill_release_speed
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.longitudinal.voacc import selected as voacc_selected
from openpilot.starpilot.longitudinal.stop_resume import StopResume
from openpilot.starpilot.longitudinal.toyota_output_policy import corolla_eligible
from openpilot.starpilot.longitudinal.enhanced_stop_braking import eligible as distance_braking_eligible, kona_eligible
from openpilot.starpilot.speed_limits.vision.stop_observation import CONTROL_STOP_MAX_AGE_NS, StopConfirmation


KEY = 'ForceStops'
OFFSET_KEY = 'ForceStopDistanceOffset'
SOURCE_AGE_NS = 150_000_000
DEPARTURE_MAX_DISTANCE = 12.0
DEPARTURE_MAX_LATERAL = 1.0
DEPARTURE_MIN_SPEED = 0.3
DEPARTURE_MIN_ACCEL = 0.15
DEPARTURE_MIN_MODEL_ACCEL = 0.1
DEPARTURE_CONFIRM_NS = 200_000_000


def lead_departing(lead, model, car) -> bool:
  """A stopped Corolla's radar lead pulling away while the model plans to go."""
  try:
    values = (float(lead.dRel), float(lead.yRel), float(lead.vLead), float(lead.aLeadK), float(model.action.desiredAcceleration))
    return bool(car.standstill is True and lead.present is True and lead.radar is True and all(math.isfinite(v) for v in values) and
                0.0 < values[0] <= DEPARTURE_MAX_DISTANCE and abs(values[1]) <= DEPARTURE_MAX_LATERAL and
                values[2] >= DEPARTURE_MIN_SPEED and values[3] >= DEPARTURE_MIN_ACCEL and
                model.action.shouldStop is False and values[4] >= DEPARTURE_MIN_MODEL_ACCEL)
  except (AttributeError, TypeError, ValueError):
    return False


def standstill_takeoff_light(model, car) -> bool | None:
  """Fresh takeoff metadata only; Enhanced Stop keeps its strict spatial policy."""
  if not standstill_release_speed(car.standstill, car.vEgo, car.vEgoRaw):
    return None
  should_stop = model.action.shouldStop
  if type(should_stop) is not bool:
    return None
  horizon = standstill_clear_horizon(model)
  if horizon is None:
    return None
  return should_stop or horizon < FROZEN_RAW_STOP_DISTANCE_M + STOP_MODEL_RELEASE_MARGIN_M


def model_slow_point(model, speed: float) -> float | None:
  position, velocity = model.position.x, model.velocity.x
  if len(position) != len(velocity) or not position or not math.isfinite(speed):
    return None
  if not all(math.isfinite(value) for values in (position, velocity) for value in values):
    return None
  for i in range(1, len(velocity)):
    v = velocity[i]
    distance = position[i] - position[0]
    if not 0. < distance <= 55. or v > min(1.8, speed - .3) or v > velocity[i - 1]:
      continue
    if v <= 0. or i == len(velocity) - 1 or v <= velocity[i + 1]:
      return distance
  return None


def _finish_light_stop(cp, model, frame, plan, policy, previous):
  accord = cp.carFingerprint == 'HONDA_ACCORD' and cp.flags & HondaFlags.HYBRID
  if not (accord or cp.carFingerprint == 'HYUNDAI_PALISADE_2023'):
    return False
  if not (plan.forcing and policy.from_light and plan.episode_ns and frame.model_ns - plan.episode_ns >= 1_000_000_000 and
          frame.follow_model_stop and not plan.should_stop and
          not (frame.sign or policy.sign_confirmed or policy.queue_line is not None or frame.tracking_lead or
               frame.lead_present or frame.secondary_lead or frame.resume_requested or frame.pedal_override or
               frame.standstill or frame.blinker or frame.driving_in_curve) and
          math.isfinite(model.action.desiredAcceleration) and model.action.desiredAcceleration < 0.):
    return False
  # An Accord can creep above the normal stop threshold as the forecast starts moving again.
  # Keep finishing only this same light stop while the model still requests braking.
  if (accord and previous.should_stop and previous.forcing and previous.episode_ns == plan.episode_ns and
      0 < frame.model_ns - previous.model_ns <= SOURCE_AGE_NS and 0. < frame.speed_mps <= 1.2):
    return True
  if not (0. < frame.speed_mps <= .9 and frame.acceleration_mps2 is not None and frame.acceleration_mps2 < 0. and
          0. <= plan.tracked_distance_m <= (4. if accord else 0.)):
    return False
  x, v = model.position.x, model.velocity.x
  if accord:
    x = normalized_origin(tuple(x))
  return (len(x) == len(v) == 33 and all(0. <= d <= 1.25 for d in x) and x[-1] > 0. and
          abs(v[0] - frame.speed_mps) <= .3 and all(-.15 <= speed <= 1.2 for speed in v) and
          all(abs(v[i]) <= .15 for i in range(20, 33)))


def dashboard_stop_sign(sm, *, now_ns: int, drive_id: int) -> bool:
  try:
    if not sm.seen['starpilotCarState'] or not sm.valid['starpilotCarState']:
      return False
    stamp = int(sm.logMonoTime['starpilotCarState'])
    return bool(drive_id < stamp <= now_ns and now_ns - stamp <= SOURCE_AGE_NS and
                sm['starpilotCarState'].dashboardStopSign > 0)
  except (AttributeError, KeyError, TypeError, ValueError):
    return False


class EnhancedStopRuntime:
  def __init__(self, params):
    self.params = params
    self.policy = EnhancedStop()
    self.resume = StopResume()
    self.vision_stop = StopConfirmation()
    self.vision_ranged_ns = 0
    self.light = StopLightDetector()
    self.lead = LeadDetector()
    self.plan = StopPlan()
    self.drive_id = 0
    self.identity = None
    self.sources = None
    self.next_refresh_ns = 0
    self.enabled = False
    self.always_hold = False
    self.auto_resume_signs = False
    self.takeoff_preferences_valid = False
    self.vision_only = False
    self.offset = 0
    self.options = CEMOptions()
    self.clock_offset = None
    self.departure_since = None
    self.queue_blocked = False
    self.stopped_track = None
    self.wide_queue_gap = False
    self.vision_range = None

  def reset(self):
    self.vision_stop.reset()
    self.vision_ranged_ns = 0
    self.resume.reset()
    self.policy.reset()
    self.light.reset()
    self.lead.reset()
    self.plan = StopPlan()
    self.departure_since = None
    self.queue_blocked = False
    self.stopped_track = None
    self.wide_queue_gap = False
    self.vision_range = None

  def _takeoff_plan(self, car, model, takeoff_observed, takeoff_light, sign, takeoff_enabled):
    # A short stationary model horizon alone also sets the light hold in a queue.
    # Keep actual signal/sign observations latched across noisy stationary geometry.
    if car.standstill and (self.light.light_detected or self.light.committed or sign or self.policy.sign_confirmed or
                           self.plan.forcing or self.plan.should_stop or self.plan.manual_hold):
      self.queue_blocked = True
    candidate = (takeoff_observed and takeoff_light and car.standstill and not self.queue_blocked and
                 not self.always_hold and self.policy.queue_line is None and not car.leftBlinker and not car.rightBlinker and
                 self.stopped_track is not None and (self.stopped_track == -1 or model.action.shouldStop))
    horizon = (standstill_clear_horizon(model) or 0.) if candidate else 0.
    # A small steering offset at rest need not imply a turn. Only extend the
    # radar queue window for a long, straight path with stationary wheels.
    normal = horizon >= 10. and not self.wide_queue_gap and abs(car.steeringAngleDeg) < 10.
    straight = (not normal and takeoff_enabled and horizon >= 50. and self.stopped_track != -1 and
                abs(car.steeringAngleDeg) < 12. and car.vEgoRaw == 0. and
                standstill_release_speed(car.standstill, car.vEgo, car.vEgoRaw) and
                len(model.position.y) == 33 and
                all(math.isfinite(y) and (x > 15. or abs(y) <= .25)
                    for x, y in zip(model.position.x, model.position.y, strict=True)))
    queue = normal or straight
    self.plan = replace(self.plan, takeoff_light_observed=takeoff_observed, takeoff_light=takeoff_light and not queue,
                        queue_creep=queue, straight_departure=straight)

  def _preferences(self, now_ns: int):
    if now_ns < self.next_refresh_ns:
      return
    self.next_refresh_ns = now_ns + 1_000_000_000
    keys = (KEY, OFFSET_KEY, 'SafeMode', 'ConditionalModeConfig')
    try:
      values = tuple(read_saved(self.params, key, 4096 if key == 'ConditionalModeConfig' else 16) for key in keys)
      if self.sources is not None and values[:3] != self.sources[:3]:
        self.reset()
      self.sources = values
      if not all(readable for _, readable in values):
        raise ValueError('unreadable Enhanced Stop settings')
      master, offset, safe, conditional = (raw for raw, _ in values)
      if master not in (None, b'0', b'1') or safe not in (None, b'0', b'1'):
        raise ValueError('invalid Enhanced Stop switch')
      self.offset = int(offset) if offset is not None else 0
      if not -20 <= self.offset <= 20:
        raise ValueError('invalid stop offset')
      self.options = decode_preferences(conditional).cem if conditional is not None else CEMOptions()
      self.enabled = master == b'1' and safe in (None, b'0')
      self.takeoff_preferences_valid = safe in (None, b'0')
    except (OSError, RuntimeError, TypeError, ValueError, PreferenceError):
      self.enabled = False
      self.takeoff_preferences_valid = False
      self.reset()

  def sample(self, sm, cp, *, now_ns: int, now_boot_ns: int, drive_id: int,
             follow_seconds: float | None, traffic_mode: bool | None, takeoff_enabled: bool = False) -> StopPlan:
    self._preferences(now_ns)
    try:
      identity = (str(cp.carFingerprint), bool(cp.openpilotLongitudinalControl), bool(cp.passive),
                  bool(cp.dashcamOnly), bool(cp.notCar))
      if identity != self.identity or drive_id != self.drive_id:
        self.reset()
        self.identity, self.drive_id = identity, drive_id
        self.always_hold = always_hold_selected(self.params)
        self.auto_resume_signs = read_saved(self.params, 'AutoResumeStopSigns', 8) == (b'1', True)
        self.vision_only = cp.radarUnavailable or voacc_selected(self.params, cp)
      offset = now_boot_ns - now_ns
      if self.clock_offset is None or abs(offset - self.clock_offset) > 1_000_000:
        self.clock_offset = offset
        self.reset()
        return self.plan
      services = ('modelV2', 'carState', 'carControl', 'controlsState', 'selfdriveState', 'radarState')
      current = all(sm.valid[name] and sm.alive[name] and
                    drive_id < sm.logMonoTime[name] <= now_ns and
                    0 <= now_ns - sm.logMonoTime[name] <= SOURCE_AGE_NS and
                    drive_id < int(sm.recv_time[name] * 1e9) <= now_ns and
                    0 <= now_ns - int(sm.recv_time[name] * 1e9) <= SOURCE_AGE_NS for name in services)
      car, control, state, model = (sm[name] for name in ('carState', 'carControl', 'selfdriveState', 'modelV2'))
      monitor_queue = self.takeoff_preferences_valid and car.standstill
      if ((not self.enabled and not (takeoff_enabled or monitor_queue)) or (takeoff_enabled and not self.takeoff_preferences_valid) or
          not identity[1] or any(identity[2:]) or drive_id <= 0 or not current or
          not car.canValid or car.canTimeout or not (control.longActive or control.latActive) or
          sm['controlsState'].forceDecel or (traffic_mode is not False and not self.policy.forcing) or
          not 0 < model.timestampEof <= now_boot_ns or now_boot_ns - model.timestampEof > SOURCE_AGE_NS):
        self.reset()
        return self.plan
      stamp = int(sm.logMonoTime['modelV2'])
      horizon = _horizon(model)
      curvature = road_curvature(model, car.vEgo)
      raw_curve = frozen_raw_curve(model, car.vEgo, sm['controlsState'].curvature, car.leftBlinker, car.rightBlinker)
      lead = sm['radarState'].leadOne
      if not car.standstill:
        self.queue_blocked = False
      # Vision leads use -1 for every object. A range jump or lost observation
      # invalidates the stopped lead instead of joining two different cars.
      vision = self.vision_only and not lead.radar and lead.radarTrackId == -1
      continuous = (vision and self.vision_range is not None and 0 < stamp - self.vision_range[0] <= SOURCE_AGE_NS and
                    abs(lead.dRel - self.vision_range[1]) <= .35 and abs(lead.yRel - self.vision_range[2]) <= .25)
      self.vision_range = (stamp, lead.dRel, lead.yRel) if monitor_queue and vision and lead.present else None
      if (not monitor_queue or not control.longActive or not state.enabled or
          car.brakePressed or car.gasPressed or not lead.present or
          not (vision and continuous or lead.radar and lead.radarTrackId >= 0) or
          not abs(lead.yRel) <= .5 or not .95 <= lead.modelProb <= 1.):
        self.stopped_track = None
      elif abs(lead.vLead) <= .15 and 2.5 <= lead.dRel <= (6.5 if takeoff_enabled and lead.radar else 6.):
        self.stopped_track = lead.radarTrackId
        self.wide_queue_gap = lead.dRel > 6.
      elif self.stopped_track != lead.radarTrackId:
        self.stopped_track = None
      departing = takeoff_enabled and corolla_eligible(cp) and lead_departing(lead, model, car)
      self.departure_since = (stamp if self.departure_since is None else self.departure_since) if departing else None
      departed = self.departure_since is not None and stamp - self.departure_since >= DEPARTURE_CONFIRM_NS
      perception_available = horizon is not None and curvature is not None and raw_curve is not None
      tracked = None
      light_context = False
      if car.standstill and (self.light.light_detected or self.light.committed or self.light.standstill_committed):
        self.queue_blocked = True
      if perception_available:
        tracked = self.lead.step(lead, model, speed_mps=float(car.vEgo), t_follow_s=follow_seconds,
                                 standstill=bool(car.standstill), observed_mono_s=stamp / 1e9, now_mono_s=now_ns / 1e9,
                                 radar_fresh=True, model_fresh=True, car_fresh=True, headway_fresh=follow_seconds is not None)
        perception_available = tracked.tracked is not None
      if perception_available:
        assert raw_curve is not None and tracked is not None
        stop_lead = StopLead(bool(lead.present), float(lead.dRel), float(lead.vLead), bool(lead.radar),
                             float(lead.modelProb), tracked.tracked)
        observation = self.light.step(LightFrame(
          observed_mono_s=min(int(sm.logMonoTime[name]) for name in services) / 1e9,
          now_mono_s=now_ns / 1e9, speed_mps=float(car.vEgo), model_horizon_m=horizon,
          model_stop_time_s=self.options.model_stop_s if self.options.stop_lights or takeoff_enabled else 0.0,
          traffic_mode=False, stop_sign_confirmed=False, forcing_stop=self.policy.forcing,
          lead=stop_lead, standstill=bool(car.standstill), left_blinker=bool(car.leftBlinker),
          right_blinker=bool(car.rightBlinker), steering_angle_deg=float(car.steeringAngleDeg),
          driving_in_curve=raw_curve[1], car_fingerprint=str(cp.carFingerprint), dashboard_stop_sign=False,
          pedal_override=bool(car.gasPressed), model_tick_mono_s=stamp / 1e9,
          model_should_stop=bool(model.action.shouldStop), stationary_launch_clear=departed))
        perception_available = observation.light_detected is not None
        light_context = observation.light_detected is True or (observation.standstill_hold is True and
                                                             observation.standstill_reason == 'light')
      else:
        self.light.reset()
        self.lead.reset()
      takeoff_observed, takeoff_light = perception_available, bool(light_context)
      if (takeoff_enabled or monitor_queue) and not perception_available:
        fallback = standstill_takeoff_light(model, car)
        if fallback is not None:
          takeoff_observed, takeoff_light = True, fallback and not departed
      if (takeoff_enabled or monitor_queue) and not self.enabled:
        # Perception may veto takeoff while Enhanced Stop stays entirely inactive.
        self.resume.reset()
        self.policy.reset()
        self.plan = StopPlan(model_ns=stamp)
        sign = False
        if car.standstill:
          observed = self.vision_stop.observe_message(sm, now_ns=now_ns, now_boot_ns=now_boot_ns, drive_id=drive_id)
          sign = bool(observed and 0 <= now_ns - observed <= CONTROL_STOP_MAX_AGE_NS) or dashboard_stop_sign(
            sm, now_ns=now_ns, drive_id=drive_id)
        self._takeoff_plan(car, model, takeoff_observed, takeoff_light, sign, takeoff_enabled)
        return self.plan
      # Model trajectories can oscillate around zero velocity at a predicted
      # stop. Invalid geometry cannot acquire a stop or prove that it is clear;
      # an existing commitment continues from fresh car odometry below.
      resume_requested = self.resume.consume(now_ns=now_ns, drive_id=drive_id, car_ns=int(sm.logMonoTime['carState']))
      # Keep model perception warm during AOL and a manual brake stop. Only
      # actual longitudinal ownership may produce a stop target or hold.
      if not control.longActive or not state.enabled or car.brakePressed:
        self.resume.reset()
        self.policy.reset()
        self.plan = StopPlan()
        return self.plan
      vision_sign = self.vision_stop.observe_message(
        sm, now_ns=now_ns, now_boot_ns=now_boot_ns, drive_id=drive_id)
      vision_fresh = bool(vision_sign and 0 <= now_ns - vision_sign <= CONTROL_STOP_MAX_AGE_NS)
      vision_distance = None
      if vision_fresh and self.vision_stop.distance_m is not None:
        self.vision_ranged_ns = vision_sign
        vision_distance = self.vision_stop.distance_m - float(car.vEgo) * (stamp - vision_sign) / 1e9
      dashboard_sign = dashboard_stop_sign(sm, now_ns=now_ns, drive_id=drive_id)
      distance_enabled = distance_braking_eligible(cp)
      # A stationary forecast tail alone does not identify a fixed stop line.
      frame = StopFrame(stamp, float(car.vEgo), horizon, light_context, horizon is not None and horizon < 50,
                        bool(model.action.shouldStop), bool(car.standstill), True, bool(car.gasPressed),
                        tracked is not None and tracked.tracked is True, bool(lead.present), float(lead.dRel), float(lead.vLead),
                        raw_curve[1] if raw_curve is not None else False, curvature[0] if curvature is not None else None,
                        bool(car.leftBlinker or car.rightBlinker), float(car.steeringAngleDeg), resume_requested=resume_requested,
                        perception_available=perception_available,
                        invalid_launch_path=bool(car.standstill and self.policy.forcing and horizon is None and
                                                 not model.action.shouldStop and len(model.position.x) and
                                                 standstill_clear_horizon(model) is None),
                        sign=dashboard_sign or vision_fresh,
                        dashboard_sign=dashboard_sign, vision_distance_m=vision_distance, always_hold=self.always_hold,
                        auto_resume_signs=self.auto_resume_signs,
                        acceleration_mps2=float(car.aEgo), actuator_delay_s=float(cp.longitudinalActuatorDelay),
                        radar_track_id=int(lead.radarTrackId) if lead.present and lead.radar and lead.radarTrackId >= 0 else None,
                        vision_source_ns=int(vision_sign) if vision_fresh else 0,
                        acceleration_ns=int(sm.logMonoTime['carState']), sample_ns=now_ns,
                        secondary_lead=bool(sm['radarState'].leadTwo.present),
                        follow_model_stop=bool(state.experimentalMode and (self.offset == 0 or not distance_enabled)),
                        moving_preview=bool(perception_available and not model.action.shouldStop and
                                            len(model.velocity.x) == len(model.position.x) and
                                            math.isfinite(model.velocity.x[-1])),
                        path_end_speed_mps=(float(model.velocity.x[-1]) if len(model.velocity.x) and
                                            math.isfinite(model.velocity.x[-1]) else None))
      kona_handoff = distance_enabled and kona_eligible(cp)
      tune = replace(vehicle_tune(str(cp.carFingerprint)), distance_control=distance_enabled and not kona_handoff,
                     distance_handoff=kona_handoff)
      if self.offset == 0 and (frame.sign or self.policy.waypoint_sign_ns):
        slow_point = model_slow_point(model, frame.speed_mps)
        model_accel = float(model.action.desiredAcceleration)
        # A launch can put a shallow speed dip immediately in front of the car.
        # Do not establish a new stop there while the model is asking to go.
        if (self.policy.waypoint_distance is None and slow_point is not None and
            slow_point <= MODEL_SIGN_FINISH_DISTANCE_M and not frame.model_should_stop and
            not model_accel < 0.):
          slow_point = None
        frame = replace(frame, model_sign_waypoint=True, slow_point_m=slow_point,
                        model_acceleration_mps2=model_accel if state.experimentalMode else 0.)
      offset_ft = self.offset
      model_stop = frame.light or (self.policy.forcing and self.policy.from_light)
      if (offset_ft == 0 and cp.carFingerprint == GM.CHEVROLET_BOLT_ACC_2022_2023 and is_bolt_euv_longitudinal(cp) and
          model_stop and not (frame.sign or frame.lead_present or frame.tracking_lead or self.policy.sign_confirmed or
                              self.policy.queue_line is not None)):
        offset_ft = 4
      if (offset_ft == 0 and cp.carFingerprint == GM.CHEVROLET_BOLT_CC_2018_2021 and is_bolt_pedal_profile(cp) and
          perception_available and not (frame.lead_present or frame.tracking_lead or frame.secondary_lead or
                                        self.policy.queue_line is not None or self.policy.stop_requested or
                                        frame.model_should_stop or frame.standstill or frame.pedal_override or frame.resume_requested)):
        if (self.policy.sign_confirmed and not frame.dashboard_sign and vision_distance is not None and
            0. < vision_distance <= 30. and horizon is not None and horizon < 50.):
          offset_ft = 8
        elif model_stop and not (frame.sign or self.policy.sign_confirmed):
          offset_ft = 4
      previous = self.plan
      self.plan = self.policy.step(frame, tune, offset_ft)
      if _finish_light_stop(cp, model, frame, self.plan, self.policy, previous):
        self.plan = replace(self.plan, should_stop=True)
      if takeoff_enabled or monitor_queue:
        self._takeoff_plan(car, model, takeoff_observed, takeoff_light, frame.sign, takeoff_enabled)
      return self.plan
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, RuntimeError):
      self.reset()
      return self.plan
