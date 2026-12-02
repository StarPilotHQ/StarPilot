"""Gentle clear-road Experimental acceleration, below all existing plan ceilings."""

import math

from openpilot.starpilot.curve_speed.preferences import GENTLE_KEY
from openpilot.starpilot.saved_source import read_saved

KEY = "ConvergeToSetSpeed"
BOOST_KEYS = {name: name.title() + "PersonalityBoost" for name in ("relaxed", "standard", "aggressive", "traffic")}
MAX_BOOST_PERCENT = 200.0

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
CONVERGENCE_MAX_LATERAL_ACCEL = 2.0


def opening_lead(lead, target_speed, follow_seconds):
  if not lead.present:
    return True
  if follow_seconds is None or not math.isfinite(follow_seconds) or follow_seconds <= 0.0:
    return False
  return (all(math.isfinite(x) for x in (lead.dRel, lead.vRel, lead.vLead, lead.vLeadK, lead.aLeadK)) and
          lead.dRel > max(20., 11. + target_speed * follow_seconds) and lead.vRel > .5 and
          min(lead.vLead, lead.vLeadK) >= target_speed - .25 and lead.aLeadK > -.25)


class Encouragement:
  def __init__(self):
    self.clear_seconds = 0.
    self.boost = 0.
    self.drive_id = None
    self.last_model_ns = 0
    self.converging = False
    self.hesitation_accel: float | None = None
    self.coast_seconds = 0.

  def update(self, sm, cp, *, now_ns, drive_id, dt, target_speed, model_accel, mpc_accel, cruise_accel,
             lateral_accel, blocked, scale=1.0, converge=False, follow_seconds=None):
    eligible = False
    model_ns = 0
    try:
      car = sm['carState']
      model_ns = sm.logMonoTime['modelV2']
      fresh = all(sm.valid[name] and sm.alive[name] and
                  getattr(sm, 'freq_ok', {}).get(name, True) and
                  0 < sm.logMonoTime[name] <= now_ns and now_ns - sm.logMonoTime[name] <= MAX_SOURCE_AGE_NS
                  for name in SOURCES)
      eligible = (not blocked and fresh and cp.openpilotLongitudinalControl and
                  not cp.passive and not cp.dashcamOnly and not cp.notCar and
                  sm['selfdriveState'].experimentalMode and sm['selfdriveState'].enabled and
                  sm['carControl'].longActive and car.canValid and not car.canTimeout and
                  not car.gasPressed and not car.brakePressed and not car.standstill and
                  not sm['controlsState'].forceDecel and not sm['modelV2'].action.shouldStop and
                  all(opening_lead(lead, target_speed, follow_seconds) if converge else not lead.present
                      for lead in (sm['radarState'].leadOne, sm['radarState'].leadTwo)) and
                  not any(sm['radarState'].radarErrors.to_dict().values()) and
                  all(math.isfinite(x) for x in (dt, target_speed, model_accel, mpc_accel, cruise_accel, lateral_accel, car.vEgo, car.aEgo)) and
                  0 < dt <= .1 and car.vEgo >= 4.5 and target_speed - car.vEgo > .2 and
                  (model_accel >= 0. or (converge and model_accel >= MIN_BRIEF_COAST_ACCEL)) and
                  abs(lateral_accel) < (CONVERGENCE_MAX_LATERAL_ACCEL if converge else .5) and
                  min(mpc_accel, cruise_accel) > max(0., model_accel))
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
      return model_accel
    if model_accel < 0.:
      # Keep the clear-road timer briefly, while yielding the full model deceleration.
      self.boost = 0.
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
    if self.boost == 0. and (target_speed - car.vEgo < MIN_HESITATION_GAP or
                            car.aEgo >= RECOVERY_ACCEL or self.hesitation_accel > HESITATION_ACCEL):
      self.clear_seconds = 0.
      return model_accel
    self.clear_seconds += dt
    if self.clear_seconds > SETTLE_SECONDS and car.aEgo < RECOVERY_ACCEL:
      self.boost = min(MAX_BOOST, self.boost + BOOST_RATE * dt)
    gap_scale = min(1., max(0., (target_speed - car.vEgo - .2) / 1.8))
    turn_scale = min(1., (CONVERGENCE_MAX_LATERAL_ACCEL - abs(lateral_accel)) / .25) if converge else 1.
    bonus = max(0.0, self.boost * gap_scale * turn_scale - model_accel)
    return min(model_accel + scale * bonus, mpc_accel, cruise_accel)


class NudgePreferences:
  def __init__(self, params):
    self.params = params
    self.enabled = False
    self.gentle_curve_slowdown = True
    self.boost_scales = dict.fromkeys(BOOST_KEYS, 1.0)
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
    return self.enabled
