"""A device-owned identifier that survives Galaxy restarts, independent of pairing credentials."""

import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile

IDENTITY = re.compile(r'[0-9a-f]{32}\Z')


class DeviceIdentity:
  FILE = 'device-identity.json'

  def __init__(self, root: Path):
    self.root = root
    self._value: str | None = None

  def _directory(self) -> None:
    info = self.root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
      raise OSError('Device identity storage is unavailable')

  def _read(self) -> str | None:
    try:
      fd = os.open(self.root / self.FILE, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
      return None
    with os.fdopen(fd, encoding='utf-8') as stream:
      info = os.fstat(stream.fileno())
      if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_size > 512:
        raise OSError('Device identity storage is unavailable')
      data = json.load(stream)
    if type(data) is not dict or set(data) != {'version', 'device'} or type(data['version']) is not int or data['version'] != 1 or \
       type(data['device']) is not str or IDENTITY.fullmatch(data['device']) is None:
      raise ValueError('Invalid device identity')
    return data['device']

  def _create(self) -> str:
    fd, temporary = tempfile.mkstemp(prefix='.device-identity-', dir=self.root)
    try:
      with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump({'version': 1, 'device': secrets.token_hex(16)}, stream)
        stream.flush()
        os.fsync(stream.fileno())
      try:
        os.link(temporary, self.root / self.FILE)
      except FileExistsError:
        pass
      directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
      try:
        os.fsync(directory)
      finally:
        os.close(directory)
    finally:
      if os.path.exists(temporary):
        os.unlink(temporary)
    value = self._read()
    if value is None:
      raise OSError('Device identity storage is unavailable')
    return value

  def value(self) -> str | None:
    """The saved identifier, created once. None while storage is unsafe, so callers keep working without it."""
    if self._value is None:
      try:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._directory()
        self._value = self._read() or self._create()
      except (OSError, ValueError, UnicodeError):
        return None
    return self._value
