"""Recover the comma 3 recording mount after an NVMe storage failure."""

import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

MEDIA = Path("/data/media")
MOUNTINFO = Path("/proc/self/mountinfo")
BLOCK_DEVICES = Path("/sys/dev/block")
NVME_DEVICE = re.compile(r"/dev/nvme[0-9]+n[0-9]+(?:p[0-9]+)?")
STORAGE_PROCESSES = ("loggerd", "navtilesd")


@dataclass(frozen=True)
class Mount:
  mount_id: str
  device: str
  source: str
  read_only: bool


def media_mount() -> Mount | None:
  mounts = []
  for line in MOUNTINFO.read_text().splitlines():
    mount, _, filesystem = line.partition(" - ")
    fields = mount.split()
    if fields[4] == str(MEDIA):
      _, source, options = filesystem.split()
      read_only = "ro" in fields[5].split(",") or "ro" in options.split(",")
      mounts.append(Mount(fields[0], fields[2], source, read_only))
  if len(mounts) > 1:
    raise ValueError("ambiguous /data/media mounts")
  return mounts[0] if mounts else None


def nvme_failed(mount: Mount) -> bool:
  return mount.read_only or not (BLOCK_DEVICES / mount.device).exists()


def prepare_internal_storage(expected_mount_id: str) -> None:
  mount = media_mount()
  if mount is not None:
    if mount.mount_id != expected_mount_id or not NVME_DEVICE.fullmatch(mount.source) or not nvme_failed(mount):
      raise ValueError("the failed NVMe mount changed")
    subprocess.run(["sudo", "-n", "umount", "--internal-only", "--lazy", "--", str(MEDIA)], check=True, timeout=5)

  internal_device = MEDIA.parent.stat().st_dev
  media = MEDIA.lstat()
  if media_mount() is not None or not stat.S_ISDIR(media.st_mode) or media.st_dev != internal_device:
    raise ValueError("/data/media did not resolve to internal storage")

  if media.st_uid != os.getuid():
    subprocess.run(["sudo", "-n", "chown", "--no-dereference", "--", f"{os.getuid()}:{os.getgid()}", str(MEDIA)],
                   check=True, timeout=5)

  recording_root = MEDIA
  for component in ("0", "realdata"):
    recording_root /= component
    recording_root.mkdir(exist_ok=True)
    info = recording_root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_dev != internal_device:
      raise ValueError("recording path is outside internal storage")

  with tempfile.TemporaryFile(dir=recording_root) as probe:
    probe.write(b"0")
    probe.flush()
    os.fsync(probe.fileno())
  if media_mount() is not None:
    raise ValueError("the recording mount changed during the write check")


class NvmeFallback:
  def __init__(self):
    self.observed: Mount | None = None
    self.worker: subprocess.Popen[bytes] | None = None
    self.attempted = False
    self.next_check = 0.0
    self.restart = {}
    self.kill_at = 0.0

  def close(self, cloudlog) -> None:
    if self.worker is None:
      return
    self.worker.kill()
    try:
      self.worker.wait(timeout=1)
    except subprocess.TimeoutExpired:
      cloudlog.error("C3 NVMe fallback worker did not exit")

  def update(self, processes, cloudlog) -> None:
    now = time.monotonic()
    if self.worker is not None and (status := self.worker.poll()) is not None:
      self.worker = None
      if status == 0:
        cloudlog.warning("C3 NVMe failed; internal recording storage is writable")
        self.restart = {name: processes[name].proc for name in STORAGE_PROCESSES if processes[name].proc is not None}
        self.kill_at = now + 5
        for name in self.restart:
          processes[name].signal(signal.SIGINT)
      else:
        cloudlog.error(f"C3 NVMe fallback failed: worker exited with status {status}")

    for name, child in list(self.restart.items()):
      process = processes[name]
      if process.proc is not child:
        del self.restart[name]
      elif child.exitcode is not None:
        child.join()
        process.stop(block=False)
        del self.restart[name]
      elif now >= self.kill_at:
        process.signal(signal.SIGKILL)
    if self.restart and now >= self.kill_at:
      self.kill_at = float("inf")

    if self.attempted or now < self.next_check:
      return
    self.next_check = now + 1
    try:
      mount = media_mount()
      if mount is not None:
        self.observed = mount if NVME_DEVICE.fullmatch(mount.source) else None
      if self.observed is None or (mount is not None and not nvme_failed(mount)):
        return
      self.attempted = True
      self.worker = subprocess.Popen([sys.executable, "-m", __name__, self.observed.mount_id])
    except (OSError, ValueError) as error:
      cloudlog.error(f"C3 NVMe fallback mount check failed: {error}")


if __name__ == "__main__":
  prepare_internal_storage(sys.argv[1])
