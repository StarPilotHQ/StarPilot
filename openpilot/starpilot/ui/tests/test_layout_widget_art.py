import numpy as np
from typing import cast
import json
import struct
import zlib

import pytest

from openpilot.starpilot.ui.layout_preview_renderer import _png_rgba, _straight_rgba
from openpilot.starpilot.ui.layout_preview_transport import _payload, validate_png, PreviewInvalid
from openpilot.starpilot.ui.onroad_customization import RUNTIME_PREVIEW_WIDGETS, customization_metadata, default_document
from openpilot.starpilot.ui.onroad_personality import PersonalityWidget
from openpilot.starpilot.ui.status_edge import StatusEdge


def test_widget_art_request_uses_same_validated_document_and_scene():
  request = {'document': default_document(), 'profile': 'compact', 'scene': 'cem_curve', 'art': True}
  assert _payload(request) == request
  assert _payload({**request, 'art': 'backdrop'}) == {**request, 'art': 'backdrop'}
  for art in (False, None, 1, 'yes', 'Backdrop'):
    with pytest.raises(PreviewInvalid):
      _payload({**request, 'art': art})
  with pytest.raises(PreviewInvalid):
    _payload({**request, 'scene': 'live'})
  without = {key: value for key, value in request.items() if key != 'art'}
  assert _payload(without) == without


@pytest.mark.parametrize('sidebar', (True, False))
def test_native_preview_sidebar_choice_is_strict_and_does_not_change_saved_layout(sidebar):
  document = default_document()
  payload = {'document': {**document, 'developerSidebar': sidebar}, 'profile': 'large', 'scene': 'engaged'}
  assert _payload(payload) == payload
  assert 'developerSidebar' not in document
  for invalid in (0, 1, 'Off', None, [], {}):
    with pytest.raises(PreviewInvalid):
      _payload({**payload, 'document': {**document, 'developerSidebar': invalid}})
  with pytest.raises(PreviewInvalid):
    _payload({**payload, 'document': list(document.items())})


def test_widget_art_registry_is_shared_with_native_and_projection_metadata():
  from openpilot.starpilot.system.starport.projection_layout import SPRITE_WIDGETS, layout_metadata_for_viewport
  metadata = customization_metadata()['profiles']
  for profile, ids in RUNTIME_PREVIEW_WIDGETS.items():
    assert metadata[profile]['runtimePreviewWidgets'] == list(ids)
    assert all(key in metadata[profile]['widgets'] for key in ids)
  assert layout_metadata_for_viewport((2880, 1080))['runtimePreviewWidgets'] == list(dict.fromkeys((*RUNTIME_PREVIEW_WIDGETS['large'], *SPRITE_WIDGETS)))


@pytest.mark.parametrize('profile', ['large', 'compact'])
def test_native_prompt_art_parses_in_galaxy_and_reports_obscured_widgets(profile):
  import io
  from pathlib import Path
  import subprocess
  from PIL import Image
  from openpilot.starpilot.ui.layout_preview_renderer import _Canvas, sample_state
  from openpilot.starpilot.ui.onroad_customization import validate_document
  from openpilot.starpilot.ui.presentation import Profile
  from openpilot.starpilot.ui.raylib import rl

  document = default_document()
  layout = document['layouts'][profile]
  if profile == 'compact':
    layout['max_speed']['enabled'] = False
    layout['speed_limit'].update(x=200, y=10)
    x, y, obscured = 200, 0, 'driver_monitor'
  else:
    layout['cruise_limits']['x'] = 600
    layout['current_speed'].update(x=700, y=85)
    x, y, obscured = 700, 80, 'current_speed'
  for key in ('clock', 'driving_mode_descriptions'):
    layout[key].update(enabled=True, x=x, y=y)
  document = validate_document(document)
  own_window = not rl.is_window_ready()
  if own_window:
    rl.init_window(128, 128, 'Native preview contract')
  canvas = _Canvas(Profile(profile))
  try:
    for scene, visible in [('slc_pending', False), ('engaged', True)]:
      from dataclasses import replace
      state = replace(sample_state(scene, document), horizon_layout=profile == 'large')
      png = canvas.render_widget_art(state, document['layouts'][profile])
      with Image.open(io.BytesIO(png)) as image:
        native = json.loads(image.info['starpilot-widget-art'])
        alpha = image.getchannel('A')
        for tile in native['sprites'].values():
          x, y, width, height = (tile[field] for field in ('x', 'y', 'width', 'height'))
          right, bottom = x + width, y + height
          assert not alpha.crop((right, y, right + 1, bottom)).getbbox()
          assert not alpha.crop((x, bottom, right, bottom + 1)).getbbox()
        for key in ('speed_limit' if profile == 'compact' else 'cruise_limits', 'current_speed'):
          sign = native['sprites'].get(key)
          if sign is None:
            continue
          x, y = sign['x'], sign['y']
          bounds = image.crop((x, y, x + sign['width'], y + sign['height'])).getchannel('A').getbbox()
          if bounds:
            left, top, right, bottom = bounds
            if key == 'current_speed' and not sign.get('horizon'):
              ink_left, ink_top, ink_width, ink_height = sign['ink']
              assert [ink_top, ink_height] == [top, bottom - top] and ink_left <= left and ink_left + ink_width >= right
              assert ink_width > (right - left) * 1.3, "room for a three-digit speed"
            else:
              assert sign['ink'] == [left, top, right - left, bottom - top], (scene, key)
      assert len(native['sprites']) == len(RUNTIME_PREVIEW_WIDGETS[profile])
      for key in (obscured, 'clock', 'driving_mode_descriptions'):
        assert native['sprites'][key]['visible'] is visible, (scene, key)
      parser = Path(__file__).parents[2] / 'galaxy/web/js/widget-art.js'
      script = f"""
        import {{widgetArtMetadata}} from {json.dumps(parser.as_uri())};
        const data = []; for await (const part of process.stdin) data.push(part);
        console.log(JSON.stringify(await widgetArtMetadata(new Blob(data))));
      """
      result = subprocess.run(['node', '--input-type=module', '-e', script], input=png, capture_output=True, check=True)
      assert json.loads(result.stdout) == native
  finally:
    canvas.close()
    if own_window:
      rl.close_window()


def test_transparent_render_coverage_exports_straight_alpha_without_darkening():
  straight = _straight_rgba(bytes((128, 64, 0, 128, 9, 8, 7, 0, 255, 255, 255, 255)))
  assert straight == bytes((255, 128, 0, 128, 0, 0, 0, 0, 255, 255, 255, 255))
  # Browser source-over reconstructs the native scratch RGB to within one byte.
  assert [round(value * 128 / 255) for value in straight[:3]] == [128, 64, 0]


def test_sprite_sheet_metadata_and_pixels_share_actual_png_dimensions():
  metadata = {'version': 1, 'width': 2, 'height': 1, 'sprites': {'conditional_mode': {'x': 0, 'y': 0, 'width': 2, 'height': 1}}}
  pixels = bytes((255, 255, 255, 255, 0, 0, 0, 0))
  image = _png_rgba(2, 1, pixels, widget_art=metadata)
  assert validate_png(image) == image
  offset = 8
  chunks = {}
  while offset < len(image):
    size = struct.unpack('!I', image[offset:offset + 4])[0]
    tag, data = image[offset + 4:offset + 8], image[offset + 8:offset + 8 + size]
    assert zlib.crc32(tag + data) & 0xffffffff == struct.unpack('!I', image[offset + 8 + size:offset + 12 + size])[0]
    chunks[tag] = data
    offset += size + 12
  assert json.loads(chunks[b'tEXt'].split(b'\0', 1)[1]) == metadata
  assert zlib.decompress(chunks[b'IDAT']) == b'\0' + pixels


def test_static_compact_sample_settles_actual_hud_without_changing_live_blink_policy():
  from pathlib import Path
  from types import SimpleNamespace as NS
  from unittest.mock import Mock
  import time
  from openpilot.starpilot.ui.layout_preview_renderer import _Canvas, sample_state
  from openpilot.starpilot.ui.onroad_compact_widgets import CompactHudRenderer
  from openpilot.starpilot.ui.presentation import Profile
  from openpilot.starpilot.ui.onroad import OnroadView

  hud = CompactHudRenderer(Mock(), Path('/unused-assets'))
  canvas = _Canvas.__new__(_Canvas)
  canvas.profile = Profile.COMPACT
  canvas.view = cast(OnroadView, NS(personality=PersonalityWidget(), compact_hud=hud, status_edge=StatusEdge(),
                                      torque_bar=NS(_torque_filter=NS(x=0), _alpha_filter=NS(x=0))))
  sample = sample_state('engaged', default_document())
  for _ in range(2):
    canvas._settle(sample)
    assert hud._set_speed_opacity(sample, time.monotonic_ns()) == pytest.approx(1.)
  lateral_only = sample_state('aol', default_document())
  canvas._settle(lateral_only)
  assert hud._set_speed_opacity(lateral_only, time.monotonic_ns()) == 0.


def test_scene_switches_settle_cem_geometry_independently_of_previous_scene():
  from types import SimpleNamespace as NS
  from unittest.mock import Mock
  from openpilot.starpilot.ui.layout_preview_renderer import _Canvas, sample_state
  from openpilot.starpilot.ui.onroad_cem_gauge import AetherGauge, _get_road_height, gauge_data
  from openpilot.starpilot.ui.onroad import OnroadView
  from openpilot.starpilot.ui.presentation import Profile

  gauge = AetherGauge(Mock())
  canvas = _Canvas.__new__(_Canvas)
  canvas.profile = Profile.LARGE
  canvas.view = cast(OnroadView, NS(personality=PersonalityWidget(), cem_gauge=gauge, status_edge=StatusEdge(),
                                      torque_bar=NS(_torque_filter=NS(x=0), _alpha_filter=NS(x=0))))
  for scene in ('cem_stop_light', 'cem_curve', 'cem_lead', 'engaged', 'cem_curve'):
    state = sample_state(scene, default_document())
    gauge._road_h_filter.x = -1  # A previous animation must never leak into a static scene.
    canvas._settle(state)
    assert gauge._road_h_filter.x == _get_road_height(gauge_data(state))
    assert gauge._drive_frame == state.drive_frame


@pytest.mark.parametrize('viewport', (None, (2880, 1080)))
@pytest.mark.parametrize('sidebar', (True, False))
def test_large_wheel_art_is_drawn_inside_its_crop_with_or_without_sidebar(monkeypatch, viewport, sidebar):
  from dataclasses import replace
  from pathlib import Path
  from types import SimpleNamespace as NS
  from unittest.mock import Mock
  from openpilot.starpilot.ui.raylib import rl
  from openpilot.starpilot.ui import layout_preview_renderer as renderer
  from openpilot.starpilot.ui.onroad import OnroadView
  from openpilot.starpilot.ui.onroad_large_widgets import SteeringWheelWidget
  from openpilot.starpilot.ui.presentation import Profile
  from openpilot.starpilot.system.starport.projection_layout import default_layout_for_viewport, projection_customization

  document = default_document()
  positions = document['layouts']['large']
  if viewport:
    projection = default_layout_for_viewport(viewport)
    positions = projection['widgets']
    document = projection_customization(projection, document)
  canvas = renderer._Canvas.__new__(renderer._Canvas)
  canvas.profile, canvas.viewport = Profile.LARGE, viewport
  monkeypatch.setattr(canvas, 'fonts', NS(profile=Profile.LARGE), raising=False)
  canvas.target = rl.RenderTexture()
  view = OnroadView.__new__(OnroadView)
  view.personality = Mock()
  monkeypatch.setattr(view, 'fonts', canvas.fonts, raising=False)
  view.projection_viewport = viewport
  view.steering_wheel = SteeringWheelWidget(Path('/unused'))
  view.steering_wheel._texture = rl.Texture()  # Real widget geometry, without loading a GL texture.
  canvas.view = view
  monkeypatch.setattr(canvas, '_settle', lambda state: None)
  monkeypatch.setitem(renderer.RUNTIME_PREVIEW_WIDGETS, 'large', ('steering_wheel',))
  monkeypatch.setattr('openpilot.starpilot.system.starport.projection_layout.SPRITE_WIDGETS', ())
  monkeypatch.setattr(rl, 'rl_set_blend_factors_separate', Mock())
  for method in ('begin_texture_mode', 'clear_background', 'begin_blend_mode', 'end_blend_mode', 'end_texture_mode',
                 'image_format', 'image_flip_vertical', 'image_crop', 'unload_image', 'draw_circle', 'draw_ring', 'draw_texture_pro'):
    monkeypatch.setattr(rl, method, Mock())
  pixels = np.zeros(192 * 192 * 4, dtype=np.uint8)
  monkeypatch.setattr(renderer, 'software_readback', lambda: False)
  monkeypatch.setattr(renderer, 'load_native_target', Mock(return_value=NS(data=pixels)))
  monkeypatch.setattr(renderer, '_png_rgba', Mock(return_value=b'png'))
  state = renderer.sample_state('braking', document)
  canvas.render_widget_art(replace(state, appearance=replace(state.appearance, show_developer_sidebar=sidebar)), positions)
  drawn = rl.draw_texture_pro.call_args.args[2]
  crop = rl.image_crop.call_args.args[1]
  assert crop.x <= drawn.x < drawn.x + drawn.width <= crop.x + crop.width
  top = (viewport or Profile.LARGE.size)[1] - crop.y - crop.height
  assert top <= drawn.y < drawn.y + drawn.height <= top + crop.height
  color = rl.draw_texture_pro.call_args.args[-1]
  assert (color.r, color.g, color.b) == (255, 0, 0), 'The braking wheel must remain visible and red'


def test_starport_widgets_get_sprites_and_empty_ones_keep_the_sketch(monkeypatch):
  from types import SimpleNamespace as NS
  from unittest.mock import Mock
  from openpilot.starpilot.ui.raylib import rl
  from openpilot.starpilot.ui import layout_preview_renderer as renderer
  from openpilot.starpilot.ui.presentation import Profile
  from openpilot.starpilot.system.starport.projection_layout import default_layout_for_viewport, projection_customization

  viewport = (1920, 1080)
  layout = default_layout_for_viewport(viewport)
  layout['widgets']['nav_home']['enabled'] = True
  document = projection_customization(layout, default_document())
  canvas = renderer._Canvas.__new__(renderer._Canvas)
  canvas.profile, canvas.viewport = Profile.LARGE, viewport
  monkeypatch.setattr(canvas, 'fonts', NS(profile=Profile.LARGE), raising=False)
  canvas.target = rl.RenderTexture()
  drawn = []
  monkeypatch.setattr(canvas, 'view', NS(_ordered_widgets=lambda content, state, only_widget=None: drawn.append(only_widget)), raising=False)
  monkeypatch.setattr(canvas, '_settle', lambda state: None)
  monkeypatch.setitem(renderer.RUNTIME_PREVIEW_WIDGETS, 'large', ())
  monkeypatch.setattr(rl, 'rl_set_blend_factors_separate', Mock())
  for method in ('begin_texture_mode', 'clear_background', 'begin_blend_mode', 'end_blend_mode', 'end_texture_mode',
                 'image_format', 'image_flip_vertical', 'image_crop', 'unload_image'):
    monkeypatch.setattr(rl, method, Mock())
  # Only the nav card draws anything; every other StarPort widget comes back transparent.
  monkeypatch.setattr(renderer, 'software_readback', lambda: False)
  monkeypatch.setattr(renderer, 'load_native_target', lambda texture: NS(data=np.full(1920 * 1080 * 4, 255 if drawn[-1] == 'nav_card' else 0, np.uint8)))
  png = Mock(return_value=b'png')
  monkeypatch.setattr(renderer, '_png_rgba', png)
  canvas.render_widget_art(renderer.sample_state('general', document), layout['widgets'], general=True)
  assert 'nav_home' in drawn and 'nav_map' not in drawn
  assert set(png.call_args.kwargs['widget_art']['sprites']) == {'nav_card'}


@pytest.mark.parametrize('sidebar', [False, True])
def test_large_editor_divider_uses_the_same_saved_toggle_as_the_hud(sidebar):
  import io
  from PIL import Image
  from openpilot.starpilot.ui.layout_preview_renderer import LayoutPreviewRenderer
  from openpilot.starpilot.ui.raylib import rl

  document = default_document()
  owns_window = not rl.is_window_ready()
  if owns_window:
    rl.init_window(128, 128, 'Galaxy Horizon artwork')
  render = LayoutPreviewRenderer()
  try:
    for enabled in (False, True):
      if enabled:
        document['centerSpeedDisplay'] = True
        document['layouts']['large']['current_speed']['x'] = 640
      image = render({'document': {**document, 'developerSidebar': sidebar}, 'profile': 'large', 'scene': 'engaged', 'art': True})
      with Image.open(io.BytesIO(image)) as sheet:
        sprites = json.loads(sheet.info['starpilot-widget-art'])['sprites']
      cluster, sign = sprites['current_speed'], sprites['cruise_limits']
      assert cluster['visible'] and sign['visible']
      cluster_left = document['layouts']['large']['current_speed']['x'] + (150 if enabled and not sidebar else 0) + cluster['offsetX']
      sign_left = min(document['layouts']['large']['cruise_limits']['x'], 1590 if sidebar else 1890) + sign['offsetX']
      assert cluster_left + cluster['width'] < sign_left
      assert all(sprites[key]['horizon'] for key in ('current_speed', 'driver_monitor', 'torque_bar', 'steering_wheel', 'following_distance'))
  finally:
    render.close()
    if owns_window:
      rl.close_window()


@pytest.mark.parametrize(('dx', 'dy', 'centered', 'number_left', 'unit_y'), [
  (0, 0, False, 88, 252),
  (60, 15, False, 148, 267),
  (-58, 0, False, 30, 252),
  (60, 15, True, 1004, 281),
])
def test_saved_large_speed_position_keeps_horizon_style(monkeypatch, dx, dy, centered, number_left, unit_y):
  from dataclasses import replace
  from types import SimpleNamespace
  from unittest.mock import Mock
  from openpilot.starpilot.ui import horizon
  from openpilot.starpilot.ui.layout_preview_renderer import sample_state
  from openpilot.starpilot.ui.large_speed_geometry import moved_speed_box
  from openpilot.starpilot.ui.onroad_customization import decode_document
  from openpilot.starpilot.ui.onroad_large_widgets import CurrentSpeedHud
  from typing import cast
  from openpilot.starpilot.ui.presentation import BitmapFonts, FontRole, Profile
  from openpilot.starpilot.ui.raylib import rl

  document = default_document()
  position = document['layouts']['large']['current_speed']
  position['x'] = (640 if centered else position['x']) + dx
  position['y'] += dy
  document['centerSpeedDisplay'] = centered
  restored = decode_document(json.dumps(document).encode())
  state = replace(sample_state('engaged', restored), horizon_layout=True, viewport_width=2160)
  fonts = SimpleNamespace(profile=Profile.LARGE, vertical_ink=Mock(return_value=(0, 100)),
                          horizontal_ink=Mock(return_value=(0, 99)),
                          measure=Mock(return_value=SimpleNamespace(width=99)), draw=Mock())
  label = Mock()
  monkeypatch.setattr(horizon, 'label', label)
  divider = Mock()
  monkeypatch.setattr(rl, 'draw_rectangle', divider)
  CurrentSpeedHud(cast("BitmapFonts", fonts)).render(rl.Rectangle(30, 30, 2100, 1020), state)
  assert [call.args[1] for call in fonts.draw.call_args_list] == [FontRole.BOLD, FontRole.BOLD]
  assert fonts.draw.call_args.args[3] == number_left
  assert [call.args[0] for call in label.call_args_list] == ['MAX', '55', 'MPH']
  assert label.call_args.args[2] == unit_y
  assert divider.call_args.args[0] == (1137 if centered else 356 + dx)
  max_labels = [call.args[:4] for call in label.call_args_list[:2]]
  before = dict(restored)
  restored['hideCurrentSpeed'] = True
  speed = restored['layouts']['large']['current_speed']
  speed['x'], speed['y'] = moved_speed_box(before, restored, speed)
  divider.reset_mock()
  fonts.draw.reset_mock()
  label.reset_mock()
  CurrentSpeedHud(cast("BitmapFonts", fonts)).render(rl.Rectangle(30, 30, 2100, 1020), state)
  assert [call.args[:4] for call in label.call_args_list] == max_labels
  fonts.draw.assert_not_called()
  divider.assert_not_called()
  restored['showMaxSpeed'] = False
  label.reset_mock()
  CurrentSpeedHud(cast("BitmapFonts", fonts)).render(rl.Rectangle(30, 30, 2100, 1020), state)
  assert [call.args[:4] for call in label.call_args_list] == max_labels


@pytest.mark.parametrize(('profile', 'widget', 'options', 'count'), [
  ('large', 'steering_wheel', {'size': 150}, 1),
  ('large', 'current_speed', {'opacity': 50}, 2),
  ('compact', 'max_speed', {'enabled': False}, 2),
])
def test_widget_edits_reuse_unchanged_sprites(monkeypatch, profile, widget, options, count):
  from unittest.mock import Mock
  from openpilot.starpilot.ui import layout_preview_renderer as renderer
  from openpilot.starpilot.ui.raylib import rl

  owns_window = not rl.is_window_ready()
  if owns_window:
    rl.init_window(128, 128, 'Preview sprite reuse')
  render = renderer.LayoutPreviewRenderer()
  read = Mock(wraps=renderer.load_native_target)
  monkeypatch.setattr(renderer, 'load_native_target', read)
  try:
    document = default_document()
    request = {'document': document, 'profile': profile, 'scene': 'engaged', 'art': True}
    render(request)
    read.reset_mock()
    document['layouts'][profile][widget].update(options)
    edited = render(request)
    assert read.call_count == count
    assert render._canvas is not None
    render._sheets.clear()
    render._canvas._sprites.clear()
    read.reset_mock()
    assert render(request) == edited
    assert read.call_count == len(RUNTIME_PREVIEW_WIDGETS[profile])
    read.reset_mock()
    render({**request, 'scene': 'braking'})
    assert read.call_count == len(RUNTIME_PREVIEW_WIDGETS[profile])
  finally:
    render.close()
    if owns_window:
      rl.close_window()
