"""Gentle clear-road Experimental acceleration, below all existing plan ceilings."""

import math

from opendbc.car.gm.values import NO_ACC_BOLT_CAR, is_bolt_pedal_profile
from openpilot.starpilot.curve_speed.preferences import GENTLE_KEY
from openpilot.starpilot.saved_source import read_saved

KEY = "ConvergeToSetSpeed"
BOOST_KEYS = {name: name.title() + "PersonalityBoost" for name in ("relaxed", "standard", "aggressive", "traffic")}
MAX_BOOST_PERCENT = 200.0
BOOST_DEFAULT_PERCENT = {"relaxed": 0.0, "standard": 50.0, "aggressive": 100.0}
BOOST_STRENGTH_KEYS = {name: BOOST_KEYS[name] + "Strength" for name in BOOST_DEFAULT_PERCENT}

SOURCES = ('carState', 'carControl', 'controlsState', 'selfdriveState', 'radarState', 'modelV2')
MAX_SOURCE_AGE_NS = 250_000_000
MAX_BOOST = .6
BOOST_RATE = .25
SETTLE_SECONDS = 1.5
MIN_HESITATION_GAP = 1.
HESITATION_ACCEL = .3
RECOVERY_ACCEL = .6
HESITATION_FILTER_SECONDS = .5
MIN_BRIEF_COAST_ACCEL = -.02
MAX_BRIEF_COAST_SECONDS = .5
MIN_STEADY_MODEL_ACCEL = -.15
MIN_CLEAR_ROAD_COAST_ACCEL = -.25
MIN_CLEAR_STRAIGHT_COAST_ACCEL = -.23
MIN_CLEAR_SUBURBAN_COAST_ACCEL = -.48
CLEAR_SUBURBAN_MIN_SPEED = 11.0  # ~25 mph open-road Chronos speed-bleed recovery (Drive 41 Seg 10/27)
CLEAR_SUBURBAN_MIN_GAP = 3.0     # >= 6.7 mph below SET while actively losing speed (aEgo < 0)
CLEAR_SUBURBAN_MAX_LATERAL_ACCEL = .70
MIN_CLEAR_DISENGAGE_COAST_ACCEL = -.50
CLEAR_DISENGAGE_MIN_SPEED = 8.0
CLEAR_DISENGAGE_MAX_SPEED_DROP = 1.8
CLEAR_DISENGAGE_ENTRY_GAS_PROB = .60
CLEAR_DISENGAGE_HOLD_GAS_PROB = .52
CLEAR_DISENGAGE_ENTRY_BRAKE_PROB = .28
CLEAR_DISENGAGE_HOLD_BRAKE_PROB = .35
CLEAR_DISENGAGE_ENTRY_HORIZON_M = 115.0
CLEAR_DISENGAGE_HOLD_HORIZON_M = 110.0
MIN_CLEAR_HIGHWAY_COAST_ACCEL = -.50
CLEAR_HIGHWAY_MIN_SPEED = 26.8  # 60 mph interstate/highway open-road cruise drag recovery (Drive 3b Seg 35)
MIN_SLC_COAST_ACCEL = -.25
STEADY_FORECAST_SAMPLES = 21
MAX_STEADY_SPEED_DROP = .4
MAX_DRIFT_SPEED_DROP = .25
MAX_GRADE_SPEED_DROP = .8
RECOVERY_GRADE_RAD = .025
MAX_STEADY_LATERAL_ACCEL = .8
MAX_STEADY_STEERING_ACCEL = 1.0
GENTLE_BEND_LATERAL_ACCEL = 1.15
MIN_STEADY_HESITATION_GAP = .75
STEADY_TAPER_RANGE = 1.35
LARGE_STEADY_SPEED_GAP = 1.8
LARGE_STEADY_SETTLE_SECONDS = .75
FAST_RECOVERY_MIN_GAP = 2.25
FAST_RECOVERY_FULL_GAP = 4.0
FAST_RECOVERY_EXTRA_ACCEL = .4
FAST_RECOVERY_EXTRA_RATE = .35
FAST_RECOVERY_MAX_LATERAL_ACCEL = .8
CONVERGENCE_MAX_LATERAL_ACCEL = 2.0
DISTANT_LEAD_MIN_GAP = 60.0
DISTANT_LEAD_LOOKAHEAD = 10.0
DISTANT_LEAD_MIN_ACCEL = -0.35
DISTANT_LEAD_MAX_SPEED_DEFICIT = 4.0


def opening_lead(lead, target_speed, follow_seconds):
  if not lead.present:
    return True
  if follow_seconds is None or not math.isfinite(follow_seconds) or follow_seconds <= 0.0:
    return False
  return (all(math.isfinite(x) for x in (lead.dRel, lead.vRel, lead.vLead, lead.vLeadK, lead.aLeadK)) and
          lead.dRel > max(20., 11. + target_speed * follow_seconds) and lead.vRel > .5 and
          min(lead.vLead, lead.vLeadK) >= target_speed - .25 and lead.aLeadK > -.25)


def distant_lead(lead, target_speed, follow_seconds):
  if follow_seconds is None or not math.isfinite(follow_seconds) or follow_seconds <= 0.0:
    return False
  if not all(math.isfinite(x) for x in (lead.dRel, lead.vLead, lead.vLeadK, lead.aLeadK)):
    return False
  lead_speed = min(lead.vLead, lead.vLeadK)
  closing_speed = max(0., target_speed - lead_speed)
  # Project from set speed, even while ego is still below it.
  room_needed = 11. + target_speed * follow_seconds + closing_speed * DISTANT_LEAD_LOOKAHEAD
  return lead_speed >= 4.5 and lead.aLeadK > DISTANT_LEAD_MIN_ACCEL and lead.dRel > max(DISTANT_LEAD_MIN_GAP, room_needed)


def lead_recovery_speed(lead, speed, target_speed, follow_seconds, *, allow_near_opening=False):
  # A clearly opening lead supports recovery to its own speed even below DISTANT_LEAD_MIN_GAP,
  # while a distant lead (>60m) with generous room can support higher recovery toward target_speed.
  if distant_lead(lead, target_speed, follow_seconds):
    return target_speed
  opening_speed = min(target_speed, lead.vLead, lead.vLeadK)
  opening_recovery = opening_speed if opening_lead(lead, opening_speed, follow_seconds) else speed
  if (follow_seconds is None or not math.isfinite(follow_seconds) or follow_seconds <= 0.0 or
      not all(math.isfinite(x) for x in (lead.dRel, lead.vLead, lead.vLeadK, lead.aLeadK))):
    return opening_recovery
  lead_speed = min(lead.vLead, lead.vLeadK)
  # On uncapped roads, a nearer lead must still be pulling away with room above the configured gap.
  near_opening = (allow_near_opening and math.isfinite(lead.vRel) and lead.vRel > 0. and lead_speed > speed and
                  lead.dRel > max(20., 12. + speed * follow_seconds) and lead.aLeadK > -.25)
  distant_ok = (lead.dRel > DISTANT_LEAD_MIN_GAP and lead.aLeadK > DISTANT_LEAD_MIN_ACCEL and
                lead_speed >= max(4.5, speed - DISTANT_LEAD_MAX_SPEED_DEFICIT))
  if not (near_opening or distant_ok):
    return opening_recovery
  # Leave a meter of extra room and preserve the configured gap for the full lookahead.
  room = lead.dRel - 12.
  projected_speed = min(target_speed, room / follow_seconds,
                        (room + lead_speed * DISTANT_LEAD_LOOKAHEAD) / (follow_seconds + DISTANT_LEAD_LOOKAHEAD))
  return max(opening_recovery, projected_speed)


def steady_road_forecast(model, speed, lateral_limit=MAX_STEADY_LATERAL_ACCEL, *, speed_drop=MAX_STEADY_SPEED_DROP):
  velocities, yaw_rates = model.velocity.x, model.orientationRate.z
  if len(velocities) < STEADY_FORECAST_SAMPLES or len(yaw_rates) < STEADY_FORECAST_SAMPLES:
    return False
  earliest_speed = velocities[0]
  return (math.isfinite(earliest_speed) and
          all(math.isfinite(velocities[i]) and velocities[i] >= earliest_speed - speed_drop and
              abs(yaw_rates[i]) * speed < lateral_limit for i in range(STEADY_FORECAST_SAMPLES)))


class Encouragement:
  def __init__(self):
    self.clear_seconds = 0.
    self.boost = 0.
    self.drive_id = None
    self.last_model_ns = 0
    self.converging = False
    self.hesitation_accel: float | None = None
    self.coast_seconds = 0.
    self.disengage_coast_active = False

  def update(self, sm, cp, *, now_ns, drive_id, dt, target_speed, model_accel, mpc_accel, cruise_accel,
             lateral_accel, blocked, scale=1.0, converge=False, follow_seconds=None, uncapped=False, slc_limited=False):
    eligible = False
    model_ns = 0
    steady_road = False
    recovery_road = False
    grade_scale = 1.
    try:
      car = sm['carState']
      model = sm['modelV2']
      model_ns = sm.logMonoTime['modelV2']
      fresh = all(sm.valid[name] and sm.alive[name] and
                  getattr(sm, 'freq_ok', {}).get(name, True) and
                  0 < sm.logMonoTime[name] <= now_ns and now_ns - sm.logMonoTime[name] <= MAX_SOURCE_AGE_NS
                  for name in SOURCES)
      radar = sm['radarState']
      leads = tuple(lead for lead in (radar.leadOne, radar.leadTwo) if lead.present)
      recovery_allowed = uncapped or slc_limited
      orientation = sm['carControl'].orientationNED
      grade_recovery = (converge and len(orientation) == 3 and math.isfinite(orientation[1]) and
                        abs(orientation[1]) >= RECOVERY_GRADE_RAD and target_speed - car.vEgo >= FAST_RECOVERY_MIN_GAP)
      forecast_speed_drop = MAX_GRADE_SPEED_DROP if grade_recovery else MAX_STEADY_SPEED_DROP
      allow_lead_recovery = (converge and recovery_allowed and bool(leads) and abs(lateral_accel) < MAX_STEADY_LATERAL_ACCEL and
                             steady_road_forecast(model, car.vEgo, speed_drop=forecast_speed_drop))
      recovery_speed = target_speed
      if allow_lead_recovery:
        recovery_speed = min(lead_recovery_speed(lead, car.vEgo, target_speed, follow_seconds, allow_near_opening=uncapped)
                             for lead in leads)
      unimpeded = not leads or (allow_lead_recovery and recovery_speed > car.vEgo + .2)
      if unimpeded:
        target_speed = recovery_speed
      eligible = (not blocked and fresh and cp.openpilotLongitudinalControl and
                  not cp.passive and not cp.dashcamOnly and not cp.notCar and
                  sm['selfdriveState'].experimentalMode and sm['selfdriveState'].enabled and
                  sm['carControl'].longActive and car.canValid and not car.canTimeout and
                  not car.gasPressed and not car.brakePressed and not car.standstill and
                  not sm['controlsState'].forceDecel and not model.action.shouldStop and
                  (unimpeded or (converge and all((allow_lead_recovery and distant_lead(lead, target_speed, follow_seconds)) or
                                                  opening_lead(lead, target_speed, follow_seconds) for lead in leads))) and
                  not any(radar.radarErrors.to_dict().values()) and
                  all(math.isfinite(x) for x in (dt, target_speed, model_accel, mpc_accel, cruise_accel, lateral_accel, car.vEgo, car.aEgo)) and
                  0 < dt <= .1 and car.vEgo >= 4.5 and target_speed - car.vEgo > .2 and
                  abs(lateral_accel) < (CONVERGENCE_MAX_LATERAL_ACCEL if converge else .5) and
                  min(mpc_accel, cruise_accel) > max(0., model_accel))
      speed_gap = target_speed - car.vEgo
      deeper_coast = (recovery_allowed and not leads and MIN_CLEAR_ROAD_COAST_ACCEL < model_accel < MIN_STEADY_MODEL_ACCEL and
                      (speed_gap >= LARGE_STEADY_SPEED_GAP or
                       ((speed_gap >= MIN_STEADY_HESITATION_GAP or self.boost > 0.) and
                        abs(lateral_accel) < MAX_STEADY_LATERAL_ACCEL and
                        steady_road_forecast(model, car.vEgo, speed_drop=MAX_DRIFT_SPEED_DROP))))
      # Conservative e2e models (e.g., Chronos) can exhibit -0.25..-0.48 m/s^2 transient open-interstate
      # drag above 60 mph (Drive 3b Seg 35), and -0.26..-0.48 m/s^2 speed-bleed on wide-open 25-60 mph
      # roads while dropping well below SET (Drive 41 Seg 10/27). Allow clear-road convergence only when
      # the 4 s forecast stays flat and (below 60 mph) model horizon confirms wide open road ahead
      # (>= max(70 m, 4.5*v)), so any stop sign, red light, lead, or real curve yields immediately.
      clear_suburban_coast = False
      model_reader = model.as_reader() if hasattr(model, 'as_reader') else model
      if (converge and uncapped and not leads and
          CLEAR_SUBURBAN_MIN_SPEED <= car.vEgo < CLEAR_HIGHWAY_MIN_SPEED and
          ((speed_gap >= CLEAR_SUBURBAN_MIN_GAP and car.aEgo < 0.) or self.boost > 0.) and
          abs(lateral_accel) < CLEAR_SUBURBAN_MAX_LATERAL_ACCEL and
          MIN_CLEAR_SUBURBAN_COAST_ACCEL < model_accel <= MIN_CLEAR_ROAD_COAST_ACCEL):
        pos_x = model_reader.position.x
        clear_suburban_coast = (len(pos_x) >= STEADY_FORECAST_SAMPLES and math.isfinite(pos_x[-1]) and
                                pos_x[-1] >= max(70.0, 4.5 * car.vEgo))
      # Open-road & far-field (500-600 ft) Chronos E2E speed-bleed recovery via modelV2 disengage heads:
      # When Chronos bleeds -0.05..-0.48 m/s^2 on empty dark roads or 500-600 ft ahead of distant night
      # red lights, its 4 s velocity forecast drops -0.5..-1.5 m/s (deadlocking steady_road_forecast at
      # speed_drop=0.4) even while its own disengage head predicts high human gas probability (>= 0.60)
      # and low human brake probability (<= 0.28) with >= 115 m / 6 s clear horizon ahead.
      clear_disengage_coast = False
      if (converge and uncapped and not leads and car.vEgo >= CLEAR_DISENGAGE_MIN_SPEED and
          (speed_gap >= MIN_STEADY_HESITATION_GAP or self.boost > 0.) and
          abs(lateral_accel) < MAX_STEADY_LATERAL_ACCEL and
          MIN_CLEAR_DISENGAGE_COAST_ACCEL < model_accel < 0.0):
        disengage = model_reader.meta.disengagePredictions
        gas_probs, brake_probs = disengage.gasPressProbs, disengage.brakePressProbs
        if (len(gas_probs) > 1 and len(brake_probs) > 1 and
            math.isfinite(gas_probs[1]) and math.isfinite(brake_probs[1])):
          holding = self.disengage_coast_active and self.boost > 0.
          gas_min = CLEAR_DISENGAGE_HOLD_GAS_PROB if holding else CLEAR_DISENGAGE_ENTRY_GAS_PROB
          brake_max = CLEAR_DISENGAGE_HOLD_BRAKE_PROB if holding else CLEAR_DISENGAGE_ENTRY_BRAKE_PROB
          horizon_min = max(
            CLEAR_DISENGAGE_HOLD_HORIZON_M if holding else CLEAR_DISENGAGE_ENTRY_HORIZON_M,
            (5.8 if holding else 6.0) * car.vEgo,
          )
          pos_x = model_reader.position.x
          if (gas_probs[1] >= gas_min and brake_probs[1] <= brake_max and
              len(pos_x) >= STEADY_FORECAST_SAMPLES and math.isfinite(pos_x[-1]) and
              pos_x[-1] >= horizon_min):
            clear_disengage_coast = steady_road_forecast(
              model, car.vEgo, MAX_STEADY_LATERAL_ACCEL, speed_drop=CLEAR_DISENGAGE_MAX_SPEED_DROP)
      clear_highway_coast = (uncapped and not leads and car.vEgo >= CLEAR_HIGHWAY_MIN_SPEED and
                             (speed_gap >= MIN_STEADY_HESITATION_GAP or self.boost > 0.) and
                             abs(lateral_accel) < .45 and
                             MIN_CLEAR_HIGHWAY_COAST_ACCEL < model_accel <= MIN_CLEAR_ROAD_COAST_ACCEL)
      active_grade = grade_recovery and uncapped and not leads and self.boost > 0.
      gentle_bend = not leads and (slc_limited or deeper_coast or
                                  uncapped and cp.carFingerprint in NO_ACC_BOLT_CAR and is_bolt_pedal_profile(cp))
      steering_limit = GENTLE_BEND_LATERAL_ACCEL if gentle_bend else MAX_STEADY_STEERING_ACCEL
      # Once active on a clear road, let the existing taper carry boost toward set speed.
      if (eligible and converge and recovery_allowed and
          (model_accel >= MIN_STEADY_MODEL_ACCEL or deeper_coast or clear_suburban_coast or
           clear_disengage_coast or clear_highway_coast) and
          (speed_gap >= MIN_STEADY_HESITATION_GAP or (self.boost > 0. and not leads)) and
          abs(lateral_accel) < steering_limit and unimpeded):
        try:
          lateral_limit = (.45 if clear_highway_coast else
                           (CLEAR_SUBURBAN_MAX_LATERAL_ACCEL if clear_suburban_coast else
                            (GENTLE_BEND_LATERAL_ACCEL if gentle_bend or active_grade else MAX_STEADY_LATERAL_ACCEL)))
          if (deeper_coast or clear_suburban_coast or clear_highway_coast) and not (active_grade and orientation[1] > 0.):
            forecast_speed_drop = MAX_STEADY_SPEED_DROP
          if clear_disengage_coast:
            steady_road = True
          else:
            steady_road = steady_road_forecast(model, car.vEgo, lateral_limit, speed_drop=forecast_speed_drop)
          if active_grade and steady_road:
            yaw = model.orientationRate.z
            bend = max(abs(lateral_accel), max(abs(yaw[i]) for i in range(STEADY_FORECAST_SAMPLES)) * car.vEgo)
            grade_scale = min(1., (GENTLE_BEND_LATERAL_ACCEL - bend) / (GENTLE_BEND_LATERAL_ACCEL - .5),
                              (model_accel - MIN_CLEAR_ROAD_COAST_ACCEL) / (-MIN_CLEAR_ROAD_COAST_ACCEL))
          recovery_road = (speed_gap > FAST_RECOVERY_MIN_GAP and
                           (steady_road or (model_accel >= 0. and abs(lateral_accel) < FAST_RECOVERY_MAX_LATERAL_ACCEL and
                                            steady_road_forecast(model, car.vEgo, FAST_RECOVERY_MAX_LATERAL_ACCEL))))
        except (AttributeError, TypeError, ValueError, OverflowError):
          pass
      if eligible and model_accel < 0.:
        brief_clear_road_coast = (recovery_allowed and not leads and abs(lateral_accel) < .5 and model_accel >= MIN_STEADY_MODEL_ACCEL)
        eligible = converge and (model_accel >= MIN_BRIEF_COAST_ACCEL or steady_road or brief_clear_road_coast)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
      eligible = False
    if type(model_ns) is not int or model_ns <= 0:
      model_ns = 0
      eligible = False
    if drive_id != self.drive_id or model_ns <= self.last_model_ns or converge != self.converging:
      eligible = False
    self.converging = converge
    self.drive_id = drive_id
    self.last_model_ns = model_ns
    if not eligible:
      self.clear_seconds = self.boost = 0.
      self.hesitation_accel = None
      self.coast_seconds = 0.
      self.disengage_coast_active = False
      return model_accel
    if model_accel < 0. and not steady_road:
      # Keep the clear-road timer briefly, while yielding the full model deceleration.
      self.boost = 0.
      self.disengage_coast_active = False
      self.coast_seconds += dt
      if self.coast_seconds > MAX_BRIEF_COAST_SECONDS + 1e-9:
        self.clear_seconds = 0.
        self.hesitation_accel = None
      return model_accel
    self.coast_seconds = 0.
    if self.hesitation_accel is None:
      self.hesitation_accel = car.aEgo
    else:
      self.hesitation_accel += dt / (HESITATION_FILTER_SECONDS + dt) * (car.aEgo - self.hesitation_accel)
    hesitation_gap = MIN_STEADY_HESITATION_GAP if steady_road else MIN_HESITATION_GAP
    recovery_scale = (min(1., max(0., (speed_gap - FAST_RECOVERY_MIN_GAP) /
                                  (FAST_RECOVERY_FULL_GAP - FAST_RECOVERY_MIN_GAP))) if recovery_road else 0.)
    extra_accel = FAST_RECOVERY_EXTRA_ACCEL * recovery_scale
    boost_limit = MAX_BOOST + extra_accel
    hesitation_limit = RECOVERY_ACCEL + extra_accel if recovery_road else HESITATION_ACCEL
    if self.boost == 0. and (speed_gap < hesitation_gap or
                            car.aEgo >= RECOVERY_ACCEL + extra_accel or self.hesitation_accel > hesitation_limit):
      self.clear_seconds = 0.
      return model_accel
    self.clear_seconds += dt
    settle = LARGE_STEADY_SETTLE_SECONDS if (steady_road or recovery_road) and speed_gap >= LARGE_STEADY_SPEED_GAP else SETTLE_SECONDS
    if (self.clear_seconds > settle and car.aEgo < RECOVERY_ACCEL + extra_accel and
        (not steady_road or speed_gap >= MIN_STEADY_HESITATION_GAP)):
      self.boost += (BOOST_RATE + FAST_RECOVERY_EXTRA_RATE * recovery_scale) * dt
    self.boost = min(self.boost, boost_limit * grade_scale)
    self.disengage_coast_active = bool(clear_disengage_coast and self.boost > 0.)
    taper_range = STEADY_TAPER_RANGE if steady_road else 1.8
    gap_scale = min(1., max(0., (speed_gap - .2) / taper_range))
    turn_scale = min(1., (CONVERGENCE_MAX_LATERAL_ACCEL - abs(lateral_accel)) / .25) if converge else 1.
    bonus = max(0.0, self.boost * gap_scale * turn_scale - max(0., model_accel))
    if self.disengage_coast_active:
      lift_frac = min(1.0, self.boost / 0.20)
      base_accel = model_accel + lift_frac * (0.0 - model_accel)
    elif clear_highway_coast and self.boost > 0.:
      base_accel = max(model_accel, MIN_STEADY_MODEL_ACCEL)
    else:
      base_accel = model_accel
    return min(base_accel + scale * bonus, mpc_accel, cruise_accel)


class NudgePreferences:
  def __init__(self, params):
    self.params = params
    self.enabled = False
    self.gentle_curve_slowdown = True
    self.boost_scales = dict.fromkeys(BOOST_KEYS, 1.0)
    self.boost_strengths: dict[str, float | None] = {}
    self.next_ns = 0
    self.last_ns = 0

  def sample(self, now_ns):
    if now_ns < self.last_ns:
      self.next_ns = 0
    self.last_ns = now_ns
    if now_ns >= self.next_ns:
      self.next_ns = now_ns + 1_000_000_000
      try:
        raw, readable = read_saved(self.params, KEY, 16)
        self.enabled = readable and raw == b'1'
      except (OSError, RuntimeError, TypeError, ValueError):
        self.enabled = False
      try:
        raw, readable = read_saved(self.params, GENTLE_KEY, 8)
        self.gentle_curve_slowdown = readable and raw in (None, b'1')
      except (OSError, RuntimeError, TypeError, ValueError):
        self.gentle_curve_slowdown = False
      for name, key in BOOST_KEYS.items():
        try:
          raw, readable = read_saved(self.params, key, 16)
          percent = float(self.params.get_default_value(key) if raw is None else raw)
          self.boost_scales[name] = percent / 100.0 if readable and 0.0 <= percent <= MAX_BOOST_PERCENT else 0.0
        except (OSError, RuntimeError, TypeError, ValueError):
          self.boost_scales[name] = 0.0
      for name, key in BOOST_STRENGTH_KEYS.items():
        try:
          raw, readable = read_saved(self.params, key, 16)
          if readable and raw is None:
            self.boost_strengths[name] = None
            continue
          percent = float(raw) if readable and raw is not None else -1.0
          if not 0.0 <= percent <= MAX_BOOST_PERCENT:
            raise ValueError("Invalid saved Boost Strength")
          self.boost_strengths[name] = percent / 100.0
          baseline = BOOST_DEFAULT_PERCENT[name]
          extra_scale = 1.0 + (percent - baseline) / 100.0
          self.boost_scales[name] = min(MAX_BOOST_PERCENT / 100.0, extra_scale)
        except (OSError, RuntimeError, TypeError, ValueError):
          self.boost_strengths[name] = self.boost_scales[name] = 0.0
    return self.enabled
