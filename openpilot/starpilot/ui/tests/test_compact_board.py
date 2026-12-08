from collections import defaultdict
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from openpilot.selfdrive.ui.mici.widgets import button
from openpilot.starpilot.ui import board
from openpilot.starpilot.ui.home_state import HomeAction, HomeActionKind, HomeInput, HomeMode, HomeState, board_tile_at, board_tiles
from openpilot.starpilot.ui.onroad_customization import default_document, validate_document
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.settings_state import Destination, DestinationAvailability, SettingsInput, SettingsState, compact_menu
from openpilot.system.ui.lib import wrap_text
from openpilot.system.ui.lib.application import FONT_SCALE, MousePos, gui_app
from openpilot.system.ui.widgets import label, scroller


@pytest.fixture(autouse=True)
def board_off():
  board.set_enabled(False)
  yield
  board.set_enabled(False)


@pytest.fixture
def drawn(monkeypatch):
  def measure(_font, text, size, _spacing=0):
    return rl.Vector2(len(text) * size * .5, size * FONT_SCALE)

  monkeypatch.setattr(gui_app, "font", lambda _: rl.Font())
  monkeypatch.setattr(gui_app, "texture", lambda _path, width, height: NS(width=width, height=height))
  monkeypatch.setattr(gui_app, "_mouse_events", [])
  monkeypatch.setattr(gui_app, "_show_touches", False)
  for module in (label, wrap_text, button):
    monkeypatch.setattr(module, "measure_text_cached", measure)
  monkeypatch.setattr(wrap_text, "_cache", {})
  for name in ("draw_texture_ex", "draw_texture_pro", "begin_scissor_mode", "end_scissor_mode", "draw_rectangle_gradient_h",
               "draw_rectangle_rounded", "draw_rectangle_rec", "draw_circle_v"):
    monkeypatch.setattr(rl, name, lambda *_args: None)
  lines = defaultdict(list)
  monkeypatch.setattr(label.UnifiedLabel, "_render_line",
                      lambda self, text, size, y, *_args: lines[self].append((text, y, y + size.y)))
  return lines


def test_preference_is_saved_only_when_on():
  document = default_document()
  assert 'compactBoard' not in validate_document(document)
  document['compactBoard'] = True
  assert validate_document(document)['compactBoard'] is True
  document['compactBoard'] = False
  assert 'compactBoard' not in validate_document(document)
  document['compactBoard'] = 'true'
  with pytest.raises(ValueError):
    validate_document(document)


def test_columns_stack_short_items_and_keep_tall_ones_alone():
  positions, width = board.columns([(224, 104), (224, 104), (402, 180), (224, 104), (104, 104), (224, 104)])
  assert positions[:2] == [(10, 16), (10, 128)]
  assert positions[2] == (242, 16 + (216 - 180) / 2)
  assert positions[3:5] == [(652, 16), (652, 128)]
  assert positions[5] == (884, 16)
  assert width == 884 + 224 + 10
  assert board.columns([]) == ([], 20)


def test_every_tile_stays_on_screen_rows():
  sizes = [(224, 104)] * 7 + [(300, 216)]
  positions, _ = board.columns(sizes)
  for (_, y), (_, height) in zip(positions, sizes, strict=True):
    assert y >= 14 and y + height <= 240


def test_hub_tiles_match_hit_targets():
  availability = tuple(DestinationAvailability(d, True) for d in Destination)
  state = SettingsState(board=True, compact_scroll_x=-266.0, availability=availability)
  menu = compact_menu(state)
  hits = SettingsInput(Profile.COMPACT, lambda _action: None)
  for index, item in enumerate(menu):
    x, y, width, height = board.hub_rect(index, state.compact_scroll_x)
    if 0 <= x + width / 2 < 536:
      assert hits._target(x + width / 2, y + height / 2, state) == item[0]
  assert hits._target(5, 120, state) is None
  legacy = replace(state, board=False, compact_scroll_x=0.0)
  assert hits._target(200, 120, legacy) == menu[0][0]
  assert board.hub_content(len(menu)) == 20 + (len(menu) + 1) // 2 * 266 - 8


def test_buttons_resize_for_the_board_and_restore(drawn):
  cards = [button.BigButton("lane centering", "saved settings"), button.BigToggle("experimental mode"),
           button.BigMultiToggle("personality", ["a", "b", "c"]), button.GreyBigButton("lane changes", "saved"),
           button.BigCircleButton(NS(width=64, height=64)), button.BigPillButton("continue")]
  legacy = [(card.rect.width, card.rect.height) for card in cards]
  for card in cards:
    card.sync_board(True)
  assert [(card.rect.width, card.rect.height) for card in cards[:5]] == [(258, 104)] * 4 + [(104, 104)]
  assert (cards[5].rect.width, cards[5].rect.height) == legacy[5]
  for card in cards[:4]:
    card.set_position(10, 16)
    card._render(card.rect)
    assert drawn[card._label]
    for _text, top, bottom in drawn[card._label] + drawn[card._sub_label]:
      assert card.rect.y <= top and bottom <= card.rect.y + card.rect.height + 1
  for card in cards:
    card.sync_board(False)
  assert [(card.rect.width, card.rect.height) for card in cards] == legacy
  assert cards[0]._label.font_size == cards[0]._get_label_font_size()
  assert cards[3]._label.font_size == 36 and cards[3]._sub_label.font_size == 36


def test_long_information_gets_a_taller_or_wider_tile(drawn):
  card = button.GreyBigButton("", "word " * 60)
  card.sync_board(True)
  assert card.rect.height == board.TALL and card.rect.width > board.TILE_WIDTH


def test_stepper_steps_down_on_the_left_and_up_on_the_right(drawn):
  steps = []
  card = button.BigStepper("lane change delay", "1.5 s", steps.append)
  card.sync_board(True)
  card.set_position(10, 16)
  card._render(card.rect)
  card._handle_mouse_release(MousePos(20, 60))
  card._handle_mouse_release(MousePos(10 + card.rect.width - 10, 60))
  assert steps == [-1, 1]
  assert card.rect.height == board.ROW
  long = button.BigStepper("minimum lane change speed", "20 mph", steps.append)
  long.sync_board(True)
  assert long.rect.height == board.TALL
  long.set_position(10, 16)
  long._render(long.rect)
  for _text, top, bottom in drawn[long._label] + drawn[long._sub_label]:
    assert long.rect.y <= top and bottom <= long.rect.y + long.rect.height + 1


def test_long_words_shrink_instead_of_breaking(drawn):
  card = button.BigToggle("experimental mode")
  card.sync_board(True)
  card.set_position(10, 16)
  card._render(card.rect)
  assert [text for text, _top, _bottom in drawn[card._label]] == ["experimental", "mode"]


def home(**changes):
  return HomeState(version="7.0.3", commit="abc", commit_date="", model_label="Lightspeed 2", description="", mode=HomeMode.CHILL,
                   experimental_enabled=False, experimental_available=True, stats=None, board=True, **changes)


def test_home_tiles_follow_the_shown_statuses():
  assert board_tiles(home()) == ("network", "mode", "settings", "settings")
  assert board_tiles(home(bluetooth="on", gpu_present=True, jetlink="connected", recording_audio=True)) == (
    "network", "mode", "bluetooth", "chestnut")
  assert board_tile_at(home(), 320, 14) == "network" and board_tile_at(home(), 520, 220) == "settings"
  assert board_tile_at(home(), 100, 100) is None and board_tile_at(home(), 421, 60) is None


def test_home_tile_taps_open_their_destination():
  actions = []
  hits = HomeInput(Profile.COMPACT, actions.append)
  state = home(bluetooth="on", gpu_present=True)

  def tap(x, y, tapped=state):
    actions.clear()
    hits.press(x, y, 0.0)
    hits.release(x, y, 0.1, tapped)
    return actions[0]

  assert tap(368, 64) == HomeAction(HomeActionKind.OPEN_DESTINATION, destination="network")
  assert tap(476, 64) == HomeAction(HomeActionKind.OPEN_DESTINATION, destination="toggles")
  assert tap(368, 150) == HomeAction(HomeActionKind.OPEN_DESTINATION, destination="bluetooth")
  assert tap(450, 150) == HomeAction(HomeActionKind.OPEN_DESTINATION, destination="driving_model")
  assert tap(476, 200) == HomeAction(HomeActionKind.OPEN_ALERTS, destination="driving_model")
  assert tap(100, 100) == HomeAction(HomeActionKind.OPEN_SETTINGS)
  assert tap(476, 64, home()) == HomeAction(HomeActionKind.OPEN_DESTINATION, destination="toggles")
  assert tap(368, 150, home()) == HomeAction(HomeActionKind.OPEN_SETTINGS)
  legacy = replace(state, board=False)
  assert tap(476, 64, legacy) == HomeAction(HomeActionKind.OPEN_ALERTS)
  assert tap(100, 100, legacy) == HomeAction(HomeActionKind.OPEN_SETTINGS)


def test_scroller_uses_the_grid_only_when_enabled(drawn, monkeypatch):
  items = [button.BigButton(f"item {index}") for index in range(5)]
  view = scroller._Scroller(items)
  view.set_rect(rl.Rectangle(0, 0, 536, 240))
  monkeypatch.setattr(view.scroll_panel, "update", lambda *_args, **_kwargs: 0.0)
  view._layout()
  assert [item.rect.width for item in items] == [402] * 5
  assert len({item.rect.y for item in items}) == 1
  board.set_enabled(True)
  view._layout()
  assert [(item.rect.x, item.rect.y) for item in items] == [(10, 16), (10, 128), (276, 16), (276, 128), (542, 16)]
  assert view.content_size == 542 + 258 + 10
  view.set_grid(False)
  view._layout()
  assert [item.rect.width for item in items] == [402] * 5
  board.set_enabled(False)
  snapping = scroller._Scroller([button.BigButton("page")], snap_items=True)
  board.set_enabled(True)
  snapping.set_rect(rl.Rectangle(0, 0, 536, 240))
  monkeypatch.setattr(snapping.scroll_panel, "update", lambda *_args, **_kwargs: 0.0)
  snapping._layout()
  assert snapping.items[0].rect.width == 402
