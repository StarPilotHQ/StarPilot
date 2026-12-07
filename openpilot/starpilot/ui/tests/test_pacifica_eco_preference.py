import unittest

from opendbc.car import gen_empty_fingerprint
from opendbc.car.chrysler.interface import CarInterface
from opendbc.car.chrysler.values import CAR
from openpilot.common.params import Params
from openpilot.common.prefix import OpenpilotPrefix
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner, SettingRequest
from openpilot.starpilot.vehicle_preferences import VehicleStartupPreferences


class TestPacificaEcoPreference(unittest.TestCase):
  def _owner(self, candidate):
    cp = CarInterface.get_params(candidate, gen_empty_fingerprint(), [], False, False, False).as_reader()
    saved = Params()
    saved.put("CarParamsPersistent", cp.to_bytes(), block=True)
    return saved, FeatureSettingsOwner(saved)

  def test_row_scoped_to_pacifica_hybrid_and_commits_valid_values(self):
    with OpenpilotPrefix():
      saved, owner = self._owner(CAR.CHRYSLER_PACIFICA_2019_HYBRID)
      rows = [r for r in owner.snapshot("vehicle", parked=True, system_long=False, lateral_context=True, metric=False).rows
              if r.key == "PacificaHybridEcoMaxFutureSpeed"]
      self.assertEqual(len(rows), 1)
      row = rows[0]
      self.assertEqual(row.value, "Off")
      self.assertEqual(row.options, ("Off", "2 mph", "3 mph", "4 mph", "5 mph", "6 mph", "7 mph"))

      ok = owner.apply(SettingRequest(
        key="PacificaHybridEcoMaxFutureSpeed",
        value="4 mph",
        expected=row.raw,
        confirmation=True,
        capability=row.capability,
        vehicle_fingerprint=row.vehicle_fingerprint,
      ))
      self.assertTrue(ok)
      prefs = VehicleStartupPreferences.from_params(saved)
      self.assertEqual(prefs.pacifica_hybrid_eco_mph, 4)

      # Invalid value rejected
      self.assertFalse(owner.apply(SettingRequest(
        key="PacificaHybridEcoMaxFutureSpeed",
        value="9 mph",
        expected=b"4",
        confirmation=True,
        capability=row.capability,
        vehicle_fingerprint=row.vehicle_fingerprint,
      )))

  def test_row_hidden_for_non_hybrid(self):
    with OpenpilotPrefix():
      _, owner = self._owner(CAR.CHRYSLER_PACIFICA_2020)
      rows = [r for r in owner.snapshot("vehicle", parked=True, system_long=False, lateral_context=True, metric=False).rows
              if r.key == "PacificaHybridEcoMaxFutureSpeed"]
      self.assertEqual(rows, [])


if __name__ == "__main__":
  unittest.main()
