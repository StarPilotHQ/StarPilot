"""Operation Redshift live rail timing and touch geometry."""

from dataclasses import replace

import pytest

from openpilot.starpilot.ui.onroad_compact_widgets import RailMotion, stack_origin
from openpilot.starpilot.ui.onroad_customization import validate_document
from openpilot.starpilot.ui.onroad_state import OnroadInput, OnroadRequest, OnroadState, SpeedLimitObservation
from openpilot.starpilot.ui.presentation import Profile


def drive():
  return OnroadState(True, True, 15., 80., SpeedLimitObservation(), drive_frame=1, longitudinal_active=True)


def test_set_hold_exit_and_reverse():
  m, state = RailMotion(), drive()
  m.update(state, 'green', 'chill', 0)
  assert m.open and m.rail == m.pair == 64
  m.update(state, 'green', 'chill', .25)
  assert (m.rail, m.pair) == (-6, 0)
  m.update(state, 'green', 'chill', .43)
  assert m.rail == m.pair == 0
  m.update(state, 'green', 'chill', 5.125)
  assert not m.open and m.rail == m.pair == 32
  state = replace(state, cruise_kph=90)
  m.update(state, 'green', 'chill', 5.125)
  assert m.open and m.rail == m.pair == 32
  for n in range(1, 13):
    last = m.rail
    m.update(state, 'green', 'chill', 5.125 + n/30)
    assert 0 <= m.rail == m.pair <= last
  m.update(state, 'green', 'chill', 10.38)
  assert m.rail == m.pair == 64


@pytest.mark.parametrize('cue', ['lead', 'curve', 'stop', 'slowdown', 'boost', 'turn', 'speed'])
def test_cue_owns_hold_not_lead_presence_or_animation(cue):
  m, state = RailMotion(), replace(drive(), longitudinal_active=False)
  m.update(state, 'cyan', 'gibbous', 0)
  m.update(replace(state, lead_detected=True), 'cyan', 'gibbous', 1)
  assert not m.open
  m.update(state, 'cyan', cue, 2)
  m.update(state, 'orange', cue, 2.25)
  assert m.rail == -6
  m.update(state, 'orange', cue, 20)
  assert m.open and m.rail == 0
  m.update(state, 'orange', 'chill', 21)
  m.update(state, 'orange', 'chill', 25.99)
  assert m.open
  m.update(state, 'orange', 'chill', 26.25)
  assert not m.open and m.rail == 64


def test_motion_preference_new_drive_and_personality():
  m, state = RailMotion(), replace(drive(), longitudinal_active=False)
  state.customization['reduceMotion'] = True
  m.update(state, 'off', 'chill', 0)
  m.update(state, 'cyan', 'chill', 1)
  assert m.rail == m.pair == 0
  changed = replace(state, personality=2)
  m.update(changed, 'cyan', 'chill', 5)
  m.update(changed, 'cyan', 'chill', 9)
  assert m.open
  m.update(changed, 'cyan', 'chill', 10)
  assert m.rail == m.pair == 64
  m.update(changed, 'cyan', 'chill', 11, pinned=True)
  assert m.rail == m.pair == 0
  m.update(replace(state, drive_frame=2), 'off', 'chill', 12)
  assert not m.open


def test_hidden_personality_cannot_intercept_a_tap():
  events = []
  touch = OnroadInput(events.append, Profile.COMPACT)
  m, state = RailMotion(), drive()
  m.floating = True
  touch.rail_target = m.personality_target
  for position in (64, 0):
    m.rail = position
    touch.press(497, 191, state)
    touch.release(497, 191, state)
    assert len(events) == int(m.rail == 0)
  assert events == [OnroadRequest('cycle_personality')]
  m.floating = False
  assert m.personality_target((1, 2, 3, 4)) == (1, 2, 3, 4)


def test_auto_hide_defaults_on_and_opt_out_pins_rail_and_sign():
  state = replace(drive(), longitudinal_active=False)
  m = RailMotion()
  m.update(state, 'cyan', 'gibbous', 0)
  assert not m.open
  state.customization['autoHideWidgetBar'] = False
  state = replace(state, customization=validate_document(state.customization))
  for now, cue in [(1, 'gibbous'), (10, 'lead'), (11, 'gibbous'), (30, 'gibbous')]:
    m.update(state, 'cyan', cue, now)
    assert m.open and m.rail == m.pair == 0
  state.customization['autoHideWidgetBar'] = True
  state = replace(state, customization=validate_document(state.customization))
  m.update(state, 'cyan', 'gibbous', 31)
  m.update(state, 'cyan', 'gibbous', 37)
  assert not m.open and m.rail == m.pair == 64
  state.customization['autoHideWidgetBar'] = 0
  with pytest.raises(ValueError, match='widget bar'):
    validate_document(state.customization)


@pytest.mark.parametrize('x', [0, 36, 260, 476])
def test_moved_stack_uses_nearest_edge_and_tracks_taps(x):
  state = drive()
  layout = state.customization['layouts']['compact']
  for i, key in enumerate(('model_confidence', 'conditional_mode', 'following_distance')):
    layout[key].update(x=x, y=10 + 65 * i)
  assert stack_origin(validate_document(state.customization)['layouts']['compact']) == (x, 10)
  m = RailMotion()
  m.floating = True
  m.update(state, 'green', 'chill', 0)
  m.origin = (x, 10)
  assert x + m.translation() <= -60 or x + m.translation() >= 531
  m.update(state, 'green', 'chill', .43)
  assert m.translation() == 0
  assert m.personality_target((0, 0, 0, 0)) == (x, 146, x + 60, 226)
  m.update(state, 'green', 'chill', 6)
  assert m.personality_target((0, 0, 0, 0)) is None


def test_starboard_surfaces_preserve_rail_and_fade(monkeypatch):
  from types import SimpleNamespace
  from unittest.mock import Mock
  from openpilot.starpilot.ui.onroad_compact_widgets import CompactHudRenderer, MiciSidebarWidgets, rl
  from openpilot.starpilot.ui.onroad_state import AlertSize, OnroadAlert
  from openpilot.starpilot.ui.umbra import menu_theme

  state = drive()
  palette = {"cardFill": "#072B31ED", "cardBorder": "#56F3D3CB"}
  state.customization["palette"].update(palette)
  layer = {"starboard": [{"palette": palette}]}
  monkeypatch.setattr(menu_theme, "panels", None)
  monkeypatch.setattr(menu_theme, "home_themed", False)
  monkeypatch.setattr(menu_theme, "active", lambda root: layer)
  menu_theme.update_panels(state.customization)
  assert menu_theme.panels[:2] == ((7, 43, 49), (86, 243, 211))
  assert menu_theme.home_themed is False
  layer["starboardC4Home"] = True
  menu_theme.update_panels(state.customization)
  assert menu_theme.home_themed is True
  layer["starboardC4Home"] = False
  menu_theme.update_panels(state.customization)
  assert menu_theme.home_themed is False
  fill, edge = Mock(), Mock()
  monkeypatch.setattr(rl, "draw_rectangle_rounded", fill)
  monkeypatch.setattr(rl, "draw_rectangle_rounded_lines_ex", edge)
  monkeypatch.setattr(rl, "draw_circle_gradient", Mock())
  monkeypatch.setattr(rl, "draw_line", Mock())
  rail = SimpleNamespace(stack=(467, 15), slide_x=0, tucked=False)
  for alert in (OnroadAlert(critical=True), OnroadAlert(size=AlertSize.FULL)):
    MiciSidebarWidgets.background(rail, replace(state, alert=alert))
  fill.assert_not_called()
  MiciSidebarWidgets.background(rail, state)
  fill.assert_called_once()
  assert fill.call_args.args[0].width == 46
  assert fill.call_args.args[-1].a == 214
  rail.stack, rail.slide_x = (40, 20), -6
  MiciSidebarWidgets.background(rail, state)
  rect = fill.call_args.args[0]
  assert (rect.x, rect.y, rect.width, rect.height) == (41, 20, 46, 210)
  edge.assert_not_called()
  hud = SimpleNamespace(fonts=Mock(), _set_speed_opacity=lambda *_: .5)
  hud.fonts.measure.return_value.width = 80
  CompactHudRenderer.render_max_speed(hud, state)
  assert fill.call_args.args[-1].a == 102
  edge.assert_called_once()
  hud._set_speed_opacity = lambda *_: 0
  CompactHudRenderer.render_max_speed(hud, state)
  edge.assert_called_once()
  layer["starboard"] = [{"widgetColors": {}}]
  menu_theme.update_panels(state.customization)
  assert menu_theme.panels is None
  MiciSidebarWidgets.background(rail, state)
  edge.assert_called_once()
