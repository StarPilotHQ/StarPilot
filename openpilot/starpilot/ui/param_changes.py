"""Which saved parameters changed since the last look, from inotify on the params directory (Linux only)."""

import ctypes
import os
import select
import struct

_IN_NONBLOCK, _IN_CLOEXEC = 0o4000, 0o2000000
_IN_CLOSE_WRITE, _IN_MOVED_FROM, _IN_MOVED_TO, _IN_CREATE, _IN_DELETE = 0x8, 0x40, 0x80, 0x100, 0x200
_IN_Q_OVERFLOW, _IN_IGNORED = 0x4000, 0x8000
_EVENT = struct.Struct("iIII")
EVERYTHING = None  # changed() result when the watch lost track: every key may have changed


class ParamChanges:
  def __init__(self, directory: str):
    libc = ctypes.CDLL(None, use_errno=True)
    self.fd = libc.inotify_init1(_IN_NONBLOCK | _IN_CLOEXEC)
    if self.fd < 0:
      raise OSError(ctypes.get_errno(), "inotify unavailable")
    mask = _IN_CLOSE_WRITE | _IN_MOVED_FROM | _IN_MOVED_TO | _IN_CREATE | _IN_DELETE
    if libc.inotify_add_watch(self.fd, os.fsencode(directory), mask) < 0:
      error = ctypes.get_errno()
      os.close(self.fd)
      raise OSError(error, f"cannot watch {directory}")
    self._pending = select.poll()  # "nothing new" without a read that raises
    self._pending.register(self.fd, select.POLLIN)

  def changed(self) -> set[str] | None:
    """Names written or removed since the last call; EVERYTHING if events were lost."""
    names: set[str] = set()
    if not self._pending.poll(0):
      return names
    while True:
      try:
        data = os.read(self.fd, 65536)
      except BlockingIOError:
        return names
      offset = 0
      while offset + _EVENT.size <= len(data):
        _, mask, _, length = _EVENT.unpack_from(data, offset)
        if mask & (_IN_Q_OVERFLOW | _IN_IGNORED):
          return EVERYTHING
        name = data[offset + _EVENT.size:offset + _EVENT.size + length].split(b"\0", 1)[0]
        names.add(name.decode(errors="replace"))
        offset += _EVENT.size + length

  def close(self) -> None:
    if self.fd >= 0:
      os.close(self.fd)
      self.fd = -1
