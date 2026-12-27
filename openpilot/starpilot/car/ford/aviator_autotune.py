"""Continuous online angle-steering auto-tuner for Lincoln Aviator (CD6).

Observes delay-aligned commanded vs. measured curvature during clean,
unsaturated, hands-free steering episodes and gently adapts the four canonical
Ford angle feel parameters (`FordLowSpeedFactor_ang`, `FordHighSpeedFactor_ang`,
`FordHighSpeedDampening_ang`, `lane_change_factor_high_ang`) while keeping full
compatibility with StarPilot Galaxy's live sliders and Auto Learn toggle.

Design invariants:
- Pure in-memory math on the 20 Hz lateral tick (zero Params/disk I/O).
- Persistence happens strictly through BluePilotInputs.refresh_settings() on
  card's background params_thread using exact-bytes CAS (`commit_exact`), so a
  concurrent manual edit in Galaxy always wins.
- Every persisted value is snapped to the exact manifest/UI step (0.01 or 0.05)
  inside conservative auto-tune bounds tighter than the manual slider limits.
- Strict anti-windup: never learns during engagement transients, driver press,
  opposing handwheel torque, PSCM limit/saturation, rate limiting, or deviation
  clipping.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import threading

KEY_LOW_SPEED = "FordLowSpeedFactor_ang"
KEY_HIGH_SPEED = "FordHighSpeedFactor_ang"
KEY_HIGH_DAMPENING = "FordHighSpeedDampening_ang"
KEY_LANE_CHANGE = "lane_change_factor_high_ang"
KEY_LANE_STRENGTH = "LaneCenteringStrength"

FORD_FEEL_KEYS = (
  KEY_LOW_SPEED,
  KEY_HIGH_SPEED,
  KEY_HIGH_DAMPENING,
  KEY_LANE_CHANGE,
)

AUTOTUNE_KEYS = (
  KEY_LOW_SPEED,
  KEY_HIGH_SPEED,
  KEY_HIGH_DAMPENING,
  KEY_LANE_CHANGE,
  KEY_LANE_STRENGTH,
)


@dataclass(frozen=True)
class ParamSpec:
  key: str
  default: float
  ui_min: float
  ui_max: float
  auto_min: float
  auto_max: float
  step: float
  max_update: float
  min_duration_s: float
  cooldown_s: float
  deadband_low: float
  deadband_high: float
  min_energy_s: float
  grid_origin: float | None = None


SPECS: dict[str, ParamSpec] = {
  KEY_LOW_SPEED: ParamSpec(
    key=KEY_LOW_SPEED,
    default=1.0,
    ui_min=0.5,
    ui_max=1.5,
    auto_min=0.75,
    auto_max=1.35,
    step=0.01,
    max_update=0.01,
    min_duration_s=3.5,   # 3.5 s of clean low/mid-speed cornering (multi-corner average, no single-turn whipsaw)
    cooldown_s=40.0,
    deadband_low=0.95,
    deadband_high=1.05,
    min_energy_s=3.5 * (0.0012 ** 2),
  ),
  KEY_HIGH_SPEED: ParamSpec(
    key=KEY_HIGH_SPEED,
    default=1.0,
    ui_min=0.5,
    ui_max=1.5,
    auto_min=0.75,
    auto_max=1.35,
    step=0.01,
    max_update=0.01,
    min_duration_s=3.5,   # 3.5 s of clean highway curves
    cooldown_s=40.0,
    deadband_low=0.95,
    deadband_high=1.05,
    min_energy_s=3.5 * (0.0010 ** 2),
  ),
  KEY_HIGH_DAMPENING: ParamSpec(
    key=KEY_HIGH_DAMPENING,
    default=1.0,
    ui_min=0.25,
    ui_max=1.25,
    auto_min=0.75,
    auto_max=1.05,
    step=0.01,
    max_update=0.01,
    min_duration_s=5.0,   # 5.0 s of clean highway straightaways
    cooldown_s=60.0,
    deadband_low=0.90,
    deadband_high=1.12,
    min_energy_s=5.0 * (0.00018 ** 2),
  ),
  KEY_LANE_CHANGE: ParamSpec(
    key=KEY_LANE_CHANGE,
    default=1.0,
    ui_min=0.85,
    ui_max=1.5,
    auto_min=1.00,
    auto_max=1.35,
    step=0.05,
    max_update=0.05,
    min_duration_s=1.5,   # 1.5 s of clean lane-change steering
    cooldown_s=20.0,
    deadband_low=0.94,
    deadband_high=1.06,
    min_energy_s=1.5 * (0.0005 ** 2),
  ),
  KEY_LANE_STRENGTH: ParamSpec(
    key=KEY_LANE_STRENGTH,
    default=1.5,          # 100% on StarPilot Galaxy Lane Centering Strength (0.015 per 1%)
    ui_min=0.5,
    ui_max=3.0,
    auto_min=1.20,        # 80% floor (never starve highway/curve centering into right-drift or corner cutting)
    auto_max=1.725,       # 115% ceiling (prevents Issue #10 130% post-curve curb pull on fast CAN-FD racks)
    step=0.015,           # exact 1% step grid anchored at 0.0 (feature_settings_owner.py)
    max_update=0.075,     # max 5% step per event
    min_duration_s=6.0,
    cooldown_s=30.0,
    deadband_low=0.95,
    deadband_high=1.05,
    min_energy_s=0.0,
    grid_origin=0.0,
  ),
}

# Cleanliness & timing constants
STEER_DT = 0.05                    # default 20 Hz tick (observe() supports 100 Hz dt=0.01 seamlessly)
ENGAGED_SETTLE_S = 1.5             # wait after engage/override before observing
MIN_VEGO_MPS = 9.5                 # ~21 mph minimum for clean yaw/pinion curvature
LOW_SPEED_MIN_MPS = 12.5           # ~28 mph lower edge for FordLowSpeedFactor_ang (avoid <28 mph windup)
LOW_SPEED_MAX_MPS = 19.0           # ~42.5 mph upper edge of low-speed curve regime
HIGH_SPEED_MIN_MPS = 22.0          # ~49 mph lower edge of highway regime
LANE_CHANGE_MIN_MPS = 15.0         # ~33.5 mph lower edge for lane-change tuning
MAX_ACCEL_MPS2 = 2.0               # ignore hard braking / hard launches
MAX_DRIVER_TORQUE_NM = 1.0         # ignore when hands exert >1 Nm on wheel
# Physical Ford PSCM / LKAS steering authority ceiling (opendbc/car/ford/values.py:27 ~2.0 m/s^2 max
# lateral accel; tight >10/km corners exceed LKAS rack/angle authority and require driver takeover).
FORD_LKAS_MAX_LAT_ACCEL_MPS2 = 2.0
FORD_LKAS_MAX_CURV = 0.010         # 10.0 /km (~100 m radius, ~31 deg wheel on CD6)
# Signal-quality & persistence gates so single-corner road camber or highway crown never chatter sliders.
CURVE_MIN_CORRELATION = 0.80       # minimum cmd/meas cosine similarity on curves & lane changes
STRAIGHT_MIN_CORRELATION = 0.85    # minimum AC (crown-removed) correlation on highway straights (rejects noisy OLS attenuation; Issues #30/#31)
STRAIGHT_UPWARD_MIN_CORRELATION = 0.90  # stricter correlation floor before stepping highway straight dampening UP (Issue #37)
STRAIGHT_UPWARD_MAX_RMS_RATIO = 0.85    # require true AC RMS ratio < 0.85 before stepping highway straight factor UP (prevents phase-lag yo-yo; Issue #37)
STRAIGHT_DC_MIN_CORRELATION = 0.70 # minimum uncentered correlation for severe DC-only understeer recovery
STRAIGHT_DC_SEVERE_UNDERSTEER = 0.65 # only recover severe DC understeer (<65%); ignore mild road-crown DC bias
CONFIRM_FAST_DEV = 0.195           # >=19.5% curve gain error adapts on 1st window; 5-19.5% needs 2 consecutive windows
STRAIGHT_CONFIRM_FAST_DEV = 0.35   # highway straights require 3 agreeing windows below 35% error (stops 0.93<->0.97 yo-yo)
CD6_CURVE_AUTO_MIN = 0.88          # calibrated CD6 M_plant is accurate to +-1.5% across 13-79 mph; cap auto drift tightly
CD6_CURVE_AUTO_MAX = 1.12
# Non-CD6 3-point Next-Gen Fords (Mach-E, F-150, Escape, etc.) blend low_gain -> mid_gain -> high_gain
# across 0.7/2.5/6.0 /km (city) and 0.5/1.4/2.6 /km (highway), with a built-in 1.30x low-speed curve gain.
# Learn low/high curve factors only where they actually dominate the 3-point curve and cap low-speed auto_max
# at 1.15x (1.30 * 1.15 = 1.495x) so gentle-sweeper dampening deficits can never wind up sharp city turns!
CD6_LOW_SPEED_MIN_CURV = 0.0015
CD6_HIGH_SPEED_MIN_CURV = 0.0010
NON_CD6_LOW_SPEED_MIN_CURV = 0.0022
NON_CD6_HIGH_SPEED_MIN_CURV = 0.0015
NON_CD6_LOW_SPEED_AUTO_MAX = 1.15
MAX_EPS_CURRENT_AMPS = 30.0        # pause learning under high EPS motor current / near-thermal load
EPS_CURRENT_SENTINEL_AMPS = 135.0  # 0xFFF NoDataExists on 0x082 SteMdule_I_Est decodes to 140.75 A
DEFAULT_DELAY_S = 0.28             # default transport dead-time L (paired with RACK_LPF_TAU_S=0.18 s)
MIN_DELAY_S = 0.08
MAX_DELAY_S = 0.60                 # real 2020 Aviator LiveDelay measures ~0.42-0.49 s
RACK_LPF_TAU_S = 0.18              # 1st-order EPS rack bandwidth (Drive 18 FOPDT R^2=0.973)
LEARNING_RATE = 0.12               # damped exponential gain step per update
LIVE_RAMP_RATE_PER_S = 0.02        # smooth in-memory factor transition (imperceptible)
MANUAL_OVERRIDE_GRACE_S = 60.0     # pause adapting a key after manual Galaxy change
PERSIST_INTERVAL_S = 120.0         # minimum seconds between disk writes per key (avoid flash fsync stalls)

# Highway straightaway oscillation (ping-pong) detector
# 12 s window catches both fast (0.5-1.0 Hz) and slow 0.20 Hz (5 s period) sway cleanly.
OSC_WINDOW_S = 12.0
OSC_ERROR_AMP = 0.00014            # rad/m AC tracking residual threshold (~1 deg wheel @ 70 mph; rejects 0.07/km ripples)
OSC_MIN_REVERSALS = 4              # >= 4 half-cycles in 12 s (>= 0.17 Hz hunting)
OSC_MIN_SPACING_S = 0.45           # reject >1.1 Hz pavement bump chatter while catching 0.17-1.0 Hz hunting
OSC_COOLDOWN_S = 30.0              # at most -0.04 per 120 s persist window (prevents runaway -0.08 drops)
OSC_UP_BLOCK_S = 900.0             # block upward highway gain nudges for 15 min after oscillation backoff (prevents Issue #37 yo-yo)
LANE_OSC_UP_BLOCK_S = 600.0        # block LaneCenteringStrength drift boost for 10 min after lane_pingpong backoff (Issue #37)
OSC_ENERGY_TAU_S = 4.0             # EMA window for verifying measured amplitude isn't pure understeer
OSC_ERR_DC_TAU_S = 8.0             # slow DC baseline so road-crown / angleOffset bias never mimics oscillation
OSC_MIN_MEAS_RATIO = 0.96          # require AC RMS(meas) >= 0.96 * AC RMS(cmd) so understeer never triggers oscillation
OSC_MIN_ERR_RMS = 0.00010          # require sustained oscillatory residual energy (>= 0.10/km), not calm 0.07/km tracking
OSC_MIN_ERR_RATIO = 0.48           # require AC residual >= 48% of AC measured motion (r <= ~0.88); never fire on r=0.92-0.96 tracking
_LEGACY_HIGH_DAMPENING_MIN = 0.50  # allow smooth upward recovery for devices stranded at old 0.50x auto_min
_LEGACY_LANE_STRENGTH_MAX = 1.95   # allow smooth downward recovery for devices auto-pushed up to old 130% auto_max

# Lateral lane-position ping-pong & persistent drift detector (LaneCenteringStrength)
LANE_MIN_VEGO_MPS = 13.5           # ~30 mph minimum for clean lane-position tuning
LANE_MAX_CURV = 0.0008             # straights only (never mistake corner apexing for straightaway hunting)
LANE_PINGPONG_AMP_M = 0.10         # >= 10 cm alternating excursion past lane center (catches 0.20 Hz hunting)
LANE_PINGPONG_WINDOW_S = 14.0      # 4 half-cycles at 0.20 Hz (5 s period) take ~10 s
LANE_PINGPONG_MIN_REVERSALS = 4    # >= 4 alternating left/right swings in 14 s
LANE_PINGPONG_MIN_SPACING_S = 0.50
LANE_PINGPONG_MIN_DWELL_S = 0.20   # reject 1-2 frame 10 cm freeway line-jitter blips (Route 2e Seg 21)
LANE_PINGPONG_STEP_DOWN = -0.075   # -5% on Galaxy Lane Centering Strength
LANE_DROPOUT_GRACE_S = 1.5         # hold reversal history across brief dashed-line dropouts
LANE_DRIFT_ERR_M = 0.20            # persistent >= 20 cm off-center (ignore mild 15-19 cm interstate crown; 2,000-mi audit)
LANE_DRIFT_DEADBAND_M = 0.08
LANE_DRIFT_HOLD_S = 5.5            # sustained 5.5 s clean drift with zero ping-pong
LANE_DRIFT_UP_COOLDOWN_S = 180.0   # 3 min spacing between upward drift boosts (prevents 24-min 85%->115% yo-yo)
LANE_DRIFT_STEP_UP = 0.045         # +3% on Galaxy Lane Centering Strength


def snap_to_step(value: float, spec: ParamSpec, *, clamp_auto: bool = True) -> float:
  low = spec.auto_min if clamp_auto else spec.ui_min
  high = spec.auto_max if clamp_auto else spec.ui_max
  origin = spec.ui_min if spec.grid_origin is None else spec.grid_origin
  clamped = min(high, max(low, float(value)))
  steps = round((clamped - origin) / spec.step)
  snapped = origin + steps * spec.step
  snapped = min(high, max(low, round(snapped, 4)))
  # Re-verify grid alignment after auto clamp
  steps = round((snapped - origin) / spec.step)
  snapped = round(origin + steps * spec.step, 4)
  if snapped < low - 1e-9:
    snapped = round(snapped + spec.step, 4)
  elif snapped > high + 1e-9:
    snapped = round(snapped - spec.step, 4)
  return round(snapped, 4)


def format_param(value: float) -> bytes:
  return str(round(float(value), 4)).encode()


class _BucketStats:
  __slots__ = (
    "duration_s",
    "sum_cmd_meas_dt",
    "sum_cmd_sq_dt",
    "sum_meas_sq_dt",
    "sum_cmd_dt",
    "sum_meas_dt",
    "last_update_t",
    "manual_grace_until",
    "streak_dir",
    "streak_count",
    "last_gain_ratio",
    "last_correlation",
    "rejected_low_corr",
  )

  def __init__(self) -> None:
    self.duration_s: float = 0.0
    self.sum_cmd_meas_dt: float = 0.0
    self.sum_cmd_sq_dt: float = 0.0
    self.sum_meas_sq_dt: float = 0.0
    self.sum_cmd_dt: float = 0.0
    self.sum_meas_dt: float = 0.0
    self.last_update_t: float = -1e9
    self.manual_grace_until: float = -1e9
    self.streak_dir: int = 0
    self.streak_count: int = 0
    self.last_gain_ratio: float | None = None
    self.last_correlation: float | None = None
    self.rejected_low_corr: int = 0

  def reset(self, *, clear_streak: bool = False) -> None:
    self.duration_s = 0.0
    self.sum_cmd_meas_dt = 0.0
    self.sum_cmd_sq_dt = 0.0
    self.sum_meas_sq_dt = 0.0
    self.sum_cmd_dt = 0.0
    self.sum_meas_dt = 0.0
    if clear_streak:
      self.streak_dir = 0
      self.streak_count = 0

  def add(self, cmd: float, meas: float, dt: float) -> None:
    self.duration_s += dt
    self.sum_cmd_meas_dt += cmd * meas * dt
    self.sum_cmd_sq_dt += cmd * cmd * dt
    self.sum_meas_sq_dt += meas * meas * dt
    self.sum_cmd_dt += cmd * dt
    self.sum_meas_dt += meas * dt


class AviatorAngleAutoTuner:
  """Continuous closed-loop online auto-tuner for Lincoln Aviator angle control."""

  def __init__(
    self,
    initial_values: dict[str, float] | None = None,
    *,
    is_cd6: bool = True,
    rack_lpf_tau_s: float = RACK_LPF_TAU_S,
  ) -> None:
    self._lock = threading.Lock()
    self._is_cd6: bool = bool(is_cd6)
    self._rack_lpf_tau_s: float = max(0.03, min(0.30, float(rack_lpf_tau_s)))
    self._low_speed_min_curv: float = CD6_LOW_SPEED_MIN_CURV if self._is_cd6 else NON_CD6_LOW_SPEED_MIN_CURV
    self._high_speed_min_curv: float = CD6_HIGH_SPEED_MIN_CURV if self._is_cd6 else NON_CD6_HIGH_SPEED_MIN_CURV
    self._t: float = 0.0
    self._engaged_s: float = 0.0
    self._prev_v_ego: float | None = None
    self._last_drive_mode: int | None = None
    self._enabled: bool = True

    # Delay-alignment command ring buffer: (t, kappa_cmd, v_ego, lane_change); 160 covers 1.6 s @ 100 Hz
    self._history: deque[tuple[float, float, float, bool]] = deque(maxlen=160)
    self._cmd_filt: float | None = None

    # Straightaway oscillation tracker
    self._osc_side: int = 0
    self._osc_last_flip_t: float = -1e9
    self._osc_reversals: deque[float] = deque(maxlen=16)
    self._osc_up_block_until: float = -1e9
    self._osc_cmd_sq_ema: float = 0.0
    self._osc_meas_sq_ema: float = 0.0
    self._osc_err_sq_ema: float = 0.0
    self._osc_cmd_dc: float = 0.0
    self._osc_meas_dc: float = 0.0

    # Lateral lane-position ping-pong & drift tracker (LaneCenteringStrength)
    self._lane_osc_side: int = 0
    self._lane_osc_pending_side: int = 0
    self._lane_osc_pending_s: float = 0.0
    self._lane_osc_last_flip_t: float = -1e9
    self._lane_osc_reversals: deque[float] = deque(maxlen=16)
    self._lane_dropout_s: float = 0.0
    self._lane_drift_side: int = 0
    self._lane_drift_s: float = 0.0
    self._lane_drift_last_up_t: float = -1e9

    self._targets: dict[str, float] = {}
    self._live: dict[str, float] = {}
    self._known_disk: dict[str, float] = {}
    self._last_persist_t: dict[str, float] = {}
    self._pending_writes: dict[str, float] = {}
    self._last_reasons: dict[str, str] = {}
    self._last_up_reasons: dict[str, str] = {}
    self._last_down_reasons: dict[str, str] = {}
    self._buckets: dict[str, _BucketStats] = {}

    for key, spec in SPECS.items():
      val = spec.default
      if initial_values is not None and key in initial_values:
        candidate = initial_values[key]
        if math.isfinite(candidate) and spec.ui_min <= candidate <= spec.ui_max:
          val = round(float(candidate), 4)
      self._targets[key] = val
      self._live[key] = val
      self._known_disk[key] = val
      self._last_persist_t[key] = -1e9
      self._buckets[key] = _BucketStats()

  @property
  def enabled(self) -> bool:
    with self._lock:
      return self._enabled

  def set_enabled(self, enabled: bool) -> None:
    with self._lock:
      enabled = bool(enabled)
      if not enabled and self._enabled:
        self._pending_writes.clear()
        self._cmd_filt = None
        for bucket in self._buckets.values():
          bucket.reset(clear_streak=True)
        self._osc_reversals.clear()
        self._osc_side = 0
        self._osc_cmd_sq_ema = 0.0
        self._osc_meas_sq_ema = 0.0
        self._osc_err_sq_ema = 0.0
        self._osc_cmd_dc = 0.0
        self._osc_meas_dc = 0.0
        self._lane_osc_reversals.clear()
        self._lane_osc_side = 0
        self._lane_osc_pending_side = 0
        self._lane_osc_pending_s = 0.0
        self._lane_dropout_s = 0.0
        self._lane_drift_side = 0
        self._lane_drift_s = 0.0
      self._enabled = enabled

  def load_initial(self, saved_values: dict[str, float]) -> None:
    """Warm-load existing saved Params at startup without triggering a manual-edit grace pause."""
    with self._lock:
      for key, spec in SPECS.items():
        if key not in saved_values:
          continue
        val = saved_values[key]
        if not math.isfinite(val) or not spec.ui_min <= val <= spec.ui_max:
          continue
        val = round(float(val), 4)
        self._targets[key] = val
        self._live[key] = val
        self._known_disk[key] = val
        self._pending_writes.pop(key, None)

  def get_last_reason(self, key: str, *, old_val: float | None = None, new_val: float | None = None) -> str:
    with self._lock:
      if old_val is not None and new_val is not None:
        if new_val < old_val - 1e-6 and key in self._last_down_reasons:
          return self._last_down_reasons[key]
        if new_val > old_val + 1e-6 and key in self._last_up_reasons:
          return self._last_up_reasons[key]
      return self._last_reasons.get(key, "")

  def sync_saved(self, saved_values: dict[str, float]) -> None:
    """Sync from Params snapshot; detect external Galaxy edits immediately."""
    with self._lock:
      now = self._t
      for key, spec in SPECS.items():
        if key not in saved_values:
          continue
        val = saved_values[key]
        if not math.isfinite(val) or not spec.ui_min <= val <= spec.ui_max:
          continue
        val = round(float(val), 4)
        # If disk value differs from both our known disk value and any pending
        # write, the user edited the slider (or hit Default) in Galaxy/UI.
        prev_disk = self._known_disk[key]
        pending = self._pending_writes.get(key)
        if abs(val - prev_disk) > 1e-6 and (pending is None or abs(val - pending) > 1e-6):
          self._targets[key] = val
          self._live[key] = val
          self._known_disk[key] = val
          self._pending_writes.pop(key, None)
          bucket = self._buckets[key]
          bucket.reset(clear_streak=True)
          bucket.manual_grace_until = now + MANUAL_OVERRIDE_GRACE_S
        elif not self._enabled:
          self._targets[key] = val
          self._live[key] = val
          self._known_disk[key] = val

  def get_factor(self, key: str) -> float:
    with self._lock:
      return self._live[key]

  def get_targets(self) -> dict[str, float]:
    with self._lock:
      return dict(self._targets)

  def consume_pending_writes(self) -> dict[str, tuple[float, float]]:
    """Return {key: (expected_old_value, new_value)} ready to persist on params_thread."""
    with self._lock:
      if not self._enabled or not self._pending_writes:
        return {}
      ready: dict[str, tuple[float, float]] = {}
      for key, new_val in list(self._pending_writes.items()):
        if self._t - self._last_persist_t[key] >= PERSIST_INTERVAL_S or self._last_persist_t[key] < 0:
          if abs(new_val - self._known_disk[key]) > 1e-6:
            ready[key] = (self._known_disk[key], new_val)
          else:
            del self._pending_writes[key]
      return ready

  def mark_persisted(self, key: str, persisted_val: float) -> None:
    with self._lock:
      val = round(float(persisted_val), 4)
      self._known_disk[key] = val
      self._last_persist_t[key] = self._t
      if key in self._pending_writes and abs(self._pending_writes[key] - val) <= 1e-6:
        del self._pending_writes[key]

  def reset_episode(self) -> None:
    with self._lock:
      self._engaged_s = 0.0
      self._history.clear()
      self._cmd_filt = None
      self._osc_side = 0
      self._osc_reversals.clear()
      self._osc_cmd_sq_ema = 0.0
      self._osc_meas_sq_ema = 0.0
      self._osc_err_sq_ema = 0.0
      self._osc_cmd_dc = 0.0
      self._osc_meas_dc = 0.0
      self._lane_osc_side = 0
      self._lane_osc_pending_side = 0
      self._lane_osc_pending_s = 0.0
      self._lane_osc_reversals.clear()
      self._lane_dropout_s = 0.0
      self._lane_drift_side = 0
      self._lane_drift_s = 0.0
      self._prev_v_ego = None

  def _lookup_delayed(self, delay_s: float, dt: float) -> tuple[float, float, bool] | None:
    hist = self._history
    n = len(hist)
    if n == 0:
      return None
    tol = max(dt, 0.01)
    target_t = self._t - delay_s
    if target_t < hist[0][0] - tol:
      return None
    # O(1) direct index probe for uniform-cadence history, with O(log N) binary-search fallback.
    guess = n - 1 - int(round(delay_s / max(dt, 1e-4)))
    if 0 <= guess < n and abs(hist[guess][0] - target_t) <= tol * 0.6:
      _, kappa, v, lc = hist[guess]
      return (kappa, v, lc)
    lo, hi = 0, n - 1
    while lo < hi:
      mid = (lo + hi) >> 1
      if hist[mid][0] < target_t:
        lo = mid + 1
      else:
        hi = mid
    best_idx = lo
    best_dt = abs(hist[lo][0] - target_t)
    if lo > 0:
      prev_dt = abs(hist[lo - 1][0] - target_t)
      if prev_dt < best_dt:
        best_dt = prev_dt
        best_idx = lo - 1
    if best_dt > tol * 1.5:
      return None
    _, kappa, v, lc = hist[best_idx]
    return (kappa, v, lc)

  def _effective_auto_min(self, key: str) -> float:
    spec = SPECS[key]
    if self._is_cd6 and key in (KEY_LOW_SPEED, KEY_HIGH_SPEED):
      return max(spec.auto_min, CD6_CURVE_AUTO_MIN)
    return spec.auto_min

  def _effective_auto_max(self, key: str) -> float:
    spec = SPECS[key]
    if key == KEY_LOW_SPEED and not self._is_cd6:
      return min(spec.auto_max, NON_CD6_LOW_SPEED_AUTO_MAX)
    if self._is_cd6 and key in (KEY_LOW_SPEED, KEY_HIGH_SPEED):
      return min(spec.auto_max, CD6_CURVE_AUTO_MAX)
    return spec.auto_max

  def _step_factor(self, key: str, delta: float, reason: str = "") -> bool:
    spec = SPECS[key]
    current = self._targets[key]
    eff_min = self._effective_auto_min(key)
    eff_max = self._effective_auto_max(key)
    recovering_legacy_damp = (
      key == KEY_HIGH_DAMPENING
      and delta > 0.0
      and (_LEGACY_HIGH_DAMPENING_MIN - 1e-6) <= current < (spec.auto_min - 1e-6)
    )
    # Allow devices previously auto-pushed outside the tightened curve bounds to walk smoothly back inside.
    recovering_legacy_curve_hi = (
      key in (KEY_LOW_SPEED, KEY_HIGH_SPEED)
      and delta < 0.0
      and (eff_max + 1e-6) < current <= (spec.auto_max + 1e-6)
    )
    recovering_legacy_curve_lo = (
      self._is_cd6
      and key in (KEY_LOW_SPEED, KEY_HIGH_SPEED)
      and delta > 0.0
      and (spec.auto_min - 1e-6) <= current < (eff_min - 1e-6)
    )
    # Allow devices previously auto-boosted into (115%, 130%] to step smoothly back down on lane ping-pong.
    recovering_legacy_lane_hi = (
      key == KEY_LANE_STRENGTH
      and delta < 0.0
      and (eff_max + 1e-6) < current <= (_LEGACY_LANE_STRENGTH_MAX + 1e-6)
    )
    if (
      (current < eff_min - 1e-6 and not recovering_legacy_damp and not recovering_legacy_curve_lo)
      or (current > eff_max + 1e-6 and not recovering_legacy_curve_hi and not recovering_legacy_lane_hi)
    ):
      # User manually pushed slider outside the conservative auto-tune envelope; respect it.
      return False
    max_step = 0.03 if recovering_legacy_damp else spec.max_update
    bounded_delta = max(-max_step, min(max_step, delta))
    if recovering_legacy_damp:
      # Walk smoothly upward (+0.01..0.03/step) back into [0.75, 1.15] instead of staying stranded at 0.50x.
      candidate = snap_to_step(min(spec.auto_min, current + bounded_delta), spec, clamp_auto=False)
    elif recovering_legacy_curve_lo:
      candidate = snap_to_step(min(eff_min, current + bounded_delta), spec, clamp_auto=False)
    elif recovering_legacy_curve_hi or recovering_legacy_lane_hi:
      candidate = snap_to_step(max(eff_max, current + bounded_delta), spec, clamp_auto=False)
    else:
      candidate = snap_to_step(max(eff_min, min(eff_max, current + bounded_delta)), spec, clamp_auto=True)
    if abs(candidate - current) < spec.step * 0.5:
      return False
    self._targets[key] = candidate
    self._buckets[key].last_update_t = self._t
    if reason:
      self._last_reasons[key] = reason
      if candidate > current:
        self._last_up_reasons[key] = reason
      elif candidate < current:
        self._last_down_reasons[key] = reason
    if abs(candidate - self._known_disk[key]) > 1e-6:
      self._pending_writes[key] = candidate
    return True

  def _ramp_live_factors(self, dt: float) -> None:
    max_step = LIVE_RAMP_RATE_PER_S * dt
    for key in AUTOTUNE_KEYS:
      target = self._targets[key]
      current = self._live[key]
      diff = target - current
      if abs(diff) <= max_step:
        self._live[key] = target
      else:
        self._live[key] = current + math.copysign(max_step, diff)

  def observe(
    self,
    *,
    dt: float = STEER_DT,
    lat_active: bool,
    v_ego: float,
    kappa_cmd: float,
    measured_curvature: float,
    lateral_delay_s: float,
    steering_pressed: bool,
    steering_torque: float,
    human_turn: bool,
    stall_blip: bool,
    pscm_lim: int,
    hard_sat: bool,
    angle_rate_limited: bool,
    deviation_limited: bool,
    lane_change: bool,
    eps_current_amps: float = 0.0,
    chassis_drive_mode: int = 0,
    a_ego: float | None = None,
    lane_centering_enabled: bool = False,
    lane_error_m: float | None = None,
    damper_active: bool = False,
    road_straight: bool = True,
  ) -> None:
    """Ingest one lateral frame (20 Hz or 100 Hz) and adapt Aviator angle factors if clean."""
    if not (math.isfinite(dt) and dt > 0.0):
      return
    with self._lock:
      self._t += dt
      self._ramp_live_factors(dt)

      if not self._enabled:
        self._engaged_s = 0.0
        self._history.clear()
        self._cmd_filt = None
        self._prev_v_ego = v_ego if math.isfinite(v_ego) else None
        return

      if not all(math.isfinite(x) for x in (v_ego, kappa_cmd, measured_curvature, steering_torque, eps_current_amps)):
        self._engaged_s = 0.0
        self._history.clear()
        self._cmd_filt = None
        self._prev_v_ego = None
        return

      drive_mode_changed = (self._last_drive_mode is not None and chassis_drive_mode != self._last_drive_mode)
      self._last_drive_mode = chassis_drive_mode
      if drive_mode_changed:
        self._engaged_s = 0.0
        self._history.clear()
        self._cmd_filt = None
        self._osc_side = 0
        self._osc_reversals.clear()
        self._osc_cmd_sq_ema = 0.0
        self._osc_meas_sq_ema = 0.0
        self._osc_err_sq_ema = 0.0
        self._osc_cmd_dc = 0.0
        self._osc_meas_dc = 0.0
        for bucket in self._buckets.values():
          bucket.reset(clear_streak=True)

      # Prefer Kalman-filtered a_ego from CarState: at 100 Hz (dt=0.01 s), raw 50 Hz
      # speed quantization steps (0.03 m/s) otherwise look like 3.0 m/s^2 accel spikes.
      if a_ego is not None and math.isfinite(a_ego):
        accel_est = abs(a_ego)
      else:
        accel_est = 0.0 if self._prev_v_ego is None else abs(v_ego - self._prev_v_ego) / max(dt, STEER_DT)
      self._prev_v_ego = v_ego

      abs_amps = abs(eps_current_amps)
      eps_current_ok = (abs_amps < MAX_EPS_CURRENT_AMPS) or (abs_amps >= EPS_CURRENT_SENTINEL_AMPS)

      # Any disengagement, driver intervention, saturation, high motor current, or limit clip
      # resets the clean-observation window so we never wind up against a physical wall.
      clean_frame = (
        lat_active
        and not steering_pressed
        and not human_turn
        and not stall_blip
        and abs(steering_torque) < MAX_DRIVER_TORQUE_NM
        and eps_current_ok
        and pscm_lim == 0
        and not hard_sat
        and not angle_rate_limited
        and not deviation_limited
        and v_ego >= MIN_VEGO_MPS
        and accel_est < MAX_ACCEL_MPS2
      )
      if not clean_frame:
        self._engaged_s = 0.0
        self._history.clear()
        self._cmd_filt = None
        self._osc_side = 0
        self._osc_reversals.clear()
        self._osc_cmd_sq_ema = 0.0
        self._osc_meas_sq_ema = 0.0
        self._osc_err_sq_ema = 0.0
        self._osc_cmd_dc = 0.0
        self._osc_meas_dc = 0.0
        self._lane_osc_side = 0
        self._lane_osc_pending_side = 0
        self._lane_osc_pending_s = 0.0
        self._lane_osc_reversals.clear()
        self._lane_dropout_s = 0.0
        self._lane_drift_side = 0
        self._lane_drift_s = 0.0
        return

      self._engaged_s += dt
      self._history.append((self._t, kappa_cmd, v_ego, bool(lane_change)))
      if self._engaged_s < ENGAGED_SETTLE_S:
        return

      # Lateral lane-position ping-pong & persistent drift auto-tuning (LaneCenteringStrength)
      lane_regime_ok = (lane_centering_enabled and not lane_change and v_ego >= LANE_MIN_VEGO_MPS
                        and abs(kappa_cmd) <= LANE_MAX_CURV)
      if lane_regime_ok and lane_error_m is not None and math.isfinite(lane_error_m):
        self._lane_dropout_s = 0.0
        self._observe_lane_centering(lane_error_m, dt)
      elif lane_regime_ok:
        # Hold oscillation history across brief dashed/faded lane-line dropouts.
        self._lane_dropout_s += dt
        self._lane_osc_pending_side = 0
        self._lane_osc_pending_s = 0.0
        self._lane_drift_s = 0.0
        self._lane_drift_side = 0
        while self._lane_osc_reversals and (self._t - self._lane_osc_reversals[0]) > LANE_PINGPONG_WINDOW_S:
          self._lane_osc_reversals.popleft()
        if self._lane_dropout_s > LANE_DROPOUT_GRACE_S:
          self._lane_osc_side = 0
          self._lane_osc_reversals.clear()
      else:
        self._lane_dropout_s = 0.0
        self._lane_osc_side = 0
        self._lane_osc_pending_side = 0
        self._lane_osc_pending_s = 0.0
        self._lane_osc_reversals.clear()
        self._lane_drift_side = 0
        self._lane_drift_s = 0.0

      delay = lateral_delay_s if (math.isfinite(lateral_delay_s) and MIN_DELAY_S <= lateral_delay_s <= MAX_DELAY_S) else DEFAULT_DELAY_S
      delayed = self._lookup_delayed(delay, dt)
      if delayed is None:
        return
      cmd_d, v_d, lc_d = delayed
      # Filter delayed command through this platform's physical 1st-order EPS rack bandwidth
      # so high-frequency phase-lead/preview spikes never bias gain_ratio without over-filtering fast CAN-FD racks.
      if self._cmd_filt is None:
        self._cmd_filt = cmd_d
      else:
        alpha_rack = 1.0 - math.exp(-dt / self._rack_lpf_tau_s)
        self._cmd_filt += alpha_rack * (cmd_d - self._cmd_filt)
      cmd_f = self._cmd_filt
      abs_cmd = abs(cmd_f)
      same_sign = (cmd_f * measured_curvature) > 0.0

      # 1. Active lane-change regime
      if lc_d and lane_change:
        if v_d >= LANE_CHANGE_MIN_MPS and abs_cmd >= 0.0005 and not damper_active:
          self._observe_gain_bucket(KEY_LANE_CHANGE, cmd_f, measured_curvature, dt)
        return

      # Never treat turns beyond Ford's physical LKAS/EPS ceiling (>10 /km or >2.0 m/s^2) as understeer.
      within_lkas_authority = (
        abs_cmd <= FORD_LKAS_MAX_CURV
        and (abs_cmd * v_d * v_d) <= (FORD_LKAS_MAX_LAT_ACCEL_MPS2 + 1e-6)
      )

      # 2. Low/mid-speed curve regime (FordLowSpeedFactor_ang)
      if (LOW_SPEED_MIN_MPS <= v_d <= LOW_SPEED_MAX_MPS and abs_cmd >= self._low_speed_min_curv
          and within_lkas_authority and not damper_active):
        self._observe_gain_bucket(KEY_LOW_SPEED, cmd_f, measured_curvature, dt)
        return

      # 3. High-speed curve regime (FordHighSpeedFactor_ang)
      if (v_d >= HIGH_SPEED_MIN_MPS and abs_cmd >= self._high_speed_min_curv
          and within_lkas_authority and not damper_active):
        self._observe_gain_bucket(KEY_HIGH_SPEED, cmd_f, measured_curvature, dt)
        return

      # 4. High-speed straightaway regime (FordHighSpeedDampening_ang)
      if v_d >= HIGH_SPEED_MIN_MPS and road_straight and abs_cmd <= 0.00050:
        # Compare measured curvature against FOPDT-aligned cmd_f (L + RACK_LPF_TAU_S) ONLY on true
        # straightaways (road_straight=True, <=0.50 /km) so gentle freeway curves never false-trigger
        # straightaway oscillation backoffs (Issue #14).
        self._observe_straight_oscillation(cmd_f, measured_curvature, dt)
        # Keep the full continuous straightaway waveform (no zero-crossing or same-sign chopping)
        # so road-crown DC removal computes exact unbiased AC covariance; restrict gain-ratio
        # learning to genuine straightaways (road_straight=True, <=0.00042 rad/m) so gentle
        # highway sweepers / curve transitions never ratchet straightaway dampening upward.
        if not damper_active and abs_cmd <= 0.00042:
          self._observe_gain_bucket(KEY_HIGH_DAMPENING, cmd_f, measured_curvature, dt)
      elif not road_straight or abs_cmd > 0.00055:
        self._osc_reversals.clear()
        self._osc_side = 0

  def _observe_straight_oscillation(self, cmd_d: float, meas: float, dt: float) -> None:
    alpha_dc = 1.0 - math.exp(-dt / OSC_ERR_DC_TAU_S)
    self._osc_cmd_dc += alpha_dc * (cmd_d - self._osc_cmd_dc)
    self._osc_meas_dc += alpha_dc * (meas - self._osc_meas_dc)
    cmd_ac = cmd_d - self._osc_cmd_dc
    meas_ac = meas - self._osc_meas_dc
    err = meas_ac - cmd_ac
    alpha_e = 1.0 - math.exp(-dt / OSC_ENERGY_TAU_S)
    self._osc_cmd_sq_ema += alpha_e * (cmd_ac * cmd_ac - self._osc_cmd_sq_ema)
    self._osc_meas_sq_ema += alpha_e * (meas_ac * meas_ac - self._osc_meas_sq_ema)
    self._osc_err_sq_ema += alpha_e * (err * err - self._osc_err_sq_ema)
    if abs(err) >= OSC_ERROR_AMP:
      side = 1 if err > 0.0 else -1
      if self._osc_side != 0 and side != self._osc_side and (self._t - self._osc_last_flip_t) >= OSC_MIN_SPACING_S:
        self._osc_reversals.append(self._t)
        self._osc_last_flip_t = self._t
        self._osc_side = side
      elif self._osc_side == 0:
        self._osc_side = side
        self._osc_last_flip_t = self._t

    while self._osc_reversals and (self._t - self._osc_reversals[0]) > OSC_WINDOW_S:
      self._osc_reversals.popleft()

    spec = SPECS[KEY_HIGH_DAMPENING]
    bucket = self._buckets[KEY_HIGH_DAMPENING]
    if (
      len(self._osc_reversals) >= OSC_MIN_REVERSALS
      and self._t >= bucket.manual_grace_until
      and (self._t - bucket.last_update_t) >= OSC_COOLDOWN_S
    ):
      rms_cmd = math.sqrt(max(self._osc_cmd_sq_ema, 0.0))
      rms_meas = math.sqrt(max(self._osc_meas_sq_ema, 0.0))
      rms_err = math.sqrt(max(self._osc_err_sq_ema, 0.0))
      # Genuine hunting/phase-lag oscillation has sustained AC residual energy (>= 0.10/km) that
      # represents a substantial fraction of measured AC motion (>= 48%, excluding calm r=0.92-0.96
      # highway tracking) and AC measured amplitude comparable to or exceeding AC command amplitude;
      # pure understeer or DC crown bias must NEVER ratchet dampening down.
      if (rms_meas >= OSC_ERROR_AMP and rms_err >= OSC_MIN_ERR_RMS
          and rms_err >= OSC_MIN_ERR_RATIO * rms_meas
          and (rms_cmd < 1e-6 or rms_meas >= OSC_MIN_MEAS_RATIO * rms_cmd)):
        self._step_factor(KEY_HIGH_DAMPENING, -spec.step, reason="oscillation")
        self._osc_up_block_until = self._t + OSC_UP_BLOCK_S
        bucket.reset()
      self._osc_reversals.clear()

  def _observe_lane_centering(self, lane_error_m: float, dt: float) -> None:
    """Back off LaneCenteringStrength on lane ping-pong; gently boost on persistent one-side drift."""
    spec = SPECS[KEY_LANE_STRENGTH]
    bucket = self._buckets[KEY_LANE_STRENGTH]

    if abs(lane_error_m) >= LANE_PINGPONG_AMP_M:
      side = 1 if lane_error_m > 0.0 else -1
      if self._lane_osc_pending_side == side:
        self._lane_osc_pending_s += dt
      else:
        self._lane_osc_pending_side = side
        self._lane_osc_pending_s = dt
      if self._lane_osc_pending_s >= LANE_PINGPONG_MIN_DWELL_S:
        if (self._lane_osc_side != 0 and side != self._lane_osc_side
            and (self._t - self._lane_osc_last_flip_t) >= LANE_PINGPONG_MIN_SPACING_S):
          self._lane_osc_reversals.append(self._t)
          self._lane_osc_last_flip_t = self._t
          self._lane_osc_side = side
          self._lane_drift_s = 0.0
          self._lane_drift_side = 0
        elif self._lane_osc_side == 0:
          self._lane_osc_side = side
          self._lane_osc_last_flip_t = self._t
    else:
      self._lane_osc_pending_side = 0
      self._lane_osc_pending_s = 0.0

    while self._lane_osc_reversals and (self._t - self._lane_osc_reversals[0]) > LANE_PINGPONG_WINDOW_S:
      self._lane_osc_reversals.popleft()

    if self._t < bucket.manual_grace_until or (self._t - bucket.last_update_t) < spec.cooldown_s:
      return

    if len(self._lane_osc_reversals) >= LANE_PINGPONG_MIN_REVERSALS:
      self._step_factor(KEY_LANE_STRENGTH, LANE_PINGPONG_STEP_DOWN, reason="lane_pingpong")
      self._osc_up_block_until = max(self._osc_up_block_until, self._t + LANE_OSC_UP_BLOCK_S)
      self._lane_osc_reversals.clear()
      self._lane_drift_s = 0.0
      self._lane_drift_side = 0
      return

    if (not self._lane_osc_reversals and self._t >= self._osc_up_block_until
        and (self._t - self._lane_drift_last_up_t) >= LANE_DRIFT_UP_COOLDOWN_S
        and abs(lane_error_m) >= LANE_DRIFT_ERR_M):
      side = 1 if lane_error_m > 0.0 else -1
      if self._lane_drift_side == side:
        self._lane_drift_s += dt
      else:
        self._lane_drift_side = side
        self._lane_drift_s = dt
      if self._lane_drift_s >= LANE_DRIFT_HOLD_S:
        if self._step_factor(KEY_LANE_STRENGTH, LANE_DRIFT_STEP_UP, reason=f"lane_drift={lane_error_m:+.2f}m"):
          self._lane_drift_last_up_t = self._t
        self._lane_drift_s = 0.0
    elif abs(lane_error_m) < LANE_DRIFT_DEADBAND_M:
      self._lane_drift_s = 0.0
      self._lane_drift_side = 0

  def get_diagnostics(self) -> dict[str, dict[str, float | int | None]]:
    """Return lightweight per-parameter learning diagnostics (thread-safe)."""
    with self._lock:
      out: dict[str, dict[str, float | int | None]] = {}
      for key in AUTOTUNE_KEYS:
        b = self._buckets[key]
        out[key] = {
          "target": self._targets[key],
          "live": round(self._live[key], 4),
          "lastGainRatio": round(b.last_gain_ratio, 4) if b.last_gain_ratio is not None else None,
          "lastCorrelation": round(b.last_correlation, 4) if b.last_correlation is not None else None,
          "streakDir": b.streak_dir,
          "streakCount": b.streak_count,
          "rejectedLowCorr": b.rejected_low_corr,
        }
      return out

  def _observe_gain_bucket(self, key: str, cmd_d: float, meas: float, dt: float) -> None:
    spec = SPECS[key]
    bucket = self._buckets[key]
    if self._t < bucket.manual_grace_until:
      return
    bucket.add(cmd_d, meas, dt)
    if bucket.duration_s < spec.min_duration_s or bucket.sum_cmd_sq_dt < spec.min_energy_s:
      return
    if (self._t - bucket.last_update_t) < spec.cooldown_s:
      return

    dur = max(bucket.duration_s, 1e-6)
    c2 = bucket.sum_cmd_sq_dt
    m2 = bucket.sum_meas_sq_dt
    cm = bucket.sum_cmd_meas_dt
    if c2 <= 1e-18 or m2 <= 1e-18:
      bucket.reset(clear_streak=True)
      return

    straight_rms_ratio: float | None = None
    if key == KEY_HIGH_DAMPENING:
      # On highway straightaways, separate constant road-crown / angleOffset DC bias from active
      # steering corrections and use unbiased AC OLS (cov_cm / var_c) rather than sqrt(var_m / var_c),
      # which divides by correlation r and falsely inflates noisy windows into apparent oversteer.
      # For upward steps (apparent understeer), also verify sqrt(var_m / var_c) < 0.96 so OLS
      # attenuation bias on noisy straights can never push FordHighSpeedDampening_ang UP into oscillation (Issues #30/#31).
      mean_c = bucket.sum_cmd_dt / dur
      mean_m = bucket.sum_meas_dt / dur
      mean_c2 = c2 / dur
      mean_m2 = m2 / dur
      mean_cm = cm / dur
      var_c = max(0.0, mean_c2 - mean_c * mean_c)
      var_m = max(0.0, mean_m2 - mean_m * mean_m)
      cov_cm = mean_cm - mean_c * mean_m
      if var_c >= 0.25 * mean_c2 and var_m > 1e-15:
        corr = cov_cm / math.sqrt(var_c * var_m)
        min_corr = STRAIGHT_MIN_CORRELATION
        gain_ratio = cov_cm / var_c
        straight_rms_ratio = math.sqrt(var_m / var_c)
      else:
        # Pure-DC straightaway windows are dominated by road crown & angleOffsetDeg drift (+-0.12/km);
        # only allow recovery from severe understeer (< 65%, e.g. legacy 0.50x stranded devices)
        # and never ratchet dampening downward from DC road-crown bias.
        corr = cm / math.sqrt(c2 * m2)
        min_corr = STRAIGHT_DC_MIN_CORRELATION
        dc_ols = cm / c2
        if not (math.isfinite(dc_ols) and dc_ols < STRAIGHT_DC_SEVERE_UNDERSTEER):
          bucket.reset(clear_streak=True)
          if math.isfinite(corr):
            bucket.last_correlation = corr
          return
        gain_ratio = dc_ols
    else:
      corr = cm / math.sqrt(c2 * m2)
      min_corr = CURVE_MIN_CORRELATION
      gain_ratio = cm / c2

    bucket.reset()
    if not (math.isfinite(corr) and math.isfinite(gain_ratio)):
      bucket.streak_dir = 0
      bucket.streak_count = 0
      return

    bucket.last_correlation = corr
    if corr < min_corr:
      bucket.rejected_low_corr += 1
      bucket.streak_dir = 0
      bucket.streak_count = 0
      return

    if gain_ratio <= 0.25 or gain_ratio >= 4.0:
      bucket.streak_dir = 0
      bucket.streak_count = 0
      return

    bucket.last_gain_ratio = gain_ratio
    if spec.deadband_low <= gain_ratio <= spec.deadband_high:
      bucket.streak_dir = 0
      bucket.streak_count = 0
      return

    # Mild errors (5-12% outside unity) require 2 consecutive agreeing windows to avoid single-corner
    # camber or transient noise drift; large miscalibrations (>=12%) adapt immediately.
    err_dir = 1 if gain_ratio < 1.0 else -1
    if bucket.streak_dir == err_dir:
      bucket.streak_count += 1
    else:
      bucket.streak_dir = err_dir
      bucket.streak_count = 1
    fast_dev = STRAIGHT_CONFIRM_FAST_DEV if key == KEY_HIGH_DAMPENING else CONFIRM_FAST_DEV
    if abs(gain_ratio - 1.0) < fast_dev and bucket.streak_count < 2:
      return

    # If gain_ratio < 1 (understeer), desired_scale = 1/gain_ratio > 1 -> nudge factor UP.
    # If gain_ratio > 1 (oversteer), desired_scale = 1/gain_ratio < 1 -> nudge factor DOWN.
    current = self._targets[key]
    desired = current / gain_ratio
    delta = LEARNING_RATE * (desired - current)
    if key == KEY_HIGH_DAMPENING and delta > 0.0:
      if self._t < self._osc_up_block_until:
        return
      if straight_rms_ratio is not None and (
          straight_rms_ratio >= STRAIGHT_UPWARD_MAX_RMS_RATIO or corr < STRAIGHT_UPWARD_MIN_CORRELATION):
        bucket.streak_dir = 0
        bucket.streak_count = 0
        return
    # Never let a stranded low FordHighSpeedDampening_ang (<0.75) cross-contaminate curve factors upward.
    if (key in (KEY_LOW_SPEED, KEY_HIGH_SPEED) and delta > 0.0
        and self._targets[KEY_HIGH_DAMPENING] < SPECS[KEY_HIGH_DAMPENING].auto_min - 1e-6):
      return
    if abs(delta) < spec.step:
      delta = math.copysign(spec.step, delta)
    if self._step_factor(key, delta, reason=f"gain_ratio={gain_ratio:.3f},r={corr:.2f}"):
      bucket.streak_count = 0
