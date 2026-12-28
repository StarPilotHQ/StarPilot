"""Factory-matched 1-2-3 following distances & universal mild lead-slowdown coasting.

Two daily-driver longitudinal upgrades shared across all openpilot-longitudinal vehicles:
1. All three Driving Personalities map directly to factory ACC distance bars (1-2-3):
   - Aggressive (Bar 1, closest): 0.80->0.85 s + 1.8 m low-speed trim (radar); 0.90->0.95 s + 1.2 m (vision-only)
   - Standard   (Bar 2, medium):  1.10->1.15 s + 1.0 m low-speed trim (radar); 1.20->1.25 s + 0.6 m (vision-only)
   - Relaxed    (Bar 3, furthest): 1.40->1.45 s + 0.0 m trim (radar); 1.50->1.55 s + 0.0 m (vision-only)
   FCW and physical crash trajectories remain completely untouched.
2. Mild lead-slowdown coasting decouples Aggressive braking jerk from acceleration jerk and
   feathers mild unhurried lead braking into natural coast/regen instead of stabbing brakes,
   with instant fail-closed bypass on any short TTC, tight headway, hard lead braking, or stop.
"""

from __future__ import annotations

from collections import deque
import math

import numpy as np

from openpilot.cereal import log

LongitudinalPlanSource = log.LongitudinalPlan.LongitudinalPlanSource
LEAD_SOURCES = (LongitudinalPlanSource.lead0, LongitudinalPlanSource.lead1)

# Factory 1-2-3 ACC matched headways (speed-shaped 22 -> 56 mph).
# Vision-only (radarUnavailable) cars receive +0.10 s extra safety margin across all 3 bars.
FOLLOW_SPEED_BP = (10.0, 25.0)
AGGRESSIVE_FOLLOW_SPEED_BP = FOLLOW_SPEED_BP

AGGRESSIVE_T_FOLLOW_LOW_RADAR = 0.80
AGGRESSIVE_T_FOLLOW_HIGH_RADAR = 0.85
AGGRESSIVE_T_FOLLOW_LOW_VISION = 0.90
AGGRESSIVE_T_FOLLOW_HIGH_VISION = 0.95

STANDARD_T_FOLLOW_LOW_RADAR = 1.10
STANDARD_T_FOLLOW_HIGH_RADAR = 1.15
STANDARD_T_FOLLOW_LOW_VISION = 1.20
STANDARD_T_FOLLOW_HIGH_VISION = 1.25

RELAXED_T_FOLLOW_LOW_RADAR = 1.40
RELAXED_T_FOLLOW_HIGH_RADAR = 1.45
RELAXED_T_FOLLOW_LOW_VISION = 1.50
RELAXED_T_FOLLOW_HIGH_VISION = 1.55

# Default values for Custom Driving Profile low/high-speed Follow sliders (Bar 1 / 2 / 3).
FACTORY_FOLLOW_DEFAULTS: dict[str, float] = {
  "AggressiveFollow": AGGRESSIVE_T_FOLLOW_LOW_RADAR,
  "AggressiveFollowHigh": AGGRESSIVE_T_FOLLOW_HIGH_RADAR,
  "StandardFollow": STANDARD_T_FOLLOW_LOW_RADAR,
  "StandardFollowHigh": STANDARD_T_FOLLOW_HIGH_RADAR,
  "RelaxedFollow": RELAXED_T_FOLLOW_LOW_RADAR,
  "RelaxedFollowHigh": RELAXED_T_FOLLOW_HIGH_RADAR,
}

# Low-speed static gap trim against MPC's compiled STOP_DISTANCE = 6.0 m (fades cleanly to 0 by 20 m/s / 45 mph).
# Bar 1 (Aggressive): 6.0 -> 4.2 m radar / 4.8 m vision.
# Bar 2 (Standard):   6.0 -> 5.0 m radar / 5.4 m vision.
# Bar 3 (Relaxed):    6.0 -> 6.0 m (full relaxed cushion).
AGGRESSIVE_STOPPED_TRIM_RADAR_M = 1.8
AGGRESSIVE_STOPPED_TRIM_VISION_M = 1.2
STANDARD_STOPPED_TRIM_RADAR_M = 1.0
STANDARD_STOPPED_TRIM_VISION_M = 0.6
AGGRESSIVE_STOPPED_TRIM_FADE_MS = 20.0
AGGRESSIVE_TRIM_MAX_FOLLOW_S = 1.05
STANDARD_TRIM_MAX_FOLLOW_S = 1.30
# Taper static obstacle trim smoothly to 0 as a lead slows to a stop (< 3.0 m/s) or closes inside 8.0 m
# so stopped cars and high-clearance trucks always keep a full ~3.8-4.5 m radar bumper margin.
STOPPED_TRIM_MOVING_LO_MS = 0.5
STOPPED_TRIM_MOVING_HI_MS = 3.0
STOPPED_TRIM_DIST_LO_M = 5.0
STOPPED_TRIM_DIST_HI_M = 8.0

# Fail-safe close-stopped-lead braking/stop backstop (protects against high-clearance truck radar
# bumper/axle range bounce and low-speed MPC creep when E2E is inactive).
CLOSE_STOP_WINDOW_S = 1.0
CLOSE_STOP_MAX_LEAD_SPEED = 0.50   # m/s
CLOSE_STOP_DEPART_SPEED = 0.60     # m/s - immediate release when lead starts moving away
CLOSE_STOP_MAX_LATERAL_M = 1.35    # m - strictly in-lane leads
CLOSE_STOP_BRAKE_DIST_M = 3.60     # m - enforce kinematic stop decel floor inside this gap
CLOSE_STOP_COMMIT_DIST_M = 3.00    # m - force clean should_stop inside this gap at low crawl speed
CLOSE_STOP_TARGET_GAP_M = 2.60     # m - kinematic stopping target floor
CLOSE_STOP_COMMIT_MAX_V = 0.70     # m/s (~1.6 mph)
CLOSE_STOP_MIN_EGO_V = 0.12        # m/s
CLOSE_STOP_MIN_BRAKE = -0.65       # m/s^2
CLOSE_STOP_COMMIT_BRAKE = -0.95    # m/s^2
CLOSE_STOP_MAX_BRAKE = -3.00       # m/s^2

# Strict fail-closed safety bounds for mild lead-slowdown coasting.
COAST_MIN_EGO_SPEED = 6.0        # m/s (~13.5 mph) - never interferes with low-speed stops
COAST_MIN_LEAD_SPEED = 4.0       # m/s (~9.0 mph) - never interferes with stopped/stopping leads
COAST_MAX_LEAD_BRAKE = 1.1       # m/s^2 - instant bypass if lead brakes moderately/hard
COAST_MAX_CLOSING_SPEED = 2.5    # m/s (~5.6 mph) - instant bypass on fast approach
COAST_MIN_TTC = 5.5              # s - strict time-to-collision floor
COAST_MIN_HEADWAY_S = 0.65       # s - absolute headway floor
COAST_HEADWAY_RATIO = 0.72       # fraction of selected follow time
COAST_MAX_REQUIRED_BRAKE = 0.45  # m/s^2 - kinematic check (closing^2 / (2 * (dRel - 4.5)))
COAST_MAX_MPC_DECEL = -2.0       # m/s^2 - instant bypass if MPC asks for hard emergency braking
COAST_DEFAULT_DECEL = -0.35      # m/s^2 fallback when orientation pitch is unavailable
COAST_MIN_DECEL = -0.55          # m/s^2 deepest coast/regen shelf
COAST_MAX_DECEL = -0.25          # m/s^2 shallowest coast/regen shelf
COAST_THROTTLE_LIFT_JERK = 1.2   # m/s^3 rapid transition from 0 -> natural coast/regen

# Fail-closed unhurried approach jerk shaping for non-aggressive personalities (Issue #35):
# softens late stoplight / slowing-traffic MPC brake onset only with ample space and TTC.
APPROACH_SMOOTH_MIN_DIST_M = 18.0
APPROACH_SMOOTH_MIN_TTC = 4.0
APPROACH_SMOOTH_MAX_REQ_BRAKE = 1.4
APPROACH_SMOOTH_MAX_LEAD_BRAKE = 1.8


def personality_follow_seconds(personality=log.LongitudinalPersonality.standard,
                               v_ego: float | None = None, *,
                               radar_unavailable: bool = False) -> float:
  if personality == log.LongitudinalPersonality.aggressive:
    low = AGGRESSIVE_T_FOLLOW_LOW_VISION if radar_unavailable else AGGRESSIVE_T_FOLLOW_LOW_RADAR
    high = AGGRESSIVE_T_FOLLOW_HIGH_VISION if radar_unavailable else AGGRESSIVE_T_FOLLOW_HIGH_RADAR
  elif personality == log.LongitudinalPersonality.standard:
    low = STANDARD_T_FOLLOW_LOW_VISION if radar_unavailable else STANDARD_T_FOLLOW_LOW_RADAR
    high = STANDARD_T_FOLLOW_HIGH_VISION if radar_unavailable else STANDARD_T_FOLLOW_HIGH_RADAR
  elif personality == log.LongitudinalPersonality.relaxed:
    low = RELAXED_T_FOLLOW_LOW_VISION if radar_unavailable else RELAXED_T_FOLLOW_LOW_RADAR
    high = RELAXED_T_FOLLOW_HIGH_VISION if radar_unavailable else RELAXED_T_FOLLOW_HIGH_RADAR
  else:
    raise NotImplementedError("Longitudinal personality not supported")
  if v_ego is None or not math.isfinite(float(v_ego)):
    return high
  return float(np.interp(float(v_ego), FOLLOW_SPEED_BP, (low, high)))


def aggressive_follow_seconds(v_ego: float | None = None, *, radar_unavailable: bool = False) -> float:
  return personality_follow_seconds(log.LongitudinalPersonality.aggressive, v_ego, radar_unavailable=radar_unavailable)


def personality_stopped_gap_trim_m(personality, *, radar_unavailable: bool = False,
                                   extra_stopped_gap_m: float = 0.0,
                                   follow_seconds: float | None = None) -> float:
  if type(extra_stopped_gap_m) in (int, float) and math.isfinite(extra_stopped_gap_m) and extra_stopped_gap_m > 0.0:
    return 0.0
  if personality == log.LongitudinalPersonality.aggressive:
    if follow_seconds is not None and (not math.isfinite(follow_seconds) or follow_seconds > AGGRESSIVE_TRIM_MAX_FOLLOW_S):
      return 0.0
    return AGGRESSIVE_STOPPED_TRIM_VISION_M if radar_unavailable else AGGRESSIVE_STOPPED_TRIM_RADAR_M
  if personality == log.LongitudinalPersonality.standard:
    if follow_seconds is not None and (not math.isfinite(follow_seconds) or follow_seconds > STANDARD_TRIM_MAX_FOLLOW_S):
      return 0.0
    return STANDARD_STOPPED_TRIM_VISION_M if radar_unavailable else STANDARD_STOPPED_TRIM_RADAR_M
  return 0.0


def moving_stopped_gap_trim_scale(v_lead_traj, d_rel: float):
  """Scale factor in [0, 1] for low-speed gap trim: active in moving traffic, 0 at stopped leads.

  Preserves crisp Bar-1/Bar-2 following distance in moving suburban/city traffic (3-20 m/s) while
  tapering cleanly to 0 as a lead slows to a stop (< 3 m/s) or closes inside 8 m so stopped vehicles
  and tall trucks never lose their safe ~3.8-4.5 m radar bumper clearance.
  """
  high_fade = np.clip(1.0 - v_lead_traj / AGGRESSIVE_STOPPED_TRIM_FADE_MS, 0.0, 1.0)
  low_fade = np.clip(
    (v_lead_traj - STOPPED_TRIM_MOVING_LO_MS) / (STOPPED_TRIM_MOVING_HI_MS - STOPPED_TRIM_MOVING_LO_MS),
    0.0, 1.0,
  )
  d_val = float(d_rel) if (not isinstance(d_rel, bool) and isinstance(d_rel, (int, float))) else math.nan
  if not math.isfinite(d_val):
    dist_fade = 0.0
  else:
    dist_fade = float(np.clip(
      (d_val - STOPPED_TRIM_DIST_LO_M) / (STOPPED_TRIM_DIST_HI_M - STOPPED_TRIM_DIST_LO_M),
      0.0, 1.0,
    ))
  return high_fade * low_fade * dist_fade


class CloseStoppedLeadGuard:
  """Fail-safe close-stopped-lead braking/stop backstop with short-window min-distance memory.

  Prevents creeping toward a stopped car or high-clearance truck bumper (whose radar return can
  bounce between rear bumper and rear axle) when E2E is inactive and MPC relaxes at crawl speeds.
  Clears immediately the moment the lead begins departing (vLead > 0.60 m/s) or leaves the lane.
  """

  def __init__(self, dt: float = 0.05) -> None:
    self.dt = max(float(dt), 1e-3)
    self._clock_s = 0.0
    self._samples: deque[tuple[float, float]] = deque(maxlen=40)

  def reset(self) -> None:
    self._clock_s = 0.0
    self._samples.clear()

  def update(self, radar_state, v_ego: float, target: float, stopping: bool, *,
             active: bool, dt: float | None = None) -> tuple[float, bool]:
    step_dt = self.dt if dt is None else float(dt)
    if (not active or radar_state is None or not math.isfinite(v_ego) or not math.isfinite(target) or
        not math.isfinite(step_dt) or step_dt <= 0.0 or v_ego < 0.0):
      self.reset()
      return target, stopping

    self._clock_s += step_dt
    leads = (getattr(radar_state, 'leadOne', None), getattr(radar_state, 'leadTwo', None))
    closest_stopped_d: float | None = None
    any_departing = False
    for lead in leads:
      if lead is None or not bool(getattr(lead, 'present', False)):
        continue
      try:
        d_rel = float(lead.dRel)
        v_lead = float(lead.vLead)
        y_rel = float(lead.yRel)
        is_radar = bool(getattr(lead, 'radar', False))
        prob = float(getattr(lead, 'modelProb', 0.0))
      except (AttributeError, TypeError, ValueError):
        continue
      if not (math.isfinite(d_rel) and math.isfinite(v_lead) and math.isfinite(y_rel) and math.isfinite(prob)):
        continue
      if d_rel <= 0.0 or abs(y_rel) > CLOSE_STOP_MAX_LATERAL_M or (not is_radar and prob < 0.85):
        continue
      if v_lead > CLOSE_STOP_DEPART_SPEED:
        any_departing = True
      elif v_lead <= CLOSE_STOP_MAX_LEAD_SPEED and d_rel <= 6.5:
        closest_stopped_d = d_rel if closest_stopped_d is None else min(closest_stopped_d, d_rel)

    if any_departing and closest_stopped_d is None:
      self._samples.clear()
      return target, stopping

    if closest_stopped_d is not None:
      self._samples.append((self._clock_s, closest_stopped_d))
    while self._samples and (self._clock_s - self._samples[0][0]) > CLOSE_STOP_WINDOW_S:
      self._samples.popleft()

    if not self._samples:
      return target, stopping

    eff_d = min(d for _, d in self._samples)
    out_target = target
    out_stop = stopping
    if v_ego > CLOSE_STOP_MIN_EGO_V and eff_d < CLOSE_STOP_BRAKE_DIST_M:
      stop_margin = max(eff_d - CLOSE_STOP_TARGET_GAP_M, 0.30)
      a_kin = -(v_ego * v_ego) / (2.0 * stop_margin)
      a_floor = max(CLOSE_STOP_MAX_BRAKE, min(CLOSE_STOP_MIN_BRAKE, a_kin - 0.35))
      out_target = min(out_target, a_floor)
    if eff_d < CLOSE_STOP_COMMIT_DIST_M and v_ego <= CLOSE_STOP_COMMIT_MAX_V:
      out_stop = True
      out_target = min(out_target, CLOSE_STOP_COMMIT_BRAKE)
    return out_target, out_stop


def aggressive_stopped_gap_trim_m(personality, *, radar_unavailable: bool = False,
                                  extra_stopped_gap_m: float = 0.0,
                                  follow_seconds: float | None = None) -> float:
  return personality_stopped_gap_trim_m(
    personality, radar_unavailable=radar_unavailable,
    extra_stopped_gap_m=extra_stopped_gap_m, follow_seconds=follow_seconds,
  )


def _lead_metrics(lead, v_ego: float) -> tuple[float, float, float, float, float, float, float] | None:
  try:
    if lead is None or not bool(lead.present):
      return None
    d_rel = float(lead.dRel)
    v_lead = float(lead.vLead)
    a_lead = float(lead.aLeadK)
  except (AttributeError, TypeError, ValueError):
    return None
  if not (math.isfinite(d_rel) and math.isfinite(v_lead) and math.isfinite(a_lead)) or d_rel <= 0.0:
    return None
  lead_brake = max(0.0, -a_lead)
  closing = max(0.0, v_ego - v_lead)
  ttc = d_rel / max(closing, 1e-3) if closing > 0.1 else 99.0
  headway = d_rel / max(v_ego, 0.5)
  req_brake = (closing * closing) / (2.0 * max(d_rel - 4.5, 0.5)) if closing > 0.1 else 0.0
  return d_rel, v_lead, lead_brake, closing, ttc, min(headway, 99.0), req_brake


def mild_lead_slowdown_context(radar_state, v_ego: float, follow_seconds: float) -> tuple[bool, float]:
  """Return (is_mild_slowdown, urgency in [0, 1]).

  Fail-closed: inspects BOTH leadOne and leadTwo; if ANY present lead violates safety
  margins (short TTC, tight headway, hard lead brake, slow/stopped lead), returns (False, 1.0).
  """
  if (radar_state is None or not math.isfinite(v_ego) or v_ego < COAST_MIN_EGO_SPEED or
      not math.isfinite(follow_seconds) or not 0.5 <= follow_seconds <= 3.0):
    return False, 1.0

  leads = (getattr(radar_state, 'leadOne', None), getattr(radar_state, 'leadTwo', None))
  present_metrics = []
  for lead in leads:
    if lead is not None and bool(getattr(lead, 'present', False)):
      metrics = _lead_metrics(lead, v_ego)
      if metrics is None:
        return False, 1.0  # Present lead with invalid/NaN telemetry -> fail closed
      present_metrics.append(metrics)

  if not present_metrics:
    return False, 1.0

  min_headway = max(COAST_MIN_HEADWAY_S, COAST_HEADWAY_RATIO * follow_seconds)
  any_slowing = False
  max_urgency = 0.0

  for _d_rel, v_lead, lead_brake, closing, ttc, headway, req_brake in present_metrics:
    if (v_lead < COAST_MIN_LEAD_SPEED or
        lead_brake > COAST_MAX_LEAD_BRAKE or
        closing > COAST_MAX_CLOSING_SPEED or
        ttc < COAST_MIN_TTC or
        headway < min_headway or
        req_brake > COAST_MAX_REQUIRED_BRAKE):
      return False, 1.0
    if closing > 0.15 or lead_brake > 0.12:
      any_slowing = True
      u_closing = closing / COAST_MAX_CLOSING_SPEED
      u_brake = lead_brake / COAST_MAX_LEAD_BRAKE
      u_ttc = max(0.0, (8.5 - min(ttc, 8.5)) / (8.5 - COAST_MIN_TTC))
      u_gap = max(0.0, (follow_seconds - min(headway, follow_seconds)) / max(follow_seconds - min_headway, 0.15))
      max_urgency = max(max_urgency, min(1.0, max(u_closing, u_brake, u_ttc, u_gap)))

  return any_slowing, max_urgency


def _unhurried_approach_context(radar_state, v_ego: float) -> tuple[bool, float]:
  """Return (is_unhurried_approach, urgency in [0, 1]) for slowing/stopped-lead approaches.

  Fail-closed: inspects BOTH leadOne and leadTwo; if ANY present lead has invalid telemetry,
  tight gap (< 18 m), short TTC (< 4.0 s), high kinematic brake demand (> 1.4 m/s^2), or hard
  lead braking (> 1.8 m/s^2), returns (False, 1.0) so native MPC jerk applies untouched.
  """
  if radar_state is None or not math.isfinite(v_ego) or v_ego < COAST_MIN_EGO_SPEED:
    return False, 1.0

  leads = (getattr(radar_state, 'leadOne', None), getattr(radar_state, 'leadTwo', None))
  present_metrics = []
  for lead in leads:
    if lead is not None and bool(getattr(lead, 'present', False)):
      metrics = _lead_metrics(lead, v_ego)
      if metrics is None:
        return False, 1.0
      present_metrics.append(metrics)

  if not present_metrics:
    return False, 1.0

  any_approaching = False
  max_urgency = 0.0
  for d_rel, _v_lead, lead_brake, closing, ttc, _headway, req_brake in present_metrics:
    if (d_rel < APPROACH_SMOOTH_MIN_DIST_M or
        ttc < APPROACH_SMOOTH_MIN_TTC or
        req_brake > APPROACH_SMOOTH_MAX_REQ_BRAKE or
        lead_brake > APPROACH_SMOOTH_MAX_LEAD_BRAKE):
      return False, 1.0
    if closing > 0.5 or lead_brake > 0.2:
      any_approaching = True
      u_req = req_brake / APPROACH_SMOOTH_MAX_REQ_BRAKE
      u_ttc = max(0.0, (7.5 - min(ttc, 7.5)) / (7.5 - APPROACH_SMOOTH_MIN_TTC))
      u_dist = max(0.0, (32.0 - min(d_rel, 32.0)) / (32.0 - APPROACH_SMOOTH_MIN_DIST_M))
      max_urgency = max(max_urgency, min(1.0, max(u_req, u_ttc, u_dist)))

  return any_approaching, max_urgency


def smooth_decel_jerk_override(personality, radar_state, v_ego: float, follow_seconds: float,
                               *, has_custom_profile: bool = False) -> tuple[float | None, float | None]:
  """Return (acceleration_jerk, speed_jerk) overrides for unhurried lead slowdowns & approaches.

  Prevents Aggressive's 0.5x acceleration jerk from stabbing the brakes on minor lead dips and
  softens Standard/Relaxed stoplight/stopped-lead approaches when ample kinematic room exists,
  while immediately failing closed to native jerk on any short TTC, tight gap, or urgent stop.
  """
  if has_custom_profile:
    return None, None
  is_mild, urgency = mild_lead_slowdown_context(radar_state, v_ego, follow_seconds)
  if is_mild:
    if personality == log.LongitudinalPersonality.aggressive:
      # Smooth coast/regen on gentle dips (1.15x), tapering toward 0.70x as urgency rises;
      # urgent events bypass this function entirely and get full 0.50x instantly.
      jerk = float(np.interp(urgency, (0.0, 0.7, 1.0), (1.15, 0.90, 0.70)))
      return jerk, jerk
    jerk = float(np.interp(urgency, (0.0, 0.7, 1.0), (1.20, 1.08, 1.00)))
    return jerk, jerk
  if personality != log.LongitudinalPersonality.aggressive:
    is_approach, approach_urgency = _unhurried_approach_context(radar_state, v_ego)
    if is_approach:
      jerk = float(np.interp(approach_urgency, (0.0, 0.7, 1.0), (1.30, 1.18, 1.05)))
      return jerk, jerk
  return None, None


def feather_mild_lead_decel(target: float, a_prev: float, *, radar_state, mpc_source,
                            v_ego: float, follow_seconds: float, accel_coast: float,
                            dt: float, active: bool, stopping: bool, force_stop: bool,
                            fcw: bool) -> float:
  """Feather mild lead-slowdown braking into natural coast/regen like factory ACC.

  - Never delays throttle release (positive -> 0.0 m/s^2 is always immediate).
  - Never touches strong braking (target <= -2.0 m/s^2), short TTC, tight headway,
    hard lead braking, low-speed stops, FCW, or non-lead sources (curves, SLC, ForceStop).
  """
  if (not active or stopping or force_stop or fcw or mpc_source not in LEAD_SOURCES or
      not (math.isfinite(target) and math.isfinite(a_prev) and math.isfinite(dt) and 0.0 < dt <= 0.25)):
    return target
  if target >= 0.0 or target <= COAST_MAX_MPC_DECEL:
    return target

  is_mild, urgency = mild_lead_slowdown_context(radar_state, v_ego, follow_seconds)
  if not is_mild:
    return target

  if math.isfinite(accel_coast) and -1.5 <= accel_coast <= 0.0:
    coast_shelf = float(np.clip(accel_coast, COAST_MIN_DECEL, COAST_MAX_DECEL))
  else:
    coast_shelf = COAST_DEFAULT_DECEL

  # Immediate lift off throttle to <= 0.0; glide smoothly down to natural coast/regen shelf.
  start = min(a_prev, 0.0)
  if start > coast_shelf:
    floor = max(coast_shelf, start - COAST_THROTTLE_LIFT_JERK * dt)
    return max(target, floor)

  # Below natural coast/regen shelf, feather brake buildup smoothly by urgency.
  brake_onset_jerk = float(np.interp(urgency, (0.0, 0.5, 1.0), (0.45, 0.85, 1.60)))
  floor = start - brake_onset_jerk * dt
  return max(target, floor)


def evaluate_experimental_radar_pullup(
  *,
  openpilot_longitudinal: bool,
  radar_unavailable: bool,
  radar_temp_unavail: bool,
  mpc_solution_status: int,
  mpc_source,
  fcw: bool,
  force_stop_blocked: bool,
  reset_state: bool,
  brake_pressed: bool,
  gas_pressed: bool,
  standstill: bool,
  v_ego: float,
  output_a_target_mpc: float,
  output_should_stop_mpc: bool,
  cruise_should_stop: bool,
  output_a_target_e2e: float,
  output_should_stop_e2e: bool,
  lead_one,
  lead_two,
  launch_active: bool,
) -> tuple[bool, bool]:
  """Return (radar_queue_pullup, next_launch_active) for Experimental Mode radar queue/departure handoff.

  1. Rolling pull-up (0.15..5.0 m/s, 4.8..12 m): smoothly closes behind stopped cars when E2E stops early.
  2. Standstill departing-lead release & 0..3.5 m/s rollout latch (Issue #33 / Drive 3b Seg 48):
     releases hesitant E2E standstill holds (output_a_target_e2e > -1.0) behind a confirmed in-lane
     radar+vision lead pulling away (5.8..35 m, vLead >= 0.45 m/s, aLead >= -0.25, |yRel| < 1.1 m)
     even after MPC switches from lead0 to cruise, while staying strictly vetoed by ForceStop, FCW,
     hard E2E braking <= -1.0, closer leadTwo, off-lane leads, and close stopped leads (< 5.8 m).
  """
  if (reset_state or brake_pressed or gas_pressed or fcw or force_stop_blocked or
      output_should_stop_mpc or cruise_should_stop or v_ego >= 3.5 or not output_should_stop_e2e):
    launch_active = False

  if (not openpilot_longitudinal or radar_unavailable or radar_temp_unavail or
      mpc_solution_status != 0 or fcw or force_stop_blocked or
      lead_one is None or not bool(getattr(lead_one, 'present', False)) or
      not bool(getattr(lead_one, 'radar', False))):
    return False, (launch_active if standstill else False)

  try:
    prob = float(lead_one.modelProb)
    lead_d_f = float(lead_one.dRel)
    lead_v_f = float(lead_one.vLead)
    lead_a_f = float(lead_one.aLeadK)
    lead_y_f = float(lead_one.yRel)
  except (AttributeError, TypeError, ValueError):
    return False, False

  if not (math.isfinite(prob) and prob >= 0.5 and
          math.isfinite(lead_d_f) and math.isfinite(lead_v_f) and math.isfinite(lead_y_f)):
    return False, False

  closer_lead_two = False
  if lead_two is not None and bool(getattr(lead_two, 'present', False)):
    try:
      d2 = float(lead_two.dRel)
      if math.isfinite(d2) and d2 < lead_d_f - 0.5:
        closer_lead_two = True
    except (AttributeError, TypeError, ValueError):
      pass
  if closer_lead_two or abs(lead_y_f) >= 1.3:
    return False, (launch_active if standstill else False)

  rolling_pullup_ok = (
    not standstill and
    0.15 <= v_ego < 5.0 and
    4.8 < lead_d_f < 12.0 and
    lead_v_f < 1.0 and
    output_a_target_e2e > -1.8
  )
  departing_lead_ok = (
    5.8 <= lead_d_f <= 35.0 and
    lead_v_f >= 0.45 and
    math.isfinite(lead_a_f) and lead_a_f >= -0.25 and
    abs(lead_y_f) < 1.1 and
    output_a_target_e2e > -1.0
  )
  standstill_depart_ok = (
    standstill and
    output_a_target_mpc >= 0.12 and
    not output_should_stop_mpc and
    not cruise_should_stop and
    departing_lead_ok
  )
  launch_continue_ok = (
    launch_active and
    not standstill and
    v_ego < 3.5 and
    output_a_target_mpc >= 0.12 and
    not output_should_stop_mpc and
    not cruise_should_stop and
    departing_lead_ok and
    lead_v_f > v_ego + 0.35
  )
  slow_queue_crawl_ok = (
    standstill and
    output_a_target_mpc >= 0.12 and
    not output_should_stop_mpc and
    7.2 <= lead_d_f < 14.0 and
    lead_v_f < 1.0 and
    output_a_target_e2e > -0.35
  )
  depart_launch_req = standstill_depart_ok or launch_continue_ok
  mpc_source_ok = (
    mpc_source in (LongitudinalPlanSource.lead0, LongitudinalPlanSource.cruise)
    if depart_launch_req else mpc_source == LongitudinalPlanSource.lead0
  )
  pullup = bool(mpc_source_ok and (rolling_pullup_ok or slow_queue_crawl_ok or depart_launch_req))
  if pullup and standstill_depart_ok:
    next_launch = True
  elif pullup and launch_continue_ok:
    next_launch = True
  else:
    next_launch = False if not standstill else launch_active
  return pullup, next_launch
