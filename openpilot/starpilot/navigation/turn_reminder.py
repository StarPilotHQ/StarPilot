"""Corolla: re-send a signaled turn to the model when it drops the turn before the car has turned."""

import math

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.starpilot.longitudinal.toyota_output_policy import corolla_eligible

TURNS = (log.Desire.turnLeft, log.Desire.turnRight)
SEEN_PROB = 0.6
DROPPED_PROB = 0.3
MAX_TURNED_DEG = 30.0
MIN_SPEED = 0.5
MAX_SPEED = 20 * CV.MPH_TO_MS


def supported(cp) -> bool:
  return corolla_eligible(cp)


class TurnReminder:
  def __init__(self, steer_ratio: float, wheelbase: float, dt: float = 0.05):
    self.scale = steer_ratio * wheelbase if steer_ratio > 0 and wheelbase > 0 else math.inf
    self.dt = dt
    self.direction = 0
    self.reset()

  def reset(self) -> None:
    self.seen = False
    self.used = False
    self.release = False
    self.turned = 0.0

  def update(self, desire, direction: int, model_prob: float, v_ego: float, steering_angle_deg: float):
    if direction != self.direction:
      self.direction = direction
      self.reset()
    if direction == 0 or not all(math.isfinite(x) for x in (model_prob, v_ego, steering_angle_deg)):
      return desire
    self.turned += math.degrees(v_ego * math.radians(steering_angle_deg) / self.scale) * self.dt * -direction
    if desire not in TURNS:
      return desire
    if self.release:
      self.release = False
      return desire
    if model_prob >= SEEN_PROB:
      self.seen = True
    if (self.seen and not self.used and model_prob < DROPPED_PROB and MIN_SPEED < v_ego < MAX_SPEED and
        self.turned < MAX_TURNED_DEG):
      self.used = True
      self.release = True
      return log.Desire.none
    return desire
