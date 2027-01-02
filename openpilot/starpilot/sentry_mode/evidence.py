"""Observations, not collision classification."""
from collections import deque
import math
from statistics import median

SECOND = 1_000_000_000
G = 9.80665


class Jolt:
  """Compare fast samples to a short local baseline. Ignore isolated spikes and discontinuities."""
  def __init__(self):
    self.history = deque(maxlen=25)
    self.last = self.cooldown = 0
    self.high = []

  def observe(self, stamp, axes, threshold):
    if len(axes) != 3 or any(not math.isfinite(v) or abs(v) > 200 for v in axes) or stamp <= self.last:
      return None
    if stamp - self.last > 35_000_000:
      self.history.clear()
      self.high.clear()
    self.last = stamp
    magnitude = math.hypot(*axes)
    if len(self.history) >= 12 and stamp >= self.cooldown:
      change = abs(magnitude - median(self.history)) / G
      if change >= threshold / 100:
        self.high.append((stamp, change))
        if len(self.high) >= 3 and stamp - self.high[0][0] >= 15_000_000:
          self.cooldown = stamp + 10 * SECOND
          peak = max(self.high, key=lambda x: x[1])
          self.high.clear()
          return peak[0], round(peak[1] * 1000)
        return None
    self.high.clear()
    self.history.append(magnitude)
    return None


class Obstruction:
  """Require a previously detailed view, abrupt loss of structure and sustained uniformity."""
  def __init__(self):
    self.clear = self.since = None
    self.sent = False
    self.cooldown = 0

  def observe(self, now, thumb, delay=8):
    detail = float(thumb.std())
    if detail > 22:
      self.clear = now
      self.since = None
      self.sent = False
    elif detail >= 6:
      self.since = None
    elif self.since is None and self.clear is not None and 0 < now - self.clear <= SECOND:
      self.since = now
    if self.since is not None and not self.sent and now - self.since >= delay * SECOND and now >= self.cooldown:
      self.sent = True
      self.cooldown = now + 300 * SECOND
      return True
    return False
