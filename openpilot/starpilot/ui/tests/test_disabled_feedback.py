"""Unavailable taps explain the restriction and cannot dispatch a request."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from openpilot.starpilot.ui import disabled_feedback as feedback
from openpilot.starpilot.ui.device_state import DeviceInput, DeviceState
from openpilot.starpilot.ui.feature_settings_state import FeatureInput, FeatureRow, FeatureSettingsState
from openpilot.starpilot.ui.models_state import model_block_reason
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.software_state import SoftwareInput, SoftwareState
from openpilot.starpilot.ui.toggles_state import ToggleKey, TogglesInput, TogglesState
from openpilot.system.ui import widgets
from openpilot.system.ui.lib.application import MouseEvent, MousePos, gui_app


@pytest.fixture
def page(monkeypatch):
  owner = object()
  monkeypatch.setattr(gui_app, "_rendering_widget", owner)
  monkeypatch.setattr(gui_app, "get_active_widget", lambda: owner)
  monkeypatch.setattr(gui_app, "disabled_notice", None)
  monkeypatch.setattr(gui_app, "_mouse_events", [])
  monkeypatch.setattr(widgets, "device", SimpleNamespace(awake=True))
  return owner


@pytest.mark.parametrize("width", [536, 2160])
def test_widget_tap_only_when_disabled_and_still_on_top(page, monkeypatch, width):
  class Control(widgets.Widget):
    def _render(self, rect):
      pass

  monkeypatch.setattr(gui_app, "_width", width)
  control = Control()
  invoke = Mock()
  control.set_click_callback(invoke)
  control.set_enabled(False)
  control.disabled_reason = lambda: "Wait for the download."
  def frame(*events):
    gui_app._mouse_events = list(events)
    control.render(rl.Rectangle(0, 0, 200, 100))

  down = MouseEvent(MousePos(20, 20), 0, True, False, True, 1.)
  up = MouseEvent(MousePos(20, 20), 0, False, True, False, 1.2)
  frame(down)
  frame()
  frame(up)
  assert gui_app.disabled_notice is not None
  assert gui_app.disabled_notice[2] == "Wait for the download."
  gui_app.disabled_notice = None
  frame(down, down._replace(left_pressed=False, pos=MousePos(100, 20)), up)
  assert gui_app.disabled_notice is None
  frame(down)
  control.set_enabled(True)
  frame(up)
  invoke.assert_not_called()
  control.set_enabled(False)
  gui_app._rendering_widget = object()
  frame(down, up)
  assert gui_app.disabled_notice is None
  invoke.assert_not_called()


@pytest.mark.parametrize("controller,state,x,y,reason", [
  (DeviceInput, DeviceState(offroad=False), 1900, 630, "Offroad"),
  (SoftwareInput, SoftwareState(available_actions=frozenset(), disabled_reason="Wait for the updater."), 1900, 470, "updater"),
  (TogglesInput, TogglesState(unavailable=frozenset({ToggleKey.ALWAYS_ON_DM})), 1950, 800, "Driver monitoring"),
])
def test_large_disabled_rows(page, controller, state, x, y, reason):
  emit = Mock()
  handler = controller(emit)
  handler.press(x, y, state)
  handler.move(x + 60, y, state)
  handler.release(x, y, state)
  assert gui_app.disabled_notice is None
  handler.press(x, y, state)
  handler.release(x, y, state)
  assert gui_app.disabled_notice is not None
  assert reason in gui_app.disabled_notice[2]
  emit.assert_not_called()


def test_feature_feedback_revalidates_without_emitting(page):
  row = FeatureRow("wifi", "Network", "", actions=(("Connect", False),), available=True, disabled_reason="Unsupported security.")
  state = FeatureSettingsState(rows=(row,))
  emit = Mock()
  handler = FeatureInput(emit)
  handler.press(1900, 189, state)
  handler.release(1900, 189, replace(state, rows=(replace(row, actions=(("Connect", True),)),)))
  assert gui_app.disabled_notice is None
  handler.press(1900, 189, state)
  handler.release(1900, 189, state)
  assert gui_app.disabled_notice is not None
  assert gui_app.disabled_notice[2] == row.disabled_reason
  emit.assert_not_called()


def test_reason_follows_restriction_and_notice_expires(page, monkeypatch):
  panel = SimpleNamespace(status={"available": True, "parked": False}, _pairing_active=lambda: False)
  assert "Offroad" in feedback.bluetooth_reason(panel, True)
  panel.status.update(parked=True, available=False, errorCode="adapter_unavailable")
  assert "adapter" in feedback.bluetooth_reason(panel, True)
  assert "Randomizer" in model_block_reason({"randomizer": True}, "active")
  feedback.show("Busy")
  assert gui_app.disabled_notice is not None
  stamp = gui_app.disabled_notice[1]
  monkeypatch.setattr(feedback, "monotonic", lambda: stamp + 4)
  feedback.draw(gui_app)
  assert gui_app.disabled_notice is None
