import os
import stat
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from openpilot.starpilot.ground_control_trial import trial_updates_allowed


class GroundControlTest(unittest.TestCase):
  def test_ordinary_boot(self):
    with patch.dict(os.environ, {}, clear=True):
      self.assertTrue(trial_updates_allowed())

  def test_wait_for_supervisor(self):
    with patch.dict(os.environ, GROUND_CONTROL_TRIAL_SOCKET="/run/ground-control-trial/trial-test/ui.sock"):
      with patch("os.stat", side_effect=FileNotFoundError):
        self.assertFalse(trial_updates_allowed())
      for uid, mode, expected in ((0, stat.S_IFREG | 0o600, True), (1000, stat.S_IFREG, False),
                                  (0, stat.S_IFLNK, False), (0, stat.S_IFREG | 0o622, False)):
        with patch("os.stat", return_value=SimpleNamespace(st_uid=uid, st_mode=mode)) as check:
          self.assertEqual(trial_updates_allowed(), expected)
          check.assert_called_once_with("/run/ground-control-trial/trial-test/complete", follow_symlinks=False)
