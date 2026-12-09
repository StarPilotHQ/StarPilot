import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from openpilot.starpilot.galaxy.device_identity import DeviceIdentity, IDENTITY


class DeviceIdentityTest(unittest.TestCase):
  def setUp(self):
    self.temp = tempfile.TemporaryDirectory()
    self.addCleanup(self.temp.cleanup)
    self.root = Path(self.temp.name) / 'galaxy'
    self.store = DeviceIdentity(self.root)

  def test_identity_is_created_once_and_survives_restart(self):
    value = self.store.value()
    assert value is not None
    self.assertIsNotNone(IDENTITY.fullmatch(value))
    self.assertEqual(self.store.value(), value)
    self.assertEqual(DeviceIdentity(self.root).value(), value)
    self.assertEqual((self.root / self.store.FILE).stat().st_mode & 0o777, 0o600)
    self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
    self.assertEqual(list(self.root.iterdir()), [self.root / self.store.FILE])
    self.assertNotEqual(DeviceIdentity(Path(self.temp.name) / 'other').value(), value)

  def test_does_not_touch_pairing_or_name(self):
    self.root.mkdir(mode=0o700)
    for name in ('remote-v1.json', 'device-name.json'):
      (self.root / name).write_bytes(b'unchanged')
    self.store.value()
    for name in ('remote-v1.json', 'device-name.json'):
      self.assertEqual((self.root / name).read_bytes(), b'unchanged')

  def test_concurrent_first_use_agrees(self):
    self.root.mkdir(mode=0o700)
    values = []
    workers = [threading.Thread(target=lambda: values.append(DeviceIdentity(self.root).value())) for _ in range(16)]
    for worker in workers:
      worker.start()
    for worker in workers:
      worker.join()
    self.assertEqual(len(set(values)), 1)
    self.assertIsNotNone(values[0])
    self.assertEqual(list(self.root.iterdir()), [self.root / self.store.FILE])

  def test_unsafe_or_invalid_storage_reports_no_identity_and_is_not_replaced(self):
    value = self.store.value()
    assert value is not None
    path = self.root / self.store.FILE
    for content in ('{"version":1,"device":"short"}', '{"version":2,"device":"' + value + '"}',
                    '{"version":1,"device":"' + value + '","extra":true}', 'not json', '[]'):
      with self.subTest(content=content):
        path.write_text(content)
        os.chmod(path, 0o600)
        self.assertIsNone(DeviceIdentity(self.root).value())
        self.assertEqual(path.read_text(), content)
    path.unlink()
    target = self.root / 'unrelated'
    target.write_text('{"version":1,"device":"' + value + '"}')
    os.chmod(target, 0o600)
    path.symlink_to(target)
    self.assertIsNone(DeviceIdentity(self.root).value())
    path.unlink()
    target.unlink()
    os.chmod(self.root, 0o755)
    self.assertIsNone(DeviceIdentity(self.root).value())
    self.assertEqual(list(self.root.iterdir()), [])
    os.chmod(self.root, 0o700)
    self.assertIsNotNone(DeviceIdentity(self.root).value())

  def test_failed_write_leaves_nothing_behind_and_recovers(self):
    with patch('openpilot.starpilot.galaxy.device_identity.os.link', side_effect=OSError('disk full')):
      self.assertIsNone(self.store.value())
    self.assertEqual(list(self.root.iterdir()), [])
    self.assertIsNotNone(self.store.value())


if __name__ == '__main__':
  unittest.main()
