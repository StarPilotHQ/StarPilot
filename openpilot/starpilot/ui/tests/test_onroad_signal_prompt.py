from dataclasses import replace
import os
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.values import CAR, ToyotaFlags
from openpilot.cereal import messaging
from openpilot.selfdrive.ui.soundd import AudibleAlert, Soundd, sound_list
from openpilot.starpilot.audio import navigation_chime
from openpilot.starpilot.audio.navigation_chime import NavigationChimes, PromptPublisher
from openpilot.starpilot.ui.onroad import OnroadView
from openpilot.starpilot.ui.onroad_customization import DEFAULT_WIDGET_ORDER, PROFILES, default_document, validate_document
from openpilot.starpilot.ui.onroad_state import AlertSize, OnroadAlert
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.shell import ShellMode
from openpilot.starpilot.ui.tests.test_onroad_navigation import DRIVE, message, state
from openpilot.starpilot.ui.tests.test_runtime_snapshot import NOW, RuntimeSnapshotAdapter, vehicle_ui


def road(cue):
  current = state()
  return replace(current, metric=True, navigation=replace(current.navigation, cue=cue, distance_m=80., maneuver_key=('a',)))


def view():
  result = OnroadView.__new__(OnroadView)
  result.fonts = Mock(profile=Profile.COMPACT)
  result.fonts.measure.side_effect = lambda text, role, size: NS(width=len(text) * size * .5)
  result.fonts.vertical_ink.return_value = (0, 32)
  result.camera_layer = None
  result._compact = Mock()
  return result


@pytest.mark.parametrize('cue,title', [('autoLeft', 'TURN LEFT'), ('autoRight', 'TURN RIGHT'),
                                       ('laneLeft', 'MOVE LEFT'), ('laneRight', 'MOVE RIGHT')])
def test_full_screen_arrow_and_distance(cue, title):
  renderer = view()
  with patch('openpilot.starpilot.ui.onroad_navigation.rl', Vector2=rl.Vector2, Color=rl.Color) as draw:
    renderer.render(road(cue))
  x, y, w, h, start, end = draw.draw_rectangle_gradient_v.call_args.args
  assert (x, y, w, h) == (0, 0, 536, 240) and 0 < start.a <= end.a < 255
  tip, a, b, _ = draw.draw_triangle.call_args.args
  assert (tip.x > w / 2) == cue.endswith('Right')
  assert tip.x == (max if cue.endswith('Right') else min)(tip.x, a.x, b.x)
  assert (a.x - tip.x) * (b.y - tip.y) < (a.y - tip.y) * (b.x - tip.x)
  assert draw.draw_ring.called == cue.startswith('auto')
  assert [call.args[0] for call in renderer.fonts.draw.call_args_list] == [title + ' - SIGNAL', 'in 80 m']


@pytest.mark.parametrize('cue', ['', 'signalLeft', 'signalRight', 'ready', 'assist', 'blindspot', 'slowing'])
def test_other_cues_never_take_over(cue):
  renderer = view()
  with patch('openpilot.starpilot.ui.onroad.render_signal_prompt') as draw:
    renderer.render(road(cue))
    draw.assert_not_called()


def test_prompt_clears_at_junction_or_when_a_native_alert_appears():
  renderer = view()
  active = road('autoRight')
  with patch('openpilot.starpilot.ui.onroad.render_signal_prompt') as draw:
    renderer.render(active)
    draw.assert_called_once()
    renderer.render(replace(active, navigation=None))
    renderer.render(replace(active, navigation=replace(active.navigation, distance_m=0.)))
    renderer.render(replace(active, alert=OnroadAlert(AlertSize.FULL, critical=True)))
    renderer.render(replace(active, alert=OnroadAlert(AlertSize.SMALL, 'Notice')))
    draw.assert_called_once()


@pytest.fixture
def route(tmp_path):
  ui = vehicle_ui(tmp_path / 'params')
  ui.CP = CarInterface.get_non_essential_params(CAR.TOYOTA_COROLLA_TSS2)
  ui.CP.openpilotLongitudinalControl = True
  ui.params.put_bool('NavAutoDrive', True, block=True)
  ui.sm['deviceState'].startedMonoTime = DRIVE
  car = messaging.new_message('carState').carState
  car.canValid, car.gearShifter, car.vEgo, car.vEgoCluster = True, 'drive', 10., 12.
  ui.sm.put('carState', car)
  ui.sm['selfdriveState'].enabled = True
  ui.sm.put('controlsState', NS(longControlState='off'))
  nav = message()
  nav.controlValid = True
  nav.instruction.distanceMeters = 60.
  ui.sm.put('starpilotNavigation', NS(navigation=nav))
  adapter = RuntimeSnapshotAdapter(ui)
  return ui, car, nav, lambda: adapter.build(ShellMode.ONROAD, now_ns=NOW).onroad.signal_prompt


def test_live_gate_and_blinker_dismissal(route):
  ui, car, _, prompt = route
  assert prompt().cue == 'autoLeft'
  car.leftBlinker = True
  assert prompt() is None
  car.leftBlinker = False
  ui.params.put_bool('NavAutoDrive', False, block=True)
  assert prompt() is None
  ui.params.put_bool('NavAutoDrive', True, block=True)
  ui.CP = CarInterface.get_non_essential_params(CAR.TOYOTA_CAMRY_TSS2)
  assert prompt().cue == 'autoLeft'
  ui.CP = CarInterface.get_non_essential_params(CAR.TOYOTA_CAMRY_TSS2)
  ui.CP.dashcamOnly = True
  assert prompt() is None


def test_lane_suggestion_clears_as_soon_as_driver_signals(route):
  ui, car, nav, prompt = route
  nav.instruction.maneuverModifier, nav.instruction.distanceMeters = 'right', 180.
  ui.sm.put('modelV2', messaging.new_message('modelV2').modelV2)
  with patch('openpilot.starpilot.navigation.lane_change.marked_lane', return_value=True):
    assert prompt().cue == 'laneRight'
    car.rightBlinker = True
    assert prompt() is None


@pytest.fixture
def publisher(monkeypatch):
  monkeypatch.setattr(navigation_chime, 'CHANNEL', f'testNavigationChime{os.getpid()}')
  sender = PromptPublisher()
  sender.socket = messaging.pub_sock(navigation_chime.CHANNEL)
  return sender


@pytest.fixture
def chimes(publisher):
  receiver = NavigationChimes()

  def play(nav, age=0):
    publisher.update(nav, NOW)
    return receiver.poll(NOW + age)

  return play


def test_chimes_follow_the_maneuver_and_advanced_time_to_turn(route, chimes):
  _, car, nav, prompt = route
  assert chimes(prompt()) == AudibleAlert.prompt
  assert chimes(prompt()) == AudibleAlert.none
  car.leftBlinker = True
  assert chimes(prompt()) == AudibleAlert.none
  car.leftBlinker = False
  nav.revision = 'new'
  nav.instruction.distanceMeters, nav.instruction.remainingDistanceMeters = 25., 4265.
  nav.frameMonoTime = NOW - 490_000_000
  assert chimes(prompt()) == AudibleAlert.none  # 20.1 m, still more than 2 s at 10 m/s
  nav.frameMonoTime = NOW - 500_000_000
  assert prompt().distance_m == 20.
  assert chimes(prompt()) == AudibleAlert.prompt
  assert chimes(prompt()) == AudibleAlert.none
  nav.frameMonoTime = NOW
  assert chimes(prompt()) == AudibleAlert.none
  nav.instruction.remainingDistanceMeters = 4000.  # another junction, same road name and direction
  assert chimes(prompt()) == AudibleAlert.prompt


def test_lane_and_turn_are_separate_prompts_and_empty_or_stale_is_silent(chimes):
  lane, turn = road('laneRight').signal_prompt, road('autoRight').signal_prompt
  assert chimes(road('').signal_prompt) == AudibleAlert.none
  assert chimes(lane, age=1_000_000_000) == AudibleAlert.none
  assert chimes(lane) == AudibleAlert.prompt
  assert chimes(replace(lane, distance_m=5.)) == AudibleAlert.none
  assert chimes(turn) == AudibleAlert.prompt
  assert chimes(lane) == AudibleAlert.none
  assert chimes(turn) == AudibleAlert.none
  late = replace(turn, maneuver_key=('b',), turn_imminent=True)
  assert chimes(late) == AudibleAlert.prompt
  assert chimes(replace(late, turn_imminent=False)) == AudibleAlert.none


def test_dismissal_cancels_unplayed_chime(publisher):
  receiver = NavigationChimes()
  publisher.update(road('autoLeft').signal_prompt, NOW)
  publisher.update(None, NOW + 1)
  assert receiver.poll(NOW + 2) == AudibleAlert.none


def test_soundd_keeps_native_priority_and_uses_only_one_shot_sounds(route, tmp_path, publisher):
  ui, _, _, prompt = route
  ui.params.put('CarParams', ui.CP.to_bytes(), block=True)
  sound = Soundd(ui.params, pack_root=tmp_path)
  sound.refresh_saved_volumes(1.)
  assert sound.navigation_chimes is not None
  sm = messaging.SubMaster(['selfdriveState'])
  sm.updated['selfdriveState'] = True
  sm.data['selfdriveState'] = messaging.new_message('selfdriveState').selfdriveState
  with patch('openpilot.selfdrive.ui.soundd.time.monotonic_ns', return_value=NOW):
    publisher.update(prompt(), NOW)
    sm['selfdriveState'].alertSound = 'warningImmediate'
    sound.get_audible_alert(sm)
    assert sound.current_alert == AudibleAlert.warningImmediate
    sm['selfdriveState'].alertSound = 'none'
    alert = AudibleAlert.prompt
    assert sound_list[alert][0] == 'warning.wav'
    for imminent in (False, True):
      publisher.update(replace(prompt(), turn_imminent=imminent), NOW)
      sound.get_audible_alert(sm)
      assert sound.current_alert == alert and sound_list[alert][1] == 1
      assert sound.alert_volume_key(alert) == 'PromptVolume'
      assert sound.get_sound_data(len(sound.loaded_sounds[alert])).any()
      assert not sound.get_sound_data(4096).any()
  ui.params.put_bool('NavAutoDrive', False, block=True)
  sound.refresh_saved_volumes(2.)
  assert sound.navigation_chimes is None


def test_cars_without_sensors_are_told_to_check(route):
  ui, _, nav, prompt = route
  nav.instruction.maneuverModifier, nav.instruction.distanceMeters = 'right', 180.
  ui.sm.put('modelV2', messaging.new_message('modelV2').modelV2)
  with patch('openpilot.starpilot.navigation.lane_change.marked_lane', return_value=True):
    ui.CP = CarInterface.get_non_essential_params(CAR.TOYOTA_CAMRY_TSS2)
    assert prompt().check_blind_spot
    ui.CP.flags |= int(ToyotaFlags.HAS_BSM)
    assert not prompt().check_blind_spot
  renderer = view()
  with patch('openpilot.starpilot.ui.onroad_navigation.rl', Vector2=rl.Vector2, Color=rl.Color):
    state = road('laneRight')
    renderer.render(replace(state, navigation=replace(state.navigation, check_blind_spot=True)))
  assert [call.args[0] for call in renderer.fonts.draw.call_args_list] == ['MOVE RIGHT - SIGNAL', 'in 80 m - check blind spot']


def placed_road(cue, profile='compact', **settings):
  current = road(cue)
  document = default_document()
  document['layouts'][profile]['signal_prompt'].update(settings)
  return replace(current, customization=validate_document(document))


@pytest.mark.parametrize('settings,turn,lane', [({}, True, True), ({'enabled': False}, False, False),
                                                ({'turns': False}, False, True), ({'lanes': False}, True, False)])
def test_suggestions_follow_their_switches(settings, turn, lane):
  assert bool(placed_road('autoLeft', **settings).shown_signal_prompt(Profile.COMPACT)) is turn
  assert bool(placed_road('laneRight', **settings).shown_signal_prompt(Profile.COMPACT)) is lane
  assert placed_road('autoLeft', **settings).shown_signal_prompt(Profile.LARGE) is not None


@pytest.mark.parametrize('size,box', [('medium', (280, 140)), ('small', (220, 110))])
def test_card_draws_at_its_saved_place_and_leaves_the_road_usable(size, box):
  renderer, current = view(), placed_road('autoRight', size=size, x=40, y=50)
  with patch('openpilot.starpilot.ui.onroad_navigation.rl', Vector2=rl.Vector2, Color=rl.Color, Rectangle=rl.Rectangle) as draw, \
       patch('openpilot.starpilot.ui.onroad.rl') as placed:
    renderer.render(current)
  placed.rl_translatef.assert_called_once_with(40, 50, 0)
  placed.rl_pop_matrix.assert_called_once()
  card = draw.draw_rectangle_rounded.call_args.args[0]
  assert (card.width, card.height) == box
  draw.draw_rectangle_gradient_v.assert_not_called()
  assert not current.signal_prompt_covers(Profile.COMPACT)
  assert road('autoRight').signal_prompt_covers(Profile.COMPACT)


def test_large_card_keeps_its_center_when_the_sidebar_closes():
  renderer, current = view(), placed_road('autoRight', 'large', size='medium')
  renderer.fonts.profile, renderer._large = Profile.LARGE, Mock()
  renderer._traffic_presentation, renderer.projection_viewport = (lambda state: state), None
  with patch('openpilot.starpilot.ui.onroad.render_signal_prompt'), patch('openpilot.starpilot.ui.onroad.rl') as placed:
    for width in (1860, 2160):
      renderer.render(replace(current, viewport_width=width))
  assert [call.args[0] for call in placed.rl_translatef.call_args_list] == [570, 720]


def test_saved_layouts_gain_the_full_screen_suggestion_above_the_turn_card():
  older = default_document()
  older['widgetOrder'] = {profile: [key for key in DEFAULT_WIDGET_ORDER[profile] if key != 'signal_prompt'] for profile in older['layouts']}
  for layout in older['layouts'].values():
    del layout['signal_prompt']
  result = validate_document(older)
  for profile, layout in result['layouts'].items():
    assert layout['signal_prompt'] == PROFILES[profile]['widgets']['signal_prompt']['default']
    assert layout['signal_prompt']['size'] == 'full' and 'signal_prompt' in result['widgetOrder'][profile]
    order = result['widgetOrder'][profile]
    assert order.index('signal_prompt') == order.index('nav_card') + 1


@pytest.mark.parametrize('field,bad', [('turns', 1), ('chime', None), ('size', 'huge'), ('x', 400)])
def test_bad_suggestion_settings_are_rejected(field, bad):
  document = default_document()
  document['layouts']['compact']['signal_prompt'][field] = bad
  with pytest.raises(ValueError):
    validate_document(document)


@pytest.mark.parametrize('profile,bounds', [(Profile.COMPACT, (164, 93, 142, 42)), (Profile.LARGE, (600, 700, 254, 72))])
def test_suggestion_never_blocks_road_cards(profile, bounds):
  from openpilot.starpilot.software.zerog_views import road_clear
  current = state()
  document = default_document()
  for key, widget in document['layouts'][str(profile)].items():
    widget['enabled'] = key == 'signal_prompt'
  assert road_clear(replace(current, customization=document, viewport_width=1860), profile, bounds)


def test_card_draws_in_its_saved_layer():
  renderer, current = view(), placed_road('autoRight', size='small')
  current.customization['widgetOrder'] = {'compact': ['signal_prompt', 'nav_card']}
  with patch('openpilot.starpilot.ui.onroad.render_signal_prompt') as draw, patch('openpilot.starpilot.ui.onroad.rl'):
    renderer.render(current)
    draw.assert_not_called()
    renderer._signal_prompt(current)
    draw.assert_called_once()
