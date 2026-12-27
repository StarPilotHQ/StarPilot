"""Universal brand-agnostic LaneCenteringStrength auto-tuner for all non-Ford-angle vehicles.

Mirrors the proven Drive 2-18 lane ping-pong & persistent-drift loop from AviatorAngleAutoTuner
using 100% brand-agnostic signals (modelV2 lane lines, vEgo, desiredCurvature, steeringPressed):
- Backs off LaneCenteringStrength by -5% (-0.075) on >=4 alternating +/-10 cm straightaway swings
  within 14 s (with 1.5 s dashed-line dropout grace; ignores curves |kappa| > 0.0008).
- Boosts LaneCenteringStrength by +3% (+0.045) on persistent >=15 cm one-side drift held for
  4.5 s with zero ping-pong, keeping a conservative [1.20, 1.95] (80%-130%) auto-tune envelope
  on Galaxy's exact 1% (0.015) step grid.
- Pure O(1) in-memory math on the control loop; disk persistence runs asynchronously on a
  single background worker using exact-bytes CAS (`commit_exact`) throttled to >=120 s so
  manual Galaxy slider edits always win with a 60 s grace period.
"""
from __future__ import annotations

from collections import deque
import math
import threading

from opendbc.car.ford.values import CAR as FORD_CAR, FordFlags
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.saved_source import read_saved

KEY_LANE_STRENGTH = "LaneCenteringStrength"
STRENGTH_DEFAULT = 1.50
STRENGTH_UI_MIN = 0.50
STRENGTH_UI_MAX = 3.00
STRENGTH_AUTO_MIN = 1.20       # 80% floor (never starve centering into right-drift or corner cutting)
STRENGTH_AUTO_MAX = 1.95       # 130% ceiling
STRENGTH_STEP = 0.015          # exact 1% step anchored at 0.0

ENGAGED_SETTLE_S = 1.5
LANE_MIN_VEGO_MPS = 13.5       # ~30 mph minimum
LANE_MAX_CURV = 0.0008         # straights only (never mistake corner apexing for ping-pong)
LANE_PINGPONG_AMP_M = 0.10     # >= 10 cm alternating excursion past center
LANE_PINGPONG_WINDOW_S = 14.0
LANE_PINGPONG_MIN_REVERSALS = 4
LANE_PINGPONG_MIN_SPACING_S = 0.50
LANE_PINGPONG_MIN_DWELL_S = 0.20  # reject 1-2 frame 10 cm freeway line-jitter blips
LANE_PINGPONG_STEP_DOWN = -0.075  # -5%
LANE_DROPOUT_GRACE_S = 1.5
LANE_DRIFT_ERR_M = 0.20
LANE_DRIFT_DEADBAND_M = 0.08
LANE_DRIFT_HOLD_S = 5.5
LANE_DRIFT_UP_COOLDOWN_S = 180.0
LANE_DRIFT_STEP_UP = 0.045     # +3%
LANE_OSC_UP_BLOCK_S = 600.0    # block drift boost for 10 min after lane_pingpong backoff (Issue #37)
COOLDOWN_S = 30.0
MANUAL_GRACE_S = 60.0
PERSIST_INTERVAL_S = 120.0
LIVE_RAMP_RATE_PER_S = 0.03


def universal_lane_strength_autotune_eligible(cp) -> bool:
  """True for all vehicles whose LaneCenteringStrength is NOT already owned by Ford AviatorAngleAutoTuner."""
  if cp is None:
    return False
  try:
    if getattr(cp, "notCar", False) or getattr(cp, "passive", False) or getattr(cp, "dashcamOnly", False):
      return False
    brand = str(getattr(cp, "brand", ""))
    fp = str(getattr(cp, "carFingerprint", ""))
    if brand == "ford":
      # Ford angle cars already tune LaneCenteringStrength in AviatorAngleAutoTuner; Transit MK5 LKA uses universal.
      is_lka = (fp == str(FORD_CAR.FORD_TRANSIT_MK5)) or bool(int(getattr(cp, "flags", 0)) & int(FordFlags.LKA_STEERING))
      if not is_lka and bool(fp):
        return False
    return bool(fp)
  except (AttributeError, TypeError, ValueError):
    return False


def snap_strength(value: float, *, clamp_auto: bool = True) -> float:
  low = STRENGTH_AUTO_MIN if clamp_auto else STRENGTH_UI_MIN
  high = STRENGTH_AUTO_MAX if clamp_auto else STRENGTH_UI_MAX
  clamped = min(high, max(low, float(value)))
  steps = round(clamped / STRENGTH_STEP)
  snapped = round(steps * STRENGTH_STEP, 4)
  if snapped < low - 1e-9:
    snapped = round(snapped + STRENGTH_STEP, 4)
  elif snapped > high + 1e-9:
    snapped = round(snapped - STRENGTH_STEP, 4)
  return round(min(high, max(low, snapped)), 4)


def _format_strength(value: float) -> bytes:
  return str(round(float(value), 4)).encode()


class UniversalLaneStrengthAutoTuner:
  """Pure in-memory LaneCenteringStrength auto-tuner with non-blocking CAS persistence."""

  def __init__(self, initial_strength: float = STRENGTH_DEFAULT) -> None:
    val = round(float(initial_strength), 4) if (
      math.isfinite(initial_strength) and STRENGTH_UI_MIN <= initial_strength <= STRENGTH_UI_MAX
    ) else STRENGTH_DEFAULT
    self._lock = threading.Lock()
    self._t: float = 0.0
    self._engaged_s: float = 0.0
    self._enabled: bool = True
    self._target: float = val
    self._live: float = val
    self._known_disk: float = val
    self._last_raw: bytes | None = None
    self._last_update_t: float = -1e9
    self._last_persist_t: float = -1e9
    self._persist_retry_after_t: float = -1e9
    self._manual_grace_until: float = -1e9
    self._pending_write: float | None = None
    self._last_reason: str = ""
    self._persist_inflight: bool = False

    self._osc_side: int = 0
    self._osc_pending_side: int = 0
    self._osc_pending_s: float = 0.0
    self._osc_last_flip_t: float = -1e9
    self._osc_reversals: deque[float] = deque(maxlen=16)
    self._dropout_s: float = 0.0
    self._osc_up_block_until: float = -1e9
    self._drift_side: int = 0
    self._drift_s: float = 0.0
    self._drift_last_up_t: float = -1e9

  @property
  def target(self) -> float:
    with self._lock:
      return self._target

  @property
  def live(self) -> float:
    with self._lock:
      return self._live

  @property
  def last_reason(self) -> str:
    with self._lock:
      return self._last_reason

  def set_enabled(self, enabled: bool) -> None:
    with self._lock:
      enabled = bool(enabled)
      if not enabled and self._enabled:
        self._pending_write = None
        self._clear_detectors()
      self._enabled = enabled

  def _clear_detectors(self) -> None:
    self._osc_side = 0
    self._osc_pending_side = 0
    self._osc_pending_s = 0.0
    self._osc_reversals.clear()
    self._dropout_s = 0.0
    self._drift_side = 0
    self._drift_s = 0.0

  def reset_episode(self) -> None:
    with self._lock:
      self._engaged_s = 0.0
      self._clear_detectors()

  def sync_saved(self, saved_strength: float, raw_bytes: bytes | None = None, *, raw_readable: bool = False) -> None:
    """Sync from disk snapshot; detect external Galaxy edits immediately and grant 60 s grace."""
    if not math.isfinite(saved_strength) or not (STRENGTH_UI_MIN <= saved_strength <= STRENGTH_UI_MAX):
      return
    val = round(float(saved_strength), 4)
    with self._lock:
      if raw_readable or raw_bytes is not None:
        self._last_raw = raw_bytes
      if abs(val - self._known_disk) > 1e-6 and (self._pending_write is None or abs(val - self._pending_write) > 1e-6):
        self._target = val
        self._live = val
        self._known_disk = val
        self._pending_write = None
        self._clear_detectors()
        self._osc_up_block_until = -1e9
        self._manual_grace_until = self._t + MANUAL_GRACE_S
      elif not self._enabled:
        self._target = val
        self._live = val
        self._known_disk = val

  def _step(self, delta: float, reason: str) -> bool:
    if self._target < STRENGTH_AUTO_MIN - 1e-6 or self._target > STRENGTH_AUTO_MAX + 1e-6:
      return False
    candidate = snap_strength(self._target + delta, clamp_auto=True)
    if abs(candidate - self._target) < STRENGTH_STEP * 0.5:
      return False
    self._target = candidate
    self._last_update_t = self._t
    self._last_reason = reason
    if abs(candidate - self._known_disk) > 1e-6:
      self._pending_write = candidate
    return True

  def observe(
    self,
    *,
    dt: float,
    lat_active: bool,
    lane_centering_enabled: bool,
    v_ego: float,
    desired_curvature: float,
    steering_pressed: bool,
    lane_change: bool,
    lane_error_m: float | None,
  ) -> float:
    """Observe one frame (pure O(1) math, zero disk I/O) and return live smoothed strength."""
    if not (math.isfinite(dt) and dt > 0.0):
      return self.live
    with self._lock:
      self._t += dt
      max_step = LIVE_RAMP_RATE_PER_S * dt
      diff = self._target - self._live
      if abs(diff) <= max_step:
        self._live = self._target
      else:
        self._live += math.copysign(max_step, diff)

      if (not self._enabled or not lat_active or not lane_centering_enabled or steering_pressed or lane_change
          or not math.isfinite(v_ego) or not math.isfinite(desired_curvature)):
        self._engaged_s = 0.0
        self._clear_detectors()
        return self._live

      self._engaged_s += dt
      if self._engaged_s < ENGAGED_SETTLE_S:
        return self._live

      regime_ok = (v_ego >= LANE_MIN_VEGO_MPS and abs(desired_curvature) <= LANE_MAX_CURV)
      if not regime_ok:
        self._clear_detectors()
        return self._live

      if lane_error_m is None or not math.isfinite(lane_error_m):
        self._dropout_s += dt
        self._osc_pending_side = 0
        self._osc_pending_s = 0.0
        self._drift_s = 0.0
        self._drift_side = 0
        while self._osc_reversals and (self._t - self._osc_reversals[0]) > LANE_PINGPONG_WINDOW_S:
          self._osc_reversals.popleft()
        if self._dropout_s > LANE_DROPOUT_GRACE_S:
          self._osc_side = 0
          self._osc_reversals.clear()
        return self._live

      self._dropout_s = 0.0
      if abs(lane_error_m) >= LANE_PINGPONG_AMP_M:
        side = 1 if lane_error_m > 0.0 else -1
        if self._osc_pending_side == side:
          self._osc_pending_s += dt
        else:
          self._osc_pending_side = side
          self._osc_pending_s = dt
        if self._osc_pending_s >= LANE_PINGPONG_MIN_DWELL_S:
          if (self._osc_side != 0 and side != self._osc_side
              and (self._t - self._osc_last_flip_t) >= LANE_PINGPONG_MIN_SPACING_S):
            self._osc_reversals.append(self._t)
            self._osc_last_flip_t = self._t
            self._osc_side = side
            self._drift_s = 0.0
            self._drift_side = 0
          elif self._osc_side == 0:
            self._osc_side = side
            self._osc_last_flip_t = self._t
      else:
        self._osc_pending_side = 0
        self._osc_pending_s = 0.0

      while self._osc_reversals and (self._t - self._osc_reversals[0]) > LANE_PINGPONG_WINDOW_S:
        self._osc_reversals.popleft()

      if self._t < self._manual_grace_until or (self._t - self._last_update_t) < COOLDOWN_S:
        return self._live

      if len(self._osc_reversals) >= LANE_PINGPONG_MIN_REVERSALS:
        self._step(LANE_PINGPONG_STEP_DOWN, "lane_pingpong")
        self._osc_up_block_until = max(self._osc_up_block_until, self._t + LANE_OSC_UP_BLOCK_S)
        self._osc_reversals.clear()
        self._drift_s = 0.0
        self._drift_side = 0
      elif (not self._osc_reversals and self._t >= self._osc_up_block_until
            and (self._t - self._drift_last_up_t) >= LANE_DRIFT_UP_COOLDOWN_S
            and abs(lane_error_m) >= LANE_DRIFT_ERR_M):
        side = 1 if lane_error_m > 0.0 else -1
        if self._drift_side == side:
          self._drift_s += dt
        else:
          self._drift_side = side
          self._drift_s = dt
        if self._drift_s >= LANE_DRIFT_HOLD_S:
          if self._step(LANE_DRIFT_STEP_UP, f"lane_drift={lane_error_m:+.2f}m"):
            self._drift_last_up_t = self._t
          self._drift_s = 0.0
      elif abs(lane_error_m) < LANE_DRIFT_DEADBAND_M:
        self._drift_s = 0.0
        self._drift_side = 0

      return self._live

  def consume_pending_write(self) -> tuple[float, float, bytes | None] | None:
    """Return (old_val, new_val, expected_raw) when ready to persist (>=120 s throttle)."""
    with self._lock:
      if not self._enabled or self._pending_write is None or self._persist_inflight:
        return None
      if self._t < self._persist_retry_after_t:
        return None
      if self._last_persist_t >= 0 and (self._t - self._last_persist_t) < PERSIST_INTERVAL_S:
        return None
      if abs(self._pending_write - self._known_disk) <= 1e-6:
        self._pending_write = None
        return None
      return (self._known_disk, self._pending_write, self._last_raw)

  def mark_persisted(self, persisted_val: float, raw_bytes: bytes | None = None) -> None:
    with self._lock:
      val = round(float(persisted_val), 4)
      self._known_disk = val
      self._last_persist_t = self._t
      if raw_bytes is not None:
        self._last_raw = raw_bytes
      if self._pending_write is not None and abs(self._pending_write - val) <= 1e-6:
        self._pending_write = None

  def maybe_persist_async(self, params) -> bool:
    """Kick off a non-blocking CAS persist on a daemon thread if throttled write is ready."""
    pending = self.consume_pending_write()
    if pending is None or params is None:
      return False
    _, new_val, expected_raw = pending
    with self._lock:
      if self._persist_inflight:
        return False
      self._persist_inflight = True

    def _authorized() -> bool:
      safe, safe_ok = read_saved(params, "SafeMode", 8)
      if not safe_ok or safe not in (None, b"0"):
        return False
      auto_off, auto_ok = read_saved(params, "ForceAutoTuneOff", 8)
      return bool(auto_ok and auto_off in (None, b"0"))

    def _worker() -> None:
      try:
        raw_new = _format_strength(new_val)
        result = commit_exact(
          params,
          key=KEY_LANE_STRENGTH,
          max_bytes=16,
          raw=raw_new,
          expected=expected_raw,
          authorized=_authorized,
          temp_prefix=".lane-strength-autotune-",
        )
        if result.committed and result.verified:
          self.mark_persisted(new_val, raw_new)
        else:
          with self._lock:
            self._persist_retry_after_t = self._t + 30.0
      except Exception:
        with self._lock:
          self._persist_retry_after_t = self._t + 30.0
      finally:
        with self._lock:
          self._persist_inflight = False

    threading.Thread(target=_worker, name="lane-strength-persist", daemon=True).start()
    return True
