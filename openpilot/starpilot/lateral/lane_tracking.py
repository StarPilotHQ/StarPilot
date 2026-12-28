"""Current-line spacing preferences with bounded acquisition and ownership."""

from dataclasses import dataclass
import math

import numpy as np


@dataclass(frozen=True)
class TrackingTarget:
  y: float | None = None
  blocked: bool = False
  gore_anchor: bool = False


class SingleLineTracker:
  DEFAULT_SPACING = 1.7
  MAX_SOURCE_GAP = 0.15
  WIDTH_MAX_AGE = 5.0
  WIDTH_MAX_DISTANCE = 75.0
  GORE_MAX_AGE = 12.0
  GORE_MAX_DISTANCE = 350.0
  MAX_REMEMBERED_WIDTH = 4.0
  MAX_WIDTH_FLARE_STEP = 0.40
  MAX_SINGLE_SPACING = 2.0
  MAX_PATH_DISAGREEMENT = 0.8
  MIN_CLEARANCE = 1.1

  def __init__(self):
    self.reset()

  def reset(self):
    self.clock = 0.0
    self.travel = 0.0
    self.width = None
    self.width_at = self.width_travel = 0.0
    self.side = None
    self.spacing = None
    self.effective_spacing = None
    self.verified_spacing = False
    self.pending = None
    self.acquired_at = 0.0
    self.last_good_at = None
    self.last_id = None
    self.last_revision = None
    self.frame_at = 0.0
    self.last_near = None
    self.last_slope = None
    self.path = None
    self.blocked = False
    self.gore_anchor = False

  def _clear_line(self):
    self.side = self.spacing = self.effective_spacing = self.pending = self.path = None
    self.verified_spacing = False
    self.last_near = self.last_slope = self.last_good_at = None
    self.gore_anchor = False

  @staticmethod
  def _points(path, *, uncertainty=False):
    x, y = np.asarray(path.x, dtype=float), np.asarray(path.yStd if uncertainty else path.y, dtype=float)
    if x.ndim != 1 or y.ndim != 1 or len(x) < 2 or len(x) != len(y) or not np.isfinite(x).all() or not np.isfinite(y).all() or np.any(np.diff(x) <= 0):
      return None
    return x, y

  @staticmethod
  def _at(points, x):
    return float(np.interp(x, *points)) if points[0][0] <= x <= points[0][-1] else None

  def target(self, model, sample_id: int, speed: float, dt: float, offset: float, *, revision=None) -> TrackingTarget:
    self.clock += dt
    self.travel += speed * dt
    lookahead = min(35.0, max(8.0, speed))
    revision = id(model) if revision is None else revision
    if sample_id == self.last_id and revision == self.last_revision:
      if self.clock - self.frame_at > self.MAX_SOURCE_GAP:
        self._clear_line()
        self.blocked = False
        return TrackingTarget()
      return self._target(lookahead, offset)
    previous_id, self.last_id = self.last_id, sample_id
    self.last_revision, self.frame_at = revision, self.clock
    if previous_id is not None and sample_id < previous_id:
      self.reset()
      self.last_id = sample_id
      return TrackingTarget(blocked=True)
    try:
      probs, stds = model.laneLineProbs, model.laneLineStds
      if len(probs) < 3 or len(stds) < 3 or len(model.laneLines) < 3:
        raise ValueError
      if not all(math.isfinite(float(v)) for v in (probs[1], probs[2], stds[1], stds[2])):
        raise ValueError
      good = [0.6 <= probs[i] <= 1.0 and 0.0 <= stds[i] <= 0.3 for i in (1, 2)]
      lines = [self._points(model.laneLines[i]) if good[i - 1] else None for i in (1, 2)]
      if all(good):
        if any(line is None for line in lines):
          raise ValueError
        valid_lines = [line for line in lines if line is not None]
        narrow_ok = float(stds[1]) <= 0.25 and float(stds[2]) <= 0.25
        min_w = 2.15 if narrow_ok else 2.6
        samples = (lookahead * 0.25, lookahead * 0.5, lookahead)
        gradients = [(x, np.gradient(y, x)) for x, y in valid_lines]
        widths = []
        over_wide = False
        for distance in samples:
          left, right = (self._at(line, distance) for line in lines)
          if left is None or right is None or right - left < min_w:
            raise ValueError
          if right - left > 4.8:
            over_wide = True
          slope = sum(float(np.interp(distance, x, gradient)) for x, gradient in gradients) * 0.5
          widths.append((right - left) / math.hypot(1.0, slope))
        if not all(math.isfinite(value) for value in widths):
          raise ValueError
        width = sorted(widths)[1]
        if width < min_w:
          raise ValueError
        flare_spread = widths[2] - widths[0]
        # Only treat gradual widening as an exit-ramp gore flare above neighborhood speeds (>= 16 m/s / 36 mph)
        # so legitimate 25-35 mph suburban lane-width changes (3.0 -> 3.8 m) never freeze width (Issue #25a).
        widening_flare = speed >= 16.0 and self.width is not None and flare_spread > 0.15 and width > self.width + 0.12
        max_age = self.GORE_MAX_AGE if (self.gore_anchor or widening_flare) else self.WIDTH_MAX_AGE
        max_dist = self.GORE_MAX_DISTANCE if (self.gore_anchor or widening_flare) else self.WIDTH_MAX_DISTANCE
        recent_width = (
          self.width is not None
          and (self.clock - self.width_at) <= max_age
          and (self.travel - self.width_travel) <= max_dist
        )
        if (over_wide or width > 4.8) and not recent_width:
          raise ValueError
        if not over_wide and 2.6 <= width <= self.MAX_REMEMBERED_WIDTH:
          # Never let a highway exit-ramp / merge-gore widening flare (abrupt step OR gradual divergence
          # along the lookahead, Route 2d Seg 25) overwrite the established normal lane width.
          if not (recent_width and self.width is not None and (
            width > self.width + self.MAX_WIDTH_FLARE_STEP
            or widths[2] > self.width + 0.30
            or flare_spread > 0.22
            or widening_flare
          )):
            self.width, self.width_at, self.width_travel = width, self.clock, self.travel
        self._clear_line()
        left, right = valid_lines
        shared = (left[0] >= right[0][0]) & (left[0] <= right[0][-1])
        x = left[0][shared]
        if len(x) < 2:
          raise ValueError
        left_y_s = left[1][shared]
        right_y_s = np.interp(x, *right)
        # Asymmetric highway exit-ramp / gore-flare anchor (LHD + RHD universal, right & left exits):
        # When both painted lines remain visible as ONE line peels outward into an exit gore (> 0.28 m
        # wider than established lane width, even past 4.8 m), anchor to the continuing non-flaring line
        # at 0.5 * width instead of averaging into the gore or dropping out mid-ramp.
        # Check asymmetry across near/mid/far samples so anchoring stays locked as the gore passes under the car!
        gore_anchor_y = None
        if recent_width and self.width is not None and (
          over_wide
          or (speed >= 16.0 and max(widths) > self.width + 0.28)
          or (speed >= 10.0 and max(widths) > self.width + 0.75)
        ):
          position = self._points(model.position)
          if position is not None:
            best_asym = 0.0
            best_anchor_side: int | None = None
            for d_chk in samples:
              p_y = self._at(position, d_chk)
              l_y = self._at(left, d_chk)
              r_y = self._at(right, d_chk)
              if p_y is None or l_y is None or r_y is None:
                continue
              l_d = p_y - l_y
              r_d = r_y - p_y
              if r_d - l_d >= 0.30 and 0.85 <= l_d <= self.width * 0.80 and (r_d - l_d) > best_asym:
                best_asym = r_d - l_d
                best_anchor_side = 0
              elif l_d - r_d >= 0.30 and 0.85 <= r_d <= self.width * 0.80 and (l_d - r_d) > best_asym:
                best_asym = l_d - r_d
                best_anchor_side = 1
            if best_anchor_side is not None:
              half_w = 0.5 * self.width
              if best_anchor_side == 0:
                anchored = np.clip(left_y_s + half_w, left_y_s + self.MIN_CLEARANCE, right_y_s - self.MIN_CLEARANCE)
              else:
                anchored = np.clip(right_y_s - half_w, left_y_s + self.MIN_CLEARANCE, right_y_s - self.MIN_CLEARANCE)
              self.path = x, anchored
              self.gore_anchor = True
              gore_anchor_y = self._at(self.path, lookahead)
        if gore_anchor_y is not None:
          self.blocked = False
          return TrackingTarget(y=gore_anchor_y, gore_anchor=True)
        if over_wide or width > 4.8:
          raise ValueError
        # Both-line corrections must improve the observed center path too.
        self.path = x, (left_y_s + right_y_s) * 0.5
        self.blocked = False
        return TrackingTarget()
      if not any(good):
        self.path = None
        if self.last_good_at is not None and self.clock - self.last_good_at > self.MAX_SOURCE_GAP:
          self._clear_line()
        return TrackingTarget(blocked=True)
      side = 0 if good[0] else 1
      line = lines[side]
      position = self._points(model.position)
      uncertainty = self._points(model.position, uncertainty=True)
      if line is None or position is None or uncertainty is None:
        raise ValueError
      x, y = line
      slopes = np.gradient(y, x)
      samples = (lookahead * 0.25, lookahead * 0.5, lookahead)
      distances = []
      # When lane width is already established (e.g. freeway exit-ramp gore where the flaring line's std
      # rises > 0.30 and tracking hands off to the continuing line), allow up to 0.80 * width (<= 2.90 m)
      # so model pull toward the gore doesn't drop SingleLineTracker right when it is needed most.
      max_normal = max(2.4, min(2.90, self.width * 0.80)) if self.width is not None else 2.4
      for distance in samples:
        line_y, path_y, std = self._at(line, distance), self._at(position, distance), self._at(uncertainty, distance)
        if line_y is None or path_y is None or std is None or not 0.0 <= std <= 0.35:
          raise ValueError
        signed = (path_y - line_y) * (1 if side == 0 else -1)
        normal = signed / math.hypot(1.0, float(np.interp(distance, x, slopes)))
        if not 0.5 <= normal <= max_normal:
          raise ValueError
        distances.append(normal)
      near = self._at(line, samples[0])
      slope = float(np.interp(samples[0], x, slopes))
      gap = self.last_good_at is None or self.clock - self.last_good_at > self.MAX_SOURCE_GAP
      jump = (
        self.side == side
        and self.last_near is not None
        and self.last_slope is not None
        and (abs(near - self.last_near) > 0.35 or abs(slope - self.last_slope) > 0.12)
      )
      if self.side != side or gap or jump:
        self._clear_line()
        self.side = side
        self.acquired_at = self.clock
        self.pending = max(self.MIN_CLEARANCE, sorted(distances)[1])
        if (
          not jump
          and self.width is not None
          and self.clock - self.width_at <= self.WIDTH_MAX_AGE
          and self.travel - self.width_travel <= self.WIDTH_MAX_DISTANCE
        ):
          self.spacing = min(self.width * 0.5, self.MAX_SINGLE_SPACING)
          self.verified_spacing = True
      elif self.spacing is None and sample_id != previous_id:
        # Confirm the line on a second distinct model frame. Its spacing target
        # is already known, so model-path drift must not restart acquisition.
        self.spacing = self.DEFAULT_SPACING
        self.verified_spacing = False
      self.last_good_at, self.last_near, self.last_slope = self.clock, near, slope
      self.blocked = jump
      if self.spacing is None:
        self.path = None
        return TrackingTarget(blocked=jump)
      eff_spacing = self.spacing
      # On unverified narrow single-line streets where an opposite road edge/curb is clearly observed
      # within < 3.85 m of the visible painted line, bound blind DEFAULT_SPACING (1.70 m) so the
      # synthetic target keeps >= 2.15 m clearance to the curb while staying >= 1.28 m from the line.
      if not self.verified_spacing:
        opp_edge_idx = 1 if side == 0 else 0
        if len(model.roadEdges) > opp_edge_idx and len(model.roadEdgeStds) > opp_edge_idx:
          estd = float(model.roadEdgeStds[opp_edge_idx])
          if math.isfinite(estd) and 0.0 <= estd <= 0.60:
            opp_edge = self._points(model.roadEdges[opp_edge_idx])
            if opp_edge is not None:
              edge_near = self._at(opp_edge, samples[0])
              if edge_near is not None:
                corridor_w = (edge_near - near) if side == 0 else (near - edge_near)
                # Preserve upstream hard road-edge veto (< DEFAULT_SPACING + MIN_CLEARANCE) when estd <= 0.30;
                # bound blind DEFAULT_SPACING on 2.90..3.85 m corridors (and 2.40..3.85 m when estd > 0.30).
                min_corridor = (self.DEFAULT_SPACING + self.MIN_CLEARANCE) if estd <= 0.30 else 2.40
                if min_corridor <= corridor_w < self.DEFAULT_SPACING + 2.15:
                  eff_spacing = max(1.28, min(eff_spacing, corridor_w - 2.15))
      self.effective_spacing = eff_spacing
      signed_spacing = eff_spacing if side == 0 else -eff_spacing
      norm = np.hypot(1.0, slopes)
      target_x, target_y = x - signed_spacing * slopes / norm, y + signed_spacing / norm
      if np.any(np.diff(target_x) <= 0):
        raise ValueError
      self.path = target_x, target_y
      target = self._target(lookahead, offset)
      if target.y is None:
        raise ValueError
      # An observed road edge vetoes a conflicting target. A distant edge is
      # not interpreted as the missing lane line or a lane-width measurement.
      for index in (0, 1):
        if len(model.roadEdges) <= index or len(model.roadEdgeStds) <= index:
          continue
        std = float(model.roadEdgeStds[index])
        if not math.isfinite(std) or std < 0.0:
          raise ValueError
        if std > 0.3:
          continue
        edge = self._points(model.roadEdges[index])
        if edge is None:
          raise ValueError
        for distance in samples:
          edge_y, target_y = self._at(edge, distance), self._at(self.path, distance)
          if edge_y is None or target_y is None:
            raise ValueError
          clearance = (target_y - edge_y) if index == 0 else (edge_y - target_y)
          if clearance < self.MIN_CLEARANCE + max(-0.3, min(0.3, offset)) * (1 if index == 1 else -1):
            raise ValueError
      return target
    except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
      self._clear_line()
      self.blocked = True
      return TrackingTarget(blocked=True)

  def _target(self, lookahead: float, offset: float) -> TrackingTarget:
    if self.path is None or self.blocked:
      return TrackingTarget(blocked=self.blocked)
    value = self._at(self.path, lookahead)
    if self.gore_anchor:
      return TrackingTarget(None if value is None else value, gore_anchor=True)
    return TrackingTarget(None if value is None else value + max(-0.3, min(0.3, offset)))
