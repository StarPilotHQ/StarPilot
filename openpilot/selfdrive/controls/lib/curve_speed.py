import math
import numpy as np

from openpilot.common.constants import ACCELERATION_DUE_TO_GRAVITY

MAX_LAT_ACCEL = 2.8
HEAVY_VEHICLE_LAT_ACCEL = 2.15
MASS_LAT_ACCEL_BP = (1650.0, 2150.0)
MASS_LAT_ACCEL_VALS = (MAX_LAT_ACCEL, HEAVY_VEHICLE_LAT_ACCEL)
MAX_ACCEL_OFFSET = 0.5
MAX_OFFSET_JERK = 0.5
LOOKAHEAD_TIME = 6.0
CRUISE_LOOKAHEAD_TIME = 5.0
CRUISE_MAX_CURVATURE = 0.08
CRUISE_MIN_SPEED = 5.5
CRUISE_BRAKE_RAMP_END_SPEED = 7.0
CRUISE_MIN_DIST_M = 14.0
CRUISE_COAST_MAX = 0.50
CRUISE_TRUE_COAST = -0.15
CRUISE_MAX_BRAKE = 1.45
CRUISE_HIGH_CURV_LO = 0.0042
CRUISE_HIGH_CURV_HI = 0.0058
CRUISE_HIGH_CURV_MIN_SPEED = 7.0
CRUISE_HIGH_CURV_MIN_LAT_A = 0.98
CRUISE_HIGH_CURV_HOLD_ACCEL = 0.14     # true steady speed-hold (matches SUV aero+rolling drag) when lat_demand < 1.52 m/s^2
CRUISE_HIGH_CURV_COAST_LAT_A = 1.52
CRUISE_SHARP_CURV_START = 0.0112       # <= 89 m radius sharp corners (leaves gentle <=11 /km 25 mph neighborhood bends untouched; Issue #24b)
CRUISE_SHARP_CURV_LAT_A = 0.72         # ~17.3 mph @ 12 /km (keeps CD6/BOF EPS inside lim=2 without over-slowing <=11 /km bends)
CRUISE_SHARP_MIN_SPEED_MPS = 6.9       # ~15.4 mph floor for 11.2-25 /km corners (clean 90-deg city turn entry)
CRUISE_HAIRPIN_MIN_SPEED_MPS = 6.8     # ~15.2 mph floor for extreme >= 25 /km hairpins (Route 2f Seg 23/33)
STEER_SHORTFALL_MIN_SPEED = 6.8
STEER_SHORTFALL_MIN_CURV = 0.0020
STEER_SHORTFALL_MIN_LAT_A = 1.45
STEER_SHORTFALL_CONFIRM_S = 0.15
STEER_SHORTFALL_LOW_SPEED_CONFIRM_S = 0.35
STEER_SHORTFALL_SHAVE_S = 0.55
CRUISE_LIFT_JERK = 1.60
CRUISE_BRAKE_JERK = 0.85
CRUISE_RELEASE_JERK = 0.95
ROUGH_DC_TAU_S = 1.5
ROUGH_EMA_TAU_S = 3.5
ROUGH_SAMPLE_CLAMP = 1.20
# Calibrated above normal paved suburban/highway roads (Route 2a/29 p95 MAD <= 0.56 m/s^2):
# 0% false coasting on normal asphalt; engages smooth softening only on genuinely broken/washboard/gravel roads.
ROUGH_THRESH_LO = 0.58
ROUGH_THRESH_HI = 1.05
ROUGH_CURVE_REDUCTION_MAX = 0.12
ROUGH_COAST_START_FRAC = 0.45
ROUGH_COAST_MAX_DECEL = 0.22
ROUGH_COAST_MIN_SPEED = 13.5


def lat_accel_limit_for_mass(mass_kg: float) -> float:
  """Scale comfortable lateral-accel threshold smoothly for heavier SUVs and trucks."""
  if not np.isfinite(mass_kg) or mass_kg <= MASS_LAT_ACCEL_BP[0]:
    return MAX_LAT_ACCEL
  return float(np.interp(mass_kg, MASS_LAT_ACCEL_BP, MASS_LAT_ACCEL_VALS))


class CurveSpeed:
  def __init__(self, dt, *, max_lat_accel: float = MAX_LAT_ACCEL):
    self.dt = dt
    self.max_lat_accel = float(max_lat_accel) if np.isfinite(max_lat_accel) and max_lat_accel > 0.5 else MAX_LAT_ACCEL
    self.accel_offset = 0.0
    self.cruise_cap: float | None = None
    self._az_dc: float | None = None
    self.roughness_ema = 0.0
    self._shortfall_s = 0.0
    self.last_max_lat_demand = 0.0

  def reset(self):
    self.accel_offset = 0.0
    self.cruise_cap = None
    self._az_dc = None
    self.roughness_ema = 0.0
    self._shortfall_s = 0.0
    self.last_max_lat_demand = 0.0

  def observe_vertical_accel(self, az_mps2: float | None) -> float:
    """Track sustained road roughness via high-pass vertical accel EMA (rejects single joints & grade)."""
    if az_mps2 is None or not np.isfinite(az_mps2):
      self.roughness_ema *= math.exp(-self.dt / max(ROUGH_EMA_TAU_S, 1e-3))
      if self.roughness_ema < 1e-4:
        self.roughness_ema = 0.0
      return self.roughness_ema
    val = float(az_mps2)
    if self._az_dc is None:
      self._az_dc = val
      return self.roughness_ema
    alpha_dc = self.dt / (ROUGH_DC_TAU_S + self.dt)
    self._az_dc += alpha_dc * (val - self._az_dc)
    dev = min(abs(val - self._az_dc), ROUGH_SAMPLE_CLAMP)
    alpha_ema = self.dt / (ROUGH_EMA_TAU_S + self.dt)
    self.roughness_ema += alpha_ema * (dev - self.roughness_ema)
    return self.roughness_ema

  @property
  def roughness_fraction(self) -> float:
    return float(np.clip((self.roughness_ema - ROUGH_THRESH_LO) / (ROUGH_THRESH_HI - ROUGH_THRESH_LO), 0.0, 1.0))

  def update(self, model, roll):
    target = 0.0
    eff_limit = self.max_lat_accel * (1.0 - ROUGH_CURVE_REDUCTION_MAX * self.roughness_fraction)
    min_consec = 2 if len(model.position.t) >= 10 else 1
    consec = 0
    for t, v, yaw_rate in zip(model.position.t, model.velocity.x, model.orientationRate.z, strict=False):
      if t >= LOOKAHEAD_TIME:
        break
      # Pure kinematic lateral demand + >=2 consecutive points on full 33-point trajectories
      # (immune to windshield-mount roll bias and single-point vision noise on 25 mph residential curves; Issue #24b).
      lat_accel = abs(v * yaw_rate)
      if lat_accel >= eff_limit:
        consec += 1
        if consec >= min_consec:
          target = -MAX_ACCEL_OFFSET
          break
      else:
        consec = 0
    max_step = MAX_OFFSET_JERK * self.dt
    self.accel_offset = float(np.clip(target, self.accel_offset - max_step, self.accel_offset + max_step))
    return self.accel_offset

  def cruise_accel_cap(
    self,
    model,
    roll: float,
    v_ego: float,
    a_cruise: float,
    *,
    desired_curvature: float = 0.0,
    measured_curvature: float = 0.0,
    steer_limited: bool = False,
    steering_pressed: bool = False,
    manual_turn_coast: bool = False,
    gas_override: bool = False,
  ) -> float | None:
    """Progressive coast-and-brake cap for harsh/extreme curves & steering-limited turns.

    Stays completely inactive (returns None) on straights and gentle highway/suburban sweepers,
    lifts throttle to true coast on tight turns approaching the comfort or steering authority limit
    (Route 2d Seg 9/10/39/44), and smoothly applies progressive braking on sharp/extreme curves
    (including tight <25 mph turns below CurveSpeedController's minimum speed floor). Requires >= 2
    consecutive horizon points to reject single-point vision noise.
    """
    if not (np.isfinite(v_ego) and np.isfinite(roll) and np.isfinite(a_cruise)) or v_ego < CRUISE_MIN_SPEED:
      self.cruise_cap = None
      self._shortfall_s = 0.0
      return None

    limit = self.max_lat_accel
    rough_frac = self.roughness_fraction
    eff_limit = limit * (1.0 - ROUGH_CURVE_REDUCTION_MAX * rough_frac)
    raw_cap: float | None = None
    consec_lift = 0
    consec_coast = 0
    consec_brake = 0
    consec_high_curv = 0
    best_lift_excess = 0.0
    best_coast_need = 0.0
    best_brake_need = 0.0
    best_high_curv = 0.0
    best_high_curv_lat = 0.0
    max_lat_demand = 0.0

    xs = model.position.x
    ts = model.position.t
    vs = model.velocity.x
    yrs = model.orientationRate.z
    for x, t, v, yaw_rate in zip(xs, ts, vs, yrs, strict=False):
      if t >= CRUISE_LOOKAHEAD_TIME:
        break
      if not (np.isfinite(x) and np.isfinite(v) and np.isfinite(yaw_rate)) or x < 0.0 or v < 3.0:
        consec_lift = consec_coast = consec_brake = consec_high_curv = 0
        continue
      curv = min(abs(yaw_rate) / v, CRUISE_MAX_CURVATURE)
      # Use pure kinematic lateral demand (100% left/right symmetric, consistent with v_safe=sqrt(limit/curv),
      # and immune to permanent windshield-mount roll offsets in vehicleParameters.roll; Route 2a Seg 4/5/8/13).
      lat_ego = curv * v_ego * v_ego
      lat_mod = abs(v * yaw_rate)
      lat_demand = max(lat_ego, lat_mod)
      if lat_demand > max_lat_demand:
        max_lat_demand = lat_demand

      # Banked interstate sweepers (<= 1.6 /km) allow full eff_limit comfort before lifting throttle
      # (prevents heavy-SUV false cruise dips at 70-75 mph on gentle 1.2-1.8 /km highway curves, Drive 3b Seg 33),
      # while tight suburban/backroad curves (>= 2.8 /km) keep progressive earlier lift/coast/brake thresholds.
      tight_blend = float(np.clip((curv - 0.0016) / (0.0028 - 0.0016), 0.0, 1.0))
      lift_lat = (1.00 - 0.27 * tight_blend) * eff_limit
      coast_lat = (1.14 - 0.30 * tight_blend) * eff_limit
      brake_lat = (1.30 - 0.22 * tight_blend) * eff_limit

      if not gas_override:
        if lat_demand >= lift_lat:
          consec_lift += 1
          if consec_lift >= 2:
            lift_frac = float(np.clip((lat_demand - lift_lat) / max(coast_lat - lift_lat, 0.05), 0.0, 1.0))
            best_lift_excess = max(best_lift_excess, lift_frac)
        else:
          consec_lift = 0

        if lat_demand >= coast_lat and curv > 1e-4:
          consec_coast += 1
          if consec_coast >= 2:
            v_safe = max(CRUISE_HAIRPIN_MIN_SPEED_MPS, math.sqrt(coast_lat / curv))
            if v_ego > v_safe:
              need = (v_safe * v_safe - v_ego * v_ego) / (2.0 * max(x, CRUISE_MIN_DIST_M))
              best_coast_need = min(best_coast_need, need)
        else:
          consec_coast = 0

        if lat_demand >= brake_lat and curv > 1e-4:
          consec_brake += 1
          if consec_brake >= 2:
            # Target comfortable cornering speed (0.90 * brake_lat) over >= 14 m horizon so braking
            # shaves excess overspeed smoothly without dropping 45 mph roads down to 20 mph.
            v_safe = max(CRUISE_HAIRPIN_MIN_SPEED_MPS, math.sqrt((0.90 * brake_lat) / curv))
            if v_ego > v_safe:
              need = (v_safe * v_safe - v_ego * v_ego) / (2.0 * max(x, CRUISE_MIN_DIST_M))
              best_brake_need = min(best_brake_need, need)
        else:
          consec_brake = 0

      if (v_ego >= CRUISE_HIGH_CURV_MIN_SPEED and curv >= CRUISE_HIGH_CURV_LO) or curv >= CRUISE_SHARP_CURV_START:
        consec_high_curv += 1
        if consec_high_curv >= 2:
          if not gas_override or curv >= CRUISE_SHARP_CURV_START:
            best_high_curv = max(best_high_curv, curv)
            best_high_curv_lat = max(best_high_curv_lat, lat_demand)
          if curv >= CRUISE_SHARP_CURV_START and v_ego >= CRUISE_HIGH_CURV_MIN_SPEED:
            # Tight 90-deg city corners & hairpins (>= 11.2 /km, <= 89 m radius): ease entry speed before
            # turn-in while respecting a realistic floor so we never crawl at 12-14 mph.
            v_floor = CRUISE_HAIRPIN_MIN_SPEED_MPS if curv >= 0.025 else CRUISE_SHARP_MIN_SPEED_MPS
            v_sharp = max(v_floor, math.sqrt(CRUISE_SHARP_CURV_LAT_A / curv))
            if v_ego > v_sharp:
              need = (v_sharp * v_sharp - v_ego * v_ego) / (2.0 * max(x, CRUISE_MIN_DIST_M))
              sharp_max_brake = float(np.interp(curv, [CRUISE_SHARP_CURV_START, 0.0160], [0.95, 1.25]))
              best_brake_need = min(best_brake_need, max(-sharp_max_brake, need))
      else:
        consec_high_curv = 0
    self.last_max_lat_demand = max_lat_demand

    if best_brake_need < -CRUISE_COAST_MAX:
      # Extreme / sharp curve: smooth progressive braking up to -CRUISE_MAX_BRAKE (-1.45 m/s^2)
      raw_cap = float(np.clip(best_brake_need, -CRUISE_MAX_BRAKE, -CRUISE_COAST_MAX))
    elif best_coast_need < -0.05 or best_brake_need < -0.05:
      # Harsher curve: lift throttle to true engine-off coast (-0.15..-0.50 m/s^2)
      raw_cap = float(np.clip(min(best_coast_need, best_brake_need, CRUISE_TRUE_COAST), -CRUISE_COAST_MAX, CRUISE_TRUE_COAST))
    elif best_lift_excess > 0.0:
      # Moderate curve approaching comfort/EPS limit: taper positive accel smoothly down to true coast (-0.15)
      raw_cap = float(0.25 - (0.25 - CRUISE_TRUE_COAST) * best_lift_excess)

    # High-curvature accel ceiling (Route 2d Seg 39: stops +1.60 m/s^2 mid-turn blast on >= 4.2 /km corners),
    # gated on real lateral demand (>= 0.98 m/s^2) for suburban bends (< 8.0 /km) so a car below the speed
    # limit at low lateral G (Route 2f Seg 33) can accelerate smoothly, while sharp >= 8.0 /km 90-deg turns
    # always hold coast instead of re-accelerating mid-apex once pre-slowed.
    is_sharp_curv = best_high_curv >= CRUISE_SHARP_CURV_START
    if best_high_curv >= CRUISE_HIGH_CURV_LO and (is_sharp_curv or best_high_curv_lat >= CRUISE_HIGH_CURV_MIN_LAT_A):
      hc_frac = float(np.clip((best_high_curv - CRUISE_HIGH_CURV_LO) / (CRUISE_HIGH_CURV_HI - CRUISE_HIGH_CURV_LO), 0.0, 1.0))
      hc_floor = (
        CRUISE_TRUE_COAST
        if ((is_sharp_curv and v_ego >= CRUISE_HIGH_CURV_MIN_SPEED) or best_high_curv_lat >= CRUISE_HIGH_CURV_COAST_LAT_A)
        else CRUISE_HIGH_CURV_HOLD_ACCEL
      )
      hc_cap = float(1.10 - (1.10 - hc_floor) * hc_frac)
      raw_cap = hc_cap if raw_cap is None else min(raw_cap, hc_cap)

    # Closed-loop steering-limit / curvature-shortfall coast guard: if the steering actuator is saturated
    # or falling short of desired curvature during a real turn, coast off throttle (and gently shave speed
    # if sustained) so lateral demand (curv * v^2) drops back inside steering authority.
    des_abs = abs(float(desired_curvature)) if np.isfinite(desired_curvature) else 0.0
    meas_abs = abs(float(measured_curvature)) if np.isfinite(measured_curvature) else 0.0
    if not steering_pressed and meas_abs >= 0.0065 and v_ego >= CRUISE_MIN_SPEED:
      # Positive-only exit throttle calm when the steering rack is still physically cranked into a tight
      # corner (>= 6.5 /km): prevents +1.7 m/s^2 full-throttle exit blasts before the wheel unwinds (zero braking).
      exit_cap = float(np.interp(meas_abs, [0.0065, 0.0105], [0.85, 0.35]))
      raw_cap = exit_cap if raw_cap is None else min(raw_cap, exit_cap)
    des_lat = des_abs * v_ego * v_ego
    shortfall = (
      not steering_pressed
      and v_ego >= STEER_SHORTFALL_MIN_SPEED
      and des_abs >= STEER_SHORTFALL_MIN_CURV
      and (
        bool(steer_limited)
        or (des_lat >= STEER_SHORTFALL_MIN_LAT_A and meas_abs < 0.88 * des_abs and (des_abs - meas_abs) >= 0.00025)
      )
    )
    if shortfall:
      self._shortfall_s += self.dt
    else:
      self._shortfall_s = max(0.0, self._shortfall_s - 2.0 * self.dt)
    # Require longer confirmation below 36 mph (16 m/s) to exceed 20 Hz CAN-FD truck actuator lag on
    # gentle 25 mph residential bends (Issue #24b) while keeping fast 0.15 s protection above 40 mph or on steer_limited.
    confirm_s = (
      STEER_SHORTFALL_CONFIRM_S
      if (bool(steer_limited) or v_ego >= 18.0)
      else float(np.interp(v_ego, [14.0, 18.0], [STEER_SHORTFALL_LOW_SPEED_CONFIRM_S, STEER_SHORTFALL_CONFIRM_S]))
    )
    if self._shortfall_s >= confirm_s:
      shave_ready = (
        (bool(steer_limited) and self._shortfall_s >= 0.30)
        or (meas_abs < 0.82 * des_abs and self._shortfall_s >= STEER_SHORTFALL_SHAVE_S)
      )
      sf_cap = -0.65 if (bool(steer_limited) and self._shortfall_s >= 0.30) else (-0.45 if shave_ready else -0.18)
      raw_cap = sf_cap if raw_cap is None else min(raw_cap, sf_cap)

    # Smoothly fade negative curve braking right above CRUISE_MIN_SPEED (12.3-15.7 mph) so accelerating
    # through a low-speed intersection turn never triggers an abrupt brake step at 12.4 mph (Route 2a Seg 9/13).
    if raw_cap is not None and raw_cap < 0.0 and v_ego < CRUISE_BRAKE_RAMP_END_SPEED:
      low_v_blend = float(np.clip((v_ego - CRUISE_MIN_SPEED) / (CRUISE_BRAKE_RAMP_END_SPEED - CRUISE_MIN_SPEED), 0.0, 1.0))
      raw_cap *= low_v_blend

    # Sustained severe road roughness (> 0.79 m/s^2 MAD, strictly above normal paved roads):
    # apply gentle coast-only cap (<= -0.22 m/s^2 above 25 mph) so broken/gravel surfaces ease off smoothly
    # across passive, CCD, and air suspensions without ever dragging on normal suburban asphalt.
    if rough_frac > ROUGH_COAST_START_FRAC and v_ego >= ROUGH_COAST_MIN_SPEED:
      rough_coast_f = float(np.clip((rough_frac - ROUGH_COAST_START_FRAC) / (1.0 - ROUGH_COAST_START_FRAC), 0.0, 1.0))
      rough_cap = -ROUGH_COAST_MAX_DECEL * rough_coast_f
      raw_cap = rough_cap if raw_cap is None else min(raw_cap, rough_cap)

    if manual_turn_coast:
      # Hard manual turn takeover (e.g., 90-deg right/left turn past EPS ceiling): let off the gas
      # to gentle zero-brake coast (-0.10 m/s^2) instead of slamming -1.0..-1.45 m/s^2 curve brakes.
      raw_cap = -0.10 if raw_cap is None else max(min(raw_cap, -0.10), -0.10)

    if raw_cap is None:
      if self.cruise_cap is None:
        return None
      # Smoothly release back toward current cruise acceleration once clear of the curve
      released = self.cruise_cap + CRUISE_RELEASE_JERK * self.dt
      if released >= max(a_cruise, 0.35):
        self.cruise_cap = None
        return None
      self.cruise_cap = released
      return self.cruise_cap

    # Seed from actual current a_cruise (never teleport from +1.1/+1.9 down to 0.35/0.0 in one 50 ms frame):
    # ease off positive throttle smoothly at CRUISE_LIFT_JERK, then ramp negative braking at CRUISE_BRAKE_JERK.
    prev = a_cruise if self.cruise_cap is None else self.cruise_cap
    down_jerk = CRUISE_LIFT_JERK if prev > 0.0 else CRUISE_BRAKE_JERK
    up_jerk = 4.5 if manual_turn_coast else CRUISE_RELEASE_JERK
    self.cruise_cap = float(np.clip(raw_cap, prev - down_jerk * self.dt, prev + up_jerk * self.dt))
    return self.cruise_cap
