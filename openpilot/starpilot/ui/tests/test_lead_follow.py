"""The Actual/Target Lead Time widget: live time, target, color bands, and what reaches the screen."""

import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from openpilot.starpilot.ui.lead_follow import DEFAULT_FOLLOW_S, STOP_DISTANCE_M, FollowTargetReader, follow_state, follow_text, follow_time_s
from openpilot.starpilot.ui.onroad_customization import LEAD_GAP_WIDGET, default_document
from openpilot.starpilot.ui.runtime_snapshot import RuntimeSnapshotAdapter
from openpilot.starpilot.ui.shell import ShellMode
from openpilot.starpilot.ui.tests.test_runtime_snapshot import NOW, ui_fake


class FollowTimeTests(unittest.TestCase):
  def test_live_time_removes_the_planner_stop_margin(self):
    current = follow_time_s(STOP_DISTANCE_M + 30.0, 20.0)
    assert current is not None
    self.assertAlmostEqual(current, 1.5)
    self.assertEqual(follow_time_s(3.0, 20.0), 0.0)
    for distance, speed in ((30.0, 1.0), (0.0, 20.0), (float("nan"), 20.0), ("x", 20.0), (30.0, None)):
      self.assertIsNone(follow_time_s(distance, speed))

  def test_stop_margin_matches_the_planner(self):
    import ast
    from pathlib import Path
    source = Path(__file__).parents[3] / "selfdrive/controls/lib/longitudinal_mpc_lib/long_mpc.py"
    values = [node.value.value for node in ast.parse(source.read_text()).body if isinstance(node, ast.Assign) and
              isinstance(node.value, ast.Constant) and any(getattr(target, "id", "") == "STOP_DISTANCE" for target in node.targets)]
    self.assertEqual(values, [STOP_DISTANCE_M])

  def test_bands_are_seconds_from_the_target_as_displayed(self):
    for current, expected in ((1.6, "far"), (1.5, "target"), (1.3, "target"), (1.1, "target"), (1.0, "near"), (0.9, "near"), (0.8, "close")):
      self.assertEqual(follow_state(current, 1.3), expected)
    # 1.54 shows 1.5 and 1.56 shows 1.6; the color follows the number on screen.
    self.assertEqual([follow_state(value, 1.3) for value in (1.54, 1.56, 1.06, 1.04, 0.86, 0.84)],
                     ["target", "far", "target", "near", "near", "close"])
    self.assertEqual(follow_state(None, 1.3), "none")
    self.assertEqual(follow_state(1.3, None), "none")

  def test_text(self):
    self.assertEqual([follow_text(value) for value in (None, 1.26, 12.0)], ["--", "1.3", "9.9"])

  def test_target_falls_back_to_the_personality_default(self):
    reader = FollowTargetReader(Mock())
    for personality, name in enumerate(("aggressive", "standard", "relaxed")):
      self.assertEqual(reader.sample(NOW, personality, 20.0, None, traffic_mode=False), DEFAULT_FOLLOW_S[name])
    self.assertEqual(reader.sample(NOW, 1, 20.0, None, traffic_mode=True), DEFAULT_FOLLOW_S["traffic"])
    self.assertIsNone(reader.sample(NOW, 5, 20.0, None, traffic_mode=False))

  def test_target_uses_the_saved_profile(self):
    reader = FollowTargetReader(Mock())
    with patch("openpilot.starpilot.longitudinal.profile_runtime.ProfileHost") as host:
      host.return_value.sample.return_value = NS(follow_seconds=1.8)
      self.assertEqual(reader.sample(NOW, 1, 20.0, NS(), traffic_mode=False), 1.8)
      host.return_value.sample.return_value = None
      self.assertEqual(reader.sample(NOW, 1, 20.0, NS(), traffic_mode=False), DEFAULT_FOLLOW_S["standard"])


class SnapshotTests(unittest.TestCase):
  def build(self, *, native=False, projection=None, present=True, longitudinal=True):
    ui = ui_fake()
    ui.has_longitudinal_control = longitudinal
    car = ui.sm.messages["carState"]
    car.canValid, car.canTimeout = True, False
    ui.sm.put("radarState", NS(leadOne=NS(present=present, dRel=STOP_DISTANCE_M + 24.0, vLead=16.0)))
    document = default_document()
    document["layouts"]["compact"][LEAD_GAP_WIDGET]["enabled"] = native
    with patch("openpilot.starpilot.ui.runtime_snapshot.read_customization", return_value=document):
      return RuntimeSnapshotAdapter(ui).build(ShellMode.ONROAD, now_ns=NOW, lead_gap_enabled=projection).onroad

  def test_enabled_widget_gets_the_live_time_at_the_car_speed_and_the_target(self):
    state = self.build(native=True)
    self.assertAlmostEqual(state.follow_time_s, 1.5)  # 24 m at vEgo 16 m/s, not the 15 m/s cluster speed
    self.assertEqual(state.follow_target_s, DEFAULT_FOLLOW_S["standard"])

  def test_stock_cruise_has_a_live_time_and_no_target(self):
    state = self.build(native=True, longitudinal=False)
    self.assertAlmostEqual(state.follow_time_s, 1.5)
    self.assertIsNone(state.follow_target_s)

  def test_no_lead_keeps_the_target(self):
    state = self.build(native=True, present=False)
    self.assertIsNone(state.follow_time_s)
    self.assertEqual(state.follow_target_s, DEFAULT_FOLLOW_S["standard"])

  def test_disabled_widget_reads_nothing_and_projection_has_its_own_choice(self):
    for native, projection, shown in ((False, None, False), (False, True, True), (True, False, False)):
      state = self.build(native=native, projection=projection)
      self.assertIs(state.follow_target_s is not None, shown)
      self.assertIs(state.follow_time_s is not None, shown)


if __name__ == "__main__":
  unittest.main()
