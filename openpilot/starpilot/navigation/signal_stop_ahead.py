"""Corolla: hold signal turn guidance while the model plan is stopping ahead."""

import math

from openpilot.starpilot.longitudinal.toyota_output_policy import corolla_eligible

ENTER_END_SPEED_MPS = 3.0
EXIT_END_SPEED_MPS = 5.0
EXIT_FRAMES = 10
MIN_SPEED_MPS = 1.0
COMMITTED_TURN_DEG = 45.0


def supported(cp) -> bool:
  return corolla_eligible(cp)


class StopAhead:
  def __init__(self):
    self.active = False
    self.clear_frames = 0

  def update(self, end_speed: float, v_ego: float, steering_angle_deg: float = 0.0) -> bool:
    if not (math.isfinite(end_speed) and math.isfinite(v_ego) and math.isfinite(steering_angle_deg)) or \
       abs(steering_angle_deg) >= COMMITTED_TURN_DEG:
      self.active, self.clear_frames = False, 0
      return False
    if not self.active:
      self.active = v_ego > MIN_SPEED_MPS and end_speed < min(ENTER_END_SPEED_MPS, v_ego)
      self.clear_frames = 0
    elif end_speed > EXIT_END_SPEED_MPS:
      self.clear_frames += 1
      if self.clear_frames >= EXIT_FRAMES:
        self.active, self.clear_frames = False, 0
    else:
      self.clear_frames = 0
    return self.active
