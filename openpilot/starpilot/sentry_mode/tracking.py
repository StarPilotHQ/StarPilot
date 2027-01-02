"""Short, anonymous tracks in normalized wide-camera coordinates."""
from collections import deque
from dataclasses import dataclass, field

SECOND = 1_000_000_000


def overlap(a, b):
  x, y, w, h = a
  u, v, p, q = b
  area = max(0, min(x+w, u+p) - max(x, u)) * max(0, min(y+h, v+q) - max(y, v))
  return area / (w*h + p*q - area)


@dataclass
class Track:
  box: tuple
  seen: int
  history: deque = field(default_factory=lambda: deque(maxlen=24))
  near_since: int | None = None
  emitted: set = field(default_factory=set)

  def observe(self, stamp, box, growth, duration, vehicle):
    self.box, self.seen = box, stamp
    x, y, w, h = box
    while self.history and stamp - self.history[0][0] > 4 * SECOND:
      self.history.popleft()
    self.history.append((stamp, h, x + w / 2))
    # Height is a proximity proxy, not a range measurement.
    if h < (0.35 if vehicle else 0.25):
      self.near_since = None
      return None
    if self.near_since is None:
      self.near_since = stamp
    if not vehicle and stamp - self.near_since >= duration * SECOND and "linger" not in self.emitted:
      self.emitted.add("linger")
      return "linger"
    if len(self.history) >= 4 and stamp - self.history[0][0] >= SECOND and "approach" not in self.emitted:
      initial = sum(item[1] for item in list(self.history)[:2]) / 2
      # Cars crossing the view or changing apparent size at the edge often look like an approach.
      if vehicle and (abs(x + w / 2 - 0.5) > 0.3 or y + h < 0.65 or
                      abs(self.history[0][2] - (x + w / 2)) > 0.12 or len(self.history) < 6):
        return None
      if min(h, self.history[-2][1]) >= max(initial * (1 + growth / 100), initial + 0.08):
        self.emitted.add("approach")
        return "vehicle" if vehicle else "approach"
    return None


class Tracker:
  def __init__(self, growth=35, duration=15, vehicle=False):
    self.growth, self.duration, self.vehicle = growth, duration, vehicle
    self.near_seconds = 0
    self.confirmed = False
    self.tracks = []
    self.last = {}

  def update(self, stamp, boxes):
    available = [t for t in self.tracks if 0 <= stamp - t.seen <= SECOND]
    current, events = [], []
    for box in boxes:
      match = max(available, key=lambda t: overlap(t.box, box), default=None)
      if match and overlap(match.box, box) >= 0.25:
        available.remove(match)
      else:
        match = Track(box, stamp)
      event = match.observe(stamp, box, self.growth, self.duration, self.vehicle)
      if event and (event not in self.last or stamp - self.last[event] >= 60 * SECOND):
        events.append(event)
        self.last[event] = stamp
      current.append(match)
    self.confirmed = any(len(t.history) >= 2 and stamp - t.history[-2][0] <= SECOND // 2 for t in current)
    self.near_seconds = max(((stamp - t.near_since) // SECOND for t in current if t.near_since is not None), default=0)
    self.tracks = (current + available)[:32]
    return events
