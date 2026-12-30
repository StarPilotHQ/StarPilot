"""Bounded handoff between package workers and native code. Never write into a built slot."""
import hashlib
import os
import shutil
import stat

MAX_BYTES = 4 * 1024 * 1024


def directory(root, item):
  identity = "\0".join(item[k] for k in ("source", "id", "manifest"))
  return root / "snapshots" / hashlib.sha256(identity.encode()).hexdigest()


class Snapshots:
  def __init__(self, root, item, worker=None):
    from openpilot.starpilot.software.zerog_extensions import spec
    workers = spec(item).get("workers", {})
    self.folder = directory(root, item)
    self.names = {name for cfg in workers.values() for name in cfg.get("outputs", [])}
    self.writable = set(workers.get(worker, {}).get("outputs", []))

  def read(self, name):
    if name not in self.names:
      return None
    path = self.folder / name
    try:
      if self.folder.parent.is_symlink() or self.folder.is_symlink() or not stat.S_ISREG(path.lstat().st_mode):
        return None
      with path.open("rb") as f:
        digest = f.read(32)
        raw = f.read(MAX_BYTES + 1)
      if raw and len(raw) <= MAX_BYTES and hashlib.sha256(raw).digest() == digest:
        return raw
    except OSError:
      pass
    return None

  def publish(self, name, raw):
    if name not in self.writable:
      raise PermissionError("Declare this worker output before publishing")
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BYTES:
      raise ValueError("Publish 1 byte to 4 MiB per snapshot")
    if self.folder.parent.is_symlink() or self.folder.is_symlink():
      raise ValueError("Invalid snapshot directory")
    self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if shutil.disk_usage(self.folder).free < 256 * 1024 * 1024 + len(raw):
      raise OSError("Not enough free space for a snapshot")
    # A single writer owns each name. A forced stop can leave at most one partial file.
    temp = self.folder / ("." + name)
    temp.unlink(missing_ok=True)
    try:
      with temp.open("xb") as f:
        f.write(hashlib.sha256(raw).digest())
        f.write(raw)
      os.replace(temp, self.folder / name)
    finally:
      temp.unlink(missing_ok=True)
