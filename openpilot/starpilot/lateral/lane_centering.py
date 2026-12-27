"""Bounded lane-centering contribution for lateral control.

The caller owns model freshness, axis authority, and final curvature limiting.
This module neither reads settings nor sends commands.
"""

from dataclasses import dataclass
from collections import deque
from enum import StrEnum
import math
from numbers import Real
from typing import Any

import capnp
import numpy as np

from openpilot.cereal import log
from openpilot.common.scalar_clip import clip_scalar
from openpilot.starpilot.lateral.lane_tracking import SingleLineTracker
from openpilot.starpilot.lateral.lane_clearance import BodyDimensions, limit_correction, limit_tracking, parse_road_edges


STRENGTH_BASELINE = 1.5
STRENGTH_MAX = 2 * STRENGTH_BASELINE

MIN_SPEED = 5.0
MIN_LANE_PROB = 0.6
MAX_LANE_STD = 0.3
MIN_LANE_WIDTH = 2.6
MIN_NARROW_LANE_WIDTH = 2.15
NARROW_LANE_MAX_STD = 0.25
MAX_LANE_WIDTH = 4.8
MAX_OFFSET = 0.3
MIN_CENTER_TO_LINE = 1.1
MAX_CORRECTION = 0.004 * 0.30
MAX_SINGLE_LINE_CORRECTION = 0.00055
SINGLE_LINE_RETURN_MAX_CORR = 0.00105
SINGLE_LINE_LOW_SPEED_MAX_CORR = 0.00105
SINGLE_LINE_LOW_SPEED_MAX_LAT_ACCEL = 0.11
SINGLE_LINE_LOW_SPEED_MAX_SPEED_MPS = 15.0
SINGLE_LINE_LOW_SPEED_ENCROACH_M = 1.15
SINGLE_LINE_LOW_SPEED_CURB_CLEAR_M = 1.75
FORD_ANGLE_HIGHWAY_CENTER_DAMPING = 0.28
NARROW_LOW_SPEED_MAX_CORRECTION = 0.0036
NARROW_LOW_SPEED_MAX_LAT_ACCEL = 0.48
NARROW_LOW_SPEED_MAX_LANE_W_M = 3.00
NARROW_LOW_SPEED_MAX_SPEED_MPS = 20.5
SUBURBAN_ENCROACH_MAX_CORRECTION = 0.0020
SUBURBAN_ENCROACH_MAX_LAT_ACCEL = 0.48
SUBURBAN_ENCROACH_MAX_SPEED_MPS = 19.0
SUBURBAN_ENCROACH_MAX_LANE_W_M = 3.55
SUBURBAN_ENCROACH_MIN_CURV = 0.0020
DISTURBANCE_MAX_ACCEL = 0.55
DISTURBANCE_OBS_MAX_ACCEL = 1.15
DISTURBANCE_DEADBAND_ACCEL = 0.04
DISTURBANCE_TAU_S = 1.1
DISTURBANCE_MIN_SPEED = 14.0
MAX_CORRECTION_JERK = 1.0
ENCROACH_START_CLEARANCE_M = 1.35
ENCROACH_FULL_CLEARANCE_M = 1.10
ENCROACH_OPP_CLEARANCE_M = 1.45
ENCROACH_HWY_SPEED_LO = 21.0
ENCROACH_HWY_SPEED_HI = 26.0
ENCROACH_GAIN_BOOST = 1.25
ENCROACH_SUB_START_CLEARANCE_M = 1.28
ENCROACH_SUB_FULL_CLEARANCE_M = 1.02
ENCROACH_SUB_OPP_CLEARANCE_M = 1.10
ENCROACH_SUB_ASYMMETRY_M = 0.14
ENCROACH_SUB_MIN_SPEED = 5.0
ENCROACH_SUB_GAIN_BOOST = 0.95
ENCROACH_MIN_PROB = 0.70
ENCROACH_MAX_STD = 0.20
CENTER_ERROR_DEADBAND = 0.08
SINGLE_LINE_DEADBAND_MIN = 0.04
E2E_MAX_PATH_STD = 0.35
E2E_BREAK_IN_START = 0.15
E2E_BREAK_IN_FULL = 0.50
ACQUIRE_TAU = 0.4
RELEASE_TAU = 0.2
DROPOUT_RELEASE_TAU = 1.25
POSITION_ACQUIRE_SECONDS = 0.30
POSITION_GAIN = 1.15
POSITION_MAX_JERK = 0.25
POSITION_TRACKING_ERROR = 0.1
POSITION_TRACKING_ERROR_HWY = 0.25
POSITION_ACQUIRE_ERROR = 0.2
DROPOUT_TRIM_HOLD_MAX_S = 4.0
DROPOUT_TRIM_DECAY_TAU_S = 5.0
REACQUIRE_DROPOUT_MIN_S = 0.35
REACQUIRE_SETTLE_S = 1.6
NOISY_HWY_MIN_SPEED = 18.0
NOISY_HWY_STD_LO = 0.11
NOISY_HWY_STD_HI = 0.23
NOISY_HWY_PROB_HI = 0.78
NOISY_HWY_PROB_LO = 0.62

CURB_EDGE_MAX_STD = 1.20
CURB_SINGLE_LINE_EDGE_M = 2.45
CURB_SINGLE_LINE_RAMP_M = 3.05
CURB_SINGLE_LINE_UNVERIFIED_EDGE_M = 3.10
CURB_SINGLE_LINE_CURVE_EDGE_M = 3.60
CURB_SINGLE_LINE_CURVE_MIN = 0.00025
CURB_BOTH_LINE_EDGE_M = 2.90
CURB_BOTH_LINE_CURVE_START = 0.0007
CURB_BOTH_LINE_CURVE_FULL = 0.0014
CURB_VISIBLE_LINE_SAFE_M = 1.25
CURB_BOTH_LINE_ENCROACH_MIN_EDGE_M = 2.25
CURB_BOTH_LINE_ENCROACH_SAME_LINE_M = 1.45
CURB_ESCAPE_MAX_CURV = 0.0010
CURB_INWARD_ESCAPE_MAX_STD = 0.45
CURB_INWARD_ESCAPE_CLEARANCE_M = 1.65
CURB_SINGLE_OUTWARD_ESCAPE_MAX_STD = 0.50
CURB_SINGLE_OUTWARD_ESCAPE_CLEARANCE_M = 1.75
CURB_SINGLE_OUTWARD_ESCAPE_MAX_CURV = 0.0040
CURB_SINGLE_OUTWARD_ESCAPE_LOW_SPEED_MAX_CURV = 0.0065
CURB_SINGLE_OUTWARD_ESCAPE_MAX_CORR = 0.00045
CURB_SINGLE_SAME_SIGN_EDGE_M = 2.80
CURB_SINGLE_SAME_SIGN_ESCAPE_FLOOR = 0.00022

# Memorized road-edge side-hold when painted lane markings disappear (LHD + RHD universal).
# Memorizes whichever road edge the car was riding alongside while lane markings were visible
# (or during steady positioning on one side of a 2-lane unmarked road) and applies a gentle,
# bounded bias only if the car drifts toward the middle/oncoming side after markings vanish.
EDGE_HOLD_MEM_MAX_STD = 0.55
EDGE_HOLD_ACTIVE_MAX_STD = 0.55
EDGE_HOLD_MIN_SPACING_M = 1.35
EDGE_HOLD_MAX_MEM_SPACING_M = 2.65
EDGE_HOLD_MAX_AGE_S = 30.0
EDGE_HOLD_MAX_DIST_M = 500.0
EDGE_HOLD_DEADBAND_M = 0.05
EDGE_HOLD_MAX_CORRECTION = MAX_CORRECTION
EDGE_HOLD_TRIM_GAIN = 0.65
EDGE_HOLD_TRIM_MAX_ACCEL = 0.44
EDGE_HOLD_MAX_BASE_CURV = 0.0018
EDGE_HOLD_MAX_SPEED_MPS = 21.5
EDGE_HOLD_MIN_ROAD_WIDTH_M = 4.6
EDGE_HOLD_MAX_ROAD_WIDTH_M = 9.8
EDGE_HOLD_MAX_WIDTH_GROWTH_M = 0.55
EDGE_HOLD_MAX_JUMP_M = 0.65
EDGE_HOLD_UNMARKED_ACQUIRE_S = 1.5

# Reversal-gated straightaway 0.20 Hz ping-pong damper (universal across all brands).
# Zero effect on curves or one-sided steady road-crown/drift recoveries (0 reversals -> 0 damping);
# gates straightness on signed DC base curvature (tau=4.5 s) plus an instantaneous curve ceiling so
# alternating straightaway weaving never blinds the damper while real curves clear immediately.
PINGPONG_MIN_SPEED = 11.5
PINGPONG_MAX_BASE_CURV = 0.00035
PINGPONG_CLEAR_CURV = 0.00042
PINGPONG_INSTANT_CLEAR_CURV = 0.00095
PINGPONG_BASE_DC_TAU_S = 2.8
PINGPONG_CURVE_CLEAR_S = 0.35
PINGPONG_SINGLE_LINE_GRACE_S = 1.5
PINGPONG_ERR_THRESH_M = 0.08
PINGPONG_DC_TAU_S = 8.0
PINGPONG_WINDOW_S = 14.0
PINGPONG_MIN_SPACING_S = 0.50
PINGPONG_MAX_ATTEN = 0.30
PINGPONG_TRIM_BLEED_RATE = 2.5
PINGPONG_ATTACK_TAU_S = 0.5
PINGPONG_DECAY_TAU_S = 4.0

# Curve-centered AC lateral-offset weave damper (Route 38 Seg 22/32/55/58, universal across all brands).
# Zero effect on monotone curve drifts or turn-ins (0-1 reversals -> 0.0); releases completely above
# 24-34 cm off-center so painted-line anti-encroachment authority stays 100% intact.
CURVE_WEAVE_MIN_SPEED = 12.0
CURVE_WEAVE_MAX_BASE_DC = 0.0045
CURVE_WEAVE_MAX_BASE_INST = 0.0060
CURVE_WEAVE_DC_TAU_S = 2.5
CURVE_WEAVE_ERR_THRESH_M = 0.065
CURVE_WEAVE_MIN_SPACING_S = 0.55
CURVE_WEAVE_WINDOW_S = 10.0
CURVE_WEAVE_MAX_ATTEN = 0.35
CURVE_WEAVE_ATTACK_TAU_S = 0.45
CURVE_WEAVE_DECAY_TAU_S = 3.0

# Curvature-invariant closing-velocity (PD) damping: stops Lane Centering from continuing to
# push across center once the vehicle is already angled back toward the lane centerline.
CLOSING_SLOPE_DEADBAND = 0.0015
CLOSING_MAX_SLOPE = 0.25
CLOSING_BASE_SETTLE_S = 0.35
CLOSING_LEAD_MIN_S = 0.45
CLOSING_LEAD_MAX_S = 1.05
CLOSING_MIN_ERR_DENOM_M = 0.10
CLOSING_ACCEL_DEADBAND = 0.16
CLOSING_TRIM_PAUSE_FRAC = 0.72
CLOSING_RELEASE_FRAC = 0.85


class ControlMode(StrEnum):
  OFF = "off"
  LATERAL_ONLY = "lateral_only"
  LONGITUDINAL_ONLY = "longitudinal_only"
  COMBINED = "combined"

  @property
  def lateral_authority(self) -> bool:
    return self in (ControlMode.LATERAL_ONLY, ControlMode.COMBINED)


@dataclass(frozen=True)
class LaneCenteringSettings:
  enabled: bool = False
  offset_m: float = 0.0
  e2e_authority: float = 0.5
  pause_on_signal: bool = True
  strength: float = STRENGTH_BASELINE


@dataclass(frozen=True)
class LaneCenteringRequest:
  """Optional host configuration; vehicle/model facts come from the host itself."""

  mode: ControlMode
  settings: LaneCenteringSettings
  elapsed_seconds: float
  time_discontinuity: bool = False


@dataclass(frozen=True)
class LaneCenteringInput:
  model: Any
  model_sample_id: int
  model_valid: bool
  base_curvature: float
  speed_mps: float
  mode: ControlMode
  lateral_active: bool
  settings: LaneCenteringSettings
  elapsed_seconds: float
  turn_signal_active: bool = False
  driver_override: bool = False
  time_discontinuity: bool = False
  measured_curvature: float | None = None
  lateral_delay_s: float | None = None


@dataclass(frozen=True)
class LaneCenteringResult:
  # None means the caller's proposed curvature was invalid and must be rejected.
  candidate_curvature: float | None
  correction: float
  direction: int
  reason: str


def _finite_number(value: Any) -> float | None:
  if type(value) is float:
    return value if math.isfinite(value) else None
  if isinstance(value, bool) or not isinstance(value, Real):
    return None
  try:
    result = float(value)
  except (TypeError, ValueError, OverflowError):
    return None
  return result if math.isfinite(result) else None


def _path(model_path: Any) -> tuple[np.ndarray, np.ndarray] | None:
  try:
    return _path_xy(model_path.x, model_path.y)
  except (AttributeError, TypeError, ValueError, OverflowError):
    return None


def _path_xy(xs: Any, ys: Any) -> tuple[np.ndarray, np.ndarray] | None:
  try:
    x = np.asarray(xs)
    y = np.asarray(ys)
  except (TypeError, ValueError, OverflowError):
    return None
  if x.ndim != 1 or y.ndim != 1 or len(x) < 2 or len(x) != len(y):
    return None
  if x.dtype.kind not in "fiu" or y.dtype.kind not in "fiu":
    return None
  x, y = x.astype(float), y.astype(float)
  if not np.isfinite(x).all() or not np.isfinite(y).all() or not np.all(np.diff(x) > 0):
    return None
  return x, y


def _at(path: tuple[np.ndarray, np.ndarray], distance: float) -> float | None:
  x, y = path
  if not x[0] <= distance <= x[-1]:
    return None
  return float(np.interp(distance, x, y))


def _single_boundary_target(model: Any, paths, qualified, lookahead: float, offset: float) -> float | None:
  """Keep the confident trajectory clear of one line; an edge only bounds it.

  A road edge may include a shoulder or another lane, so its midpoint is never
  a centering target. No width or confidence is assigned to the missing line.
  """
  known_left = qualified[0]
  line_path = paths[0 if known_left else 1]
  model_path, std_path = paths[2:4]
  if line_path is None or model_path is None or std_path is None:
    return None
  edge_index = 1 if known_left else 0
  edge_std = _finite_number(model.roadEdgeStds[edge_index])
  if edge_std is None or not 0.0 <= edge_std <= MAX_LANE_STD:
    return None
  edge_path = _path(model.roadEdges[edge_index])
  if edge_path is None:
    return None
  target = None
  for distance in (lookahead * 0.25, lookahead * 0.5, lookahead):
    line, edge = _at(line_path, distance), _at(edge_path, distance)
    model_y, path_std = _at(model_path, distance), _at(std_path, distance)
    if line is None or edge is None or model_y is None or path_std is None or not 0.0 <= path_std <= E2E_MAX_PATH_STD:
      return None
    left, right = (line, edge) if known_left else (edge, line)
    if not MIN_LANE_WIDTH <= right - left <= MAX_LANE_WIDTH or not left < model_y < right:
      return None
    # Project the existing trajectory onto the clearance interval, without
    # steering toward the unknown lane center or an edge/shoulder midpoint.
    target = clip_scalar(model_y + clip_scalar(offset, -MAX_OFFSET, MAX_OFFSET),
                         left + MIN_CENTER_TO_LINE, right - MIN_CENTER_TO_LINE)
  return target


def raw_correction(model: Any, speed_mps: float, offset_m: float, e2e_authority: float, *, _paths=None, _single_target=None, _gore_target=None) -> float | None:
  """Return a finite raw curvature correction, or None for unqualified model data."""
  speed = _finite_number(speed_mps)
  offset = _finite_number(offset_m)
  authority = _finite_number(e2e_authority)
  if speed is None or offset is None or authority is None or speed < MIN_SPEED:
    return None
  try:
    lines = model.laneLines
    probs = model.laneLineProbs
    stds = model.laneLineStds
    if len(lines) < 3 or len(probs) < 3 or len(stds) < 3:
      return None
    qualified = []
    for i in (1, 2):
      prob = _finite_number(probs[i])
      std = _finite_number(stds[i])
      if prob is None or std is None or not 0.0 <= prob <= 1.0 or std < 0.0:
        return None
      qualified.append(prob >= MIN_LANE_PROB and std <= MAX_LANE_STD)
    if not any(qualified):
      return None
    left_path, right_path, model_path = (_path(lines[1]), _path(lines[2]), _path(model.position)) if _paths is None else _paths[:3]
    if model_path is None:
      return None
    lookahead = clip_scalar(speed, 8.0, 35.0)
    model_y = _at(model_path, lookahead)
    if model_y is None:
      return None
    if all(qualified):
      if left_path is None or right_path is None:
        return None
      left, right = _at(left_path, lookahead), _at(right_path, lookahead)
      if left is None or right is None:
        return None
      width = right - left
      if MIN_LANE_WIDTH <= width <= MAX_LANE_WIDTH:
        safe_offset = min(MAX_OFFSET, max(0.0, width * 0.5 - MIN_CENTER_TO_LINE))
      elif (MIN_NARROW_LANE_WIDTH <= width < MIN_LANE_WIDTH and
            float(stds[1]) <= NARROW_LANE_MAX_STD and float(stds[2]) <= NARROW_LANE_MAX_STD):
        # High-confidence narrow local lane/curve (Route 29 Seg 18/20): center cleanly with zero offset
        # instead of dropping LaneCentering completely and drifting onto a painted boundary.
        safe_offset = 0.0
      elif _gore_target is not None and width > MAX_LANE_WIDTH:
        # Anchored to the continuing non-flaring line across a wide (> 4.8 m) freeway exit gore.
        safe_offset = 0.0
      else:
        return None
      center_y = _gore_target if _gore_target is not None else (left + right) * 0.5
      target_y = clip_scalar(
        center_y + clip_scalar(offset, -safe_offset, safe_offset),
        left + MIN_CENTER_TO_LINE,
        right - MIN_CENTER_TO_LINE,
      ) if _gore_target is not None else (center_y + clip_scalar(offset, -safe_offset, safe_offset))
    else:
      std_path = _path_xy(model.position.x, model.position.yStd) if _paths is None else _paths[3]
      if _single_target is not None:
        known_path = left_path if qualified[0] else right_path
        path_std = _at(std_path, lookahead) if std_path is not None else None
        if (known_path is None or _at(known_path, lookahead) is None or
            path_std is None or not 0. <= path_std <= E2E_MAX_PATH_STD):
          return None
      target_y = (_single_target if _single_target is not None else
                  _single_boundary_target(model, (left_path, right_path, model_path, std_path), qualified, lookahead, offset))
      if target_y is None:
        return None
    error = target_y - model_y
    if not all(qualified) and _single_target is not None:
      error = clip_scalar(error, -SingleLineTracker.MAX_PATH_DISAGREEMENT, SingleLineTracker.MAX_PATH_DISAGREEMENT)
    error_abs = abs(error)
    deadband = CENTER_ERROR_DEADBAND
    if not all(qualified) and _single_target is not None:
      # Keep a quiet zone while allowing a precise visible line to hold its
      # spacing more closely than an uncertain line.
      line_std = float(stds[1 if qualified[0] else 2])
      deadband = clip_scalar(line_std, SINGLE_LINE_DEADBAND_MIN, CENTER_ERROR_DEADBAND)
    error = math.copysign(max(0.0, error_abs - deadband), error)

    # Reduce lane authority only when path variance establishes confidence.
    try:
      std_path = _path_xy(model.position.x, model.position.yStd) if _paths is None else _paths[3]
    except (AttributeError, TypeError, ValueError, OverflowError):
      std_path = None
    if std_path is not None:
      path_std = _at(std_path, lookahead)
      if path_std is not None and 0.0 <= path_std <= E2E_MAX_PATH_STD:
        break_in = clip_scalar((error_abs - E2E_BREAK_IN_START) /
                                 (E2E_BREAK_IN_FULL - E2E_BREAK_IN_START), 0.0, 1.0)
        error *= 1.0 - clip_scalar(authority, 0.0, 1.0) * break_in
    correction = 2.0 * error / lookahead ** 2
    return correction if math.isfinite(correction) else None
  except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
    return None


def _limit_curb_push(
  model: Any,
  base: float,
  correction: float,
  speed: float,
  single_side: int | None,
  *,
  _paths=None,
  _edge_paths=None,
  measured: float | None = None,
  road_curv: float | None = None,
  verified_width: bool = True,
) -> float:
  """Prevent Lane Centering from pushing toward an observed curb or outside a curbed curve.

  Applies universally to all vehicles (with or without explicit BodyDimensions).
  Never interferes with straightaways on open roads, never blocks inward curve assistance,
  and never traps the vehicle over an encroached opposite visible lane line.
  """
  if correction == 0.0 or not all(math.isfinite(v) for v in (base, correction, speed)) or speed < MIN_SPEED:
    return correction
  push_right = correction > 0.0
  edge_index = 1 if push_right else 0
  sign = 1.0 if push_right else -1.0
  try:
    if len(model.roadEdges) <= edge_index or len(model.roadEdgeStds) <= edge_index:
      return correction
    edge_std = _finite_number(model.roadEdgeStds[edge_index])
    if edge_std is None or not 0.0 <= edge_std <= CURB_EDGE_MAX_STD:
      return correction
    edge_path = (_edge_paths[edge_index] if (_edge_paths is not None and len(_edge_paths) > edge_index)
                 else _path(model.roadEdges[edge_index]))
    if edge_path is None:
      return correction
    model_path = _paths[2] if _paths is not None else _path(model.position)
    lookahead = clip_scalar(speed, 8.0, 35.0)
    gaps = []
    for dist in (0.0, lookahead * 0.25, lookahead * 0.5):
      ey = _at(edge_path, dist)
      if ey is None:
        continue
      py = _at(model_path, dist) if model_path is not None else 0.0
      if py is None:
        py = 0.0
      gaps.append(sign * (ey - py))
    if not gaps:
      return correction
    min_edge_gap = min(gaps)
    if min_edge_gap >= CURB_SINGLE_LINE_CURVE_EDGE_M:
      return correction

    # Single-line anti-overdrive toward a nearby unlined curb (Route 2d Seg 45 bookmark fix):
    # if the model (`base`) is ALREADY steering toward the unlined side (`correction * base > 0`),
    # never pile a huge additional +0.8..+1.1 /km push on top of it toward a nearby road edge,
    # which triggers violent curb-avoidance limit cycles. When lane width is unverified, keep the
    # curb-protection zone consistent up to CURB_SINGLE_LINE_CURVE_EDGE_M so there is no step flip at 2.80 m.
    curb_zone_m = CURB_SINGLE_SAME_SIGN_EDGE_M if verified_width else CURB_SINGLE_LINE_CURVE_EDGE_M
    near_unlined_curb = single_side is not None and edge_index != single_side and min_edge_gap < curb_zone_m
    same_sign_cap: float | None = None
    if near_unlined_curb and correction * base > 0.0 and abs(base) > 0.00025:
      same_sign_cap = max(0.0, 0.00040 - 0.35 * abs(base))

    # Safety escape: if the car is actually encroaching on the opposite visible painted line,
    # keep the line-avoidance correction active:
    # - In single-line mode near an unlined curb, ramp smoothly from 0 at CURB_VISIBLE_LINE_SAFE_M (1.25 m)
    #   to 100% by 1.00 m so hovering at 1.24 <-> 1.26 m never creates a bang-bang step jump, while true
    #   encroachment (< 1.05 m) retains full protection against crossing the visible painted line.
    # - In both-lines mode (both painted lane boundaries validated), allow anti-corner-cutting even
    #   in curves whenever the car is encroaching on the inside line while the outside painted line
    #   and outside road edge still retain clear room.
    opp_idx = 1 if push_right else 2
    same_idx = 2 if push_right else 1
    if len(model.laneLines) > max(opp_idx, same_idx) and len(model.laneLineProbs) > max(opp_idx, same_idx):
      opp_prob = _finite_number(model.laneLineProbs[opp_idx])
      if opp_prob is not None and opp_prob >= MIN_LANE_PROB:
        opp_path = _path(model.laneLines[opp_idx])
        if opp_path is not None:
          opp_near = _at(opp_path, max(0.0, float(opp_path[0][0])))
          wide_edge_clear = (min_edge_gap - edge_std) >= 2.15
          opp_safe_m = (
            CURB_VISIBLE_LINE_SAFE_M if (verified_width or not near_unlined_curb)
            else (1.22 if wide_edge_clear else 1.08)
          )
          if opp_near is not None and (-sign) * opp_near < opp_safe_m:
            opp_dist = (-sign) * opp_near
            ramp_span = (
              0.25 if (verified_width or not near_unlined_curb)
              else (0.16 if wide_edge_clear else 0.12)
            )
            sl_enc_ramp = clip_scalar((opp_safe_m - opp_dist) / ramp_span, 0.0, 1.0)
            # On an unverified-width curbed suburban street (>= 33 mph), never fight an active turn outward
            # into the nearby curb unless the car is genuinely crowding (< 0.98 m) the painted line.
            # Require genuine curve evidence (painted line or measured yaw agreeing with base) so
            # dead-straight model bias pulling across the visible line never vetoes escape or wipes trim!
            if (not verified_width and near_unlined_curb and correction * base < 0.0 and
                speed >= SINGLE_LINE_LOW_SPEED_MAX_SPEED_MPS and opp_dist > 0.98):
              sl_curv_ev = abs(base)
              if measured is not None or road_curv is not None:
                b_sign = 1.0 if base > 0.0 else -1.0
                m_ag = max(0.0, measured * b_sign) if (measured is not None and math.isfinite(measured)) else 0.0
                r_ag = max(0.0, road_curv * b_sign) if (road_curv is not None and math.isfinite(road_curv)) else 0.0
                sl_curv_ev = min(abs(base), max(m_ag, r_ag))
              if sl_curv_ev >= 0.0008:
                return 0.0
            low_v_sl_escape = (
              near_unlined_curb
              and speed < SINGLE_LINE_LOW_SPEED_MAX_SPEED_MPS
              and opp_dist < SINGLE_LINE_LOW_SPEED_ENCROACH_M
              and (min_edge_gap - edge_std) >= SINGLE_LINE_LOW_SPEED_CURB_CLEAR_M
            )
            # When tire is actively crowding the visible painted line with generous verified clearance
            # to the opposite unlined edge (>= 1.95 m net of std, >= 0.95 m beyond tire), open full
            # single-line escape smoothly so steady model bias never crosses the visible painted line.
            deep_vis_escape = (
              near_unlined_curb
              and opp_dist < (1.18 if wide_edge_clear else 1.05)
              and (min_edge_gap - edge_std) >= 1.80
            )
            deep_vis_start = 1.18 if wide_edge_clear else 1.05
            deep_vis_span = 0.16 if wide_edge_clear else 0.12
            deep_vis_cap = (
              CURB_SINGLE_OUTWARD_ESCAPE_MAX_CORR +
              (SINGLE_LINE_RETURN_MAX_CORR - CURB_SINGLE_OUTWARD_ESCAPE_MAX_CORR) *
              clip_scalar((deep_vis_start - opp_dist) / deep_vis_span, 0.0, 1.0)
            ) if deep_vis_escape else CURB_SINGLE_OUTWARD_ESCAPE_MAX_CORR
            sl_escape_cap = (
              max(deep_vis_cap,
                  min(SINGLE_LINE_LOW_SPEED_MAX_CORR, SINGLE_LINE_LOW_SPEED_MAX_LAT_ACCEL / max(speed * speed, 25.0)))
              if low_v_sl_escape else deep_vis_cap
            ) * sl_enc_ramp
            if abs(base) < CURB_ESCAPE_MAX_CURV:
              if near_unlined_curb:
                bound = sl_escape_cap
                if same_sign_cap is not None:
                  escape_floor = max(
                    CURB_SINGLE_SAME_SIGN_ESCAPE_FLOOR * sl_enc_ramp,
                    min(sl_escape_cap, 0.085 / max(speed * speed, 25.0)),
                  )
                  bound = min(bound, max(escape_floor, same_sign_cap * sl_enc_ramp))
                return clip_scalar(correction, -bound, bound)
              return correction
            if (correction * base > 0.0 and edge_std <= CURB_INWARD_ESCAPE_MAX_STD and
                (min_edge_gap - edge_std) >= CURB_INWARD_ESCAPE_CLEARANCE_M):
              if near_unlined_curb:
                bound = sl_escape_cap
                if same_sign_cap is not None:
                  escape_floor = max(
                    CURB_SINGLE_SAME_SIGN_ESCAPE_FLOOR * sl_enc_ramp,
                    min(sl_escape_cap, 0.085 / max(speed * speed, 25.0)),
                  )
                  bound = min(bound, max(escape_floor, same_sign_cap * sl_enc_ramp))
                return clip_scalar(correction, -bound, bound)
              return correction
            outward_max_curv = (
              CURB_SINGLE_OUTWARD_ESCAPE_LOW_SPEED_MAX_CURV
              if speed < SINGLE_LINE_LOW_SPEED_MAX_SPEED_MPS
              else CURB_SINGLE_OUTWARD_ESCAPE_MAX_CURV
            )
            if (single_side is not None and edge_std <= CURB_SINGLE_OUTWARD_ESCAPE_MAX_STD and
                (min_edge_gap - edge_std) >= CURB_SINGLE_OUTWARD_ESCAPE_CLEARANCE_M and
                abs(base) <= outward_max_curv):
              if near_unlined_curb:
                return clip_scalar(correction, -sl_escape_cap, sl_escape_cap)
              return correction
            if single_side is None and min_edge_gap >= CURB_BOTH_LINE_ENCROACH_MIN_EDGE_M:
              same_prob = _finite_number(model.laneLineProbs[same_idx])
              same_path = _path(model.laneLines[same_idx]) if (same_prob is not None and same_prob >= MIN_LANE_PROB) else None
              same_near = _at(same_path, max(0.0, float(same_path[0][0]))) if same_path is not None else None
              if same_near is not None and sign * same_near >= CURB_BOTH_LINE_ENCROACH_SAME_LINE_M:
                return correction

    if same_sign_cap is not None and abs(correction) > same_sign_cap:
      correction = math.copysign(same_sign_cap, correction)
      if correction == 0.0:
        return 0.0

    # Case A: single-line mode pushing toward the unlined/curbed side.
    # Use a C0-continuous linear ramp instead of a hard step cliff at 2.45 m so hovering near a
    # curb never creates a bang-bang limit cycle. When lane width is unverified (blind DEFAULT_SPACING
    # 1.70 m guess without a recent two-line measurement) and the car is safely clear of the visible
    # painted line (safety escape above handles < 1.25 m), never push into a nearby curb (< 3.10 m).
    if single_side is not None and edge_index != single_side:
      if correction * base < 0.0 and abs(base) >= CURB_SINGLE_LINE_CURVE_MIN:
        return 0.0
      edge_floor = CURB_SINGLE_LINE_EDGE_M if verified_width else CURB_SINGLE_LINE_UNVERIFIED_EDGE_M
      edge_ceil = CURB_SINGLE_LINE_RAMP_M if verified_width else CURB_SINGLE_LINE_CURVE_EDGE_M
      if min_edge_gap <= edge_floor:
        return 0.0
      if min_edge_gap < edge_ceil:
        scale = clip_scalar((min_edge_gap - edge_floor) / max(edge_ceil - edge_floor, 0.05), 0.0, 1.0)
        return correction * scale

    # Case B: both-lines mode pushing outside a genuine curve toward a nearby road edge.
    # Require painted-road or measured-yaw curvature agreement with `base` so a biased driving model
    # pulling hard off-center on a straight curbed suburban street never falsely vetoes Lane Centering.
    if single_side is None and correction * base < 0.0 and min_edge_gap < CURB_BOTH_LINE_EDGE_M:
      curv_evidence = abs(base)
      if measured is not None or road_curv is not None:
        base_sign = 1.0 if base > 0.0 else -1.0
        meas_agree = max(0.0, measured * base_sign) if (measured is not None and math.isfinite(measured)) else 0.0
        road_agree = max(0.0, road_curv * base_sign) if (road_curv is not None and math.isfinite(road_curv)) else 0.0
        curv_evidence = min(abs(base), max(meas_agree, road_agree))
      if curv_evidence >= CURB_BOTH_LINE_CURVE_START:
        fade = clip_scalar((curv_evidence - CURB_BOTH_LINE_CURVE_START) /
                           (CURB_BOTH_LINE_CURVE_FULL - CURB_BOTH_LINE_CURVE_START), 0.0, 1.0)
        return correction * (1.0 - fade)
  except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
    return correction
  return correction


def _reader_geometry_key(model):
  if not isinstance(model, capnp.lib.capnp._DynamicStructReader):
    return None
  try:
    return (tuple(model.laneLineProbs), tuple(model.laneLineStds),
            *((tuple(line.x), tuple(line.y)) for line in (model.laneLines[1], model.laneLines[2])),
            tuple(model.position.x), tuple(model.position.y), tuple(model.position.yStd),
            tuple(model.roadEdgeStds), tuple((tuple(edge.x), tuple(edge.y)) for edge in model.roadEdges))
  except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
    return None


def _path_heading_and_curv(path: tuple[np.ndarray, np.ndarray], near_x: float, speed: float) -> tuple[float | None, float | None]:
  """Curvature-invariant tangent heading error dy/dx and road curvature d2y/dx2 at x=0."""
  xs, ys = path
  h = clip_scalar(speed * 0.30, 3.5, 7.5)
  x2 = near_x + 2.0 * h
  if not (xs[0] <= near_x and x2 <= xs[-1]):
    return None, None
  y0, y1, y2 = np.interp((near_x, near_x + h, x2), xs, ys)
  slope_near = (-3.0 * float(y0) + 4.0 * float(y1) - float(y2)) / (2.0 * h)
  curv = (float(y0) - 2.0 * float(y1) + float(y2)) / (h * h)
  slope_zero = slope_near - curv * near_x
  if not (math.isfinite(slope_zero) and math.isfinite(curv)) or abs(slope_zero) > CLOSING_MAX_SLOPE:
    return None, None
  return slope_zero, curv


def _path_heading_slope(path: tuple[np.ndarray, np.ndarray], near_x: float, speed: float) -> float | None:
  """Curvature-invariant tangent heading error dy/dx at x=0 for y(x) = y0 + b*x + 0.5*k*x^2."""
  return _path_heading_and_curv(path, near_x, speed)[0]


def _closing_velocity_scale(
  position_error: float,
  heading_slope: float | None,
  speed: float,
  delay: float,
  *,
  closing_accel: float = 0.0,
) -> float:
  """Fraction of centering push still needed after accounting for closing velocity and rotational momentum."""
  if heading_slope is None or speed < MIN_SPEED:
    return 1.0
  err_sign = 1.0 if position_error > 0.0 else (-1.0 if position_error < 0.0 else 0.0)
  if err_sign == 0.0:
    return 1.0
  lead_time = clip_scalar(delay + CLOSING_BASE_SETTLE_S, CLOSING_LEAD_MIN_S, CLOSING_LEAD_MAX_S)
  # Signed closing slope: positive when angled back toward centerline, negative when still drifting away.
  signed_closing_slope = -err_sign * heading_slope
  if signed_closing_slope > CLOSING_SLOPE_DEADBAND:
    closing_vel_dist = (signed_closing_slope - CLOSING_SLOPE_DEADBAND) * speed * lead_time
  elif signed_closing_slope < -CLOSING_SLOPE_DEADBAND:
    closing_vel_dist = (signed_closing_slope + CLOSING_SLOPE_DEADBAND) * speed * lead_time
  else:
    closing_vel_dist = 0.0
  eff_accel = max(0.0, closing_accel - CLOSING_ACCEL_DEADBAND) if math.isfinite(closing_accel) else 0.0
  # Full 2nd-order stopping distance from existing rotational momentum:
  # 0.5*a*T^2 during actuator lag/unwind + 0.5*a*T^2 to brake the gained lateral velocity a*T.
  accel_lead_time = lead_time + 0.15
  closing_acc_dist = eff_accel * accel_lead_time * accel_lead_time
  closing_dist = closing_vel_dist + closing_acc_dist
  if closing_dist <= 0.0:
    return 1.0
  return clip_scalar(1.0 - closing_dist / max(abs(position_error), CLOSING_MIN_ERR_DENOM_M), 0.0, 1.0)



def _damp_centering_reinforcement(correction: float, base: float, speed: float, position_error: float) -> float:
  if correction * base <= 0.0:
    return correction
  road_speed = min(clip_scalar((speed - 8.0) / 2.5, 0.0, 1.0), clip_scalar((23.0 - speed) / 6.0, 0.0, 1.0))
  centered = clip_scalar((0.35 - abs(position_error)) / 0.15, 0.0, 1.0)
  accel = abs(base) * speed * speed
  shallow = min(clip_scalar(accel / 0.07, 0.0, 1.0), clip_scalar((0.45 - accel) / 0.23, 0.0, 1.0))
  return correction * (1.0 - 0.80 * road_speed * centered * shallow)


def _damp_highway_curve_resistance(correction: float, base: float, speed: float, position_error: float) -> float:
  """Calm centered AC chatter on highway curves while preserving steady _position_trim & corner-cutting guard.

  At 50-75 mph in curves (|base| >= 0.00045/m):
  - Outward (correction * base < 0): smooth C1 smoothstep damping (55% inside +-4 cm, releasing smoothly
    across 4..16 cm) eliminates the old 3.3x gain cliff across 6..9.5 cm that caused highway-curve
    micro-adjustments on fast racks (Issues #30 & #31).
  - Inward same-sign reinforcement (correction * base > 0): smooth C1 smoothstep damping (45% inside +-6 cm,
    releasing across 6..18 cm) prevents model+LC double-steering from amplifying curve weave.
  """
  hwy = clip_scalar((speed - 21.0) / 5.0, 0.0, 1.0)
  if hwy <= 0.0:
    return correction
  curved = clip_scalar((abs(base) - 0.00045) / 0.00035, 0.0, 1.0)
  if curved <= 0.0:
    return correction
  if correction * base < 0.0:
    c = clip_scalar((0.160 - abs(position_error)) / 0.120, 0.0, 1.0)
    centered = c * c * (3.0 - 2.0 * c)
    return correction * (1.0 - 0.55 * hwy * curved * centered)
  if correction * base > 0.0:
    gentle_inward = clip_scalar((0.0032 - abs(base)) / 0.0012, 0.0, 1.0)
    c = clip_scalar((0.180 - abs(position_error)) / 0.120, 0.0, 1.0)
    centered = c * c * (3.0 - 2.0 * c)
    return correction * (1.0 - 0.45 * hwy * curved * centered * gentle_inward)
  return correction



class LaneCenteringController:
  def __init__(self, *, body: BodyDimensions | None = None, body_required: bool = False,
               damp_centered_highway: bool = False, highway_center_damping: float | None = None,
               center_damping_min_speed: float = 18.0) -> None:
    self._correction = 0.0
    self._position_trim = 0.0
    self._position_age = 0.0
    self._position_clock = 0.0
    self._command_history: deque[tuple[float, float, float]] = deque(maxlen=150)
    self._geometry_cache = None
    self._edge_cache = None
    self._last_clearance_verified = None
    self._tracker = SingleLineTracker()
    self._body = body
    self._body_required = body_required
    self._damp_centered_highway = damp_centered_highway
    if highway_center_damping is None:
      self._highway_center_damping = 0.75 if damp_centered_highway else 0.0
    else:
      self._highway_center_damping = clip_scalar(float(highway_center_damping), 0.0, 0.75)
    self._center_damping_min_speed = max(MIN_SPEED, float(center_damping_min_speed))
    self._clearance_observation = None
    self._pingpong_side = 0
    self._pingpong_dc = 0.0
    self._pingpong_base_dc: float | None = None
    self._pingpong_last_flip_t = -1e9
    self._pingpong_reversals: deque[float] = deque(maxlen=16)
    self._pingpong_curve_s = 0.0
    self._pingpong_single_s = 0.0
    self._pingpong_last_track_side: int | None = None
    self._pingpong_intensity = 0.0
    self._curve_pp_dc: float | None = None
    self._curve_pp_side = 0
    self._curve_pp_last_flip_t = -1e9
    self._curve_pp_reversals: deque[float] = deque(maxlen=16)
    self._curve_pp_off_s = 0.0
    self._curve_pp_intensity = 0.0
    self._edge_side: int | None = None
    self._edge_spacing = 0.0
    self._edge_last_dist: float | None = None
    self._edge_road_width: float | None = None
    self._edge_mem_clock = 0.0
    self._edge_mem_travel = 0.0
    self._edge_travel = 0.0
    self._edge_unmarked_side: int | None = None
    self._edge_unmarked_s = 0.0
    self._edge_unmarked_spacing = 0.0
    self._edge_hold_trim = 0.0
    self._saved_dropout_trim = 0.0
    self._saved_dropout_at = -1e9
    self._dropout_elapsed_s = 0.0
    self._reacquire_elapsed_s = REACQUIRE_SETTLE_S
    self._disturbance_accel = 0.0
    self._dist_last_sample_id: int | None = None
    self._dist_last_slope: float | None = None
    self._dist_last_near: float | None = None
    self._dist_last_curv: float | None = None
    self._dist_last_clock = 0.0
    self._dist_prev_meas = 0.0
    self._dist_meas_hist: deque[float] = deque(maxlen=2)
    self._preserve_trim_on_guard = False

  def _clear_disturbance(self) -> None:
    self._disturbance_accel = 0.0
    self._dist_last_sample_id = None
    self._dist_last_slope = None
    self._dist_last_near = None
    self._dist_last_curv = None
    self._dist_last_clock = 0.0
    self._dist_prev_meas = 0.0
    self._dist_meas_hist.clear()
    self._preserve_trim_on_guard = False

  def _update_disturbance_accel(
    self,
    sample_id: int,
    near: float,
    heading_slope: float | None,
    road_curv: float | None,
    measured: float,
    speed: float,
    dt: float,
  ) -> None:
    """Estimate steady external lateral acceleration (road crown, crosswind, alignment pull).

    Comparing actual ground-track curvature (road_curv - d(heading_slope)/dt / v) against
    delay-aligned measured steering curvature isolates real steady chassis disturbances on
    fast suburban/highway roads (>= 17 m/s) without reacting to curves, gore-anchor jumps,
    or pinion-vs-camera phase lag at 25-35 mph city speeds (Issue #25a).
    """
    if (self._tracker.side is not None or self._tracker.gore_anchor or speed < DISTURBANCE_MIN_SPEED or
        heading_slope is None or road_curv is None or abs(road_curv) > 0.0040):
      self._disturbance_accel *= math.exp(-dt / 4.0)
      if abs(self._disturbance_accel) < 1e-4:
        self._disturbance_accel = 0.0
      self._dist_last_slope = None
      self._dist_last_near = None
      self._dist_last_curv = None
      self._dist_last_sample_id = None
      self._dist_meas_hist.clear()
      return
    if sample_id != self._dist_last_sample_id:
      self._dist_meas_hist.append(measured)
      aligned_meas = self._dist_meas_hist[0] if len(self._dist_meas_hist) >= 2 else measured
      if self._dist_last_slope is not None and self._dist_last_near is not None:
        dt_m = self._position_clock - self._dist_last_clock
        geom_moved = abs(near - self._dist_last_near) > 1e-6 or abs(heading_slope - self._dist_last_slope) > 1e-6
        if geom_moved and 0.02 <= dt_m <= 0.25:
          d_slope_dt = (heading_slope - self._dist_last_slope) / dt_m
          k_ground = road_curv - d_slope_dt / speed
          meas_mid = 0.5 * (self._dist_prev_meas + aligned_meas)
          a_dist_obs = (k_ground - meas_mid) * speed * speed
          if math.isfinite(a_dist_obs) and abs(a_dist_obs) <= DISTURBANCE_OBS_MAX_ACCEL:
            # Smoothly scale disturbance cap with speed (0 at 14 m/s -> 0.55 m/s^2 at 22 m/s) so
            # 25-35 mph suburban roads cannot build multi-mrad/m bias while highways keep full crosswind rejection.
            eff_dist_max = DISTURBANCE_MAX_ACCEL * clip_scalar((speed - DISTURBANCE_MIN_SPEED) / 8.0, 0.0, 1.0)
            alpha = dt_m / (DISTURBANCE_TAU_S + dt_m)
            self._disturbance_accel = clip_scalar(
              self._disturbance_accel + alpha * (a_dist_obs - self._disturbance_accel),
              -eff_dist_max, eff_dist_max,
            )
          else:
            # Decay gently on transient spikes rather than freezing a biased disturbance estimate.
            self._disturbance_accel *= math.exp(-dt_m / 3.0)
            if abs(self._disturbance_accel) < 1e-4:
              self._disturbance_accel = 0.0
      self._dist_last_sample_id = sample_id
      self._dist_last_slope = heading_slope
      self._dist_last_near = near
      self._dist_last_curv = road_curv
      self._dist_last_clock = self._position_clock
      self._dist_prev_meas = aligned_meas

  def _clear_edge_memory(self) -> None:
    self._edge_side = None
    self._edge_spacing = 0.0
    self._edge_last_dist = None
    self._edge_road_width = None
    self._edge_mem_clock = 0.0
    self._edge_mem_travel = 0.0
    self._edge_unmarked_side = None
    self._edge_unmarked_s = 0.0
    self._edge_unmarked_spacing = 0.0
    self._edge_hold_trim = 0.0

  def reset(self) -> None:
    self._correction = 0.0
    self._position_trim = 0.0
    self._position_age = 0.0
    self._position_clock = 0.0
    self._command_history.clear()
    self._geometry_cache = None
    self._edge_cache = None
    self._last_clearance_verified = None
    self._tracker.reset()
    self._pingpong_side = 0
    self._pingpong_dc = 0.0
    self._pingpong_base_dc = None
    self._pingpong_last_flip_t = -1e9
    self._pingpong_reversals.clear()
    self._pingpong_curve_s = 0.0
    self._pingpong_single_s = 0.0
    self._pingpong_last_track_side = None
    self._pingpong_intensity = 0.0
    self._curve_pp_dc = None
    self._curve_pp_side = 0
    self._curve_pp_last_flip_t = -1e9
    self._curve_pp_reversals.clear()
    self._curve_pp_off_s = 0.0
    self._curve_pp_intensity = 0.0
    self._edge_travel = 0.0
    self._saved_dropout_trim = 0.0
    self._saved_dropout_at = -1e9
    self._dropout_elapsed_s = 0.0
    self._reacquire_elapsed_s = REACQUIRE_SETTLE_S
    self._clear_edge_memory()
    self._clear_disturbance()

  @staticmethod
  def _sample_road_edges(model: Any, lookahead: float, *, _paths=None, _edge_paths=None) -> tuple[tuple[float, float, float] | None, tuple[float, float, float] | None]:
    """Return ((near_dist, look_dist, std) or None) for left (0) and right (1) road edges."""
    out: list[tuple[float, float, float] | None] = [None, None]
    try:
      edges = model.roadEdges
      stds = model.roadEdgeStds
      if len(edges) < 2 or len(stds) < 2:
        return None, None
      model_path = _paths[2] if _paths is not None else _path(model.position)
      for idx in (0, 1):
        estd = _finite_number(stds[idx])
        if estd is None or estd < 0.0 or estd > EDGE_HOLD_ACTIVE_MAX_STD:
          continue
        epath = (_edge_paths[idx] if (_edge_paths is not None and len(_edge_paths) > idx)
                 else _path(edges[idx]))
        if epath is None:
          continue
        near_x = max(0.0, float(epath[0][0]))
        ey_near = _at(epath, near_x)
        ey_mid = _at(epath, lookahead * 0.5)
        ey_look = _at(epath, lookahead)
        if ey_near is None or ey_mid is None or ey_look is None:
          continue
        py_near = (_at(model_path, near_x) if model_path is not None else 0.0) or 0.0
        py_look = (_at(model_path, lookahead) if model_path is not None else 0.0) or 0.0
        sign = -1.0 if idx == 0 else 1.0
        d_near = sign * (ey_near - py_near)
        d_look = sign * (ey_look - py_look)
        if d_near > 0.2 and d_look > 0.2:
          out[idx] = (d_near, d_look, estd)
    except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
      return None, None
    return out[0], out[1]

  @staticmethod
  def _both_lines_missing(model: Any) -> bool:
    """True only when model carries valid laneLineProbs/Stds and NEITHER painted line qualifies."""
    try:
      probs = model.laneLineProbs
      stds = model.laneLineStds
      if len(probs) < 3 or len(stds) < 3:
        return False
      for i in (1, 2):
        prob = _finite_number(probs[i])
        std = _finite_number(stds[i])
        if prob is None or std is None or not 0.0 <= prob <= 1.0 or std < 0.0:
          return False
        if prob >= MIN_LANE_PROB and std <= MAX_LANE_STD:
          return False
      return True
    except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
      return False

  def _observe_road_edge_memory(self, model: Any, base: float, speed: float, dt: float, *, has_lines: bool, _paths=None, _edge_paths=None) -> None:
    if abs(base) >= EDGE_HOLD_MAX_BASE_CURV or speed > EDGE_HOLD_MAX_SPEED_MPS:
      self._edge_unmarked_s = 0.0
      return
    lookahead = clip_scalar(speed, 8.0, 35.0)
    left_e, right_e = self._sample_road_edges(model, lookahead, _paths=_paths, _edge_paths=_edge_paths)
    if left_e is not None and right_e is not None:
      tot_w = left_e[0] + right_e[0]
      if tot_w < EDGE_HOLD_MIN_ROAD_WIDTH_M or tot_w > EDGE_HOLD_MAX_ROAD_WIDTH_M:
        if not has_lines:
          self._edge_unmarked_s = 0.0
        else:
          self._clear_edge_memory()
        return

    candidates = []
    for side, info in ((0, left_e), (1, right_e)):
      if info is not None and info[2] <= EDGE_HOLD_MEM_MAX_STD and EDGE_HOLD_MIN_SPACING_M <= info[0] <= EDGE_HOLD_MAX_MEM_SPACING_M:
        candidates.append((info[0], side, info[1]))
    if not candidates:
      if not has_lines:
        self._edge_unmarked_s = 0.0
      return
    candidates.sort(key=lambda item: item[0])
    d_near, side, _ = candidates[0]
    other = right_e if side == 0 else left_e
    # Reject wide multi-lane arterials (e.g. 4-lane boulevard with far edge > 7.5 m) even when far edge std is noisy.
    opp_idx = 1 if side == 0 else 0
    if other is None:
      try:
        epath_opp = (_edge_paths[opp_idx] if (_edge_paths is not None and len(_edge_paths) > opp_idx)
                     else (_path(model.roadEdges[opp_idx]) if len(model.roadEdges) > opp_idx else None))
        if epath_opp is not None:
          ey_opp = _at(epath_opp, max(0.0, float(epath_opp[0][0])))
          opp_raw = ((-1.0 if opp_idx == 0 else 1.0) * ey_opp) if ey_opp is not None else None
          if opp_raw is not None and (d_near + opp_raw) > EDGE_HOLD_MAX_ROAD_WIDTH_M:
            if has_lines:
              self._clear_edge_memory()
            else:
              self._edge_unmarked_s = 0.0
            return
      except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
        pass

    if has_lines:
      self._edge_unmarked_s = 0.0
      # Anchor memorized spacing to true painted lane center (invariant to pre-unmarked car drift!)
      edge_ref = d_near
      if self._tracker.path is not None:
        lc_near = _at(self._tracker.path, max(0.0, float(self._tracker.path[0][0])))
        if lc_near is not None and math.isfinite(lc_near):
          side_sign = 1.0 if side == 1 else -1.0
          edge_ref = d_near - side_sign * lc_near
      clamped = clip_scalar(edge_ref, 1.45, 2.50)
      if self._edge_side == side:
        alpha = dt / (1.5 + dt)
        self._edge_spacing += alpha * (clamped - self._edge_spacing)
      else:
        self._edge_side = side
        self._edge_spacing = clamped
        self._edge_road_width = None
      if other is not None:
        cur_w = d_near + other[0]
        if self._edge_road_width is None:
          self._edge_road_width = cur_w
        else:
          alpha_w = dt / (1.5 + dt)
          self._edge_road_width += alpha_w * (cur_w - self._edge_road_width)
      self._edge_last_dist = d_near
      self._edge_mem_clock = self._position_clock
      self._edge_mem_travel = self._edge_travel
    elif (self._edge_side is None and abs(base) < 0.0018 and d_near <= 2.45 and
          other is not None and other[0] >= 3.2 and 5.0 <= (d_near + other[0]) <= EDGE_HOLD_MAX_ROAD_WIDTH_M):
      # Unmarked 2-lane road: acquire whichever side the car is steadily positioned on (LHD + RHD safe).
      if self._edge_unmarked_side == side:
        self._edge_unmarked_s += dt
        alpha = dt / (1.0 + dt)
        self._edge_unmarked_spacing += alpha * (clip_scalar(d_near, 1.45, 2.40) - self._edge_unmarked_spacing)
      else:
        self._edge_unmarked_side = side
        self._edge_unmarked_s = dt
        self._edge_unmarked_spacing = clip_scalar(d_near, 1.45, 2.40)
      if self._edge_unmarked_s >= EDGE_HOLD_UNMARKED_ACQUIRE_S:
        self._edge_side = side
        self._edge_spacing = self._edge_unmarked_spacing
        self._edge_last_dist = d_near
        self._edge_road_width = d_near + other[0]
        self._edge_mem_clock = self._position_clock
        self._edge_mem_travel = self._edge_travel

  def _road_edge_side_hold_target(self, model: Any, base: float, speed: float, authority: float, dt: float = 0.01, *, _paths=None, _edge_paths=None) -> float | None:
    if self._edge_side is None or abs(base) >= EDGE_HOLD_MAX_BASE_CURV or speed > EDGE_HOLD_MAX_SPEED_MPS:
      return None
    if ((self._position_clock - self._edge_mem_clock) > EDGE_HOLD_MAX_AGE_S or
        (self._edge_travel - self._edge_mem_travel) > EDGE_HOLD_MAX_DIST_M):
      self._clear_edge_memory()
      return None
    lookahead = clip_scalar(speed, 8.0, 35.0)
    left_e, right_e = self._sample_road_edges(model, lookahead, _paths=_paths, _edge_paths=_edge_paths)
    info = left_e if self._edge_side == 0 else right_e
    other = right_e if self._edge_side == 0 else left_e
    if info is None:
      return None
    d_near, d_look, _ = info
    if other is not None:
      tot_w = d_near + other[0]
      if tot_w < EDGE_HOLD_MIN_ROAD_WIDTH_M or tot_w > EDGE_HOLD_MAX_ROAD_WIDTH_M:
        self._clear_edge_memory()
        return None
      # Pure-geometry road-widening check (Drive 3a Seg 31 & Seg 36): when the car truly drifts away
      # from the memorized edge, `other` shrinks by the same amount so `tot_w` stays constant.
      # If `tot_w` expands > 0.55 m, the road itself opened up (intersection, turn bay, or ramp gore).
      if self._edge_road_width is not None and tot_w > self._edge_road_width + EDGE_HOLD_MAX_WIDTH_GROWTH_M:
        self._clear_edge_memory()
        return None
    if self._edge_last_dist is not None and abs(d_near - self._edge_last_dist) > EDGE_HOLD_MAX_JUMP_M:
      self._clear_edge_memory()
      return None
    self._edge_last_dist = d_near

    # Positive sign = push toward right edge (idx=1); negative = push toward left edge (idx=0).
    toward_edge_sign = 1.0 if self._edge_side == 1 else -1.0
    # Never pile blind road-edge pull on top of an active same-sign curve (Drive 3a Seg 31).
    if base * toward_edge_sign > 0.0 and abs(base) >= 0.0010:
      return None
    drift_center = d_look - self._edge_spacing
    too_close = max(EDGE_HOLD_MIN_SPACING_M, self._edge_spacing - 0.35) - d_look
    if drift_center > EDGE_HOLD_DEADBAND_M:
      err = toward_edge_sign * (drift_center - EDGE_HOLD_DEADBAND_M)
      # Bounded integral trim ONLY against sustained drift toward the oncoming/middle side
      trim_err = max(0.0, (d_near - self._edge_spacing) - EDGE_HOLD_DEADBAND_M)
      self._edge_hold_trim = clip_scalar(
        self._edge_hold_trim + toward_edge_sign * trim_err * EDGE_HOLD_TRIM_GAIN * dt,
        -EDGE_HOLD_TRIM_MAX_ACCEL, EDGE_HOLD_TRIM_MAX_ACCEL,
      )
    elif too_close > 0.0:
      err = -toward_edge_sign * too_close
      self._edge_hold_trim = 0.0
    else:
      if base * self._edge_hold_trim < 0.0 and abs(base) >= 0.00035:
        self._edge_hold_trim = 0.0
      else:
        self._edge_hold_trim *= math.exp(-dt / 0.45)
      trim_curv = self._edge_hold_trim / max(speed * speed, 25.0)
      return clip_scalar(trim_curv, -EDGE_HOLD_MAX_CORRECTION, EDGE_HOLD_MAX_CORRECTION)
    break_in = clip_scalar((abs(err) - E2E_BREAK_IN_START) / (E2E_BREAK_IN_FULL - E2E_BREAK_IN_START), 0.0, 1.0)
    err *= 1.0 - clip_scalar(authority, 0.0, 1.0) * break_in
    gain = 0.80 if drift_center > EDGE_HOLD_DEADBAND_M else 0.65
    curv = (2.0 * err / (lookahead * lookahead)) * gain + self._edge_hold_trim / max(speed * speed, 25.0)
    if not math.isfinite(curv):
      return None
    return clip_scalar(curv, -EDGE_HOLD_MAX_CORRECTION, EDGE_HOLD_MAX_CORRECTION)

  def _update_pingpong_intensity(self, position_error: float, speed: float, base: float, dt: float) -> float:
    """Track genuine multi-reversal straightaway sway; 0.0 on curves & one-sided drift."""
    alpha_dc = dt / (PINGPONG_DC_TAU_S + dt)
    self._pingpong_dc += alpha_dc * (position_error - self._pingpong_dc)
    if self._pingpong_base_dc is None:
      self._pingpong_base_dc = base
    else:
      alpha_bdc = dt / (PINGPONG_BASE_DC_TAU_S + dt)
      self._pingpong_base_dc += alpha_bdc * (base - self._pingpong_base_dc)
    abs_base_dc = abs(self._pingpong_base_dc)
    # Only treat large instantaneous base curvature as a curve when it aligns with non-zero road DC
    # (a genuine tightening turn) or exceeds 2.5 /km; symmetric +-1.5 /km straight-road oscillations
    # (Route 2d Seg 45) have abs_base_dc ~ 0 and must keep the ping-pong damper armed!
    instant_curve = (
      abs(base) > 0.0025
      or (abs(base) * speed * speed > 0.75)
      or (abs(base) > PINGPONG_INSTANT_CLEAR_CURV and abs_base_dc > 0.00035 and (base * self._pingpong_base_dc) > 0.0)
    )
    if abs_base_dc > PINGPONG_CLEAR_CURV or instant_curve or speed < PINGPONG_MIN_SPEED:
      self._pingpong_curve_s += dt
      if self._pingpong_curve_s >= PINGPONG_CURVE_CLEAR_S:
        self._pingpong_side = 0
        self._pingpong_reversals.clear()
        self._pingpong_intensity = 0.0
      return self._pingpong_intensity
    self._pingpong_curve_s = 0.0
    ac_err = position_error - self._pingpong_dc
    if abs_base_dc <= PINGPONG_MAX_BASE_CURV and not instant_curve and abs(ac_err) >= PINGPONG_ERR_THRESH_M:
      side = 1 if ac_err > 0.0 else -1
      # Reject one-sided road-crown breathing where the car recovers partway toward center
      # without meaningfully crossing onto the opposite side (-2 cm suburban -> +4 cm at 60+ mph;
      # Route 2e Seg 25: +19 cm -> +7.5 cm right or +2.6 cm blip must not trip highway ping-pong).
      min_cross = -0.02 + 0.06 * clip_scalar((speed - 22.0) / 4.0, 0.0, 1.0)
      if side * position_error >= min_cross:
        if (self._pingpong_side != 0 and side != self._pingpong_side
            and (self._position_clock - self._pingpong_last_flip_t) >= PINGPONG_MIN_SPACING_S):
          self._pingpong_reversals.append(self._position_clock)
          self._pingpong_last_flip_t = self._position_clock
          self._pingpong_side = side
        elif self._pingpong_side == 0:
          self._pingpong_side = side
          self._pingpong_last_flip_t = self._position_clock
    while self._pingpong_reversals and (self._position_clock - self._pingpong_reversals[0]) > PINGPONG_WINDOW_S:
      self._pingpong_reversals.popleft()
    n_rev = len(self._pingpong_reversals)
    desired = 1.0 if n_rev >= 3 else (0.50 if n_rev == 2 else 0.0)
    tau = PINGPONG_ATTACK_TAU_S if desired > self._pingpong_intensity else PINGPONG_DECAY_TAU_S
    alpha = 1.0 - math.exp(-dt / max(tau, 1e-3))
    self._pingpong_intensity += alpha * (desired - self._pingpong_intensity)
    if self._pingpong_intensity < 1e-4 and desired == 0.0:
      self._pingpong_intensity = 0.0
    return self._pingpong_intensity

  def _update_curve_weave_intensity(self, position_error: float, speed: float, base: float, dt: float) -> float:
    """Track sustained multi-reversal AC lateral weaving around a steady curve offset."""
    abs_base_dc = abs(self._pingpong_base_dc) if self._pingpong_base_dc is not None else abs(base)
    on_curve = (
      speed >= CURVE_WEAVE_MIN_SPEED
      and PINGPONG_CLEAR_CURV < abs_base_dc <= CURVE_WEAVE_MAX_BASE_DC
      and abs(base) <= CURVE_WEAVE_MAX_BASE_INST
    )
    if not on_curve:
      self._curve_pp_intensity *= math.exp(-dt / 0.5)
      if self._curve_pp_intensity < 1e-4:
        self._curve_pp_intensity = 0.0
      self._curve_pp_off_s += dt
      if self._curve_pp_off_s >= 0.60:
        self._curve_pp_dc = None
        self._curve_pp_side = 0
        self._curve_pp_reversals.clear()
      return self._curve_pp_intensity
    self._curve_pp_off_s = 0.0
    if self._curve_pp_dc is None:
      self._curve_pp_dc = position_error
    else:
      alpha_dc = dt / (CURVE_WEAVE_DC_TAU_S + dt)
      self._curve_pp_dc += alpha_dc * (position_error - self._curve_pp_dc)
    ac_err = position_error - self._curve_pp_dc
    if abs(ac_err) >= CURVE_WEAVE_ERR_THRESH_M:
      side = 1 if ac_err > 0.0 else -1
      if (self._curve_pp_side != 0 and side != self._curve_pp_side
          and (self._position_clock - self._curve_pp_last_flip_t) >= CURVE_WEAVE_MIN_SPACING_S):
        self._curve_pp_reversals.append(self._position_clock)
        self._curve_pp_last_flip_t = self._position_clock
        self._curve_pp_side = side
      elif self._curve_pp_side == 0:
        self._curve_pp_side = side
        self._curve_pp_last_flip_t = self._position_clock
    while self._curve_pp_reversals and (self._position_clock - self._curve_pp_reversals[0]) > CURVE_WEAVE_WINDOW_S:
      self._curve_pp_reversals.popleft()
    n_rev = len(self._curve_pp_reversals)
    desired = 1.0 if n_rev >= 3 else (0.50 if n_rev == 2 else 0.0)
    tau = CURVE_WEAVE_ATTACK_TAU_S if desired > self._curve_pp_intensity else CURVE_WEAVE_DECAY_TAU_S
    alpha = 1.0 - math.exp(-dt / max(tau, 1e-3))
    self._curve_pp_intensity += alpha * (desired - self._curve_pp_intensity)
    if self._curve_pp_intensity < 1e-4 and desired == 0.0:
      self._curve_pp_intensity = 0.0
    return self._curve_pp_intensity

  def _remember_command(self, curvature: float) -> None:
    source = self._clearance_observation
    base = source.base_curvature if source is not None else curvature
    sample = (self._position_clock, curvature, base)
    if self._command_history and self._command_history[-1][0] == self._position_clock:
      self._command_history[-1] = sample
    else:
      self._command_history.append(sample)

  def _parsed_edges_for(self, model: Any, geometry: Any = None):
    """Cache parsed/gradient road edges per 20 Hz model geometry for comma four 100 Hz efficiency."""
    cached = self._edge_cache
    if cached is not None and cached[0] is model and (geometry is not None and cached[1] == geometry):
      return cached[2]
    parsed = parse_road_edges(model)
    if geometry is not None:
      self._edge_cache = (model, geometry, parsed)
    else:
      self._edge_cache = None
    return parsed

  def _result(self, base: float, reason: str) -> LaneCenteringResult:
    self._last_clearance_verified = None
    if self._correction != 0.:
      source = self._clearance_observation
      if self._body is not None and self._correction != 0.:
        measured = _finite_number(source.measured_curvature) if source is not None else None
        delay = _finite_number(source.lateral_delay_s) if source is not None else None
        if source is None or measured is None or delay is None:
          guarded = 0.
        else:
          geom = self._geometry_cache[1][1] if (self._geometry_cache is not None and self._geometry_cache[0] is source.model) else None
          edges = self._parsed_edges_for(source.model, geom)
          guarded = 0. if edges is None else limit_correction(
            source.model, base, self._correction, measured, source.speed_mps, delay, self._body, _edges=edges,
          )
        if guarded != self._correction:
          if source is not None and measured is not None and delay is not None and math.isfinite(source.speed_mps):
            g_cap = abs(guarded) * source.speed_mps * source.speed_mps
            # Strictly enforce `self._correction = guarded` immediately while decaying learned trim
            # smoothly toward g_cap so brief driveway/intersection curb transients don't wipe crown trim.
            if abs(self._position_trim) > g_cap:
              dt_g = source.elapsed_seconds if (math.isfinite(source.elapsed_seconds) and 0.0 < source.elapsed_seconds <= 0.25) else 0.05
              relaxed = max(g_cap, abs(self._position_trim) * math.exp(-dt_g / 0.65))
              self._position_trim = math.copysign(relaxed, self._position_trim)
          else:
            self._position_trim = 0.0
          self._correction = guarded
          reason = 'clearance_limited'
        if source is not None and measured is not None and delay is not None:
          self._last_clearance_verified = (source.model, base, self._correction, measured, source.speed_mps, delay)
    correction = self._correction
    self._remember_command(base + correction)
    return LaneCenteringResult(base + correction, correction, (correction > 0) - (correction < 0), reason)

  def _fade(self, base: float, dt: float, reason: str, *, intersection_dropout: bool = False) -> LaneCenteringResult:
    opposing_rescue = (
      reason == "unqualified_model"
      and base * self._correction < 0.0
      and abs(base) >= 0.00020
    )
    if reason == "unqualified_model":
      self._dropout_elapsed_s += dt
    else:
      self._dropout_elapsed_s = 0.0
    if reason == "unqualified_model" and not opposing_rescue and self._position_trim != 0.0:
      gap_prev = self._position_clock - self._saved_dropout_at
      if gap_prev > DROPOUT_TRIM_HOLD_MAX_S or abs(self._position_trim) >= abs(self._saved_dropout_trim) * 0.65:
        self._saved_dropout_trim = self._position_trim
        self._saved_dropout_at = self._position_clock
    elif reason != "unqualified_model" or opposing_rescue:
      self._saved_dropout_trim = 0.0
      self._saved_dropout_at = -1e9
    self._position_trim = 0.0
    self._position_age = 0.0
    self._command_history.clear()
    self._pingpong_side = 0
    self._pingpong_reversals.clear()
    self._pingpong_curve_s = 0.0
    self._pingpong_last_track_side = None
    self._pingpong_intensity = 0.0
    self._curve_pp_dc = None
    self._curve_pp_side = 0
    self._curve_pp_reversals.clear()
    self._curve_pp_off_s = 0.0
    self._curve_pp_intensity = 0.0
    self._clear_disturbance()
    obs_speed = _finite_number(self._clearance_observation.speed_mps) if self._clearance_observation is not None else None
    is_surface_dropout = intersection_dropout and (obs_speed is None or obs_speed < 22.0)
    if opposing_rescue:
      fade_tau = 0.08
    elif reason == "unqualified_model" and is_surface_dropout and self._saved_dropout_trim != 0.0:
      fade_tau = DROPOUT_RELEASE_TAU
    else:
      fade_tau = RELEASE_TAU
    self._correction *= math.exp(-dt / fade_tau)
    if abs(self._correction) < 1e-12:
      self._correction = 0.0
    return self._result(base, reason)

  def _tracking_correction(self, base: float, correction: float, measured: float, speed: float, delay: float, *, damp_recovery: bool = False) -> float:
    if self._tracker.path is None:
      return correction
    x, y = self._tracker.path
    source = self._clearance_observation
    offset = source.settings.offset_m if source is not None else 0.
    if self._tracker.side is None and self._tracker.width is not None:
      bound = min(MAX_OFFSET, max(0., self._tracker.width * .5 - MIN_CENTER_TO_LINE))
      offset = clip_scalar(offset, -bound, bound)
    spacing = self._tracker.width * .5 if self._tracker.side is None and self._tracker.width is not None else self._tracker.spacing
    budget = max(0., spacing - MIN_CENTER_TO_LINE - abs(offset)) if damp_recovery and spacing is not None else 0.
    k_dist = (self._disturbance_accel / (speed * speed)
              if (abs(self._disturbance_accel) > DISTURBANCE_DEADBAND_ACCEL and speed >= DISTURBANCE_MIN_SPEED)
              else 0.0)
    return limit_tracking((x, y + offset), base + k_dist, correction, measured + k_dist, speed, delay, recovery_budget=budget)

  def guard_applied(self, model, base: float, candidate: float, measured: float, speed: float, delay) -> float:
    if self._body_required and (self._body is None or not self._body.valid):
      self.reset()
      return base
    if base == candidate or self._body is None and self._tracker.path is None:
      self._remember_command(candidate)
      return candidate
    checked_delay = _finite_number(delay)
    delta = candidate - base
    tracked = 0. if checked_delay is None else self._tracking_correction(base, delta, measured, speed, checked_delay)
    allowed = tracked
    if checked_delay is not None and self._body is not None:
      key = (model, base, tracked, measured, speed, checked_delay)
      if self._last_clearance_verified != key:
        geom = self._geometry_cache[1][1] if (self._geometry_cache is not None and self._geometry_cache[0] is model) else None
        edges = self._parsed_edges_for(model, geom)
        allowed = 0. if edges is None else limit_correction(
          model, base, tracked, measured, speed, checked_delay, self._body, _edges=edges,
        )
    if allowed != delta:
      if checked_delay is None or not 0. <= checked_delay <= 1. or allowed != tracked:
        self._correction *= abs(allowed / delta)
      else:
        retained = max(0., abs(self._correction) - abs(delta - allowed))
        self._correction = math.copysign(retained, self._correction)
      # Preserve learned road-crown / model-bias trim across brief curve-entry steering lag
      # (|base - measured|*v^2 > 0.25 m/s^2) while still applying the strict guarded output `allowed`.
      transient_turn_in = (
        abs(base - measured) * speed * speed > 0.25
        and self._position_trim != 0.0
        and delta * self._position_trim > 0.0
      )
      if not transient_turn_in and not (self._preserve_trim_on_guard and allowed == tracked):
        self._position_trim = clip_scalar(self._position_trim, -abs(allowed) * speed * speed, abs(allowed) * speed * speed)
    final = base + allowed
    self._remember_command(final)
    return final

  def update(self, observation: LaneCenteringInput) -> LaneCenteringResult:
    if not isinstance(observation, LaneCenteringInput):
      self.reset()
      return LaneCenteringResult(None, 0.0, 0, "invalid_input")
    self._clearance_observation = observation
    self._preserve_trim_on_guard = False
    base = _finite_number(observation.base_curvature)
    speed = _finite_number(observation.speed_mps)
    dt = _finite_number(observation.elapsed_seconds)
    settings = observation.settings
    offset = _finite_number(settings.offset_m) if isinstance(settings, LaneCenteringSettings) else None
    authority = _finite_number(settings.e2e_authority) if isinstance(settings, LaneCenteringSettings) else None
    strength = _finite_number(settings.strength) if isinstance(settings, LaneCenteringSettings) else None
    if (base is None or speed is None or dt is None or dt <= 0 or
        offset is None or authority is None or strength is None or not 0.5 <= strength <= STRENGTH_MAX or type(observation.model_sample_id) is not int or
        observation.model_sample_id < 0 or not isinstance(observation.mode, ControlMode) or
        type(observation.model_valid) is not bool or type(observation.lateral_active) is not bool or
        type(observation.turn_signal_active) is not bool or type(observation.driver_override) is not bool or
        type(observation.time_discontinuity) is not bool or
        type(settings.enabled) is not bool or type(settings.pause_on_signal) is not bool):
      self.reset()
      return LaneCenteringResult(base, 0.0, 0, "invalid_input")
    if observation.time_discontinuity:
      self.reset()
      return self._result(base, "time_discontinuity")
    if not observation.mode.lateral_authority or not settings.enabled or not observation.lateral_active or \
       not observation.model_valid or speed < MIN_SPEED:
      self.reset()
      return self._result(base, "inactive")
    if observation.driver_override:
      self.reset()
      return self._result(base, "driver_override")
    if self._body_required and (self._body is None or not self._body.valid):
      self.reset()
      return self._result(base, "unqualified_body")
    try:
      if observation.model.meta.laneChangeState != log.LaneChangeState.off:
        self.reset()
        return self._result(base, "lane_change")
    except (AttributeError, TypeError, ValueError):
      self.reset()
      return self._result(base, "invalid_model")
    if settings.pause_on_signal and observation.turn_signal_active:
      self._tracker.reset()
      self._clear_edge_memory()
      return self._fade(base, dt, "signal_release")
    self._position_clock += dt
    self._edge_travel += speed * dt
    # Filtering runs per control tick, including repeated model samples.
    geometry = _reader_geometry_key(observation.model)
    cache_key = (observation.model_sample_id, geometry)
    cached = self._geometry_cache
    paths = None
    edge_paths = None
    if geometry is not None:
      if cached is not None and cached[0] is observation.model and cached[1] == cache_key:
        paths = cached[2]
        edge_paths = cached[3]
      else:
        paths = (_path_xy(*geometry[2]), _path_xy(*geometry[3]),
                 _path_xy(geometry[4], geometry[5]), _path_xy(geometry[4], geometry[6]))
        edge_paths = tuple(_path_xy(ex, ey) for ex, ey in geometry[8])
        self._geometry_cache = (observation.model, cache_key, paths, edge_paths)
    else:
      self._geometry_cache = None
    tracked = self._tracker.target(observation.model, observation.model_sample_id, speed, dt, offset, revision=geometry)
    gore_target = tracked.y if tracked.gore_anchor else None
    single_target = None if tracked.gore_anchor else tracked.y
    raw = None if tracked.blocked else raw_correction(observation.model, speed, offset, authority,
                                                     _paths=paths, _single_target=single_target, _gore_target=gore_target)
    if raw is None or not math.isfinite(raw):
      both_missing = self._both_lines_missing(observation.model)
      if both_missing and not observation.turn_signal_active:
        self._observe_road_edge_memory(observation.model, base, speed, dt, has_lines=False, _paths=paths, _edge_paths=edge_paths)
        edge_target = self._road_edge_side_hold_target(observation.model, base, speed, authority, dt, _paths=paths, _edge_paths=edge_paths)
        if edge_target is not None:
          if self._position_trim != 0.0:
            self._saved_dropout_trim = self._position_trim
            self._saved_dropout_at = self._position_clock
            # Seed oncoming-drift edge-hold trim smoothly from learned dual-line model bias
            # when markings vanish (only toward the memorized roadside edge, never toward oncoming).
            if self._edge_hold_trim == 0.0 and self._edge_side is not None:
              toward_edge_sign = 1.0 if self._edge_side == 1 else -1.0
              if self._position_trim * toward_edge_sign > 0.0:
                self._edge_hold_trim = clip_scalar(
                  self._position_trim * 0.75, -EDGE_HOLD_TRIM_MAX_ACCEL, EDGE_HOLD_TRIM_MAX_ACCEL,
                )
          self._position_trim = 0.0
          self._position_age = 0.0
          self._dropout_elapsed_s += dt
          self._pingpong_side = 0
          self._pingpong_reversals.clear()
          self._pingpong_single_s = 0.0
          self._pingpong_intensity = 0.0
          self._curve_pp_dc = None
          self._curve_pp_side = 0
          self._curve_pp_reversals.clear()
          self._curve_pp_off_s = 0.0
          self._curve_pp_intensity = 0.0
          curb_allowed = _limit_curb_push(observation.model, base, edge_target, speed, None, _paths=paths, _edge_paths=edge_paths)
          curb_limited = curb_allowed != edge_target and edge_target != 0.0
          edge_target = curb_allowed
          step = (edge_target - self._correction) * (1.0 - math.exp(-dt / ACQUIRE_TAU))
          max_step = MAX_CORRECTION_JERK * dt / speed / speed
          self._correction += clip_scalar(step, -max_step, max_step)
          self._correction = clip_scalar(self._correction, -EDGE_HOLD_MAX_CORRECTION, EDGE_HOLD_MAX_CORRECTION)
          return self._result(base, "clearance_limited" if curb_limited else "qualified")
      return self._fade(base, dt, "unqualified_model", intersection_dropout=(both_missing and not observation.turn_signal_active))
    if self._dropout_elapsed_s >= REACQUIRE_DROPOUT_MIN_S:
      self._reacquire_elapsed_s = 0.0
    self._dropout_elapsed_s = 0.0
    self._reacquire_elapsed_s = min(REACQUIRE_SETTLE_S, self._reacquire_elapsed_s + dt)
    self._edge_hold_trim = 0.0
    self._observe_road_edge_memory(observation.model, base, speed, dt, has_lines=True, _paths=paths, _edge_paths=edge_paths)
    eff_raw = raw
    restore_frac = 0.0
    narrow_low_speed_frac = 0.0
    suburban_encroach_frac = 0.0
    sl_low_speed_escape = False
    sl_return_away_from_curb = False
    sl_vis_escape = False
    lane_w_near_now: float | None = None
    vis_dist_now: float | None = None
    # Painted-line encroachment barrier (highway + narrow-lane suburban, Route 2d + Issue #14 + AviatorTrack):
    # Strictly when BOTH painted lines are validated, raw != 0 (preserving e2e=1.0 full breakaway),
    # and the car genuinely encroaches toward a crisp painted line with safe opposite-side room:
    # - Highway (> 47 mph): width-aware opposite clearance restores full lane authority & compensates 1/v^2
    #   on both standard 3.6 m interstate lanes and narrower 2.65-3.0 m work-zone lanes.
    # - Suburban & narrow lanes (< 37 mph, including 2.55-3.0 m city streets): restores full lane authority
    #   and scales low-speed lateral-accel ceiling smoothly up to 0.30 m/s^2 (<= 0.0024 rad/m) so full-size
    #   vehicles can overcome double-yellow shyness without crossing the opposite white line.
    if self._tracker.side is None and raw != 0.0 and speed >= ENCROACH_SUB_MIN_SPEED:
      hwy_enc = clip_scalar((speed - ENCROACH_HWY_SPEED_LO) / (ENCROACH_HWY_SPEED_HI - ENCROACH_HWY_SPEED_LO), 0.0, 1.0)
      try:
        push_left = raw < 0.0
        enc_idx = 2 if push_left else 1
        opp_idx = 1 if push_left else 2
        enc_sign = 1.0 if push_left else -1.0
        probs = observation.model.laneLineProbs
        stds = observation.model.laneLineStds
        if (float(probs[enc_idx]) >= ENCROACH_MIN_PROB and float(stds[enc_idx]) <= ENCROACH_MAX_STD and
            float(probs[opp_idx]) >= MIN_LANE_PROB and float(stds[opp_idx]) <= MAX_LANE_STD):
          enc_path = (paths[1] if push_left else paths[0]) if paths is not None else _path(observation.model.laneLines[enc_idx])
          opp_path = (paths[0] if push_left else paths[1]) if paths is not None else _path(observation.model.laneLines[opp_idx])
          if enc_path is not None and opp_path is not None:
            enc_near = _at(enc_path, max(0.0, float(enc_path[0][0])))
            opp_near = _at(opp_path, max(0.0, float(opp_path[0][0])))
            if enc_near is not None and opp_near is not None:
              enc_dist = enc_sign * enc_near
              opp_dist = (-enc_sign) * opp_near
              lane_w_near = enc_dist + opp_dist
              lane_w_near_now = lane_w_near
              hwy_opp_min = min(ENCROACH_OPP_CLEARANCE_M, max(ENCROACH_SUB_OPP_CLEARANCE_M, 0.5 * lane_w_near + 0.08))
              narrow_w_blend = clip_scalar((3.05 - lane_w_near) / 0.35, 0.0, 1.0)
              off_start = 0.16 - 0.04 * narrow_w_blend
              off_full = 0.36 - 0.10 * narrow_w_blend
              hwy_start = min(ENCROACH_START_CLEARANCE_M, 0.5 * lane_w_near - off_start)
              hwy_full = min(ENCROACH_FULL_CLEARANCE_M, max(0.98, 0.5 * lane_w_near - off_full))
              # Wide curved freeway ramps (> 3.65 m lane width, |base| >= 1.8 /km; Drive 41 Bookmark #3):
              # scale encroachment clearance with lane half-width so the car starts fighting inside-curve
              # cutting around -42 cm off-center instead of waiting until -73 cm (1.35 m from edge).
              if lane_w_near > 3.65 and abs(base) >= 0.0018:
                wide_curve = (clip_scalar((lane_w_near - 3.65) / 0.35, 0.0, 1.0) *
                              clip_scalar((abs(base) - 0.0018) / 0.0012, 0.0, 1.0))
                wide_start = max(hwy_start, 0.5 * lane_w_near - 0.42)
                wide_full = max(hwy_full, 0.5 * lane_w_near - 0.65)
                hwy_start += (wide_start - hwy_start) * wide_curve
                hwy_full += (wide_full - hwy_full) * wide_curve
              hwy_frac = 0.0
              if (hwy_enc > 0.0 and 0.0 < enc_dist < hwy_start and
                  opp_dist >= hwy_opp_min and opp_dist > enc_dist + ENCROACH_SUB_ASYMMETRY_M):
                hwy_frac = clip_scalar(
                  (hwy_start - enc_dist) / max(hwy_start - hwy_full, 0.08),
                  0.0, 1.0,
                ) * hwy_enc
              sub_frac = 0.0
              narrow_city = (lane_w_near < NARROW_LOW_SPEED_MAX_LANE_W_M and speed < NARROW_LOW_SPEED_MAX_SPEED_MPS)
              sub_start = max(ENCROACH_SUB_START_CLEARANCE_M, 0.5 * lane_w_near - 0.03) if narrow_city else ENCROACH_SUB_START_CLEARANCE_M
              sub_full = max(ENCROACH_SUB_FULL_CLEARANCE_M, 0.5 * lane_w_near - 0.16) if narrow_city else ENCROACH_SUB_FULL_CLEARANCE_M
              if (0.0 < enc_dist < sub_start and
                  opp_dist >= ENCROACH_SUB_OPP_CLEARANCE_M and
                  opp_dist > enc_dist + ENCROACH_SUB_ASYMMETRY_M):
                sub_frac = clip_scalar(
                  (sub_start - enc_dist) / max(sub_start - sub_full, 0.05),
                  0.0, 1.0,
                )
                if narrow_city:
                  w_blend = clip_scalar((NARROW_LOW_SPEED_MAX_LANE_W_M - lane_w_near) / 0.20, 0.0, 1.0)
                  v_blend = clip_scalar((NARROW_LOW_SPEED_MAX_SPEED_MPS - speed) / 2.5, 0.0, 1.0)
                  narrow_low_speed_frac = sub_frac * w_blend * v_blend
              if (not narrow_city and speed < SUBURBAN_ENCROACH_MAX_SPEED_MPS and
                  lane_w_near < SUBURBAN_ENCROACH_MAX_LANE_W_M and abs(base) >= SUBURBAN_ENCROACH_MIN_CURV and
                  0.0 < enc_dist < 0.5 * lane_w_near - 0.06 and opp_dist >= 1.50):
                off_center = 0.5 * lane_w_near - enc_dist
                trim_hold = clip_scalar((abs(self._position_trim) - 0.20) / 0.12, 0.0, 1.0) if (self._position_trim * raw > 0.0) else 0.0
                off_frac = max(clip_scalar((off_center - 0.09) / 0.15, 0.0, 1.0), trim_hold)
                if off_frac > 0.0:
                  v_sub_blend = clip_scalar((SUBURBAN_ENCROACH_MAX_SPEED_MPS - speed) / 2.5, 0.0, 1.0)
                  k_sub_blend = clip_scalar((abs(base) - SUBURBAN_ENCROACH_MIN_CURV) / 0.0012, 0.0, 1.0)
                  w_sub_blend = clip_scalar((SUBURBAN_ENCROACH_MAX_LANE_W_M - lane_w_near) / 0.15, 0.0, 1.0)
                  suburban_encroach_frac = off_frac * v_sub_blend * k_sub_blend * w_sub_blend
              restore_frac = max(hwy_frac, sub_frac, suburban_encroach_frac)
              if restore_frac > 0.0:
                unatt = raw_correction(observation.model, speed, offset, 0.0, _paths=paths, _single_target=single_target, _gore_target=gore_target)
                if unatt is not None and unatt * raw > 0.0 and abs(unatt) > abs(raw):
                  eff_raw = raw + (unatt - raw) * restore_frac
                hwy_boost_gain = ENCROACH_GAIN_BOOST + 0.55 * narrow_w_blend
                sub_boost_gain = ENCROACH_SUB_GAIN_BOOST + 0.40 * narrow_w_blend
                boost = max(hwy_boost_gain * hwy_frac, sub_boost_gain * sub_frac)
                eff_raw *= 1.0 + boost
      except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
        pass
    elif self._tracker.side is not None and raw != 0.0:
      # Single-line asymmetric ceiling:
      # 1) Pulling TOWARD the visible painted line (i.e. AWAY from the unlined curb) when the vehicle has
      #    drifted past lane center toward the unlined side has zero curb-push risk -> open ceiling up to
      #    SINGLE_LINE_RETURN_MAX_CORR (still <= MAX_CORRECTION and strictly checked by limit_tracking &
      #    limit_correction) so road crown/wobble never flat-lines recovery at 0.00055.
      # 2) Low-speed visible-line protection (< 33.5 mph) pulling AWAY from a crowded visible line (< 1.15 m)
      #    with verified open clearance (>= 1.75 m) on the unlined side opens up to 0.11 m/s^2 (<= 0.00105).
      # 3) All other pushes toward the unlined side stay strictly capped at MAX_SINGLE_LINE_CORRECTION (0.00055).
      try:
        vis_side = self._tracker.side
        push_away = (vis_side == 0 and raw > 0.0) or (vis_side == 1 and raw < 0.0)
        push_toward_visible = (vis_side == 0 and raw < 0.0) or (vis_side == 1 and raw > 0.0)
        vis_idx = 1 if vis_side == 0 else 2
        vis_sign = -1.0 if vis_side == 0 else 1.0
        vis_path = (paths[0] if vis_side == 0 else paths[1]) if paths is not None else _path(observation.model.laneLines[vis_idx])
        vis_near = _at(vis_path, max(0.0, float(vis_path[0][0]))) if vis_path is not None else None
        vis_dist = (vis_sign * vis_near) if vis_near is not None else None
        vis_dist_now = vis_dist
        if push_toward_visible and vis_dist is not None:
          sp_ref = (self._tracker.effective_spacing if self._tracker.effective_spacing is not None
                    else (self._tracker.spacing if self._tracker.spacing is not None else 1.75))
          if vis_dist > max(1.36, sp_ref - 0.08):
            sl_return_away_from_curb = True
        elif push_away and vis_dist is not None:
          edge_idx = 1 if vis_side == 0 else 0
          edge_sign = 1.0 if vis_side == 0 else -1.0
          edge_near_dist: float | None = None
          edge_std_val: float | None = None
          if len(observation.model.roadEdges) > edge_idx and len(observation.model.roadEdgeStds) > edge_idx:
            estd = _finite_number(observation.model.roadEdgeStds[edge_idx])
            epath = (edge_paths[edge_idx] if (edge_paths is not None and len(edge_paths) > edge_idx)
                     else _path(observation.model.roadEdges[edge_idx]))
            enear = _at(epath, 0.0) if epath is not None else None
            if estd is not None and enear is not None and estd <= CURB_EDGE_MAX_STD:
              edge_near_dist = edge_sign * enear
              edge_std_val = estd
          if MIN_SPEED <= speed < SINGLE_LINE_LOW_SPEED_MAX_SPEED_MPS and vis_dist < SINGLE_LINE_LOW_SPEED_ENCROACH_M:
            edge_clear = (
              True if (edge_near_dist is None or edge_std_val is None)
              else (edge_near_dist - edge_std_val) >= SINGLE_LINE_LOW_SPEED_CURB_CLEAR_M
            )
            if edge_clear:
              sl_low_speed_escape = True
          # Wide-open road / intersection flicker (no roadside curb: edge >= 3.80 m away) with recently
          # established lane width: keep recovery authority open away from the visible line so brief
          # dashed/faded right-line flickers (Issue #5/#6) don't chop recovery in half.
          elif (self._tracker.width is not None and edge_near_dist is not None and edge_std_val is not None
                and (edge_near_dist - edge_std_val) >= 3.80 and vis_dist < 0.5 * self._tracker.width - 0.08):
            sl_return_away_from_curb = True
          elif (vis_dist < 1.15 and edge_near_dist is not None and edge_std_val is not None
                and (edge_near_dist - edge_std_val) >= 1.95):
            sl_vis_escape = True
      except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
        pass
    if self._tracker.side is not None:
      if sl_return_away_from_curb:
        corr_ceiling = SINGLE_LINE_RETURN_MAX_CORR
      elif sl_vis_escape:
        corr_ceiling = SINGLE_LINE_RETURN_MAX_CORR
      elif sl_low_speed_escape:
        corr_ceiling = max(
          MAX_SINGLE_LINE_CORRECTION,
          min(SINGLE_LINE_LOW_SPEED_MAX_CORR, SINGLE_LINE_LOW_SPEED_MAX_LAT_ACCEL / max(speed * speed, 25.0)),
        )
      else:
        corr_ceiling = MAX_SINGLE_LINE_CORRECTION
    elif narrow_low_speed_frac > 0.0 or suburban_encroach_frac > 0.0:
      low_v_cap = min(NARROW_LOW_SPEED_MAX_CORRECTION, NARROW_LOW_SPEED_MAX_LAT_ACCEL / max(speed * speed, 25.0))
      sub_v_cap = min(SUBURBAN_ENCROACH_MAX_CORRECTION, SUBURBAN_ENCROACH_MAX_LAT_ACCEL / max(speed * speed, 25.0))
      corr_ceiling = max(
        MAX_CORRECTION + narrow_low_speed_frac * max(0.0, low_v_cap - MAX_CORRECTION),
        MAX_CORRECTION + suburban_encroach_frac * max(0.0, sub_v_cap - MAX_CORRECTION),
      )
    else:
      corr_ceiling = MAX_CORRECTION
    # Post-intersection dropout re-acquisition settle window (Issue #38): when painted lines reappear
    # after a real (>= 0.35 s) dropout, gently ramp centering authority over 1.6 s instead of slapping
    # full gain + restored trim on frame 1 into EPS phase lag; releases immediately on encroachment.
    reacquire_calm = clip_scalar(1.0 - self._reacquire_elapsed_s / REACQUIRE_SETTLE_S, 0.0, 1.0) * (1.0 - restore_frac)
    target = clip_scalar(eff_raw * 0.30, -corr_ceiling, corr_ceiling)
    if strength != 1.0:
      target = clip_scalar(target * strength, -corr_ceiling, corr_ceiling)
    else:
      target = clip_scalar(target, -corr_ceiling, corr_ceiling)
    if reacquire_calm > 0.0:
      target *= 1.0 - 0.55 * reacquire_calm
    measured = _finite_number(observation.measured_curvature)
    delay = _finite_number(observation.lateral_delay_s)
    closing_release = False
    noisy_hwy_calm = 0.0
    position_error_now: float | None = None
    remaining_frac_now = 1.0
    road_curv_now: float | None = None
    if measured is not None and delay is not None:
      spacing = (self._tracker.width * .5 if self._tracker.side is None and self._tracker.width is not None
                 else self._tracker.spacing)
      if spacing is not None and self._tracker.path is not None:
        near_x = min(.5, max(0., self._tracker.path[0][0]))
        near = _at(self._tracker.path, near_x)
        if near is not None:
          bound = min(MAX_OFFSET, max(0., spacing - MIN_CENTER_TO_LINE))
          position_error = near + clip_scalar(offset, -bound, bound)
          position_error_now = position_error
          heading_slope, road_curv = _path_heading_and_curv(self._tracker.path, near_x, speed)
          road_curv_now = road_curv
          self._update_disturbance_accel(observation.model_sample_id, near, heading_slope, road_curv, measured, speed, dt)
          closing_accel_net = 0.0
          ca_speed_blend = clip_scalar((speed - 13.5) / 3.5, 0.0, 1.0)
          if road_curv is not None and ca_speed_blend > 0.0 and position_error != 0.0:
            err_sign = 1.0 if position_error > 0.0 else -1.0
            closing_accel_net = ca_speed_blend * max(0.0, err_sign * ((measured - road_curv) * speed * speed + self._disturbance_accel))
          vel_remaining_frac = _closing_velocity_scale(position_error, heading_slope, speed, delay)
          remaining_frac = _closing_velocity_scale(
            position_error, heading_slope, speed, delay, closing_accel=closing_accel_net,
          )
          remaining_frac_now = vel_remaining_frac
          indices = (1, 2) if self._tracker.side is None else (self._tracker.side + 1,)
          line_std = max(float(observation.model.laneLineStds[i]) for i in indices)
          min_line_prob = min(float(observation.model.laneLineProbs[i]) for i in indices)
          if speed >= NOISY_HWY_MIN_SPEED and restore_frac < 1.0:
            weather_noise = max(
              clip_scalar((line_std - NOISY_HWY_STD_LO) / (NOISY_HWY_STD_HI - NOISY_HWY_STD_LO), 0.0, 1.0),
              clip_scalar((NOISY_HWY_PROB_HI - min_line_prob) / (NOISY_HWY_PROB_HI - NOISY_HWY_PROB_LO), 0.0, 1.0),
            )
            if weather_noise > 0.0:
              noisy_hwy_calm = (
                weather_noise
                * clip_scalar((speed - NOISY_HWY_MIN_SPEED) / 6.0, 0.0, 1.0)
                * clip_scalar((0.22 - abs(position_error)) / 0.10, 0.0, 1.0)
                * (1.0 - restore_frac)
              )
          # For crisp high-confidence painted lines (std <= 0.075 m), acquire trim right outside the
          # 8 cm quiet zone instead of waiting until 14 cm; keep the conservative 2*std threshold
          # once line_std >= 0.09 m so noisier detections never wind up trim prematurely.
          std_mult = 1.15 + 0.85 * clip_scalar((line_std - 0.075) / 0.015, 0.0, 1.0)
          acquire_error = max(CENTER_ERROR_DEADBAND, min(POSITION_ACQUIRE_ERROR, std_mult * line_std))
          # Restore learned model-bias / crown trim seamlessly after brief (< 4 s) intersection line dropouts
          # if the car is still displaced on the same side when painted lines reappear.
          if self._saved_dropout_trim != 0.0:
            gap_s = self._position_clock - self._saved_dropout_at
            if (self._position_trim == 0.0 and 0.0 <= gap_s <= DROPOUT_TRIM_HOLD_MAX_S and
                abs(position_error) > CENTER_ERROR_DEADBAND and position_error * self._saved_dropout_trim > 0.0):
              limit = corr_ceiling * speed * speed
              restored = self._saved_dropout_trim * math.exp(-gap_s / DROPOUT_TRIM_DECAY_TAU_S)
              self._position_trim = clip_scalar(restored, -limit, limit)
              self._position_age = POSITION_ACQUIRE_SECONDS
            self._saved_dropout_trim = 0.0
            self._saved_dropout_at = -1e9
          self._position_age = self._position_age + dt if abs(position_error) > acquire_error or self._position_trim != 0. else 0.
          error = math.copysign(max(0., abs(position_error) - CENTER_ERROR_DEADBAND), position_error)
          unattenuated = raw_correction(observation.model, speed, offset, 0., _paths=paths, _single_target=single_target, _gore_target=gore_target)
          weight = 1. if unattenuated == 0. else abs(raw / unattenuated) if unattenuated is not None else 0.
          if weight == 0. or raw * error < 0.:
            self._position_trim = 0.
            self._position_age = 0.
          elif raw * self._position_trim < 0.:
            # Instant wipe on a real opposing curve/displacement; preserve steady crosswind/crown trim
            # against tiny deadband-zone gust blips (|position_error| <= deadband & |raw|*v^2 < 0.12 m/s^2).
            if abs(position_error) > CENTER_ERROR_DEADBAND or abs(raw) * speed * speed >= 0.12:
              self._position_trim = 0.
              self._position_age = 0.
            else:
              self._position_trim *= math.exp(-dt / 3.0)
          delayed = next(((command, nominal) for stamp, command, nominal in reversed(self._command_history)
                          if stamp <= self._position_clock - delay), None)
          tracking_error = ((clip_scalar(measured, min(delayed), max(delayed)) - measured) * speed * speed
                            if delayed is not None else None)
          # Track genuine multi-reversal straightaway ping-pong in BOTH dual-line and single-line modes
          # (Route 2a Seg 5/6/7/8: 94-99% single-line suburban straightaways previously left hunt == 0.0).
          # Clear only the pending reversal side on opposite single-line flips (0 <-> 1) so reference shifts
          # never count as a synthetic reversal, while preserving reversals across both <-> single flickers.
          if (self._tracker.side is not None and self._pingpong_last_track_side is not None and
              self._tracker.side != self._pingpong_last_track_side):
            self._pingpong_side = 0
          self._pingpong_last_track_side = self._tracker.side
          self._pingpong_single_s = 0.0 if self._tracker.side is None else (self._pingpong_single_s + dt)
          hunt = self._update_pingpong_intensity(position_error, speed, base, dt)
          curve_hunt = self._update_curve_weave_intensity(position_error, speed, base, dt)
          track_err_limit = (POSITION_TRACKING_ERROR +
                             (POSITION_TRACKING_ERROR_HWY - POSITION_TRACKING_ERROR) *
                             clip_scalar((speed - 22.0) / 8.0, 0.0, 1.0))
          dc_crown_stuck = (abs(self._pingpong_dc) > CENTER_ERROR_DEADBAND and error * self._pingpong_dc > 0.0)
          unverified_curb_push = False
          if (self._tracker.side is not None
              and not self._tracker.verified_spacing
              and (vis_dist_now is None or vis_dist_now >= 1.08)
              and ((self._tracker.side == 0 and error > 0.0) or (self._tracker.side == 1 and error < 0.0))):
            u_edge_idx = 1 if self._tracker.side == 0 else 0
            u_edge_sign = 1.0 if self._tracker.side == 0 else -1.0
            try:
              if (len(observation.model.roadEdges) > u_edge_idx and len(observation.model.roadEdgeStds) > u_edge_idx):
                u_estd = _finite_number(observation.model.roadEdgeStds[u_edge_idx])
                u_epath = (edge_paths[u_edge_idx] if (edge_paths is not None and len(edge_paths) > u_edge_idx)
                           else _path(observation.model.roadEdges[u_edge_idx]))
                u_enear = _at(u_epath, 0.0) if u_epath is not None else None
                if (u_estd is not None and u_enear is not None and u_estd <= CURB_EDGE_MAX_STD
                    and u_edge_sign * u_enear < CURB_SINGLE_LINE_CURVE_EDGE_M):
                  if vis_dist_now is None or vis_dist_now >= 1.20 or (u_edge_sign * u_enear - u_estd) < 1.95:
                    unverified_curb_push = True
            except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
              pass
          dist_aligned = (
            self._tracker.side is None
            and road_curv is not None and abs(road_curv) <= 0.0025
            and abs(self._disturbance_accel) > 0.06
            and position_error * self._disturbance_accel < 0.0
          )
          dist_trim_boost = clip_scalar((abs(self._disturbance_accel) - 0.06) / 0.20, 0.0, 1.0) if dist_aligned else 0.0
          acquire_ready = (
            self._position_age >= POSITION_ACQUIRE_SECONDS
            or (dist_trim_boost >= 0.25 and abs(position_error) > 0.14)
          )
          if (not unverified_curb_push and (hunt <= 0.2 or dc_crown_stuck) and remaining_frac >= CLOSING_TRIM_PAUSE_FRAC and
              acquire_ready and tracking_error is not None and
              (error * tracking_error <= 0. or abs(tracking_error) <= track_err_limit)):
            limit = corr_ceiling * speed * speed
            eff_pos_jerk = POSITION_MAX_JERK + 0.35 * dist_trim_boost
            eff_pos_gain = POSITION_GAIN * (1.0 + 0.75 * dist_trim_boost)
            rate = clip_scalar(error * eff_pos_gain * weight * strength / STRENGTH_BASELINE, -eff_pos_jerk, eff_pos_jerk)
            self._position_trim = clip_scalar(self._position_trim + rate * dt, -limit, limit)
          if self._highway_center_damping > 0.0 and restore_frac < 1.0:
            highway = clip_scalar((speed - self._center_damping_min_speed) / 3.0, 0.0, 1.0)
            centered = clip_scalar((0.21 - abs(position_error)) / 0.07, 0.0, 1.0)
            straight = clip_scalar((0.0009 - abs(base)) / 0.0004, 0.0, 1.0)
            target *= 1.0 - self._highway_center_damping * highway * centered * straight * (1.0 - restore_frac)
          if noisy_hwy_calm > 0.0:
            target *= 1.0 - 0.35 * noisy_hwy_calm
          if restore_frac < 1.0:
            damped_t = _damp_centering_reinforcement(target, base, speed, position_error)
            target = damped_t + (target - damped_t) * restore_frac
          target = _damp_highway_curve_resistance(target, base, speed, position_error)
          if remaining_frac < 1.0 and target * position_error > 0.0:
            target *= remaining_frac
          # Opposing-model overshoot catch (Drive 3a + Issue #38): when the car is ALREADY
          # strongly accelerating back toward center (closing_accel_net > 0.18 m/s^2, net of crosswind/crown)
          # AND the driving model has already reversed sign to catch the impending overshoot, smoothly yield
          # so Lane Centering never fights the model's recovery and triggers a violent snap-back.
          model_catching_return = (
            speed >= 15.5
            and target * base < 0.0
            and abs(base) >= 0.00018
            and closing_accel_net > 0.18
          )
          if model_catching_return:
            catch_speed_blend = clip_scalar((speed - 15.5) / 3.5, 0.0, 1.0)
            raw_catch = clip_scalar((0.36 - closing_accel_net) / 0.18, 0.0, 1.0)
            catch_scale = 1.0 - catch_speed_blend * (1.0 - raw_catch)
            target *= catch_scale
          if hunt > 0.0:
            # Release ping-pong attenuation smoothly once gusts/weave displace the car > 12..20 cm off center
            # so centered micro-sway stays calm without starving recovery from strong highway crosswind gusts.
            pp_center_mask = clip_scalar((0.20 - abs(position_error)) / 0.08, 0.0, 1.0)
            target *= 1.0 - PINGPONG_MAX_ATTEN * hunt * pp_center_mask
            # Only bleed DC _position_trim on genuine centered ping-pong; preserve steady crown trim
            # while the vehicle's DC average remains displaced outside the deadband on the same side.
            if not (abs(self._pingpong_dc) > CENTER_ERROR_DEADBAND and self._position_trim * self._pingpong_dc > 0.0):
              self._position_trim *= math.exp(-dt * PINGPONG_TRIM_BLEED_RATE * hunt)
          elif curve_hunt > 0.0:
            # Softly damp AC curve weaving while centered (< 24..34 cm), keeping steady DC _position_trim
            # and full painted-line anti-encroachment authority intact near lane boundaries (Route 38).
            cw_mask = clip_scalar((0.34 - abs(position_error)) / 0.10, 0.0, 1.0)
            target *= 1.0 - CURVE_WEAVE_MAX_ATTEN * curve_hunt * cw_mask
          # Bounded disturbance-observer feedforward for verified highway crosswind/crown pushes
          # (smooth C0 ramp 18 -> 22 m/s = 40 -> 49 mph; strictly 0 on 25-35 mph city streets):
          # bridges the initial trim ramp cleanly and seamlessly fades to 0 as _position_trim takes over.
          dist_ff_acc = 0.0
          dist_ff_speed = clip_scalar((speed - 18.0) / 4.0, 0.0, 1.0)
          rem_gate = clip_scalar((remaining_frac - 0.30) / 0.25, 0.0, 1.0)
          if dist_aligned and dist_ff_speed > 0.0 and rem_gate > 0.0 and abs(position_error) > CENTER_ERROR_DEADBAND:
            err_gate = clip_scalar((abs(position_error) - CENTER_ERROR_DEADBAND) / 0.08, 0.0, 1.0)
            trim_cov = clip_scalar(
              (-self._position_trim / self._disturbance_accel) if (self._position_trim * self._disturbance_accel < 0.0) else 0.0,
              0.0, 1.0,
            )
            ff_mag = clip_scalar(0.95 * (abs(self._disturbance_accel) - 0.06), 0.0, 0.32) * dist_ff_speed * err_gate * rem_gate * (1.0 - trim_cov)
            dist_ff_acc = math.copysign(ff_mag, -self._disturbance_accel)
          applied_trim = self._position_trim * (1.0 - 0.45 * reacquire_calm)
          target = clip_scalar(target + (applied_trim + dist_ff_acc) / speed / speed, -corr_ceiling, corr_ceiling)
          if model_catching_return:
            target *= catch_scale
          closing_release = (
            (remaining_frac < CLOSING_RELEASE_FRAC or model_catching_return)
            and self._correction * position_error > 0.0
            and abs(target) < abs(self._correction)
          )
        else:
          self._position_trim = 0.
          self._position_age = 0.
      else:
        self._position_trim = 0.
        self._position_age = 0.
      allowed = self._tracking_correction(base, target, measured, speed, delay, damp_recovery=True)
      if allowed != target and target != 0.:
        # Clip _position_trim only against the undamped tracking objective (hard spacing rejection),
        # and preserve learned road-crown / model-bias trim across brief curve-entry steering lag
        # (|base - measured|*v^2 > 0.25 m/s^2) while the car is still offset on the same side (Route 2d Seg 19).
        transient_turn_in = (
          abs(base - measured) * speed * speed > 0.25
          and self._tracker.path is not None
          and self._position_trim != 0.0
          and raw * self._position_trim > 0.0
        )
        if not transient_turn_in:
          trim_bound = self._tracking_correction(base, target, measured, speed, delay, damp_recovery=False)
          trim_bound_acc = abs(trim_bound) * speed * speed
          # Preserve learned road-crown / model-bias trim smoothly (tau=3.0 s) while the vehicle is
          # still on the same offset side (except during a steep closing return remaining_frac < 0.25,
          # where clipping prevents centerline overshoot!) or while the driving model still aims
          # off-center without overshooting past -2 cm; clip immediately on planner recovery.
          same_side_hold = (
            position_error_now is not None
            and self._position_trim != 0.0
            and remaining_frac_now >= 0.25
            and (
              (abs(position_error_now) > 0.02 and position_error_now * self._position_trim > 0.0)
              or (raw * self._position_trim > 0.0 and position_error_now * self._position_trim >= -CENTER_ERROR_DEADBAND * abs(self._position_trim))
            )
          )
          if same_side_hold and abs(self._position_trim) > trim_bound_acc:
            relaxed = max(trim_bound_acc, abs(self._position_trim) * math.exp(-dt / 3.0))
            self._position_trim = math.copysign(relaxed, self._position_trim)
            self._preserve_trim_on_guard = True
          else:
            self._position_trim = clip_scalar(self._position_trim, -trim_bound_acc, trim_bound_acc)
      target = allowed
    else:
      self._position_trim = 0.
      self._position_age = 0.
      self._clear_disturbance()
    curb_allowed = _limit_curb_push(
      observation.model, base, target, speed, self._tracker.side,
      _paths=paths, _edge_paths=edge_paths, measured=measured, road_curv=road_curv_now,
      verified_width=self._tracker.verified_spacing,
    )
    curb_limited = False
    if curb_allowed != target and target != 0.:
      curb_cap = abs(curb_allowed) * speed * speed
      # Strictly enforce `target = curb_allowed` immediately while decaying learned trim smoothly
      # toward curb_cap so hovering at the single-line visible-escape boundary never sawtooth-wipes trim.
      if abs(self._position_trim) > curb_cap:
        relaxed = max(curb_cap, abs(self._position_trim) * math.exp(-dt / 0.85))
        self._position_trim = math.copysign(relaxed, self._position_trim)
      target = curb_allowed
      curb_limited = True
    hwy_calm = 0.0
    if (position_error_now is not None and speed > 14.0 and restore_frac <= 0.0 and
        (lane_w_near_now is None or lane_w_near_now >= 3.05)):
      gentle_road = clip_scalar((0.0028 - abs(base)) / 0.0012, 0.0, 1.0)
      hwy_calm = (clip_scalar((speed - 14.0) / 8.0, 0.0, 1.0) *
                  clip_scalar((0.16 - abs(position_error_now)) / 0.08, 0.0, 1.0) *
                  gentle_road)
    if closing_release:
      base_tau = RELEASE_TAU
    elif position_error_now is not None:
      # Widen small-error blend (3..13 cm) so +-3..10 cm vision lane-edge noise on straights and
      # highway curves stays smoothly filtered instead of snapping into fast 0.22 s micro-chatter
      # (Issues #30, #31, #32), while >= 13 cm drift and boundary encroachment keep full speed.
      cl_blend = clip_scalar((abs(position_error_now) - 0.03) / 0.10, 0.0, 1.0)
      speed_tight = clip_scalar((speed - 15.5) / 5.5, 0.0, 1.0)
      enc_tau_drop = 0.11 - 0.05 * clip_scalar((speed - 21.0) / 5.0, 0.0, 1.0)
      base_tau = ACQUIRE_TAU - (0.08 + 0.10 * speed_tight) * cl_blend - enc_tau_drop * restore_frac
    else:
      base_tau = ACQUIRE_TAU
    tau = base_tau + (0.0 if closing_release else (0.10 * hwy_calm + 0.18 * noisy_hwy_calm + 0.24 * reacquire_calm))
    step = (target - self._correction) * (1.0 - math.exp(-dt / tau))
    jerk_calm = 0.0 if closing_release else max(0.30 * hwy_calm, 0.32 * noisy_hwy_calm, 0.38 * reacquire_calm)
    max_jerk = MAX_CORRECTION_JERK * (1.0 - jerk_calm)
    max_step = max_jerk * dt / speed / speed
    self._correction += clip_scalar(step, -max_step, max_step)
    self._correction = clip_scalar(self._correction, -corr_ceiling, corr_ceiling)
    return self._result(base, "clearance_limited" if curb_limited else "qualified")
