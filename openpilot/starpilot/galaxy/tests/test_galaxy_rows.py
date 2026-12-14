"""Exercise the Galaxy projection against synthetic rows without running the car or saving Params."""
import __future__
import ast
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
import threading

import pytest

from openpilot.starpilot.ui.feature_settings_state import FeatureRow, is_heading

GALAXY = Path(__file__).resolve().parents[1]


def functions(path, names, **context):
  # As in test_vehicle_navigation, isolate the production functions from native UI imports.
  tree = ast.parse(path.read_text(encoding="utf-8"))
  body = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name in names]
  assert len(body) == len(names)
  for node in body:
    node.body = [line for line in node.body if not isinstance(line, ast.ImportFrom)]
  exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec", flags=__future__.annotations.compiler_flag), context)
  return SimpleNamespace(**context)


@dataclass
class Page:
  rows: tuple


@pytest.fixture
def projection():
  return functions(GALAXY / "settings.py",
                   {"_compare_longitudinal", "_alpha_long_compare", "_alpha_long_only", "_alpha_marks", "_shown_context"},
                   FeatureRow=FeatureRow, is_heading=is_heading, replace=replace,
                   SYNC="TeslaSpeedSync", SYNC_HELP="Sync help", LONG_MISSING="Needs Alpha Longitudinal", RESTART_NEEDED="Available after",
                   VOACC_KEY="UseVOACC", HOLD_KEY="AlwaysHoldEnhancedStops", PLANNER_KEY="UseStarPilotLongitudinalPlanner",
                   APPROACH_KEY="LeadApproachBuffer", TAKEOFF_KEY="FasterLeadTakeoff",
                   BOOST_KEY="ConvergeToSetSpeed", LOW_SPEED_CRUISE_ON_SET="LowSpeedCruiseOnSet")


@pytest.mark.parametrize("last_long", (False, True))
@pytest.mark.parametrize("model", ("TESLA_MODEL_3", "TESLA_MODEL_Y"))
def test_speed_preview_preserves_real_vehicle_capabilities(projection, last_long, model):
  cp = SimpleNamespace(brand="tesla", carFingerprint=model, openpilotLongitudinalControl=last_long)
  ctx = SimpleNamespace(cp=cp)
  keys = ("TeslaCoopSteering", "TeslaAOLDisengageOnBrake", "AlphaLongitudinalEnabled")
  rows = tuple(FeatureRow(k, k, "Off", available=True) for k in keys)
  sync = FeatureRow("TeslaSpeedSync", "Sync", "Off", available=last_long, reason="" if last_long else "Needs Alpha Longitudinal")

  def page_state(page, context):
    assert context.cp is cp
    return Page(rows + (sync,))

  gateway = SimpleNamespace(_shown_off=lambda _: True, _page_state=page_state,
                            _as_shown=lambda context, off: None if off else context)
  page, locks, _, off = projection._alpha_marks(gateway, "vehicle", ctx)
  assert off and locks == {"TeslaSpeedSync"}
  assert page.rows[:-1] == rows and not page.rows[-1].available
  for name in ("vehicle", "wheel", "aol", "lane"):
    assert projection._shown_context(gateway, ctx, name) is ctx


@pytest.mark.parametrize("reason,expected", (("Sync help", True), ("Invalid saved choice", False), ("Needs a cable", False)))
def test_sync_respects_other_restrictions(projection, reason, expected):
  row = FeatureRow("TeslaSpeedSync", "Sync", "Off", available=False, reason=reason)
  rows, locks, _ = projection._alpha_long_compare("vehicle", None, (row,), (row,))
  assert ("TeslaSpeedSync" in locks) is expected
  if not expected:
    assert rows[0] == row


@pytest.mark.parametrize("enabled", (True, False))
def test_enhanced_stops_is_locked_in_both_saved_states(projection, enabled):
  row = FeatureRow("ForceStops", "Enhanced Stops", "On" if enabled else "Off", available=enabled)
  rows, locked, _ = projection._alpha_long_compare("profiles", None, (row,), (replace(row, available=True),))
  assert locked == {"ForceStops"} and not rows[0].available and rows[0].value == row.value


def test_new_shortcuts_blocked_existing_shortcuts_preserved():
  can_assign = functions(GALAXY / "favorites.py", {"_can_assign"}, ALPHA_LONG_NOTICE="Alpha Long Required")._can_assign
  option = SimpleNamespace(reason="Alpha Long Required")
  slot = dict(key="speed", enabled=False, show_onroad=False, value=30)
  assert can_assign(option, slot, slot)
  assert not can_assign(option, dict(slot, key=None), slot)
  for change in ({"enabled": True}, {"show_onroad": True}, {"value": 45}):
    assert not can_assign(option, slot, {**slot, **change})
    if 'value' not in change:
      assert can_assign(option, {**slot, **change}, slot)
  assert can_assign(SimpleNamespace(reason="Use this control on the device"), dict(slot, key=None), slot)


def test_navigation_marks_only_the_slowdown_setting():
  settings = SimpleNamespace(alpha_long_off=lambda: True)
  status = functions(GALAXY / "server.py", {"navigation_settings"}, feature_settings=lambda: settings).navigation_settings
  assert status({"enabled": True}) == {"enabled": True}
  nav = {"turnSlowdownPercent": 50, "enabled": True}
  assert status(nav) == {**nav, "slowdownAlphaLong": True}
  settings.alpha_long_off = lambda: False
  assert status(nav) == nav


def test_cooling_telemetry_cannot_change_controller_input():
  class Params:
    def get_bool(self, key):
      return True

    def put_bool(self, key, value):
      assert key == "AggressiveCoolingActive" and value is True
      raise OSError

  module = functions(GALAXY.parents[1] / "system/hardware/hardwared.py", {"read_aggressive_cooling"}, UnknownKeyName=KeyError)
  assert module.read_aggressive_cooling(Params()) is True


def test_stale_preview_rejected_if_alpha_is_switched_off():
  module = functions(GALAXY / "settings.py", {"_confirm"}, SettingsChanged=ValueError, ALPHA_LONG_NOTICE="Alpha Long Required",
                     _session_key=lambda token: token)
  intent = SimpleNamespace(row_key="ForceStops", session="s", generation=b"1", page="profiles", cp_raw=b"cp",
                           request=SimpleNamespace(key="ForceStops", value="On"), reset_row=None)
  ctx = SimpleNamespace(parked=True, cp_raw=b"cp")
  owner = SimpleNamespace(lock=threading.Lock(), intents={"intent": intent}, _clean=lambda: None,
                          _context=lambda page: ctx, _shown_context=lambda *_: ctx, _shown_off=lambda _: True,
                          _state_marks=lambda *_: (None, {"ForceStops"}, {}, True, set()))
  with pytest.raises(ValueError, match="Alpha Long Required"):
    module._confirm(owner, "intent", "s", b"1")


def test_cable_blocks_wheel_assignments_before_alpha_long():
  module = functions(GALAXY / "settings.py", {"_cable_marks", "_state_marks"},
                     _cable_missing=lambda _: True, PREFIX="tesla_input:", replace=replace)
  key = "tesla_input:screen_three_finger_tap"
  rows = (FeatureRow(key, "Tap", "Set Speed To"), FeatureRow("other", "Other", "Off"))
  gateway = SimpleNamespace(_plain=threading.local(),
                            _alpha_marks=lambda *_: (Page(rows), {key, "other"}, {key: ["Force Coasting"]}, True))
  ctx = SimpleNamespace(editing_saved_vehicle=False, cp=object())
  state, locked, choices, off, cable = module._state_marks(gateway, "wheel", ctx)
  assert state.rows == rows
  assert off and locked == {"other"} and not choices and cable == {key}
