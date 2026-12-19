"""Actual CEM host/consumer/caller; controlled settings-worker interleaving."""
from dataclasses import replace
import unittest

from openpilot.starpilot.conditional_mode.runtime_settings import REFRESH_NS
from openpilot.starpilot.conditional_mode.tests import test_status_consumer as fixture


class TestSettingsClockRace(unittest.TestCase):
  def setUp(self):
    self.source = fixture.TestModeTransport(methodName='runTest')
    self.source.setUp()
    self.addCleanup(self.source.doCleanups)

  def test_captured_verification_cannot_borrow_newer_expiry(self):
    old = self.source.owner.current
    self.assertIsNotNone(old)
    assert old is not None
    now = old.verified_mono_ns + REFRESH_NS + 1
    self.source.owner.refresh(now + 1_000_000, force=True)
    self.assertFalse(self.source.owner.affirm(old, now_mono_ns=now))

  def test_snapshot_source_fields_cannot_be_forged(self):
    old = self.source.owner.current
    self.assertIsNotNone(old)
    assert old is not None
    self.assertFalse(self.source.owner.affirm(replace(old, experimental_raw=b'1'), now_mono_ns=old.verified_mono_ns))
