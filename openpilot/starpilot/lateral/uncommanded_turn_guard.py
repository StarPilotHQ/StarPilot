"""Guard against following turning lead vehicles when no turn signal is active.

When end-to-end modelV2 sees a lead vehicle slow and turn into a driveway or side street,
it can predict an uncommanded turnLeft/turnRight desire or bend its planned path off a
straight lane even though no turn signal or lane change is active. This guard requires
corroboration from a recently tracked outward/slowing lead vehicle and caps ONLY the
uncommanded turn-direction curvature near the straight-through baseline while:
  - Never interfering with intentional unsignaled turns on empty roads (no turning lead),
  - Immediately standing down on blinker (+ post-blinker unwind grace) or lane change,
  - Quickly yielding if the driver applies steering torque into the turn direction (without
    waiting for steeringPressed debounce), while holding firm when the driver fights the pull,
  - Never interfering with real road curves (heading-invariant 3-point lane curvature check),
  - Smoothly releasing on disarm (zero single-frame curvature jumps) and locking out re-arm
    after MAX_CONTINUOUS_HOLD_S until the trigger clears,
  - Returning desired_curvature bit-for-bit unchanged during normal driving.
"""
from __future__ import annotations

import math
from typing import Any

from openpilot.cereal import log
from openpilot.common.realtime import DT_CTRL

ARM_SPEED_MPS = 5.0                  # ~11 mph minimum to arm Triggers A/B (allow slow parking/driveway maneuvers)
DISARM_SPEED_MPS = 3.0               # ~6.7 mph hysteresis floor once Triggers A/B armed
LOW_SPEED_ARM_MPS = 1.5              # ~3.4 mph minimum for Trigger C (stoplight/intersection departing lead)
LOW_SPEED_TRIGGER_MAX_MPS = 8.0      # ~17.9 mph ceiling for Trigger C (never fire on 25+ mph sweeping roads)
LOW_SPEED_DISARM_MPS = 0.8           # ~1.8 mph hysteresis floor once Trigger C armed
LEAD_TRACK_MIN_SPEED_MPS = 0.5       # keep tracking centered lead baseline while rolling off a stoplight
POST_BLINKER_GRACE_S = 3.5           # let an auto-cancelled blinkered turn finish unwinding
POST_MANUAL_TURN_GRACE_S = 3.0       # never fight intentional unsignaled manual turns
MANUAL_WHEEL_ANGLE_DEG = 40.0        # large manual wheel input triggers manual-turn grace
DRIVER_ASSIST_TORQUE_NM = 0.55       # gentle torque into turn dir yields after brief confirmation (Nm platforms)
DRIVER_ASSIST_FAST_TORQUE_NM = 0.85  # strong torque into turn dir yields immediately (Nm platforms)
DRIVER_ASSIST_RATE_DEG_S = 18.0      # fast physical wheel-rate assist yield (all brands, +LEFT / -RIGHT)
DRIVER_ASSIST_SLOW_RATE_DEG_S = 6.0  # gentle physical wheel-rate assist yield with hold debounce
DRIVER_ASSIST_HOLD_S = 0.08          # debounce for gentle torque/rate (well below steeringPressed lag)

# Desire prediction indices (4 time horizons x 8 desires, matching signal_turn.py)
_DESIRE_TURN_LEFT = int(log.Desire.turnLeft)
_DESIRE_TURN_RIGHT = int(log.Desire.turnRight)
_DESIRE_LANE_CHANGE_LEFT = int(log.Desire.laneChangeLeft)
_DESIRE_LANE_CHANGE_RIGHT = int(log.Desire.laneChangeRight)
TURN_PRED_ARM_PROB = 0.45
TURN_PRED_HOLD_PROB = 0.25
TURN_PRED_OPPOSITE_MAX = 0.25
BASELINE_QUIET_PROB = 0.22

# Trigger D: Unblinkered lane-swerve / around-slow-lead guard (Issue #17 Mach-E safety fix)
SWERVE_MIN_SPEED_MPS = 1.5           # ~3.4 mph (active even at 10 mph slow-traffic crawl)
SWERVE_STRAIGHT_LANE_MAX_K = 0.0022  # straight-road confirmation on lane lines or road edges
SWERVE_EXCESS_CURV_K = 0.0045        # sharp <= 220 m radius pull off a confirmed straight road
SWERVE_LEAD_EXCESS_K = 0.0028        # moderate pull around a close slower/stopped in-lane lead (Issue #20)
SWERVE_DESIRE_PROB = 0.35            # unblinkered laneChange or turn desire corroboration
SWERVE_DESIRE_EXCESS_K = 0.0025      # excess curvature when paired with unblinkered LC/turn desire
SWERVE_LEAD_MAX_DIST_M = 28.0        # in-lane slower/slowing lead directly ahead
SWERVE_LEAD_MAX_Y_M = 1.25
SWERVE_LEAD_LOW_SPEED_MAX_MPS = 8.5  # ~19 mph slow approach behind a car at a light
SWERVE_CROSS_DIV_Y_M = 0.50          # planned path crossing a confident painted lane line
SWERVE_SIDE_LINE_MIN_PROB = 0.55

# Curvature baseline & straight-through envelope
BASELINE_TAU_S = 1.2
PRE_CURVE_ABORT_K = 0.0028           # already in a genuine sharp curve before turn pull rose
LANE_CURVE_CONFIRM_PROB = 0.55       # both lines confident & curving -> real curve, do not arm
SINGLE_LINE_CURVE_CONFIRM_PROB = 0.55  # single confident line curving sharply -> real curve
LEAD_DECURVE_MIN_PROB = 0.20         # subtract lane curvature even across brief curve-entry line dips
LANE_CURVE_CONFIRM_K = 0.0020
SINGLE_LINE_CURVE_CONFIRM_K = 0.0022
ROAD_EDGE_CURVE_MAX_STD = 0.70
ROAD_EDGE_SINGLE_MAX_STD = 0.55
ROAD_EDGE_CURVE_CONFIRM_K = 0.0022
VISIBLE_LANE_MIN_PROB = 0.45
MIN_LANE_WIDTH_M = 2.4
MAX_LANE_WIDTH_M = 5.2
GUARD_MARGIN_K = 0.0008              # +-0.8 /km headroom for normal lane centering
REF_CLAMP_K = 0.0015

# Turning-lead geometry corroboration (required to prevent fighting intentional unsignaled turns)
LEAD_MIN_PROB = 0.40
LEAD_MAX_DIST_M = 55.0
LEAD_EXIT_Y_M = 0.55                 # outward lateral offset + clear outward drift
LEAD_OUTWARD_DELTA_M = 0.35
LEAD_WIDE_EXIT_Y_M = 0.80            # already far outward + slowing or continuing outward
LEAD_SLOW_DELTA_MPS = 2.0
LEAD_MEMORY_S = 3.5                  # lead often exits FOV 1-2.5 s before model curvature peaks
LEAD_PULL_STRAIGHT_LANE_MAX_K = 0.0015
LEAD_PULL_EXCESS_K = 0.0012
LEAD_PULL_DIV_Y_M = 0.35
INTERSECTION_LEAD_MAX_DIST_M = 22.0  # close departing lead across an unmarked intersection / stoplight
INTERSECTION_LEAD_BASE_MAX_Y_M = 0.50  # lead must have started centered in front of ego before sweeping out

# Timing & smoothing
LATCH_HOLD_S = 2.5
MAX_CONTINUOUS_HOLD_S = 6.0
ATTACK_TAU_S = 0.08
RELEASE_TAU_S = 0.35                 # smooth release after passive hold expiry / timeout
YIELD_RELEASE_TAU_S = 0.15           # crisp, jerk-free handoff when driver takes over or signals


def _interp_xy(xs: Any, ys: Any, xq: float) -> float | None:
  try:
    n = min(len(xs), len(ys))
    if n < 2:
      return None
    x0 = float(xs[0])
    if xq <= x0:
      v = float(ys[0])
      return v if math.isfinite(v) else None
    for i in range(1, n):
      x1 = float(xs[i])
      if xq <= x1:
        y0 = float(ys[i - 1])
        y1 = float(ys[i])
        if not (math.isfinite(x0) and math.isfinite(x1) and math.isfinite(y0) and math.isfinite(y1)):
          return None
        dx = x1 - x0
        if dx <= 1e-9:
          return y1
        return y0 + (y1 - y0) * ((xq - x0) / dx)
      x0 = x1
    v = float(ys[n - 1])
    return v if math.isfinite(v) else None
  except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
    return None


def _desire_probabilities(model_v2: Any) -> tuple[float, float, float, float]:
  """Return (max_turn_left, max_turn_right, max_lc_left, max_lc_right) from valid 32-float desirePrediction."""
  try:
    pred = model_v2.meta.desirePrediction
    if len(pred) != 32:
      return 0.0, 0.0, 0.0, 0.0
    p_left = 0.0
    p_right = 0.0
    p_lc_left = 0.0
    p_lc_right = 0.0
    for offset in (0, 8, 16, 24):
      s = 0.0
      for k in range(8):
        v = float(pred[offset + k])
        if not (math.isfinite(v) and 0.0 <= v <= 1.0):
          return 0.0, 0.0, 0.0, 0.0
        s += v
      if abs(s - 1.0) > 0.05:
        return 0.0, 0.0, 0.0, 0.0
      vl = float(pred[offset + _DESIRE_TURN_LEFT])
      vr = float(pred[offset + _DESIRE_TURN_RIGHT])
      lcl = float(pred[offset + _DESIRE_LANE_CHANGE_LEFT])
      lcr = float(pred[offset + _DESIRE_LANE_CHANGE_RIGHT])
      if vl > p_left:
        p_left = vl
      if vr > p_right:
        p_right = vr
      if lcl > p_lc_left:
        p_lc_left = lcl
      if lcr > p_lc_right:
        p_lc_right = lcr
    return p_left, p_right, p_lc_left, p_lc_right
  except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
    return 0.0, 0.0, 0.0, 0.0


def _turn_probabilities(model_v2: Any) -> tuple[float, float]:
  """Return (max_turn_left_prob, max_turn_right_prob) from valid 32-float desirePrediction."""
  p_left, p_right, _, _ = _desire_probabilities(model_v2)
  return p_left, p_right


def _lane_geometry(model_v2: Any, v_ego: float) -> tuple[float, float, float | None, float | None]:
  """Return (p_left, p_right, heading_invariant_lane_k, div_y) at speed-scaled lookahead."""
  try:
    lines = model_v2.laneLines
    probs = model_v2.laneLineProbs
    if len(lines) < 3 or len(probs) < 3:
      return 0.0, 0.0, None, None
    p_l = float(probs[1])
    p_r = float(probs[2])
    if not (math.isfinite(p_l) and math.isfinite(p_r)):
      return 0.0, 0.0, None, None
    look_d = max(10.0, min(25.0, v_ego * 1.0))
    half_d = 0.5 * look_d
    l0 = _interp_xy(lines[1].x, lines[1].y, 0.0)
    r0 = _interp_xy(lines[2].x, lines[2].y, 0.0)
    l1 = _interp_xy(lines[1].x, lines[1].y, half_d)
    r1 = _interp_xy(lines[2].x, lines[2].y, half_d)
    l2 = _interp_xy(lines[1].x, lines[1].y, look_d)
    r2 = _interp_xy(lines[2].x, lines[2].y, look_d)
    if l0 is None or r0 is None or l1 is None or r1 is None or l2 is None or r2 is None:
      return p_l, p_r, None, None
    w0 = r0 - l0
    w1 = r1 - l1
    w2 = r2 - l2
    if not (
      MIN_LANE_WIDTH_M <= w0 <= MAX_LANE_WIDTH_M
      and MIN_LANE_WIDTH_M <= w1 <= MAX_LANE_WIDTH_M
      and MIN_LANE_WIDTH_M <= w2 <= MAX_LANE_WIDTH_M
    ):
      return p_l, p_r, None, None
    lc0 = 0.5 * (l0 + r0)
    lc1 = 0.5 * (l1 + r1)
    lc2 = 0.5 * (l2 + r2)
    # 3-point second difference: exact curvature k for y(x) = y0 + psi*x + 0.5*k*x^2,
    # completely invariant to ego lateral offset y0 and car heading angle psi.
    lane_k = 4.0 * (lc2 - 2.0 * lc1 + lc0) / (look_d * look_d)
    py2 = _interp_xy(model_v2.position.x, model_v2.position.y, look_d)
    div_y = (py2 - lc2) if py2 is not None else None
    return p_l, p_r, lane_k, div_y
  except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
    return 0.0, 0.0, None, None


def _road_edge_curvature(model_v2: Any, v_ego: float) -> float | None:
  """Return heading-invariant 3-point curvature from confident roadEdges, or None if unavailable."""
  try:
    edges = getattr(model_v2, "roadEdges", None)
    stds = getattr(model_v2, "roadEdgeStds", None)
    if edges is None or stds is None or len(edges) < 2 or len(stds) < 2:
      return None
    s_l = float(stds[0])
    s_r = float(stds[1])
    if not (math.isfinite(s_l) and math.isfinite(s_r)):
      return None
    look_d = max(10.0, min(25.0, v_ego * 1.0))
    half_d = 0.5 * look_d
    ks = []
    use_both = (0.0 <= s_l <= ROAD_EDGE_CURVE_MAX_STD and 0.0 <= s_r <= ROAD_EDGE_CURVE_MAX_STD)
    for idx, std in ((0, s_l), (1, s_r)):
      max_std = ROAD_EDGE_CURVE_MAX_STD if use_both else ROAD_EDGE_SINGLE_MAX_STD
      if not (0.0 <= std <= max_std):
        continue
      e0 = _interp_xy(edges[idx].x, edges[idx].y, 0.0)
      e1 = _interp_xy(edges[idx].x, edges[idx].y, half_d)
      e2 = _interp_xy(edges[idx].x, edges[idx].y, look_d)
      if e0 is None or e1 is None or e2 is None:
        continue
      ks.append(4.0 * (e2 - 2.0 * e1 + e0) / (look_d * look_d))
    if not ks:
      return None
    if len(ks) == 2:
      # Require both road edges to agree in curvature direction before averaging
      if ks[0] * ks[1] <= 0.0 and max(abs(ks[0]), abs(ks[1])) > 0.0015:
        return None
      return 0.5 * (ks[0] + ks[1])
    return ks[0]
  except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
    return None


def _upcoming_curve_confirmed(model_v2: Any, v_ego: float, direction: int) -> bool:
  """True when lane lines or confident road edges show a genuine curve ahead (out to 30-60 m).

  modelV2 (especially Chronos) anticipates upcoming curves 25-55 m ahead while the immediate
  0..10-25 m segment is still straight; checking the extended preview horizon prevents Trigger D
  from clamping anticipatory curve entries to straight ahead (Issue #27).
  """
  if direction == 0:
    return False
  try:
    near_d = max(10.0, min(25.0, v_ego * 1.0))
    far_target = max(30.0, min(60.0, v_ego * 2.5))

    def _curve_over(xs: Any, ys: Any) -> float | None:
      if xs is None or ys is None or len(xs) < 4 or len(ys) != len(xs):
        return None
      max_x = float(xs[-1])
      if not math.isfinite(max_x) or max_x < near_d + 6.0:
        return None
      far_d = min(max_x, far_target)
      mid_d = 0.5 * far_d
      y0 = _interp_xy(xs, ys, 0.0)
      y1 = _interp_xy(xs, ys, mid_d)
      y2 = _interp_xy(xs, ys, far_d)
      if y0 is None or y1 is None or y2 is None:
        return None
      return 4.0 * (y2 - 2.0 * y1 + y0) / (far_d * far_d)

    lines = getattr(model_v2, "laneLines", None)
    probs = getattr(model_v2, "laneLineProbs", None)
    if lines is not None and probs is not None and len(lines) >= 3 and len(probs) >= 3:
      p_l = float(probs[1])
      p_r = float(probs[2])
      if math.isfinite(p_l) and math.isfinite(p_r):
        kl = _curve_over(lines[1].x, lines[1].y) if p_l >= LANE_CURVE_CONFIRM_PROB else None
        kr = _curve_over(lines[2].x, lines[2].y) if p_r >= LANE_CURVE_CONFIRM_PROB else None
        if kl is not None and kr is not None:
          if (0.5 * (kl + kr) * direction) >= LANE_CURVE_CONFIRM_K:
            return True
        else:
          if p_l >= SINGLE_LINE_CURVE_CONFIRM_PROB and kl is not None and (kl * direction) >= SINGLE_LINE_CURVE_CONFIRM_K:
            return True
          if p_r >= SINGLE_LINE_CURVE_CONFIRM_PROB and kr is not None and (kr * direction) >= SINGLE_LINE_CURVE_CONFIRM_K:
            return True

    edges = getattr(model_v2, "roadEdges", None)
    stds = getattr(model_v2, "roadEdgeStds", None)
    if edges is not None and stds is not None and len(edges) >= 2 and len(stds) >= 2:
      s_l = float(stds[0])
      s_r = float(stds[1])
      if math.isfinite(s_l) and math.isfinite(s_r):
        use_both = (0.0 <= s_l <= ROAD_EDGE_CURVE_MAX_STD and 0.0 <= s_r <= ROAD_EDGE_CURVE_MAX_STD)
        ks = []
        for idx, std in ((0, s_l), (1, s_r)):
          max_std = ROAD_EDGE_CURVE_MAX_STD if use_both else ROAD_EDGE_SINGLE_MAX_STD
          if 0.0 <= std <= max_std:
            ek = _curve_over(edges[idx].x, edges[idx].y)
            if ek is not None:
              ks.append(ek)
        if len(ks) == 2:
          if not (ks[0] * ks[1] <= 0.0 and max(abs(ks[0]), abs(ks[1])) > 0.0015):
            if (0.5 * (ks[0] + ks[1]) * direction) >= ROAD_EDGE_CURVE_CONFIRM_K:
              return True
        elif len(ks) == 1 and (ks[0] * direction) >= ROAD_EDGE_CURVE_CONFIRM_K:
          return True
  except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
    return False
  return False


def _curve_confirmed(
  direction: int,
  p_l: float,
  p_r: float,
  lane_k: float | None,
  edge_k: float | None,
  *,
  low_speed_trigger: bool = False,
) -> bool:
  """True when visible lane lines or confident road edges confirm a genuine road curve in direction."""
  if direction == 0:
    return False
  if lane_k is not None:
    if min(p_l, p_r) >= LANE_CURVE_CONFIRM_PROB and (lane_k * direction) >= LANE_CURVE_CONFIRM_K:
      return True
    if max(p_l, p_r) >= SINGLE_LINE_CURVE_CONFIRM_PROB and (lane_k * direction) >= SINGLE_LINE_CURVE_CONFIRM_K:
      return True
    if low_speed_trigger and max(p_l, p_r) >= LEAD_DECURVE_MIN_PROB and (lane_k * direction) >= SINGLE_LINE_CURVE_CONFIRM_K:
      return True
  if edge_k is not None and (edge_k * direction) >= ROAD_EDGE_CURVE_CONFIRM_K:
    return True
  return False


def _lead_observation(model_v2: Any) -> tuple[float, float, float] | None:
  """Return (x_m, y_m_right_pos, v_mps) for primary modelV2.leadsV3[0] if confident and nearby."""
  try:
    leads = model_v2.leadsV3
    if len(leads) == 0:
      return None
    lv = leads[0]
    prob = float(lv.prob)
    if not (math.isfinite(prob) and prob >= LEAD_MIN_PROB):
      return None
    x = float(lv.x[0])
    y = float(lv.y[0])
    v = float(lv.v[0])
    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(v)):
      return None
    if not (0.5 <= x <= LEAD_MAX_DIST_M):
      return None
    return x, y, v
  except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
    return None


class UncommandedTurnGuard:
  """Prevents unblinkered turning-lead pulls while preserving all real curves and manual turns."""

  def __init__(self) -> None:
    self.reset()

  def reset(self) -> None:
    self._t = 0.0
    self._baseline_k = 0.0
    # Direction-specific post-blinker & post-manual-turn grace (-1 = LEFT, +1 = RIGHT) so finishing a
    # left turn never blinds protection against a sudden unblinkered right swerve 2 car lengths later.
    self._blinker_grace_until_dir: dict[int, float] = {-1: -1e9, 1: -1e9}
    self._manual_grace_until_dir: dict[int, float] = {-1: -1e9, 1: -1e9}
    self._guarded_dir = 0            # -1 = block left turn, +1 = block right turn, 0 = inactive
    self._guarded_low_speed = False  # True when armed via Trigger C/D (low-speed intersection / swerve)
    self._frozen_ref_k = 0.0
    self._armed_at = -1e9
    self._hold_until = -1e9
    self._rearm_block_dir = 0        # blocks instant re-arm after MAX_CONTINUOUS_HOLD_S timeout
    self._blend = 0.0
    self._assist_hold_s = 0.0
    self._last_output_k: float | None = None
    self._release_k: float | None = None
    self._release_tau_s = RELEASE_TAU_S
    self._lead_y_ema: float | None = None
    self._lead_y_base: float | None = None
    self._recent_lead_dir = 0
    self._recent_lead_until = -1e9
    self._recent_close_sweep_dir = 0
    self._recent_close_sweep_until = -1e9
    self.last_clamped = False

  def _disarm(self, *, desired_curvature: float | None = None, release_tau_s: float = RELEASE_TAU_S) -> None:
    if self._guarded_dir != 0 and desired_curvature is not None and self._last_output_k is not None:
      if abs(self._last_output_k - desired_curvature) > 1e-5:
        self._release_k = self._last_output_k
        self._release_tau_s = max(release_tau_s, 0.05)
    self._guarded_dir = 0
    self._guarded_low_speed = False
    self._armed_at = -1e9
    self._hold_until = -1e9
    self._blend = 0.0
    self._assist_hold_s = 0.0

  def _apply_release(self, desired_curvature: float, dt: float) -> float:
    if self._release_k is not None:
      prev_k = self._release_k
      alpha = 1.0 - math.exp(-dt / self._release_tau_s)
      next_k = prev_k + alpha * (desired_curvature - prev_k)
      # Strictly monotonic blend inside [min(prev_k, desired), max(prev_k, desired)]:
      # mathematically impossible to overshoot or swerve opposite when desired drops to 0.
      lo = min(prev_k, desired_curvature)
      hi = max(prev_k, desired_curvature)
      next_k = max(lo, min(hi, next_k))
      if abs(next_k - desired_curvature) < 1e-5:
        self._release_k = None
        self._last_output_k = desired_curvature
        return desired_curvature
      self._release_k = next_k
      self._last_output_k = next_k
      return next_k
    self._last_output_k = desired_curvature
    return desired_curvature

  def update(
    self,
    *,
    desired_curvature: float,
    v_ego: float,
    lat_active: bool,
    left_blinker: bool,
    right_blinker: bool,
    steering_pressed: bool,
    steering_torque: float,
    steering_angle_deg: float,
    lane_change_active: bool,
    model_v2: Any,
    model_valid: bool,
    lane_change_direction: int = 0,
    steering_rate_deg: float = 0.0,
    torque_units_nm: bool = True,
    dt: float = DT_CTRL,
  ) -> float:
    self.last_clamped = False
    if not (math.isfinite(desired_curvature) and math.isfinite(v_ego) and math.isfinite(dt) and dt > 0.0):
      return desired_curvature

    self._t += dt
    if not lat_active or not model_valid or model_v2 is None:
      self.reset()
      return desired_curvature

    signaling = bool(left_blinker or right_blinker)
    if signaling:
      if left_blinker:
        self._blinker_grace_until_dir[-1] = self._t + POST_BLINKER_GRACE_S
      if right_blinker:
        self._blinker_grace_until_dir[1] = self._t + POST_BLINKER_GRACE_S
      self._rearm_block_dir = 0
      self._lead_y_ema = None
      self._lead_y_base = None
      self._disarm(desired_curvature=desired_curvature, release_tau_s=YIELD_RELEASE_TAU_S)
      return self._apply_release(desired_curvature, dt)

    if lane_change_active:
      # Apply lane-change grace only to the signaled lane-change direction when known so a
      # blinkered left turn (>5 mph minSpeedMph) never blinds opposite-side right-swerve protection (Issue #20).
      grace_dirs = (lane_change_direction,) if lane_change_direction in (-1, 1) else (-1, 1)
      for d in grace_dirs:
        self._blinker_grace_until_dir[d] = max(self._blinker_grace_until_dir[d], self._t + 1.5)
      self._rearm_block_dir = 0
      self._lead_y_ema = None
      self._lead_y_base = None
      self._disarm(desired_curvature=desired_curvature, release_tau_s=YIELD_RELEASE_TAU_S)
      return self._apply_release(desired_curvature, dt)

    tq = float(steering_torque) if math.isfinite(steering_torque) else 0.0
    angle_deg = float(steering_angle_deg) if math.isfinite(steering_angle_deg) else 0.0
    rate = float(steering_rate_deg) if math.isfinite(steering_rate_deg) else 0.0

    # Large manual wheel input always wins and opens a direction-specific post-manual-turn unwind grace
    # (+angleDeg = LEFT -> dir -1, -angleDeg = RIGHT -> dir +1) without blinding opposite-side swerve protection.
    # Only compare raw steeringTorque against Nm thresholds on calibrated Nm platforms (Ford);
    # on raw-count / inverted-sign platforms use steering_pressed + physical steeringAngleRateDeg.
    manual_effort = bool(steering_pressed or (torque_units_nm and abs(tq) >= DRIVER_ASSIST_TORQUE_NM))
    if abs(angle_deg) >= MANUAL_WHEEL_ANGLE_DEG and manual_effort:
      manual_dir = -1 if angle_deg > 0.0 else 1
      self._manual_grace_until_dir[manual_dir] = self._t + POST_MANUAL_TURN_GRACE_S
      self._rearm_block_dir = 0
      self._lead_y_ema = None
      self._lead_y_base = None
      self._disarm(desired_curvature=desired_curvature, release_tau_s=YIELD_RELEASE_TAU_S)
      return self._apply_release(desired_curvature, dt)

    # If currently guarded and the driver actively steers INTO the guarded turn direction:
    # - On Nm platforms: +torque = LEFT, -torque = RIGHT, dir +1 = RIGHT / -1 = LEFT -> -(tq * dir) > 0
    # - On all platforms: +steeringAngleRateDeg = LEFT, -rate = RIGHT -> -(rate * dir) > 0
    # Yield promptly without fighting an intentional turn, while staying firm when driver fights the pull.
    if self._guarded_dir != 0:
      assist_rate = -(rate * self._guarded_dir)
      if torque_units_nm:
        assist_tq = -(tq * self._guarded_dir)
        fast_yield = (assist_tq >= DRIVER_ASSIST_FAST_TORQUE_NM) or (steering_pressed and assist_rate >= DRIVER_ASSIST_RATE_DEG_S)
        gentle_yield = (assist_tq >= DRIVER_ASSIST_TORQUE_NM) or (steering_pressed and assist_rate >= DRIVER_ASSIST_SLOW_RATE_DEG_S)
      else:
        fast_yield = bool(steering_pressed and assist_rate >= DRIVER_ASSIST_RATE_DEG_S)
        gentle_yield = bool(steering_pressed and assist_rate >= DRIVER_ASSIST_SLOW_RATE_DEG_S)
      if fast_yield:
        self._manual_grace_until_dir[self._guarded_dir] = self._t + POST_MANUAL_TURN_GRACE_S
        self._lead_y_ema = None
        self._lead_y_base = None
        self._disarm(desired_curvature=desired_curvature, release_tau_s=YIELD_RELEASE_TAU_S)
        return self._apply_release(desired_curvature, dt)
      if gentle_yield:
        self._assist_hold_s += dt
        if self._assist_hold_s >= DRIVER_ASSIST_HOLD_S:
          self._manual_grace_until_dir[self._guarded_dir] = self._t + POST_MANUAL_TURN_GRACE_S
          self._lead_y_ema = None
          self._lead_y_base = None
          self._disarm(desired_curvature=desired_curvature, release_tau_s=YIELD_RELEASE_TAU_S)
          return self._apply_release(desired_curvature, dt)
      else:
        self._assist_hold_s = 0.0

    def _in_grace_for(direction: int) -> bool:
      return (self._t < self._blinker_grace_until_dir[direction]) or (self._t < self._manual_grace_until_dir[direction])

    if (_in_grace_for(-1) and _in_grace_for(1)) or v_ego < LEAD_TRACK_MIN_SPEED_MPS:
      self._lead_y_ema = None
      self._lead_y_base = None
      self._recent_close_sweep_dir = 0
      self._recent_close_sweep_until = -1e9
      self._disarm(desired_curvature=desired_curvature, release_tau_s=RELEASE_TAU_S)
      return self._apply_release(desired_curvature, dt)
    if self._guarded_dir != 0 and _in_grace_for(self._guarded_dir):
      self._disarm(desired_curvature=desired_curvature, release_tau_s=RELEASE_TAU_S)
      return self._apply_release(desired_curvature, dt)

    p_left, p_right, p_lc_left, p_lc_right = _desire_probabilities(model_v2)
    p_l, p_r, lane_k, div_y = _lane_geometry(model_v2, v_ego)
    edge_k = _road_edge_curvature(model_v2, v_ego)

    # Track nearby lead lateral excursion relative to the road lane (model frame: +y = right, -y = left).
    # Subtract visible road curvature 0.5*road_k*lx^2 (retaining lane_k across brief curve-entry line dips
    # down to LEAD_DECURVE_MIN_PROB, or confident roadEdges) so an in-lane lead rounding a real curve is
    # never misclassified as turning out of the lane (Route 2b Seg 33 fix). Track continuously down to
    # 0.5 m/s so a lead that starts centered at a stoplight and sweeps outward while launching is caught.
    lead = _lead_observation(model_v2)
    if lead is not None:
      lx, ly, lv = lead
      road_k_for_lead = lane_k if (lane_k is not None and max(p_l, p_r) >= LEAD_DECURVE_MIN_PROB) else edge_k
      if road_k_for_lead is not None:
        ly = ly - 0.5 * road_k_for_lead * lx * lx
      if self._lead_y_ema is None or self._lead_y_base is None:
        self._lead_y_ema = ly
        self._lead_y_base = ly
      else:
        self._lead_y_ema += (dt / (0.25 + dt)) * (ly - self._lead_y_ema)
        self._lead_y_base += (dt / (2.5 + dt)) * (ly - self._lead_y_base)
      delta_y = self._lead_y_ema - self._lead_y_base
      for d in (-1, 1):
        swept_out = (self._lead_y_ema * d >= LEAD_EXIT_Y_M and delta_y * d >= LEAD_OUTWARD_DELTA_M)
        outward = (
          swept_out
          or (
            self._lead_y_ema * d >= LEAD_WIDE_EXIT_Y_M
            and (lv < v_ego - LEAD_SLOW_DELTA_MPS or delta_y * d >= 0.20)
          )
        )
        if outward:
          self._recent_lead_dir = d
          self._recent_lead_until = self._t + LEAD_MEMORY_S
        if swept_out and lx <= INTERSECTION_LEAD_MAX_DIST_M and abs(self._lead_y_base) <= INTERSECTION_LEAD_BASE_MAX_Y_M:
          self._recent_close_sweep_dir = d
          self._recent_close_sweep_until = self._t + LEAD_MEMORY_S
    else:
      self._lead_y_ema = None
      self._lead_y_base = None

    recent_lead_dir = self._recent_lead_dir if self._t <= self._recent_lead_until else 0
    recent_close_sweep_dir = self._recent_close_sweep_dir if self._t <= self._recent_close_sweep_until else 0

    # Clear post-timeout re-arm lockout once both the turn/LC prediction and turning lead have cleared.
    if self._rearm_block_dir != 0:
      p_blk = max(p_right, p_lc_right) if self._rearm_block_dir > 0 else max(p_left, p_lc_left)
      if p_blk < BASELINE_QUIET_PROB and recent_lead_dir != self._rearm_block_dir and (desired_curvature * self._rearm_block_dir) < SWERVE_DESIRE_EXCESS_K:
        self._rearm_block_dir = 0

    # Update quiet straight-through baseline curvature ONLY while no turn/LC prediction is active
    # and no close departing lead is actively pulling the model off straight ahead.
    if self._guarded_dir == 0 and max(p_left, p_right, p_lc_left, p_lc_right) < BASELINE_QUIET_PROB:
      if recent_close_sweep_dir == 0 or (desired_curvature * recent_close_sweep_dir) < LEAD_PULL_EXCESS_K:
        alpha_b = dt / (BASELINE_TAU_S + dt)
        self._baseline_k += alpha_b * (desired_curvature - self._baseline_k)

    # Disarm if speed dropped below the active trigger's hysteresis floor.
    if self._guarded_dir != 0:
      min_hold_speed = LOW_SPEED_DISARM_MPS if self._guarded_low_speed else DISARM_SPEED_MPS
      if v_ego < min_hold_speed:
        self._disarm(desired_curvature=desired_curvature, release_tau_s=RELEASE_TAU_S)
        return self._apply_release(desired_curvature, dt)

    # Evaluate arming conditions when not currently guarded.
    # Triggers A/B/C require a corroborated turning/exiting lead; Trigger D catches unblinkered
    # lane-swerves around a slow/stopping in-lane lead or across a confirmed straight painted line
    # (Issue #17 Mach-E safety fix) without ever resisting real curves or intentional driver turns.
    if self._guarded_dir == 0:
      cand_dir = 0
      armed_low_speed = False
      swerve_ref_k: float | None = None
      if recent_lead_dir != 0 and recent_lead_dir != self._rearm_block_dir and not _in_grace_for(recent_lead_dir):
        p_lead = p_right if recent_lead_dir > 0 else p_left
        p_opp = p_left if recent_lead_dir > 0 else p_right
        # Trigger A: Uncommanded turnLeft / turnRight desire prediction corroborated by a turning lead
        if v_ego >= ARM_SPEED_MPS and p_lead >= TURN_PRED_ARM_PROB and p_opp < TURN_PRED_OPPOSITE_MAX:
          cand_dir = recent_lead_dir
        # Trigger B: Visible straight lane + exiting lead + model pulling off-lane toward lead
        elif (
          v_ego >= ARM_SPEED_MPS
          and max(p_l, p_r) >= VISIBLE_LANE_MIN_PROB
          and lane_k is not None
          and div_y is not None
          and abs(lane_k) <= LEAD_PULL_STRAIGHT_LANE_MAX_K
          and (desired_curvature - lane_k) * recent_lead_dir >= LEAD_PULL_EXCESS_K
          and (div_y * recent_lead_dir) >= LEAD_PULL_DIV_Y_M
        ):
          cand_dir = recent_lead_dir
        # Trigger C: Unmarked intersection / stoplight launch where a close lead started dead-center
        # in front of ego and swept sharply outward while modelV2 bends toward the departing lead
        # even without firing turnLeft/turnRight desirePrediction or visible intersection lane lines.
        # Strictly capped to low intersection speeds (<= 8.0 m/s / ~18 mph) so sweeping suburban
        # curves behind an in-lane lead (Route 2b Seg 33 @ 26 mph) can never false-arm Trigger C.
        elif (
          LOW_SPEED_ARM_MPS <= v_ego <= LOW_SPEED_TRIGGER_MAX_MPS
          and recent_close_sweep_dir == recent_lead_dir
          and max(p_l, p_r) < VISIBLE_LANE_MIN_PROB
          and abs(self._baseline_k) <= LEAD_PULL_STRAIGHT_LANE_MAX_K
          and (desired_curvature - self._baseline_k) * recent_lead_dir >= LEAD_PULL_EXCESS_K
          and (desired_curvature * recent_lead_dir) >= LEAD_PULL_EXCESS_K
        ):
          cand_dir = recent_lead_dir
          armed_low_speed = True

      # Trigger D: Unblinkered lane-swerve / around-slow-lead guard (Issues #17 & #20).
      # Uses one-sided non-curving confirmation per swerve_dir so residual opposite-direction
      # curvature right after a turn never blinds protection against an unblinkered pull into
      # the other direction, while clamping ref_k_dir to 0 so normal unwinds never inflate excess_k.
      if cand_dir == 0 and v_ego >= SWERVE_MIN_SPEED_MPS:
        for swerve_dir in (-1, 1):
          if swerve_dir == self._rearm_block_dir or _in_grace_for(swerve_dir):
            continue
          has_non_curving_lane = (
            max(p_l, p_r) >= VISIBLE_LANE_MIN_PROB
            and lane_k is not None
            and (lane_k * swerve_dir) <= SWERVE_STRAIGHT_LANE_MAX_K
          )
          has_non_curving_edge = (
            edge_k is not None
            and (edge_k * swerve_dir) <= SWERVE_STRAIGHT_LANE_MAX_K
          )
          if not (has_non_curving_lane or has_non_curving_edge):
            continue
          raw_road_k = lane_k if has_non_curving_lane else edge_k
          assert raw_road_k is not None
          lead_proj_k = max(-0.015, min(0.015, raw_road_k))
          # At normal road speeds (> 18 mph), only treat an actually slower/stopped lead as a
          # swerve-around obstacle (not a normal car cruising at your own speed into a curve; Issue #27).
          lead_is_slow = (
            lead[2] <= v_ego + 0.5
            if v_ego <= SWERVE_LEAD_LOW_SPEED_MAX_MPS
            else lead[2] <= max(3.5, v_ego - 1.5)
          ) if lead is not None else False
          in_lane_slow_lead = bool(
            lead is not None
            and lead[0] <= SWERVE_LEAD_MAX_DIST_M
            and abs(lead[1] - 0.5 * lead_proj_k * lead[0] * lead[0]) <= SWERVE_LEAD_MAX_Y_M
            and lead_is_slow
          )
          in_lane_close_slow_lead = bool(
            in_lane_slow_lead
            and lead is not None
            and lead[0] <= 25.0
            and (lead[2] <= v_ego - 1.2 or lead[2] <= 3.0)
          )
          ref_k_dir = max(0.0, raw_road_k) if swerve_dir > 0 else min(0.0, raw_road_k)
          excess_k = (desired_curvature - ref_k_dir) * swerve_dir
          p_sw = max(p_right, p_lc_right) if swerve_dir > 0 else max(p_left, p_lc_left)
          p_opp_sw = max(p_left, p_lc_left) if swerve_dir > 0 else max(p_right, p_lc_right)
          sharp_swerve = (
            excess_k >= SWERVE_EXCESS_CURV_K
            or (in_lane_close_slow_lead and excess_k >= SWERVE_LEAD_EXCESS_K)
            or (p_sw >= SWERVE_DESIRE_PROB and p_opp_sw < TURN_PRED_OPPOSITE_MAX and excess_k >= SWERVE_DESIRE_EXCESS_K)
          )
          if not sharp_swerve:
            continue
          side_prob = p_r if swerve_dir > 0 else p_l
          crossing_painted_line = bool(
            has_non_curving_lane
            and abs(raw_road_k) <= SWERVE_STRAIGHT_LANE_MAX_K
            and side_prob >= SWERVE_SIDE_LINE_MIN_PROB
            and div_y is not None
            and (div_y * swerve_dir) >= SWERVE_CROSS_DIV_Y_M
          )
          if in_lane_slow_lead or crossing_painted_line:
            cand_dir = swerve_dir
            armed_low_speed = True
            swerve_ref_k = ref_k_dir
            break

      if cand_dir != 0:
        # Never arm if already inside a sharp road curve or visible lane/road-edge geometry (near or upcoming) confirms a curve.
        already_curving = (self._baseline_k * cand_dir) >= PRE_CURVE_ABORT_K
        lanes_confirm_curve = (
          _curve_confirmed(cand_dir, p_l, p_r, lane_k, edge_k, low_speed_trigger=armed_low_speed)
          or _upcoming_curve_confirmed(model_v2, v_ego, cand_dir)
        )
        # Never arm if driver is already steering into cand_dir
        if torque_units_nm:
          driver_steering_in = (-(tq * cand_dir)) >= DRIVER_ASSIST_TORQUE_NM or (
            steering_pressed and (-(rate * cand_dir)) >= DRIVER_ASSIST_SLOW_RATE_DEG_S
          )
        else:
          driver_steering_in = bool(steering_pressed and (-(rate * cand_dir)) >= DRIVER_ASSIST_SLOW_RATE_DEG_S)
        if not already_curving and not lanes_confirm_curve and not driver_steering_in:
          self._guarded_dir = cand_dir
          self._guarded_low_speed = armed_low_speed
          self._armed_at = self._t
          self._hold_until = self._t + LATCH_HOLD_S
          base_ref = swerve_ref_k if swerve_ref_k is not None else self._baseline_k
          ref = max(-REF_CLAMP_K, min(REF_CLAMP_K, base_ref))
          if max(p_l, p_r) >= VISIBLE_LANE_MIN_PROB and lane_k is not None and (lane_k * cand_dir) <= REF_CLAMP_K:
            ref = min(ref, lane_k) if cand_dir > 0 else max(ref, lane_k)
          self._frozen_ref_k = max(-REF_CLAMP_K, min(REF_CLAMP_K, ref))
          # Seed _blend seamlessly if re-arming during an in-progress release (zero step jump).
          if self._release_k is not None:
            cap_init = (max(self._frozen_ref_k, 0.0) + GUARD_MARGIN_K) if cand_dir > 0 else (min(self._frozen_ref_k, 0.0) - GUARD_MARGIN_K)
            clamped_init = min(desired_curvature, cap_init) if cand_dir > 0 else max(desired_curvature, cap_init)
            denom_init = clamped_init - desired_curvature
            if abs(denom_init) > 1e-6:
              self._blend = max(0.0, min(1.0, (self._release_k - desired_curvature) / denom_init))
            self._release_k = None

    # Maintain or release active guard
    if self._guarded_dir != 0:
      d = self._guarded_dir
      # Never hold steering straight through a corner once lane lines or road edges confirm a real curve.
      if _curve_confirmed(d, p_l, p_r, lane_k, edge_k) or _upcoming_curve_confirmed(model_v2, v_ego, d):
        self._rearm_block_dir = d
        self._disarm(desired_curvature=desired_curvature, release_tau_s=YIELD_RELEASE_TAU_S)
        return self._apply_release(desired_curvature, dt)
      p_dir = max(p_right, p_lc_right) if d > 0 else max(p_left, p_lc_left)
      ref = self._frozen_ref_k
      if max(p_l, p_r) >= VISIBLE_LANE_MIN_PROB and lane_k is not None and abs(lane_k) <= REF_CLAMP_K:
        # Gently follow genuine mild road curvature if visible lane lines re-appear straight ahead
        ref = min(ref, lane_k) if d > 0 else max(ref, lane_k)
      cap = (max(ref, 0.0) + GUARD_MARGIN_K) if d > 0 else (min(ref, 0.0) - GUARD_MARGIN_K)

      # Refresh hold while turn prediction or excessive pull persists, bounded by MAX_CONTINUOUS_HOLD_S
      still_pulling = (desired_curvature - cap) * d > 0.0004
      elapsed = self._t - self._armed_at
      if (p_dir >= TURN_PRED_HOLD_PROB or still_pulling) and elapsed < MAX_CONTINUOUS_HOLD_S:
        self._hold_until = max(self._hold_until, min(self._armed_at + MAX_CONTINUOUS_HOLD_S, self._t + 0.6))

      if elapsed >= MAX_CONTINUOUS_HOLD_S - 1e-6:
        self._rearm_block_dir = d
        self._disarm(desired_curvature=desired_curvature, release_tau_s=RELEASE_TAU_S)
        return self._apply_release(desired_curvature, dt)
      if self._t > self._hold_until:
        self._disarm(desired_curvature=desired_curvature, release_tau_s=RELEASE_TAU_S)
        return self._apply_release(desired_curvature, dt)

      # Clamp ONLY if desired_curvature actually exceeds the straight-through envelope in d
      clamped_target = min(desired_curvature, cap) if d > 0 else max(desired_curvature, cap)
      if clamped_target != desired_curvature:
        self._blend += (dt / (ATTACK_TAU_S + dt)) * (1.0 - self._blend)
        self.last_clamped = True
        out = desired_curvature + self._blend * (clamped_target - desired_curvature)
        self._last_output_k = out
        return out
      self._blend *= math.exp(-dt / RELEASE_TAU_S)
      if self._blend < 1e-3:
        self._blend = 0.0
      self._last_output_k = desired_curvature
      return desired_curvature

    return self._apply_release(desired_curvature, dt)
