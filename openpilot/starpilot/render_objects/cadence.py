from collections import deque
import math


class MonitorCadence:
  """Additional display-only deadline. A late monitoring packet cannot extend the predicted frame."""
  PERIOD = 50_000_000
  RESERVE = 17_000_000

  def __init__(self):
    self.phases = deque(maxlen=10)
    self.frame = self.stamp = self.deadline = 0

  def observe(self, frame, stamp, seconds):
    self.deadline = 0
    if frame < 0 or stamp <= 0 or not math.isfinite(seconds) or not 0 < seconds < .05:
      return
    if self.phases and (frame <= self.frame or stamp <= self.stamp or frame - self.frame > 10 or stamp - self.stamp > 500_000_000):
      self.phases.clear()
    self.frame, self.stamp = frame, stamp
    self.phases.append(stamp - int(seconds * 1e9) - frame * self.PERIOD)
    if len(self.phases) >= 3:
      self.deadline = min(self.phases) + (frame + 1) * self.PERIOD - self.RESERVE

  def permits(self, now):
    return self.stamp <= now <= self.deadline
