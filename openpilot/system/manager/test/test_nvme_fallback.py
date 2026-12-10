import os
import signal
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from openpilot.system.manager import nvme_fallback as fallback


class TestNvmeFallback(unittest.TestCase):
  def setUp(self):
    directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
    self.media = directory / "media"
    self.media.mkdir()
    self.mountinfo = directory / "mountinfo"
    self.mountinfo.touch()
    self.block_devices = directory / "block"
    self.block_devices.mkdir()
    (self.block_devices / "259:0").touch()
    self.enterContext(patch.multiple(fallback, MEDIA=self.media, MOUNTINFO=self.mountinfo, BLOCK_DEVICES=self.block_devices))

  def mount(self, source="/dev/nvme0n1", options="rw", mount_id=40):
    self.mountinfo.write_text(f"{mount_id} 26 259:0 / {self.media} {options} - ext4 {source} rw\n")

  def test_healthy_or_non_nvme_is_left_alone(self):
    spawn = self.enterContext(patch.object(fallback.subprocess, "Popen"))
    for source, options in (("/dev/nvme0n1", "rw"), ("/dev/sda", "ro"), ("tmpfs", "ro")):
      self.mount(source, options)
      fallback.NvmeFallback().update({}, Mock())
    self.mountinfo.write_text("")
    fallback.NvmeFallback().update({}, Mock())
    spawn.assert_not_called()

  def test_read_only_nvme_detaches_and_validates_a_recording_write(self):
    self.mount(options="ro")
    keep = self.media / "existing-recording"
    keep.write_bytes(b"preserve")
    with patch.object(fallback.subprocess, "run", side_effect=lambda *a, **kw: self.mountinfo.write_text("")) as run:
      fallback.prepare_internal_storage("40")
    run.assert_called_once_with(["sudo", "-n", "umount", "--internal-only", "--lazy", "--", str(self.media)], check=True, timeout=5)
    self.assertEqual(keep.read_bytes(), b"preserve")
    self.assertEqual(list((self.media / "0" / "realdata").iterdir()), [])

  def test_replacement_or_stacked_mount_is_never_detached(self):
    with patch.object(fallback.subprocess, "run") as run:
      self.mount(options="ro", mount_id=41)
      with self.assertRaises(ValueError):
        fallback.prepare_internal_storage("40")
      mount_line = self.mountinfo.read_text()
      self.mountinfo.write_text(mount_line + mount_line)
      with self.assertRaises(ValueError):
        fallback.prepare_internal_storage("40")
    run.assert_not_called()

  def test_rejects_redirected_recording_directory(self):
    outside = self.media.parent / "outside"
    outside.mkdir()
    os.symlink(outside, self.media / "0")
    with self.assertRaises((OSError, ValueError)):
      fallback.prepare_internal_storage("40")
    self.assertEqual(list(outside.iterdir()), [])

  def test_services_restart_once_after_storage_is_ready(self):
    self.mount(options="ro")
    recovery = fallback.NvmeFallback()
    services = {name: Mock() for name in fallback.STORAGE_PROCESSES}
    for process in services.values():
      process.proc.exitcode = None
    with patch.object(fallback.subprocess, "Popen") as spawn:
      worker = spawn.return_value
      worker.poll.return_value = None
      recovery.update(services, Mock())
      recovery.update(services, Mock())
      for process in services.values():
        process.signal.assert_not_called()
      worker.poll.return_value = 0
      recovery.update(services, Mock())
      for process in services.values():
        process.signal.assert_called_once_with(signal.SIGINT)
        process.proc.exitcode = 0
      recovery.update(services, Mock())
      recovery.update(services, Mock())
      for process in services.values():
        process.proc.join.assert_called_once()
        process.stop.assert_called_once_with(block=False)
      spawn.assert_called_once()

  def test_failed_worker_keeps_service_state(self):
    self.mount(options="ro")
    recovery = fallback.NvmeFallback()
    services = {name: Mock() for name in fallback.STORAGE_PROCESSES}
    log = Mock()
    with patch.object(fallback.subprocess, "Popen") as spawn:
      spawn.return_value.poll.return_value = 1
      recovery.update(services, log)
      recovery.update(services, log)
    for process in services.values():
      process.signal.assert_not_called()
      process.stop.assert_not_called()
    log.error.assert_called_once()

  def test_disappearance_triggers_fallback_after_observing_nvme(self):
    self.mount()
    recovery = fallback.NvmeFallback()
    with patch.object(fallback.subprocess, "Popen") as spawn:
      recovery.update({}, Mock())
      spawn.assert_not_called()
      self.mountinfo.write_text("")
      recovery.next_check = 0
      recovery.update({}, Mock())
      spawn.assert_called_once()
