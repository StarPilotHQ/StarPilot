"""CPU-only screen persistence and isolated AA placement document."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from openpilot.starpilot.system.starport.display_profile import record_screen, read_screen
from openpilot.starpilot.system.starport.projection_layout import (
  default_layout, default_layout_for_viewport, validate_layout, validate_layout_for_viewport, decode_layout, layout_metadata,
  layout_metadata_for_viewport,
  projection_customization, ProjectionLayoutSource,
  PROJECTION_WIDGETS, NAV_CARD, NAV_MAP, FAVORITE_WIDGETS, BOOKMARK_WIDGET, CAR_EXIT, ACTION_WIDGETS, placement_size,
)
from openpilot.starpilot.ui.onroad_customization import CLOCK_WIDGET, MODE_WIDGET, STOPPED_TIMER_WIDGET, default_document, customization_metadata, NAV_CARD_SIZE
from openpilot.starpilot.saved_document import commit_exact

SCREEN = {'version': 1, 'width': 1280, 'height': 720, 'margin_width': 0,
          'margin_height': 240, 'fps': 60, 'config_index': 0}


class TestProjectionLayout(unittest.TestCase):
  def test_square_screens_with_bottom_taskbar_keep_default_layout_inside_canvas(self):
    for width, height, margin_width, margin_height in ((800, 480, 320, 0), (1280, 720, 560, 0),
                                                     (1920, 1080, 840, 0), (1280, 720, 608, 48)):
      screen = SCREEN | {'width': width, 'height': height, 'margin_width': margin_width, 'margin_height': margin_height}
      with self.subTest(screen=screen):
        document = default_layout(screen)
        self.assertEqual(document['canvas'], {'width': 1860, 'height': 1860})
        self.assertEqual(validate_layout(document, screen), document)
        self.assertEqual(decode_layout(json.dumps(document).encode(), screen), document)
        metadata = layout_metadata(screen)
        placed, widget = document['widgets']['torque_bar'], metadata['widgets']['torque_bar']
        for axis, extent in (('x', 'width'), ('y', 'height')):
          self.assertGreaterEqual(placed[axis], metadata['bounds'][axis])
          self.assertLessEqual(placed[axis] + widget[extent], metadata['bounds'][axis] + metadata['bounds'][extent])

  def test_saved_layout_survives_a_new_widget_and_a_stale_one(self):
    document = default_layout(SCREEN)
    document['widgets']['steering_wheel'].update(x=500, y=400, enabled=False)
    del document['widgets']['weather']
    document['widgets']['retired_widget'] = {'x': 0, 'y': 0, 'enabled': True}
    document['widgets']['nav_card']['x'] = 99999
    decoded = decode_layout(json.dumps(document).encode(), SCREEN)
    self.assertEqual({key: decoded['widgets']['steering_wheel'][key] for key in ('x', 'y', 'enabled')}, {'x': 500, 'y': 400, 'enabled': False})
    self.assertEqual(decoded['widgets']['weather'], default_layout(SCREEN)['widgets']['weather'])
    self.assertNotIn('retired_widget', decoded['widgets'])
    metadata = layout_metadata(SCREEN)
    bounds, card = metadata['bounds'], metadata['widgets']['nav_card']
    self.assertEqual(decoded['widgets']['nav_card']['x'], bounds['x'] + bounds['width'] - card['width'])

  def test_salvage_still_rejects_a_different_screen(self):
    document = default_layout(SCREEN)
    document['canvas'] = {'width': 1, 'height': 1}
    with self.assertRaises(ValueError):
      decode_layout(json.dumps(document).encode(), SCREEN)

  def test_uniden_scale_counts_toward_bounds_and_pulls_old_overhang_back_in(self):
    document = default_layout(SCREEN)
    bounds = layout_metadata(SCREEN)['bounds']
    document['widgets']['uniden_alerts'].update(y=774, scale=130)
    placed = validate_layout(document, SCREEN)['widgets']['uniden_alerts']
    self.assertEqual(placed['y'], bounds['y'] + bounds['height'] - round(260 * 1.3))
    self.assertEqual(validate_layout(validate_layout(document, SCREEN), SCREEN)['widgets']['uniden_alerts'], placed)

  def test_unsaved_layer_order_draws_the_editor_default(self):
    document = default_layout(SCREEN)
    self.assertNotIn('widgetOrder', document)
    order = projection_customization(document, default_document())['widgetOrder']['large']
    self.assertEqual(order, layout_metadata(SCREEN)['widgetOrder'])
    self.assertLess(order.index(NAV_MAP), order.index('pip_right'))
    saved = [NAV_MAP, *(key for key in order if key != NAV_MAP)][::-1]
    self.assertEqual(projection_customization({**document, 'widgetOrder': saved}, default_document())['widgetOrder']['large'], saved)

  def test_sources_keep_the_card_where_it_fits_on_each_projection_screen(self):
    for viewport in ((1860, 1080), (2880, 1080), (1920, 1440)):
      for separate in (False, True):
        with self.subTest(viewport=viewport, separate=separate):
          document = default_layout_for_viewport(viewport, {'speedSources': True, 'speedSourcesCard': separate})
          self.assertEqual(validate_layout_for_viewport(document, viewport), document)
          document['widgets']['cruise_limits']['y'] = 200
          saved = validate_layout_for_viewport(document, viewport)
          self.assertEqual(saved['widgets']['cruise_limits']['y'], 200)
          self.assertEqual(validate_layout_for_viewport(saved, viewport), saved)

  def test_v4_large_sign_migration_clamps_old_bottom_placement_and_drops_actions(self):
    document = default_layout(SCREEN)
    document['version'] = 4
    bounds = layout_metadata(SCREEN)['bounds']
    bottom = bounds['y'] + bounds['height']
    document['widgets']['cruise_limits']['y'] = bottom - 132
    document['widgets']['speed_limit_actions'] = {'x': 250, 'y': 400, 'enabled': True}
    document['widgetOrder'] = [*layout_metadata(SCREEN)['widgetOrder'][:-1], 'speed_limit_actions', 'car_exit']
    before = copy.deepcopy(document)
    migrated = validate_layout(document, SCREEN)
    self.assertEqual(document, before)
    self.assertEqual(migrated['version'], 7)
    self.assertEqual(migrated['widgets']['cruise_limits']['y'], bottom - 252)
    self.assertNotIn('speed_limit_actions', migrated['widgets'])
    self.assertEqual(migrated['widgetOrder'], layout_metadata(SCREEN)['widgetOrder'])
    self.assertEqual(validate_layout(migrated, SCREEN), migrated)

  def test_v5_portrait_upgrade_with_hidden_actions_makes_room_for_the_sign_chooser(self):
    document = default_layout(SCREEN)
    document['version'] = 5
    bottom = sum(layout_metadata(SCREEN)['bounds'][key] for key in ('y', 'height'))
    document['widgets']['cruise_limits']['y'] = bottom - 168
    document['widgets']['speed_limit_actions'] = {'x': 250, 'y': 400, 'enabled': False}
    before = copy.deepcopy(document)
    migrated = validate_layout(document, SCREEN)
    expected = copy.deepcopy(document)
    del expected['widgets']['speed_limit_actions']
    expected['version'] = 7
    expected['widgets']['cruise_limits']['y'] = bottom - 252
    self.assertEqual(document, before)
    self.assertEqual(migrated, expected)
    self.assertEqual(validate_layout(migrated, SCREEN), migrated)

  def test_jetlink_widget_migrates_and_preserves_placement_and_order(self):
    document = default_layout(SCREEN)
    expected = document['widgets'].pop('jetlink_status')
    self.assertFalse(expected['enabled'])
    document['widgetOrder'] = [key for key in layout_metadata(SCREEN)['widgetOrder'] if key != 'jetlink_status']
    document['widgets']['current_speed']['x'] += 20
    before = copy.deepcopy(document)
    migrated = validate_layout(document, SCREEN)
    self.assertEqual(document, before)
    self.assertEqual(migrated['widgets']['jetlink_status'], expected)
    self.assertEqual(migrated['widgetOrder'], [*before['widgetOrder'][:-1], 'jetlink_status', CAR_EXIT])
    migrated['widgets']['jetlink_status'].update(enabled=True, x=700, y=500)
    decoded = decode_layout(json.dumps(migrated).encode(), SCREEN)
    base = default_document()
    converted = projection_customization(decoded, base)
    self.assertEqual(converted['layouts']['large']['jetlink_status'], migrated['widgets']['jetlink_status'])
    self.assertFalse(base['layouts']['large']['jetlink_status']['enabled'])
    self.assertNotIn('jetlink_status', converted['layouts']['compact'])

  def test_exit_defaults_and_monitor_scaling_preserve_saved_appearance(self):
    document = default_layout(SCREEN)
    metadata = layout_metadata(SCREEN)
    self.assertEqual(document['widgets'][CAR_EXIT]['opacity'], 75)
    self.assertIs(document['widgets'][CAR_EXIT]['background'], False)
    self.assertIs(document['widgets'][CAR_EXIT]['enabled'], True)
    self.assertEqual(metadata['widgets'][CAR_EXIT]['opacity']['default'], 75)
    document['widgets'][CAR_EXIT].update(opacity=60, background=True)
    monitor = document['widgets']['driver_monitor']
    self.assertEqual(monitor['size'], 128)
    monitor.update(x=700, y=600)
    del monitor['size']
    restored = validate_layout(document, SCREEN)
    self.assertEqual(restored['widgets']['driver_monitor'], {'x': 732, 'y': 632, 'enabled': True, 'size': 128})
    self.assertEqual(restored['widgets'][CAR_EXIT], document['widgets'][CAR_EXIT])
    self.assertEqual(validate_layout(restored, SCREEN), restored)
    for size in (64, 192):
      restored['widgets']['driver_monitor']['size'] = size
      decoded = decode_layout(json.dumps(restored).encode(), SCREEN)
      projected = projection_customization(decoded, default_document())
      self.assertEqual(projected['layouts']['large']['driver_monitor']['size'], size)
      self.assertEqual(placement_size('driver_monitor', metadata['widgets']['driver_monitor'], decoded['widgets']['driver_monitor']), (size, size))
    for size in (63, 193, True, 128.5):
      restored['widgets']['driver_monitor']['size'] = size
      with self.assertRaises(ValueError):
        validate_layout(restored, SCREEN)

  def test_stopped_timer_migrates_and_keeps_independent_placement_and_order(self):
    document = default_layout(SCREEN)
    metadata = layout_metadata(SCREEN)
    expected = document['widgets'].pop(STOPPED_TIMER_WIDGET)
    self.assertFalse(expected['enabled'])
    self.assertEqual((metadata['widgets'][STOPPED_TIMER_WIDGET]['width'],
                      metadata['widgets'][STOPPED_TIMER_WIDGET]['height']), (660, 168))
    document['widgetOrder'] = [key for key in metadata['widgetOrder'] if key != STOPPED_TIMER_WIDGET]
    document['widgets']['current_speed']['x'] += 20
    before = copy.deepcopy(document)
    migrated = validate_layout(document, SCREEN)
    self.assertEqual(document, before)
    self.assertEqual(migrated['widgets'][STOPPED_TIMER_WIDGET], expected)
    self.assertEqual(migrated['widgets']['current_speed'], document['widgets']['current_speed'])
    self.assertEqual(migrated['widgetOrder'], [*document['widgetOrder'][:-1], STOPPED_TIMER_WIDGET, CAR_EXIT])
    migrated['widgets'][STOPPED_TIMER_WIDGET].update(enabled=True, x=450, y=600)
    decoded = decode_layout(json.dumps(migrated).encode(), SCREEN)
    base = default_document()
    converted = projection_customization(decoded, base)
    self.assertEqual(converted['layouts']['large'][STOPPED_TIMER_WIDGET], {'enabled': True, 'x': 450, 'y': 600})
    self.assertEqual(converted['layouts']['compact'], base['layouts']['compact'])
    self.assertFalse(base['layouts']['compact'][STOPPED_TIMER_WIDGET]['enabled'])

  def test_bookmark_is_opt_in_and_upgrades_existing_layouts_without_changing_them(self):
    document = default_layout(SCREEN)
    metadata = layout_metadata(SCREEN)
    bookmark = document['widgets'].pop(BOOKMARK_WIDGET)
    self.assertFalse(bookmark['enabled'])
    self.assertEqual((bookmark['opacity'], bookmark['background'], bookmark['display']), (100, True, 'words'))
    document['widgets']['current_speed']['x'] += 20
    document['widgetOrder'] = [key for key in metadata['widgetOrder'] if key != BOOKMARK_WIDGET]
    original = copy.deepcopy(document)
    migrated = validate_layout(document, SCREEN)
    self.assertEqual(document, original)
    self.assertEqual(migrated['widgets'].pop(BOOKMARK_WIDGET), bookmark)
    self.assertEqual(migrated['widgets'], original['widgets'])
    self.assertEqual(migrated['widgetOrder'], [*original['widgetOrder'][:-1], BOOKMARK_WIDGET, CAR_EXIT])
    bookmark.update(enabled=True, display='icons', opacity=35, background=False, x=2740)
    migrated['widgets'][BOOKMARK_WIDGET] = bookmark
    self.assertEqual(placement_size(BOOKMARK_WIDGET, metadata['widgets'][BOOKMARK_WIDGET], bookmark), (110, 110))
    self.assertEqual(validate_layout(migrated, SCREEN), migrated)
    self.assertEqual(decode_layout(json.dumps(migrated).encode(), SCREEN), migrated)

  def test_action_appearance_migrates_and_survives_serialization(self):
    document = default_layout(SCREEN)
    for key in ACTION_WIDGETS:
      document['widgets'][key].pop('opacity')
      document['widgets'][key].pop('background')
    original = copy.deepcopy(document)
    migrated = validate_layout(document, SCREEN)
    self.assertEqual(document, original)
    for key in ACTION_WIDGETS:
      self.assertEqual(migrated['widgets'][key], {**document['widgets'][key], 'opacity': 100, 'background': True})
    for key, opacity in zip(ACTION_WIDGETS, (0, 45, 70, 100), strict=True):
      migrated['widgets'][key].update(opacity=opacity, background=False)
    decoded = decode_layout(json.dumps(migrated).encode(), SCREEN)
    self.assertEqual(decoded, migrated)
    projected = projection_customization(decoded, default_document())
    for key in ACTION_WIDGETS:
      self.assertEqual(projected['layouts']['large'][key], migrated['widgets'][key])

  def test_action_appearance_is_strictly_validated(self):
    for key in ACTION_WIDGETS:
      for field, values in [('opacity', (-1, 101, 50.5, True, None, '50')), ('background', (0, 1, None, 'false', [], {}))]:
        for value in values:
          document = default_layout(SCREEN)
          document['widgets'][key][field] = value
          with self.subTest(key=key, field=field, value=value), self.assertRaises(ValueError):
            validate_layout(document, SCREEN)

  def test_gamma_trial_is_opt_in_and_strictly_boolean(self):
    document = default_layout(SCREEN)
    self.assertFalse(document['largeUiGammaTrial'])
    document['largeUiGammaTrial'] = True
    self.assertTrue(validate_layout(document, SCREEN)['largeUiGammaTrial'])
    document.pop('largeUiGammaTrial')
    self.assertFalse(validate_layout(document, SCREEN)['largeUiGammaTrial'])
    for value in (1, 0, 'true', None, [], {}):
      with self.subTest(value=value), self.assertRaises(ValueError):
        validate_layout({**document, 'largeUiGammaTrial': value}, SCREEN)

  def test_border_switches_are_separate_and_strictly_boolean(self):
    document = default_layout(SCREEN)
    self.assertIs(document['blindSpotBorder'], False)
    self.assertIs(document['signalBorder'], False)
    for key in ('blindSpotBorder', 'signalBorder', 'hidePersonalityAlerts', 'wheelPedalFeedback', 'leadIndicator', 'mapNorthUp'):
      older = {k: v for k, v in document.items() if k != key}
      self.assertEqual(validate_layout(older, SCREEN)[key], document[key], 'older layouts get the defaults')
      flipped = validate_layout({**document, key: not document[key]}, SCREEN)
      self.assertEqual(flipped[key], not document[key])
      for value in (1, 0, 'true', None, [], {}):
        with self.subTest(key=key, value=value), self.assertRaises(ValueError):
          validate_layout({**document, key: value}, SCREEN)

  def test_legacy_personality_choice_cannot_override_shared_preference(self):
    from openpilot.starpilot.system.starport.projection_layout import projection_appearance
    from openpilot.starpilot.ui.appearance_preferences import OnroadAppearance
    for old_value in (False, True):
      saved = validate_layout({**default_layout(SCREEN), 'hidePersonalityAlerts': old_value,
                               'wheelPedalFeedback': True}, SCREEN)
      round_trip = decode_layout(json.dumps(saved).encode(), SCREEN)
      self.assertEqual(round_trip, saved)
      for shared_value in (False, True):
        actual = projection_appearance(OnroadAppearance(hide_personality_alerts=shared_value), round_trip)
        self.assertIs(actual.hide_personality_alerts, shared_value)
        self.assertTrue(actual.wheel_pedal_feedback)

  def test_lead_info_starts_off_and_takes_only_known_choices(self):
    document = default_layout(SCREEN)
    self.assertEqual((document['leadIndicator'], document['leadInfo']), (False, 'Off'))
    older = {k: v for k, v in document.items() if k not in ('leadIndicator', 'leadInfo')}
    self.assertEqual(validate_layout(older, SCREEN), document, 'older layouts get the lead defaults')
    for choice in ('Off', 'Distance', 'Speed', 'Relative speed'):
      self.assertEqual(validate_layout({**document, 'leadInfo': choice}, SCREEN)['leadInfo'], choice)
    for value in ('speed', 'Both', 1, True, None, [], {}):
      with self.subTest(value=value), self.assertRaises(ValueError):
        validate_layout({**document, 'leadInfo': value}, SCREEN)

  def test_blind_spot_camera_migrates_and_survives_serialization(self):
    document = default_layout(SCREEN)
    self.assertIs(document.pop('blindSpotCamera'), False)
    self.assertIs(validate_layout(document, SCREEN)['blindSpotCamera'], False)
    document['blindSpotCamera'] = True
    self.assertEqual(decode_layout(json.dumps(document).encode(), SCREEN), document)
    for value in (1, 0, 'true', None, [], {}):
      with self.subTest(value=value), self.assertRaises(ValueError):
        validate_layout({**document, 'blindSpotCamera': value}, SCREEN)

  def test_screen_roundtrip_omits_identity(self):
    with tempfile.TemporaryDirectory() as directory:
      path = Path(directory) / 'screen.json'
      self.assertIsNone(read_screen(path))
      record_screen({**SCREEN, 'channel': 2, 'address': 'private'}, path)
      self.assertEqual(read_screen(path), SCREEN)
      self.assertNotIn('private', path.read_text())
      self.assertEqual(path.stat().st_mode & 0o777, 0o600)
      path.write_bytes(b'x' * 2049)
      self.assertIsNone(read_screen(path))

  def test_invalid_geometry_never_overwrites_last_good(self):
    with tempfile.TemporaryDirectory() as directory:
      path = Path(directory) / 'screen.json'
      record_screen(SCREEN, path)
      for change in [{'margin_height': 720}, {'width': 999}, {'fps': True}]:
        with self.assertRaises(ValueError):
          record_screen({**SCREEN, **change}, path)
      self.assertEqual(read_screen(path), SCREEN)

  def test_dynamic_defaults_and_native_metadata_unchanged(self):
    original = customization_metadata()
    document = default_layout(SCREEN)
    self.assertEqual(document['canvas'], {'width': 2880, 'height': 1080})
    self.assertEqual(validate_layout(document, SCREEN), document)
    self.assertEqual(layout_metadata(SCREEN)['reservedZones'], [])
    self.assertEqual(customization_metadata(), original)

  def test_overlap_allowed_and_edges_finite_enforced(self):
    document = default_layout(SCREEN)
    document['widgets']['driver_monitor'].update(x=88, y=75)
    validate_layout(document, SCREEN)
    for number in [float('nan'), float('inf'), -1, True, 99999]:
      broken = copy.deepcopy(document)
      broken['widgets']['current_speed']['x'] = number
      with self.assertRaises(ValueError):
        validate_layout(broken, SCREEN)
    with self.assertRaises(ValueError):
      decode_layout(b'{"version":1,"version":1}', SCREEN)

  def test_cruise_background_opacity_and_sources_are_starport_settings(self):
    from openpilot.starpilot.system.starport.projection_layout import (
      default_layout_for_viewport, projection_customization, validate_layout_for_viewport)
    from openpilot.starpilot.ui.onroad_customization import rgba
    layout = default_layout_for_viewport((1920, 1080))
    self.assertEqual(layout['widgets']['cruise_limits']['opacity'], 0)
    self.assertNotIn('size', layout['widgets']['cruise_limits'])
    self.assertEqual(layout['widgets']['cruise_limits']['scale'], 100)
    self.assertIs(layout['speedSources'], False)
    self.assertIs(layout['showMaxSpeed'], True)
    self.assertEqual(layout['speedAlign'], 'left')
    base = default_document()
    solid = rgba(base, 'cardFill', 'large', 'cruise_limits')
    native = projection_customization(layout, base)
    self.assertEqual(rgba(native, 'cardFill', 'large', 'cruise_limits'), solid)
    self.assertIs(native['showMaxSpeed'], True)
    self.assertEqual(native['layouts']['large']['cruise_limits']['opacity'], 0)
    layout['widgets']['cruise_limits'].update(opacity=40, scale=110)
    layout['speedSources'] = True
    layout['showMaxSpeed'] = False
    native = projection_customization(validate_layout_for_viewport(layout, (1920, 1080)), base)
    self.assertEqual(rgba(native, 'cardFill', 'large', 'cruise_limits'), solid)
    self.assertEqual(rgba(native, 'text', 'large', 'cruise_limits'), rgba(base, 'text', 'large', 'cruise_limits'))
    self.assertIs(native['speedSources'], True)
    self.assertIs(native['showMaxSpeed'], False)
    self.assertEqual((native['layouts']['large']['cruise_limits']['opacity'],
                      native['layouts']['large']['cruise_limits']['scale']), (40, 110))
    saved = copy.deepcopy(layout)
    for field in ('opacity', 'scale'):
      del saved['widgets']['cruise_limits'][field]
    saved['widgets']['cruise_limits']['size'] = 'vertical'
    del saved['speedSources']
    del saved['showMaxSpeed']
    restored = validate_layout_for_viewport(saved, (1920, 1080))
    self.assertEqual((restored['widgets']['cruise_limits']['opacity'],
                      restored['widgets']['cruise_limits']['scale'],
                      restored['speedSources'], restored['showMaxSpeed']), (0, 100, False, True))
    self.assertNotIn('size', restored['widgets']['cruise_limits'])
    legacy = default_layout_for_viewport((1920, 1080))
    del legacy['widgets']['cruise_limits']['scale']
    legacy['widgets']['cruise_limits']['opacity'] = 100
    self.assertEqual(validate_layout_for_viewport(legacy, (1920, 1080))['widgets']['cruise_limits']['opacity'], 0)
    self.assertEqual(projection_customization(validate_layout_for_viewport({**layout, 'speedAlign': 'right'}, (1920, 1080)), base)['speedAlign'], 'right')
    with self.assertRaises(ValueError):
      validate_layout_for_viewport({**layout, 'speedAlign': 'justify'}, (1920, 1080))
    for field, bad_values in (('opacity', (-1, 101, 50.5, True)), ('size', ('diagonal', 123, None)), ('scale', (49, 151, True, 100.5))):
      for bad in bad_values:
        broken = copy.deepcopy(layout)
        broken['widgets']['cruise_limits'][field] = bad
        with self.assertRaises(ValueError):
          validate_layout_for_viewport(broken, (1920, 1080))
    for bad in (0, 1, 'false', None):
      with self.assertRaises(ValueError):
        validate_layout_for_viewport({**layout, 'showMaxSpeed': bad}, (1920, 1080))

  def test_projection_offsets_are_applied_once_and_separate(self):
    base = default_document()
    before = copy.deepcopy(base)
    document = default_layout(SCREEN)
    converted = projection_customization(document, base)
    own = (*PROJECTION_WIDGETS, 'jetlink_status', 'pip_left', 'pip_right', 'current_speed', 'cruise_limits')
    self.assertEqual(converted['layouts']['large']['current_speed'], {'x': 640, 'y': 30, 'enabled': True, 'scale': 100, 'opacity': 0})
    self.assertEqual(converted['layouts']['large']['cruise_limits'], {'x': 88, 'y': 75, 'enabled': True, 'scale': 100, 'opacity': 0})
    native = {key: value for key, value in converted['layouts']['large'].items() if key not in own}
    self.assertEqual(native, {key: value for key, value in base['layouts']['large'].items() if key not in own})
    shift = document['canvas']['width'] - 1860
    self.assertEqual(converted['layouts']['large'][NAV_MAP], {**document['widgets'][NAV_MAP], 'x': document['widgets'][NAV_MAP]['x'] - shift})
    document['widgets']['current_speed']['x'] += 100
    converted = projection_customization(document, base)
    self.assertEqual(converted['layouts']['large']['current_speed']['x'], 740)
    self.assertEqual(converted['layouts']['compact'], base['layouts']['compact'])
    self.assertEqual(base, before)

  def test_speed_widget_takes_size_background_and_display_choice(self):
    document = default_layout(SCREEN)
    legacy = copy.deepcopy(document)
    for field in ('scale', 'opacity'):
      del legacy['widgets']['current_speed'][field]
    del legacy['hideCurrentSpeed']
    restored = validate_layout(legacy, SCREEN)
    self.assertEqual((restored['widgets']['current_speed']['scale'], restored['widgets']['current_speed']['opacity']), (100, 0))
    self.assertFalse(restored['hideCurrentSpeed'])
    document['widgets']['current_speed'].update(scale=60, opacity=40)
    document.update(hideCurrentSpeed=True, showMaxSpeed=True)
    metadata = layout_metadata(SCREEN)['widgets']['current_speed']
    self.assertEqual(placement_size('current_speed', metadata, document['widgets']['current_speed']), (348, 180))
    converted = projection_customization(validate_layout(document, SCREEN), default_document())
    self.assertTrue(converted['hideCurrentSpeed'])
    self.assertEqual(converted['layouts']['large']['current_speed']['scale'], 60)
    for field, bad in (('scale', 40), ('scale', 151), ('opacity', 101), ('opacity', '50')):
      broken = copy.deepcopy(document)
      broken['widgets']['current_speed'][field] = bad
      with self.assertRaises(ValueError):
        validate_layout(broken, SCREEN)

  def test_projection_clock_format_is_independent_and_migrates(self):
    document = default_layout(SCREEN)
    self.assertFalse(document['clock24Hour'])
    document['clock24Hour'] = True
    self.assertTrue(projection_customization(document, default_document())['clock24Hour'])
    document.pop('clock24Hour')
    self.assertFalse(validate_layout(document, SCREEN)['clock24Hour'])
    document['clock24Hour'] = 1
    with self.assertRaisesRegex(ValueError, 'clock format'):
      validate_layout(document, SCREEN)

  def test_new_optional_widgets_preserve_saved_projection_layout(self):
    for key in (MODE_WIDGET, CLOCK_WIDGET):
      with self.subTest(key=key):
        document = default_layout(SCREEN)
        self.assertFalse(document['widgets'].pop(key)['enabled'])
        document['widgets']['current_speed'].update(x=300, y=400, enabled=False)
        migrated = validate_layout(document, SCREEN)
        self.assertFalse(migrated['widgets'][key]['enabled'])
        self.assertEqual({name: value for name, value in migrated['widgets'].items() if name != key}, document['widgets'])
        migrated['widgets'][key].update(enabled=True, x=500, y=200)
        self.assertEqual(validate_layout(migrated, SCREEN), migrated)
        converted = projection_customization(migrated, default_document())
        self.assertEqual(converted['layouts']['large'][key]['x'] + (migrated['canvas']['width'] - 1860) / 2, 500)

  def test_favorite_display_migrates_and_uses_its_actual_footprint(self):
    document = default_layout(SCREEN)
    metadata = layout_metadata(SCREEN)
    for key in FAVORITE_WIDGETS:
      document['widgets'][key].pop('display')
    original = copy.deepcopy(document)
    migrated = validate_layout(document, SCREEN)
    self.assertEqual(document, original)
    self.assertTrue(all(migrated['widgets'][key]['display'] == 'words' for key in FAVORITE_WIDGETS))
    home = migrated['widgets']['nav_home']
    home.update(display='icons', enabled=True, x=2740)
    self.assertEqual(placement_size('nav_home', metadata['widgets']['nav_home'], home), (110, 110))
    validated = validate_layout(migrated, SCREEN)
    self.assertEqual(projection_customization(validated, default_document())['layouts']['large']['nav_home'], home)
    self.assertEqual(validated['widgets']['nav_work']['display'], 'words')
    for display in ('words', 'emoji', None, True, [], {}):
      broken = copy.deepcopy(migrated)
      broken['widgets']['nav_home']['display'] = display
      with self.assertRaises(ValueError):
        validate_layout(broken, SCREEN)

  def test_existing_exact_commit_adapter_checks_revision_and_authority(self):
    with tempfile.TemporaryDirectory() as directory:
      source = ProjectionLayoutSource(Path(directory) / 'layouts/document.json')
      source.prepare()
      raw = json.dumps(default_layout(SCREEN)).encode()
      def commit(authorized):
        return commit_exact(source, key='projection', max_bytes=16384, raw=raw, expected=None,
                            authorized=lambda: authorized, temp_prefix='.aa-test-')

      self.assertFalse(commit(False).committed)
      result = commit(True)
      self.assertTrue(result.committed and result.verified)
      self.assertFalse(commit(True).committed)

  def test_starport_widgets_are_added_to_older_layouts(self):
    document = default_layout(SCREEN)
    older = copy.deepcopy(document)
    for key in PROJECTION_WIDGETS:
      del older['widgets'][key]
    older['widgets']['current_speed']['x'] += 20
    upgraded = validate_layout(older, SCREEN)
    self.assertEqual(upgraded['widgets'][NAV_MAP], document['widgets'][NAV_MAP])
    self.assertEqual(upgraded['widgets'][NAV_CARD], document['widgets'][NAV_CARD])
    self.assertEqual(upgraded['widgets']['current_speed']['x'], document['widgets']['current_speed']['x'] + 20)
    self.assertFalse(upgraded['widgets'][NAV_MAP]['enabled'], 'the map is something you add')
    self.assertTrue(upgraded['widgets'][NAV_CARD]['enabled'], 'the turn card keeps showing where it always did')
    self.assertTrue(upgraded['widgets'][CAR_EXIT]['enabled'], 'the escape control is added and always available')
    missing_native = copy.deepcopy(document)
    del missing_native['widgets']['current_speed']
    with self.assertRaises(ValueError):
      validate_layout(missing_native, SCREEN)

  def test_car_exit_is_required_movable_and_frontmost(self):
    document = default_layout(SCREEN)
    metadata = layout_metadata(SCREEN)
    self.assertEqual(metadata['widgets'][CAR_EXIT]['label'], 'Exit to car')
    self.assertTrue(metadata['widgets'][CAR_EXIT]['required'])
    self.assertTrue(metadata['widgets'][CAR_EXIT]['frontmost'])
    self.assertEqual((metadata['widgets'][CAR_EXIT]['width'], metadata['widgets'][CAR_EXIT]['height']), (96, 96))
    self.assertTrue(document['widgets'][CAR_EXIT]['enabled'])
    self.assertEqual((document['widgets'][CAR_EXIT]['x'], document['widgets'][CAR_EXIT]['y']), (30, 954))
    document['widgets'][CAR_EXIT].update(x=30, y=30)
    self.assertEqual(validate_layout(document, SCREEN)['widgets'][CAR_EXIT]['x'], 30)
    order = metadata['widgetOrder']
    document['widgetOrder'] = [CAR_EXIT, *(key for key in order if key != CAR_EXIT)]
    self.assertEqual(validate_layout(document, SCREEN)['widgetOrder'][-1], CAR_EXIT)
    document['widgets'][CAR_EXIT]['enabled'] = False
    with self.assertRaisesRegex(ValueError, 'Required'):
      validate_layout(document, SCREEN)

  def test_car_exit_opacity_minimum_and_saved_layout_migration(self):
    document = default_layout(SCREEN)
    self.assertEqual(layout_metadata(SCREEN)['widgets'][CAR_EXIT]['opacity']['min'], 25)
    document['widgets'][CAR_EXIT]['opacity'] = 25
    self.assertEqual(validate_layout(document, SCREEN), document)
    for opacity in (0, 24):
      document['widgets'][CAR_EXIT]['opacity'] = opacity
      with self.subTest(opacity=opacity):
        with self.assertRaisesRegex(ValueError, 'at least 25%'):
          validate_layout(document, SCREEN)
        migrated = decode_layout(json.dumps(document).encode(), SCREEN)
        self.assertEqual(migrated['widgets'][CAR_EXIT]['opacity'], 25)
        migrated['widgets'][CAR_EXIT]['opacity'] = opacity
        self.assertEqual(migrated, document, 'all other layout settings are preserved')

  def test_map_overlay_size_opacity_and_edges(self):
    document = default_layout(SCREEN)
    metadata = layout_metadata(SCREEN)
    box = metadata['widgets'][NAV_MAP]['box']
    placement = document['widgets'][NAV_MAP]
    self.assertEqual(set(placement), {'x', 'y', 'enabled', 'width', 'height', 'opacity'})
    placement.update(x=30, y=30, width=box['maxWidth'], height=box['maxHeight'], opacity=15, enabled=True)
    validate_layout(document, SCREEN)
    for change in ({'width': box['maxWidth'] + 1}, {'height': box['minHeight'] - 1}, {'opacity': 14},
                   {'opacity': 101}, {'opacity': 70.0}, {'width': 600.5}, {'x': 31},
                   {'extra': 1}):
      broken = copy.deepcopy(document)
      broken['widgets'][NAV_MAP].update(change)
      with self.assertRaises(ValueError, msg=str(change)):
        validate_layout(broken, SCREEN)

  def test_map_defaults_scale_with_the_screen(self):
    from openpilot.starpilot.system.starport.projection_layout import default_layout_for_viewport
    small, wide = default_layout_for_viewport((1860, 1080)), default_layout_for_viewport((2880, 1080))
    for document in (small, wide):
      card, overlay = document['widgets'][NAV_CARD], document['widgets'][NAV_MAP]
      self.assertEqual(card['x'] + NAV_CARD_SIZE[0], overlay['x'] + overlay['width'], 'right edges line up')
      self.assertGreaterEqual(overlay['y'], card['y'] + NAV_CARD_SIZE[1])
      self.assertLessEqual(overlay['y'] + overlay['height'], document['canvas']['height'] - 30)
    self.assertLess(small['widgets'][NAV_MAP]['width'], wide['widgets'][NAV_MAP]['width'])


class TestNowPlayingWidget(unittest.TestCase):
  def test_default_card_is_on_with_a_background_opacity(self):
    placement = default_layout(SCREEN)['widgets']['now_playing']
    self.assertTrue(placement['enabled'])
    self.assertEqual(placement['opacity'], 85)
    self.assertFalse(placement['collapse'])
    self.assertEqual(placement['size'], 'small')
    self.assertEqual(set(placement), {'x', 'y', 'enabled', 'opacity', 'collapse', 'size'})

  def test_size_is_validated_and_older_layouts_stay_small_in_place(self):
    document = default_layout(SCREEN)
    metadata = layout_metadata(SCREEN)
    self.assertEqual(metadata['widgets']['now_playing']['sizes'], {'small': [520, 96], 'big': [640, 264]})
    for bad in ('medium', 1, None, True):
      broken = copy.deepcopy(document)
      broken['widgets']['now_playing']['size'] = bad
      with self.assertRaises(ValueError):
        validate_layout(broken, SCREEN)
    bounds = metadata['bounds']
    old = copy.deepcopy(document)
    del old['widgets']['now_playing']['size']
    old['widgets']['now_playing'].update(x=bounds['x'] + bounds['width'] - 520, y=bounds['y'] + bounds['height'] - 96)
    placed = validate_layout(old, SCREEN)['widgets']['now_playing']
    self.assertEqual((placed['size'], placed['x'], placed['y']),
                     ('small', bounds['x'] + bounds['width'] - 520, bounds['y'] + bounds['height'] - 96))

  def test_saved_spot_slides_back_on_screen_when_the_card_grows(self):
    document = default_layout(SCREEN)
    bounds = layout_metadata(SCREEN)['bounds']
    right, bottom = bounds['x'] + bounds['width'], bounds['y'] + bounds['height']
    document['widgets']['now_playing'].update(x=right - 520, y=bottom - 96, size='big')
    placed = validate_layout(document, SCREEN)['widgets']['now_playing']
    self.assertEqual((placed['x'], placed['y']), (right - 640, bottom - 264))
    self.assertEqual(placement_size('now_playing', layout_metadata(SCREEN)['widgets']['now_playing'], placed), (640, 264))
    document['widgets']['now_playing'].update(x=bounds['x'], y=bounds['y'])
    placed = validate_layout(document, SCREEN)['widgets']['now_playing']
    self.assertEqual((placed['x'], placed['y']), (bounds['x'], bounds['y']))

  def test_opacity_is_validated_and_old_layouts_gain_the_card(self):
    document = default_layout(SCREEN)
    self.assertEqual(validate_layout(copy.deepcopy(document), SCREEN)['widgets']['now_playing']['opacity'], 85)
    for bad in (101, -1, 50.5, '50'):
      broken = copy.deepcopy(document)
      broken['widgets']['now_playing']['opacity'] = bad
      with self.assertRaises(ValueError):
        validate_layout(broken, SCREEN)
    old = copy.deepcopy(document)
    del old['widgets']['now_playing']
    self.assertEqual(validate_layout(old, SCREEN)['widgets']['now_playing'], document['widgets']['now_playing'])

  def test_collapse_on_pause_is_a_validated_option_older_layouts_default_off(self):
    document = default_layout(SCREEN)
    document['widgets']['now_playing']['collapse'] = True
    self.assertTrue(validate_layout(copy.deepcopy(document), SCREEN)['widgets']['now_playing']['collapse'])
    self.assertTrue(layout_metadata(SCREEN)['widgets']['now_playing']['collapseToggle'])
    for bad in (1, 'on', None):
      broken = copy.deepcopy(document)
      broken['widgets']['now_playing']['collapse'] = bad
      with self.assertRaises(ValueError):
        validate_layout(broken, SCREEN)
    old = copy.deepcopy(document)
    del old['widgets']['now_playing']['collapse']
    self.assertFalse(validate_layout(old, SCREEN)['widgets']['now_playing']['collapse'])

  def test_card_stays_below_the_exit_control(self):
    order = layout_metadata(SCREEN)['widgetOrder']
    self.assertIn('now_playing', order)
    self.assertEqual(order[-1], CAR_EXIT)


class TestProjectionBirdsEyeLayout(unittest.TestCase):
  KEY = 'birds_eye'

  def test_default_panel_on_the_right_clear_of_always_visible_widgets(self):
    for viewport in ((1860, 1080), (1920, 1080), (2880, 1080), (1860, 1860)):
      with self.subTest(viewport=viewport):
        width, height = viewport
        document = default_layout_for_viewport(viewport)
        metadata = layout_metadata_for_viewport(viewport)
        placed = document['widgets'][self.KEY]
        self.assertEqual(placed, {'x': width - 30 - 520, 'y': 290, 'width': 520, 'height': 600, 'enabled': False,
                                  'opacity': 90, 'display': 'overlay'})
        self.assertEqual(validate_layout_for_viewport(copy.deepcopy(document), viewport), document)
        self.assertEqual(placement_size(self.KEY, metadata['widgets'][self.KEY], placed), (520, 600))
        self.assertLessEqual(placed['x'] + placed['width'], width - 30)
        box = (placed['x'], placed['y'], placed['x'] + placed['width'], placed['y'] + placed['height'])
        for key in (CAR_EXIT, 'steering_wheel', 'now_playing'):
          other = document['widgets'][key]
          ow, oh = placement_size(key, metadata['widgets'][key], other)
          overlaps = not (box[2] <= other['x'] or other['x'] + ow <= box[0] or box[3] <= other['y'] or other['y'] + oh <= box[1])
          self.assertFalse(overlaps, key)
        self.assertEqual(metadata['widgetOrder'][0], self.KEY, 'drawn under every other widget')
        widget = metadata['widgets'][self.KEY]
        self.assertEqual((widget['label'], widget['kind'], widget['layer']), ('Birds-eye view', self.KEY, 'underlay'))
        self.assertEqual(widget['displayModes'], ['overlay', 'full'])
        self.assertEqual(widget['box'], {'minWidth': 240, 'maxWidth': width - 60, 'minHeight': 240, 'maxHeight': height - 60})

  def test_existing_widget_defaults_are_unchanged(self):
    document = default_layout_for_viewport((1860, 1080))
    self.assertEqual(document['widgets'][CAR_EXIT], {'x': 30, 'y': 954, 'enabled': True, 'opacity': 75, 'background': False})
    self.assertEqual((document['widgets']['now_playing']['x'], document['widgets']['now_playing']['y']), (1310, 954))
    self.assertEqual((document['widgets'][NAV_MAP]['x'], document['widgets'][NAV_MAP]['y']), (1230, 625))

  def test_display_size_and_opacity_are_validated(self):
    viewport = (1860, 1080)
    document = default_layout_for_viewport(viewport)
    document['widgets'][self.KEY].update(display='full', x=30, y=30, width=1800, height=1020, opacity=20)
    self.assertEqual(validate_layout_for_viewport(copy.deepcopy(document), viewport)['widgets'][self.KEY]['display'], 'full')
    for field, bad in (('display', 'icons'), ('display', None), ('width', 239), ('height', 1021), ('width', 300.5),
                       ('opacity', 19), ('opacity', 101), ('x', 31)):
      broken = copy.deepcopy(document)
      broken['widgets'][self.KEY][field] = bad
      with self.subTest(field=field, value=bad), self.assertRaises(ValueError):
        validate_layout_for_viewport(broken, viewport)
    extra = copy.deepcopy(document)
    extra['widgets'][self.KEY]['size'] = 3
    with self.assertRaises(ValueError):
      validate_layout_for_viewport(extra, viewport)

  def test_older_layouts_gain_it_underneath_and_without_display_get_overlay(self):
    viewport = (1860, 1080)
    import openpilot.starpilot.system.starport.projection_layout as layout
    metadata = layout.layout_metadata_for_viewport(viewport)
    document = default_layout_for_viewport(viewport)
    expected = document['widgets'].pop(self.KEY)
    document['widgetOrder'] = [key for key in metadata['widgetOrder'] if key != self.KEY]
    migrated = validate_layout_for_viewport(copy.deepcopy(document), viewport)
    self.assertEqual(migrated['widgets'][self.KEY], expected)
    self.assertEqual(migrated['widgetOrder'], [self.KEY, *document['widgetOrder']])
    no_display = default_layout_for_viewport(viewport)
    del no_display['widgets'][self.KEY]['display']
    self.assertEqual(validate_layout_for_viewport(no_display, viewport)['widgets'][self.KEY]['display'], 'overlay')
    self.assertIn(self.KEY, PROJECTION_WIDGETS)

  def test_placement_reaches_the_projection_unshifted(self):
    document = default_layout_for_viewport((2880, 1080))
    converted = projection_customization(document, default_document())
    self.assertEqual(converted['layouts']['large'][self.KEY], document['widgets'][self.KEY])

  def test_galaxy_editor_fixture_mirrors_the_metadata(self):
    """test_projection_birds_eye.mjs hard-codes this widget; keep the two in step."""
    import openpilot.starpilot.system.starport.projection_layout as layout
    widget = layout.layout_metadata_for_viewport((1860, 1080))['widgets'][self.KEY]
    source = (Path(__file__).parents[3] / 'galaxy/tests/test_projection_birds_eye.mjs').read_text()
    for fragment in ('box: { minWidth: 240, maxWidth: 1800, minHeight: 240, maxHeight: 1020 }',
                     'opacity: { min: 20, max: 100, default: 90 }', 'displayModes: ["overlay", "full"]',
                     'default: { x: 1310, y: 290, width: 520, height: 600, enabled: false, opacity: 90, display: "overlay" }'):
      self.assertIn(fragment, source)
    self.assertEqual(widget['default'], {'x': 1310, 'y': 290, 'width': 520, 'height': 600, 'enabled': False, 'opacity': 90, 'display': 'overlay'})


def test_resize_migrates_and_roundtrips_without_touching_native_layout():
  for viewport in ((1860, 1080), (2880, 1080), (1860, 2160)):
    original = default_layout_for_viewport(viewport)
    legacy = copy.deepcopy(original)
    for key in ('nav_card', 'pip_left', 'pip_right'):
      legacy['widgets'][key].pop('width')
      legacy['widgets'][key].pop('height')
    assert validate_layout_for_viewport(legacy, viewport) == original
    for factor in (.5, 1, 1.5):
      doc = copy.deepcopy(original)
      for key in ('nav_card', 'pip_left', 'pip_right'):
        at = doc['widgets'][key]
        at.update(x=30, y=30, width=round(at['width'] * factor), height=round(at['height'] * factor))
      assert validate_layout_for_viewport(doc, viewport) == doc
      assert validate_layout_for_viewport(json.loads(json.dumps(doc)), viewport) == doc
      base = default_document()
      before = copy.deepcopy(base)
      projected = projection_customization(doc, base)
      assert base == before
      for key in ('nav_card', 'pip_left', 'pip_right'):
        assert projected['layouts']['large'][key]['width'] == doc['widgets'][key]['width']


def test_resize_rejects_distortion_and_invalid_sizes():
  import pytest
  for width, height in ((True, 300), (0, 0), (9999, 9999), (300, 700)):
    doc = default_layout_for_viewport((1860, 1080))
    doc['widgets']['pip_left'].update(x=30, y=30, width=width, height=height)
    with pytest.raises(ValueError):
      validate_layout_for_viewport(doc, (1860, 1080))
