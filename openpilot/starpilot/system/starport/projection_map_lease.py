"""Tell the comma UI when Android Auto is drawing the map."""
import os
import stat
import time

from openpilot.common.swaglog import cloudlog

DEFAULT_PATH = '/tmp/starpilot-projection-map.lease'
MAX_AGE_S = 3.0
TOUCH_EVERY_S = 1.0


class MapLeaseWriter:
  def __init__(self, path=DEFAULT_PATH):
    self.path = str(path)
    self._touched = -TOUCH_EVERY_S
    self._touch_failed = False

  def touch(self, now=None):
    now = time.monotonic() if now is None else now
    if now - self._touched < TOUCH_EVERY_S:
      return
    self._touched = now
    try:
      fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
      try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
          os.utime(fd)
      finally:
        os.close(fd)
    except OSError:
      if not self._touch_failed:
        cloudlog.exception('Could not refresh the projection lease')
      self._touch_failed = True
    else:
      self._touch_failed = False

  def release(self):
    self._touched = -TOUCH_EVERY_S
    try:
      os.unlink(self.path)
    except FileNotFoundError:
      pass
    except OSError:
      cloudlog.exception('Could not release the projection lease')


def lease_is_fresh(path: str, now: float | None = None) -> bool:
  try:
    info = os.stat(path, follow_symlinks=False)
  except FileNotFoundError:
    return False
  if not stat.S_ISREG(info.st_mode):
    return False
  age = (time.time() if now is None else now) - info.st_mtime  # noqa: TID251
  return 0 <= age <= MAX_AGE_S


def projection_map_active(path=DEFAULT_PATH, now=None):
  try:
    return lease_is_fresh(path, now)
  except OSError:
    return False
