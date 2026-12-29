"""Share live car-screen streaming state with the comma UI."""
from collections.abc import Callable
import time

from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.system.starport.projection_map_lease import MapLeaseWriter, lease_is_fresh

DEFAULT_PATH = '/tmp/starpilot-projection-stream.lease'
CHECK_EVERY_S = 1.0


class StreamLeaseWriter(MapLeaseWriter):
  def __init__(self, path: str = DEFAULT_PATH):
    super().__init__(path)
    self._active = False

  def update(self, active: bool) -> None:
    if active:
      self.touch()
    elif self._active:
      self.release()
    self._active = active


class StreamLeaseReader:
  """Cache the stream lease for up to one second."""

  def __init__(self, path: str = DEFAULT_PATH, clock: Callable[[], float] = time.monotonic):
    self.path, self._clock = str(path), clock
    self._checked: float | None = None
    self._active = False
    self._read_failed = False

  def __call__(self) -> bool:
    now = self._clock()
    if self._checked is None or not 0 <= now - self._checked < CHECK_EVERY_S:
      self._checked = now
      try:
        self._active = lease_is_fresh(self.path)
        self._read_failed = False
      except OSError:
        if not self._read_failed:
          cloudlog.exception('Could not read the projection stream lease')
        self._active = False
        self._read_failed = True
    return self._active
