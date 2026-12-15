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
  body: list[ast.stmt] = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name in names]
  assert len(body) == len(names)
  for node in body:
    assert isinstance(node, ast.FunctionDef)
    node.body = [line for line in node.body if not isinstance(line, ast.ImportFrom)]
  exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec", flags=__future__.annotations.compiler_flag), context)
  return SimpleNamespace(**context)


@dataclass
class Page:
  rows: tuple


@pytest.fixture
def projection():
  return functions(GALAXY / "settings.py", {"_alpha_long_rows", "_alpha_marks", "alpha_long_off"},
                   FeatureRow=FeatureRow, is_heading=is_heading, replace=replace, SOURCE_PRIORITY_KEYS=("SLCPriority1",),
                   SYNC="TeslaSpeedSync", LONG_MISSING="Needs Alpha Longitudinal", CLOSE="lane_change:close_gap",
                   GAP="lane_change:close_gap_seconds", VOACC_KEY="UseVOACC", HOLD_KEY="AlwaysHoldEnhancedStops")


@pytest.mark.parametrize("offroad", (False, True))
@pytest.mark.parametrize("loaded", (False, True))
@pytest.mark.parametrize("saved", ("Off", "On"))
@pytest.mark.parametrize("model", ("TESLA_MODEL_3", "TESLA_MODEL_Y"))
def test_one_real_page_until_car_restarts(projection, loaded, saved, model, offroad):
  cp = SimpleNamespace(brand="tesla", carFingerprint=model, alphaLongitudinalAvailable=True, openpilotLongitudinalControl=loaded)
  ctx = SimpleNamespace(cp=cp, parked=True, editing_saved_vehicle=False, configuration_longitudinal=offroad, configuration_only=False)
  switch = FeatureRow("AlphaLongitudinalEnabled", "Alpha", saved, choices=("Off", "On"), available=True)
  steering = tuple(FeatureRow(k, k, "Off", available=True) for k in ("TeslaCoopSteering", "TeslaAOLDisengageOnBrake"))
  sync = FeatureRow("TeslaSpeedSync", "Sync", "Off", available=loaded, reason="" if loaded else "Needs Alpha Longitudinal")
  calls = []

  def page_state(page, context):
    assert context is ctx and context.cp is cp
    calls.append(page)
    return Page(steering + (switch, sync))

  gateway = SimpleNamespace(_plain=threading.local(), _page_state=page_state,
                            _owner=lambda _: SimpleNamespace(_alpha_long_rows=lambda parked: (switch,)))
  gateway.alpha_long_off = lambda context: projection.alpha_long_off(gateway, context)
  page, locks, _, off = projection._alpha_marks(gateway, "vehicle", ctx)
  assert calls == ["vehicle"]
  assert off == (not loaded)
  assert locks == (set() if loaded else {"TeslaSpeedSync"})
  assert page.rows == steering + (switch, sync)


def test_locks_follow_the_switch_on_cars_without_the_generic_flag(projection):
  # Ioniq 6 can offer the switch while the cached CarParams say alphaLongitudinalAvailable is False.
  cp = SimpleNamespace(alphaLongitudinalAvailable=False, openpilotLongitudinalControl=False)
  ctx = SimpleNamespace(cp=cp, parked=True, editing_saved_vehicle=False, configuration_only=False)
  switch = FeatureRow("AlphaLongitudinalEnabled", "Alpha", "Off", choices=("Off", "On"))
  gateway = SimpleNamespace(_plain=threading.local(), _owner=lambda _: SimpleNamespace(_alpha_long_rows=lambda parked: (switch,)))
  assert projection.alpha_long_off(gateway, ctx)


@pytest.mark.parametrize("condition", ("no_switch", "invalid", "editing", "configuration_only", "missing_cp"))
def test_unavailable_switch_has_no_shortcut(projection, condition):
  cp = SimpleNamespace(alphaLongitudinalAvailable=True, openpilotLongitudinalControl=False)
  ctx = SimpleNamespace(cp=None if condition == "missing_cp" else cp, parked=True, editing_saved_vehicle=condition == "editing",
                        configuration_longitudinal=True, configuration_only=condition == "configuration_only")
  switch = FeatureRow("AlphaLongitudinalEnabled", "Alpha", "Off", choices=() if condition == "invalid" else ("Off", "On"))
  rows = () if condition == "no_switch" else (switch,)
  gateway = SimpleNamespace(_plain=threading.local(), _owner=lambda _: SimpleNamespace(_alpha_long_rows=lambda parked: rows))
  assert not projection.alpha_long_off(gateway, ctx)


@pytest.mark.parametrize("independent", ("none", "software", "stock"))
def test_offroad_speed_limit_control_needs_an_independent_cruise_path(independent):
  module = functions(GALAXY / "settings.py", {"_alpha_long_rows", "_alpha_marks"},
                     replace=replace, is_heading=is_heading, SOURCE_PRIORITY_KEYS=("SLCPriority1",),
                     SYNC="TeslaSpeedSync", CLOSE="close", GAP="gap", VOACC_KEY="voacc", HOLD_KEY="hold",
                     software_cruise_settings=SimpleNamespace(slc_configurable=lambda *_: independent == "software"),
                     stock_slc_settings=SimpleNamespace(slc_configurable=lambda *_: independent == "stock"))
  ctx = SimpleNamespace(configuration_longitudinal=True, cp=object())
  rows = tuple(FeatureRow(key, key, "Off", choices=("Off", "On"), available=True)
               for key in ("SpeedLimitController", "ShowSpeedLimits", "SLCPriority1"))
  gateway = SimpleNamespace(params=None, alpha_long_off=lambda _: True, _page_state=lambda *_: Page(rows))
  state, locks, _, _ = module._alpha_marks(gateway, "slc", ctx)
  assert locks == ({"SpeedLimitController"} if independent == "none" else set())
  assert state.rows[0].available == (independent != "none")
  assert state.rows[1:] == rows[1:]


@pytest.mark.parametrize("page,key,blocked", [
  ("profiles", "ForceStops", True), ("profiles", "DisengageOnAccelerator", False),
  ("curve", "CurveSpeedController", True), ("slc", "SpeedLimitController", True),
  ("slc", "slc_reset", False), ("wheel", "CustomCruise", True), ("wheel", "CustomCruiseLong", True),
  ("relaxed", "long_reset:relaxed", True), ("curve", "curve_reset", False),
  ("slc", "ShowSpeedLimits", False), ("slc", "SLCPriority1", False),
  ("lane_change", "lane_change:close_gap", True), ("lane_change", "lane_change:auto", False),
  ("developer", "UseVOACC", True), ("conditional", "conditional:mode", True),
  ("traffic", "profile:traffic", True), ("vehicle", "TeslaCoopSteering", False),
])
@pytest.mark.parametrize("enabled", (True, False))
def test_speed_locks_preserve_values_and_independent_controls(projection, page, key, blocked, enabled):
  row = FeatureRow(key, key, "On" if enabled else "Off", choices=("Off", "On"), available=True)
  rows, locks, _ = projection._alpha_long_rows(page, None, (row,), slc_available=False)
  assert (key in locks) == blocked and rows[0].available != blocked
  assert rows[0].value == row.value
  if page == "slc":
    assert projection._alpha_long_rows(page, None, (row,), slc_available=True)[0] == (row,)


def test_new_shortcuts_blocked_existing_shortcuts_preserved():
  can_assign = functions(GALAXY / "favorites.py", {"_can_assign"}, ALPHA_LONG_NOTICE="Alpha Long Required")._can_assign
  option = SimpleNamespace(reason="Alpha Long Required")
  slot = {"key": "speed", "enabled": False, "show_onroad": False, "value": 30}
  assert can_assign(option, slot, slot)
  assert not can_assign(option, {**slot, "key": None}, slot)
  for change in ({"enabled": True}, {"show_onroad": True}, {"value": 45}):
    assert not can_assign(option, slot, {**slot, **change})
    if 'value' not in change:
      assert can_assign(option, {**slot, **change}, slot)
  assert can_assign(SimpleNamespace(reason="Use this control on the device"), {**slot, "key": None}, slot)


def test_navigation_marks_only_the_slowdown_setting():
  settings = SimpleNamespace(alpha_long_off_recent=lambda: True)
  status = functions(GALAXY / "server.py", {"navigation_settings"}, feature_settings=lambda: settings).navigation_settings
  assert status({"enabled": True}) == {"enabled": True}
  nav = {"turnSlowdownPercent": 50, "enabled": True}
  assert status(nav) == {**nav, "slowdownAlphaLong": True}
  settings.alpha_long_off_recent = lambda: False
  assert status(nav) == nav
  settings.phone_turn_help_recent = lambda: False
  assert status(nav) == {**nav, "phoneTurnHelp": False}


def test_status_polls_reuse_a_recent_answer_and_saves_do_not():
  recent = functions(GALAXY / "settings.py", {"alpha_long_off_recent"}, ALPHA_STATUS_TTL=5.0).alpha_long_off_recent
  now, answers = [100.0], [True, False]
  gateway = SimpleNamespace(clock=lambda: now[0], alpha_long_off=lambda: answers.pop(0),
                            _alpha_off_recent=False, _alpha_off_until=float("-inf"))
  assert recent(gateway) and recent(gateway) and answers == [False]
  now[0] += 5
  assert not recent(gateway) and not answers


def test_cooling_telemetry_cannot_change_controller_input():
  class Params:
    def get_bool(self, key):
      return True

    def put_bool(self, key, value):
      assert key == "AggressiveCoolingActive" and value is True
      raise OSError

  module = functions(GALAXY.parents[1] / "system/hardware/hardwared.py", {"read_aggressive_cooling"}, UnknownKeyName=KeyError)
  assert module.read_aggressive_cooling(Params()) is True


def test_confirmation_rechecks_loaded_locks():
  module = functions(GALAXY / "settings.py", {"_confirm"}, SettingsChanged=ValueError, ALPHA_LONG_NOTICE="Alpha Long Required",
                     _session_key=lambda token: token)
  intent = SimpleNamespace(row_key="ForceStops", session="s", generation=b"1", page="profiles", cp_raw=b"cp",
                           request=SimpleNamespace(key="ForceStops", value="On"), reset_row=None)
  ctx = SimpleNamespace(parked=True, cp_raw=b"cp")
  owner = SimpleNamespace(lock=threading.Lock(), intents={"intent": intent}, _clean=lambda: None,
                          _context=lambda page: ctx, alpha_long_off=lambda _: True,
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
