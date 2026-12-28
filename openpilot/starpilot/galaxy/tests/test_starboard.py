import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from openpilot.starpilot import zerog as runtime
from openpilot.starpilot.galaxy import zerog as zg, starboard
from openpilot.starpilot.ui.onroad_customization import default_document, validate_document


class TestStarBoard(TestCase):
  def setUp(self):
    tmp = TemporaryDirectory()
    self.addCleanup(tmp.cleanup)
    self.root = Path(tmp.name)
    self.parked = True
    self.page = zg.manage(None, lambda: True, lambda: None, self.root)
    self.source = next(s for s in self.page["sources"] if s["project"] == "firestar5683/ZeroG")
    self.pkg = zg.lookup(self.source["packages"], "starboard")
    self.board = self.pkg["starboard"]
    self.styles = self.board["styles"]
    self.first = {k: v for k, v in self.styles[0].items() if k != "name"}
    self.raw = (json.dumps(self.first, indent=2, sort_keys=True) + "\n").encode()

  def call(self, action, **fields):
    data = {"action": action, "source": self.source["id"], "id": self.pkg["id"], "revision": self.page["revision"],
            "trust": f'github.com/{self.source["project"]}@{self.source["commit"]}#starboard', **fields}
    self.page = zg.manage(data, lambda: self.parked, lambda: None, self.root, fetch=lambda *_: self.raw)

  def test_installed_styles_preserve_original_and_follow_safe_mode(self):
    self.assertTrue(self.pkg["trusted"])
    self.call("install")
    original = default_document()
    original["roadColors"]["large"]["leadMarker"] = "#F0F0F0FF"
    saved = deepcopy(original)
    for style in self.styles:
      self.call("setting", key="sbStyle", value=style["name"])
      result = runtime.themed(original, self.root)
      self.assertEqual(result["palette"], style["palette"])
      self.assertEqual(self.page["accent"], style["palette"]["cardBorder"][:7])
      for profile in ("compact", "large"):
        self.assertEqual(result["roadColors"][profile]["path"], style["roadColors"][profile]["path"])
      self.assertEqual(result["roadColors"]["large"]["leadMarker"], "#F0F0F0FF")
      self.assertEqual(result["layouts"], saved["layouts"])
      self.assertEqual(validate_document(result), result)
      self.assertEqual(saved, original)
    self.call("setting", key="sbRoad", value=self.styles[0]["name"])
    self.call("setting", key="sbGalaxy", value=starboard.INHERIT)
    self.assertIsNone(self.page["accent"])
    self.call("setting", key="sbWidgets", value=starboard.INHERIT)
    mixed = runtime.themed(original, self.root)
    self.assertEqual(mixed["roadColors"]["compact"], self.first["roadColors"]["compact"])
    self.assertEqual(mixed["palette"], self.styles[-1]["palette"])
    self.assertEqual(mixed["widgetColors"], saved["widgetColors"])
    self.call("disable")
    self.assertEqual(runtime.themed(original, self.root), saved)
    self.call("enable")
    self.assertEqual(runtime.themed(original, self.root), mixed)
    runtime.request_safe_mode(self.root)
    self.assertEqual(runtime.themed(original, self.root), saved)
    self.page = zg.manage(None, lambda: True, lambda: None, self.root)
    self.call("leaveSafeMode")
    self.assertFalse(self.page["installed"][0]["enabled"])
    self.call("uninstall")
    self.assertFalse(runtime.active(self.root))

  def test_multiple_layers_have_deterministic_order(self):
    def item(priority, i):
      return dict(self.pkg, assets={"theme.json": self.first}, enabled=True, settingValues={"sbPriority": priority, "sbStyle": self.styles[i]["name"]})
    for priorities, winner in [((9, 3), 0), ((2, 7), 1), ((5, 5), 1)]:
      a, b = [item(priority, i) for i, priority in enumerate(priorities)]
      result = zg.resolve([a, b])
      self.assertEqual([layer["palette"] for layer in result["starboard"] if "palette" in layer][-1], self.styles[winner]["palette"])
    a["enabled"] = False
    self.assertEqual(zg.resolve([a, b]), zg.resolve([b]))

  def test_untrusted_or_damaged_payload_and_wrong_settings_leave_state_intact(self):
    with self.assertRaises(zg.Invalid):
      self.call("install", trust="different")
    original = self.raw
    self.raw = b"{}"
    with self.assertRaises(zg.Invalid):
      self.call("install")
    self.raw = original
    self.call("install")
    saved = (self.root / "state.json").read_bytes()
    for key, value in [("sbStyle", "missing"), ("sbPriority", 11), ("sbRoad", {}), ("isEngaged", True)]:
      with self.assertRaises(zg.Invalid):
        self.call("setting", key=key, value=value)
    self.parked = False
    with self.assertRaises(zg.Invalid):
      self.call("disable")
    self.assertEqual(saved, (self.root / "state.json").read_bytes())

  def test_reject_bad_style_and_forbidden_overrides(self):
    for changes in [{"layouts": {}}, {"path": "attack"}, {"palette": {}}, {"name": starboard.INHERIT},
                    {"name": self.styles[1]["name"]}, {"roadColors": {"large": {"pathMode": "bad"}}}]:
      board = deepcopy(self.board)
      board["styles"][0].update(changes)
      with self.assertRaises(ValueError):
        starboard.validate(board)

  def test_c4_home_toggle_is_opt_in_and_respects_priority_and_safe_mode(self):
    self.call("install")
    self.assertFalse(runtime.active(self.root).get("starboardC4Home", False))
    self.call("setting", key="sbHome", value=True)
    self.assertTrue(runtime.active(self.root).get("starboardC4Home"))
    self.call("setting", key="sbHome", value=False)
    self.assertFalse(runtime.active(self.root).get("starboardC4Home"))
    self.call("setting", key="sbHome", value=True)
    runtime.request_safe_mode(self.root)
    self.assertFalse(runtime.active(self.root).get("starboardC4Home", False))

    def item(priority, home):
      return dict(self.pkg, assets={"theme.json": self.first}, enabled=True,
                  settingValues={"sbPriority": priority, "sbStyle": self.styles[0]["name"], "sbHome": home})

    self.assertTrue(zg.resolve([item(3, False), item(7, True)])["starboardC4Home"])
    self.assertFalse(zg.resolve([item(9, False), item(4, True)])["starboardC4Home"])
