import numpy as np
from collections.abc import Sequence

from openpilot.common.scalar_clip import clip_float64

Gain = int | float | tuple[Sequence[float], Sequence[float]] | list[list[float]]


def _gain(speed, points, gains):
  # A single gain is constant. Read the current table each time for live tuning.
  if (type(points) is list and len(points) == 1 and type(gains) is list and len(gains) == 1 and
      type(speed) in (float, np.float64) and type(gains[0]) in (float, np.float64) and
      (type(points[0]) is float or type(points[0]) is int and points[0] == 0)):
    return np.float64(gains[0])
  return np.interp(speed, points, gains)


class PIDController:
  def __init__(self, k_p: Gain, k_i: Gain, k_d: Gain = 0., pos_limit=1e308, neg_limit=-1e308, rate=100):
    self._k_p = ([0], [k_p]) if isinstance(k_p, (int, float)) else k_p
    self._k_i = ([0], [k_i]) if isinstance(k_i, (int, float)) else k_i
    self._k_d = ([0], [k_d]) if isinstance(k_d, (int, float)) else k_d

    self.set_limits(pos_limit, neg_limit)

    self.i_dt = 1.0 / rate
    self.speed = 0.0

    self.reset()

  @property
  def k_p(self):
    return _gain(self.speed, self._k_p[0], self._k_p[1])

  @property
  def k_i(self):
    return _gain(self.speed, self._k_i[0], self._k_i[1])

  @property
  def k_d(self):
    return _gain(self.speed, self._k_d[0], self._k_d[1])

  def reset(self):
    self.p = 0.0
    self.i = 0.0
    self.d = 0.0
    self.f = 0.0
    self.control = 0

  def set_limits(self, pos_limit, neg_limit):
    self.pos_limit = pos_limit
    self.neg_limit = neg_limit

  def update(self, error, error_rate=0.0, speed=0.0, feedforward=0., freeze_integrator=False):
    self.speed = speed
    self.p = self.k_p * float(error)
    self.d = self.k_d * error_rate
    self.f = feedforward

    if not freeze_integrator:
      i = self.i + self.k_i * self.i_dt * error

      # Don't allow windup if already clipping; also track shrinking limits so
      # a dynamically lowered pos_limit / raised neg_limit never traps stale windup.
      test_control = self.p + i + self.d + self.f
      if self.neg_limit <= self.pos_limit:
        i_upperbound = max(self.neg_limit, min(self.i, self.pos_limit)) if test_control > self.pos_limit else self.pos_limit
        i_lowerbound = min(self.pos_limit, max(self.i, self.neg_limit)) if test_control < self.neg_limit else self.neg_limit
      else:
        i_upperbound = self.i if test_control > self.pos_limit else self.pos_limit
        i_lowerbound = self.i if test_control < self.neg_limit else self.neg_limit
      self.i = clip_float64(i, i_lowerbound, i_upperbound)

    control = self.p + self.i + self.d + self.f
    self.control = clip_float64(control, self.neg_limit, self.pos_limit)
    return self.control
