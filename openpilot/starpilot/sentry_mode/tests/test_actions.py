"""Exact-source saved motion edits use disposable native Params only."""

import fcntl
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from openpilot.common.test import require_value
from openpilot.common.params import Params
from openpilot.starpilot.sentry_mode.actions import commit
from openpilot.starpilot.sentry_mode.policy import Settings
from openpilot.starpilot.sentry_mode.preferences import KEY, MAX_BYTES, MAX_QUIET_WIFI, Preferences, decode, encode
from openpilot.starpilot.ui.feature_settings_state import FeatureSettingsRequest
from openpilot.starpilot.ui.sentry_owner import (
  BUMP_LEVELS, COOLDOWN, ENABLED, LIVE, RESET, SENSITIVITY, SENSITIVITY_LEVELS, WARNING, WIFI, SentryOwner, sensitivity_level,
)


class SentryActionsTest(unittest.TestCase):
  def setUp(self):
    temporary = tempfile.TemporaryDirectory()
    self.addCleanup(temporary.cleanup)
    self.params = Params(temporary.name)
    self.path = Path(self.params.get_param_path(KEY))

  def test_absent_defaults_and_confirmed_edit(self):
    owner = SentryOwner(self.params, lambda: True)
    Path(self.params.get_param_path("SentryModeEnabled")).write_bytes(b"1")
    state = owner.snapshot()
    self.assertFalse(self.path.exists())
    self.assertIn("Off: Motion monitoring is disabled", state.subtitle)
    self.assertEqual([row.value for row in state.rows], ["Off", "Off", "8", "1.0"])
    self.assertFalse(owner.apply(FeatureSettingsRequest(ENABLED, None, "On")))
    self.assertFalse(self.path.exists())
    self.assertTrue(owner.apply(FeatureSettingsRequest(ENABLED, None, "On", confirmation=True)))
    self.assertTrue(owner.last_write.committed and owner.last_write.verified)
    self.assertIn(b'"enabled":true', self.path.read_bytes())

  def test_live_requires_monitor_and_parked_confirmation(self):
    owner = SentryOwner(self.params, lambda: True)
    assert not owner.apply(FeatureSettingsRequest(LIVE, None, "On", confirmation=True))
    self.path.write_bytes(encode(Preferences(True)))
    old = self.path.read_bytes()
    assert not owner.apply(FeatureSettingsRequest(LIVE, old, "On"))
    assert owner.apply(FeatureSettingsRequest(LIVE, old, "On", confirmation=True))
    toggle = next(row for row in owner.snapshot().rows if row.key == LIVE)
    assert toggle.label == "Enhanced Sentry"
    assert toggle.value == "On"
    assert not owner.apply(FeatureSettingsRequest(LIVE, old, "Off", confirmation=True))
    assert owner.apply(FeatureSettingsRequest(LIVE, self.path.read_bytes(), "Off", confirmation=True))
    assert self.path.read_bytes() == old

  def test_alert_toggles_preserve_each_other(self):
    owner = SentryOwner(self.params, lambda: True)
    self.path.write_bytes(encode(Preferences(True, live=True)))
    for key, value in (("approach", "On"), ("linger", "On"), ("impact", "Off")):
      assert owner.apply(FeatureSettingsRequest("sentry:" + key, self.path.read_bytes(), value, confirmation=True))
    saved = require_value(decode(self.path.read_bytes()))
    assert saved.approach and saved.linger and not saved.impact
    rows = {row.key: row.value for row in owner.snapshot().rows}
    assert rows["sentry:approach"] == rows["sentry:linger"] == "On"
    assert rows["sentry:impact"] == "Off"

  def test_live_status_does_not_change_edit_sources_and_parked_loss_hides_armed(self):
    self.path.write_bytes(encode(Preferences(True)))
    status = mock.Mock()
    status.runtime_snapshot.return_value = ("Arming · 82s", "Fresh evidence")
    owner = SentryOwner(self.params, lambda: True, status=status)
    before = owner.snapshot()
    saved = status.runtime_snapshot.call_args.args[0]
    self.assertTrue(saved.valid and saved.preferences.enabled)
    self.assertEqual(saved.raw, self.path.read_bytes())
    status.runtime_snapshot.return_value = ("Arming · 81s", "Fresh evidence")
    after = owner.snapshot()
    self.assertEqual(before.rows, after.rows)
    self.assertNotEqual(before.subtitle, after.subtitle)
    status.runtime_snapshot.return_value = ("Monitoring motion", "Fresh evidence")
    denied = SentryOwner(self.params, lambda: False, status=status).snapshot()
    self.assertIn("Not armed", denied.subtitle)
    self.assertNotIn("Monitoring motion", denied.subtitle)
    self.assertFalse(any(row.available for row in denied.rows))
    status.runtime_snapshot.return_value = ("Waiting for monitor", "The monitor has not responded recently")
    onroad = SentryOwner(self.params, lambda: False, status=status).snapshot()
    self.assertIn("Not armed: The car is on", onroad.subtitle)
    parked = SentryOwner(self.params, lambda: True, status=status).snapshot()
    self.assertIn("Waiting for monitor", parked.subtitle)

  def test_invalid_source_requires_explicit_reset_and_exact_bytes(self):
    owner = SentryOwner(self.params, lambda: True)
    self.path.write_bytes(b'{"version":2}')
    state = owner.snapshot()
    self.assertEqual([row.key for row in state.rows], ["", RESET])
    self.assertFalse(owner.apply(FeatureSettingsRequest(RESET, b'{"version":2}', "confirm")))
    self.path.write_bytes(b'{"version":3}')
    self.assertFalse(owner.apply(FeatureSettingsRequest(RESET, b'{"version":2}', "confirm", confirmation=True)))
    self.assertEqual(self.path.read_bytes(), b'{"version":3}')
    self.assertTrue(owner.apply(FeatureSettingsRequest(RESET, b'{"version":3}', "confirm", confirmation=True)))
    self.assertEqual(self.path.read_bytes(), encode(Preferences()))

  def test_unreadable_symlink_oversize_and_lock_contention_preserve_source(self):
    owner = SentryOwner(self.params, lambda: True)
    self.path.write_bytes(b'X' * (MAX_BYTES + 1))
    self.assertFalse(any(row.available for row in owner.snapshot().rows))
    self.assertFalse(owner.apply(FeatureSettingsRequest(RESET, b"", "confirm", confirmation=True)))
    self.assertEqual(self.path.read_bytes(), b'X' * (MAX_BYTES + 1))
    self.path.unlink()
    target = self.path.parent / 'elsewhere'
    target.write_bytes(b'{"version":2}')
    self.path.symlink_to(target)
    self.assertFalse(any(row.available for row in owner.snapshot().rows))
    self.path.unlink()
    lock = os.open(self.path.parent.parent / '.lock', os.O_CREAT | os.O_RDONLY, 0o775)
    try:
      fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
      self.assertFalse(commit(self.params, encode(Preferences(True)), None, lambda: True).committed)
    finally:
      os.close(lock)
    self.assertFalse(self.path.exists())

  def test_numeric_limits_and_final_parked_recheck(self):
    owner = SentryOwner(self.params, lambda: True)
    for bad in ("0", "11", "0.040", "7.5", "nan", "inf", ""):
      self.assertFalse(owner.apply(FeatureSettingsRequest(SENSITIVITY, None, bad, confirmation=True)))
    self.assertTrue(owner.apply(FeatureSettingsRequest(SENSITIVITY, None, "10", confirmation=True)))
    first = self.path.read_bytes()
    self.assertEqual(require_value(decode(first)).settings.sensitivity, 0.02)
    self.assertFalse(owner.apply(FeatureSettingsRequest(WARNING, first, "10.1", confirmation=True)))
    self.assertEqual(self.path.read_bytes(), first)
    self.assertTrue(owner.apply(FeatureSettingsRequest(WARNING, first, "10.0", confirmation=True)))
    self.assertEqual(require_value(decode(self.path.read_bytes())).settings.warning_time_seconds, 10.0)
    self.path.unlink()
    calls = 0
    def parked():
      nonlocal calls
      calls += 1
      return calls < 3
    self.assertFalse(commit(self.params, encode(Preferences(True)), None, parked).committed)
    self.assertFalse(self.path.exists())

  def test_sensitivity_levels_rise_with_sensitivity_and_keep_saved_values(self):
    self.assertEqual(sorted(SENSITIVITY_LEVELS, reverse=True), list(SENSITIVITY_LEVELS))
    self.assertEqual([sensitivity_level(value) for value in SENSITIVITY_LEVELS], list(range(1, 11)))
    self.assertEqual([sensitivity_level(value) for value in (0.005, 0.045, 1.0)], [10, 8, 1])
    raw = encode(Preferences(True, Settings(0.045)))
    self.path.write_bytes(raw)
    owner = SentryOwner(self.params, lambda: True)
    row = next(row for row in owner.snapshot().rows if row.key == SENSITIVITY)
    self.assertEqual((row.value, row.default_value), ("8", "8"))
    self.assertEqual(self.path.read_bytes(), raw)

  def test_bump_levels_keep_saved_values_and_reject_old_units(self):
    self.assertEqual([sensitivity_level(value, BUMP_LEVELS) for value in BUMP_LEVELS], list(range(1, 11)))
    raw = encode(Preferences(True, live=True, threshold=40))
    self.path.write_bytes(raw)
    owner = SentryOwner(self.params, lambda: True)
    row = next(row for row in owner.snapshot().rows if row.key == "sentry:threshold")
    self.assertEqual((row.label, row.value, row.default_value, row.minimum, row.maximum), ("Bump sensitivity", "4", "8", 1, 10))
    self.assertEqual(self.path.read_bytes(), raw)
    for bad in ("0", "11", "0.20", "7.5", "nan", ""):
      self.assertFalse(owner.apply(FeatureSettingsRequest("sentry:threshold", raw, bad, confirmation=True)))
    self.assertTrue(owner.apply(FeatureSettingsRequest("sentry:threshold", raw, "10", confirmation=True)))
    self.assertEqual(require_value(decode(self.path.read_bytes())).threshold, 10)

  def test_cooldown_and_wifi_work_without_enhanced_and_forget_removed_networks(self):
    names = {f"{index:08x}-0000-0000-0000-000000000000": f"Network {index}" for index in range(MAX_QUIET_WIFI + 1)}
    first, second, *rest = names
    owner = SentryOwner(self.params, lambda: True, networks=lambda: names)
    def save(key, value):
      raw = self.path.read_bytes() if self.path.exists() else None
      return owner.apply(FeatureSettingsRequest(key, raw, value, confirmation=True))
    self.assertFalse(save(COOLDOWN, "5") or save(WIFI + first, "On"))
    self.assertNotIn(COOLDOWN, [row.key for row in owner.snapshot().rows])
    self.path.write_bytes(encode(Preferences(True)))
    self.assertTrue(save(COOLDOWN, "5") and save(WIFI + first, "On") and save(WIFI + second, "On"))
    for key, bad in ((COOLDOWN, "61"), (COOLDOWN, "-1"), (COOLDOWN, "1.5"), (WIFI + first, "yes"), (WIFI + "unknown", "On")):
      self.assertFalse(save(key, bad))
    saved = require_value(decode(self.path.read_bytes()))
    self.assertEqual((saved.cooldown, saved.quiet_wifi), (5, (first, second)))
    rows = {row.key: row for row in owner.snapshot().rows}
    self.assertEqual((rows[WIFI + first].label, rows[WIFI + first].value), ("Pause on Network 0", "On"))
    self.assertEqual(rows[WIFI + rest[0]].value, "Off")
    del names[first]
    self.assertTrue(save(WIFI + second, "Off"))
    self.assertEqual(require_value(decode(self.path.read_bytes())).quiet_wifi, ())
    names[first] = "Network 0"
    chosen = list(names)
    self.assertTrue(all(save(WIFI + network, "On") for network in chosen[:MAX_QUIET_WIFI]))
    self.assertFalse(save(WIFI + chosen[-1], "On"))

  def test_largest_settings_fit(self):
    largest = Preferences(True, Settings(0.123456789, 9.123456789), True, True, True, False, True, True, True, 100, 120, 100, 85, 95, 100, 60, 60,
                          tuple(f"{index:08x}-0000-0000-0000-000000000000" for index in range(MAX_QUIET_WIFI)))
    self.assertEqual(decode(encode(largest)), largest)

  def test_bad_raw_and_post_replace_uncertainty(self):
    self.assertFalse(commit(self.params, b'{"version":9}', None, lambda: True).committed)
    raw = encode(Preferences(True))
    real_fsync = os.fsync
    calls = 0
    def uncertain(fd):
      nonlocal calls
      calls += 1
      if calls == 2:
        raise OSError('directory fsync unavailable')
      return real_fsync(fd)
    with mock.patch('openpilot.starpilot.saved_document.os.fsync', side_effect=uncertain):
      outcome = commit(self.params, raw, None, lambda: True)
    self.assertTrue(outcome.committed)
    self.assertFalse(outcome.verified)
    self.assertEqual(self.path.read_bytes(), raw)


if __name__ == '__main__':
  unittest.main()
