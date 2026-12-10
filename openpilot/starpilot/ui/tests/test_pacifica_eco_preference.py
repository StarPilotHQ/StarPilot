"""Saved Pacifica Hybrid ACC Eco setting reaches startup preferences and standard UI controls."""

from dataclasses import replace
import tempfile
import unittest

from opendbc.car import gen_empty_fingerprint
from opendbc.car.chrysler.interface import CarInterface
from opendbc.car.chrysler.values import CAR
from openpilot.common.params import Params, params_put
from openpilot.common.test import require_value
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
from openpilot.starpilot.ui.feature_settings_state import FeatureSettingsRequest, row_change, row_request
from openpilot.starpilot.vehicle_preferences import VehicleStartupPreferences


def get_raw(params, key):
  return read_saved(params, key, 16)[0]


def put_raw(params, key, value: bytes):
  assert params_put(params.p, params.check_key(key), value, len(value), True) == 0


class TestPacificaEcoPreference(unittest.TestCase):
  def _owner(self, directory, candidate, groups=None):
    saved = Params(directory)
    cp = CarInterface.get_params(candidate, gen_empty_fingerprint(), [], False, False, False)
    auth = {"vehicle": False, "parked_preferences": True} if groups is None else groups
    owner = FeatureSettingsOwner(
      saved,
      lambda group: auth.get(group, True),
      vehicle_fingerprint=lambda: cp.carFingerprint,
      vehicle_params=lambda: cp,
    )
    return saved, owner, auth

  def test_toggle_and_slider_scoped_to_pacifica_hybrid(self):
    for candidate in (CAR.CHRYSLER_PACIFICA_2018_HYBRID, CAR.CHRYSLER_PACIFICA_2019_HYBRID):
      with tempfile.TemporaryDirectory() as directory:
        saved, owner, auth = self._owner(directory, candidate)

        hub_pages = {r.page for r in owner.snapshot("hub", parked=True, system_long=False, lateral_context=True, metric=False).rows}
        self.assertIn("vehicle", hub_pages)

        rows = {r.key: r for r in owner.snapshot("vehicle", parked=True, system_long=False, lateral_context=True, metric=False).rows}
        self.assertIn("PacificaHybridEcoEnabled", rows)
        self.assertNotIn("PacificaHybridEcoMaxFutureSpeed", rows)
        toggle = rows["PacificaHybridEcoEnabled"]
        self.assertEqual((toggle.value, toggle.choices, toggle.default_value), ("Off", ("Off", "On"), "Off"))
        self.assertTrue(toggle.available)

        # Requires parked_preferences authority
        enable_req = replace(require_value(row_change(toggle)), confirmation=True)
        auth["parked_preferences"] = False
        self.assertFalse(owner.apply(enable_req))
        self.assertIsNone(get_raw(saved, "PacificaHybridEcoMaxFutureSpeed"))
        auth["parked_preferences"] = True
        self.assertFalse(owner.apply(replace(enable_req, key="PacificaHybridEcoMaxFutureSpeed", value="4")))

        # Enabling writes default 4 mph and reveals the numeric slider row (2..7 mph, step 1)
        self.assertTrue(owner.apply(enable_req))
        self.assertEqual(get_raw(saved, "PacificaHybridEcoMaxFutureSpeed"), b"4")
        self.assertEqual(VehicleStartupPreferences.read(saved, enabled=True).pacifica_hybrid_eco_mph, 4)

        rows = {r.key: r for r in owner.snapshot("vehicle", parked=True, system_long=False, lateral_context=True, metric=False).rows}
        self.assertEqual(rows["PacificaHybridEcoEnabled"].value, "On")
        slider = rows["PacificaHybridEcoMaxFutureSpeed"]
        self.assertEqual((slider.value, slider.step, slider.minimum, slider.maximum, slider.unit, slider.default_value),
                         ("4", 1.0, 2.0, 7.0, "mph", "4"))
        self.assertEqual(slider.presets, (("2", "2 mph"), ("4", "4 mph"), ("7", "7 mph")))
        self.assertTrue(slider.available)

        # Step up (+1 -> 5.0) and explicit integer commit (6)
        step_up = replace(require_value(row_change(slider, 1)), confirmation=True)
        self.assertTrue(owner.apply(step_up))
        self.assertEqual(get_raw(saved, "PacificaHybridEcoMaxFutureSpeed"), b"5")

        rows = {r.key: r for r in owner.snapshot("vehicle", parked=True, system_long=False, lateral_context=True, metric=False).rows}
        slider = rows["PacificaHybridEcoMaxFutureSpeed"]
        self.assertTrue(owner.apply(replace(row_request(slider, "6"), confirmation=True)))
        self.assertEqual(get_raw(saved, "PacificaHybridEcoMaxFutureSpeed"), b"6")

        # Out-of-range and non-integer values are rejected
        for bad in ("0", "1", "8", "3.5", "abc"):
          self.assertFalse(owner.apply(FeatureSettingsRequest(
            "PacificaHybridEcoMaxFutureSpeed", b"6", bad, confirmation=True,
            vehicle_fingerprint=slider.vehicle_fingerprint, capability=slider.capability,
          )))

        # Toggling off writes 0 and hides the slider row
        toggle_on = owner.snapshot("vehicle", parked=True, system_long=False, lateral_context=True, metric=False).rows
        toggle_row = next(r for r in toggle_on if r.key == "PacificaHybridEcoEnabled")
        self.assertTrue(owner.apply(replace(require_value(row_change(toggle_row)), confirmation=True)))
        self.assertEqual(get_raw(saved, "PacificaHybridEcoMaxFutureSpeed"), b"0")
        self.assertEqual(VehicleStartupPreferences.read(saved, enabled=True).pacifica_hybrid_eco_mph, 0)
        after_rows = {r.key for r in owner.snapshot("vehicle", parked=True, system_long=False, lateral_context=True, metric=False).rows}
        self.assertNotIn("PacificaHybridEcoMaxFutureSpeed", after_rows)

  def test_invalid_saved_value_offers_repair_to_off(self):
    with tempfile.TemporaryDirectory() as directory:
      saved, owner, _ = self._owner(directory, CAR.CHRYSLER_PACIFICA_2019_HYBRID)
      put_raw(saved, "PacificaHybridEcoMaxFutureSpeed", b"1")
      self.assertEqual(VehicleStartupPreferences.read(saved, enabled=True).pacifica_hybrid_eco_mph, 0)
      rows = {r.key: r for r in owner.snapshot("vehicle", parked=True, system_long=False, lateral_context=True, metric=False).rows}
      toggle = rows["PacificaHybridEcoEnabled"]
      self.assertEqual(toggle.repair_value, "Off")
      self.assertNotIn("PacificaHybridEcoMaxFutureSpeed", rows)
      self.assertTrue(owner.apply(replace(require_value(row_change(toggle)), confirmation=True)))
      self.assertEqual(get_raw(saved, "PacificaHybridEcoMaxFutureSpeed"), b"0")

  def test_hidden_for_non_hybrid_vehicles(self):
    for candidate in (CAR.CHRYSLER_PACIFICA_2018, CAR.CHRYSLER_PACIFICA_2020, CAR.JEEP_GRAND_CHEROKEE):
      with tempfile.TemporaryDirectory() as directory:
        _, owner, _ = self._owner(directory, candidate)
        rows = [r for r in owner.snapshot("vehicle", parked=True, system_long=False, lateral_context=True, metric=False).rows
                if r.key in ("PacificaHybridEcoEnabled", "PacificaHybridEcoMaxFutureSpeed")]
        self.assertEqual(rows, [])


if __name__ == "__main__":
  unittest.main()
