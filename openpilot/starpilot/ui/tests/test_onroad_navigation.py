from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from openpilot.common.test import require_value
from openpilot.starpilot.ui.raylib import rl
import pytest

from openpilot.cereal import messaging
from openpilot.starpilot.ui.navigation_state import NavigationDisplay, distance_text, navigation_display
from openpilot.starpilot.ui.onroad_customization import NAV_CARD_SIZE
from openpilot.starpilot.ui.onroad_navigation import ASSETS, MANIFEST, NavigationCard, arrival_time, icon_name
from openpilot.starpilot.ui.onroad_state import AlertSize, OnroadAlert, OnroadState, SpeedLimitObservation
from openpilot.starpilot.ui.presentation import FontRole, Profile

NOW = 10_000_000_000
DRIVE = 1_000_000_000


def message():
  result = messaging.new_message('starpilotNavigation').starpilotNavigation.navigation
  result.version = 2
  result.enabled = True
  result.status = 'guiding'
  result.startedMonoTime = DRIVE
  result.frameMonoTime = NOW
  result.locationMonoTime = NOW
  result.sessionId = 'session'
  result.revision = 'rev4'
  result.instruction = {'text': 'Turn left onto Main Street', 'maneuverType': 'turn', 'maneuverModifier': 'left',
                        'distanceMeters': 120, 'remainingDistanceMeters': 4300, 'remainingDurationSeconds': 510}
  return result


def state():
  return OnroadState(False, False, 10., 50., SpeedLimitObservation(), navigation=navigation_display(message(), now_ns=NOW, drive_id=DRIVE))


def test_large_navigation_optional_widget_controls_draw_and_touch_bounds():
  card, observed = NavigationCard(Mock(profile=Profile.LARGE)), replace(state(), viewport_width=1860)
  placed = observed.customization['layouts']['large']['nav_card']
  placed.update(x=900, y=650)
  bounds = card.bounds(observed)
  assert (bounds.x, bounds.y, bounds.width, bounds.height) == (900, 650, *NAV_CARD_SIZE)
  assert card.bounds(replace(observed, viewport_width=2160)).x == 1200
  assert card.press(920, 670, observed)
  placed['enabled'] = False
  assert card.bounds(observed) is None
  assert not card.press(920, 670, observed)


def test_iphone_distance_counts_down_from_its_fix():
  nav = message()
  nav.source, nav.distanceKnown, nav.controlValid = 'phone:iphoneGoogleMaps', True, True
  nav.locationMonoTime = nav.observationMonoTime = NOW - 1_300_000_000
  later = NOW + 800_000_000
  assert require_value(navigation_display(nav, now_ns=later, drive_id=DRIVE, v_ego=15.)).distance_m == pytest.approx(120 - 15 * 2.1)
  assert require_value(navigation_display(nav, now_ns=later, drive_id=DRIVE)).distance_m == 120.
  assert require_value(navigation_display(nav, now_ns=later, drive_id=DRIVE, v_ego=80.)).distance_m == 0.
  nav.controlValid = False
  assert require_value(navigation_display(nav, now_ns=later, drive_id=DRIVE, v_ego=15.)).distance_m == pytest.approx(120 - 15 * .8)


@pytest.mark.parametrize('source', ['', 'phone:googleMaps'])
def test_routed_and_android_distance_is_shown_as_published(source):
  nav = message()
  nav.source, nav.distanceKnown, nav.controlValid = source, True, True
  nav.locationMonoTime = nav.observationMonoTime = NOW - 1_300_000_000
  assert require_value(navigation_display(nav, now_ns=NOW + 800_000_000, drive_id=DRIVE, v_ego=15.)).distance_m == 120.


def test_actual_instruction_does_not_require_control_authority():
  nav = message()
  nav.controlValid = False
  observed = navigation_display(nav, now_ns=NOW, drive_id=DRIVE)
  assert observed == NavigationDisplay(('session', DRIVE), 'Turn left onto Main Street', 'turn', 'left', 120., 4300., 510.)


@pytest.mark.parametrize('field,value', [('enabled', False), ('status', 'routing'), ('startedMonoTime', 2),
                                        ('frameMonoTime', NOW + 1), ('frameMonoTime', NOW - 3_000_000_001),
                                        ('locationMonoTime', NOW - 3_000_000_001), ('sessionId', '')])
def test_invalid_or_stale_navigation_does_not_render(field, value):
  nav = message()
  setattr(nav, field, value)
  assert navigation_display(nav, now_ns=NOW, drive_id=DRIVE) is None


def test_bad_distance_and_empty_instruction_do_not_render():
  nav = message()
  nav.instruction.distanceMeters = float('nan')
  assert navigation_display(nav, now_ns=NOW, drive_id=DRIVE) is None
  nav.instruction.distanceMeters = 0
  nav.instruction.text = ' '
  assert navigation_display(nav, now_ns=NOW, drive_id=DRIVE) is None
  nav.status = 'arrived'
  assert require_value(navigation_display(nav, now_ns=NOW, drive_id=DRIVE)).text == 'You have arrived'


def test_reaching_the_arrive_maneuver_reads_arrived_before_the_car_stops():
  nav = message()
  nav.instruction = {'text': 'Arrive at your destination', 'maneuverType': 'arrive', 'maneuverModifier': 'straight',
                     'distanceMeters': 150, 'remainingDistanceMeters': 150, 'remainingDurationSeconds': 20}
  nav.nextManeuver = {'maneuverType': 'arrive', 'maneuverModifier': 'straight', 'distanceMeters': 150}
  approaching = navigation_display(nav, now_ns=NOW, drive_id=DRIVE)
  assert approaching is not None and not approaching.arrived and approaching.text == 'Arrive at your destination'
  nav.instruction.distanceMeters = nav.instruction.remainingDistanceMeters = 0
  there = navigation_display(nav, now_ns=NOW, drive_id=DRIVE)
  assert there is not None and there.arrived and there.text == 'You have arrived' and there.then_type == '', "no '0 ft' while still rolling"
  nav.instruction.maneuverType = 'turn'
  turning = navigation_display(nav, now_ns=NOW, drive_id=DRIVE)
  assert turning is not None and not turning.arrived, "only the final maneuver means arrival"


@pytest.mark.parametrize('meters,metric,expected', [(120, False, '400 ft'), (120, True, '125 m'),
                                                   (1609.344, False, '1.0 mi'), (2000, True, '2.0 km')])
def test_distance_units(meters, metric, expected):
  assert distance_text(meters, metric) == expected


def test_arrival_time_uses_remaining_route_duration():
  assert arrival_time(18 * 60, datetime(2026, 10, 7, 15, 42)) == '4:00 PM'


@pytest.mark.parametrize('profile', [Profile.COMPACT, Profile.LARGE])
def test_tap_collapses_and_swipe_never_toggles(profile):
  card, observed = NavigationCard(Mock(profile=profile)), state()
  original = card.bounds(observed)
  assert card.press(original.x + 20, original.y + 20, observed)
  card.release(original.x + 20, original.y + 20, observed)
  assert card.collapsed
  chip = card.bounds(observed)
  assert chip.width < original.width
  assert card.press(chip.x + 20, chip.y + 20, observed)
  card.move(chip.x + 30, chip.y + 20, observed)
  card.release(chip.x + 20, chip.y + 20, observed)
  assert card.collapsed
  # New runtime sessions start expanded; the prior tap cannot act on a restarted owner.
  assert card.press(chip.x + 20, chip.y + 20, observed)
  next_route = replace(observed, navigation=replace(observed.navigation, key=('new-session', DRIVE)))
  card.release(chip.x + 20, chip.y + 20, next_route)
  assert not card.collapsed


@pytest.mark.parametrize('size', [AlertSize.SMALL, AlertSize.MID, AlertSize.FULL])
def test_native_alert_owns_space(size):
  card = NavigationCard(Mock(profile=Profile.COMPACT))
  assert card.bounds(replace(state(), alert=OnroadAlert(size, 'warning'))) is None
  assert not card.press(120, 40, replace(state(), alert=OnroadAlert(size, 'warning')))


def test_slc_decision_keeps_its_touch_priority_only_where_it_overlaps():
  from openpilot.starpilot.ui.onroad_state import ObservationKind
  card = NavigationCard(Mock(profile=Profile.COMPACT))
  pending = SpeedLimitObservation(kind=ObservationKind.VALID, source='map', speed_limit_mps=22., pending_speed_limit_mps=22.,
                                  session_id='s', decision_id=1, presentation_id=1, action_enabled=True)
  observed = replace(state(), slc_prompt_open=True, longitudinal_active=True, speed_limit=pending)
  assert card.bounds(observed) is None
  observed.customization['layouts']['compact']['max_speed']['y'] = 58
  assert card.bounds(observed) is None
  assert card.bounds(replace(observed, longitudinal_active=False)) is not None  # No confirmation chooser while LONG is disengaged.
  # SLC being on, with no decision on screen, leaves the directions up.
  assert card.bounds(replace(state(), longitudinal_active=True, speed_limit=SpeedLimitObservation(action_enabled=True))) is not None
  large = NavigationCard(Mock(profile=Profile.LARGE))
  assert large.bounds(replace(state(), longitudinal_active=True, speed_limit=pending)) is not None


@pytest.mark.parametrize('profile', [Profile.COMPACT, Profile.LARGE])
def test_renderer_keeps_actual_instruction_and_distance(profile):
  fonts = Mock(profile=profile)
  fonts.measure.side_effect = lambda text, role, size: NS(width=len(text) * size * .48)
  card = NavigationCard(fonts, clock=lambda: datetime(2026, 10, 7, 15, 42))
  with patch.object(card, '_icon', return_value=NS(width=100, height=100)), \
       patch.object(rl, 'draw_rectangle_rounded'), patch.object(rl, 'draw_rectangle_rounded_lines_ex'), patch.object(rl, 'draw_texture_pro'), \
       patch.object(rl, 'draw_line_ex'), patch.object(rl, 'draw_rectangle_rec'):
    card.render(state())
  text = ' '.join(call.args[0] for call in fonts.draw.call_args_list)
  assert 'Turn left onto Main Street' in text
  assert '400 ft' in text
  assert 'ETA 3:50 PM' in text


def test_original_maneuver_assets_and_fallback_are_bounded():
  import hashlib
  assert icon_name('turn', 'slightRight') == 'direction_turn_slight_right.png'
  assert icon_name('roundabout', 'left') == 'direction_roundabout_left.png'
  assert icon_name('unknown/../../', 'anything') == 'direction_turn_straight.png'
  assert icon_name('', '') == icon_name('invalid', '') == ''
  for name, row in MANIFEST.items():
    data = (ASSETS / name).read_bytes()
    assert len(data) == row['bytes']
    assert hashlib.sha256(data).hexdigest() == row['sha256']


def test_native_card_tap_is_consumed_before_favorites_or_background(monkeypatch):
  from openpilot.starpilot.ui.runtime_app import StarShellSession
  from openpilot.starpilot.ui.shell import ShellMode
  card, observed = NavigationCard(Mock(profile=Profile.COMPACT)), state()
  session = StarShellSession.__new__(StarShellSession)
  session.snapshot = Mock(return_value=NS(onroad=observed))
  session._input_snapshot = session.snapshot
  session._update_favorites = Mock()
  session.input = Mock(onroad=NS(claimed=False))
  session.favorites = Mock(is_open=False, claims_corner=Mock(return_value=False))
  monkeypatch.setattr(session, 'view', NS(onroad=NS(navigation=card)), raising=False)
  session.press(ShellMode.ONROAD, 120, 40)
  session.favorites.press.assert_not_called()
  assert session.release(ShellMode.ONROAD, 120, 40)
  assert card.collapsed
  session.input.release.assert_not_called()


def test_existing_slc_or_wheel_touch_owner_keeps_priority(monkeypatch):
  from openpilot.starpilot.ui.runtime_app import StarShellSession
  from openpilot.starpilot.ui.shell import ShellMode
  card = Mock()
  session = StarShellSession.__new__(StarShellSession)
  session.snapshot = Mock(return_value=NS(onroad=state()))
  session._input_snapshot = session.snapshot
  session._update_favorites = Mock()
  session.input = Mock(onroad=NS(claimed=True))
  session.favorites = Mock(is_open=False, claims_corner=Mock(return_value=False))
  monkeypatch.setattr(session, 'view', NS(onroad=NS(navigation=card)), raising=False)
  session.press(ShellMode.ONROAD, 120, 40)
  card.press.assert_not_called()
  session.favorites.press.assert_not_called()


def test_unchanged_instruction_reuses_measured_layout():
  fonts = Mock(profile=Profile.COMPACT)
  fonts.measure.side_effect = lambda text, role, size: NS(width=len(text) * size * .48)
  card = NavigationCard(fonts)
  first = card._lines('Turn left onto Main Street', 220, 28)
  measured = fonts.measure.call_count
  assert card._lines('Turn left onto Main Street', 220, 28) == first
  assert fonts.measure.call_count == measured
  card._lines('Turn right onto Broad Street', 220, 28)
  assert fonts.measure.call_count > measured


def test_single_line_instruction_marks_truncated_text_and_has_its_own_cache():
  fonts = Mock(profile=Profile.COMPACT)
  fonts.measure.side_effect = lambda text, role, size: NS(width=len(text) * size * .48)
  card = NavigationCard(fonts)
  text = 'Turn left onto West Charleston Boulevard'
  assert len(card._lines(text, 220, 20)) == 2
  line, = card._lines(text, 220, 20, max_lines=1)
  assert line.endswith('...') and fonts.measure(line, FontRole.SEMI_BOLD, 20).width <= 220


def test_compact_two_line_instruction_clears_then_chip():
  fonts = Mock(profile=Profile.COMPACT)
  fonts.measure.side_effect = lambda text, role, size: NS(width=len(text) * size * .48)
  card = NavigationCard(fonts)
  nav = replace(state().navigation, text='Turn left onto West Charleston Boulevard',
                then_type='turn', then_modifier='right', then_distance_m=300.)
  with patch.object(card, '_icon', return_value=NS(width=100, height=100)), \
       patch.object(rl, 'draw_rectangle_rounded') as rounded, patch.object(rl, 'draw_rectangle_rounded_lines_ex'), \
       patch.object(rl, 'draw_texture_pro'), patch.object(rl, 'draw_line_ex'):
    card.render(replace(state(), navigation=nav))
  instruction = [call.args for call in fonts.draw.call_args_list if call.args[1] == FontRole.SEMI_BOLD and call.args[2] == 20]
  assert len(instruction) == 2
  then_chip = rounded.call_args_list[1].args[0]
  assert max(args[4] + args[2] for args in instruction) < then_chip.y


def test_saved_favorite_revision_does_not_expand_navigation_card():
  card = NavigationCard(Mock(profile=Profile.COMPACT))
  observed = state()
  assert card.press(120, 40, observed)
  card.release(120, 40, observed)
  nav = message()
  nav.revision = 'favorite-added'
  refreshed = replace(observed, navigation=navigation_display(nav, now_ns=NOW, drive_id=DRIVE))
  assert refreshed.navigation.key == observed.navigation.key
  assert card.bounds(refreshed).width == 72
  assert card.collapsed


def test_replay_without_wall_anchor_omits_eta_but_keeps_recorded_navigation():
  fonts = Mock(profile=Profile.LARGE)
  fonts.measure.side_effect = lambda text, role, size: NS(width=len(text) * size * .48)
  card = NavigationCard(fonts, clock=lambda: None)
  with patch.object(card, '_icon', return_value=NS(width=100, height=100)), \
       patch.object(rl, 'draw_rectangle_rounded'), patch.object(rl, 'draw_rectangle_rounded_lines_ex'), patch.object(rl, 'draw_texture_pro'), \
       patch.object(rl, 'draw_line_ex'), patch.object(rl, 'draw_rectangle_rec'):
    card.render(state())
  text = ' '.join(call.args[0] for call in fonts.draw.call_args_list)
  assert 'Turn left onto Main Street' in text
  assert '400 ft' in text
  assert 'min' in text
  assert 'ETA' not in text


def test_replay_without_wall_anchor_omits_optional_hud_clock():
  from openpilot.starpilot.ui.onroad import OnroadView
  from openpilot.starpilot.ui.onroad_customization import CLOCK_WIDGET, default_document
  observed = state()
  document = default_document()
  document['layouts']['large'][CLOCK_WIDGET]['enabled'] = True
  observed = replace(observed, customization=document)
  view = OnroadView.__new__(OnroadView)
  view.personality = Mock()
  view.fonts = Mock(profile=Profile.LARGE)
  view.wall_clock = lambda: None
  view._clock(observed)
  view.fonts.draw.assert_not_called()


def test_then_maneuver_comes_from_the_next_instruction_and_card_shows_it_when_close():
  result = message()
  result.nextManeuver = {'maneuverType': 'turn', 'maneuverModifier': 'right', 'distanceMeters': 300}
  nav = navigation_display(result, now_ns=NOW, drive_id=DRIVE)
  assert nav is not None
  assert (nav.then_type, nav.then_modifier, nav.then_distance_m) == ('turn', 'right', 300.)
  assert require_value(navigation_display(message(), now_ns=NOW, drive_id=DRIVE)).then_type == ''
  fonts = Mock(profile=Profile.LARGE)
  fonts.measure.side_effect = lambda text, role, size: NS(width=len(text) * size * .48)
  card = NavigationCard(fonts, clock=lambda: datetime(2026, 10, 7, 15, 42))
  with patch.object(card, '_icon', return_value=NS(width=100, height=100)) as icon, \
       patch.object(rl, 'draw_rectangle_rounded'), patch.object(rl, 'draw_rectangle_rounded_lines_ex'), \
       patch.object(rl, 'draw_texture_pro'), patch.object(rl, 'draw_line_ex'), patch.object(rl, 'draw_rectangle_rec'):
    card.render(replace(state(), navigation=nav))
    assert 'Then' in [call.args[0] for call in fonts.draw.call_args_list]
    assert icon.call_count == 2
    fonts.draw.reset_mock()
    card.render(replace(state(), navigation=replace(nav, then_distance_m=900.)))
    assert 'Then' not in [call.args[0] for call in fonts.draw.call_args_list]


def test_progress_bar_tracks_the_longest_remaining_distance_per_trip():
  fonts = Mock(profile=Profile.LARGE)
  fonts.measure.side_effect = lambda text, role, size: NS(width=len(text) * size * .48)
  card = NavigationCard(fonts, clock=lambda: datetime(2026, 10, 7, 15, 42))
  observed = state()
  with patch.object(card, '_icon', return_value=NS(width=100, height=100)), \
       patch.object(rl, 'draw_rectangle_rounded') as rounded, patch.object(rl, 'draw_rectangle_rounded_lines_ex'), \
       patch.object(rl, 'draw_texture_pro'), patch.object(rl, 'draw_line_ex'):
    card.render(observed)
    card.render(replace(observed, navigation=replace(observed.navigation, remaining_distance_m=2150.)))
  track, fill = (call.args[0] for call in rounded.call_args_list[-2:])
  eta_width = len('ETA 3:50 PM') * 32 * .48
  assert track.width == pytest.approx(NAV_CARD_SIZE[0] - 48 - eta_width - 18), 'the bar stops short of the ETA beside it'
  assert fill.width == pytest.approx(track.width * .5)
  card.bounds(replace(observed, navigation=replace(observed.navigation, key=('other', 1))))
  assert card._total == 0



LANES = ((False, ('straight',), ''), (True, ('straight', 'right'), 'right'), (True, ('right',), 'right'))


def test_lanes_are_read_from_the_instruction():
  result = message()
  result.instruction = {**result.instruction.to_dict(), 'lanes': [
    {'active': False, 'directions': ['straight']}, {'active': True, 'directions': ['straight', 'right'], 'activeDirection': 'right'}]}
  assert require_value(navigation_display(result, now_ns=NOW, drive_id=DRIVE)).lanes == (
    (False, ('straight',), ''), (True, ('straight', 'right'), 'right'))
  assert require_value(navigation_display(message(), now_ns=NOW, drive_id=DRIVE)).lanes == ()


def test_lane_strip_shows_near_the_turn_and_replaces_the_then_chip():
  fonts = Mock(profile=Profile.LARGE)
  fonts.measure.side_effect = lambda text, role, size: NS(width=len(text) * size * .48)
  card = NavigationCard(fonts, clock=lambda: datetime(2026, 10, 7, 15, 42))
  nav = replace(state().navigation, lanes=LANES, then_type='turn', then_modifier='right', then_distance_m=300.)
  with patch.object(card, '_icon', return_value=NS(width=100, height=100)) as icon, \
       patch.object(rl, 'draw_rectangle_rounded') as rounded, patch.object(rl, 'draw_rectangle_rounded_lines_ex'), \
       patch.object(rl, 'draw_texture_pro') as textures, patch.object(rl, 'draw_line_ex'), patch.object(rl, 'draw_rectangle_rec'):
    card.render(replace(state(), navigation=nav))
    assert rounded.call_count == 1 + len(LANES) + 1, 'the card, one cell per lane and the progress track; no Then chip'
    assert 'Then' not in [call.args[0] for call in fonts.draw.call_args_list]
    assert textures.call_count == len(LANES), 'the lanes carry the maneuver; no separate icon'
    assert [call.args[0] for call in icon.call_args_list[1:]] == ['direction_turn_straight.png', 'direction_turn_right.png', 'direction_turn_right.png']
    rounded.reset_mock()
    card.render(replace(state(), navigation=replace(nav, distance_m=900., then_distance_m=1200.)))
    assert rounded.call_count == 1 + 1 + 1, 'too far for lanes: the card, the Then chip and the progress track'


def test_compact_navigation_widget_visibility_placement_and_touch():
  card, observed = NavigationCard(Mock(profile=Profile.COMPACT)), state()
  placed = observed.customization['layouts']['compact']['nav_card']
  rect = card.bounds(observed)
  assert (rect.x, rect.y, rect.width, rect.height) == (96, 16, 368, 142)
  assert card.press(100, 20, observed)
  placed['enabled'] = False
  assert card.bounds(observed) is None
  assert not card.press(100, 20, observed)
  placed.update(enabled=True, x=50, y=10)
  assert (card.bounds(observed).x, card.bounds(observed).y) == (50, 10)


@pytest.mark.parametrize('scale', [.5, 1, 1.5, 2])
def test_projection_navigation_resize_scales_draw_and_touch_together(scale):
  card, observed = NavigationCard(Mock(profile=Profile.LARGE)), replace(state(), viewport_width=1860)
  placed = observed.customization['layouts']['large']['nav_card']
  placed.update(x=100, y=500, width=round(NAV_CARD_SIZE[0] * scale), height=round(NAV_CARD_SIZE[1] * scale))
  bounds = card.bounds(observed)
  assert (bounds.width, bounds.height) == (placed['width'], placed['height'])
  assert card.press(bounds.x + bounds.width - 1, bounds.y + bounds.height - 1, observed)
  card.release(bounds.x + bounds.width - 1, bounds.y + bounds.height - 1, observed)
  collapsed = card.bounds(observed)
  assert collapsed.width == collapsed.height == 112 * scale
  assert collapsed.x + collapsed.width == bounds.x + bounds.width
  card.collapsed = False
  with patch.object(card, '_render_card') as draw, patch.object(rl, 'rl_push_matrix'), \
       patch.object(rl, 'rl_pop_matrix'), patch.object(rl, 'rl_translatef'), patch.object(rl, 'rl_scalef'):
    card.render(observed)
  drawn = draw.call_args.args[1]
  assert drawn.width == NAV_CARD_SIZE[0]
  assert drawn.height == pytest.approx(placed['height'] / scale)


def test_cue_replaces_the_then_chip_and_tints_the_border():
  fonts = Mock(profile=Profile.LARGE)
  fonts.measure.side_effect = lambda text, role, size: NS(width=len(text) * size * .48)
  card = NavigationCard(fonts, clock=lambda: datetime(2026, 10, 7, 15, 42))
  nav = replace(state().navigation, then_type='turn', then_modifier='right', then_distance_m=300.)
  with patch.object(card, '_icon', return_value=NS(width=100, height=100)), \
       patch.object(rl, 'draw_rectangle_rounded'), patch.object(rl, 'draw_rectangle_rounded_lines_ex') as border, \
       patch.object(rl, 'draw_texture_pro'), patch.object(rl, 'draw_line_ex'), patch.object(rl, 'draw_rectangle_rec'):
    card.render(replace(state(), navigation=replace(nav, cue='signalLeft')))
    drawn = [call.args[0] for call in fonts.draw.call_args_list]
    assert 'Signal left' in drawn and 'Then' not in drawn
    assert border.call_args.args[3] == 4
    fonts.draw.reset_mock()
    card.render(replace(state(), navigation=nav))
    drawn = [call.args[0] for call in fonts.draw.call_args_list]
    assert 'Then' in drawn and 'Signal left' not in drawn
    assert border.call_args.args[3] == 2


@pytest.mark.parametrize('profile', [Profile.LARGE, Profile.COMPACT])
def test_cue_keeps_its_words_beside_a_shorter_lane_strip(profile):
  fonts = Mock(profile=profile)
  fonts.measure.side_effect = lambda text, role, size: NS(width=len(text) * size * .48)
  card = NavigationCard(fonts, clock=lambda: datetime(2026, 10, 7, 15, 42))
  nav = replace(state().navigation, lanes=LANES)
  def lane_cells(cue):
    with patch.object(card, '_icon', return_value=NS(width=100, height=100)), \
         patch.object(rl, 'draw_rectangle_rounded') as rounded, patch.object(rl, 'draw_rectangle_rounded_lines_ex'), \
         patch.object(rl, 'draw_texture_pro') as textures, patch.object(rl, 'draw_line_ex'), patch.object(rl, 'draw_rectangle_rec'):
      fonts.draw.reset_mock()
      card.render(replace(state(), navigation=replace(nav, cue=cue)))
      drawn = [call.args[0] for call in fonts.draw.call_args_list]
      cells = [call.args[0] for call in rounded.call_args_list[-1 - len(LANES):-1]]
      icons = [call.args[2] for call in textures.call_args_list]
      return drawn, cells, icons
  drawn, plain, _ = lane_cells('')
  assert 'Turn assist' not in drawn
  drawn, beside, icons = lane_cells('assist')
  assert 'Turn assist' in drawn
  chip = fonts.measure('Turn assist', FontRole.SEMI_BOLD, (20 if profile == Profile.COMPACT else 28) - 4).width + 24
  assert beside[0].x >= card.bounds(state()).x + (18 if profile == Profile.COMPACT else 24) + chip, 'the lanes start after the label'
  rect = card.bounds(state())
  right = rect.x + rect.width - (18 if profile == Profile.COMPACT else 24)
  assert beside[-1].x + beside[-1].width <= right + .01, 'and still end inside the card'
  assert beside[0].width <= plain[0].width + .01
  assert all(icon.width <= cell.width for icon, cell in zip(icons, beside, strict=True)), 'arrows fit their narrower cells'


@pytest.mark.parametrize('kind,modifier,text', [
  ('turn', 'left', 'Turn left'), ('turn', 'slightRight', 'Slight right'), ('turn', 'uturn', 'Make a U-turn'),
  ('fork', 'right', 'Keep right'), ('off ramp', '', 'Take exit'), ('on ramp', '', 'Take ramp'), ('merge', '', 'Merge'),
  ('turn', '', 'Turn'), ('', '', 'Next step'),
])
def test_unknown_distance_headline_names_the_maneuver(kind, modifier, text):
  from openpilot.starpilot.ui.navigation_state import maneuver_text
  assert maneuver_text(kind, modifier) == text


def test_unmatched_iphone_step_outlasts_the_usual_prompt_lifetime():
  nav = message()
  nav.source, nav.distanceKnown, nav.controlValid = 'phone:iphoneGoogleMaps', False, False
  later = NOW + 200_000_000_000
  nav.frameMonoTime, nav.observationMonoTime = later, later - 150_000_000_000
  assert require_value(navigation_display(nav, now_ns=later, drive_id=DRIVE)).text == 'Turn left onto Main Street'
  nav.source = 'phone:googleMaps'
  assert navigation_display(nav, now_ns=later, drive_id=DRIVE) is None


def test_exit_number_comes_from_the_instruction_but_never_a_roundabout():
  from openpilot.starpilot.ui.navigation_state import exit_number
  assert exit_number('Take exit 42B toward Main St', 'off ramp') == '42B'
  assert exit_number('Take Exit 12-A to I-15 N', 'fork') == '12-A'
  assert exit_number('At the roundabout, take exit 2', 'roundabout') == ''
  assert exit_number('Take the 2nd exit onto Elm St', 'rotary') == exit_number('Turn left onto Main Street', 'turn') == ''


def test_the_display_carries_the_route_once_and_the_exit():
  nav = message()
  nav.instruction.text = 'Take exit 42 toward Main St'
  nav.route = [{'latitude': 36.1 + i * 1e-3, 'longitude': -115.1} for i in range(5)]
  first = require_value(navigation_display(nav, now_ns=NOW, drive_id=DRIVE))
  again = require_value(navigation_display(nav, now_ns=NOW, drive_id=DRIVE))
  assert first.exit == '42' and first.route[0] == pytest.approx((36.1, -115.1)) and len(first.route) == 5
  assert again.route is first.route, 'the same route is converted once and shared'
  nav.status = 'arrived'
  arrived = require_value(navigation_display(nav, now_ns=NOW, drive_id=DRIVE))
  assert arrived.route == () and arrived.exit == ''


@pytest.mark.parametrize('profile', [Profile.LARGE, Profile.COMPACT])
def test_waiting_state_replaces_the_maneuver_with_a_short_noninteractive_card(profile):
  nav = message()
  nav.source, nav.phoneCardState, nav.status = 'phone:iphoneGoogleMaps', 'waiting', 'waitingForPhone'
  nav.observationMonoTime = NOW
  display = require_value(navigation_display(nav, now_ns=NOW, drive_id=DRIVE))
  assert display.waiting and display.text == 'Waiting for next direction' and not display.maneuver_type
  view = replace(state(), navigation=display)
  card = NavigationCard(Mock(profile=profile))
  bounds = card.bounds(view)
  assert bounds.height <= 54 and not card.press(bounds.x + 1, bounds.y + 1, view)
  nav.phoneCardState = 'completed'
  assert navigation_display(nav, now_ns=NOW, drive_id=DRIVE) is None


@pytest.mark.parametrize('profile', [Profile.LARGE, Profile.COMPACT])
def test_iphone_reminder_is_a_two_line_noninteractive_card(profile):
  nav = message()
  nav.source, nav.phoneCardState, nav.status, nav.enabled = 'phone:iphoneGoogleMaps', 'reminder', 'noDestination', False
  nav.observationMonoTime = NOW
  view = replace(state(), navigation=require_value(navigation_display(nav, now_ns=NOW, drive_id=DRIVE)))
  fonts, clock = Mock(profile=profile), [100.]
  card = NavigationCard(fonts, monotonic=lambda: clock[0])
  bounds = card.bounds(view)
  assert not card.press(bounds.x + 1, bounds.y + 1, view)
  with patch('openpilot.starpilot.ui.onroad_navigation.rl.draw_rectangle_rounded'), patch('openpilot.starpilot.ui.onroad_navigation._source_mark'):
    card.render(view)
    clock[0] = 119.9
    card.render(view)
  lines = fonts.draw.call_args_list
  assert len(lines) == 4 and all(bounds.y < line.args[4] < bounds.y + bounds.height - line.args[2] for line in lines)
  card.bounds(state())  # a route in between does not restart the 20 seconds
  clock[0] = 120.
  assert card.bounds(view) is None
  assert card.bounds(replace(view, navigation=replace(view.navigation, key=(view.navigation.key[0], DRIVE + 1)))) is not None


def test_iphone_reminder_time_starts_when_the_screen_first_draws_it():
  clock = [0.]
  card = NavigationCard(Mock(profile=Profile.LARGE), monotonic=lambda: clock[0])
  view = replace(state(), navigation=replace(state().navigation, waiting=True, reminder=True, text='a\nb'))
  assert card.bounds(view) is not None
  clock[0] = 300.
  assert card.bounds(view) is not None


def auto_hide_state(distance_m=2000., speed_mps=25., **changes):
  observed = state()
  observed.customization['navAutoHide'] = True
  nav = replace(observed.navigation, distance_m=distance_m, **changes)
  return replace(observed, speed_mps=speed_mps, navigation=nav)


def test_maneuver_needed_follows_speed_lanes_and_arrival():
  from openpilot.starpilot.ui.onroad_navigation import maneuver_needed
  nav = state().navigation
  assert maneuver_needed(replace(nav, distance_m=290.), 0.)
  assert not maneuver_needed(replace(nav, distance_m=310.), 0.)
  assert maneuver_needed(replace(nav, distance_m=590.), 30.)
  assert not maneuver_needed(replace(nav, distance_m=1100.), 60.)
  assert maneuver_needed(replace(nav, distance_m=1000.), 60.)
  assert maneuver_needed(replace(nav, distance_m=700., lanes=((True, ('right',), 'right'),)), 10.)
  assert maneuver_needed(replace(nav, distance_m=5000., arrived=True), None)
  assert not maneuver_needed(replace(nav, distance_m=400.), float('nan'))


def test_auto_hide_collapses_until_the_maneuver_is_near_and_stays_open_through_it():
  clock = [100.]
  card = NavigationCard(Mock(profile=Profile.COMPACT), monotonic=lambda: clock[0])
  far = auto_hide_state()
  chip = card.bounds(far)
  assert card.collapsed and (chip.x, chip.y, chip.width, chip.height) == (244, 18, 72, 72)
  card.bounds(auto_hide_state(distance_m=500.))
  assert not card.collapsed
  card.bounds(auto_hide_state(distance_m=200., speed_mps=4.))
  assert not card.collapsed
  card.bounds(auto_hide_state(distance_m=550., speed_mps=4.))
  assert not card.collapsed, 'slowing for the turn never re-collapses the same maneuver'
  card.bounds(auto_hide_state(distance_m=3000., text='Continue on Oak Avenue', modifier='straight'))
  assert card.collapsed


def test_auto_hide_tap_overrides_only_the_current_maneuver():
  clock = [100.]
  card = NavigationCard(Mock(profile=Profile.COMPACT), monotonic=lambda: clock[0])
  far = auto_hide_state()
  card.bounds(far)
  clock[0] += 10.
  chip = card.bounds(far)
  assert card.collapsed
  assert card.press(chip.x + 10, chip.y + 10, far)
  card.release(chip.x + 10, chip.y + 10, far)
  assert not card.collapsed
  assert card.bounds(far).width == 368 and not card.collapsed
  near = auto_hide_state(distance_m=200.)
  open_card = card.bounds(near)
  assert card.press(open_card.x + 20, open_card.y + 20, near)
  card.release(open_card.x + 20, open_card.y + 20, near)
  assert card.collapsed
  card.bounds(near)
  assert card.collapsed, 'a collapse tap holds for this maneuver'
  card.bounds(auto_hide_state(text='Turn right onto Pine Road', modifier='right'))
  assert card.collapsed
  card.bounds(auto_hide_state(distance_m=150., text='Turn right onto Pine Road', modifier='right'))
  assert not card.collapsed


@pytest.mark.parametrize('profile', [Profile.COMPACT, Profile.LARGE])
def test_auto_hide_is_opt_in(profile):
  clock = [100.]
  card = NavigationCard(Mock(profile=profile), monotonic=lambda: clock[0])
  observed = auto_hide_state()
  del observed.customization['navAutoHide']
  card.bounds(observed)
  clock[0] += 60.
  card.bounds(observed)
  assert not card.collapsed


def test_large_auto_hide_shows_the_turn_icon_until_the_maneuver_is_near():
  card = NavigationCard(Mock(profile=Profile.LARGE))
  far = replace(auto_hide_state(), viewport_width=1860)
  icon = card.bounds(far)
  assert card.collapsed and icon.width == icon.height == 112
  near = replace(auto_hide_state(distance_m=500.), viewport_width=1860)
  assert card.bounds(near).width == NAV_CARD_SIZE[0] and not card.collapsed
  with patch.object(card, '_glass_layer') as glass, patch.object(card, '_render_card') as draw:
    card.render(far)
    card.render_chip(far)
  glass.assert_not_called()
  draw.assert_called_once()


def test_auto_hide_fades_between_chip_and_card_and_respects_reduce_motion():
  from openpilot.starpilot.ui.onroad_navigation import CLOSE_S, OPEN_S
  clock = [100.]
  card = NavigationCard(Mock(profile=Profile.COMPACT), monotonic=lambda: clock[0])
  far = auto_hide_state()
  card.bounds(far)
  clock[0] += 10.
  card.bounds(far)
  card._animate(far)
  clock[0] += CLOSE_S / 2
  assert 0 < card._animate(far) < 1
  for _ in range(10):
    clock[0] += .05
    eased = card._animate(far)
  assert eased == 0
  near = auto_hide_state(distance_m=200.)
  card.bounds(near)
  clock[0] += OPEN_S / 2
  assert 0 < card._animate(near) < 1
  near.customization['reduceMotion'] = True
  clock[0] += .05
  assert card._animate(near) == 1


def test_nav_indicator_is_its_own_widget_and_pop_out_style_is_selectable():
  card = NavigationCard(Mock(profile=Profile.COMPACT), monotonic=lambda: 100.)
  far = auto_hide_state()
  far.customization['layouts']['compact']['nav_chip'].update(x=440, y=150)
  chip = card.bounds(far)
  assert (chip.x, chip.y) == (440, 150)
  near = replace(far, navigation=replace(far.navigation, distance_m=200.))
  opened = card.bounds(near)
  assert (opened.width, opened.height) == (368, 142)
  near.customization['navPopout'] = 'pill'
  pill = card.bounds(near)
  assert (pill.width, pill.height, pill.y) == (236, 72, 150) and pill.x + pill.width == 512, 'grows left near the right edge'
  far.customization['layouts']['compact']['nav_chip']['enabled'] = False
  hidden = card.bounds(replace(far, navigation=replace(far.navigation, text='Continue on Oak Avenue')))
  assert hidden.x < 0 and hidden.width == 0 and not card.press(0, 0, far), 'no indicator between turns when it is turned off'


def test_nav_indicator_joins_older_layouts_and_pop_out_validates():
  from openpilot.starpilot.ui.onroad_customization import DEFAULT_WIDGET_ORDER, default_document, validate_document
  document = default_document()
  assert document['layouts']['compact']['nav_chip'] == {'x': 244, 'y': 18, 'enabled': True}
  assert 'nav_chip' in DEFAULT_WIDGET_ORDER['compact']
  del document['layouts']['compact']['nav_chip']
  document['widgetOrder'] = {'compact': [key for key in DEFAULT_WIDGET_ORDER['compact'] if key != 'nav_chip']}
  restored = validate_document(document)
  assert restored['layouts']['compact']['nav_chip']['enabled'] and 'nav_chip' in restored['widgetOrder']['compact']
  document['navPopout'] = 'pill'
  assert validate_document(document)['navPopout'] == 'pill'
  document['navPopout'] = 'card'
  assert 'navPopout' not in validate_document(document)
  document['navPopout'] = 'tiny'
  with pytest.raises(ValueError, match='pop-out'):
    validate_document(document)


@pytest.mark.parametrize('changes', [{'waiting': True, 'maneuver_type': '', 'modifier': ''}, {'maneuver_type': '', 'modifier': ''}])
def test_a_phone_step_without_a_maneuver_never_loads_an_empty_icon(changes):
  observed = auto_hide_state(key=('phone:iphoneGoogleMaps', '', ''), **changes)
  card = NavigationCard(Mock(profile=Profile.COMPACT))
  card.bounds(observed)
  assert card._maneuver_icon(observed.navigation) is None
  with patch.object(card, '_glass_layer') as layer, patch.object(card, '_glass_style', return_value=True):
    card.render_chip(observed)
  assert layer.called is not observed.navigation.waiting
  with patch('openpilot.starpilot.ui.onroad_navigation.rl') as fake:
    card._render_chip(observed, NS(x=0, y=0, width=72, height=72))
  fake.draw_texture_pro.assert_not_called()


@pytest.mark.parametrize('profile', [Profile.COMPACT, Profile.LARGE])
def test_automatic_turn_signal_reminder_preserves_instruction(profile):
  fonts = Mock(profile=profile)
  fonts.measure.side_effect = lambda text, role, size: NS(width=len(text) * size * .48)
  card = NavigationCard(fonts)
  display = replace(state(), navigation=replace(require_value(state().navigation), cue='autoLeft'))
  with patch.object(card, '_icon', return_value=NS(width=100, height=100)), \
       patch.object(rl, 'draw_rectangle_rounded'), patch.object(rl, 'draw_rectangle_rounded_lines_ex'), patch.object(rl, 'draw_texture_pro'):
    card.render(display)
  text = ' '.join(call.args[0] for call in fonts.draw.call_args_list)
  assert 'Turning left on route - signal' in text
  assert 'Turn left onto Main Street' in text


def test_card_content_key_follows_what_the_card_shows():
  card = NavigationCard(Mock(profile=Profile.LARGE))
  nav = NavigationDisplay(('route', 1), 'Turn left onto Main Street', 'turn', 'left', 240., 4300., 510.)
  state = NS(navigation=nav, metric=False, customization={})
  key = card.content_key(state)
  assert card.content_key(NS(navigation=replace(nav, distance_m=241.), metric=False, customization={})) == key  # same 50 ft step
  for changed in (replace(nav, distance_m=200.), replace(nav, text='Turn right onto Oak Avenue'), replace(nav, cue='slowing'),
                  replace(nav, check_blind_spot=True), replace(nav, remaining_distance_m=3000.), replace(nav, remaining_seconds=900.)):
    assert card.content_key(NS(navigation=changed, metric=False, customization={})) != key
  assert card.content_key(NS(navigation=nav, metric=True, customization={})) != key
  card.collapsed = True
  assert card.content_key(state) != key
