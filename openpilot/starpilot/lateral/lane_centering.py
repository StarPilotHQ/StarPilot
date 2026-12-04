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
from openpilot.starpilot.lateral.lane_clearance import BodyDimensions, limit_correction, limit_tracking
from openpilot.starpilot.model_geometry import road_curvature


STRENGTH_BASELINE = 1.5
STRENGTH_MAX = 2 * STRENGTH_BASELINE
CURVE_STRENGTH_MAX = 2 * STRENGTH_MAX

MIN_SPEED = 5.0
MIN_LANE_PROB = 0.6
MAX_LANE_STD = 0.3
MIN_LANE_WIDTH = 2.6
MAX_LANE_WIDTH = 4.8
MAX_OFFSET = 0.3
MIN_CENTER_TO_LINE = 1.1
MAX_CORRECTION = 0.004 * 0.30
MAX_CORRECTION_JERK = 1.0
CENTER_ERROR_DEADBAND = 0.08
SINGLE_LINE_DEADBAND_MIN = 0.04
E2E_MAX_PATH_STD = 0.35
E2E_BREAK_IN_START = 0.15
E2E_BREAK_IN_FULL = 0.50
ACQUIRE_TAU = 0.4
RELEASE_TAU = 0.2
POSITION_ACQUIRE_SECONDS = 0.5
POSITION_GAIN = 0.5
POSITION_MAX_JERK = 0.1
POSITION_TRACKING_ERROR = 0.1
POSITION_ACQUIRE_ERROR = 0.2
CURVE_SENSITIVITY_DEFAULT = 0.75
STRAIGHT_STRENGTH_DEFAULT = 0.5 * STRENGTH_BASELINE
CURVE_ACCEL_LEAST_SENSITIVE = 1.5
CURVE_ACCEL_MOST_SENSITIVE = 0.3
CURVE_FADE_BAND = 1.0 / 3.0
CURVE_RISE_TAU = 0.3
CURVE_FALL_TAU = 1.0
CURVE_TRIM_PASS = 0.25
CURVE_ACQUIRE_ERROR = 0.12


def curve_threshold(sensitivity: float) -> float:
  """Planned lateral acceleration, m/s2, that counts as a curve at this sensitivity."""
  return CURVE_ACCEL_LEAST_SENSITIVE + (CURVE_ACCEL_MOST_SENSITIVE - CURVE_ACCEL_LEAST_SENSITIVE) * clip_scalar(sensitivity, 0.0, 1.0)


def curve_weight(model: Any, speed_mps: float, sensitivity: float) -> float | None:
  """0 on a straight, 1 in a curve, from the shared planned road curvature."""
  road = road_curvature(model, speed_mps)
  if road is None:
    return None
  threshold = curve_threshold(sensitivity)
  low, high = threshold * (1.0 - CURVE_FADE_BAND), threshold * (1.0 + CURVE_FADE_BAND)
  return clip_scalar((abs(road[0]) * speed_mps * speed_mps - low) / (high - low), 0.0, 1.0)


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
  curve_aware: bool = False
  straight_strength: float = STRAIGHT_STRENGTH_DEFAULT
  curve_sensitivity: float = CURVE_SENSITIVITY_DEFAULT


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
  hold: bool = False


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


def raw_correction(model: Any, speed_mps: float, offset_m: float, e2e_authority: float, *, _paths=None, _single_target=None) -> float | None:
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
      if not MIN_LANE_WIDTH <= width <= MAX_LANE_WIDTH:
        return None
      safe_offset = min(MAX_OFFSET, max(0.0, width * 0.5 - MIN_CENTER_TO_LINE))
      target_y = (left + right) * 0.5 + clip_scalar(offset, -safe_offset, safe_offset)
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


class LaneCenteringController:
  def __init__(self, *, body: BodyDimensions | None = None, body_required: bool = False,
               damp_centered_highway: bool = False) -> None:
    self._correction = 0.0
    self._curve = 0.0
    self._position_trim = 0.0
    self._position_age = 0.0
    self._position_clock = 0.0
    self._command_history: deque[tuple[float, float, float]] = deque(maxlen=150)
    self._geometry_cache = None
    self._tracker = SingleLineTracker()
    self._body = body
    self._body_required = body_required
    self._damp_centered_highway = damp_centered_highway
    self._clearance_observation = None

  def reset(self) -> None:
    self._correction = 0.0
    self._curve = 0.0
    self._position_trim = 0.0
    self._position_age = 0.0
    self._position_clock = 0.0
    self._command_history.clear()
    self._geometry_cache = None
    self._tracker.reset()

  def _pass_curve_trim(self, wanted: float, allowed: float, speed: float) -> float:
    """In curve mode let a bounded part of the slow position trim through the tracking limit."""
    trim = self._position_trim / speed / speed
    if self._curve <= 0.0 or wanted * trim <= 0.0 or allowed * wanted < 0.0:
      return allowed
    floor = min(abs(trim), abs(wanted), CURVE_TRIM_PASS / speed / speed) * self._curve
    return allowed if abs(allowed) >= floor else math.copysign(floor, wanted)

  def _remember_command(self, curvature: float) -> None:
    source = self._clearance_observation
    base = source.base_curvature if source is not None else curvature
    sample = (self._position_clock, curvature, base)
    if self._command_history and self._command_history[-1][0] == self._position_clock:
      self._command_history[-1] = sample
    else:
      self._command_history.append(sample)

  def _result(self, base: float, reason: str) -> LaneCenteringResult:
    if self._body is not None and self._correction != 0.:
      source = self._clearance_observation
      measured = _finite_number(source.measured_curvature) if source is not None else None
      delay = _finite_number(source.lateral_delay_s) if source is not None else None
      guarded = (0. if source is None or measured is None or delay is None else
                 limit_correction(source.model, base, self._correction, measured, source.speed_mps, delay, self._body))
      if guarded != self._correction:
        self._position_trim *= abs(guarded / self._correction)
        self._correction = guarded
        reason = 'clearance_limited'
    correction = self._correction
    self._remember_command(base + correction)
    return LaneCenteringResult(base + correction, correction, (correction > 0) - (correction < 0), reason)

  def _fade(self, base: float, dt: float, reason: str) -> LaneCenteringResult:
    self._position_trim = 0.0
    self._position_age = 0.0
    self._command_history.clear()
    self._correction *= math.exp(-dt / RELEASE_TAU)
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
    return limit_tracking((x, y + offset), base, correction, measured, speed, delay, recovery_budget=budget)

  def guard_applied(self, model, base: float, candidate: float, measured: float, speed: float, delay) -> float:
    if self._body_required and (self._body is None or not self._body.valid):
      self.reset()
      return base
    if base == candidate or self._body is None and self._tracker.path is None:
      self._remember_command(candidate)
      return candidate
    checked_delay = _finite_number(delay)
    delta = candidate - base
    allowed = 0. if checked_delay is None else delta
    if checked_delay is not None:
      allowed = self._pass_curve_trim(delta, self._tracking_correction(base, allowed, measured, speed, checked_delay), speed)
      if self._body is not None:
        allowed = limit_correction(model, base, allowed, measured, speed, checked_delay, self._body)
    if allowed != delta:
      self._correction *= abs(allowed / delta)
      self._position_trim = clip_scalar(self._position_trim, -abs(allowed) * speed * speed, abs(allowed) * speed * speed)
    final = base + allowed
    self._remember_command(final)
    return final

  def update(self, observation: LaneCenteringInput) -> LaneCenteringResult:
    if not isinstance(observation, LaneCenteringInput):
      self.reset()
      return LaneCenteringResult(None, 0.0, 0, "invalid_input")
    self._clearance_observation = observation
    base = _finite_number(observation.base_curvature)
    speed = _finite_number(observation.speed_mps)
    dt = _finite_number(observation.elapsed_seconds)
    settings = observation.settings
    offset = _finite_number(settings.offset_m) if isinstance(settings, LaneCenteringSettings) else None
    authority = _finite_number(settings.e2e_authority) if isinstance(settings, LaneCenteringSettings) else None
    strength = _finite_number(settings.strength) if isinstance(settings, LaneCenteringSettings) else None
    curve_aware = settings.curve_aware if isinstance(settings, LaneCenteringSettings) else None
    straight = _finite_number(settings.straight_strength) if isinstance(settings, LaneCenteringSettings) else None
    sensitivity = _finite_number(settings.curve_sensitivity) if isinstance(settings, LaneCenteringSettings) else None
    if (type(curve_aware) is not bool or straight is None or not 0.0 <= straight <= STRENGTH_MAX or
        sensitivity is None or not 0.0 <= sensitivity <= 1.0):
      self.reset()
      return LaneCenteringResult(base, 0.0, 0, "invalid_input")
    if (base is None or speed is None or dt is None or dt <= 0 or
        offset is None or authority is None or strength is None or not 0.5 <= strength <= CURVE_STRENGTH_MAX or type(observation.model_sample_id) is not int or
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
      return self._fade(base, dt, "signal_release")
    if observation.hold is True:
      self._tracker.reset()
      return self._fade(base, dt, "parked_clearance")
    self._position_clock += dt
    # Filtering runs per control tick, including repeated model samples.
    geometry = _reader_geometry_key(observation.model)
    cache_key = (observation.model_sample_id, geometry)
    cached = self._geometry_cache
    paths = None
    if geometry is not None:
      if cached is not None and cached[0] is observation.model and cached[1] == cache_key:
        paths = cached[2]
      else:
        paths = (_path_xy(*geometry[2]), _path_xy(*geometry[3]),
                 _path_xy(geometry[4], geometry[5]), _path_xy(geometry[4], geometry[6]))
        self._geometry_cache = (observation.model, cache_key, paths)
    else:
      self._geometry_cache = None
    tracked = self._tracker.target(observation.model, observation.model_sample_id, speed, dt, offset, revision=geometry)
    if curve_aware:
      weight = curve_weight(observation.model, speed, sensitivity)
      if weight is not None:
        self._curve += (weight - self._curve) * dt / ((CURVE_RISE_TAU if weight > self._curve else CURVE_FALL_TAU) + dt)
      authority *= 1.0 - self._curve
    raw = None if tracked.blocked else raw_correction(observation.model, speed, offset, authority,
                                                     _paths=paths, _single_target=tracked.y)
    if raw is None or not math.isfinite(raw):
      return self._fade(base, dt, "unqualified_model")
    if not curve_aware:
      strength = min(strength, STRENGTH_MAX)
    trim_scale = 1.0
    if curve_aware:
      strength = straight + (strength - straight) * self._curve
      trim_scale = clip_scalar(strength / STRENGTH_BASELINE, 0.0, 1.0)
    target = clip_scalar(raw, -0.004, 0.004) * 0.30
    if strength != 1.0:
      target = clip_scalar(target * strength, -MAX_CORRECTION, MAX_CORRECTION)
    measured = _finite_number(observation.measured_curvature)
    delay = _finite_number(observation.lateral_delay_s)
    if measured is not None and delay is not None:
      spacing = (self._tracker.width * .5 if self._tracker.side is None and self._tracker.width is not None
                 else self._tracker.spacing)
      if spacing is not None and self._tracker.path is not None:
        near_x = min(.5, max(0., self._tracker.path[0][0]))
        near = _at(self._tracker.path, near_x)
        if near is not None:
          bound = min(MAX_OFFSET, max(0., spacing - MIN_CENTER_TO_LINE))
          position_error = near + clip_scalar(offset, -bound, bound)
          indices = (1, 2) if self._tracker.side is None else (self._tracker.side + 1,)
          line_std = max(float(observation.model.laneLineStds[i]) for i in indices)
          acquire_error = max(CENTER_ERROR_DEADBAND, min(POSITION_ACQUIRE_ERROR - (POSITION_ACQUIRE_ERROR - CURVE_ACQUIRE_ERROR) * self._curve,
                                                         2. * line_std))
          self._position_age = self._position_age + dt if abs(position_error) > acquire_error or self._position_trim != 0. else 0.
          error = math.copysign(max(0., abs(position_error) - CENTER_ERROR_DEADBAND), position_error)
          unattenuated = raw_correction(observation.model, speed, offset, 0., _paths=paths, _single_target=tracked.y)
          weight = 1. if unattenuated == 0. else abs(raw / unattenuated) if unattenuated is not None else 0.
          if weight == 0. or raw * error < 0. or raw * self._position_trim < 0.:
            self._position_trim = 0.
            self._position_age = 0.
          delayed = next(((command, nominal) for stamp, command, nominal in reversed(self._command_history)
                          if stamp <= self._position_clock - delay), None)
          tracking_error = ((clip_scalar(measured, min(delayed), max(delayed)) - measured) * speed * speed
                            if delayed is not None else None)
          if (self._position_age >= POSITION_ACQUIRE_SECONDS and tracking_error is not None and
              (error * tracking_error <= 0. or abs(tracking_error) <= POSITION_TRACKING_ERROR)):
            limit = MAX_CORRECTION * speed * speed
            rate = clip_scalar(error * POSITION_GAIN * weight * strength / STRENGTH_BASELINE, -POSITION_MAX_JERK, POSITION_MAX_JERK)
            self._position_trim = clip_scalar(self._position_trim + rate * dt, -limit, limit)
          if self._damp_centered_highway and self._tracker.side is None:
            highway = clip_scalar((speed - 18.0) / 3.0, 0.0, 1.0)
            centered = clip_scalar((0.32 - abs(position_error)) / 0.14, 0.0, 1.0)
            target *= 1.0 - 0.75 * highway * centered
          target = clip_scalar(target + trim_scale * self._position_trim / speed / speed, -MAX_CORRECTION, MAX_CORRECTION)
        else:
          self._position_trim = 0.
          self._position_age = 0.
      else:
        self._position_trim = 0.
        self._position_age = 0.
      allowed = self._pass_curve_trim(target, self._tracking_correction(base, target, measured, speed, delay, damp_recovery=True), speed)
      if allowed != target and target != 0.:
        self._position_trim = clip_scalar(self._position_trim, -abs(allowed) * speed * speed, abs(allowed) * speed * speed)
      target = allowed
    else:
      self._position_trim = 0.
      self._position_age = 0.
    step = (target - self._correction) * (1.0 - math.exp(-dt / ACQUIRE_TAU))
    max_step = MAX_CORRECTION_JERK * dt / speed / speed
    self._correction += clip_scalar(step, -max_step, max_step)
    self._correction = clip_scalar(self._correction, -MAX_CORRECTION, MAX_CORRECTION)
    return self._result(base, "curve" if curve_aware and self._curve >= 0.5 else "qualified")
