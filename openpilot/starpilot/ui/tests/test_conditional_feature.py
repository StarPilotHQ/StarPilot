"""Disposable Params and real shared-owner conditional editor requests."""


from pathlib import Path
import os
import tempfile
import unittest

from openpilot.common.params import Params
from opendbc.car.car_helpers import interfaces
from opendbc.car.hyundai.values import CAR, HyundaiFlags
from openpilot.starpilot.conditional_mode.button_actions import MEDIA_KEYS
from openpilot.starpilot.ui.wheel_feature import PREFIX as BUTTON_PREFIX
from openpilot.starpilot.conditional_mode.preferences import decode_preferences
from openpilot.starpilot.conditional_mode.actions import commit, stock_document
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
from openpilot.starpilot.ui.feature_settings_state import FeaturePage, FeatureRow, FeatureSettingsRequest, row_change


def required_change(row: FeatureRow, direction: int = 1) -> FeatureSettingsRequest:
  request = row_change(row, direction)
  assert request is not None
  return request


class ConditionalFeatureTests(unittest.TestCase):
  def setUp(self):
    temporary = tempfile.TemporaryDirectory()
    self.addCleanup(temporary.cleanup)
    self.params = Params(temporary.name)
    self.parked = True
    from opendbc.car.honda.values import CAR as HONDA
    self.cp = interfaces[HONDA.HONDA_CIVIC_BOSCH].get_non_essential_params(HONDA.HONDA_CIVIC_BOSCH)
    self.cp.openpilotLongitudinalControl = True
    self.cp.carVin = "VIN1"
    self.owner = FeatureSettingsOwner(self.params, lambda group: self.parked and group in
                                      ("preferences", "parked_preferences"),
                                      vehicle_fingerprint=lambda: getattr(self.cp, "carFingerprint", None),
                                      vehicle_params=lambda: self.cp)

  def test_supported_wheel_assignment_can_change_during_drive_but_rechecks_sources(self):
    cp = interfaces[CAR.HYUNDAI_IONIQ_6].get_non_essential_params(CAR.HYUNDAI_IONIQ_6)
    cp.flags = int(cp.flags | HyundaiFlags.CANFD_LKA_STEER_MSG)
    cp.openpilotLongitudinalControl = True
    self.cp = cp
    self.parked = False
    self.owner.authority = lambda group: group == "preferences"
    row = self.row(BUTTON_PREFIX + MEDIA_KEYS[0])
    self.assertTrue(row.available)
    request = required_change(row)
    self.assertTrue(self.owner.apply(request))
    self.assertFalse(self.owner.apply(request))
    other = required_change(self.row(BUTTON_PREFIX + MEDIA_KEYS[1]))
    cp.flags = int(cp.flags & ~HyundaiFlags.CANFD_LKA_STEER_MSG)
    self.assertFalse(self.owner.apply(other))

  def rows(self, page=FeaturePage.PROFILES):
    return self.owner.snapshot(page, parked=self.parked, system_long=True,
                               lateral_context=False, metric=False).rows

  def row(self, key, page=FeaturePage.PROFILES):
    return next(row for row in self.rows(FeaturePage.WHEEL if key.startswith(BUTTON_PREFIX) else page) if row.key == key)

  def test_six_ioniq_media_rows_and_exact_source_guards(self):
    cp = interfaces[CAR.HYUNDAI_IONIQ_6].get_non_essential_params(CAR.HYUNDAI_IONIQ_6)
    cp.flags = int(cp.flags | HyundaiFlags.CANFD_LKA_STEER_MSG)
    cp.openpilotLongitudinalControl = True
    self.cp = cp
    rows = [self.row(BUTTON_PREFIX + key) for key in MEDIA_KEYS]
    self.assertTrue(all(row.available and row.value == "Off" for row in rows))
    first = rows[0]
    request = required_change(first)
    self.parked = False
    self.assertFalse(self.owner.apply(request))
    self.parked = True
    self.params.put(MEDIA_KEYS[0], 5, block=True)
    self.assertFalse(self.owner.apply(request))
    row = self.row(first.key)
    self.assertEqual(row.value, "Off")
    self.assertNotIn("Experimental override", row.choices)
    self.assertTrue(self.owner.apply(required_change(row)))
    self.assertEqual(self.params.get(MEDIA_KEYS[0]), 1)
    self.cp = None
    self.assertFalse(any(row.key.startswith(BUTTON_PREFIX) for row in self.rows(FeaturePage.WHEEL)))

  def test_captured_wheel_request_stays_vehicle_bound_with_generic_preferences(self):
    cp = interfaces[CAR.HYUNDAI_IONIQ_6].get_non_essential_params(CAR.HYUNDAI_IONIQ_6)
    cp.flags = int(cp.flags | HyundaiFlags.CANFD_LKA_STEER_MSG)
    cp.openpilotLongitudinalControl = True
    self.cp = cp
    request = required_change(self.row(BUTTON_PREFIX + MEDIA_KEYS[0]))
    destination = Path(self.params.get_param_path(MEDIA_KEYS[0]))
    for replacement in (None, interfaces["HONDA_CIVIC_BOSCH"].get_non_essential_params("HONDA_CIVIC_BOSCH")):
      self.cp = replacement
      self.assertTrue(self.parked)
      self.assertFalse(self.owner.apply(request))
      self.assertFalse(destination.exists())

  def test_corrupt_bytes_preserved_until_confirmed_reset(self):
    path = Path(self.params.get_param_path("ConditionalModeConfig"))
    path.write_bytes(b'{"version":2}')
    self.assertFalse(any(row.key == "conditional:mode" for row in self.rows(FeaturePage.WHEEL)))
    reset = self.row("conditional:reset")
    self.assertFalse(self.owner.apply(FeatureSettingsRequest(reset.key, reset.source, "confirm",
                                                            vehicle_fingerprint=reset.vehicle_fingerprint,
                                                            capability=reset.capability, dependencies=reset.dependencies)))
    self.assertEqual(path.read_bytes(), b'{"version":2}')
    request = FeatureSettingsRequest(reset.key, reset.source, "confirm", confirmation=True,
                                     vehicle_fingerprint=reset.vehicle_fingerprint, capability=reset.capability,
                                     dependencies=reset.dependencies)
    self.parked = False
    self.assertFalse(self.owner.apply(request))
    self.parked = True
    self.assertTrue(self.owner.apply(request))
    self.assertEqual(decode_preferences(path.read_bytes()).mode.value, "stock")

  def test_oversized_document_never_repaired_by_render(self):
    path = Path(self.params.get_param_path("ConditionalModeConfig"))
    path.write_bytes(b'x' * 4097)
    self.assertFalse(any(row.key == "conditional:reset" for row in self.rows(FeaturePage.WHEEL)))
    self.assertEqual(path.read_bytes(), b'x' * 4097)

  def test_nonregular_document_does_not_block_or_offer_repair(self):
    path = Path(self.params.get_param_path("ConditionalModeConfig"))
    os.mkfifo(path)
    self.assertFalse(any(row.key == "conditional:reset" for row in self.rows(FeaturePage.WHEEL)))
    path.unlink()
    outside = path.parent.parent / "outside-conditional"
    outside.write_bytes(b'{"version":2}')
    path.symlink_to(outside)
    self.assertFalse(any(row.key == "conditional:reset" for row in self.rows(FeaturePage.WHEEL)))
    self.assertEqual(outside.read_bytes(), b'{"version":2}')

  def test_final_locked_guard_rejects_new_editor_bytes_and_revoked_authority(self):
    path = Path(self.params.get_param_path("ConditionalModeConfig"))
    calls = 0
    def changed_source():
      nonlocal calls
      calls += 1
      if calls == 2:
        path.write_bytes(b'other editor')
      return True
    result = commit(self.params, stock_document(), None, None, changed_source)
    self.assertFalse(result.committed)
    self.assertEqual(path.read_bytes(), b'other editor')
    path.unlink()
    calls = 0
    def revoked():
      nonlocal calls
      calls += 1
      return calls == 1
    self.assertFalse(commit(self.params, stock_document(), None, None, revoked).committed)
    self.assertFalse(path.exists())

if __name__ == "__main__":
  unittest.main()
