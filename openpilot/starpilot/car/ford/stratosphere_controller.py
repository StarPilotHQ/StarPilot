"""Clean-sheet Stratosphere lateral controller for Ford & Lincoln angle-steering platforms.

Built directly around the empirically decoded Ford PSCM (FIH_LA_function) FOPDT +
Pure-Pursuit plant model (Drive 18 + Drive 19 100 Hz system-ID, n=624,619 frames, R^2=0.973):

    kappa_meas(s) = [1 / M_plant(v, |kappa|)] * [exp(-L(v)*s) / (tau(v)*s + 1)] * c1(s)

Inverting the physical plant directly on c1 (LatCtlPath_An_Actl, zero Panda safety changes) yields:

    c1(t) = M_eff(v, |kappa_cmd|) * [
        kappa_ref(t)
        + (kappa_model(t0 + L_res) - kappa_model(t0))        # exact dead-time advance exp(+L_res*s)
        + tau_eff * d(kappa_model)/dt(t0 + L_res)            # exact rack-pole cancellation (tau*s + 1)
        + u_straight_lead(t)                                 # quiet straightaway non-model phase-lead
        + u_Smith(t)                                         # post-ROC Filtered Smith Predictor trim
    ]

Architecture invariants:
- Zero legacy BluePilot CurvatureConditioner / AngleSmoother deadband / micro-trim baggage.
- Single unified FordPlatformModel registry across all 15 angle-steering Fords (CD6 100 Hz,
  CAN-FD BOF 20 Hz, CAN-FD SUV 20 Hz, C2/CD4 Classic 20 Hz) — new vehicle calibrations from
  Give Feedback Plant System-ID drop directly into PLATFORM_MODELS.
- Strict zero per-frame heap allocations in the 100 Hz / 20 Hz control path.
- Strict compliance with bluepilot_lateral/safety/ford.h (100 Hz CD6 & 20 Hz non-CD6),
  native pinion/yaw measurement bounds, Nexteer T3T6/CD6 EPS limits, and Galaxy Auto-Tune.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

from opendbc.bluepilot_lateral.core.lateral_curv_ext import LateralResult
from opendbc.bluepilot_lateral.core.values_ext import (
  ANGLE_GAIN_CAN,
  ANGLE_GAIN_CANFD_BOF,
  ANGLE_GAIN_CANFD_SUV,
  BP_ANGLE_LIMITS,
  LANE_CHANGE_FACTOR_BP,
  LANE_CHANGE_FACTOR_LOW,
)
from opendbc.bluepilot_lateral.host_types import MODEL_T_IDXS
from opendbc.bluepilot_lateral.params.manifest import default, value
from opendbc.car import DT_CTRL
from opendbc.car.ford.values import CarControllerParams, FordFlags
from openpilot.starpilot.car.ford.platform_constants import (
  ANGLE_GAIN_CANFD_BOF_CARS,
  ANGLE_GAIN_CANFD_SUV_CARS,
  ANGLE_GAIN_LINCOLN_AVIATOR_CARS,
  ANGLE_GAIN_MACH_E,
  ANGLE_GAIN_MACH_E_CARS,
  FORD_ANGLE_CARS,
  FORD_NEXTEER_T3T6_CD6_CARS,
)
from openpilot.starpilot.car.ford.aviator_autotune import AviatorAngleAutoTuner
from openpilot.starpilot.car.ford.aviator_nextgen_control import (
  AviatorPingPongDamper,
  AviatorPlantConfig,
  AviatorSmithPredictor,
  CANFD_BOF_PLANT_CONFIG,
  CANFD_SUV_PLANT_CONFIG,
  CAN_C2_PLANT_CONFIG,
  DEFAULT_AVIATOR_PLANT_CONFIG,
  _clip,
  _interp_1d,
  _interp_model_yaw_rate,
)

# Host negates path_angle before packing DBC [-0.5, 0.5235] rad -> keep internal bounds exact.
FORD_PATH_ANGLE_MIN = -0.5235
FORD_PATH_ANGLE_MAX = 0.5

_BASE_STEER_DT = CarControllerParams.STEER_STEP * DT_CTRL  # 20 Hz reference tick (0.05 s)
_PSCM_SAT_UNWIND_RATE = 0.02        # rad/20Hz-call (0.40 rad/s)
_STALL_GAP_MIN = 2.0 * CarControllerParams.CURVATURE_ERROR
_STALL_HOLD_S = 0.5
_STALL_COOLDOWN_S = 2.0
_STALL_MAX_BLIPS = 3
_STALL_PROGRESS_EPS = 0.00002
_PRESS_BLIP_MIN_S = 0.5
_CANFD_ATTEN_HOLD_S = 0.70
_CANFD_ATTEN_MIN_DES = 0.0008
_CANFD_ATTEN_MIN_GAP = 0.0006
_CANFD_ATTEN_MIN_DES_CANFD = 0.00055
_CANFD_ATTEN_MIN_GAP_CANFD = 0.00045
_BLIP_MAX_PATH_ANGLE = 0.10

# Shared speed schedules (uniform across all platforms: highway dampening strictly isolated > 41 mph)
_GAIN_SPEED_BP = (13.5, 26.82)
_DAMP_SPEED_BP = (18.5, 26.82)
_SOFT_ROC_SPEED_BP = (9.0, 10.0, 15.0, 25.0)
_SOFT_ROC_VALS = (0.055, 0.055, 0.0425, 0.009)
_EPS_AMPS_BP = (35.0, 60.0)
_EPS_AMPS_SCALE = (1.0, 0.5)
_EPS_TQ_BP = (0.0, 2.0, 4.0)

# Verified Nexteer T3T6/CD6 SteerReactnLimr 2D overrun envelope (Rte.c:1974-1985)
_EPS_SPEED_KPH_BP = (0.0, 40.0, 70.0, 100.0, 150.0, 200.0)
_EPS_HW_VEL_0NM = (80.0, 80.0, 80.0, 60.0, 30.0, 20.0)
_EPS_HW_VEL_2NM = (30.0, 20.0, 20.0, 15.0, 10.0, 10.0)
_EPS_HW_VEL_4NM = (20.0, 20.0, 20.0, 10.0, 5.0, 5.0)

# Decoded Ford PSCM Pure-Pursuit Lookahead half-distance tables M_eff(v, |kappa|) (meters)
#
# 1. Ford CD6 Classic CAN 100 Hz (Lincoln Aviator MK2 / Ford Explorer MK6):
# Multi-drive + Dec 25-27 874-mile road-trip 100 Hz system-ID (n > 75,000 clean curve/straight frames,
# R = 0.961-0.996 across 5.7-35.4 m/s):
#   5.7-12.1 m/s (13-27 mph): 22.8-24.5 m curve (measured 22.74-26.08 m)
#   15.8 m/s (35 mph):        18.2 m straight / 20.8 m curve (measured 20.86 m)
#   20.6 m/s (46 mph):        21.0 m straight / 24.5 m curve (measured 24.54 m, R=0.996)
#   24.5 m/s (55 mph):        23.0 m straight / 27.6 m curve (measured 22.86 m lo / 26.81-28.24 m hi)
#   27.5 m/s (62 mph):        26.3 m straight / 31.2 m curve (measured 26.33 m lo / 31.23-31.61 m hi)
#   32.0-35.4 m/s (72-79 mph): PSCM lookahead saturates gently at 29.6->30.4 m lo / 32.2->33.4 m hi
#                             (eliminates 72-80 mph linear-extrapolation over-gain & 0.67 Hz corner sawtooth).
_CD6_LOOKAHEAD_V_BP = (0.0, 2.0, 4.0, 6.0, 9.0, 12.0, 15.0, 17.5, 20.5, 24.5, 27.5, 32.0, 36.0, 45.0)
_CD6_LOOKAHEAD_LO_M = (0.0, 11.0, 19.5, 20.5, 20.0, 19.2, 18.2, 18.6, 21.6, 23.6, 26.8, 29.8, 30.5, 32.2)
_CD6_LOOKAHEAD_HI_M = (0.0, 11.0, 20.0, 25.0, 24.4, 23.4, 21.6, 21.8, 25.6, 28.6, 32.4, 33.0, 34.0, 36.4)
_CD6_LOOKAHEAD_V_MAX = 45.0
_CD6_LOOKAHEAD_LO_T_S = 0.715
_CD6_LOOKAHEAD_HI_T_S = 0.809
_CD6_CURV_SPEED_BP = (20.0, 25.0)
_CD6_CURV_LO_VALS = (0.00050, 0.00030)
_CD6_CURV_HI_VALS = (0.00110, 0.00080)
# Smooth symmetric filter on |kappa| feeding lookahead_m(): avoids cycle-to-cycle knee chatter
# without latching elevated curve gain M_hi across straightaway zero-crossings (Route 2a fix).
_LOOK_KAPPA_TAU_S = 0.20
# Stateless CD6 100 Hz soft-knee step-edge rounder (rad/tick at 100 Hz): passes tiny smooth
# micro-corrections (<= knee) at 1.000x zero lag, while spreading sudden 20 Hz modelV2 staircase
# curve steps smoothly across all five 10 ms ticks (crushing 4-10 Hz c1 step chatter without windup).
_CD6_STEP_KNEE_V_BP = (10.0, 20.0, 30.0)
_CD6_STEP_KNEE_VALS = (0.0010, 0.00060, 0.00045)
_CD6_STEP_KNEE_SLOPE = 0.22

# 2. Mustang Mach-E CAN-FD 20 Hz (GE1 LJ9C-14D003-GA):
# Calibrated directly from Issues #10 & #17 PlantSysId (n=3,000+, R^2=0.976-0.988) + Issue #2 62-min highway drive:
#   22 mph (10.0 m/s): 10.2 m gentle / 9.8 m sharp (Issue #17 measured 9.35 m @ 10.7 m/s; stops 10-20 mph EPS sat!)
#   32 mph (14.5 m/s): 17.6 m gentle / 17.8 m sharp (Issue #17 measured 18.1-18.7 m @ 13.9 m/s; eliminates 78.8% understeer!)
#   39 mph (17.5 m/s): 19.0 m gentle / 19.2 m sharp
#   65-72 mph (29-32 m/s): 0.92*v straight / 1.10*v highway curve (matches Issue #2 proven highway gain)
_MACHE_LOOKAHEAD_V_BP = (0.0, 2.0, 4.0, 6.0, 10.0, 14.5, 17.5, 21.0, 24.5, 29.0, 32.0)
_MACHE_LOOKAHEAD_LO_M = (0.0, 2.4, 4.8, 6.8, 10.2, 17.6, 19.0, 20.8, 22.8, 26.7, 29.44)
_MACHE_LOOKAHEAD_HI_M = (0.0, 2.4, 4.6, 6.5, 9.8, 17.8, 19.2, 22.0, 26.5, 31.9, 35.20)
_MACHE_LOOKAHEAD_LO_T_S = 0.92
_MACHE_LOOKAHEAD_HI_T_S = 1.10

# Stateless CAN-FD BOF 20 Hz soft-knee step-edge rounder (rad/tick at 20 Hz):
# Rounds sudden straightaway 20 Hz step spikes (<= 0.0028 /m, Issue #22) while bypassing active
# curve turn-in (>= 0.0028 /m) so curve entries stay 100% crisp and un-damped (Issue #27).
_CANFD_BOF_STEP_KNEE_V_BP = (10.0, 20.0, 30.0)
_CANFD_BOF_STEP_KNEE_VALS = (0.014, 0.0085, 0.0040)
_CANFD_BOF_STEP_KNEE_SLOPE = 0.65

# 3. CAN-FD Body-on-Frame Trucks & SUVs 20 Hz (F-150 / Lightning RL38-14D003-AA, Expedition, Navigator, Ranger):
# Calibrated directly from Issues #8, #12, #22, #27, #30 & #31 PlantSysId (n=8,000+, R^2=0.94-0.996):
#   23 mph (10.0 m/s): 9.9 m gentle / 10.8 m sharp (preserves Issue #8/#12 neighborhood anti-oversteer)
#   34 mph (15.0 m/s): 16.0 m gentle / 17.8 m sharp (measured 15.82 m low / 17.88 m mid-high)
#   40 mph (18.0 m/s): 17.8 m gentle / 19.8 m sharp (closes Issue #27 low/mid-speed curve understeer)
#   48 mph (21.5 m/s): 19.6 m gentle / 21.8 m sharp
#   54 mph (24.5 m/s): 20.6 m gentle / 23.3 m sharp (Issues #22/#30 measured 20.38-20.76 m straight / 22.3-23.7 m curve)
#   65-72 mph (29-32 m/s): 0.78*v straight / 0.84*v curve (Issues #30/#31 measured 22.40 m low / 23.55 m mid / 23.99 m high @ 28.6 m/s;
#                          removes +14-18% highway overgain on the fast 60 ms RL38 rack!)
_CANFD_BOF_LOOKAHEAD_V_BP = (0.0, 2.0, 4.0, 6.0, 10.0, 15.0, 18.0, 21.5, 24.5, 29.0, 32.0)
_CANFD_BOF_LOOKAHEAD_LO_M = (0.0, 2.4, 4.8, 6.7, 9.9, 16.0, 17.8, 19.6, 20.6, 22.62, 24.96)
_CANFD_BOF_LOOKAHEAD_HI_M = (0.0, 2.4, 5.0, 7.1, 10.8, 17.8, 19.8, 21.8, 23.3, 24.36, 26.88)
_CANFD_BOF_LOOKAHEAD_LO_T_S = 0.78
_CANFD_BOF_LOOKAHEAD_HI_T_S = 0.84

# Non-CD6 20 Hz smooth 3-point city/highway curvature breakpoints
_STD_LOW_CURV_BP = (0.0007, 0.0005)
_STD_MID_CURV_BP = (0.0025, 0.0014)
_STD_HIGH_CURV_BP = (0.0060, 0.0026)

ANGLE_SETTINGS = (
  ("low_speed_curv_factor", "FordLowSpeedFactor_ang"),
  ("high_speed_curv_factor", "FordHighSpeedFactor_ang"),
  ("user_dampening_factor", "FordHighSpeedDampening_ang"),
  ("lane_change_factor_high_ang", "lane_change_factor_high_ang"),
  ("enable_lane_positioning_ang", "enable_lane_positioning_ang"),
  ("custom_path_offset_ang", "custom_path_offset_ang"),
  ("lane_centering_strength_ang", "lane_centering_strength_ang"),
)
_AUTOTUNE_FEEL_KEYS = frozenset((
  "FordLowSpeedFactor_ang",
  "FordHighSpeedFactor_ang",
  "FordHighSpeedDampening_ang",
  "lane_change_factor_high_ang",
))


def c2_marginal_integral_eff(abs_kappa: float, k_lo: float, k_hi: float, val_lo: float, val_hi: float) -> float:
  """Return Phi(|k|) / |k| where Phi(|k|) = integral_0^|k| M_marg(u) du with C1 smoothstep M_marg(u).

  Guarantees:
    - d(k * eff)/dk == M_marg(|k|) strictly inside [min(val_lo, val_hi), max(val_lo, val_hi)]
      everywhere (eliminates the +k * dM/dk multiplicative product-rule gain cliff).
    - d^2(k * eff)/dk^2 == 0 continuously at both k_lo and k_hi (exact C2-smooth path angle).
  """
  if abs_kappa <= k_lo or abs_kappa <= 1e-9 or k_hi <= k_lo:
    return val_lo
  if abs_kappa < k_hi:
    dk = k_hi - k_lo
    t = (abs_kappa - k_lo) / dk
    phi = val_lo * abs_kappa + (val_hi - val_lo) * dk * 0.5 * t * t * t * (2.0 - t)
    return phi / abs_kappa
  phi = val_lo * k_lo + 0.5 * (val_lo + val_hi) * (k_hi - k_lo) + val_hi * (abs_kappa - k_hi)
  return phi / abs_kappa


def _eps_steer_reactn_roc_limit(
  v_ego: float,
  opposing_tq: float,
  lookahead_m: float,
  steer_ratio: float,
  wheelbase: float,
  steer_dt: float,
) -> float:
  """Max path_angle step (rad/call) staying strictly beneath Nexteer SteerReactnLimr wall."""
  v_kph = v_ego * 3.6
  vel_0 = _interp_1d(v_kph, _EPS_SPEED_KPH_BP, _EPS_HW_VEL_0NM)
  vel_2 = _interp_1d(v_kph, _EPS_SPEED_KPH_BP, _EPS_HW_VEL_2NM)
  vel_4 = _interp_1d(v_kph, _EPS_SPEED_KPH_BP, _EPS_HW_VEL_4NM)
  max_hw_vel_deg_s = max(5.0, _interp_1d(opposing_tq, _EPS_TQ_BP, (vel_0, vel_2, vel_4)))
  denom = max(steer_ratio * wheelbase, 10.0)
  max_kappa_rate = math.radians(max_hw_vel_deg_s) / denom
  min_step = 0.002 * (steer_dt / _BASE_STEER_DT)
  eff_lookahead = max(lookahead_m, max(v_ego, 1.0))
  return max(min_step, max_kappa_rate * eff_lookahead * steer_dt)


def _apply_angle_limits_scalar(
  apply_angle: float,
  apply_angle_last: float,
  v_ego: float,
  lat_active: bool,
  limits,
) -> float:
  """Zero-allocation scalar mirror of opendbc.car.lateral.apply_std_steer_angle_limits."""
  if not lat_active:
    return 0.0
  angle_up = _interp_1d(v_ego, limits.ANGLE_RATE_LIMIT_UP[0], limits.ANGLE_RATE_LIMIT_UP[1])
  angle_down = _interp_1d(v_ego, limits.ANGLE_RATE_LIMIT_DOWN[0], limits.ANGLE_RATE_LIMIT_DOWN[1])
  if apply_angle_last > 0.0:
    lo = apply_angle_last - angle_down
    hi = apply_angle_last + angle_up
  elif apply_angle_last < 0.0:
    lo = apply_angle_last - angle_up
    hi = apply_angle_last + angle_down
  else:
    lo = -angle_up
    hi = angle_up
  return _clip(_clip(apply_angle, lo, hi), -limits.STEER_ANGLE_MAX, limits.STEER_ANGLE_MAX)


@dataclass(frozen=True)
class FordPlatformModel:
  """Unified plant & calibration model for each Ford/Lincoln angle-steering platform family."""
  family: str
  is_cd6: bool
  steer_step: int
  plant_config: AviatorPlantConfig
  # Baseline high-speed gain (lowC_highV, highC_highV) for platforms without PlantSysId lookahead tables
  gain_low_c_high_v: float
  gain_high_c_high_v: float
  use_decoded_lookahead_table: bool = False
  lookahead_v_bp: tuple[float, ...] = ()
  lookahead_lo_m: tuple[float, ...] = ()
  lookahead_hi_m: tuple[float, ...] = ()
  lookahead_lo_t_s: float = 0.0
  lookahead_hi_t_s: float = 0.0
  # Exact FOPDT inverse feedforward tuning (dead-time advance + tau * dkappa_model/dt rack-pole cancellation)
  inv_entry_scale: float = 0.85        # city fraction of exact tau*dk/dt applied on curve entry (crisp turn-in)
  inv_entry_scale_hwy: float = 0.48    # highway fraction of tau*dk/dt (smooth zero-overshoot turn-in, no mid-curve jerk)
  inv_exit_scale: float = 0.45         # city softer exit shaping prevents opposite-lane overshoot
  inv_exit_scale_hwy: float = 0.28     # highway gentle exit shaping prevents mid-curve collapse
  inv_deadtime_scale: float = 0.85     # city fraction of residual dead-time advance (L_yaw - L_mpc)
  inv_deadtime_scale_hwy: float = 0.60 # highway fraction of residual dead-time advance
  inv_max_abs_kappa: float = 0.00085   # rad/m hard safety clamp on FOPDT inverse FF term
  inv_max_lat_accel: float = 0.22      # m/s^2 lateral-accel cap on FOPDT FF (prevents 65+ mph curve entry jerk)
  inv_deadzone_city: float = 0.00012   # rad/m straightaway noise floor (<= 19 m/s)
  inv_deadzone_hwy: float = 0.000055   # rad/m highway noise floor (>= 25 m/s)
  inv_lpf_city_s: float = 0.05
  inv_lpf_hwy_s: float = 0.085
  # Straightaway non-model LaneCentering residual phase-lead (strictly tapered to 0 on curves;
  # band-limited by 0.07-0.11 s pole so 20 Hz step ripples never amplify into ping-pong).
  straight_lead_tau_s: float = 0.025    # city net phase lead on quiet straights
  straight_lead_tau_hwy_s: float = 0.035 # highway net phase lead (gentle margin without curve-entry kicks)
  straight_pole_city_s: float = 0.07
  straight_pole_hwy_s: float = 0.11
  straight_lead_max_abs: float = 0.00020
  straight_lead_e2e_cap_s: float = 0.040
  straight_lead_accel_cap: float = 0.11

  def lookahead_m(
    self,
    v_ego: float,
    abs_kappa: float,
    *,
    low_speed_factor: float = 1.0,
    high_speed_factor: float = 1.0,
    dampening_factor: float = 1.0,
    sport_mode: bool = False,
  ) -> tuple[float, float, float, float]:
    """Return (lookahead_m, low_gain_eq, mid_gain_eq, high_gain_eq) for M_eff(v, |kappa|).

    Highway dampening is strictly isolated above 18.5 m/s (41 mph) on ALL platforms.
    """
    damp_scale = _interp_1d(v_ego, _DAMP_SPEED_BP, (1.0, dampening_factor))
    if self.is_cd6 and sport_mode:
      damp_scale *= 0.95  # Lincoln Excite / Sport firms EPS rack response -> 5% highway on-center calm

    if self.use_decoded_lookahead_table:
      v_bp = self.lookahead_v_bp or _CD6_LOOKAHEAD_V_BP
      lo_m_tbl = self.lookahead_lo_m or _CD6_LOOKAHEAD_LO_M
      hi_m_tbl = self.lookahead_hi_m or _CD6_LOOKAHEAD_HI_M
      v_max = v_bp[-1]
      lo_t_s = self.lookahead_lo_t_s if self.lookahead_lo_t_s > 0.0 else _CD6_LOOKAHEAD_LO_T_S
      hi_t_s = self.lookahead_hi_t_s if self.lookahead_hi_t_s > 0.0 else _CD6_LOOKAHEAD_HI_T_S
      hi_scale = _interp_1d(v_ego, _GAIN_SPEED_BP, (low_speed_factor, high_speed_factor))
      m_lo_base = ((lo_t_s * v_ego) if v_ego > v_max else _interp_1d(v_ego, v_bp, lo_m_tbl))
      m_hi_base = ((hi_t_s * v_ego) if v_ego > v_max else _interp_1d(v_ego, v_bp, hi_m_tbl))
      curv_lo = _interp_1d(v_ego, _CD6_CURV_SPEED_BP, _CD6_CURV_LO_VALS)
      curv_hi = _interp_1d(v_ego, _CD6_CURV_SPEED_BP, _CD6_CURV_HI_VALS)
      # Exact C2-smooth integral of marginal lookahead M_marg(u):
      #   M_marg(u) = m_lo for u <= curv_lo, smoothstep(3t^2-2t^3) to m_hi across [curv_lo, curv_hi],
      #   and m_hi for u >= curv_hi. Integrating Phi(k) = integral_0^k M_marg(u) du and returning
      #   look_m = Phi(k) / k mathematically guarantees d(k * look_m)/dk == M_marg(k) strictly inside
      #   [min(m_lo, m_hi), max(m_lo, m_hi)] everywhere — eliminating the +24-34% multiplicative
      #   product-rule gain cliff (k * dM/dk) that pumped steady-curve oscillations (Route 38).
      m_lo = m_lo_base * damp_scale
      m_hi = m_hi_base * hi_scale
      look_m = c2_marginal_integral_eff(abs_kappa, curv_lo, curv_hi, m_lo, m_hi)
      inv_v = (1.0 / v_ego) if v_ego > 0.5 else 1.0
      return look_m, m_lo * inv_v, m_lo * inv_v, m_hi * inv_v

    low_gain = _interp_1d(v_ego, _GAIN_SPEED_BP, (1.0, self.gain_low_c_high_v * damp_scale))
    hwy_high = self.gain_high_c_high_v * high_speed_factor
    high_gain = _interp_1d(v_ego, _GAIN_SPEED_BP, (1.30 * low_speed_factor, hwy_high))
    mid_gain = 0.5 * (low_gain + high_gain)
    k_lo = _interp_1d(v_ego, _GAIN_SPEED_BP, _STD_LOW_CURV_BP)
    k_hi = _interp_1d(v_ego, _GAIN_SPEED_BP, _STD_HIGH_CURV_BP)
    # Exact C2 smoothstep marginal-gain integral across [k_lo, k_hi] so CAN-FD SUVs (Escape MK4.5)
    # and Classic CAN C2/CD4 Fords (Escape MK4, Bronco Sport, Maverick, Focus, Edge, Mondeo) share
    # the identical zero-cliff, zero-kink C2 math as CD6, BOF trucks, and Mach-E.
    cf = c2_marginal_integral_eff(abs_kappa, k_lo, k_hi, low_gain, high_gain)
    return cf * v_ego, low_gain, mid_gain, high_gain


MODEL_CD6_100HZ = FordPlatformModel(
  family="cd6_100hz",
  is_cd6=True,
  steer_step=1,
  plant_config=DEFAULT_AVIATOR_PLANT_CONFIG,
  gain_low_c_high_v=0.93,
  gain_high_c_high_v=1.01,
  use_decoded_lookahead_table=True,
  lookahead_v_bp=_CD6_LOOKAHEAD_V_BP,
  lookahead_lo_m=_CD6_LOOKAHEAD_LO_M,
  lookahead_hi_m=_CD6_LOOKAHEAD_HI_M,
  lookahead_lo_t_s=_CD6_LOOKAHEAD_LO_T_S,
  lookahead_hi_t_s=_CD6_LOOKAHEAD_HI_T_S,
  inv_entry_scale=0.65,
  inv_entry_scale_hwy=0.36,
  inv_exit_scale=0.38,
  inv_exit_scale_hwy=0.30,
  inv_deadtime_scale=0.72,
  inv_deadtime_scale_hwy=0.48,
  inv_max_abs_kappa=0.00075,
  inv_max_lat_accel=0.17,
  inv_deadzone_city=0.00012,
  inv_deadzone_hwy=0.000045,
  inv_lpf_city_s=0.085,
  inv_lpf_hwy_s=0.150,
  # Route 27/29/32 100 Hz straightaway FOPDT fit: CD6 Nexteer PSCM slows its internal rack pole
  # on straightaways. Smooth 2nd-order C1 pole-zero cancellation (T_lead=0.18 s / tau_pole=0.13 s
  # suburban, 0.20 s / 0.15 s highway + 35 ms C1 second pole -> df/dt(0)=0, -40 dB/dec above 3 Hz)
  # keeps full 0.25 Hz highway weave margin while eliminating discrete wheel-jerk steps (Route 32).
  straight_lead_tau_s=0.18,
  straight_lead_tau_hwy_s=0.20,
  straight_pole_city_s=0.13,
  straight_pole_hwy_s=0.15,
  straight_lead_max_abs=0.00028,
  straight_lead_e2e_cap_s=0.13,
  straight_lead_accel_cap=0.18,
)

MODEL_CANFD_BOF_20HZ = FordPlatformModel(
  family="canfd_bof_20hz",
  is_cd6=False,
  steer_step=CarControllerParams.STEER_STEP,
  plant_config=CANFD_BOF_PLANT_CONFIG,
  gain_low_c_high_v=ANGLE_GAIN_CANFD_BOF[0],
  gain_high_c_high_v=ANGLE_GAIN_CANFD_BOF[1],
  use_decoded_lookahead_table=True,
  lookahead_v_bp=_CANFD_BOF_LOOKAHEAD_V_BP,
  lookahead_lo_m=_CANFD_BOF_LOOKAHEAD_LO_M,
  lookahead_hi_m=_CANFD_BOF_LOOKAHEAD_HI_M,
  lookahead_lo_t_s=_CANFD_BOF_LOOKAHEAD_LO_T_S,
  lookahead_hi_t_s=_CANFD_BOF_LOOKAHEAD_HI_T_S,
  inv_entry_scale=0.44,
  inv_entry_scale_hwy=0.24,
  inv_exit_scale=0.22,
  inv_exit_scale_hwy=0.18,
  inv_deadtime_scale=0.42,
  inv_deadtime_scale_hwy=0.22,
  inv_max_abs_kappa=0.00050,
  inv_max_lat_accel=0.17,
  inv_deadzone_city=0.00012,
  inv_deadzone_hwy=0.000080,
  inv_lpf_city_s=0.120,
  inv_lpf_hwy_s=0.145,
  # Issues #13, #22, #30, #31 & #32 PlantSysId (bestTau=60ms, residualLag=-66..-137ms):
  # Disable derivative straightaway lead on the fast 60 ms RL38 rack below highway speed so 20 Hz
  # vision/LC noise never amplifies into straightaway micro-adjustments (Issue #32).
  straight_lead_tau_s=0.0,
  straight_lead_tau_hwy_s=0.015,
  straight_pole_city_s=0.11,
  straight_pole_hwy_s=0.12,
  straight_lead_max_abs=0.00012,
  straight_lead_e2e_cap_s=0.0,
  straight_lead_accel_cap=0.07,
)

MODEL_CANFD_MACHE_20HZ = FordPlatformModel(
  family="canfd_mache_20hz",
  is_cd6=False,
  steer_step=CarControllerParams.STEER_STEP,
  plant_config=CANFD_SUV_PLANT_CONFIG,
  gain_low_c_high_v=ANGLE_GAIN_MACH_E[0],
  gain_high_c_high_v=ANGLE_GAIN_MACH_E[1],
  use_decoded_lookahead_table=True,
  lookahead_v_bp=_MACHE_LOOKAHEAD_V_BP,
  lookahead_lo_m=_MACHE_LOOKAHEAD_LO_M,
  lookahead_hi_m=_MACHE_LOOKAHEAD_HI_M,
  lookahead_lo_t_s=_MACHE_LOOKAHEAD_LO_T_S,
  lookahead_hi_t_s=_MACHE_LOOKAHEAD_HI_T_S,
  inv_entry_scale=0.50,
  inv_exit_scale=0.25,
  inv_deadtime_scale=0.50,
  inv_max_abs_kappa=0.00048,
  inv_deadzone_city=0.00012,
  inv_deadzone_hwy=0.000045,
  inv_lpf_city_s=0.095,
  inv_lpf_hwy_s=0.095,
  # Gentle continuous straightaway lead tuned for Mach-E's crisp GE1 rack (zero curve-exit kick)
  straight_lead_tau_s=0.055,
  straight_lead_tau_hwy_s=0.085,
  straight_pole_city_s=0.08,
  straight_pole_hwy_s=0.09,
  straight_lead_max_abs=0.00020,
  straight_lead_e2e_cap_s=0.040,
  straight_lead_accel_cap=0.10,
)

MODEL_CANFD_SUV_20HZ = FordPlatformModel(
  family="canfd_suv_20hz",
  is_cd6=False,
  steer_step=CarControllerParams.STEER_STEP,
  plant_config=CANFD_SUV_PLANT_CONFIG,
  gain_low_c_high_v=ANGLE_GAIN_CANFD_SUV[0],
  gain_high_c_high_v=ANGLE_GAIN_CANFD_SUV[1],
  use_decoded_lookahead_table=False,
  inv_entry_scale=0.85,
  inv_exit_scale=0.50,
  inv_deadtime_scale=0.85,
  inv_max_abs_kappa=0.00060,
  inv_deadzone_city=0.00012,
  inv_deadzone_hwy=0.000075,
  inv_lpf_city_s=0.095,
  inv_lpf_hwy_s=0.095,
  straight_lead_tau_s=0.060,
  straight_lead_tau_hwy_s=0.050,
  straight_pole_city_s=0.09,
  straight_pole_hwy_s=0.12,
  straight_lead_max_abs=0.00022,
  straight_lead_e2e_cap_s=0.045,
  straight_lead_accel_cap=0.11,
)

MODEL_CAN_C2_CD4_20HZ = FordPlatformModel(
  family="can_c2_cd4_20hz",
  is_cd6=False,
  steer_step=CarControllerParams.STEER_STEP,
  plant_config=CAN_C2_PLANT_CONFIG,
  gain_low_c_high_v=ANGLE_GAIN_CAN[0],
  gain_high_c_high_v=ANGLE_GAIN_CAN[1],
  use_decoded_lookahead_table=False,
  inv_entry_scale=0.65,
  inv_exit_scale=0.38,
  inv_deadtime_scale=0.65,
  inv_max_abs_kappa=0.00052,
  inv_deadzone_city=0.00012,
  inv_deadzone_hwy=0.000070,
  inv_lpf_city_s=0.095,
  inv_lpf_hwy_s=0.095,
  # Physics-scaled continuous straightaway pole cancellation for 20 Hz Classic CAN C2/CD4 racks
  # (55-vehicle Maverick/Escape/Bronco Sport System-ID: tau~120-140 ms yaw-frame, R^2=0.95-0.991).
  straight_lead_tau_s=0.085,
  straight_lead_tau_hwy_s=0.095,
  straight_pole_city_s=0.10,
  straight_pole_hwy_s=0.10,
  straight_lead_max_abs=0.00024,
  straight_lead_e2e_cap_s=0.060,
  straight_lead_accel_cap=0.12,
)


def platform_model_for(fingerprint: str) -> FordPlatformModel:
  """Return the unified FordPlatformModel for any angle-steering Ford/Lincoln fingerprint."""
  fp = str(fingerprint or "")
  if fp in ANGLE_GAIN_LINCOLN_AVIATOR_CARS:
    return MODEL_CD6_100HZ
  if fp in ANGLE_GAIN_CANFD_BOF_CARS:
    return MODEL_CANFD_BOF_20HZ
  if fp in ANGLE_GAIN_MACH_E_CARS:
    return MODEL_CANFD_MACHE_20HZ
  if fp in ANGLE_GAIN_CANFD_SUV_CARS:
    return MODEL_CANFD_SUV_20HZ
  return MODEL_CAN_C2_CD4_20HZ


class ExactFopdtInverseFF:
  """Exact causal FOPDT plant inverse feedforward using modelV2's smooth future trajectory.

  Separates the two physical plant lags explicitly:
  1. Dead-time advance:   d_dead = k_model(t0 + L_res) - k_model(t0)
  2. Rack-pole inversion: d_pole = tau_plant(v) * dk_model/dt(t0 + L_res)
     (evaluated via smooth central slope across modelV2.orientationRate.z so derivative noise is ~0!)
  3. Straightaway non-model residual lead: gentle pole-cancelled lead-lag ONLY when d_dead+d_pole
     is quiet (adds +9..+18 deg phase margin for LaneCentering on straights, never double-leads curves).
  """

  def __init__(self, dt: float, model: FordPlatformModel):
    self.dt = max(float(dt), 1e-3)
    self.model = model
    self.cfg = model.plant_config
    self._ff_lpf1: float = 0.0
    self._ff_lpf: float = 0.0
    self._lead_filt: float | None = None
    self._lead_out_lpf: float = 0.0
    self._road_kappa_dc: float | None = None
    self.last_dead_ff: float = 0.0
    self.last_pole_ff: float = 0.0
    self.last_total_ff: float = 0.0
    self.last_straight_lead: float = 0.0

  @property
  def is_reset(self) -> bool:
    return self._lead_filt is None and self._ff_lpf == 0.0 and self._ff_lpf1 == 0.0

  def clamp_state(self, admitted_kappa: float) -> None:
    """Prevent lead filter from accumulating backlog outside the admitted curvature envelope."""
    if self._lead_filt is not None and math.isfinite(admitted_kappa):
      self._lead_filt = float(admitted_kappa)

  def reset(self) -> None:
    self._ff_lpf1 = 0.0
    self._ff_lpf = 0.0
    self._lead_filt = None
    self._lead_out_lpf = 0.0
    self._road_kappa_dc = None
    self.last_dead_ff = 0.0
    self.last_pole_ff = 0.0
    self.last_total_ff = 0.0
    self.last_straight_lead = 0.0

  def road_curvature_for_damper(self, v_ego: float, yaw_rates: Any) -> float | None:
    """Return signed-DC + same-sign sustained horizon road curvature for straightaway anti-hunt gating."""
    if yaw_rates is None or len(yaw_rates) < 8 or not math.isfinite(v_ego) or v_ego < 5.0:
      return None
    inv_v = 1.0 / max(v_ego, 1.0)
    k0 = _interp_model_yaw_rate(self.cfg.preview_t0_s, yaw_rates) * inv_v
    k_mid = _interp_model_yaw_rate(0.45, yaw_rates) * inv_v
    k_road = _interp_model_yaw_rate(1.50, yaw_rates) * inv_v
    if not math.isfinite(k0):
      return None
    if self._road_kappa_dc is None:
      self._road_kappa_dc = k0
    else:
      alpha_rdc = self.dt / (2.5 + self.dt)
      self._road_kappa_dc += alpha_rdc * (k0 - self._road_kappa_dc)
    same_sign = math.isfinite(k_mid) and math.isfinite(k_road) and (k0 * k_mid > 0.0) and (k0 * k_road > 0.0)
    curve_now = min(abs(k0), abs(k_mid), abs(k_road)) if same_sign else 0.0
    return max(abs(self._road_kappa_dc), curve_now)

  def update(
    self,
    kappa_ref: float,
    v_ego: float,
    yaw_rates: Any,
    lateral_delay_s: float,
    *,
    bypass: bool = False,
    hunt_intensity: float = 0.0,
    curve_hunt_intensity: float = 0.0,
    lane_centering_enabled: bool = False,
    ff_scale: float = 1.0,
    inward_ff_scale: float = 1.0,
    road_k_damper: float | None = None,
    lane_change: bool = False,
  ) -> float:
    cfg = self.cfg
    m = self.model
    if bypass or not math.isfinite(kappa_ref) or not math.isfinite(v_ego) or v_ego < cfg.preview_min_speed_mps:
      self._ff_lpf1 = 0.0
      self._ff_lpf = 0.0
      self._lead_filt = float(kappa_ref) if math.isfinite(kappa_ref) else None
      self._lead_out_lpf = 0.0
      self.last_dead_ff = 0.0
      self.last_pole_ff = 0.0
      self.last_total_ff = 0.0
      self.last_straight_lead = 0.0
      return float(kappa_ref) if math.isfinite(kappa_ref) else 0.0

    # 1. Exact speed-scheduled plant dynamics (full yaw frame)
    nom_l = _interp_1d(v_ego, cfg.speed_bp_mps, cfg.dead_time_s)
    tau_plant = _interp_1d(v_ego, cfg.speed_bp_mps, cfg.tau_s)
    if math.isfinite(lateral_delay_s) and 0.15 <= lateral_delay_s <= 0.60:
      est_l = _clip(lateral_delay_s - tau_plant, nom_l - cfg.lagd_max_dev_s, nom_l + cfg.lagd_max_dev_s)
      l_plant = (1.0 - cfg.lagd_blend) * nom_l + cfg.lagd_blend * est_l
    else:
      l_plant = nom_l
    l_plant = _clip(l_plant, 0.10, 0.45)
    tau_plant = _clip(tau_plant, 0.06, 0.30)

    # 2. Exact FOPDT model-horizon inverse: exp(+L_res*s) * (tau_plant*s + 1)
    #    Skip spatial horizon preview during lane changes! During a lane change, modelV2's future
    #    horizon decays from k_now back toward the road curve (k_adv < k_now), so spatial preview
    #    has the OPPOSITE sign of the maneuver (fighting entry AND fighting counter-steer exit!).
    #    Instead, lane changes use temporal rack-pole lead (tau_plant * df/dt) computed in step 3 below.
    raw_ff = 0.0
    dead_ff = 0.0
    pole_ff = 0.0
    k_curve = 0.0
    if yaw_rates is not None and len(yaw_rates) >= 8:
      t0 = cfg.preview_t0_s
      hwy_boost = _interp_1d(v_ego, (21.0, 28.0), (0.0, 0.02))
      l_res = _clip(l_plant - cfg.mpc_compensated_delay_s + hwy_boost, 0.02, 0.18)
      t_eval = t0 + l_res
      inv_v = 1.0 / max(v_ego, 1.0)
      k_now = _interp_model_yaw_rate(t0, yaw_rates) * inv_v
      k_adv = _interp_model_yaw_rate(t_eval, yaw_rates) * inv_v
      # Smooth central difference on modelV2 horizon (dt_diff=0.18 s -> 0.36 s span) for silky jerk-free slope!
      dt_diff = 0.18
      t_lo = max(0.0, t_eval - dt_diff)
      t_hi = t_eval + dt_diff
      k_lo = _interp_model_yaw_rate(t_lo, yaw_rates) * inv_v
      k_hi = _interp_model_yaw_rate(t_hi, yaw_rates) * inv_v
      dk_dt = (k_hi - k_lo) / max(t_hi - t_lo, 1e-3)

      # During lane changes, reject spatial horizon preview whenever it opposes the lane-change
      # delta (kappa_ref - k_now), so S-curve horizon unwind never fights entry/exit; temporal
      # rack-pole lead in step 3 handles curved lane-change dynamics instead.
      lc_horizon_opposes = lane_change and ((k_adv - k_now) * (float(kappa_ref) - k_now) <= 0.0)

      # Speed-scheduled dead-time shift + rack-pole cancellation:
      # crisp turn-in on low-speed city corners (<= 29 mph), progressive taper across 29-54 mph so
      # 40 mph local roads avoid 0.30-0.45 Hz overgain, and smooth zero-overshoot highway turn-in.
      dead_scale = _interp_1d(v_ego, (13.0, 24.0), (m.inv_deadtime_scale, m.inv_deadtime_scale_hwy))
      entry_scale = _interp_1d(v_ego, (13.0, 24.0), (m.inv_entry_scale, m.inv_entry_scale_hwy))
      exit_scale = _interp_1d(v_ego, (13.0, 24.0), (m.inv_exit_scale, m.inv_exit_scale_hwy))
      dead_raw = 0.0 if lc_horizon_opposes else (k_adv - k_now) * dead_scale
      # Asymmetric entry vs exit shaping on rack-pole cancellation: explicitly detect curve unwind
      # (k_now != 0 returning toward 0) before the entry check so exiting a curve near k_adv ~ 0
      # never falsely triggers full entry_scale and kicks opposite into the curb (Issues #9 & #10).
      unwinding = abs(k_now) >= 0.0004 and (k_now * dk_dt < 0.0)
      entering = (not unwinding) and ((k_adv * dk_dt > 0.0) or (abs(k_now) < 0.0004 and abs(k_adv) > abs(k_now)))
      pole_scale = entry_scale if entering else exit_scale
      pole_raw = 0.0 if lc_horizon_opposes else tau_plant * dk_dt * pole_scale
      # Exit dead-time attenuation matches pole exit shaping for clean apex-to-straight transition
      if not entering:
        dead_raw *= (exit_scale / max(entry_scale, 1e-3))

      # Over-compensation guard for fast non-CD6 racks (e.g. CAN-FD Lightning / Mach-E):
      # liveDelayS includes ~80-100 ms camera/model pipeline overhead above the physical rack (l_plant + tau_plant),
      # so start tapering only above +0.08 s excess and reach 0.0 by +0.19 s (keeps curve turn-in FF active
      # at typical 0.30-0.364 s Lightning liveDelayS while still hitting 0.0 at lagd=0.42 s; Issues #12 & #27).
      if not m.is_cd6 and math.isfinite(lateral_delay_s) and lateral_delay_s > 0.0:
        overcomp_s = max(0.0, lateral_delay_s - (l_plant + tau_plant) - 0.08)
        if overcomp_s > 0.0:
          overcomp_scale = _clip(1.0 - overcomp_s / 0.11, 0.0, 1.0)
          dead_raw *= overcomp_scale
          pole_raw *= overcomp_scale

      # Smoothly gate FOPDT inverse FF by upcoming road curve magnitude.
      # Require far-horizon same-sign continuity (k_mid & k_far same sign, k_adv not opposing k_far)
      # above 11 m/s so transient straight-road oscillations (Route 2d Seg 45 where k_far is already
      # returning toward 0 or reversing) never get amplified by FOPDT kick, while genuine curve
      # entries (where k_mid & k_far build together in the same direction) keep 100% early turn-in FF.
      k_mid = _interp_model_yaw_rate(0.55, yaw_rates) * inv_v
      k_far = _interp_model_yaw_rate(0.95, yaw_rates) * inv_v
      k_any = max(abs(k_now), abs(k_adv), abs(k_hi), abs(k_far))
      k_sust_mid = min(abs(k_mid), abs(k_far)) if (k_mid * k_far > 0.0 and k_adv * k_far >= 0.0) else 0.0
      k_sust_hwy = min(abs(k_adv), abs(k_far)) if (k_adv * k_far > 0.0) else 0.0
      road_dc = abs(self._road_kappa_dc) if self._road_kappa_dc is not None else 0.0
      mid_gate_blend = _clip((v_ego - 11.0) / 4.0, 0.0, 1.0)
      hwy_gate_blend = _clip((v_ego - 19.0) / 4.0, 0.0, 1.0)
      k_sub = (1.0 - mid_gate_blend) * k_any + mid_gate_blend * max(k_sust_mid, road_dc)
      k_curve = (1.0 - hwy_gate_blend) * k_sub + hwy_gate_blend * max(k_sust_hwy, road_dc)
      # During active lane changes, near horizon (k_adv) turns into the target lane while far horizon
      # (k_far) is already counter-steering to straighten out (k_adv * k_far < 0). Gate on k_any instead
      # of same-sign far continuity so curved/highway lane changes keep crisp FOPDT lead & unwind!
      if lane_change:
        k_curve = max(k_any, road_dc)
      curve_lo = _interp_1d(v_ego, (19.0, 25.0), (0.00035, 0.00036))
      curve_hi = _interp_1d(v_ego, (19.0, 25.0), (0.00070, 0.00078))
      cg = _clip((k_curve - curve_lo) / max(curve_hi - curve_lo, 1e-6), 0.0, 1.0)
      curve_gate = cg * cg * (3.0 - 2.0 * cg)
      dead_raw *= curve_gate
      pole_raw *= curve_gate

      combined = dead_raw + pole_raw
      dz = _interp_1d(v_ego, (19.0, 25.0), (m.inv_deadzone_city, m.inv_deadzone_hwy))
      if abs(combined) <= dz:
        combined = 0.0
      else:
        combined = math.copysign(abs(combined) - dz, combined)

      # Taper FF smoothly to 0 near PSCM apex authority limit so we never push into saturation
      k_mag = max(abs(k_now), abs(k_adv), abs(kappa_ref))
      if k_mag > cfg.preview_apex_taper_lo:
        taper = _clip((cfg.preview_apex_taper_hi - k_mag) / max(cfg.preview_apex_taper_hi - cfg.preview_apex_taper_lo, 1e-6), 0.0, 1.0)
        combined *= taper
        dead_raw *= taper
        pole_raw *= taper

      # Lateral-accel bounded FF ceiling: unclipped on city turns, smooth jerk-free ceiling at 65+ mph,
      # and full counter-steer settle authority during brief active lane changes (Route 2e LC fix).
      lat_acc_cap = max(m.inv_max_lat_accel, 0.36) if lane_change else m.inv_max_lat_accel
      ff_cap = min(m.inv_max_abs_kappa, lat_acc_cap / max(v_ego * v_ego, 1.0))
      raw_ff = _clip(combined, -ff_cap, ff_cap)
      # Hard zero-crossing guard on curve exit: unwinding FF may straighten toward 0, never pull opposite.
      if unwinding:
        if k_now < 0.0 and (kappa_ref + raw_ff) > 0.0:
          raw_ff = max(0.0, -kappa_ref)
        elif k_now > 0.0 and (kappa_ref + raw_ff) < 0.0:
          raw_ff = min(0.0, -kappa_ref)
      scale_ff = _clip(float(ff_scale), 0.0, 1.0) if math.isfinite(ff_scale) else 1.0
      # During active steady-curve pumping (Route 38 Seg 22/32/55/58), taper derivative FF to 0
      # so it stops pumping energy into 0.25-0.40 Hz limit cycles (monotone entries stay 1.0).
      ch = _clip(float(curve_hunt_intensity), 0.0, 1.0) if math.isfinite(curve_hunt_intensity) else 0.0
      if not lane_change and ch > 0.0:
        scale_ff *= (1.0 - ch)
      # Taper ONLY inward/growing FF near EPS limits while keeping unwinding FF (straightening out of a
      # curve or settling a curved lane change) active so CD6 never suffers 0.36 s unwind lag/overshoot.
      in_scale = _clip(float(inward_ff_scale), 0.0, 1.0) if math.isfinite(inward_ff_scale) else 1.0
      if (not unwinding) or (lane_change and float(kappa_ref) * raw_ff > 0.0):
        scale_ff *= in_scale
      raw_ff *= scale_ff
      dead_ff = dead_raw * scale_ff
      pole_ff = pole_raw * scale_ff

    # Critically-damped 2nd-order S-curve LPF on FOPDT inverse FF: same low-frequency group delay
    # as a 1st-order LPF of lpf_tau, but C1-smooth zero initial slope (-40 dB/dec) eliminates
    # discrete 20 Hz modelV2 step jerks on corner turn-in ("robotic wheel snap" fix, Route 32).
    # During active lane changes, keep crisp city LPF so counter-steer settle reverses promptly.
    lpf_tau = m.inv_lpf_city_s if lane_change else _interp_1d(v_ego, (16.0, 24.0), (m.inv_lpf_city_s, m.inv_lpf_hwy_s))
    stage_tau = max(0.5 * lpf_tau, 1e-3)
    alpha_ff = self.dt / (stage_tau + self.dt)
    self._ff_lpf1 += alpha_ff * (raw_ff - self._ff_lpf1)
    self._ff_lpf += alpha_ff * (self._ff_lpf1 - self._ff_lpf)
    # Never leak a decaying inward LPF tail into an EPS-saturated direction (inward_ff_scale == 0.0).
    if math.isfinite(inward_ff_scale) and inward_ff_scale <= 0.0 and float(kappa_ref) * self._ff_lpf > 0.0:
      self._ff_lpf1 = 0.0
      self._ff_lpf = 0.0
    if abs(self._ff_lpf) < 1e-7 and abs(self._ff_lpf1) < 1e-7 and raw_ff == 0.0:
      self._ff_lpf1 = 0.0
      self._ff_lpf = 0.0

    # 3. Straightaway non-model residual lead AND lane-change temporal rack-pole lead.
    if self._lead_filt is None:
      self._lead_filt = float(kappa_ref)
    pole_tau = _interp_1d(v_ego, (16.0, 24.0), (m.straight_pole_city_s, m.straight_pole_hwy_s))
    alpha_p = self.dt / (max(pole_tau, 1e-3) + self.dt)
    prev_f = self._lead_filt
    filt = prev_f + alpha_p * (float(kappa_ref) - prev_f)
    df_dt = (filt - prev_f) / self.dt
    self._lead_filt = filt

    if lane_change:
      # Exact temporal rack-pole lead during lane changes: cancels CD6/PSCM steering lag on BOTH
      # lane-change initiation (df_dt into target lane) AND counter-steer settle (df_dt returning),
      # fading smoothly whenever agreeing spatial horizon FF is already active.
      lc_unwinding = abs(kappa_ref) >= 0.0004 and (kappa_ref * df_dt < 0.0)
      scale_lc = _clip(float(ff_scale), 0.0, 1.0) if math.isfinite(ff_scale) else 1.0
      if not lc_unwinding:
        in_scale = _clip(float(inward_ff_scale), 0.0, 1.0) if math.isfinite(inward_ff_scale) else 1.0
        scale_lc *= in_scale
      ff_act = _clip(abs(self._ff_lpf) / 0.00015, 0.0, 1.0)
      lc_cap = min(m.inv_max_abs_kappa, max(m.inv_max_lat_accel, 0.36) / max(v_ego * v_ego, 1.0))
      lead_blend = (1.0 - 0.45 * ff_act) if lc_unwinding else (1.0 - ff_act)
      lead_bonus = _clip(tau_plant * 0.85 * df_dt, -lc_cap, lc_cap) * scale_lc * lead_blend
      straight_out = float(kappa_ref) + lead_bonus
      self.last_dead_ff = dead_ff
      self.last_pole_ff = pole_ff + lead_bonus
      self.last_total_ff = lead_bonus + self._ff_lpf
      self.last_straight_lead = 0.0
      return straight_out + self._ff_lpf

    # Net derivative lead = speed-scheduled straightaway lead + anti-hunt phase-margin boost.
    # Gate strictly on road curvature (road_dc / road_k_damper) plus a generous command ceiling so
    # genuine curves stay 0.0 (zero curve-entry kick) while 0.40-0.80 /km straightaway ping-pong
    # waves keep full phase lead to break PSCM reversal lag early (Route 2a Seg 5/8/12/17 fix).
    h = _clip(float(hunt_intensity), 0.0, 1.0)
    ff_activity = _clip(abs(self._ff_lpf) / 0.00015, 0.0, 1.0)
    road_dc = abs(self._road_kappa_dc) if self._road_kappa_dc is not None else 0.0
    road_eff = max(road_dc, k_curve, abs(float(road_k_damper)) if road_k_damper is not None else 0.0)
    road_straight_gate = _clip((0.00075 - road_eff) / 0.00040, 0.0, 1.0)
    cmd_straight_gate = _clip((0.00180 - abs(float(kappa_ref))) / 0.00060, 0.0, 1.0)
    straight_gate = road_straight_gate * cmd_straight_gate
    lead_sched = _interp_1d(v_ego, (18.0, 25.0), (m.straight_lead_tau_s, m.straight_lead_tau_hwy_s))
    base_lead = (lead_sched if lane_centering_enabled else min(lead_sched, m.straight_lead_e2e_cap_s)) * (1.0 - ff_activity)
    # Taper anti-hunt derivative boost at freeway speeds (Route 2d Seg 30 / Route 32 Seg 19) so high-speed
    # reversals stay calm without kicking derivative spikes into the next half-cycle.
    extra_lead = cfg.damper_extra_lead_s * _interp_1d(v_ego, (20.0, 27.0), (1.0, 0.10))
    net_lead_tau = (base_lead + extra_lead * h) * straight_gate
    # Exact pole-cancelled lead: kappa_ref passes through with ZERO lag on large steps/evasive maneuvers,
    # while ONLY the extra straightaway derivative lead bonus is bounded by lateral accel & max_abs.
    scale_lead = _clip(float(ff_scale), 0.0, 1.0) if math.isfinite(ff_scale) else 1.0
    lead_cap = min(m.straight_lead_max_abs, m.straight_lead_accel_cap / max(v_ego * v_ego, 1.0))
    raw_lead_bonus = _clip(net_lead_tau * df_dt, -lead_cap, lead_cap) * scale_lead
    # On 100 Hz CD6, a 35 ms second pole gives C1-smooth zero initial slope on 20 Hz modelV2 steps
    # while keeping >99% phase margin at 0.2 Hz and decaying smoothly when straight_gate drops on
    # corner entry. 20 Hz CAN-FD/CAN platforms already step at 50 ms so keep zero added lag there.
    if self.dt <= 0.02:
      alpha_lo = self.dt / (0.035 + self.dt)
      self._lead_out_lpf += alpha_lo * (raw_lead_bonus - self._lead_out_lpf)
      if abs(self._lead_out_lpf) < 1e-7 and raw_lead_bonus == 0.0:
        self._lead_out_lpf = 0.0
      lead_bonus = self._lead_out_lpf
    else:
      self._lead_out_lpf = raw_lead_bonus
      lead_bonus = raw_lead_bonus
    straight_out = float(kappa_ref) + lead_bonus

    self.last_dead_ff = dead_ff
    self.last_pole_ff = pole_ff
    self.last_total_ff = self._ff_lpf
    self.last_straight_lead = lead_bonus
    return straight_out + self._ff_lpf


class StratosphereController:
  """Clean-sheet Ford/Lincoln angle-steering controller powered by exact FOPDT plant inversion."""

  def __init__(self, CP, inputs, shared):
    self.CP = CP
    fp = str(getattr(CP, "carFingerprint", ""))
    self.platform: FordPlatformModel = platform_model_for(fp)
    self._is_cd6: bool = self.platform.is_cd6
    self._is_canfd: bool = bool(int(getattr(CP, "flags", 0)) & int(FordFlags.CANFD))
    self._is_nexteer_eps: bool = fp in FORD_NEXTEER_T3T6_CD6_CARS
    self._supports_autotune: bool = fp in FORD_ANGLE_CARS

    self._steer_step: int = CarControllerParams.STEER_STEP
    self._steer_dt: float = self._steer_step * DT_CTRL
    self._cadence_scale: float = self._steer_dt / _BASE_STEER_DT
    self._stall_blip_frames: int = int(round(0.30 / self._steer_dt))
    self._recovery_ramp_frames: int = int(round(0.50 / self._steer_dt))
    self._angle_limits = BP_ANGLE_LIMITS

    # Core clean-sheet control stages
    self.damper = AviatorPingPongDamper(dt=self._steer_dt, config=self.platform.plant_config)
    self.fopdt_inverse = ExactFopdtInverseFF(dt=self._steer_dt, model=self.platform)
    self.smith = AviatorSmithPredictor(dt=self._steer_dt, config=self.platform.plant_config)

    # Online self-calibration (aligned to each platform's own FOPDT rack pole tau)
    self.autotuner = (
      AviatorAngleAutoTuner(is_cd6=self._is_cd6, rack_lpf_tau_s=self.platform.plant_config.tau_s[2])
      if self._supports_autotune else None
    )
    self._external_saved_sync: bool = False
    self._lane_centering_enabled: bool = False
    self._lane_center_offset_m: float = 0.0
    self._autotune_accum_dt: float = 0.0
    self._autotune_dirty: bool = False
    self._autotune_damper_active: bool = False
    self._autotune_road_curved: bool = False
    self._look_kappa_filt: float = 0.0
    self._pinion_cs_fault: bool = False

    # Host / BluePilotLateral interface state
    self.native_curvature_bounds: tuple[float, float] | None = None
    for attr, key in ANGLE_SETTINGS:
      setattr(self, attr, default(key))
    self.inputs = inputs
    self.shared = shared

    self.path_angle_gain_lowC_highV = self.platform.gain_low_c_high_v
    self.path_angle_gain_highC_highV = self.platform.gain_high_c_high_v
    self.low_gain_calc = 1.0
    self.mid_gain_calc = 1.0
    self.high_gain_calc = 1.0
    self.curvature_factor = 1.0
    self.lane_change = False

    self.bp_path_angle_gain_lowC_highV = 0.0
    self.bp_path_angle_gain_highC_highV = 0.0
    self.bp_low_speed_curv_factor = 0.0
    self.bp_high_speed_curv_factor = 0.0
    self.bp_path_angle_final = 0.0
    self.bp_kappa_cmd = 0.0
    self.bp_angle_rate_limited = False
    self.bp_curvature_rate_limited = False
    self.sim_curvature_last = 0.0
    self.angle_human_turn_active = False
    self._human_turn_release_hold = False
    self._fast_manual_turn_s = 0.0
    self.stall_blip_hold_s = 0.0
    self.stall_blip_frames_left = 0
    self.stall_blip_cooldown_s = 0.0
    self.stall_blip_count = 0
    self.stall_prev_measured_curv = 0.0
    self.press_timer_s = 0.0
    self._canfd_atten_hold_s = 0.0
    self._post_override_fade_s = 0.0
    self._lc_settle_s = 0.0
    self.angle_stall_blip_active = False
    self.recovery_ramp_frames_left = 0

    # Clean diagnostics
    self.last_lookahead_m: float = 0.0
    self.last_fopdt_ff: float = 0.0
    self.last_smith_trim: float = 0.0
    self.last_hunt_intensity: float = 0.0
    self.last_curve_hunt_intensity: float = 0.0

  def reset_control_state(self, measured: float = 0.0) -> None:
    self.damper.reset()
    self.fopdt_inverse.reset()
    self.smith.reset(measured if math.isfinite(measured) else 0.0)
    self.last_fopdt_ff = 0.0
    self.last_smith_trim = 0.0
    self.last_hunt_intensity = 0.0
    self.last_curve_hunt_intensity = 0.0
    self._post_override_fade_s = 0.0
    self._lc_settle_s = 0.0
    self._autotune_accum_dt = 0.0
    self._autotune_dirty = False
    self._autotune_damper_active = False
    self._autotune_road_curved = False
    self._look_kappa_filt = abs(measured) if math.isfinite(measured) else 0.0
    if self.autotuner is not None:
      self.autotuner.reset_episode()

  def update_angle_params(self, params):
    """Refresh user/AutoTune feel parameters and platform baseline gains."""
    saved: dict[str, float] = {}
    for attr, key in ANGLE_SETTINGS:
      if key in _AUTOTUNE_FEEL_KEYS:
        val = value(params, key) if params is not None else default(key)
        if self._supports_autotune:
          try:
            saved[key] = float(val)
          except (TypeError, ValueError):
            pass
        setattr(self, attr, val)
      else:
        setattr(self, attr, default(key))

    if self.autotuner is not None:
      if saved and not self._external_saved_sync:
        self.autotuner.sync_saved(saved)
      self.sync_autotuned_factors()

    self.path_angle_gain_lowC_highV = self.platform.gain_low_c_high_v
    self.path_angle_gain_highC_highV = self.platform.gain_high_c_high_v

  def sync_autotuned_factors(self) -> None:
    """Keep live AutoTune feel multipliers synchronized without reparsing static params."""
    if self.autotuner is not None and self.autotuner.enabled:
      self.low_speed_curv_factor = self.autotuner.get_factor("FordLowSpeedFactor_ang")
      self.high_speed_curv_factor = self.autotuner.get_factor("FordHighSpeedFactor_ang")
      self.user_dampening_factor = self.autotuner.get_factor("FordHighSpeedDampening_ang")
      self.lane_change_factor_high_ang = self.autotuner.get_factor("lane_change_factor_high_ang")

  def inputs_valid(self, CS, actuators):
    state = CS.out
    if (not state.canValid or state.canTimeout or state.vehicleSensorsInvalid or
        state.steerFaultTemporary or state.steerFaultPermanent):
      return False
    if not (math.isfinite(state.vEgoRaw) and state.vEgoRaw >= 0.0 and
            math.isfinite(state.steeringTorque) and math.isfinite(actuators.curvature)):
      return False
    measured = (
      -float(state.yawRate) / max(float(state.vEgoRaw), 0.1)
      if (self._is_cd6 and self._pinion_cs_fault)
      else self.inputs.get_current_curvature(CS)
    )
    if not math.isfinite(measured):
      return False
    if self.inputs.model is None or self.inputs.lp is None:
      return False
    if getattr(self.inputs, "bp_pinion_curvature_enabled", False) and not math.isfinite(state.steeringAngleDeg):
      return False
    return True

  def update_angle_strategy(self, CC, CS, actuators):
    v_ego = float(CS.out.vEgoRaw)
    desired_curvature = float(actuators.curvature)
    pinion_cs_fault = bool(self._is_cd6 and self._pinion_cs_fault)
    if pinion_cs_fault:
      current_curvature = -float(CS.out.yawRate) / max(v_ego, 0.1)
    else:
      current_curvature = float(self.inputs.get_current_curvature(CS))

    steering_responding = (
      (desired_curvature - current_curvature) * (current_curvature - self.stall_prev_measured_curv) > 0.0
      and abs(current_curvature - self.stall_prev_measured_curv) > _STALL_PROGRESS_EPS
    )
    self.stall_prev_measured_curv = current_curvature

    # Inactive or invalid: hard reset all internal states cleanly
    if not CC.latActive or not self.inputs_valid(CS, actuators):
      self.shared.path_angle_last = 0.0
      self.bp_path_angle_final = 0.0
      self.bp_kappa_cmd = current_curvature if math.isfinite(current_curvature) else 0.0
      self.sim_curvature_last = 0.0
      self.bp_angle_rate_limited = False
      self.bp_curvature_rate_limited = False
      self.shared.bp_curvature_deviation_limited = False
      self.shared.precision_type = 1
      self.angle_human_turn_active = False
      self._human_turn_release_hold = False
      self._fast_manual_turn_s = 0.0
      self.shared.human_turn_detector.reset()
      self.stall_blip_hold_s = 0.0
      self.stall_blip_frames_left = 0
      self.stall_blip_cooldown_s = 0.0
      self.stall_blip_count = 0
      self.press_timer_s = 0.0
      self._canfd_atten_hold_s = 0.0
      self.angle_stall_blip_active = False
      self.recovery_ramp_frames_left = 0
      self.reset_control_state(current_curvature)
      return LateralResult(0.0, 0.0, 0.0, 0.0, 0, 1, 0.0)

    # Human turn override detector (sustained driver press + large wheel angle -> mode 0 reset).
    # Also yield rapidly (0.15 s) on clear low/mid-speed hard manual turns (< 40 mph): blinker
    # matching turn direction past 35 deg OR active press past 75 deg (beyond Ford EPS's 0.02 /m
    # ceiling) so the driver never fights 3-4 Nm for 1.5-3.0 s on 90-deg turns (Drive 39 Seg 6/11).
    # Keep Mode 0 held through manual unwind until the wheel is back < 45 deg and driver releases
    # steering torque, then re-enter cleanly with Nexteer ramp_type=3.
    human_turn_raw = self.shared.human_turn_detector.update(
      True, CS.out.steeringPressed, CS.out.steeringAngleDeg,
    )
    ang_deg = float(CS.out.steeringAngleDeg)
    blinker_turn = (
      (bool(CS.out.leftBlinker) and ang_deg >= 35.0) or
      (bool(CS.out.rightBlinker) and ang_deg <= -35.0)
    )
    fast_turn_intent = bool(
      CS.out.steeringPressed and 0.0 <= v_ego < 18.0 and (blinker_turn or abs(ang_deg) >= 75.0)
    )
    if fast_turn_intent:
      self._fast_manual_turn_s += self._steer_dt
    else:
      self._fast_manual_turn_s = 0.0
    fast_manual_turn = self._fast_manual_turn_s >= 0.15
    if human_turn_raw or fast_manual_turn:
      self._human_turn_release_hold = True
    elif self._human_turn_release_hold:
      if not CS.out.steeringPressed and abs(float(CS.out.steeringTorque)) < 0.8 and abs(ang_deg) < 45.0:
        self._human_turn_release_hold = False
        if self._is_nexteer_eps:
          self.recovery_ramp_frames_left = self._recovery_ramp_frames
    human_turn = bool(human_turn_raw or fast_manual_turn or self._human_turn_release_hold)
    self.angle_human_turn_active = human_turn
    if human_turn:
      self.shared.path_angle_last = 0.0
      self.bp_path_angle_final = 0.0
      self.bp_kappa_cmd = current_curvature
      self.sim_curvature_last = current_curvature
      self.bp_angle_rate_limited = False
      self.bp_curvature_rate_limited = False
      self.shared.bp_curvature_deviation_limited = False
      self.stall_blip_hold_s = 0.0
      self.stall_blip_frames_left = 0
      self.stall_blip_cooldown_s = 0.0
      self.stall_blip_count = 0
      self.press_timer_s = 0.0
      self._canfd_atten_hold_s = 0.0
      self.angle_stall_blip_active = False
      self.recovery_ramp_frames_left = 0
      self.reset_control_state(current_curvature)
      return LateralResult(0.0, 0.0, 0.0, 0.0, 0, 1, 0.0)

    # Proactive CAN-FD hand-off blip (mirrors BluePilot LateralAngleExt):
    # Sustaining a sub-45-deg press or LimitWithDriverActive (pscm_lim == 3) puts CAN-FD PSCMs
    # (e.g. F-150 Lightning RL38, Mach-E) into silent post-override attenuation where LatCtlSte_D_Stat
    # remains Active (2) while honoring ~0-0.5x of path_angle. Sending one 300 ms Mode-0 pulse on
    # release while straight resets PSCM authority before straightaway lane drift can develop.
    pscm_lim_pre = int(getattr(CS, "lat_ctl_lim_stat", 0))
    canfd_driver_hold = bool(
      CS.out.steeringPressed or (self._is_canfd and pscm_lim_pre == 3 and abs(float(CS.out.steeringTorque)) > 0.35)
    )
    if self._is_canfd:
      if canfd_driver_hold:
        self.press_timer_s += self._steer_dt
      else:
        if (self.press_timer_s >= _PRESS_BLIP_MIN_S and self.stall_blip_cooldown_s <= 0.0
            and self.stall_blip_frames_left <= 0
            and abs(self.shared.path_angle_last) < _BLIP_MAX_PATH_ANGLE):
          self.stall_blip_frames_left = self._stall_blip_frames
        self.press_timer_s = 0.0
    else:
      self.press_timer_s = 0.0

    # Active closed-loop stall / RampOut recovery blip (300 ms mode-0 reset -> ramp_type=3 re-entry)
    if self.stall_blip_frames_left > 0:
      self.stall_blip_frames_left -= 1
      self.angle_stall_blip_active = True
      if self.stall_blip_frames_left == 0:
        self.stall_blip_cooldown_s = _STALL_COOLDOWN_S
        if self._is_nexteer_eps:
          self.recovery_ramp_frames_left = self._recovery_ramp_frames
      self.shared.path_angle_last = 0.0
      self.bp_path_angle_final = 0.0
      self.bp_kappa_cmd = current_curvature
      self.sim_curvature_last = current_curvature
      self.bp_angle_rate_limited = False
      self.bp_curvature_rate_limited = False
      self.shared.bp_curvature_deviation_limited = False
      self.reset_control_state(current_curvature)
      return LateralResult(0.0, 0.0, 0.0, 0.0, 0, 1, 0.0)
    self.angle_stall_blip_active = False

    # 1. Lane change detection (preserve 100% of road curvature; scale ONLY lane-change delta)
    #    Keep a 1.5 s post-LC settle window after laneChangeState returns to off so CD6's counter-steer
    #    settle into the target lane finishes crisply without overshooting the far lane edge (Route 2e).
    if self.inputs.model is not None:
      lc_state = self.inputs.model.meta.laneChangeState
      self.lane_change = lc_state in (1, 2, 3)
    else:
      self.lane_change = False
    if self.lane_change:
      self._lc_settle_s = 1.50
    elif self._lc_settle_s > 0.0:
      self._lc_settle_s = max(0.0, self._lc_settle_s - self._steer_dt)
    lc_settle_active = bool(self.lane_change or self._lc_settle_s > 0.0)
    self.shared.precision_type = 1

    pscm_lim = int(getattr(CS, "lat_ctl_lim_stat", 0))
    dbc_sat = abs(self.shared.path_angle_last) >= 0.45
    # Only LimitReached (2) or DBC ceiling is hard saturation; never classify LimitWithDriverActive (3) as hard sat.
    in_hard_sat = pscm_lim == 2 or dbc_sat

    # 2. Extract modelV2 horizon once (zero-alloc read)
    yaw_rates = (
      self.inputs.model.orientationRate.z
      if (self.inputs.model is not None and hasattr(self.inputs.model, "orientationRate"))
      else None
    )
    lat_delay = float(getattr(self.inputs, "lateral_delay", 0.0))

    # 3. Lane-change delta scaling (handles straight roads, same-sign curves, AND opposite-sign curves)
    kappa_ref = desired_curvature
    if self.lane_change and self.inputs.model is not None:
      lc_dir = self.inputs.model.meta.laneChangeDirection
      lc_factor = _interp_1d(v_ego, LANE_CHANGE_FACTOR_BP, (1.0, self.lane_change_factor_high_ang))
      turning_into_lc = (lc_dir == 1 and desired_curvature < 0.0) or (lc_dir == 2 and desired_curvature > 0.0)
      has_road_k = yaw_rates is not None and len(yaw_rates) > 0 and v_ego > 5.0
      road_k = (float(yaw_rates[0]) / v_ego) if has_road_k else 0.0
      lc_delta = desired_curvature - road_k
      delta_into_lc = has_road_k and ((lc_dir == 1 and lc_delta < 0.0) or (lc_dir == 2 and lc_delta > 0.0))
      if lc_factor >= 1.0:
        if turning_into_lc:
          kappa_ref = desired_curvature * lc_factor
        elif delta_into_lc:
          # Changing lanes against a curve (e.g., left LC on a right curve where desired stays > 0):
          # boost only the lane-change delta relative to the curve so curved lane changes stay crisp.
          kappa_ref = road_k + lc_delta * lc_factor
      elif turning_into_lc:
        if has_road_k:
          if road_k * desired_curvature > 0.0 and abs(desired_curvature) > abs(road_k):
            kappa_ref = road_k + (desired_curvature - road_k) * lc_factor
          elif road_k * desired_curvature <= 0.0:
            kappa_ref = desired_curvature * lc_factor
        else:
          kappa_ref = desired_curvature * lc_factor

    # 4. Stage 1: Straightaway Anti-Hunt Damper (road-curvature-aware, DC-preserving, 0 on curves & LCs)
    damper_bypass = bool(CS.out.steeringPressed or lc_settle_active or in_hard_sat or pscm_lim >= 1)
    # Keep FOPDT model-horizon inverse active during lane changes and approaching EPS limits:
    # taper inward FF cleanly near EPS walls (0.55x at lim=1, 0.0x at lim=2/hard-sat) while preserving
    # unwinding FF so curved lane changes and tight corners exit crisply without 0.36 s lag/overshoot.
    ff_bypass = bool(CS.out.steeringPressed)
    inward_ff_scale = 0.0 if in_hard_sat else (0.55 if pscm_lim == 1 else 1.0)
    if CS.out.steeringPressed:
      self.smith.reset(current_curvature)
      self._post_override_fade_s = 0.60
    elif self._post_override_fade_s > 0.0:
      self._post_override_fade_s = max(0.0, self._post_override_fade_s - self._steer_dt)
    ff_release_scale = 1.0 - (self._post_override_fade_s / 0.60)
    road_k_damper = self.fopdt_inverse.road_curvature_for_damper(v_ego, yaw_rates)
    kappa_damped = self.damper.update(kappa_ref, v_ego, road_k_damper, enabled=(not damper_bypass))
    hunt_intensity = self.damper.hunt_intensity
    curve_hunt_intensity = self.damper.curve_hunt_intensity
    self.last_hunt_intensity = hunt_intensity
    self.last_curve_hunt_intensity = curve_hunt_intensity

    # 5. Stage 2: Exact FOPDT Model-Horizon Inverse Feedforward (exp(+L_res*s) * (tau*s + 1))
    kappa_ff = self.fopdt_inverse.update(
      kappa_damped, v_ego, yaw_rates, lat_delay,
      bypass=ff_bypass,
      hunt_intensity=hunt_intensity,
      curve_hunt_intensity=curve_hunt_intensity,
      lane_centering_enabled=self._lane_centering_enabled,
      ff_scale=ff_release_scale,
      inward_ff_scale=inward_ff_scale,
      road_k_damper=road_k_damper,
      lane_change=lc_settle_active,
    )
    self.last_fopdt_ff = self.fopdt_inverse.last_total_ff

    # 6. Native curvature error envelope & Panda pinion/yaw bounds (mirrors ford.h exactly: v_ego > 9 m/s)
    pre_clip = kappa_ff
    kappa_cmd = kappa_ff
    if v_ego > 9.0:
      kappa_cmd = _clip(
        kappa_cmd,
        current_curvature - CarControllerParams.CURVATURE_ERROR,
        current_curvature + CarControllerParams.CURVATURE_ERROR,
      )
    if self.native_curvature_bounds is not None:
      n_low, n_high = self.native_curvature_bounds
      kappa_cmd = _clip(kappa_cmd, n_low, n_high)
    self.shared.bp_curvature_deviation_limited = bool(abs(kappa_cmd - pre_clip) > 1e-9)
    if self.shared.bp_curvature_deviation_limited:
      self.fopdt_inverse.clamp_state(kappa_cmd)

    # 7. Nexteer T3T6/CD6 EPS health & thermal/voltage derate detection
    chassis_drive_mode = int(getattr(CS, "chassis_drive_mode", 0)) if self._is_cd6 else 0
    sport_mode = bool(self._is_cd6 and chassis_drive_mode in (3, 4))
    eps_mod_stat = int(getattr(CS, "eps_module_stat", 2)) if self._is_nexteer_eps else 2
    eps_volt = float(getattr(CS, "eps_voltage_v", 0.0)) if self._is_nexteer_eps else 0.0
    eps_derated = bool(
      self._is_nexteer_eps
      and (eps_mod_stat == 1 or (6.5 <= eps_volt < 11.2) or bool(getattr(CS, "la_act_deny", False)))
    )
    eps_amps = abs(float(getattr(CS, "eps_current_amps", 0.0))) if self._is_nexteer_eps else 0.0

    # 8. Stage 3: Post-ROC Sensor-Aligned Filtered Smith Predictor (closes plant-model mismatch only)
    # Multi-vehicle CAN-FD System-ID (61 cars, R^2=0.95-0.996): 0x3D6 LatCtl_D2_Rq can read active while
    # 0x3CC LatCtlSte_D_Stat is still 0/1/3/4 (standby/ramp-out/denied). Gate Smith Predictor & Auto-Tune
    # strictly on PSCM-confirmed ContLatCtrl (ste == 2) whenever CAN-FD 0x3CC telemetry is live.
    lat_tel_seen = bool(getattr(CS, "lat_ctl_telemetry_seen", False))
    lat_ste_stat = int(getattr(CS, "lat_ctl_ste_stat", 0)) if lat_tel_seen else 0
    canfd_pscm_inactive = bool(self._is_canfd and lat_tel_seen and lat_ste_stat != 2)
    eps_amps_clean_lim = 50.0 if self.platform.family == "canfd_bof_20hz" else 30.0
    pscm_lim_clean = (pscm_lim <= 1) if self.platform.family == "canfd_bof_20hz" else (pscm_lim == 0)
    trim_clean = (
      not CS.out.steeringPressed
      and not self.lane_change
      and pscm_lim_clean
      and not in_hard_sat
      and not eps_derated
      and not canfd_pscm_inactive
      and not pinion_cs_fault
      and not self.shared.bp_curvature_deviation_limited
      and not self.bp_angle_rate_limited
      and abs(float(CS.out.steeringTorque)) < 1.0
      and (eps_amps < eps_amps_clean_lim or eps_amps >= 135.0)
    )
    pinion_fb = bool(getattr(self.inputs, "bp_pinion_curvature_enabled", False) and not pinion_cs_fault)
    smith_trim = self.smith.update(
      kappa_cmd, current_curvature, v_ego, lat_delay,
      clean=trim_clean, road_kappa_max=road_k_damper, pinion_feedback=pinion_fb,
      curve_hunt_intensity=curve_hunt_intensity,
    )
    self.last_smith_trim = smith_trim

    # 9. Exact C2-Smooth Pure-Pursuit Lookahead Integral Inverse: c1 = sign(u) * Phi(|u|)
    #    Evaluating lookahead_m() directly at |kappa_total| eliminates BOTH the old 200 ms filter
    #    phase lag and the multiplicative product-rule mid-curve gain cliff (d(c1)/du == M_marg(|u|)).
    kappa_total = kappa_cmd + smith_trim
    self._look_kappa_filt = abs(kappa_total)
    lookahead_m, low_g, mid_g, high_g = self.platform.lookahead_m(
      v_ego, self._look_kappa_filt,
      low_speed_factor=self.low_speed_curv_factor,
      high_speed_factor=self.high_speed_curv_factor,
      dampening_factor=self.user_dampening_factor,
      sport_mode=sport_mode,
    )
    self.low_gain_calc = low_g
    self.mid_gain_calc = mid_g
    self.high_gain_calc = high_g
    self.curvature_factor = (lookahead_m / v_ego) if v_ego > 0.5 else 1.0
    self.last_lookahead_m = lookahead_m

    # 10. Exact Plant-Inverse c1 command: Phi(|kappa_total|) * sign(kappa_total)
    path_angle = kappa_total * lookahead_m

    # 11. PSCM Authority Saturation Unwind & DBC Range Bounds
    # Only clamp magnitude growth / rate-limit unwind during genuine high-angle saturation (|last_pa| >= 0.15 rad):
    # never freeze straightaway corrections (last_pa ~ 0), never treat LimitWithDriverActive (pscm_lim == 3) as
    # hard saturation, and never trap an opposite-sign corrective turn back toward lane center.
    sat_unwind = _PSCM_SAT_UNWIND_RATE * self._cadence_scale
    last_pa = self.shared.path_angle_last
    last_mag = abs(last_pa)
    same_sign = (path_angle * last_pa) > 0.0
    if in_hard_sat and last_mag >= 0.15:
      if same_sign:
        curr_mag = abs(path_angle)
        if curr_mag > last_mag:
          path_angle = last_pa
        elif last_mag - curr_mag > sat_unwind:
          lim_mag = last_mag - sat_unwind
          path_angle = float(lim_mag if last_pa >= 0.0 else -lim_mag)
      elif last_mag > sat_unwind:
        lim_mag = last_mag - sat_unwind
        path_angle = float(lim_mag if last_pa >= 0.0 else -lim_mag)
    elif pscm_lim == 1 and self._is_cd6 and last_mag >= 0.15 and same_sign:
      path_angle = _clip(path_angle, -last_mag, last_mag)

    path_angle = min(FORD_PATH_ANGLE_MAX, max(FORD_PATH_ANGLE_MIN, path_angle))

    # 12. Stateless soft-knee step-edge rounder (CD6 100 Hz & CAN-FD BOF 20 Hz fast-rack trucks):
    #     Leaves normal smooth ramps & micro-corrections (<= pa_knee) at 1.000x ZERO lag
    #     (100% phase margin at 0.25 Hz weave & crisp 90-deg turns) while rounding off sudden
    #     20 Hz modelV2 staircase step spikes above pa_knee cleanly without momentum overshoot
    #     + Panda-safe Soft ROC & Nexteer EPS Current/Thermal/SteerReactnLimr Guards.
    if not CS.out.steeringPressed and not in_hard_sat and not lc_settle_active:
      if self._is_cd6:
        pa_delta = path_angle - self.shared.path_angle_last
        pa_knee = _interp_1d(v_ego, _CD6_STEP_KNEE_V_BP, _CD6_STEP_KNEE_VALS) * (self._steer_dt / 0.01)
        if abs(pa_delta) > pa_knee:
          path_angle = self.shared.path_angle_last + math.copysign(
            pa_knee + _CD6_STEP_KNEE_SLOPE * (abs(pa_delta) - pa_knee), pa_delta
          )
      elif self.platform.family == "canfd_bof_20hz":
        # Bypass step-edge rounder when actively turning into a genuine curve so curve entries stay crisp (Issue #27).
        pa_delta = path_angle - self.shared.path_angle_last
        entering_curve = (abs(kappa_cmd) >= 0.0028 and abs(path_angle) > abs(self.shared.path_angle_last))
        if not entering_curve:
          pa_knee = _interp_1d(v_ego, _CANFD_BOF_STEP_KNEE_V_BP, _CANFD_BOF_STEP_KNEE_VALS)
          if abs(pa_delta) > pa_knee:
            path_angle = self.shared.path_angle_last + math.copysign(
              pa_knee + _CANFD_BOF_STEP_KNEE_SLOPE * (abs(pa_delta) - pa_knee), pa_delta
            )

    soft_roc = _interp_1d(v_ego, _SOFT_ROC_SPEED_BP, _SOFT_ROC_VALS) * self._cadence_scale
    if self._is_cd6 and chassis_drive_mode in (7, 8, 9):
      soft_roc *= 0.92
    if self._is_nexteer_eps:
      if eps_derated:
        soft_roc *= 0.75
      amps_bp = (55.0, 85.0) if self.platform.family == "canfd_bof_20hz" else _EPS_AMPS_BP
      if amps_bp[0] < eps_amps < 135.0:
        soft_roc *= _interp_1d(eps_amps, amps_bp, _EPS_AMPS_SCALE)
      delta_req = path_angle - self.shared.path_angle_last
      opposing_tq = (
        max(0.0, math.copysign(1.0, delta_req) * float(CS.out.steeringTorque))
        if abs(delta_req) > 1e-6 else 0.0
      )
      if opposing_tq > 0.5 or pscm_lim == 3:
        sr = float(getattr(self.CP, "steerRatio", 16.8))
        wb = float(getattr(self.CP, "wheelbase", 3.025))
        soft_roc = min(soft_roc, _eps_steer_reactn_roc_limit(
          v_ego, max(opposing_tq, 2.0 if pscm_lim == 3 else 0.0), lookahead_m, sr, wb, self._steer_dt,
        ))
    pre_roc = path_angle
    path_angle = _clip(path_angle, self.shared.path_angle_last - soft_roc, self.shared.path_angle_last + soft_roc)
    self.bp_angle_rate_limited = bool(abs(path_angle - pre_roc) > 1e-9)

    # 13. Post-ROC exact anti-windup feedback into Smith internal plant model
    realized_kappa = (path_angle / lookahead_m) if lookahead_m > 0.1 else kappa_cmd
    self.smith.record_applied(realized_kappa)

    # 14. Telemetry, shadow curvature, and curvature-equivalent ROC simulation
    self.bp_path_angle_gain_lowC_highV = self.path_angle_gain_lowC_highV
    self.bp_path_angle_gain_highC_highV = self.path_angle_gain_highC_highV
    self.bp_low_speed_curv_factor = self.low_speed_curv_factor
    self.bp_high_speed_curv_factor = self.high_speed_curv_factor
    self.shared.path_angle_last = path_angle
    self.bp_path_angle_final = path_angle
    # Shadow curvature follows driver during active press so Panda deviation band tracks the wheel.
    self.bp_kappa_cmd = current_curvature if CS.out.steeringPressed else kappa_cmd

    equiv_curv_rl = _apply_angle_limits_scalar(kappa_cmd, self.sim_curvature_last, v_ego, CC.latActive, self._angle_limits)
    self.bp_curvature_rate_limited = bool(abs(equiv_curv_rl - kappa_cmd) > 1e-9)
    self.sim_curvature_last = equiv_curv_rl

    # 15. Closed-loop 0x417 / 0x3CC RampOut & deadlock stall detector
    self.stall_blip_cooldown_s = max(0.0, self.stall_blip_cooldown_s - self._steer_dt)
    eps_ramp_out = (self._is_nexteer_eps or self._is_canfd) and lat_ste_stat == 3
    stall_gap = desired_curvature - current_curvature
    stalled = (
      not CS.out.steeringPressed and not self.lane_change and v_ego > 9.0
      and ((abs(stall_gap) > _STALL_GAP_MIN and abs(desired_curvature) > abs(current_curvature))
           or eps_ramp_out)
    )
    if stalled:
      if ((self.shared.bp_curvature_deviation_limited or eps_ramp_out) and self.stall_blip_cooldown_s <= 0.0 and
          not steering_responding):
        self.stall_blip_hold_s += self._steer_dt * (2.0 if eps_ramp_out else 1.0)
      if (self.stall_blip_hold_s >= _STALL_HOLD_S and self.stall_blip_count < _STALL_MAX_BLIPS
          and abs(self.shared.path_angle_last) < _BLIP_MAX_PATH_ANGLE):
        self.stall_blip_frames_left = self._stall_blip_frames
        self.stall_blip_hold_s = 0.0
        self.stall_blip_count += 1
    else:
      self.stall_blip_hold_s = 0.0
      if CS.out.steeringPressed or abs(stall_gap) < 0.5 * _STALL_GAP_MIN:
        self.stall_blip_count = 0

    # Straightaway silent-attenuation backstop (ALL Ford/Lincoln angle platforms — CD6, CAN-FD, and C2/CD4):
    # if hands-free recovery curvature >= 0.8 /km is ignored (< 35% delivered or wrong sign) with zero progress
    # toward target for >= 0.70 s while straight, pulse Mode 0 to wake the PSCM before lane departure.
    atten_min_des = _CANFD_ATTEN_MIN_DES_CANFD if self._is_canfd else _CANFD_ATTEN_MIN_DES
    atten_min_gap = _CANFD_ATTEN_MIN_GAP_CANFD if self._is_canfd else _CANFD_ATTEN_MIN_GAP
    canfd_atten = (
      not CS.out.steeringPressed and not self.lane_change and v_ego > 9.0
      and abs(desired_curvature) >= atten_min_des
      and abs(stall_gap) >= atten_min_gap
      and (current_curvature * desired_curvature <= 0.0 or abs(current_curvature) < 0.35 * abs(desired_curvature))
      and not steering_responding
    )
    if canfd_atten and self.stall_blip_cooldown_s <= 0.0 and self.stall_blip_frames_left <= 0:
      self._canfd_atten_hold_s += self._steer_dt
      if (self._canfd_atten_hold_s >= _CANFD_ATTEN_HOLD_S and self.stall_blip_count < _STALL_MAX_BLIPS
          and abs(self.shared.path_angle_last) < _BLIP_MAX_PATH_ANGLE):
        self.stall_blip_frames_left = self._stall_blip_frames
        self._canfd_atten_hold_s = 0.0
        self.stall_blip_count += 1
    else:
      self._canfd_atten_hold_s = 0.0

    if self._is_cd6 and self.recovery_ramp_frames_left > 0:
      self.recovery_ramp_frames_left -= 1
      ramp_type = 3
    elif self._is_cd6 and chassis_drive_mode in (7, 8, 9):
      ramp_type = 1
    else:
      ramp_type = 2

    # 16. Decimated 20 Hz Online Auto-Tune observation (zero disk I/O, latches sub-frame dirty flags)
    if self.autotuner is not None:
      eps_amps_raw = float(getattr(CS, "eps_current_amps", 0.0)) if self._is_nexteer_eps else 0.0
      self._autotune_dirty |= (
        bool(CS.out.steeringPressed)
        or pscm_lim != 0
        or in_hard_sat
        or eps_derated
        or canfd_pscm_inactive
        or pinion_cs_fault
        or self.bp_angle_rate_limited
        or bool(self.shared.bp_curvature_deviation_limited)
        or abs(float(CS.out.steeringTorque)) >= 1.0
        or (30.0 <= abs(eps_amps_raw) < 135.0)
        or abs(float(CS.out.aEgo)) >= 2.0
      )
      self._autotune_damper_active |= (hunt_intensity > 0.1 or curve_hunt_intensity > 0.1)
      self._autotune_road_curved |= (road_k_damper is not None and road_k_damper > 0.00030)
      self._autotune_accum_dt += self._steer_dt
      if self._autotune_accum_dt >= 0.049:
        obs_dt = self._autotune_accum_dt
        dirty = self._autotune_dirty
        damper_active = self._autotune_damper_active
        road_straight = not self._autotune_road_curved
        self._autotune_accum_dt = 0.0
        self._autotune_dirty = False
        self._autotune_damper_active = False
        self._autotune_road_curved = False
        lane_error_m = None
        if self._lane_centering_enabled and self.inputs.model is not None:
          md = self.inputs.model
          if (len(md.laneLines) >= 3 and len(md.laneLineProbs) >= 3 and
              len(md.laneLines[1].y) > 0 and len(md.laneLines[2].y) > 0 and
              md.laneLineProbs[1] >= 0.5 and md.laneLineProbs[2] >= 0.5):
            left_y = float(md.laneLines[1].y[0])
            right_y = float(md.laneLines[2].y[0])
            if 2.6 <= (right_y - left_y) <= 4.8:
              lane_error_m = (left_y + right_y) * 0.5 + self._lane_center_offset_m
        sensor_delay, _ = self.smith.plant.dynamics(v_ego, lat_delay, pinion_feedback=pinion_fb)
        self.autotuner.observe(
          dt=obs_dt,
          lat_active=True,
          v_ego=v_ego,
          kappa_cmd=realized_kappa,
          measured_curvature=current_curvature,
          lateral_delay_s=sensor_delay,
          steering_pressed=bool(CS.out.steeringPressed),
          steering_torque=float(CS.out.steeringTorque),
          human_turn=False,
          stall_blip=False,
          pscm_lim=pscm_lim,
          hard_sat=bool(in_hard_sat or dirty),
          angle_rate_limited=self.bp_angle_rate_limited,
          deviation_limited=bool(self.shared.bp_curvature_deviation_limited),
          lane_change=self.lane_change,
          eps_current_amps=eps_amps_raw,
          chassis_drive_mode=chassis_drive_mode,
          a_ego=float(CS.out.aEgo),
          lane_centering_enabled=self._lane_centering_enabled,
          lane_error_m=lane_error_m,
          damper_active=damper_active,
          road_straight=road_straight,
        )

    return LateralResult(
      apply_curvature=0.0,
      curvature_rate=0.0,
      path_offset=0.0,
      path_angle=path_angle,
      ramp_type=ramp_type,
      precision_type=self.shared.precision_type,
      lateralUncertainty=0.0,
    )
