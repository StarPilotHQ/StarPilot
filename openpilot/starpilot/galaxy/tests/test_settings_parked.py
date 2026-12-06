from pathlib import Path
from types import SimpleNamespace
import unittest

from openpilot.starpilot.galaxy.settings import AuthorityContext
from openpilot.starpilot.galaxy.tests.test_settings import SettingsGatewayFixture


class ParkedClearanceSettingsTest(SettingsGatewayFixture):
  def test_parked_clearance_needs_radar_and_master_switch(self):
    def row(label):
      page = self.page("lane")
      index = next(i for i, item in enumerate(page["rows"]) if item["label"] == label)
      return page, index, page["rows"][index]
    self.assertFalse(row("Parked car clearance")[2]["available"])
    cp = SimpleNamespace(**vars(self.context.value.cp), radarUnavailable=False)
    self.context.value = AuthorityContext(True, cp, b"radar")
    page, index, toggle = row("Parked car clearance")
    self.assertTrue(toggle["available"])
    self.assertEqual(toggle["value"], "Off")
    self.assertFalse(row("Parked car target gap")[2]["available"])
    intent = self.gateway.preview(page["view"], index, 0, self.session, self.generation, value="On")
    self.assertTrue(self.gateway.confirm(intent["intent"], self.session, self.generation))
    self.assertEqual(Path(self.params.get_param_path("ParkedClearance")).read_bytes(), b"1")
    page, index, gap = row("Parked car target gap")
    self.assertTrue(gap["available"])
    self.assertEqual((gap["value"], gap["minimum"], gap["maximum"], gap["unit"]), ("1.5", 1.0, 2.5, "m"))
    intent = self.gateway.preview(page["view"], index, 0, self.session, self.generation, value=1.8)
    self.assertTrue(self.gateway.confirm(intent["intent"], self.session, self.generation))
    self.assertEqual(Path(self.params.get_param_path("ParkedClearanceGap")).read_bytes(), b"1.8")
    from openpilot.starpilot.lateral.parked_runtime import ParkedSettings, read_settings
    self.assertEqual(read_settings(self.params), ParkedSettings(True, 1.8))
    page, index, shift = row("Parked car max shift")
    self.assertEqual((shift["value"], shift["minimum"], shift["maximum"], shift["unit"]), ("0.3", 0.1, 0.8, "m"))
    intent = self.gateway.preview(page["view"], index, 0, self.session, self.generation, value=0.45)
    self.assertTrue(self.gateway.confirm(intent["intent"], self.session, self.generation))
    self.assertEqual(read_settings(self.params), ParkedSettings(True, 1.8, 0.45))


if __name__ == "__main__":
  unittest.main()
