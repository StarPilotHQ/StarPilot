"""Enhanced Stop's model approach, commitment, distance and driver-release policy."""

from dataclasses import dataclass, replace
import math

from opendbc.car.ford.values import CAR as FORD_CAR
FORD_ANGLE_CARS = frozenset(c for c in FORD_CAR if c != FORD_CAR.FORD_TRANSIT_MK5) | frozenset({'LINCOLN_AVIATOR_MK2', 'LINCOLN_NAVIGATOR_MK4'})
from openpilot.common.realtime import DT_MDL
from openpilot.starpilot.speed_limits.vision.stop_observation import CONTROL_STOP_MAX_AGE_NS
from openpilot.starpilot.longitudinal.enhanced_stop_braking import STOP_RESERVE_M, distance_target

STANDSTILL_HOLD_NS = 2_000_000_000
STANDSTILL_CLEAR_NS = 750_000_000
STOP_COMMIT_TIME_S = .5
SIGN_CONFIRM_STEP_S = 2 * DT_MDL
SIGN_MAX_SPEED_MPS = 17.88
SIGN_MODEL_AGREE_M = 50.0
SIGN_SEED_M = 27.0
SIGN_ESTIMATE_HOLD_NS = 2_000_000_000
SIGN_BRAKING_PROOF_NS = 250_000_000
# Over a long model path a sign is only believed if stopping at its estimate would be a normal stop.
SIGN_LONG_PATH_MAX_DECEL = 2.5
SIGN_APPROACH_DECEL = 1.75
MODEL_APPROACH_DECEL = 1.65
# Safety-envelope deceleration for smooth_handoff vehicles on ExperimentalMode red-light approaches
# (follow_model_stop=True): lets E2E own smooth stop-bar braking without early src=cruise overrides
# that pull stops 10-12 ft short, while still stopping safely before the line if E2E fails to brake.
MODEL_E2E_ENVELOPE_DECEL = 2.25
# Stopped behind a car at a sign: the line is assumed one car length past that car's rear.
QUEUE_LEAD_MAX_M = 8.0
QUEUE_LEAD_LENGTH_M = 4.5
# A car still inside this margin past the line may just be moving up the queue, not through the intersection.
QUEUE_CLEAR_M = 5.0
QUEUE_SIGN_RECENT_NS = 10_000_000_000
QUEUE_MAX_SPEED_MPS = 6.0
# Default stop-line margin for smooth_handoff vehicles:
# modelV2's stop horizon is already trained on human camera-view stops behind the stop line, and
# obstacle = distance * 0.93 + STOP_RESERVE_M (0.50 m) already provides ~0.8-1.0 m of stop-bar
# margin at handoff. Adding only a light 0.15 m camera-to-bumper backoff keeps the front bumper
# cleanly behind the stop bar without triple-stacking margins and stopping 10 ft early.
SMOOTH_HANDOFF_BUMPER_BACKOFF_M = 0.15
SMOOTH_HANDOFF_RESERVE_M = STOP_RESERVE_M + SMOOTH_HANDOFF_BUMPER_BACKOFF_M
SIGN_DEPARTING_LEAD_MPS = 1.0
MODEL_SIGN_FINISH_DISTANCE_M = 2.0
MODEL_SIGN_FINISH_SPEED_MPS = 2.0
MODEL_SIGN_APPROACH_DECEL = 2.6
MODEL_SIGN_CORRECTION_MPS = 8.0
MODEL_SIGN_BRAKING_JERK = 1.8
# Median speed (m/s) by distance to the stop (m) over 14 of the Lightning driver's manual sign and light stops
LIGHTNING_APPROACH = ((6., 10., 20., 30., 50., 75., 100., 150.), (4.0, 5.5, 8.1, 9.9, 12.3, 14.0, 15.2, 19.0))
PROFILE_TAIL_DECEL = .76
# The model's stop reads 7-21 m long at signs and 0-10 m long at lights on the Lightning
LIGHTNING_HORIZON_BIAS_M = 8.
HORIZON_BIAS_FADE_M = (20., 50.)
CEILING_SAFETY_DECEL = 2.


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
  smooth_handoff: bool = False
  stop_reserve_m: float = STOP_RESERVE_M
  model_dashboard_sign_distance: bool = False
  approach_profile: tuple[tuple[float, ...], tuple[float, ...]] | None = None
  horizon_bias_m: float = 0.0
  ceiling_drop_mps2: float | None = None


def _interp(x: float, xs: tuple[float, ...], ys: tuple[float, ...]) -> float:
  if x <= xs[0]:
    return ys[0]
  for x0, x1, y0, y1 in zip(xs, xs[1:], ys, ys[1:], strict=False):
    if x <= x1:
      return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
  return ys[-1]


def approach_ceiling(tune: StopTune, effective: float, decel: float, model: bool) -> float:
  if model and tune.horizon_bias_m:
    near, far = HORIZON_BIAS_FADE_M
    effective -= tune.horizon_bias_m * min(1., max(0., (effective - near) / (far - near)))
  if tune.approach_profile is None:
    return math.sqrt(2 * decel * max(0, effective - tune.handoff_m))
  if effective <= tune.handoff_m:
    return 0.
  distances, speeds = tune.approach_profile
  if effective >= distances[-1]:
    return math.sqrt(speeds[-1] ** 2 + 2 * PROFILE_TAIL_DECEL * (effective - distances[-1]))
  return _interp(effective, distances, speeds)


def vehicle_tune(fingerprint: str) -> StopTune:
  if fingerprint == 'FORD_F_150_LIGHTNING_MK1':
    return StopTune(approach_profile=LIGHTNING_APPROACH, horizon_bias_m=LIGHTNING_HORIZON_BIAS_M, ceiling_drop_mps2=1.2)
  if fingerprint in ('HYUNDAI_IONIQ_6', 'HYUNDAI_IONIQ_5_PE'):
    return StopTune(distance_control=True)
  if fingerprint in FORD_ANGLE_CARS:
    # Use smooth_handoff across all 15 angle-steering Ford/Lincoln models: preview tracking +
    # camera-to-bumper stop reserve place the front bumper cleanly at the stop bar (never inside
    # the crosswalk or 6 m early) while distance_target finishes the last 4.5 m smoothly.
    return StopTune(handoff_m=4.5, distance_handoff=True, smooth_handoff=True,
                    stop_reserve_m=SMOOTH_HANDOFF_RESERVE_M)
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
    self.sign_approach_decel = None
    self.braking_samples: tuple[tuple[int, float], ...] = ()
    self.previously_enabled = False
    self.distance = 0.0
    self.distance_cap = 0.0
    self.light_range_m: float | None = None
    self.ceiling_out = None
    self.episode_ns = 0
    self.stop_requested = False
    self.preview_tracking = False
    self.lead_yield_s = 0.0
    self.queue_sign_ns = 0
    self.queue_line = None
    self.rolling_queue_track = None
    self.rolling_queue_source_ns = 0
    self.waypoint_sign_ns = 0
    self.waypoint_distance: float | None = None
    self.waypoint_holding = False
    self.waypoint_episode_ns = 0
    self.waypoint_accel = 0.
    self.waypoint_stopping = False
    self._clear_sign_estimate()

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
      self.queue_line = None

      self.queue_sign_ns = 0
      self.rolling_queue_track = None
      self.rolling_queue_source_ns = 0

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

  def _sign_outranks_lead(self, frame: StopFrame, speed: float) -> bool:
    # A car that already pulled through the sign must not take the stop line away from us.
    if not frame.lead_present or speed > QUEUE_MAX_SPEED_MPS:
      return False
    if self.sign_confirmed:
      return frame.lead_speed_mps >= speed - .5
    return frame.sign and frame.lead_speed_mps >= max(speed, 0.0) + SIGN_DEPARTING_LEAD_MPS

  def _clear_standstill(self):
    self.standstill_since_ns = 0
    self.standstill_clear_ns = 0
    self.standstill_reason = None

  @property
  def can_commit_next_frame(self) -> bool:
    return self.timer + SIGN_CONFIRM_STEP_S >= STOP_COMMIT_TIME_S

  def _waypoint_stop(self, frame: StopFrame, now: int, dt: float) -> StopPlan | None:
    speed = max(0., frame.speed_mps)
    was_holding = self.waypoint_holding
    if frame.pedal_override or frame.resume_requested:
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
    self._queue_step(frame, now, max(0.0, speed) * dt, lead)
    rolling_queue_clear = self._rolling_queue_clear(frame, now, tune)
    if lead and self._sign_outranks_lead(frame, speed):
      lead = False
    # Give lead following priority before committing or when arriving at standstill behind a lead
    # on a non-sign light; once actively braking for a committed red light or confirmed stop sign,
    # never let a fast red-light runner, far-side lead, or 1-tick blip wipe the stop (moving light
    # stops yield cleanly via the 0.5 s stopped/crawling in-lane queue guard below).
    close_standstill_lead = (
      frame.standstill and not self.sign_confirmed and
      frame.lead_present and 0.0 < frame.lead_distance_m < QUEUE_LEAD_MAX_M
    )
    closing_sign_lead = (
      self.sign_confirmed and frame.lead_present and
      0.0 < frame.lead_distance_m < QUEUE_LEAD_MAX_M and
      frame.lead_speed_mps < max(speed, SIGN_DEPARTING_LEAD_MPS)
    )
    early_lead_reset = (
      lead and not rolling_queue_clear and self.standstill_reason not in ('sign', 'manual') and
      (not self.forcing or close_standstill_lead or closing_sign_lead)
    )
    if early_lead_reset:
      queue_sign_ns, queue_line = self.queue_sign_ns, self.queue_line
      rolling_queue_track, rolling_queue_source_ns = self.rolling_queue_track, self.rolling_queue_source_ns
      override_until_ns = self.override_until_ns
      self.reset()
      self.last_model_ns, self.previously_enabled = now, True
      self.queue_sign_ns, self.queue_line = queue_sign_ns, queue_line
      self.rolling_queue_track, self.rolling_queue_source_ns = rolling_queue_track, rolling_queue_source_ns
      self.override_until_ns = override_until_ns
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
    close_lead_stop = (not frame.always_hold and not self.sign_confirmed and
                       frame.lead_present and frame.lead_distance_m < QUEUE_LEAD_MAX_M)
    if frame.standstill and self.sign_confirmed and self.standstill_reason != 'sign':
      self.standstill_since_ns = now
      self.standstill_reason = 'sign'
      self.distance = 0
    elif frame.standstill and (self.forcing or engaged_stopped and stop_scene) and self.standstill_reason is None and not close_lead_stop:
      self.standstill_since_ns = now
      self.standstill_reason = 'manual' if frame.always_hold else 'unclassified'
      self.distance = 0
    if self.standstill_reason is not None:
      if not available or stop_scene:
        self.standstill_clear_ns = 0
      elif not self.standstill_clear_ns:
        self.standstill_clear_ns = now
    lead_departing = (frame.lead_present and frame.lead_distance_m >= 3.75 and
                      frame.lead_speed_mps >= 0.45 and not frame.model_should_stop)
    hold_expired = self.standstill_reason not in (None, 'sign', 'manual') and (
      # A malformed launch forecast cannot clear a stationary hold on timeout.
      not frame.invalid_launch_path and now - self.standstill_since_ns >= STANDSTILL_HOLD_NS or
      self.standstill_clear_ns > 0 and now - self.standstill_clear_ns >= STANDSTILL_CLEAR_NS or
      lead_departing)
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
    elif self.forcing and frame.standstill and (close_lead_stop or (not frame.sign and not frame.light and not frame.raw_model_stopped)):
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
    # Yield a light-only ForceStop to MPC lead0 ONLY if a stopped/crawling in-lane queue
    # near our stop bar persists >= 0.5 s (never yields to moving red-light runners or far-side queues).
    lead_yield_ok = (not held and self.forcing and self.from_light and not self.sign_confirmed and
                     not frame.standstill and not frame.sign and lead and
                     frame.lead_speed_mps <= 2.5 and
                     frame.lead_distance_m <= self.distance + 8.0)
    if lead_yield_ok:
      self.lead_yield_s += dt
      if self.lead_yield_s >= 0.5:
        self.forcing = self.from_light = force = False
        self.timer = 0
        self.light_clear_ns = 0
        self.lead_yield_s = 0.0
    else:
      self.lead_yield_s = 0.0
    if self.forcing and frame.standstill and not force:
      self.override_until_ns = now + 10_000_000_000
    if driver_release and force:
      self.override_until_ns = now + 10_000_000_000
    overridden = now < self.override_until_ns
    offset = max(-20, min(20, offset_ft)) * .3048
    approach = 0.0
    ceiling = None
    native_stop = False
    preview_mode = tune.distance_control or tune.smooth_handoff
    bumper_backoff = (max(0.0, tune.stop_reserve_m - STOP_RESERVE_M)
                      if (tune.smooth_handoff and self.queue_line is None) else 0.0)
    approach_reserve = (STOP_RESERVE_M + bumper_backoff) if preview_mode else tune.handoff_m
    cap_limited = False
    was_model_approach = self.forcing and self.from_light
    if force and not overridden:
      if self.entry_speed is None and not frame.standstill:
        self.entry_speed = speed
        # Sealed distance_control profiles (Ioniq 6 / Ioniq 5 PE) keep full moving_preview tracking.
        # smooth_handoff profiles track moving_preview ONLY on far red lights (horizon > 45 m, not sign_confirmed)
        # so premature 90 m previews refine cleanly to the true stop bar, while close stops (<= 45 m) and
        # stop signs keep fixed-world odometry countdown so hesitating E2E horizons never push a stop back out.
        self.preview_tracking = (
          (tune.distance_control or
           (tune.smooth_handoff and self.from_light and not self.sign_confirmed and available and horizon > 45.0))
          and frame.moving_preview
        )
      self.forcing |= not frame.standstill or held
      if held:
        self.distance = 0
        ceiling = 0.0
        native_stop = True
      else:
        self.distance -= speed * dt
        if not tune.distance_control:
          # Allow distance to count down far enough that effective = distance + offset + distance_bias_m
          # always reaches 0.0 (fixes positive ForceStopDistanceOffset / Camry distance_bias_m blow-through).
          self.distance = max(-max(0.0, offset + tune.distance_bias_m), self.distance)
        if (not tune.distance_control and available and not frame.sign and self.distance > max(tune.handoff_m, 40) and not frame.model_should_stop and
            horizon > self.distance + 3 and (tune.reanchor_speed_tolerance is None or self.entry_speed is None or
                                            speed >= self.entry_speed - tune.reanchor_speed_tolerance)):
          self.distance = horizon
        elif available:
          if (tune.smooth_handoff and self.from_light and not self.sign_confirmed and
              not frame.sign and not self.stop_requested and not frame.model_should_stop):
            if horizon < self.distance:
              # Smooth downward depth jitter on red-light approaches instead of latching 1-frame -3 m dips forever.
              self.distance += 0.25 * (horizon - self.distance)
            elif (frame.raw_model_stopped and horizon <= 45.0 and
                  horizon <= self.distance_cap and (horizon - self.distance) <= 5.0):
              # Unbiased bounded recovery when a transient downward horizon dip resolves back toward the
              # true stop bar, strictly capped by odometry `distance_cap` so a hesitating model can never
              # push the stop line outward.
              self.distance += 0.35 * (horizon - self.distance)
          else:
            self.distance = min(self.distance, horizon)
        self.distance_cap = max(0.0, self.distance_cap - speed * dt)
        margin = 15 * min(self.distance_cap / 60, 1)
        cap = self.distance_cap + margin
        cap_limited = margin < 15 and self.distance > cap
        self.distance = min(self.distance, cap)
        if available and (not frame.moving_preview or frame.model_should_stop or self.sign_confirmed or
                          (tune.smooth_handoff and horizon <= 22.0)):
          self.preview_tracking = False
        if (self.preview_tracking and available and frame.moving_preview and not self.stop_requested and
            not self.sign_confirmed and not frame.model_should_stop):
          # A moving model preview is not a fixed world endpoint to count down.
          self.distance = self.distance_cap = horizon
        terminal_distance = self.distance
        if sign_estimate is not None and (self.sign_confirmed or frame.sign and available and horizon < SIGN_MODEL_AGREE_M):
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
            if tune.smooth_handoff and self.sign_distance_committed and not self.stop_requested and self.distance > 0.:
              # Smooth subsequent pinhole vision range updates into odometry countdown (prevents stop-sign brake sawtooth).
              self.distance += 0.25 * (sign_distance - self.distance)
            else:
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
        if preview_mode and self.stop_requested:
          self.distance = min(self.distance, terminal_distance)
        effective = self.distance + offset + tune.distance_bias_m
        e2e_light_envelope = (tune.smooth_handoff and frame.follow_model_stop and self.from_light and
                              not frame.sign and not self.sign_confirmed and self.queue_line is None)
        decel = (SIGN_APPROACH_DECEL if frame.sign else
                 (MODEL_E2E_ENVELOPE_DECEL if e2e_light_envelope else MODEL_APPROACH_DECEL))
        ceiling = approach_ceiling(tune, effective, decel, not self.sign_distance_committed and self.queue_line is None)
        native_stop = ceiling <= .5
        if preview_mode:
          ceiling = math.sqrt(2 * decel * max(0, effective - approach_reserve))
    else:
      self.forcing = False
      self.entry_speed = None
      self.preview_tracking = False
      self.lead_yield_s = 0.0
      self.sign_confirmed = False
      self.sign_distance_committed = False
      self.sign_approach_decel = None
      self._clear_standstill()
      self.distance = self.distance_cap = horizon if available else 0.0
      if frame.light and permitted and not curved and not overridden:
        approach = horizon
        effective = approach + offset + tune.distance_bias_m
        idle_decel = (MODEL_E2E_ENVELOPE_DECEL
                      if (tune.smooth_handoff and frame.follow_model_stop and not frame.sign and self.queue_line is None)
                      else MODEL_APPROACH_DECEL)
        if preview_mode:
          if effective > approach_reserve:
            ceiling = math.sqrt(2 * idle_decel * (effective - approach_reserve))
        elif effective > tune.handoff_m:
          ceiling = approach_ceiling(tune, effective, idle_decel, True)
    if tune.ceiling_drop_mps2 is not None and ceiling is not None and not native_stop:
      previous = self.ceiling_out if self.ceiling_out is not None else max(speed, ceiling)
      safety = math.sqrt(2 * CEILING_SAFETY_DECEL * max(0., effective - tune.handoff_m))
      ceiling = max(ceiling, min(previous - tune.ceiling_drop_mps2 * dt, safety))
    self.ceiling_out = ceiling
    self.previously_enabled = frame.enabled
    self.stop_requested = bool(self.forcing and (self.stop_requested or native_stop))
    if self.forcing and not self.episode_ns:
      self.episode_ns = now
    elif not self.forcing:
      self.episode_ns = 0
    stop_length = self.distance if self.forcing else approach
    has_obstacle = stop_length > 0 and stop_length + max(0.0, offset) > tune.handoff_m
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
    obstacle = (max(0.0, stop_length * .93 - bumper_backoff + offset + tune.distance_bias_m)
                if has_obstacle else None)
    if tune.distance_control and self.forcing:
      obstacle = max(0.0,min(self.distance * .93 + offset + tune.distance_bias_m,
                             (self.distance + offset + tune.distance_bias_m) * .93))
    should_stop = self.stop_requested if preview_mode else bool(self.forcing and ceiling is not None and ceiling <= .5)
    if (should_stop and frame.follow_model_stop and self.from_light and not held and not frame.standstill and
        not frame.sign and not self.sign_confirmed and self.queue_line is None):
      # A distance handoff must not replace the model's final approach with an early stop.
      self.stop_requested = should_stop = False
      self.ceiling_out = ceiling = obstacle = None
    if tune.distance_handoff and should_stop and not frame.standstill:
      obstacle = max(0.0, self.distance * .93 - bumper_backoff + offset + tune.distance_bias_m)
    model_approach = (tune.distance_control and self.forcing and model_path and not should_stop and
                      not frame.model_should_stop and not frame.sign and not self.sign_confirmed and
                      not frame.lead_present and self.queue_line is None and offset == 0. and tune.distance_bias_m == 0.)
    return StopPlan(now, ceiling, obstacle, self.forcing, should_stop,
                    max(0.0,self.distance) if self.forcing else 0.0, approach,
                    tune.jerk_scale if self.forcing or approach > 0 else 1.0, bool(held and self.forcing and not overridden),
                    resume_override=now < self.resume_until_ns, episode_ns=self.episode_ns,
                    model_approach_age_s=(now - self.episode_ns) / 1e9 if model_approach else None,
                    sign_approach_decel=self.sign_approach_decel)

