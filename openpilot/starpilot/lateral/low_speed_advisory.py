"""The first below-minimum-steering-speed episode in an onroad session."""

import math
import time


DEFAULT_DURATION_S = 2.0


def advisory_eligible(CP, CS, *, active: bool, intent) -> bool:
  armed = intent is not None and intent.allowedLatch and intent.lateralArmed and not intent.pauseLateral
  return bool((active or armed) and (CP.brand != 'gm' or CS.cruiseState.available))


class LowSpeedAdvisory:
  def __init__(self, duration_s: float = DEFAULT_DURATION_S):
    self.drive_id = 0
    self.has_been_above = False
    self.shown = False
    self.showing = False
    self.duration_s = float(duration_s)
    self._show_started_s: float | None = None

  def update(self, speed: float, minimum: float, *, drive_id: int = 0, eligible: bool = True,
             now: float | None = None) -> bool:
    # Unknown/transient device state does not restart the advisory lifecycle.
    if drive_id > 0 and drive_id != self.drive_id:
      self.drive_id = drive_id
      self.has_been_above = False
      self.shown = False
      self.showing = False
      self._show_started_s = None
    if not eligible:
      self.showing = False
      self._show_started_s = None
      return False
    if not math.isfinite(speed) or not math.isfinite(minimum) or minimum <= 0:
      return False
    under = speed < minimum
    if not under:
      self.has_been_above = True
      self.showing = False
      self._show_started_s = None
    elif self.has_been_above and not self.shown:
      self.shown = True
      self.showing = True
      self._show_started_s = time.monotonic() if now is None else now
    elif self.showing and self.duration_s > 0 and self._show_started_s is not None:
      clock = time.monotonic() if now is None else now
      if clock - self._show_started_s >= self.duration_s:
        self.showing = False
        self._show_started_s = None
    return self.showing and under
