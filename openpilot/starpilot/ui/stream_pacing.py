"""Pace the comma UI while StarPort streams the drive to the car screen."""
from collections.abc import Callable
import math
import time

STREAMING_FPS = 10     # the floor: any lower and controller presses (250 ms) could be missed
TOUCH_HOLD_S = 5.0     # full rate this long after the last touch
VBLANK_S = 1 / 60      # a built frame still waits up to one refresh for the display
RATE_SETTLE_S = 1.0    # raylib's measured fps trails a speed-up by about this long; the monitor expects the slow rate till then


class StreamPacing:
  def __init__(self, active: Callable[[], bool] | None = None, rate: Callable[[int | None], None] = lambda _: None,
               clock: Callable[[], float] = time.monotonic,
               sleep: Callable[[float], None] = time.sleep):
    if active is None:
      from openpilot.starpilot.system.starport.projection_stream_lease import StreamLeaseReader
      active = StreamLeaseReader()
    self.active, self.rate, self.clock, self.sleep = active, rate, clock, sleep
    self.slowed = False
    self.sped_up_at: float | None = None
    self.started_at: float | None = None
    self.touched_at = -math.inf

  def slow(self, *, onroad: bool, alert: bool, touched: bool) -> bool:
    now = self.clock()
    if touched:
      self.touched_at = now
    return onroad and not alert and now - self.touched_at >= TOUCH_HOLD_S and self.active()

  def wait(self, *, onroad: bool, alert: bool, touched: bool) -> None:
    """Wait before drawing a paced frame."""
    slow = self.slow(onroad=onroad, alert=alert, touched=touched)
    now = self.clock()
    if slow and not self.slowed:
      if self.sped_up_at is None:
        self.rate(STREAMING_FPS)
      self.sped_up_at = None
    elif self.slowed and not slow:
      self.sped_up_at = now
    elif not slow and self.sped_up_at is not None and now - self.sped_up_at >= RATE_SETTLE_S:
      self.rate(None)
      self.sped_up_at = None
    self.slowed = slow
    if slow and self.started_at is not None:
      remaining = self.started_at + 1 / STREAMING_FPS - VBLANK_S - now
      if remaining > 0:
        self.sleep(min(remaining, 1 / STREAMING_FPS))
    self.started_at = self.clock()
