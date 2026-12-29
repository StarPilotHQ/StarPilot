"""Hold the car at a stop until the model has kept asking to go."""

STOPPED = 0.3
STEADY = 0.2
NEEDED = 0.6


class StartHold:
  """Adds up the speed asked for beyond a small steady request, so a flicker does not move the car and a real start does."""

  def __init__(self):
    self.asked = 0.0
    self.released = False

  def holds(self, v_ego: float, acceleration: float, dt: float) -> bool:
    if v_ego >= STOPPED:
      self.asked, self.released = 0.0, False
      return False
    self.asked = min(max(0.0, self.asked + (acceleration - STEADY) * dt), NEEDED)
    self.released = self.asked >= NEEDED or (self.released and self.asked > 0)
    return not self.released
