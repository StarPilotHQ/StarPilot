import math


class PESteeringReference:
  MAX_CORRECTION = .75
  MAX_RATE = .075
  MAX_AGE_NS = 30_000_000
  SETTLE_NS = 3_000_000_000
  TAU = 8.0

  def __init__(self):
    self.offset = 0.
    self.sample_ns = 0
    self.healthy_since_ns = 0

  def update(self, reference, now_ns, *, healthy, tracking):
    if not healthy or reference is None:
      self.offset = 0.
      self.sample_ns = self.healthy_since_ns = 0
      return 0.

    stamp, difference = reference
    if not (0 < stamp <= now_ns <= stamp + self.MAX_AGE_NS and math.isfinite(difference) and abs(difference) <= 2.):
      self.offset = 0.
      self.sample_ns = self.healthy_since_ns = 0
      return 0.

    delta_ns = stamp - self.sample_ns
    if not 0 <= delta_ns <= self.MAX_AGE_NS:
      self.offset = 0.
      self.healthy_since_ns = stamp
    self.sample_ns = stamp
    if stamp - self.healthy_since_ns < self.SETTLE_NS:
      return 0.

    dt = delta_ns * 1e-9
    target = min(max(difference, -self.MAX_CORRECTION), self.MAX_CORRECTION) if tracking else 0.
    step = self.MAX_RATE * dt
    self.offset += min(max((target - self.offset) * dt / self.TAU, -step), step)
    return self.offset
