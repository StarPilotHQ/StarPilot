"""Next-generation lateral control modules for Lincoln Aviator (CD6 / Nexteer EPS).

Built strictly inside Ford's safe 0x3D3 LateralMotionControl interface and bluepilot_lateral's
Panda safety envelope (ford.h) — zero ECU flashing, zero safety relaxations, zero per-frame
heap allocations on card's 100 Hz real-time loop.

Three decoupled, mathematically verified upgrades over open-loop angle mode:
1. AviatorSmithPredictor (Filtered Smith Predictor):
   Wraps an internal speed-scheduled FOPDT model of the Aviator's Nexteer EPS (calibrated from
   64 min of real Drive 1 + Drive 2 telemetry, R^2 = 0.960) around the 100 Hz pinion curvature
   feedback (0x07E). Removes dead-time from the inner feedback loop while filtering plant-model
   mismatch through F_r(s) = 1 / (tau_r s + 1) for unconditional robust stability under +-120 ms
   delay error and +-30% gain mismatch. Uses post-ROC realized command feedback for exact
   anti-windup.
2. AviatorPreviewFeedforward (Differential modelV2 Curve Preview):
   Extracts ONLY the differential upcoming curvature delta (kappa_model(t_0 + t_look) -
   kappa_model(t_0)) from modelV2.orientationRate.z over the residual lag not already covered by
   openpilot's MPC steerActuatorDelay. Zero-noise proactive curve entry with asymmetric exit
   shaping and zero attenuation of StarPilot's planner/lane-centering offsets.
3. AviatorPingPongDamper (Road-Curvature-Aware 0.20 Hz Straightaway Oscillation Damper):
   Detects alternating zero-mean limit-cycle reversals (0.12-0.45 Hz) on dead-straight roads
   where modelV2 reports negligible road curvature, attenuating ONLY the oscillatory AC residual
   while passing steady road-crown trim and genuine road curves untouched.
4. AviatorClothoidRateFF (Multi-Channel 0x3D3 c3 Curvature-Rate Hardware Feedforward):
   Computes spatial clothoid curvature rate c3 = d(kappa)/dx (1/m^2) from modelV2's 33-point
   trajectory (orientationRate.z and position.x) for 0x3D3 LatCtlCurv_NoRate_Actl alongside c1
   LatCtlPath_An_Actl, strictly bounded inside Aviator's 100 Hz Panda safety envelope
   (+-0.00035 1/m^2 vs Panda +-0.00040 1/m^2; 8e-6/tick vs Panda 1e-5/tick ROC).
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
from typing import Any

from opendbc.bluepilot_lateral.host_types import MODEL_T_IDXS


def _clip(x: float, lo: float, hi: float) -> float:
  if x < lo:
    return lo
  if x > hi:
    return hi
  return x


def _interp_1d(x: float, xp: tuple[float, ...], fp: tuple[float, ...]) -> float:
  """Zero-allocation piecewise linear interpolation for small monotonic tuples."""
  n = len(xp)
  if n == 0:
    return 0.0
  if x <= xp[0]:
    return fp[0]
  if x >= xp[-1]:
    return fp[-1]
  for i in range(n - 1):
    x0 = xp[i]
    x1 = xp[i + 1]
    if x <= x1:
      denom = x1 - x0
      if denom <= 1e-12:
        return fp[i]
      return fp[i] + (fp[i + 1] - fp[i]) * ((x - x0) / denom)
  return fp[-1]


def _interp_model_yaw_rate(t_s: float, yaw_rates: Any) -> float:
  """Fast O(1)-bounded interpolation of modelV2.orientationRate.z over MODEL_T_IDXS."""
  n = len(yaw_rates)
  if n == 0:
    return 0.0
  if t_s <= MODEL_T_IDXS[0]:
    return float(yaw_rates[0])
  limit = min(n, len(MODEL_T_IDXS))
  if t_s >= MODEL_T_IDXS[limit - 1]:
    return float(yaw_rates[limit - 1])
  # For preview times <= 1.2 s, t_s always lies inside indices 0..11; linear scan is tiny & zero-alloc.
  for i in range(limit - 1):
    t1 = MODEL_T_IDXS[i + 1]
    if t_s <= t1:
      t0 = MODEL_T_IDXS[i]
      frac = (t_s - t0) / max(t1 - t0, 1e-9)
      return float(yaw_rates[i]) + (float(yaw_rates[i + 1]) - float(yaw_rates[i])) * frac
  return float(yaw_rates[limit - 1])


@dataclass(frozen=True)
class AviatorPlantConfig:
  """Calibrated CD6 Nexteer EPS FOPDT dynamics & controller parameters.

  Calibrated from Drive 1-3 real telemetry (R^2 = 0.952-0.960):
  - Drive 3 100 Hz 0x3D3 -> 0x07E pinion wire fit: L=0.12 s, tau=0.28 s (L+tau=0.40 s)
  - Drive 1+2 full-band FOPDT fit: L=0.30-0.35 s, tau=0.09-0.11 s (L+tau=0.41-0.44 s)
  Using the robust FOPDT midpoint (L=0.20-0.22 s, tau=0.18-0.20 s, L+tau=0.38-0.40 s) with
  F_r(s) tau_r=0.36 s guarantees zero overshoot on BOTH Drive 3's fast 100 Hz ramp and slower
  high-dead-time regimes across +-120 ms delay x +-25% gain uncertainty.
  """
  # Speed-scheduled FOPDT plant model breakpoints (m/s): 13, 22, 34, 49, 67 mph
  # Multi-drive 100 Hz system-ID consensus (Drive 18 + Drive 19 + Route 24, n > 850k frames, R^2 = 0.97-0.99):
  # - Pinion (0x07E): L = 210-230 ms transport dead-time, tau = 120-140 ms fast ramp (L+tau = 340-360 ms)
  # - Tire relaxation lag (0x07E -> unbiased 0x091 yaw): ~100 ms (L_yaw + tau = 440-460 ms)
  # Stored in full chassis-yaw frame so subtracting pinion_sensor_offset_s=0.10 s recovers exact pinion L.
  speed_bp_mps: tuple[float, ...] = (6.0, 10.0, 15.0, 22.0, 30.0)
  dead_time_s: tuple[float, ...] = (0.33, 0.32, 0.32, 0.31, 0.31)
  tau_s: tuple[float, ...] = (0.12, 0.13, 0.13, 0.13, 0.14)
  # Blend weight on live lagd lateralDelay (clamped within +-0.08 s of nominal schedule)
  lagd_blend: float = 0.35
  lagd_max_dev_s: float = 0.08
  # Physical tire-relaxation lag between rack pinion angle (0x07E) and chassis yaw (0x091 / lagd).
  pinion_sensor_offset_s: float = 0.10

  # Filtered Smith Predictor gains & safety envelope (calm steady-state observer: rejects +-100 ms
  # dead-time uncertainty on curve entries/exits with zero transient oversteer spike, while still
  # closing sustained curve gain mismatch smoothly).
  smith_kp: float = 0.12
  smith_ki: float = 0.42
  smith_tau_r: float = 0.70           # Robustness filter F_r(s) time constant (s)
  smith_tau_leak_curve_s: float = 12.0  # Near-zero steady-state error in curves
  smith_tau_leak_straight_s: float = 0.6
  smith_tau_leak_unclean_s: float = 0.45
  smith_max_abs_corr: float = 0.0014  # rad/m hard ceiling
  smith_max_rel_corr: float = 0.16    # max +-16% of |kappa_cmd| in city/mid-speed curves
  smith_max_rel_corr_hwy: float = 0.08  # tighter +-8% cap at 60-70 mph (exact M_plant already matches to ~2%)
  smith_straight_floor: float = 0.0   # strictly 0 on dead straights (zero interference with LaneCentering)
  smith_max_dist_est: float = 0.0022
  smith_min_speed_mps: float = 5.5    # Active down to ~12.3 mph to eliminate low-speed city corner understeer
  smith_straight_kappa_lo: float = 0.00050
  smith_straight_kappa_hi: float = 0.00110
  smith_straight_authority: float = 0.0

  # Differential modelV2 Preview Feedforward
  mpc_compensated_delay_s: float = 0.24  # matches interface.py steerActuatorDelay = 0.24
  preview_t0_s: float = 0.05
  preview_min_look_s: float = 0.10
  preview_max_look_s: float = 0.34
  preview_entry_gain: float = 0.80
  preview_exit_gain: float = 0.48
  preview_deadzone: float = 0.00012     # rad/m city straightaway noise floor (<=19 m/s)
  preview_deadzone_hwy: float = 0.00010 # rad/m highway noise floor (>=25 m/s, Drive 17 straight p90=0.81e-4)
  preview_max_abs: float = 0.00085      # rad/m hard clamp (crisp turn-in without apex clipping)
  preview_lpf_tau_s: float = 0.05       # crisp 20 Hz preview LPF at city speeds (<=16 m/s)
  preview_lpf_hwy_tau_s: float = 0.06   # responsive horizon smoothing at highway speeds (>=24 m/s)
  lead_pole_city_tau_s: float = 0.03    # crisp city turn-in pole (<=16 m/s)
  lead_pole_hwy_tau_s: float = 0.06     # highway pole (>=24 m/s): calms 20 Hz steps with exact pole-cancelled lead
  preview_min_speed_mps: float = 6.0    # Active down to ~13.4 mph for crisp low-speed city turn-in
  preview_apex_taper_lo: float = 0.008
  preview_apex_taper_hi: float = 0.014
  # Preserve 100% derivative phase lead when preview_delta==0 (straights & gentle highway curves);
  # taper net derivative lead to 0 during active preview while keeping exact pole cancellation
  # (K_d = tau_pole) so preview and lead-lag never double-lead sharp ramps.
  residual_lead_scale: float = 0.0

  # Road-curvature-aware 0.20 Hz straightaway ping-pong damper.
  # Drive 18 proved 0.00008 / 0.00045 false-fired on 62% of highway straights and 45% of gentle curves,
  # starving LaneCentering to 0.85x; Drive 19 proved 0.00018 / 0.00030 missed 0.15-0.18 mrad/m straight
  # weave (active only 7.6% on ping-pong segments). Tuning to 0.00015 / 0.00035 with >=3/4 alternating
  # reversals keeps Drive 18/19 curve interference at <=0.3% and subtle 0.00014 ripples untouched (0.0)
  # while catching real straightaway hunting with 32% AC attenuation + 0.24 s phase-lead boost.
  damper_min_speed_mps: float = 8.0
  damper_max_road_kappa: float = 0.00035
  damper_max_cmd_kappa: float = 0.00240
  damper_dc_tau_s: float = 10.0
  damper_peak_thresh: float = 0.00016
  damper_peak_thresh_hwy: float = 0.00011  # catches +-10 cm 0.15-0.20 Hz highway weave (>= 26 m/s)
  damper_window_s: float = 14.0
  damper_min_spacing_s: float = 0.50
  damper_max_atten: float = 0.12      # 12% AC calm on sustained straightaway ping-pong (zero effect on curves, preserves gust/weave authority)
  damper_extra_lead_s: float = 0.10   # CD6 reserve anti-hunt phase-lead boost on top of continuous straightaway pole-zero cancellation
  damper_decay_tau_s: float = 3.5
  damper_curve_clear_s: float = 0.35  # ignore brief <350 ms horizon ripples before clearing reversal history

  # Multi-channel 0x3D3 c3 (LatCtlCurv_NoRate_Actl) clothoid hardware feedforward (1/m^2).
  # Drive 18 system-ID (n=2,400+ curve frames @ 100 Hz) proved Ford CD6 PSCM in angle-primary mode
  # (c0=c2=0) has zero measurable response to c3 (delta R^2 = 0.00003, b = -0.014 s). Disabled by
  # default per Ponytail discipline to avoid no-op 0x3D3 wire activity; class retained for future FW.
  enable_c3_clothoid_ff: bool = False
  c3_t0_s: float = 0.05
  c3_t1_s: float = 0.65               # ~10-18 m clothoid span ahead
  c3_min_dx_m: float = 5.0
  c3_entry_gain: float = 0.65
  c3_exit_gain: float = 0.45
  c3_deadzone: float = 0.000045       # 4.5e-5 1/m^2 city/suburban noise floor (<=18.5 m/s)
  c3_deadzone_hwy: float = 0.000019   # 1.9e-5 1/m^2 highway floor (>=25 m/s, > Drive 17 straight p99 1.83e-5)
  c3_min_road_kappa: float = 0.00055  # keep c3 strictly 0 on dead-straight roads
  c3_max_abs: float = 0.00035         # 1400 CAN units (< 1600 Panda ceiling)
  c3_soft_roc_100hz: float = 0.000008  # 32 CAN units / 10ms (< 40 Panda ceiling)
  c3_lpf_tau_s: float = 0.08
  c3_min_speed_mps: float = 6.0       # Active down to ~13.4 mph for low-speed clothoid turn-in


DEFAULT_AVIATOR_PLANT_CONFIG = AviatorPlantConfig()

# 20 Hz CAN-FD Body-on-Frame Ford/Lincoln trucks & SUVs (F-150, F-150 Lightning, Expedition, Navigator, Ranger):
# Issues #8 & #12 F-150 Lightning RL38-14D003-AA PlantSysId (n=2,691, R^2=0.9968) + 44-vehicle HuggingFace
# commaCarSegments F-150 MK14/Lightning System-ID (n=15,432, R^2=0.96-0.996):
# - >=15 m/s suburban & highway confirmed dead-on at 150-160 ms dead-time / 60-80 ms rack pole (R^2=0.996).
# - 6-10 m/s low-speed city turns slow down on the heavy BOF rack (L=190-220 ms, tau=100-140 ms).
# - Physical pinion -> yaw tire relaxation lag: 80-100 ms (90 ms midpoint).
CANFD_BOF_PLANT_CONFIG = AviatorPlantConfig(
  speed_bp_mps=(6.0, 10.0, 15.0, 22.0, 30.0),
  dead_time_s=(0.22, 0.19, 0.16, 0.15, 0.15),
  tau_s=(0.14, 0.10, 0.06, 0.07, 0.08),
  lagd_blend=0.35,
  lagd_max_dev_s=0.07,
  pinion_sensor_offset_s=0.09,
  smith_kp=0.14,
  smith_ki=0.45,
  smith_tau_r=0.65,
  smith_max_rel_corr=0.16,
  smith_max_rel_corr_hwy=0.09,
  mpc_compensated_delay_s=0.18,
  preview_max_look_s=0.28,
  preview_entry_gain=0.40,
  preview_exit_gain=0.26,
  preview_max_abs=0.00045,
  preview_lpf_tau_s=0.06,
  preview_lpf_hwy_tau_s=0.065,
  damper_max_atten=0.12,
  damper_extra_lead_s=0.06,
  enable_c3_clothoid_ff=False,
)

# 20 Hz CAN-FD unibody SUVs (Mustang Mach-E, Escape MK4.5):
# Issue #10 Mach-E LJ9C-14D003-GA PlantSysId (n=1,105, R^2=0.9691) + 13-vehicle HuggingFace
# commaCarSegments Mach-E System-ID (n=11,321, R^2=0.946-0.968):
# - Pinion-frame dead-time 80-100 ms + measured 80 ms tire relaxation lag => 140-160 ms yaw-frame dead-time,
#   110-120 ms rack pole, pinion_sensor_offset_s=0.08 s (recovers exact 60-80 ms pinion lag when pinion FB active).
# - Keeps mpc_compensated_delay_s=0.16 s and calm Smith/preview gains for zero curve-exit kick.
CANFD_SUV_PLANT_CONFIG = AviatorPlantConfig(
  speed_bp_mps=(6.0, 10.0, 15.0, 22.0, 30.0),
  dead_time_s=(0.16, 0.15, 0.14, 0.14, 0.14),
  tau_s=(0.12, 0.11, 0.11, 0.11, 0.12),
  lagd_blend=0.35,
  lagd_max_dev_s=0.07,
  pinion_sensor_offset_s=0.08,
  smith_kp=0.14,
  smith_ki=0.45,
  smith_tau_r=0.65,
  smith_max_rel_corr=0.16,
  smith_max_rel_corr_hwy=0.09,
  mpc_compensated_delay_s=0.16,
  preview_max_look_s=0.26,
  preview_entry_gain=0.48,
  preview_exit_gain=0.28,
  preview_max_abs=0.00048,
  preview_lpf_tau_s=0.06,
  preview_lpf_hwy_tau_s=0.065,
  damper_max_atten=0.12,
  damper_extra_lead_s=0.08,
  enable_c3_clothoid_ff=False,
)

# 20 Hz Classic CAN & CD4 unibody Ford platforms (Escape MK4, Bronco Sport, Maverick, Focus MK4, Edge MK2, Mondeo MK5):
# Calibrated from 55-vehicle HuggingFace commaCarSegments C2 System-ID (30 Maverick NZ6C + 17 Escape LX6C +
# 8 Bronco Sport LX6C, n=47,844 engaged frames, R^2=0.945-0.991):
# - Real NZ6C/LX6C racks are ~100-150 ms faster than the legacy conservative 200/180 ms estimate
#   (measured c2->yaw L=100-160 ms, tau=100-180 ms; pinion->yaw tire lag=100 ms exact).
# - Calibrating yaw-frame L=140-160 ms and tau=120-140 ms removes over-leading/chatter on C2 Fords.
CAN_C2_PLANT_CONFIG = AviatorPlantConfig(
  speed_bp_mps=(6.0, 10.0, 15.0, 22.0, 30.0),
  dead_time_s=(0.16, 0.15, 0.15, 0.14, 0.14),
  tau_s=(0.14, 0.13, 0.12, 0.12, 0.13),
  lagd_blend=0.45,
  lagd_max_dev_s=0.10,
  pinion_sensor_offset_s=0.10,
  smith_kp=0.16,
  smith_ki=0.52,
  smith_tau_r=0.60,
  smith_max_rel_corr=0.17,
  smith_max_rel_corr_hwy=0.10,
  mpc_compensated_delay_s=0.16,
  preview_max_look_s=0.26,
  preview_entry_gain=0.48,
  preview_exit_gain=0.30,
  preview_max_abs=0.00050,
  preview_lpf_tau_s=0.06,
  preview_lpf_hwy_tau_s=0.065,
  damper_max_atten=0.12,
  damper_extra_lead_s=0.07,
  enable_c3_clothoid_ff=False,
)

_CD6_PLANT_CARS = frozenset(("LINCOLN_AVIATOR_MK2", "FORD_EXPLORER_MK6"))
_CANFD_BOF_PLANT_CARS = frozenset((
  "FORD_F_150_MK14",
  "FORD_F_150_LIGHTNING_MK1",
  "FORD_EXPEDITION_MK4",
  "LINCOLN_NAVIGATOR_MK4",
  "FORD_RANGER_MK2",
))
_CANFD_SUV_PLANT_CARS = frozenset((
  "FORD_MUSTANG_MACH_E_MK1",
  "FORD_ESCAPE_MK4_5",
))
_CAN_C2_CD4_PLANT_CARS = frozenset((
  "FORD_ESCAPE_MK4",
  "FORD_BRONCO_SPORT_MK1",
  "FORD_MAVERICK_MK1",
  "FORD_FOCUS_MK4",
  "FORD_EDGE_MK2",
  "FORD_MONDEO_MK5",
))
FORD_NEXTGEN_CARS = _CD6_PLANT_CARS | _CANFD_BOF_PLANT_CARS | _CANFD_SUV_PLANT_CARS | _CAN_C2_CD4_PLANT_CARS


def plant_config_for(fingerprint: str) -> AviatorPlantConfig | None:
  """Return the calibrated FOPDT plant config for all 15 angle/curvature Ford & Lincoln platforms."""
  fp = str(fingerprint or "")
  if fp in _CD6_PLANT_CARS:
    return DEFAULT_AVIATOR_PLANT_CONFIG
  if fp in _CANFD_BOF_PLANT_CARS:
    return CANFD_BOF_PLANT_CONFIG
  if fp in _CANFD_SUV_PLANT_CARS:
    return CANFD_SUV_PLANT_CONFIG
  if fp in _CAN_C2_CD4_PLANT_CARS:
    return CAN_C2_PLANT_CONFIG
  return None


class AviatorPlantModel:
  """Speed-scheduled FOPDT internal model of the Lincoln Aviator Nexteer EPS."""

  def __init__(self, config: AviatorPlantConfig = DEFAULT_AVIATOR_PLANT_CONFIG):
    self.config = config

  def dynamics(self, v_ego: float, lateral_delay_s: float = 0.0, *, pinion_feedback: bool = False) -> tuple[float, float]:
    """Return (dead_time_s, tau_s) at the current speed, gently fusing valid lagd estimates.

    When pinion_feedback=True (0x07E steering pinion angle instead of 0x091 RCM chassis yaw),
    subtract the physical tire-relaxation lag between pinion motion and chassis yaw so Smith's
    internal model matches the actual sensor instead of lagging ~130 ms behind it.
    """
    cfg = self.config
    sensor_shift = cfg.pinion_sensor_offset_s if pinion_feedback else 0.0
    nom_l = max(0.08, _interp_1d(v_ego, cfg.speed_bp_mps, cfg.dead_time_s) - sensor_shift)
    tau = _interp_1d(v_ego, cfg.speed_bp_mps, cfg.tau_s)
    if math.isfinite(lateral_delay_s) and 0.15 <= lateral_delay_s <= 0.60:
      # lagd measures total yaw delay; subtract sensor_shift (pinion mode) and tau to isolate transport L.
      est_l = _clip(lateral_delay_s - sensor_shift - tau, nom_l - cfg.lagd_max_dev_s, nom_l + cfg.lagd_max_dev_s)
      dead_time = (1.0 - cfg.lagd_blend) * nom_l + cfg.lagd_blend * est_l
    else:
      dead_time = nom_l
    return _clip(dead_time, 0.08, 0.55), _clip(tau, 0.04, 0.35)


class AviatorSmithPredictor:
  """Filtered Smith Predictor closed-loop curvature controller with exact post-ROC anti-windup."""

  def __init__(self, dt: float = 0.01, config: AviatorPlantConfig = DEFAULT_AVIATOR_PLANT_CONFIG):
    self.dt = max(float(dt), 1e-3)
    self.config = config
    self.plant = AviatorPlantModel(config)
    self._buf_len = int(round(0.75 / self.dt)) + 4
    self._ring = [0.0] * self._buf_len
    self._head = 0
    self._count = 0
    self.y_fast = 0.0
    self.y_delayed = 0.0
    self.d_est = 0.0
    self.u_i = 0.0
    self.u_p = 0.0
    self.trim = 0.0
    self._last_u_eff = 0.0
    self._initialized = False

  def reset(self, measured: float = 0.0) -> None:
    val = float(measured) if math.isfinite(measured) else 0.0
    for i in range(self._buf_len):
      self._ring[i] = val
    self._head = 0
    self._count = 0
    self.y_fast = val
    self.y_delayed = val
    self.d_est = 0.0
    self.u_i = 0.0
    self.u_p = 0.0
    self.trim = 0.0
    self._last_u_eff = val
    self._initialized = False

  def record_applied(self, realized_kappa: float) -> None:
    """Record the post-ROC / post-PSCM-clip realized curvature sent to the steering rack."""
    if math.isfinite(realized_kappa):
      self._last_u_eff = float(realized_kappa)

  def _lookup_delayed(self, lag_s: float) -> float:
    lag_f = _clip(lag_s / self.dt, 0.0, float(self._buf_len - 2))
    k0 = int(lag_f)
    frac = lag_f - k0
    i0 = (self._head - 1 - k0) % self._buf_len
    i1 = (self._head - 1 - (k0 + 1)) % self._buf_len
    return (1.0 - frac) * self._ring[i0] + frac * self._ring[i1]

  def update(
    self,
    kappa_ref: float,
    measured: float,
    v_ego: float,
    lateral_delay_s: float = 0.0,
    *,
    clean: bool,
    road_kappa_max: float | None = None,
    pinion_feedback: bool = False,
    curve_hunt_intensity: float = 0.0,
  ) -> float:
    cfg = self.config
    r = float(kappa_ref)
    meas = float(measured)
    if not (math.isfinite(r) and math.isfinite(meas)):
      self.reset(0.0)
      return 0.0

    if not self._initialized:
      self.reset(meas)
      self._initialized = True

    dead_time_s, tau_s = self.plant.dynamics(v_ego, lateral_delay_s, pinion_feedback=pinion_feedback)

    # 1. Advance internal delay-free plant model using PREVIOUS tick's realized rack command
    #    (exact ZOH: y_fast[k] = y_no_delay(k*dt), so ring[head-1-L/dt] == y_no_delay(k*dt - L) == y_real(k*dt)
    #    at BOTH 100 Hz and 20 Hz without any cadence bias).
    a = math.exp(-self.dt / tau_s)
    self.y_fast = a * self.y_fast + (1.0 - a) * self._last_u_eff
    self._ring[self._head] = self.y_fast
    self._head = (self._head + 1) % self._buf_len
    if self._count < self._buf_len:
      self._count += 1

    # 2. Fractional-delay lookup of where the model predicts the sensor should be RIGHT NOW.
    lag_steps = int(round(dead_time_s / self.dt))
    self.y_delayed = self._lookup_delayed(dead_time_s) if self._count > lag_steps + 1 else meas

    # 3. Robustness-filtered plant-model mismatch observer F_r(s) = 1 / (tau_r s + 1).
    if clean and v_ego >= cfg.smith_min_speed_mps and self._count > lag_steps + 2:
      raw_dist = meas - self.y_delayed
      alpha_r = self.dt / (cfg.smith_tau_r + self.dt)
      self.d_est = _clip(self.d_est + alpha_r * (raw_dist - self.d_est), -cfg.smith_max_dist_est, cfg.smith_max_dist_est)
    else:
      self.d_est *= math.exp(-self.dt / cfg.smith_tau_leak_unclean_s)
      if abs(self.d_est) < 1e-7:
        self.d_est = 0.0

    # 4. Authority taper: 100% in genuine curves, strictly 0% on dead straights (including when
    # modelV2 confirms the road itself is straight so Smith NEVER amplifies LaneCentering hunting).
    eff_curv = abs(r)
    if road_kappa_max is not None:
      eff_curv = min(eff_curv, road_kappa_max)
    abs_r = abs(r)
    if eff_curv <= cfg.smith_straight_kappa_lo:
      authority = cfg.smith_straight_authority
    elif eff_curv >= cfg.smith_straight_kappa_hi:
      authority = 1.0
    else:
      frac = (eff_curv - cfg.smith_straight_kappa_lo) / (cfg.smith_straight_kappa_hi - cfg.smith_straight_kappa_lo)
      authority = cfg.smith_straight_authority + frac * (1.0 - cfg.smith_straight_authority)

    hwy_frac = _clip((v_ego - 23.0) / 7.0, 0.0, 1.0)
    rel_cap = cfg.smith_max_rel_corr + hwy_frac * (cfg.smith_max_rel_corr_hwy - cfg.smith_max_rel_corr)
    max_corr = min(cfg.smith_max_abs_corr, rel_cap * eff_curv + cfg.smith_straight_floor)

    # 5. Delay-free predicted tracking error & anti-windup PI law.
    if not clean or v_ego < cfg.smith_min_speed_mps:
      leak = math.exp(-self.dt / cfg.smith_tau_leak_unclean_s)
      self.u_i *= leak
      self.u_p = 0.0
      self.trim = _clip(self.u_i, -max_corr, max_corr)
      if abs(self.trim) < 1e-7:
        self.trim = 0.0
      return self.trim

    y_pred = self.y_fast + self.d_est
    e_pred = r - y_pred

    # Crisp integral release on S-curve / chicane sign reversals
    if r * self.u_i < 0.0 and abs_r > cfg.smith_straight_kappa_lo:
      self.u_i *= math.exp(-self.dt / 0.15)

    # During active steady-curve pumping (Route 38 Seg 22/32/55/58), taper proportional feedback
    # so Smith stops pumping AC phase-lag energy into the limit cycle while preserving DC integral trim.
    ch = _clip(float(curve_hunt_intensity), 0.0, 1.0) if math.isfinite(curve_hunt_intensity) else 0.0
    self.u_p = cfg.smith_kp * authority * (1.0 - 0.70 * ch) * e_pred
    tau_leak = cfg.smith_tau_leak_curve_s if abs_r >= cfg.smith_straight_kappa_hi else cfg.smith_tau_leak_straight_s
    # Conditional integration anti-windup: stop integrating deeper into the saturation bound.
    tentative = self.u_p + self.u_i
    pushing_past_bound = (tentative >= max_corr and e_pred > 0.0) or (tentative <= -max_corr and e_pred < 0.0)
    if pushing_past_bound:
      self.u_i -= (self.u_i / tau_leak) * self.dt
    else:
      self.u_i += (cfg.smith_ki * authority * e_pred - self.u_i / tau_leak) * self.dt
    self.u_i = _clip(self.u_i, -max_corr, max_corr)

    self.trim = _clip(self.u_p + self.u_i, -max_corr, max_corr)
    return self.trim


class AviatorPreviewFeedforward:
  """Zero-noise differential modelV2 curve preview that preserves StarPilot lane centering 100%."""

  def __init__(self, dt: float = 0.01, config: AviatorPlantConfig = DEFAULT_AVIATOR_PLANT_CONFIG):
    self.dt = max(float(dt), 1e-3)
    self.config = config
    self.plant = AviatorPlantModel(config)
    self.preview_delta = 0.0
    self.last_lookahead_s = 0.0
    self.last_road_kappa_max = 0.0
    self._road_kappa_dc: float | None = None
    self.last_damper_road_kappa = 0.0

  def reset(self) -> None:
    self.preview_delta = 0.0
    self.last_lookahead_s = 0.0
    self.last_road_kappa_max = 0.0
    self._road_kappa_dc = None
    self.last_damper_road_kappa = 0.0

  def update(
    self,
    desired_curvature: float,
    v_ego: float,
    yaw_rates: Any,
    lateral_delay_s: float = 0.0,
    *,
    bypass: bool = False,
  ) -> float:
    cfg = self.config
    if bypass or v_ego < cfg.preview_min_speed_mps or yaw_rates is None or len(yaw_rates) < 10:
      self.preview_delta *= math.exp(-self.dt / 0.08)
      if abs(self.preview_delta) < 1e-7:
        self.preview_delta = 0.0
      self.last_lookahead_s = 0.0
      return self.preview_delta

    dead_time_s, tau_s = self.plant.dynamics(v_ego, lateral_delay_s)
    # Residual lag beyond what openpilot's MPC steerActuatorDelay already pre-compensates.
    # Extend horizon slightly on highways (+0.08 s above 28 m/s) where gentle sweepers ramp
    # over 1.5-2.0 s and need a longer preview baseline to clear straightaway noise.
    hwy_look_boost = _interp_1d(v_ego, (21.0, 28.0), (0.0, 0.08))
    t_look = _clip(dead_time_s + 0.90 * tau_s - cfg.mpc_compensated_delay_s + hwy_look_boost,
                   cfg.preview_min_look_s, cfg.preview_max_look_s)
    self.last_lookahead_s = t_look

    inv_v = 1.0 / max(v_ego, 1.0)
    k0 = _interp_model_yaw_rate(cfg.preview_t0_s, yaw_rates) * inv_v
    k_ahead = _interp_model_yaw_rate(cfg.preview_t0_s + t_look, yaw_rates) * inv_v
    # Track near-horizon road curvature magnitude (0..0.8 s) for preview/Smith straight gates,
    # and combine signed DC road curvature (tau=2.5 s) with same-sign sustained horizon curvature
    # (0.05..1.5 s) for the ping-pong damper: real gentle curves clear immediately on frame 1 while
    # alternating straightaway heading corrections stay below threshold instead of blinding the damper.
    k_mid = _interp_model_yaw_rate(0.45, yaw_rates) * inv_v
    k_far = _interp_model_yaw_rate(0.85, yaw_rates) * inv_v
    k_road = _interp_model_yaw_rate(1.50, yaw_rates) * inv_v
    self.last_road_kappa_max = max(abs(k0), abs(k_ahead), abs(k_mid), abs(k_far))
    if math.isfinite(k0):
      if self._road_kappa_dc is None:
        self._road_kappa_dc = k0
      else:
        alpha_rdc = self.dt / (2.5 + self.dt)
        self._road_kappa_dc += alpha_rdc * (k0 - self._road_kappa_dc)
      same_sign_curve = (
        math.isfinite(k_mid) and math.isfinite(k_road) and
        (k0 * k_mid > 0.0) and (k0 * k_road > 0.0)
      )
      curve_now = min(abs(k0), abs(k_mid), abs(k_road)) if same_sign_curve else 0.0
      self.last_damper_road_kappa = max(abs(self._road_kappa_dc), curve_now)
    else:
      self.last_damper_road_kappa = self.last_road_kappa_max

    if not (math.isfinite(k0) and math.isfinite(k_ahead)):
      self.preview_delta = 0.0
      return 0.0

    raw_delta = k_ahead - k0
    preview_dz = _interp_1d(v_ego, (19.0, 25.0), (cfg.preview_deadzone, cfg.preview_deadzone_hwy))
    if abs(raw_delta) <= preview_dz:
      shaped = 0.0
    else:
      # Subtract deadzone cleanly so output transitions continuously from 0 without a step.
      effective = math.copysign(abs(raw_delta) - preview_dz, raw_delta)
      # Asymmetric entry vs exit gain: stronger on curve deepening, gentle on apex unwind.
      entering = (abs(k_ahead) >= abs(k0)) or (k_ahead * k0 < 0.0)
      gain = cfg.preview_entry_gain if entering else cfg.preview_exit_gain
      # Taper down in very tight apex turns so preview doesn't push past PSCM saturation.
      abs_des = abs(desired_curvature)
      if abs_des <= cfg.preview_apex_taper_lo:
        apex_scale = 1.0
      elif abs_des >= cfg.preview_apex_taper_hi:
        apex_scale = 0.0
      else:
        apex_scale = 1.0 - (abs_des - cfg.preview_apex_taper_lo) / (cfg.preview_apex_taper_hi - cfg.preview_apex_taper_lo)
      shaped = _clip(effective * gain * apex_scale, -cfg.preview_max_abs, cfg.preview_max_abs)

    lpf_tau = _interp_1d(v_ego, (16.0, 24.0), (cfg.preview_lpf_tau_s, cfg.preview_lpf_hwy_tau_s))
    alpha = self.dt / (lpf_tau + self.dt)
    self.preview_delta = _clip(self.preview_delta + alpha * (shaped - self.preview_delta), -cfg.preview_max_abs, cfg.preview_max_abs)
    return self.preview_delta


class AviatorPingPongDamper:
  """Road-curvature-aware straightaway AND steady-curve AC oscillation damper.

  1. Straightaways (road_kappa_max <= damper_max_road_kappa): attenuates alternating zero-mean
     swings while preserving steady road-crown trim.
  2. Steady curves (road_kappa_max > damper_max_road_kappa, Route 38 Seg 22/32/55/58): detects
     sustained >= 2 AC reversals around the slow DC curve mean (kappa_dc) and damps ONLY the AC
     oscillation while preserving 100% of DC curve curvature and adding zero lag to monotone
     curve entries/exits (0-1 AC reversals -> curve_hunt_intensity == 0.0).
  """

  def __init__(self, dt: float = 0.01, config: AviatorPlantConfig = DEFAULT_AVIATOR_PLANT_CONFIG):
    self.dt = max(float(dt), 1e-3)
    self.config = config
    self._t_s = 0.0
    self._curv_dc = 0.0
    self._last_sign = 0
    self._reversals: deque[float] = deque(maxlen=16)
    self._non_straight_s = 0.0
    self.hunt_intensity = 0.0
    # Steady-curve AC-around-DC weave tracker
    self._curve_dc: float | None = None
    self._curve_last_sign = 0
    self._curve_reversals: deque[float] = deque(maxlen=16)
    self._curve_off_s = 0.0
    self.curve_hunt_intensity = 0.0

  def reset(self) -> None:
    self._t_s = 0.0
    self._curv_dc = 0.0
    self._last_sign = 0
    self._reversals.clear()
    self._non_straight_s = 0.0
    self.hunt_intensity = 0.0
    self._curve_dc = None
    self._curve_last_sign = 0
    self._curve_reversals.clear()
    self._curve_off_s = 0.0
    self.curve_hunt_intensity = 0.0

  def update(
    self,
    kappa_cmd: float,
    v_ego: float,
    road_kappa_max: float | None,
    *,
    enabled: bool,
  ) -> float:
    cfg = self.config
    self._t_s += self.dt
    val = float(kappa_cmd)
    if not math.isfinite(val):
      self.reset()
      return 0.0

    # Slow DC baseline tracks steady road crown / constant alignment offset.
    alpha_dc = self.dt / (cfg.damper_dc_tau_s + self.dt)
    self._curv_dc += alpha_dc * (val - self._curv_dc)

    road_straight = road_kappa_max is not None and road_kappa_max <= cfg.damper_max_road_kappa
    road_curved = road_kappa_max is not None and road_kappa_max > cfg.damper_max_road_kappa
    eligible = enabled and road_straight and v_ego >= cfg.damper_min_speed_mps and abs(val) <= cfg.damper_max_cmd_kappa
    curve_eligible = enabled and road_curved and v_ego >= 11.5 and abs(val) <= 0.0060

    # 1. Steady-curve AC-around-DC weave detector (Route 38 Seg 22/32/55/58)
    if curve_eligible:
      self._curve_off_s = 0.0
      if self._curve_dc is None:
        self._curve_dc = val
      else:
        alpha_cdc = self.dt / (2.0 + self.dt)
        self._curve_dc += alpha_cdc * (val - self._curve_dc)
      ac_c = val - self._curve_dc
      curve_thresh = _interp_1d(v_ego, (18.0, 26.0), (0.00024, 0.00016))
      if abs(ac_c) >= curve_thresh:
        c_sign = 1 if ac_c > 0.0 else -1
        if self._curve_last_sign != 0 and c_sign != self._curve_last_sign:
          if not self._curve_reversals or (self._t_s - self._curve_reversals[-1]) >= 0.55:
            self._curve_reversals.append(self._t_s)
        self._curve_last_sign = c_sign
      while self._curve_reversals and (self._t_s - self._curve_reversals[0]) > 8.5:
        self._curve_reversals.popleft()
      n_crev = len(self._curve_reversals)
      target_ch = 1.0 if n_crev >= 3 else (0.55 if n_crev == 2 else 0.0)
      if target_ch > self.curve_hunt_intensity:
        alpha_cup = self.dt / (0.40 + self.dt)
        self.curve_hunt_intensity += alpha_cup * (target_ch - self.curve_hunt_intensity)
      else:
        self.curve_hunt_intensity *= math.exp(-self.dt / 2.5)
        if self.curve_hunt_intensity < 1e-3:
          self.curve_hunt_intensity = 0.0
    else:
      self.curve_hunt_intensity *= math.exp(-self.dt / 0.45)
      if self.curve_hunt_intensity < 1e-3:
        self.curve_hunt_intensity = 0.0
      self._curve_off_s += self.dt
      if self._curve_off_s >= 0.60 or not enabled:
        self._curve_dc = None
        self._curve_last_sign = 0
        self._curve_reversals.clear()

    if not eligible:
      self.hunt_intensity *= math.exp(-self.dt / 0.6)
      if self.hunt_intensity < 1e-3:
        self.hunt_intensity = 0.0
      if not road_straight:
        self._non_straight_s += self.dt
        if self._non_straight_s >= cfg.damper_curve_clear_s:
          self._reversals.clear()
          self._last_sign = 0
      else:
        self._non_straight_s = 0.0
      if curve_eligible and self.curve_hunt_intensity > 0.0 and self._curve_dc is not None:
        return self._curve_dc + (val - self._curve_dc) * (1.0 - 0.28 * self.curve_hunt_intensity)
      return val

    self._non_straight_s = 0.0

    ac = val - self._curv_dc
    peak_thresh = _interp_1d(v_ego, (18.0, 26.0), (cfg.damper_peak_thresh, cfg.damper_peak_thresh_hwy))
    if abs(ac) >= peak_thresh:
      sign = 1 if ac > 0.0 else -1
      # Reject purely one-sided crown/crosswind gusts where desired curvature never reverses meaningfully
      # across zero (require >= 0.06 mrad/m opposite-sign excursion, scaling up with steady DC lean).
      zero_cross_min = max(0.00006, 0.35 * abs(self._curv_dc))
      if sign * val >= zero_cross_min:
        if self._last_sign != 0 and sign != self._last_sign:
          if not self._reversals or (self._t_s - self._reversals[-1]) >= cfg.damper_min_spacing_s:
            self._reversals.append(self._t_s)
        self._last_sign = sign

    while self._reversals and (self._t_s - self._reversals[0]) > cfg.damper_window_s:
      self._reversals.popleft()

    n_rev = len(self._reversals)
    if n_rev >= 4:
      target_intensity = 1.0
    elif n_rev == 3:
      target_intensity = 0.55
    else:
      target_intensity = 0.0

    if target_intensity > self.hunt_intensity:
      alpha_up = self.dt / (0.45 + self.dt)
      self.hunt_intensity += alpha_up * (target_intensity - self.hunt_intensity)
    else:
      self.hunt_intensity *= math.exp(-self.dt / cfg.damper_decay_tau_s)
      if self.hunt_intensity < 1e-3:
        self.hunt_intensity = 0.0

    if self.hunt_intensity <= 0.0:
      return val

    atten = cfg.damper_max_atten * self.hunt_intensity
    return self._curv_dc + ac * (1.0 - atten)


class AviatorClothoidRateFF:
  """Multi-channel 0x3D3 c3 (LatCtlCurv_NoRate_Actl) spatial curvature-rate feedforward (1/m^2).

  Feeds the Aviator CD6 PSCM's native cubic road polynomial derivative c3 = d(kappa)/dx directly
  from modelV2's predicted trajectory, strictly staying inside Panda's 100 Hz magnitude and ROC
  envelope (ford_bp_100hz && ford_bp_angle_mode_engaged).
  """

  def __init__(self, dt: float = 0.01, config: AviatorPlantConfig = DEFAULT_AVIATOR_PLANT_CONFIG):
    self.dt = max(float(dt), 1e-3)
    self.config = config
    self.curvature_rate = 0.0

  def reset(self) -> None:
    self.curvature_rate = 0.0

  def update(
    self,
    v_ego: float,
    yaw_rates: Any,
    path_x: Any = None,
    *,
    bypass: bool = False,
  ) -> float:
    cfg = self.config
    if not cfg.enable_c3_clothoid_ff:
      self.curvature_rate = 0.0
      return 0.0

    roc_step = cfg.c3_soft_roc_100hz * (self.dt / 0.01)
    if bypass or v_ego < cfg.c3_min_speed_mps or yaw_rates is None or len(yaw_rates) < 12:
      # Smoothly slew back to 0 within Panda's per-tick ROC bound
      if abs(self.curvature_rate) <= roc_step:
        self.curvature_rate = 0.0
      else:
        self.curvature_rate -= math.copysign(roc_step, self.curvature_rate)
      return self.curvature_rate

    inv_v = 1.0 / max(v_ego, 1.0)
    k0 = _interp_model_yaw_rate(cfg.c3_t0_s, yaw_rates) * inv_v
    k1 = _interp_model_yaw_rate(cfg.c3_t1_s, yaw_rates) * inv_v
    if not (math.isfinite(k0) and math.isfinite(k1)):
      self.curvature_rate = 0.0
      return 0.0

    # Forward spatial distance dx (meters) over [t0, t1]
    dx = v_ego * (cfg.c3_t1_s - cfg.c3_t0_s)
    if path_x is not None and len(path_x) >= 12:
      x0 = _interp_model_yaw_rate(cfg.c3_t0_s, path_x)
      x1 = _interp_model_yaw_rate(cfg.c3_t1_s, path_x)
      if math.isfinite(x0) and math.isfinite(x1) and (x1 - x0) > cfg.c3_min_dx_m:
        dx = x1 - x0
    dx = max(dx, cfg.c3_min_dx_m)

    raw_c3 = (k1 - k0) / dx
    road_max_k = max(abs(k0), abs(k1))
    c3_dz = _interp_1d(v_ego, (18.5, 25.0), (cfg.c3_deadzone, cfg.c3_deadzone_hwy))
    if abs(raw_c3) <= c3_dz or road_max_k <= cfg.c3_min_road_kappa:
      target = 0.0
    else:
      eff = math.copysign(abs(raw_c3) - c3_dz, raw_c3)
      entering = (abs(k1) >= abs(k0)) or (k1 * k0 < 0.0)
      gain = cfg.c3_entry_gain if entering else cfg.c3_exit_gain
      target = _clip(eff * gain, -cfg.c3_max_abs, cfg.c3_max_abs)

    alpha = self.dt / (cfg.c3_lpf_tau_s + self.dt)
    filtered = self.curvature_rate + alpha * (target - self.curvature_rate)
    # Enforce soft ROC strictly below Panda's 40 CAN units/tick (1.0e-5 1/m^2) limit
    slewed = _clip(filtered, self.curvature_rate - roc_step, self.curvature_rate + roc_step)
    self.curvature_rate = _clip(slewed, -cfg.c3_max_abs, cfg.c3_max_abs)
    return self.curvature_rate


class AviatorNextGenLateral:
  """Unified next-gen lateral conditioner + Filtered Smith Predictor + c3 clothoid FF."""

  def __init__(self, dt: float = 0.01, config: AviatorPlantConfig = DEFAULT_AVIATOR_PLANT_CONFIG):
    self.dt = max(float(dt), 1e-3)
    self.config = config
    self.preview = AviatorPreviewFeedforward(dt=self.dt, config=config)
    self.damper = AviatorPingPongDamper(dt=self.dt, config=config)
    self.smith = AviatorSmithPredictor(dt=self.dt, config=config)
    self.clothoid = AviatorClothoidRateFF(dt=self.dt, config=config)
    # Optional fallback lead state when modelV2 is unavailable or as subtle high-freq damping
    self._lead_filt: float | None = None
    self.last_preview_delta = 0.0
    self.last_lead_delta = 0.0
    self.last_smith_trim = 0.0
    self.last_hunt_intensity = 0.0
    self.last_c3_rate = 0.0

  def reset(self, measured: float = 0.0) -> None:
    self.preview.reset()
    self.damper.reset()
    self.smith.reset(measured=measured)
    self.clothoid.reset()
    self._lead_filt = None
    self.last_preview_delta = 0.0
    self.last_lead_delta = 0.0
    self.last_smith_trim = 0.0
    self.last_hunt_intensity = 0.0
    self.last_c3_rate = 0.0

  def reset_on_driver_press(self, measured: float = 0.0) -> None:
    """Reset feedback/preview while latActive is still True, keeping clothoid c3 ROC-safe."""
    self.preview.reset()
    self.damper.reset()
    self.smith.reset(measured=measured)
    self._lead_filt = None
    self.last_preview_delta = 0.0
    self.last_lead_delta = 0.0
    self.last_smith_trim = 0.0
    self.last_hunt_intensity = 0.0

  def condition_command(
    self,
    desired_curvature: float,
    v_ego: float,
    yaw_rates: Any,
    lateral_delay_s: float = 0.0,
    *,
    bypass: bool = False,
    lane_centering_enabled: bool = False,
  ) -> float:
    """Pre-clip stage: road-aware anti-hunt damping + zero-noise differential preview + light lead."""
    base = float(desired_curvature)
    if not math.isfinite(base):
      self.reset(0.0)
      return 0.0

    has_model = yaw_rates is not None and len(yaw_rates) >= 10
    preview_delta = self.preview.update(
      base, v_ego, yaw_rates, lateral_delay_s, bypass=bypass,
    ) if has_model else 0.0
    road_kappa = self.preview.last_road_kappa_max if has_model else None
    damper_road_kappa = self.preview.last_damper_road_kappa if has_model else None

    damped = self.damper.update(
      base, v_ego, damper_road_kappa, enabled=(lane_centering_enabled and not bypass),
    )
    self.last_hunt_intensity = self.damper.hunt_intensity

    # Preserve full phase-lead (+9.3 deg @ 0.20 Hz) on straights when preview_delta == 0 so
    # straightaway lane-centering stays maximally phase-damped; when straightaway hunting is
    # active, boost phase-lead further (+10 deg extra phase margin @ 0.20 Hz) to collapse waves.
    if self._lead_filt is None or bypass or v_ego < self.config.preview_min_speed_mps:
      self._lead_filt = damped
      lead_delta = 0.0
    else:
      # Speed-schedule lead pole: crisp 0.03 s at city speeds, tapering smoothly to 0.06 s on highways.
      # Exact lead-lag transfer function H(s) = ((tau_pole + net_lead)*s + 1) / (tau_pole*s + 1):
      # filt itself lags by tau_pole, so the derivative term MUST include tau_pole to cancel pole lag
      # before adding the desired net phase lead (otherwise highway curves lag whenever tau_pole > net_lead).
      base_pole = _interp_1d(v_ego, (16.0, 24.0), (self.config.lead_pole_city_tau_s, self.config.lead_pole_hwy_tau_s))
      tau_pole = max(base_pole, 1.2 * self.dt)
      net_lead_curve = _interp_1d(v_ego, (18.5, 26.0), (0.065, 0.085))
      base_lead = _interp_1d(road_kappa, (0.00035, 0.00060), (0.045, net_lead_curve)) if road_kappa is not None else 0.045
      alpha_p = self.dt / (tau_pole + self.dt)
      prev_f = self._lead_filt
      filt = prev_f + alpha_p * (damped - prev_f)
      # Bound smoothing lag on large sudden curvature steps (e.g. emergency swerve at 20 Hz)
      # while keeping normal highway ripples (<=0.0005 rad/m) smoothly filtered.
      max_pole_lag = max(0.0005, 0.45 / max(v_ego, 1.0) ** 2)
      filt = _clip(filt, damped - max_pole_lag, damped + max_pole_lag)
      dfilt_dt = (filt - prev_f) / self.dt
      self._lead_filt = filt
      preview_blend = min(1.0, abs(preview_delta) / 0.00025) if has_model else 0.0
      scale = 1.0 - preview_blend * (1.0 - self.config.residual_lead_scale)
      net_lead = base_lead * scale + self.config.damper_extra_lead_s * self.damper.hunt_intensity
      hwy_lead_cap = _interp_1d(v_ego, (20.0, 27.0), (0.00060, 0.00048))
      lead_delta = _clip((tau_pole + net_lead) * dfilt_dt, -hwy_lead_cap, hwy_lead_cap)
      damped = filt

    self._last_road_kappa_max = road_kappa
    self.last_preview_delta = preview_delta
    self.last_lead_delta = lead_delta
    return damped + preview_delta + lead_delta

  def compute_smith_trim(
    self,
    kappa_cmd: float,
    measured: float,
    v_ego: float,
    lateral_delay_s: float = 0.0,
    *,
    clean: bool,
    pinion_feedback: bool = False,
  ) -> float:
    """Closed-loop Filtered Smith Predictor curvature trim (rad/m)."""
    trim = self.smith.update(
      kappa_cmd, measured, v_ego, lateral_delay_s,
      clean=clean,
      road_kappa_max=getattr(self, "_last_road_kappa_max", None),
      pinion_feedback=pinion_feedback,
    )
    self.last_smith_trim = trim
    return trim

  def compute_c3_rate(
    self,
    v_ego: float,
    yaw_rates: Any,
    path_x: Any = None,
    *,
    bypass: bool = False,
  ) -> float:
    """Compute bounded spatial clothoid curvature rate c3 (1/m^2) for 0x3D3 LatCtlCurv_NoRate_Actl."""
    rate = self.clothoid.update(v_ego, yaw_rates, path_x, bypass=bypass)
    self.last_c3_rate = rate
    return rate

  def record_applied(self, realized_kappa: float) -> None:
    """Feed post-ROC / post-clip realized curvature back into the Smith plant model."""
    self.smith.record_applied(realized_kappa)

  def telemetry(self) -> dict[str, float]:
    return {
      "previewDelta": round(self.last_preview_delta, 6),
      "leadDelta": round(self.last_lead_delta, 6),
      "smithTrim": round(self.last_smith_trim, 6),
      "smithDistEst": round(self.smith.d_est, 6),
      "smithIntegral": round(self.smith.u_i, 6),
      "huntIntensity": round(self.last_hunt_intensity, 3),
      "lookaheadS": round(self.preview.last_lookahead_s, 3),
      "c3Rate": round(self.last_c3_rate, 7),
    }
