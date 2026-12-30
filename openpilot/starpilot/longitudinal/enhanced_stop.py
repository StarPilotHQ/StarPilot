"""Enhanced Stop's model approach, commitment, distance and driver-release policy."""

from dataclasses import dataclass, replace
import math

from openpilot.common.realtime import DT_MDL
from openpilot.starpilot.speed_limits.vision.stop_observation import CONTROL_STOP_MAX_AGE_NS
from openpilot.starpilot.longitudinal.enhanced_stop_braking import STOP_RESERVE_M, distance_target

STANDSTILL_HOLD_NS = 1_000_000_000
STANDSTILL_CLEAR_NS = 400_000_000
STOP_COMMIT_TIME_S = .5
SIGN_CONFIRM_STEP_S = 2 * DT_MDL
SIGN_MAX_SPEED_MPS = 17.88
SIGN_MODEL_AGREE_M = 50.0
SIGN_SEED_M = 27.0
SIGN_ESTIMATE_HOLD_NS = 2_000_000_000
SIGN_BRAKING_PROOF_NS = 250_000_000
# Over a long model path a sign is only believed if stopping at its estimate would be a normal stop.
SIGN_LONG_PATH_MAX_DECEL = 2.5
SIGN_APPROACH_DECEL = 1.0
MODEL_APPROACH_DECEL = .65
# Stopped behind a car at a sign: the line is assumed one car length past that car's rear.
QUEUE_LEAD_MAX_M = 8.0
QUEUE_LEAD_LENGTH_M = 4.5
# A car still inside this margin past the line may just be moving up the queue, not through the intersection.
QUEUE_CLEAR_M = 5.0
QUEUE_SIGN_RECENT_NS = 10_000_000_000
QUEUE_MAX_SPEED_MPS = 6.0
SIGN_DEPARTING_LEAD_MPS = 1.0
# The sign leaves the camera's view about 10 m before the line
PASSED_SIGN_HOLD_NS = 4_000_000_000
PASSED_SIGN_LEAD_BACK_FRAMES = 5
MODEL_SIGN_FINISH_DISTANCE_M = 2.0
MODEL_SIGN_FINISH_SPEED_MPS = 2.0
MODEL_SIGN_APPROACH_DECEL = 2.6
MODEL_SIGN_CORRECTION_MPS = 8.0
MODEL_SIGN_BRAKING_JERK = 1.8
# Median speed (m/s) by distance to the stop (m) over 14 of the Lightning driver's manual sign and light stops
LIGHTNING_APPROACH = ((6., 10., 20., 30., 50., 75., 100., 150.), (4.0, 5.5, 8.1, 9.9, 12.3, 14.0, 15.2, 19.0))
PROFILE_TAIL_DECEL = .76
# The median profile brakes ~1.2 at 100-125 m, eases, then firms again; the driver lifts off first (~0.45, drives 18a-192)
LIGHTNING_ONSET_DECEL = .45
LIGHTNING_ONSET_END_M = 50.
# The model's stop reads 7-21 m long at signs and 0-10 m long at lights on the Lightning
LIGHTNING_HORIZON_BIAS_M = 8.
# Below ~25 m the model path shrinks with the truck's own braking (drive 194: read 11.9 m with 17.6 m left, stopped 15 m short)
LIGHTNING_HORIZON_FLOOR_M = 25.
# The cap counts down from the model's first reading, which can be 10 m short (drives 18e, 198). Checked once, at the first
# sign range: later corrections would roll past stops made before a railroad crossing in front of the sign (drive 193).
LIGHTNING_SIGN_CAP_SHORTFALL_M = 3.
# Near the sign the cap may be raised again, but only while the model path runs well past the sign: it ran 12-50 m past at
# signs we stopped short of (drives 185, 1a2, 1a7) and at most 7 m past at the railroad crossing of drive 193.
LIGHTNING_SIGN_CLEAR_PATH_M = 12.
# Farther out the camera can read the sign 4-7 m too close
SIGN_CLEAR_RANGE_M = 20.
SIGN_CLEAR_MIN_SPEED_MPS = 3.
HORIZON_BIAS_FADE_M = (20., 50.)
CEILING_SAFETY_DECEL = 2.
# The path also gets short for exit ramps (drive 19b braked -2 at 70 mph for nothing). Speed at the end of the path over
# current speed started at .69-.70 on real 62-73 mph stops and .74-.78 on ramps, which then stayed above .62.
LIGHTNING_UNSURE_PATH_MPS = 26.8
PATH_STOP_ONSET_RATIO = .72
PATH_STOP_RATIO = .62
PATH_STOP_RELEASE_RATIO = .74
PATH_STOP_CONFIRM_FRAMES = 3
UNSURE_CEILING_DROP_MPS2 = .5
# Holding .5 down to .62 left -2.2 for the rest of a real stop (drive 1ca); easing that part made drives 162, 19b end harder
UNSURE_BRAKING_RATIO = .76
# A bend also shortens the path (drives 19c, 19d braked -1 on six empty ~50 mph curves)
LIGHTNING_BEND_PATH_MPS = 17.9
BEND_LATERAL_MPS2 = .5
BEND_STOP_RATIO = .45


@dataclass(frozen=True)
class StopTune:
  handoff_m: float = 6.0
  distance_bias_m: float = 0.0
  lead_veto_m: float = 75.0
  jerk_scale: float = 0.32
  reanchor_speed_tolerance: float | None = None
  low_speed_hold_mps: float | None = None
  distance_control: bool = False
  distance_handoff: bool = False
  model_dashboard_sign_distance: bool = False
  approach_profile: tuple[tuple[float, ...], tuple[float, ...]] | None = None
  horizon_bias_m: float = 0.0
  ceiling_drop_mps2: float | None = None
  onset_decel: float | None = None
  onset_end_m: float = 0.0
  horizon_floor_m: float = 0.0
  sign_cap_shortfall_m: float | None = None
  sign_clear_path_m: float | None = None
  unsure_path_mps: float | None = None
  bend_path_mps: float | None = None
  stop_after_lead_passes_sign: bool = False


def _interp(x: float, xs: tuple[float, ...], ys: tuple[float, ...]) -> float:
  if x <= xs[0]:
    return ys[0]
  for x0, x1, y0, y1 in zip(xs, xs[1:], ys, ys[1:], strict=False):
    if x <= x1:
      return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
  return ys[-1]


def _profile_speed(profile: tuple[tuple[float, ...], tuple[float, ...]], effective: float) -> float:
  distances, speeds = profile
  if effective >= distances[-1]:
    return math.sqrt(speeds[-1] ** 2 + 2 * PROFILE_TAIL_DECEL * (effective - distances[-1]))
  return _interp(effective, distances, speeds)


def _onset_speed(tune: StopTune, effective: float, entry_speed: float) -> float | None:
  assert tune.approach_profile is not None and tune.onset_decel is not None
  end = tune.onset_end_m
  distances, _ = tune.approach_profile
  v_end = _profile_speed(tune.approach_profile, end)
  if effective <= end or entry_speed <= v_end:
    return None
  prev = max(d for d in distances if d < end)
  end_decel = (v_end ** 2 - _profile_speed(tune.approach_profile, prev) ** 2) / (2 * (end - prev))
  length = (entry_speed ** 2 - v_end ** 2) / (tune.onset_decel + end_decel)
  x = end + length - effective
  if x <= 0:
    return max(entry_speed, _profile_speed(tune.approach_profile, effective))
  braked = 2 * tune.onset_decel * x + (end_decel - tune.onset_decel) * x * x / length
  return math.sqrt(max(v_end ** 2, entry_speed ** 2 - braked))


def approach_ceiling(tune: StopTune, effective: float, decel: float, model: bool, entry_speed: float | None = None) -> float:
  if model and tune.horizon_bias_m:
    near, far = HORIZON_BIAS_FADE_M
    effective -= tune.horizon_bias_m * min(1., max(0., (effective - near) / (far - near)))
  if tune.approach_profile is None:
    return math.sqrt(2 * decel * max(0, effective - tune.handoff_m))
  if effective <= tune.handoff_m:
    return 0.
  if tune.onset_decel is not None and entry_speed is not None:
    onset = _onset_speed(tune, effective, entry_speed)
    if onset is not None:
      return onset
  return _profile_speed(tune.approach_profile, effective)


def vehicle_tune(fingerprint: str) -> StopTune:
  if fingerprint == 'FORD_F_150_LIGHTNING_MK1':
    return StopTune(approach_profile=LIGHTNING_APPROACH, horizon_bias_m=LIGHTNING_HORIZON_BIAS_M, ceiling_drop_mps2=1.2,
                    onset_decel=LIGHTNING_ONSET_DECEL, onset_end_m=LIGHTNING_ONSET_END_M,
                    horizon_floor_m=LIGHTNING_HORIZON_FLOOR_M, sign_cap_shortfall_m=LIGHTNING_SIGN_CAP_SHORTFALL_M,
                    sign_clear_path_m=LIGHTNING_SIGN_CLEAR_PATH_M,
                    unsure_path_mps=LIGHTNING_UNSURE_PATH_MPS, bend_path_mps=LIGHTNING_BEND_PATH_MPS,
                    stop_after_lead_passes_sign=True)
  if fingerprint in ('HYUNDAI_IONIQ_6', 'HYUNDAI_IONIQ_5_PE'):
    return StopTune(distance_control=True)
  if fingerprint == 'KIA_CARNIVAL_HEV_4TH_GEN':
    return StopTune(model_dashboard_sign_distance=True)
  if fingerprint == 'TOYOTA_CAMRY_TSS2':
    return StopTune(handoff_m=4.5, distance_bias_m=6.0)
  if fingerprint == 'HYUNDAI_ELANTRA_2021':
    return StopTune(lead_veto_m=90.0, jerk_scale=0.8)
  if fingerprint == 'HYUNDAI_SANTA_FE_2022':
    return StopTune(reanchor_speed_tolerance=0.25, low_speed_hold_mps=2.5)
  return StopTune()


@dataclass(frozen=True)
class StopFrame:
  model_ns: int
  speed_mps: float
  horizon_m: float | None
  light: bool
  raw_model_stopped: bool
  model_should_stop: bool
  standstill: bool
  enabled: bool
  pedal_override: bool
  tracking_lead: bool
  lead_present: bool
  lead_distance_m: float
  lead_speed_mps: float
  driving_in_curve: bool
  road_curvature: float | None
  blinker: bool
  steering_angle_deg: float
  resume_requested: bool = False
  perception_available: bool = True
  sign: bool = False
  dashboard_sign: bool = False
  vision_distance_m: float | None = None
  radar_track_id: int | None = None
  moving_preview: bool = False
  acceleration_mps2: float | None = None
  actuator_delay_s: float | None = None
  vision_source_ns: int = 0
  always_hold: bool = False
  acceleration_ns: int = 0
  sample_ns: int = 0
  follow_model_stop: bool = False
  model_sign_waypoint: bool = False
  slow_point_m: float | None = None
  model_acceleration_mps2: float = 0.
  secondary_lead: bool = False
  invalid_launch_path: bool = False
  auto_resume_signs: bool = False
  path_end_speed_mps: float | None = None


@dataclass(frozen=True)
class StopPlan:
  model_ns: int = 0
  speed_ceiling_mps: float | None = None
  obstacle_m: float | None = None
  forcing: bool = False
  should_stop: bool = False
  tracked_distance_m: float = 0.0
  approach_distance_m: float = 0.0
  jerk_scale: float = 1.0
  manual_hold: bool = False
  takeoff_light_observed: bool = False
  takeoff_light: bool = False
  resume_override: bool = False
  episode_ns: int = 0
  model_approach_age_s: float | None = None
  sign_approach_decel: float | None = None
  model_sign_accel: float | None = None
  queue_creep: bool = False
  straight_departure: bool = False


class EnhancedStop:
  def __init__(self):
    self.reset()

  def reset(self):
    self.last_model_ns = 0
    self.timer = 0.0
    self.forcing = False
    self.from_light = False
    self.light_clear_ns = 0
    self.override_until_ns = 0
    self.resume_until_ns = 0
    self.entry_speed = None
    self.activation_gate = False
    self.stop_seen_ns = 0
    self.standstill_since_ns = 0
    self.standstill_clear_ns = 0
    self.standstill_reason = None
    self.sign_confirmed = False
    self.sign_distance_committed = False
    self.sign_cap_checked = False
    self.sign_approach_decel = None
    self.braking_samples: tuple[tuple[int, float], ...] = ()
    self.previously_enabled = False
    self.distance = 0.0
    self.distance_cap = 0.0
    self.light_range_m: float | None = None
    self.ceiling_out = None
    self.path_stopping: bool | None = None
    self.path_stop_frames = 0
    self.path_unsure = False
    self.path_bend = False
    self.episode_ns = 0
    self.stop_requested = False
    self.preview_tracking = False
    self._clear_queue()
    self.waypoint_sign_ns = 0
    self.waypoint_distance: float | None = None
    self.waypoint_holding = False
    self.waypoint_episode_ns = 0
    self.waypoint_accel = 0.
    self.waypoint_stopping = False
    self._clear_passed_sign()
    self._clear_sign_estimate()

  def _clear_passed_sign(self):
    self.passed_sign = False
    self.passed_line: float | None = None
    self.passed_samples = 0
    self.passed_source_ns = 0
    self.passed_seen_ns = 0
    self.passed_lead_back = 0

  def _clear_sign_estimate(self):
    self.dash_distance = None
    self.vision_distance = None
    self.vision_samples = 0
    self.vision_sample_ns = 0
    self.sign_evidence_ns = 0

  def _sign_estimate(self, frame: StopFrame, now: int, travel: float) -> float | None:
    if self.sign_evidence_ns and now - self.sign_evidence_ns > SIGN_ESTIMATE_HOLD_NS:
      self._clear_sign_estimate()
    if self.dash_distance is not None:
      self.dash_distance = max(0.0, self.dash_distance - travel)
    if self.vision_distance is not None:
      self.vision_distance = max(0.0, self.vision_distance - travel)
    vision = frame.vision_distance_m
    new_vision = (type(frame.vision_source_ns) is int and
                  (frame.vision_source_ns == 0 or frame.vision_source_ns > self.vision_sample_ns))
    if vision is not None and math.isfinite(vision) and vision >= 0 and new_vision:
      if frame.vision_source_ns > 0:
        self.vision_sample_ns = frame.vision_source_ns
      self.vision_samples += 1
      self.vision_distance = vision if self.vision_distance is None else (
        self.vision_distance + (vision - self.vision_distance) / self.vision_samples)
    if self.dash_distance is None and (frame.dashboard_sign or frame.sign and self.vision_distance is None):
      self.dash_distance = SIGN_SEED_M
    if frame.sign or vision is not None:
      self.sign_evidence_ns = now
    estimates = [value for value in (self.dash_distance, self.vision_distance) if value is not None]
    return sum(estimates) / len(estimates) if estimates else None

  def _clear_queue(self):
    self.queue_line = None
    self.queue_sign_ns = 0
    self.rolling_queue_track = None
    self.rolling_queue_source_ns = 0

  def _queue_step(self, frame: StopFrame, now: int, travel: float, lead_blocked: bool):
    if frame.sign and lead_blocked:
      self.queue_sign_ns = now
    queued_lead = frame.lead_present and frame.lead_speed_mps < 1.0 and frame.lead_distance_m < QUEUE_LEAD_MAX_M
    arm = frame.standstill and self.queue_sign_ns and now - self.queue_sign_ns <= QUEUE_SIGN_RECENT_NS
    if queued_lead and (arm or self.queue_line is not None) and self.rolling_queue_track is None:
      self.queue_line = frame.lead_distance_m + QUEUE_LEAD_LENGTH_M
    elif self.queue_line is not None:
      self.queue_line -= travel
    if self.queue_line is not None and (frame.pedal_override or frame.resume_requested or self.queue_line <= 0 or
                                        frame.speed_mps > QUEUE_MAX_SPEED_MPS):
      self._clear_queue()

  def _rolling_queue_clear(self, frame, now, tune):
    if (not tune.distance_control or not frame.perception_available or frame.driving_in_curve or frame.blinker or
        frame.pedal_override or frame.resume_requested or now < self.override_until_ns or
        not 0. <= frame.speed_mps <= QUEUE_MAX_SPEED_MPS):
      return False
    distance = frame.vision_distance_m
    fresh = (frame.sign and distance is not None and math.isfinite(distance) and type(frame.vision_source_ns) is int and
             0 < now - frame.vision_source_ns <= CONTROL_STOP_MAX_AGE_NS)
    if (self.rolling_queue_track is None and self.queue_line is None and fresh and frame.radar_track_id is not None and
        0 < distance <= 15. and 0 <= distance - frame.lead_distance_m <= QUEUE_LEAD_LENGTH_M and
        0 <= frame.lead_speed_mps <= 1.25 and frame.speed_mps <= 4. and frame.horizon_m < SIGN_MODEL_AGREE_M and
        frame.acceleration_mps2 is not None and frame.acceleration_mps2 < -.25):
      self.queue_line = distance
      self.rolling_queue_track = frame.radar_track_id
      self.rolling_queue_source_ns = frame.vision_source_ns
    if self.rolling_queue_track is None:
      return False
    if (self.rolling_queue_track != frame.radar_track_id or self.queue_line is None or
        (not self.forcing and now - self.rolling_queue_source_ns > SIGN_ESTIMATE_HOLD_NS)):
      self.queue_line = self.rolling_queue_track = None
      self.rolling_queue_source_ns = 0
      return False
    if (not self.forcing and fresh and frame.vision_source_ns > self.rolling_queue_source_ns and
        0 < distance <= 15. and abs(distance - self.queue_line) <= 3.):
      self.queue_line = distance
      self.rolling_queue_source_ns = frame.vision_source_ns
    # Radar must show the same lead safely past the confirmed sign before transferring control.
    return (frame.lead_distance_m >= self.queue_line + QUEUE_CLEAR_M and frame.lead_speed_mps > frame.speed_mps and
            (self.forcing or (frame.acceleration_mps2 is not None and frame.actuator_delay_s is not None and
                             distance_target(frame.speed_mps, frame.acceleration_mps2, self.queue_line * .93,
                                             frame.actuator_delay_s + DT_MDL) >= -SIGN_LONG_PATH_MAX_DECEL)))

  def _passed_sign_step(self, frame: StopFrame, now: int, travel: float, lead_blocked: bool) -> bool:
    if frame.pedal_override or frame.resume_requested or now < self.override_until_ns:
      if self.passed_sign:
        self.queue_line = None
        self.queue_sign_ns = 0
      self._clear_passed_sign()
      return False
    if self.passed_line is not None:
      self.passed_line = max(0., self.passed_line - travel)
    distance = frame.vision_distance_m
    if ((lead_blocked or self.passed_sign) and frame.sign and distance is not None and math.isfinite(distance) and
        distance >= 0. and frame.vision_source_ns > self.passed_source_ns):
      self.passed_source_ns, self.passed_seen_ns = frame.vision_source_ns, now
      self.passed_samples += 1
      self.passed_line = distance if self.passed_line is None else (
        self.passed_line + (distance - self.passed_line) / self.passed_samples)
    if self.passed_line is None:
      return False
    if self.passed_sign:
      self.passed_lead_back = self.passed_lead_back + 1 if frame.lead_present and frame.lead_distance_m < self.passed_line else 0
      if self.passed_lead_back >= (PASSED_SIGN_LEAD_BACK_FRAMES if self.forcing else 1) and not frame.standstill:
        self.queue_line = None
        self._clear_passed_sign()
        return False
    else:
      if now - self.passed_seen_ns > PASSED_SIGN_HOLD_NS:
        self._clear_passed_sign()
        return False
      speed = max(0., frame.speed_mps)
      lead_clear = not lead_blocked or (frame.lead_present and frame.lead_distance_m >= self.passed_line + QUEUE_CLEAR_M and
                                        frame.lead_speed_mps >= SIGN_DEPARTING_LEAD_MPS)
      self.passed_sign = (lead_clear and self.queue_line is None and not self.sign_confirmed and not frame.standstill and
                          frame.perception_available and not frame.driving_in_curve and speed < SIGN_MAX_SPEED_MPS and
                          frame.horizon_m is not None and frame.horizon_m < SIGN_MODEL_AGREE_M and
                          speed ** 2 <= 2 * SIGN_LONG_PATH_MAX_DECEL * self.passed_line)
    if self.passed_sign:
      self.queue_line = self.passed_line
    return self.passed_sign

  def _sign_outranks_lead(self, frame: StopFrame, speed: float) -> bool:
    # A car that already pulled through the sign must not take the stop line away from us.
    if not frame.lead_present or speed > QUEUE_MAX_SPEED_MPS:
      return False
    if self.sign_confirmed:
      return frame.lead_speed_mps >= speed - .5
    return frame.sign and frame.lead_speed_mps >= max(speed, 0.0) + SIGN_DEPARTING_LEAD_MPS

  def _path_stops(self, frame: StopFrame, tune: StopTune) -> bool:
    if self.path_stopping is None:
      self.path_unsure = tune.unsure_path_mps is not None and frame.speed_mps >= tune.unsure_path_mps
      self.path_bend = not self.path_unsure and tune.bend_path_mps is not None and frame.speed_mps >= tune.bend_path_mps
    self.path_bend &= abs(frame.road_curvature or 0.) * frame.speed_mps ** 2 >= BEND_LATERAL_MPS2
    if (not (self.path_unsure or self.path_bend) or frame.path_end_speed_mps is None or frame.speed_mps <= 0. or
        frame.sign or frame.raw_model_stopped or frame.model_should_stop):
      self.path_stopping = True
      return True
    ratio = frame.path_end_speed_mps / frame.speed_mps
    stop_ratio = BEND_STOP_RATIO if self.path_bend else PATH_STOP_RATIO
    self.path_stop_frames = self.path_stop_frames + 1 if ratio < stop_ratio else 0
    if self.path_stopping is None:
      self.path_stopping = ratio < PATH_STOP_ONSET_RATIO
    elif self.path_stopping:
      self.path_stopping = self.path_bend or ratio < PATH_STOP_RELEASE_RATIO
    else:
      self.path_stopping = self.path_stop_frames >= PATH_STOP_CONFIRM_FRAMES
    return self.path_stopping

  @staticmethod
  def _unsure_ceiling_drop(frame: StopFrame, tune: StopTune) -> float:
    doubt = (frame.path_end_speed_mps / frame.speed_mps - PATH_STOP_RATIO) / (UNSURE_BRAKING_RATIO - PATH_STOP_RATIO)
    return tune.ceiling_drop_mps2 + (UNSURE_CEILING_DROP_MPS2 - tune.ceiling_drop_mps2) * min(1., max(0., doubt))

  def _clear_standstill(self):
    self.standstill_since_ns = 0
    self.standstill_clear_ns = 0
    self.standstill_reason = None

  def _hold_expired(self, frame: StopFrame, *, clear: bool = False) -> bool:
    # Count continuous standstill only. Expiration hands back to the planner, never requests RES.
    if not frame.standstill or frame.invalid_launch_path:
      self.standstill_since_ns = self.standstill_clear_ns = 0
      return False
    now = frame.model_ns
    self.standstill_since_ns = self.standstill_since_ns or now
    self.standstill_clear_ns = (self.standstill_clear_ns or now) if clear else 0
    # Keep the original timeout for unclassified stops if perception drops out.
    if not frame.perception_available:
      return self.standstill_reason == 'unclassified' and now - self.standstill_since_ns >= 2_000_000_000
    return now - self.standstill_since_ns >= STANDSTILL_HOLD_NS or (clear and now - self.standstill_clear_ns >= STANDSTILL_CLEAR_NS)

  @property
  def can_commit_next_frame(self) -> bool:
    return self.timer + SIGN_CONFIRM_STEP_S >= STOP_COMMIT_TIME_S

  def _waypoint_stop(self, frame: StopFrame, now: int, dt: float) -> StopPlan | None:
    speed = max(0., frame.speed_mps)
    was_holding = self.waypoint_holding
    expired = was_holding and frame.auto_resume_signs and not frame.always_hold and self._hold_expired(frame)
    if frame.pedal_override or frame.resume_requested or expired:
      if self.waypoint_sign_ns:
        self.reset()
        self.last_model_ns = now
        self.override_until_ns = now + QUEUE_SIGN_RECENT_NS
        if was_holding and frame.standstill and frame.resume_requested and not (frame.lead_present or frame.tracking_lead):
          self.resume_until_ns = now + 6_000_000_000
        return StopPlan(model_ns=now, resume_override=now < self.resume_until_ns)
      return None
    if now < self.override_until_ns:
      return None
    if frame.sign and self.standstill_reason is None:
      self.waypoint_sign_ns = now
    if not self.waypoint_sign_ns:
      return None
    if not was_holding and now - self.waypoint_sign_ns > QUEUE_SIGN_RECENT_NS:
      # Expiring an unused waypoint must not release a confirmed fallback sign hold.
      if frame.standstill and self.standstill_reason == 'sign' and self.waypoint_distance is None:
        self.waypoint_sign_ns = 0
        return None
      self.reset()
      self.last_model_ns = now
      return None
    if was_holding:
      if speed < MODEL_SIGN_FINISH_SPEED_MPS:
        return StopPlan(model_ns=now, speed_ceiling_mps=0., forcing=True, should_stop=True,
                        manual_hold=True, episode_ns=self.waypoint_episode_ns)
      self.reset()
      self.last_model_ns = now
      return StopPlan(model_ns=now)
    distance = self.waypoint_distance
    if distance is not None:
      distance = max(0., distance - speed * dt)
    projected = frame.slow_point_m if frame.perception_available and not frame.driving_in_curve else None
    if frame.lead_present or frame.tracking_lead and not self.waypoint_stopping:
      reference = distance if distance is not None else projected
      clear_margin = 0. if self.waypoint_stopping else QUEUE_CLEAR_M
      if (reference is None or frame.lead_distance_m <= reference + clear_margin or
          not self.waypoint_stopping and frame.lead_speed_mps <= max(1., speed)):
        # Following the queue must never latch the hold for this sign.
        self.waypoint_distance = None
        self.waypoint_episode_ns = 0
        self.waypoint_accel = 0.
        self.waypoint_stopping = self.waypoint_holding = False
        return StopPlan(model_ns=now)
    if (projected is not None and speed < SIGN_MAX_SPEED_MPS and not self.waypoint_stopping and
        not (frame.blinker and abs(frame.steering_angle_deg) >= 25.)):
      if distance is not None:
        correction = MODEL_SIGN_CORRECTION_MPS * dt
        # A later preview can contain the departure or a different slowing point.
        # Keep sampling the approach, but allow the target to move away only slowly.
        projected = max(distance - correction, min(distance + .2 * correction, projected))
      distance = projected
    if frame.standstill and frame.model_should_stop and not frame.lead_present:
      distance = 0.
    if distance is None:
      # Preserve the existing fallback until the model supplies a usable waypoint.
      return None
    self.waypoint_distance = distance
    self.waypoint_episode_ns = self.waypoint_episode_ns or now
    near = distance <= MODEL_SIGN_FINISH_DISTANCE_M
    if frame.standstill and not near and not self.waypoint_stopping:
      return StopPlan(model_ns=now)
    self.waypoint_stopping |= near and speed <= MODEL_SIGN_FINISH_SPEED_MPS
    self.waypoint_holding = self.waypoint_stopping and frame.standstill
    if self.waypoint_holding:
      self.standstill_since_ns = now
      return StopPlan(model_ns=now, speed_ceiling_mps=0., forcing=True, should_stop=True,
                      manual_hold=True, episode_ns=self.waypoint_episode_ns)
    # Add a gentle finishing request beside the existing model and lead limits.
    # A confirmed sign does not become a second, independently ranged MPC obstacle.
    acceleration = frame.acceleration_mps2
    delay = frame.actuator_delay_s
    if acceleration is None or delay is None:
      return StopPlan(model_ns=now)
    target = distance_target(speed, acceleration, distance + STOP_RESERVE_M, delay + DT_MDL, existing_brake=True)
    # Ease off at walking pace so the stop does not arrive with a step in braking.
    if self.waypoint_stopping:
      target = min(target, -.65)
    model_accel = frame.model_acceleration_mps2
    model_accel = min(0., model_accel) if math.isfinite(model_accel) else 0.
    if -.85 < model_accel < 0. and speed > 3. and not (frame.lead_present or frame.tracking_lead):
      # Start easing in when the model's approach braking is mild.
      closing_speed = max(0., speed - math.sqrt(.7 * distance))
      target = min(target, model_accel - .48 * min(1., speed - 3., closing_speed))
    close = max(0., 1. - distance / 5.)
    braking_floor = max(-MODEL_SIGN_APPROACH_DECEL, -1.2 - .4 * speed, model_accel - 1.35 - .65 * close)
    target = max(target, braking_floor, -speed / .6)
    previous_target = min(self.waypoint_accel, model_accel)
    self.waypoint_accel = max(target, previous_target - MODEL_SIGN_BRAKING_JERK * dt)
    return StopPlan(model_ns=now, forcing=True, should_stop=self.waypoint_stopping,
                    tracked_distance_m=distance, episode_ns=self.waypoint_episode_ns,
                    model_sign_accel=self.waypoint_accel)

  def step(self, frame: StopFrame, tune: StopTune, offset_ft: int = 0) -> StopPlan:
    now = frame.model_ns
    if (type(now) is not int or now <= 0 or now <= self.last_model_ns or
        self.last_model_ns and now - self.last_model_ns > 250_000_000):
      self.reset()
      return StopPlan()
    dt = (now - self.last_model_ns) / 1e9 if self.last_model_ns else DT_MDL
    self.last_model_ns = now
    if not frame.enabled:
      self.reset()
      return StopPlan(model_ns=now)
    speed = frame.speed_mps
    horizon = frame.horizon_m if frame.horizon_m is not None else math.nan
    curvature = frame.road_curvature if frame.road_curvature is not None else math.nan
    if (not all(math.isfinite(value) for value in (speed, frame.steering_angle_deg)) or
        frame.perception_available and not all(math.isfinite(value) for value in (horizon, curvature))):
      self.reset()
      return StopPlan()
    if frame.model_sign_waypoint:
      plan = self._waypoint_stop(frame, now, dt)
      if plan is not None:
        self.light_range_m = None
        return plan
    elif self.waypoint_sign_ns:
      self.reset()
      self.last_model_ns = now
    available = frame.perception_available
    if (tune.distance_control and self.forcing and self.from_light and not self.sign_confirmed and
        frame.dashboard_sign and frame.vision_distance_m is None and self.dash_distance is not None and
        self.dash_distance <= max(0.0, speed) * dt and 0 < now - self.sign_evidence_ns <= SIGN_ESTIMATE_HOLD_NS):
      # A repeated dashboard sign cannot relocate a committed light stop to an exhausted estimate.
      self.sign_evidence_ns = now
      frame = replace(frame, sign=False, dashboard_sign=False)
    sign_estimate = self._sign_estimate(frame, now, max(0.0, speed) * dt)
    lead = frame.tracking_lead or (frame.lead_present and 0.0 < frame.lead_distance_m < tune.lead_veto_m)
    if not self.passed_sign:
      self._queue_step(frame, now, max(0.0, speed) * dt, lead)
    if tune.stop_after_lead_passes_sign and self._passed_sign_step(frame, now, max(0.0, speed) * dt, lead):
      lead = False
    rolling_queue_clear = self._rolling_queue_clear(frame, now, tune)
    if lead and self._sign_outranks_lead(frame, speed):
      lead = False
    if lead and not rolling_queue_clear and self.standstill_reason not in ('sign', 'manual'):
      queue_sign_ns, queue_line = self.queue_sign_ns, self.queue_line
      rolling_queue_track, rolling_queue_source_ns = self.rolling_queue_track, self.rolling_queue_source_ns
      override_until_ns = self.override_until_ns
      passed = self.passed_line, self.passed_samples, self.passed_source_ns, self.passed_seen_ns
      self.reset()
      self.last_model_ns, self.previously_enabled = now, True
      self.queue_sign_ns, self.queue_line = queue_sign_ns, queue_line
      self.rolling_queue_track, self.rolling_queue_source_ns = rolling_queue_track, rolling_queue_source_ns
      self.override_until_ns = override_until_ns
      self.passed_line, self.passed_samples, self.passed_source_ns, self.passed_seen_ns = passed
      return StopPlan(model_ns=now)
    if available and (frame.light or frame.raw_model_stopped) or frame.sign or self.queue_line is not None:
      if not frame.standstill:
        self.stop_seen_ns = now
    if frame.standstill:
      self.stop_seen_ns = 0
    stop_then_turn = bool(self.stop_seen_ns and now - self.stop_seen_ns < 4_000_000_000)
    turn = speed <= 18 * 0.44704 and frame.blinker and abs(frame.steering_angle_deg) >= 25 and not stop_then_turn
    curved = available and abs(curvature) >= .003 and not stop_then_turn
    model_active = available and horizon < (108.0 if self.activation_gate and frame.light else 100.0)
    self.activation_gate = model_active and frame.light
    spatial_permitted = available and now >= self.override_until_ns and not frame.driving_in_curve and not turn
    # Keep source-bound delivered braking for the stop sign handoff.
    braking = frame.acceleration_mps2
    if (spatial_permitted and not frame.standstill and not frame.pedal_override and not frame.resume_requested and
        braking is not None and math.isfinite(braking) and braking < 0 and
        type(frame.acceleration_ns) is int and type(frame.sample_ns) is int and
        now <= frame.sample_ns <= now + 150_000_000 and
        0 < frame.acceleration_ns <= frame.sample_ns and frame.sample_ns - frame.acceleration_ns <= 150_000_000):
      self.braking_samples = tuple(sample for sample in self.braking_samples
                                   if 0 <= frame.sample_ns - sample[0] <= SIGN_BRAKING_PROOF_NS)
      if not self.braking_samples or frame.acceleration_ns > self.braking_samples[-1][0]:
        self.braking_samples = (*self.braking_samples, (frame.acceleration_ns, braking))[-6:]
      elif frame.acceleration_ns < self.braking_samples[-1][0] or braking != self.braking_samples[-1][1]:
        self.braking_samples = ()
    else:
      self.braking_samples = ()
    permitted = spatial_permitted and not lead
    model_path = frame.light and model_active and permitted and not curved
    plausible = sign_estimate is None or speed * speed <= 2 * SIGN_LONG_PATH_MAX_DECEL * max(sign_estimate, 1.0)
    current_range = frame.vision_distance_m
    sign_path = (frame.sign and permitted and speed < SIGN_MAX_SPEED_MPS and
                 (horizon < SIGN_MODEL_AGREE_M or self.forcing and plausible))
    line_blocked = (self.queue_line is not None and frame.lead_present and
                    frame.lead_distance_m < self.queue_line + QUEUE_CLEAR_M)
    queue_path = rolling_queue_clear or (self.rolling_queue_track is None and self.queue_line is not None and
                  not line_blocked and not frame.standstill and available and
                  now >= self.override_until_ns and not frame.driving_in_curve and not turn)
    if sign_path or queue_path:
      self.sign_confirmed = True
    active = model_path or sign_path or queue_path
    if model_path:
      self.from_light = True
      self.light_clear_ns = 0
    elif not self.forcing:
      self.from_light = False
      self.light_clear_ns = 0
    stop_scene = available and (active or frame.raw_model_stopped)
    go_scene = available and horizon >= 50.0 and not frame.raw_model_stopped and not frame.model_should_stop
    held_before = self.previously_enabled and self.standstill_reason is not None
    engaged_stopped = not self.previously_enabled and frame.standstill
    if frame.standstill and self.sign_confirmed and self.standstill_reason != 'sign':
      self.standstill_since_ns = now
      self.standstill_reason = 'sign'
      self.distance = 0
    elif frame.standstill and (self.forcing or engaged_stopped and stop_scene) and self.standstill_reason is None:
      self.standstill_since_ns = now
      self.standstill_reason = 'manual' if frame.always_hold else 'unclassified'
      self.distance = 0
    auto_sign = self.standstill_reason == 'sign' and frame.auto_resume_signs
    hold_expired = not frame.always_hold and (auto_sign or self.standstill_reason == 'unclassified') and self._hold_expired(
      frame, clear=not auto_sign and available and not stop_scene)
    if hold_expired and auto_sign:
      self._clear_queue()
      self._clear_passed_sign()
    if held_before and frame.standstill and frame.resume_requested:
      self.resume_until_ns = now + 6_000_000_000
    if abs(speed) >= 2.0 or frame.lead_present or frame.tracking_lead:
      self.resume_until_ns = 0
    driver_release = frame.pedal_override or frame.resume_requested
    if self.standstill_reason is not None and (driver_release or hold_expired):
      self.override_until_ns = now + 10_000_000_000
      self._clear_standstill()
    held = self.standstill_reason is not None
    if not available and not self.forcing:
      self.timer = 0
    elif active and not frame.standstill:
      self.timer = min(2.0, self.timer + (SIGN_CONFIRM_STEP_S if frame.sign or queue_path else DT_MDL))
    elif turn and not self.forcing and not frame.standstill:
      self.timer = 0
    elif held:
      self.timer = max(self.timer, STOP_COMMIT_TIME_S)
    elif self.forcing and frame.standstill and not frame.sign and not frame.light and not frame.raw_model_stopped:
      self.timer = 0
    else:
      self.timer = max(0, self.timer - DT_MDL * .25)
    force = self.timer >= STOP_COMMIT_TIME_S or self.forcing and not frame.standstill or held
    light_cleared = (not held and self.forcing and self.from_light and not frame.standstill and not self.sign_confirmed and
                     available and not frame.light and not frame.sign and go_scene)
    low_speed_hold = (light_cleared and tune.low_speed_hold_mps is not None and self.entry_speed is not None and
                      speed <= tune.low_speed_hold_mps and speed < self.entry_speed - .25)
    if light_cleared and not low_speed_hold:
      if not self.light_clear_ns:
        self.light_clear_ns = now
      elif now - self.light_clear_ns >= 500_000_000:
        self.forcing = self.from_light = force = False
        self.timer = 0
        self.light_clear_ns = 0
    else:
      self.light_clear_ns = 0
    if self.forcing and frame.standstill and not force:
      self.override_until_ns = now + 10_000_000_000
    if driver_release and force:
      self.override_until_ns = now + 10_000_000_000
    overridden = now < self.override_until_ns
    offset = max(-20, min(20, offset_ft)) * .3048
    approach = 0.0
    ceiling = None
    path_stopping = True
    ceiling_drop = tune.ceiling_drop_mps2
    native_stop = False
    cap_limited = False
    was_model_approach = self.forcing and self.from_light
    if force and not overridden:
      if self.entry_speed is None and not frame.standstill:
        self.entry_speed = speed
        self.preview_tracking = tune.distance_control and frame.moving_preview
      self.forcing |= not frame.standstill or held
      if held:
        self.distance = 0
        ceiling = 0.0
        native_stop = True
      else:
        self.distance -= speed * dt
        if not tune.distance_control:
          self.distance = max(0.0,self.distance)
        if (not tune.distance_control and available and not frame.sign and self.distance > max(tune.handoff_m, 40) and not frame.model_should_stop and
            horizon > self.distance + 3 and (tune.reanchor_speed_tolerance is None or self.entry_speed is None or
                                            speed >= self.entry_speed - tune.reanchor_speed_tolerance)):
          self.distance = horizon
        elif available:
          floor = 0. if frame.model_should_stop else tune.horizon_floor_m
          self.distance = min(self.distance, max(horizon, floor))
        self.distance_cap = max(0.0, self.distance_cap - speed * dt)
        margin = 15 * min(self.distance_cap / 60, 1)
        cap = self.distance_cap + margin
        cap_limited = margin < 15 and self.distance > cap
        self.distance = min(self.distance, cap)
        if available and (not frame.moving_preview or frame.model_should_stop or self.sign_confirmed):
          self.preview_tracking = False
        if (self.preview_tracking and available and frame.moving_preview and not self.stop_requested and
            not self.sign_confirmed and not frame.model_should_stop):
          # A moving model preview is not a fixed world endpoint to count down.
          self.distance = self.distance_cap = horizon
        terminal_distance = self.distance
        if sign_estimate is not None and (self.sign_confirmed or frame.sign and available and horizon < SIGN_MODEL_AGREE_M):
          if tune.sign_cap_shortfall_m is not None and frame.vision_distance_m is not None and not self.sign_cap_checked:
            self.sign_cap_checked = True
            if (self.dash_distance is None and self.queue_line is None and available and
                horizon >= sign_estimate >= cap + tune.sign_cap_shortfall_m and
                not (self.stop_requested or frame.model_should_stop)):
              self.distance_cap = cap = sign_estimate
          if (tune.sign_clear_path_m is not None and tune.sign_cap_shortfall_m is not None and
              frame.vision_distance_m is not None and self.dash_distance is None and self.queue_line is None and available and
              self.distance_cap + tune.sign_cap_shortfall_m <= sign_estimate <= SIGN_CLEAR_RANGE_M and
              horizon >= max(sign_estimate, frame.vision_distance_m) + tune.sign_clear_path_m and not frame.model_should_stop and
              (not self.stop_requested or speed >= SIGN_CLEAR_MIN_SPEED_MPS)):
            self.distance_cap = cap = sign_estimate
            self.stop_requested = False
          sign_distance = min(sign_estimate, cap)
          if (tune.model_dashboard_sign_distance and frame.dashboard_sign and self.vision_distance is None and
              self.queue_line is None and (sign_path or model_path) and
              not (self.sign_distance_committed or self.stop_requested or frame.model_should_stop)):
            # The dashboard flag carries no range. Preserve the qualified model approach at sign handoff.
            self.dash_distance = sign_distance = max(sign_distance, min(terminal_distance, SIGN_MODEL_AGREE_M))
          vision_handoff = (tune.distance_control and was_model_approach and not self.sign_distance_committed and
                            self.vision_distance is not None and self.dash_distance is None and self.queue_line is None and
                            offset_ft == 0 and tune.distance_bias_m == 0. and
                            sign_distance >= 0. and frame.actuator_delay_s is not None and frame.acceleration_mps2 is not None)
          # A sign can confirm the hold without replacing a moving model approach with an abrupt braking target.
          if (not vision_handoff or distance_target(speed, frame.acceleration_mps2, sign_distance * .93,
                                                    frame.actuator_delay_s + DT_MDL) >= -SIGN_LONG_PATH_MAX_DECEL):
            self.distance = sign_distance
            self.sign_distance_committed = True
          elif (vision_handoff and permitted and not frame.lead_present and frame.sign and self.sign_confirmed and self.vision_samples >= 2 and
                0. < speed <= 5. and frame.acceleration_mps2 < 0. and self.braking_samples and
                frame.vision_source_ns == self.vision_sample_ns and now - frame.vision_source_ns <= CONTROL_STOP_MAX_AGE_NS and
                current_range is not None and sign_distance < current_range <= cap and
                distance_target(speed, frame.acceleration_mps2, current_range * .93,
                                frame.actuator_delay_s + DT_MDL, existing_brake=True) >=
                max(-SIGN_LONG_PATH_MAX_DECEL, frame.acceleration_mps2)):
            # Reanchor the lagging average only when measured braking already makes the fresh range reachable.
            self.distance = self.vision_distance = current_range
            self.sign_distance_committed = True
            self.sign_approach_decel = frame.acceleration_mps2
        if self.queue_line is not None and self.sign_confirmed:
          self.distance = self.queue_line
        if tune.distance_control and self.stop_requested:
          self.distance = min(self.distance, terminal_distance)
        effective = self.distance + offset + tune.distance_bias_m
        decel = SIGN_APPROACH_DECEL if frame.sign else MODEL_APPROACH_DECEL
        ceiling = approach_ceiling(tune, effective, decel, not self.sign_distance_committed and self.queue_line is None,
                                   self.entry_speed)
        native_stop = ceiling <= .5
        if tune.distance_control:
          ceiling = math.sqrt(2 * decel * max(0, effective - STOP_RESERVE_M))
    else:
      self.forcing = False
      self.entry_speed = None
      self.preview_tracking = False
      self.sign_confirmed = False
      self.sign_distance_committed = False
      self.sign_cap_checked = False
      self.sign_approach_decel = None
      self._clear_standstill()
      self.distance = self.distance_cap = horizon if available else 0.0
      if frame.light and permitted and not curved and not overridden:
        approach = horizon
        effective = approach + offset + tune.distance_bias_m
        path_stopping = self._path_stops(frame, tune)
        if effective > tune.handoff_m and (path_stopping or not self.path_bend):
          ceiling = approach_ceiling(tune, effective, MODEL_APPROACH_DECEL, True)
          if not path_stopping:
            ceiling_drop = self._unsure_ceiling_drop(frame, tune)
      else:
        self.path_stopping = None
        self.path_stop_frames = 0
    if ceiling_drop is not None and ceiling is not None and not native_stop:
      previous = self.ceiling_out if self.ceiling_out is not None else max(speed, ceiling)
      safety = math.sqrt(2 * CEILING_SAFETY_DECEL * max(0., effective - tune.handoff_m)) if path_stopping else math.inf
      ceiling = max(ceiling, min(previous - ceiling_drop * dt, safety))
    self.ceiling_out = ceiling
    self.previously_enabled = frame.enabled
    self.stop_requested = bool(self.forcing and (self.stop_requested or native_stop))
    if self.forcing and not self.episode_ns:
      self.episode_ns = now
    elif not self.forcing:
      self.episode_ns = 0
    stop_length = self.distance if self.forcing else approach
    has_obstacle = path_stopping and stop_length > 0 and stop_length + max(0.0, offset) > tune.handoff_m
    # The shrinking reanchor allowance can move the MPC obstacle toward us faster
    # than we travel. Keep the last accepted light range by odometry only while
    # the live model still supports it. Leave the original handoff and hold intact.
    if (has_obstacle and self.forcing and self.from_light and frame.follow_model_stop and available and frame.moving_preview and
        not (frame.model_should_stop or self.stop_requested or frame.standstill or held or frame.lead_present or
             frame.tracking_lead or frame.secondary_lead or frame.sign or self.sign_confirmed or self.waypoint_sign_ns) and
        sign_estimate is None and self.queue_line is None and
        not tune.distance_control and not tune.distance_handoff and tune.approach_profile is None and
        tune.distance_bias_m == 0.):
      if cap_limited and self.light_range_m is not None:
        stop_length = max(stop_length, min(horizon, self.light_range_m - max(speed, 0.) * dt))
      self.light_range_m = stop_length
    else:
      self.light_range_m = None
    # The MPC obstacle includes its standing-distance term; adding it at the
    # native boundary avoids moving the actual stop line by that buffer.
    obstacle = stop_length * .93 + offset + tune.distance_bias_m if has_obstacle else None
    if tune.distance_control and self.forcing:
      obstacle = max(0.0,min(self.distance * .93 + offset + tune.distance_bias_m,
                             (self.distance + offset + tune.distance_bias_m) * .93))
    should_stop = self.stop_requested if tune.distance_control else bool(self.forcing and ceiling is not None and ceiling <= .5)
    if (should_stop and frame.follow_model_stop and self.from_light and not held and not frame.standstill and
        not frame.sign and not self.sign_confirmed and self.queue_line is None):
      # A distance handoff must not replace the model's final approach with an early stop.
      self.stop_requested = should_stop = False
      self.ceiling_out = ceiling = obstacle = None
    if tune.distance_handoff and should_stop and not frame.standstill:
      obstacle = max(0.0, self.distance * .93 + offset + tune.distance_bias_m)
    model_approach = (tune.distance_control and self.forcing and model_path and not should_stop and
                      not frame.model_should_stop and not frame.sign and not self.sign_confirmed and
                      not frame.lead_present and self.queue_line is None and offset == 0. and tune.distance_bias_m == 0.)
    return StopPlan(now, ceiling, obstacle, self.forcing, should_stop,
                    max(0.0,self.distance) if self.forcing else 0.0, approach,
                    tune.jerk_scale if self.forcing or approach > 0 else 1.0, bool(held and self.forcing and not overridden),
                    resume_override=now < self.resume_until_ns, episode_ns=self.episode_ns,
                    model_approach_age_s=(now - self.episode_ns) / 1e9 if model_approach else None,
                    sign_approach_decel=self.sign_approach_decel)

