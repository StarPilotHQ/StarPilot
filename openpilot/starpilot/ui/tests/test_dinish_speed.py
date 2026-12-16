"""Pinned numeric atlas and the larger stack's saved/touch geometry."""
from dataclasses import replace
from itertools import product
import io
import json
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import numpy as np
from openpilot.starpilot.ui.raylib import rl
import pytest

from openpilot.starpilot.ui.presentation import BitmapFonts, FontRole, Profile, default_font_directory, font_filename, font_path, validate_bitmap_font
from openpilot.starpilot.ui.onroad_customization import default_document, validate_document
from openpilot.starpilot.ui.large_speed_geometry import LARGE_SIGN_SCALE, SIGN_WIDTH, SIGN_HEIGHT, confirmation_bounds
from openpilot.starpilot.ui.onroad_state import ObservationKind, slc_controls, speed_limit_bounds
from openpilot.starpilot.ui.tests.test_speed_stack import road
from openpilot.starpilot.system.starport.projection_layout import default_layout_for_viewport, validate_layout_for_viewport


def test_numeric_subset_is_pinned_and_has_real_tabular_glyphs():
  filename = font_filename(Profile.LARGE, FontRole.SPEED)
  path = font_path(default_font_directory(), filename)
  assert filename == 'DINish-Speed.fnt'
  assert font_filename(Profile.COMPACT, FontRole.SPEED) == 'Inter-Bold.fnt'
  assert font_path(default_font_directory() / 'missing', filename) == path
  validate_bitmap_font(path)
  glyphs = {int(row['id']): row for line in path.read_text().splitlines() if line.startswith('char id=')
            for row in [dict(re.findall(r'(\w+)=(-?\d+)', line))]}
  assert set(map(ord, '0123456789–-?')) <= glyphs.keys()
  assert len({glyphs[ord(char)]['xadvance'] for char in '0123456789'}) == 1
  one = glyphs[ord('1')]
  x, y, w, h = (int(one[key]) for key in ('x', 'y', 'width', 'height'))
  with Image.open(path.with_suffix('.png')) as atlas:
    bounds = atlas.crop((x, y, x + w, y + h)).getchannel('A').getbbox()
    assert bounds is not None and bounds[0] > 0


def test_approved_limit_and_offset_sizes_fit_actual_fonts():
  from openpilot.starpilot.ui.large_speed_geometry import LARGE_SIGN_SCALE, LIMIT_RECTS
  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, "Native speed-group font fixture")
  try:
    for profile in Profile:
      with BitmapFonts(profile, default_font_directory()) as fonts:
        large = profile == Profile.LARGE
        scale = LARGE_SIGN_SCALE if large else 1
        text_scale = scale * Profile.COMPACT.font_scale / profile.font_scale
        limit_size, offset_size = 58 * text_scale, 36 * text_scale
        for value, offset in (('65', '+5'), ('120', '+10'), ('130', '-10'), ('145', '-137')):
          a, b = fonts.horizontal_ink(value, FontRole.BOLD, limit_size)
          value_width = b - a
          a, b = fonts.horizontal_ink(offset, FontRole.MEDIUM, offset_size)
          offset_width = b - a
          width = max(value_width, offset_width) + 20 * scale
          assert width <= LIMIT_RECTS[profile][2]
        ppi = (2160**2 + 1080**2)**.5 / 6 if large else 300
        for text, role, size, minimum in (('65', FontRole.BOLD, limit_size, 2.5 if large else 2.8),
                                         ('+5', FontRole.MEDIUM, offset_size, 1.5 if large else 2.0)):
          top, bottom = fonts.vertical_ink(text, role, size)
          assert (bottom - top) * 25.4 / ppi >= minimum
  finally:
    if owns_context:
      rl.close_window()


def test_large_set_and_limit_share_typography_at_the_saved_position():
  from unittest.mock import patch
  from openpilot.starpilot.ui.onroad_large_widgets import CurrentSpeedHud, UnifiedSpeedWidget
  from openpilot.starpilot.ui.layout_preview_renderer import sample_state
  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, "Native speed-group placement fixture")
  try:
    with BitmapFonts(Profile.LARGE, default_font_directory()) as fonts:
      for metric, value, show_set in product((False, True), (60, 99, 100, 199, None), (False, True)):
        document = default_document()
        document['showMaxSpeed'] = show_set
        document['layouts']['large']['cruise_limits'].update(x=188, y=95)
        current = sample_state('engaged', document)
        factor = 3.6 if metric else 2.2369362921
        # SLC follows this DASH 120 +10 reading, so it is the sign.
        observation = replace(current.speed_limit, speed_limit_mps=120 / factor, accepted_speed_limit_mps=120 / factor,
                              accepted_adjusted_limit_mps=130 / factor, presentation_adjusted_limit_mps=130 / factor,
                              effective_cluster_target_mps=130 / factor)
        current = replace(current, metric=metric, speed_mps=None, cruise_kph=value / factor * 3.6 if value else None,
                          speed_limit=observation)
        from openpilot.starpilot.ui.large_speed_geometry import HORIZON_CARD_PAD_Y, HORIZON_SIGN_SCALE, HORIZON_US_OUTLINE
        calls = []
        hlabels = []
        with patch.object(fonts, 'draw', lambda *args, calls=calls: calls.append(args)), \
             patch('openpilot.starpilot.ui.horizon.label', lambda *args, sink=hlabels: sink.append(args)), \
             patch.object(rl, 'draw_line_ex') as lines, patch.object(rl, 'draw_rectangle'):
          content = rl.Rectangle(30, 30, 1800, 1020)
          UnifiedSpeedWidget(fonts).render(content, current)
          CurrentSpeedHud(fonts).render(content, current)
        calls = [call for call in calls if call[-1].a == 255]
        sign_cx = 188 + 120
        posted = next(call for call in calls if call[0] == '120' and call[1] == FontRole.SET_SPEED)
        left, right = fonts.horizontal_ink(posted[0], posted[1], posted[2])
        assert right - left <= HORIZON_US_OUTLINE[0] - 22
        assert abs(posted[3] + (left + right) / 2 - sign_cx) <= .5
        a, b = fonts.vertical_ink('120', FontRole.SET_SPEED, posted[2])
        assert 60 * 1.3 * HORIZON_SIGN_SCALE <= b - a <= 70 * 1.3 * HORIZON_SIGN_SCALE
        assert abs(posted[4] + (a + b) / 2 - (95 + HORIZON_CARD_PAD_Y + 106)) <= .5
        assert {'DASH', '+10'} <= {call[0] for call in calls} and 'LIMIT' not in {call[0] for call in calls}
        max_drawn = [row[0] for row in hlabels]
        if show_set:
          assert max_drawn[0] == 'MAX' and max_drawn[1] == (str(value) if value is not None else '–')
        else:
          assert max_drawn == []
        assert not any('mph' in call[0] or 'km/h' in call[0] for call in calls)
        lines.assert_not_called()
  finally:
    if owns_context:
      rl.close_window()


@pytest.mark.parametrize('pending', [False, True])
def test_set_and_slc_keep_their_profile_specific_typography(pending):
  from unittest.mock import patch
  from openpilot.starpilot.ui.onroad_compact_widgets import CompactHudRenderer
  from openpilot.starpilot.ui.onroad_large_widgets import CurrentSpeedHud, UnifiedSpeedWidget
  from openpilot.starpilot.ui.tests.test_unified_speed_native import state
  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, 'Shared SET and SLC typography')
  try:
    for profile in Profile:
      with BitmapFonts(profile, default_font_directory()) as fonts:
        widget = UnifiedSpeedWidget(fonts) if profile == Profile.LARGE else CompactHudRenderer(fonts, Path('/unused'))
        try:
          for value in (9, 65, 128):
            current = state(cruise_kph=140)
            # SLC follows this OSM reading, so it is the sign when nothing is pending.
            current = replace(current, speed_limit=replace(current.speed_limit, speed_limit_mps=value / 3.6,
              accepted_source='map', accepted_speed_limit_mps=value / 3.6, accepted_adjusted_limit_mps=value / 3.6,
              pending_speed_limit_mps=value / 3.6 if pending else None,
              pending_adjusted_limit_mps=value / 3.6 if pending else None,
              presentation_adjusted_limit_mps=value / 3.6,
              limiting_max_set=True, effective_cluster_target_mps=value / 3.6))
            calls = []
            hlabels = []
            with patch.object(fonts, 'draw', lambda *args, sink=calls: sink.append(args)), \
                 patch('openpilot.starpilot.ui.horizon.label', lambda *args, sink=hlabels: sink.append(args)), \
                 patch.object(rl, 'draw_rectangle'):
              if isinstance(widget, UnifiedSpeedWidget):
                content = rl.Rectangle(0, 0, 2160, 1080)
                widget.render(content, current)
                CurrentSpeedHud(fonts).render(content, replace(current, speed_mps=None))
              else:
                with patch.object(widget, '_set_speed_opacity', return_value=1.):
                  widget.render_max_speed(current)
                widget._speed_limit_sign(current)
              if pending:
                sign = widget.sign if isinstance(widget, UnifiedSpeedWidget) else widget._speed_limit_widget
                sign.render_confirmation(current)
            rows = {row[0]: row for row in calls if row[-1].a > 0 and (row[-1].r, row[-1].g, row[-1].b) not in ((0, 0, 0), (6, 14, 10), (7, 16, 12))}
            if profile == Profile.COMPACT:
              assert rows['MAX'][1:5] == (FontRole.SEMI_BOLD, 36, 31, 115)
              assert rows['140'][1] == FontRole.SET_SPEED
              assert rows['140'][3:5] == (23, 2)
              assert fonts.measure(*rows['140'][:3]).width <= 128
              assert str(value) in rows and 'OSM' in rows and 'LIMIT' not in rows
              assert not any('mph' in text or 'km/h' in text for text in rows)
              continue
            assert [row[0] for row in hlabels] == ['MAX', '140']
            assert str(value) in rows and 'OSM' in rows and 'SET' not in rows
            assert not any('mph' in text or 'km/h' in text for text in rows)
        finally:
          widget.close()
  finally:
    if owns_context:
      rl.close_window()


def test_pending_confirmation_keeps_three_digit_set_speed_clear():
  from unittest.mock import patch
  from openpilot.starpilot.ui.horizon import label_width
  from openpilot.starpilot.ui.onroad_large_widgets import CurrentSpeedHud
  from openpilot.starpilot.ui.tests.test_unified_speed_native import state
  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, 'Pending confirmation spacing fixture')
  try:
    with BitmapFonts(Profile.LARGE, default_font_directory()) as fonts:
      for metric in (False, True):
        factor = 3.6 if metric else 2.2369362921
        current = state(metric=metric, cruise_kph=100 / factor * 3.6, horizon_layout=True)
        bounds = speed_limit_bounds(Profile.LARGE, current)
        assert bounds is not None
        calls, hlabels = [], []
        with patch.object(fonts, 'draw', lambda *args, sink=calls: sink.append(args)), \
             patch('openpilot.starpilot.ui.horizon.label', lambda *args, sink=hlabels: sink.append(args)), \
             patch.object(rl, 'draw_rectangle'):
          CurrentSpeedHud(fonts).render(rl.Rectangle(30, 30, 1800, 1020), current)
        assert [row[0] for row in hlabels] == ['MAX', '100', 'KM/H' if metric else 'MPH']
        assert all(x + label_width(label, size) < bounds[0] for label, x, _, size, _ in hlabels)
  finally:
    if owns_context:
      rl.close_window()


def test_status_below_set_has_real_ink_clearance_and_fits_its_widget():
  from unittest.mock import patch
  from openpilot.starpilot.ui.onroad_compact_widgets import CompactHudRenderer
  from openpilot.starpilot.ui.onroad_large_widgets import CurrentSpeedHud, UnifiedSpeedWidget
  from openpilot.starpilot.ui.tests.test_unified_speed_native import state
  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, 'SET status clearance')
  try:
    status = 'OVERRIDE 100'
    for profile, set_speed in product(Profile, (70, 100, 199)):
      with BitmapFonts(profile, default_font_directory()) as fonts:
        current = state(cruise_kph=set_speed, slc_prompt_open=True)
        current.customization['layouts']['large']['current_speed'].update(x=640, y=30)
        current = replace(current, speed_limit=replace(current.speed_limit, pending_speed_limit_mps=50/3.6,
          driver_override_active=True, override_basis='persistent', effective_cluster_target_mps=100/3.6))
        widget = UnifiedSpeedWidget(fonts) if profile == Profile.LARGE else CompactHudRenderer(fonts, Path('/unused'))
        if isinstance(widget, CompactHudRenderer):
          widget._set_speed_alpha.x = 1
        calls = []
        hlabels = []
        with patch.object(fonts, 'draw', lambda *args, sink=calls: sink.append(args)), \
             patch('openpilot.starpilot.ui.horizon.label', lambda *args, sink=hlabels: sink.append(args)), \
             patch.object(rl, 'draw_rectangle'), \
             patch('openpilot.starpilot.ui.speed_limit_widget.speed_limit_bounds', return_value=None):
          if isinstance(widget, UnifiedSpeedWidget):
            CurrentSpeedHud(fonts).render(rl.Rectangle(30, 30, 1800, 1020), replace(current, speed_mps=None))
          else:
            widget.render_max_speed(current)
        rows = [row for row in calls if row[-1].a > 0 and (row[-1].r, row[-1].g, row[-1].b) not in ((0, 0, 0), (6, 14, 10), (7, 16, 12))]
        shown_status = 'OVERRIDE' if set_speed == 100 else status
        if profile == Profile.COMPACT:
          number = next(row for row in rows if row[0] == str(set_speed) and row[1] == FontRole.SET_SPEED)
          caption = next(row for row in rows if row[0] == 'MAX')
          assert status not in [row[0] for row in rows]
          bottom = number[4] + fonts.vertical_ink(*number[:3])[1]
          top = caption[4] + fonts.vertical_ink(*caption[:3])[0]
          assert top - bottom >= 6
          assert caption[2] == 36
          assert caption[3:5] == (31, 115)
          assert number[3:5] == (23, 2)
          number_left, number_right = fonts.horizontal_ink(*number[:3])
          assert number_right - number_left <= 128
        else:
          max_row = next(row for row in hlabels if row[0] == str(set_speed))
          caption = next(row for row in rows if row[0] == shown_status)
          num_bottom = max_row[2] + max_row[3]
          cap_top = caption[4] + fonts.vertical_ink(*caption[:3])[0]
          assert cap_top - num_bottom >= 6, (status, set_speed)
          from openpilot.starpilot.ui.large_speed_geometry import PHYSICAL_SCALE
          from openpilot.starpilot.ui.speed_limit_widget import LABEL_SCALE
          nominal = caption[2] * profile.font_scale / Profile.COMPACT.font_scale / PHYSICAL_SCALE
          assert 16 <= nominal <= 22 * 1.3 * LABEL_SCALE[profile] + 1e-9
          left, right = fonts.horizontal_ink(*caption[:3])
          assert right - left <= 176
          assert caption[3] + (left + right) / 2 == pytest.approx(1157)
        widget.close()
  finally:
    if owns_context:
      rl.close_window()


def test_every_slc_state_draws_the_plain_sign_with_real_fonts():
  from unittest.mock import patch
  from openpilot.starpilot.ui.speed_limit_widget import SpeedLimitWidget
  from openpilot.starpilot.ui.tests.test_unified_speed_native import state
  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, 'Plain sign for every SLC state')
  try:
    for profile in Profile:
      with BitmapFonts(profile, default_font_directory()) as fonts:
        widget = SpeedLimitWidget(fonts, profile)
        for variant in ('in_use', 'offset', 'override', 'pedal', 'retained'):
          current = state(cruise_kph=140, longitudinal_overridden=variant == 'pedal')
          adjusted = 110 if variant == 'offset' else 100
          current = replace(current, speed_limit=replace(current.speed_limit,
            source='vision', speed_limit_mps=100/3.6, pending_speed_limit_mps=None,
            accepted_source='vision', accepted_speed_limit_mps=100/3.6, accepted_adjusted_limit_mps=adjusted/3.6,
            presentation_adjusted_limit_mps=adjusted/3.6, effective_cluster_target_mps=(128 if variant == 'override' else adjusted)/3.6,
            limiting_max_set=True, driver_override_active=variant == 'override', override_basis='persistent'))
          if variant == 'retained':
            current = replace(current, speed_limit=replace(current.speed_limit, kind=ObservationKind.STALE,
              speed_limit_mps=None, last_received_speed_limit_mps=100/3.6, last_received_source='vision'))
          calls = []
          with patch.object(fonts, 'draw', lambda *args, sink=calls: sink.append(args)):
            widget.render(current)
          # SLC keeps following its accepted VISION limit through a gap.
          assert [call[0] for call in calls if call[-1].a == 255] == ['VISION', '100'] + (['+10'] if variant == 'offset' else [])
        widget.close()
  finally:
    if owns_context:
      rl.close_window()


def test_galaxy_card_pixels_align_without_reading_font_textures():
  from unittest.mock import patch
  from openpilot.starpilot.ui.layout_preview_renderer import _Canvas, sample_state
  from openpilot.starpilot.ui.onroad_large_widgets import CurrentSpeedHud, UnifiedSpeedWidget
  from openpilot.starpilot.system.starport.projection_layout import (
    default_layout_for_viewport, projection_customization, validate_layout_for_viewport)

  from openpilot.starpilot.ui import layout_preview_renderer
  original_readback = layout_preview_renderer.load_native_target

  def mobile_readback(texture):
    image = original_readback(texture)
    # Raylib's GLES texture readback unbinds the framebuffer instead of restoring
    # the active preview target. Reproduce that side effect on desktop too.
    rl.rl_disable_framebuffer()
    return image

  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, 'Galaxy card alignment fixture')
  target = rl.load_render_texture(*Profile.LARGE.size)
  try:
    for align, projection in product(('center', 'right'), (False, True)):
      # Start with cold font metrics, as when Galaxy creates its preview canvas.
      with BitmapFonts(Profile.LARGE, default_font_directory()) as fonts:
        document = default_document()
        document['speedAlign'] = align
        viewport = (1920, 1080) if projection else None
        if projection:
          layout = default_layout_for_viewport(viewport)
          layout['speedAlign'] = align
          layout['widgets']['cruise_limits']['opacity'] = 50
          document = projection_customization(validate_layout_for_viewport(layout, viewport), document)
        else:
          document['widgetColors']['large']['cruise_limits'] = {'cardFill': '#10191F80'}
          document = validate_document(document)
        state = sample_state('engaged', document)  # MAX 55 / Your ceiling, SLC 49.
        widgets = {'current_speed': CurrentSpeedHud(fonts), 'cruise_limits': UnifiedSpeedWidget(fonts)}
        canvas = _Canvas.__new__(_Canvas)
        canvas.profile, canvas.viewport, canvas.fonts, canvas.target = Profile.LARGE, viewport, fonts, target
        def render(content, state, only_widget, widgets=widgets):
          widgets[only_widget].render(content, state)

        with patch.object(canvas, 'view', SimpleNamespace(_ordered_widgets=render), create=True), \
             patch.object(canvas, '_settle', lambda state: None), \
             patch.dict('openpilot.starpilot.ui.layout_preview_renderer.RUNTIME_PREVIEW_WIDGETS', large=('current_speed', 'cruise_limits')), \
             patch('openpilot.starpilot.system.starport.projection_layout.SPRITE_WIDGETS', ()), \
             patch.object(layout_preview_renderer, 'load_native_target', side_effect=mobile_readback) as readback:
          png = canvas.render_widget_art(state, document['layouts']['large'])
          # A saved 50% background must show on the first frame, without a slider
          # edit triggering another render after the font metrics are warm.
          assert png == canvas.render_widget_art(state, document['layouts']['large'])
          # Only the completed preview is read; measuring glyphs must never change its framebuffer.
          assert readback.call_count == 4
          assert all(call.args[0] is target for call in readback.call_args_list)
        with Image.open(io.BytesIO(png)) as image:
          pixels = np.asarray(image.convert('RGBA'))
          sprites = json.loads(image.info['starpilot-widget-art'])['sprites']
        assert set(sprites) == set(widgets)
        for key, slot in sprites.items():
          x, y, w, h = (slot[field] for field in ('x', 'y', 'width', 'height'))
          sprite = pixels[y:y + h, x:x + w]
          assert slot['visible'] and (sprite[..., 3] > 200).any(), key
          if key == 'cruise_limits':
            background = (sprite[..., 3] == round(255 * .5)) & (sprite[..., :3] == 0).all(axis=2)
            assert (np.count_nonzero(background) > 1000) == projection

  finally:
    rl.unload_render_texture(target)
    if owns_context:
      rl.close_window()


def test_native_signs_offsets_and_captions_fit_their_touch_targets():
  from unittest.mock import Mock, patch
  from openpilot.starpilot.ui.onroad_compact_widgets import CompactHudRenderer
  from openpilot.starpilot.ui.onroad_large_widgets import UnifiedSpeedWidget
  from openpilot.starpilot.ui.onroad_state import speed_limit_bounds
  from openpilot.starpilot.ui.tests.test_unified_speed_native import state
  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, 'SLC caption and touch fixture')
  try:
    for profile in Profile:
      with BitmapFonts(profile, default_font_directory()) as fonts:
        for metric, moved, elapsed in product((False, True), (False, True), (0, 750_000_000, 1_500_000_000)):
          current = state(metric=metric, observed_ns=10_000_000_000+elapsed)
          current = replace(current, speed_limit=replace(current.speed_limit, action_enabled=False))
          factor = 3.6 if metric else 2.2369362921
          current = replace(current, speed_limit=replace(current.speed_limit, speed_limit_mps=120/factor,
            pending_speed_limit_mps=120/factor, pending_adjusted_limit_mps=130/factor, presentation_adjusted_limit_mps=130/factor))
          if moved:
            for key in (('cruise_limits',) if profile == Profile.LARGE else ('max_speed', 'speed_limit')):
              saved = current.customization['layouts'][profile][key]
              saved['x'] += 100 if profile == Profile.LARGE else 16
              saved['y'] += 20 if profile == Profile.LARGE else 4
          calls = []
          with patch.object(fonts, 'draw', lambda *args, calls=calls: calls.append(args)), \
               patch('openpilot.starpilot.ui.horizon.label'), patch.object(rl, 'draw_rectangle'), patch.object(rl, 'draw_line_ex'):
            if profile == Profile.LARGE:
              UnifiedSpeedWidget(fonts).render(rl.Rectangle(30, 30, 1800, 1020), current)
            else:
              hud = CompactHudRenderer(fonts, Mock())
              hud._set_speed_opacity(current, current.observed_ns)
              hud._set_speed_alpha.x = 1.
              hud.render_max_speed(current)
              hud._speed_limit_sign(current)
          ink = {call[0]: (call[3]+fonts.horizontal_ink(call[0], call[1], call[2])[0], call[4]+fonts.vertical_ink(call[0], call[1], call[2])[0],
                          call[3]+fonts.horizontal_ink(call[0], call[1], call[2])[1],
                          call[4]+fonts.vertical_ink(call[0], call[1], call[2])[1])
                 for call in calls if call[-1].a == 255}
          assert 'SET' not in ink and 'OSM' in ink
          assert ink['120'][3] < ink['+10'][1]
          bounds = speed_limit_bounds(profile, current)
          assert bounds is not None
          left, top, right, bottom = bounds
          for label in ('OSM', '120', '+10'):
            x1, y1, x2, y2 = ink[label]
            assert left < x1 < x2 < right and top <= y1 < y2 < bottom
          assert not slc_controls(profile, replace(current, slc_prompt_open=True))
  finally:
    if owns_context:
      rl.close_window()


@pytest.mark.parametrize('profile', list(Profile))
def test_preview_sprite_keeps_the_full_confirmation_and_sign_scenes(profile):
  import json
  from unittest.mock import patch
  from openpilot.starpilot.ui.layout_preview_renderer import _Canvas, _straight_rgba, sample_state
  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, 'SLC preview crop fixture')
  canvas = _Canvas(profile)
  owner = 'speed_limit' if profile == Profile.COMPACT else 'cruise_limits'
  positions = (8, 10) if profile == Profile.COMPACT else (75, 95)
  width, height = profile.size
  try:
    for y, scene, vienna in product(positions, ('slc_notice', 'slc_pending', 'slc_retained', 'slc_display', 'slc_max'), (False, True)):
      document = default_document()
      document['layouts'][profile][owner]['y'] = y
      assert validate_document(document)['layouts'][profile][owner]['y'] == y
      state = sample_state(scene, document)
      state = replace(state, appearance=replace(state.appearance, use_vienna_sign=vienna))
      with patch.dict('openpilot.starpilot.ui.layout_preview_renderer.RUNTIME_PREVIEW_WIDGETS', {str(profile): (owner,)}):
        png = canvas.render_widget_art(state, document['layouts'][profile])
      with Image.open(io.BytesIO(png)) as sheet:
        slot = json.loads(sheet.info['starpilot-widget-art'])['sprites'][owner]
        sprite = sheet.crop((slot['x'], slot['y'], slot['x']+slot['width'], slot['y']+slot['height']))
        rebuilt = Image.new('RGBA', profile.size)
        rebuilt.paste(sprite, (round(document['layouts'][profile][owner]['x']+slot['offsetX']), round(y+slot['offsetY'])))
      assert canvas.target is not None
      from openpilot.starpilot.ui.render_target import load_render_target
      image = load_render_target(canvas.target)
      try:
        rl.image_flip_vertical(image)
        direct = np.frombuffer(_straight_rgba(bytes(image.data[:width*height*4])), np.uint8).reshape(height, width, 4)
      finally:
        rl.unload_image(image)
      assert np.array_equal(direct[..., 3], np.asarray(rebuilt)[..., 3])
      if profile == Profile.COMPACT:
        if scene in ('slc_notice', 'slc_pending'):
          assert (slot['offsetX'], slot['offsetY'], slot['width'], slot['height']) == (-162, -8, 318, 159)
        else:
          assert (slot['offsetX'], slot['offsetY'], slot['width'], slot['height']) == (-12, 0, SIGN_WIDTH+24, SIGN_HEIGHT+20+12-y)
      assert np.any(direct[..., 3]), (profile, y, scene)
  finally:
    canvas.close()
    if owns_context:
      rl.close_window()


def test_large_sources_and_confirmation_text_have_clearance_below_both_signs():
  from unittest.mock import patch
  from openpilot.starpilot.ui.onroad import OnroadView
  from openpilot.starpilot.ui.onroad_large_widgets import UnifiedSpeedWidget
  from openpilot.starpilot.ui.onroad_state import SourceReading
  from openpilot.starpilot.ui.tests.test_unified_speed_native import state
  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, 'Large sign sources and confirmation spacing')
  try:
    with BitmapFonts(Profile.LARGE, default_font_directory()) as fonts:
      widget = UnifiedSpeedWidget(fonts)
      view = OnroadView.__new__(OnroadView)
      view.personality = Mock()
      view.fonts = fonts
      view.unified_speed = widget
      for vienna, separate in product((False, True), repeat=2):
        current = state(slc_prompt_open=True)
        current.customization.update(speedSources=True, speedSourcesCard=separate)
        current = replace(current, customization=validate_document(current.customization),
          appearance=replace(current.appearance, use_vienna_sign=vienna),
          speed_limit=replace(current.speed_limit, source_readings=tuple(
            SourceReading(source, True, 'valid', 50/3.6) for source in ('dashboard', 'map', 'vision'))))
        calls = []
        with patch.object(fonts, 'draw', lambda *args, sink=calls: sink.append(args)):
          widget.render(rl.Rectangle(30, 30, 1800, 1020), current)
          view._slc_actions(current)
        foreground = [call for call in calls if call[-1].a == 255]
        action_bottom = max(y+fonts.vertical_ink(text, role, size)[1]
                            for text, role, size, _, y, _ in foreground if text in ('ACCEPT', 'REJECT'))
        source_top = min(y+fonts.vertical_ink(text, role, size)[0]
                         for text, role, size, _, y, _ in foreground if text in ('Dash', 'Map', 'Vision'))
        assert action_bottom+8 <= source_top
      widget.close()
  finally:
    if owns_context:
      rl.close_window()


def test_source_card_action_sprite_contains_both_actual_button_rows():
  import json
  from unittest.mock import patch
  from openpilot.starpilot.ui.layout_preview_renderer import _Canvas, sample_state
  from openpilot.starpilot.ui.onroad import OnroadView

  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, 'SLC source card widget art')
  target = rl.load_render_texture(*Profile.LARGE.size)
  try:
    with BitmapFonts(Profile.LARGE, default_font_directory()) as fonts:
      document = default_document()
      document.update(speedSources=True, speedSourcesCard=True)
      document = validate_document(document)
      from openpilot.starpilot.ui.onroad_customization import fit_to_road
      document = fit_to_road(document, 1860)
      state = sample_state('slc_pending', document)
      view = OnroadView.__new__(OnroadView)
      view.personality = Mock()
      view.fonts = fonts
      from openpilot.starpilot.ui.onroad_large_widgets import UnifiedSpeedWidget
      view.unified_speed = UnifiedSpeedWidget(fonts)
      canvas = _Canvas.__new__(_Canvas)
      canvas.profile, canvas.viewport, canvas.fonts, canvas.target = Profile.LARGE, None, fonts, target
      with patch.object(canvas, 'view', SimpleNamespace(_ordered_widgets=lambda content, state, **kw: view._slc_actions(state)), create=True), \
           patch.object(canvas, '_settle', lambda state: None), \
           patch.dict('openpilot.starpilot.ui.layout_preview_renderer.RUNTIME_PREVIEW_WIDGETS', large=('cruise_limits',)):
        png = canvas.render_widget_art(state, document['layouts']['large'])
      with Image.open(io.BytesIO(png)) as image:
        from openpilot.starpilot.ui.large_speed_geometry import HORIZON_ACTIVE_HEIGHT, HORIZON_CARD_WIDTH
        slot = json.loads(image.info['starpilot-widget-art'])['sprites']['cruise_limits']
        assert slot['width'] >= HORIZON_CARD_WIDTH - 30 and slot['height'] >= HORIZON_ACTIVE_HEIGHT - 10
        alpha = np.asarray(image.convert('RGBA'))[..., 3]
      origin = document['layouts']['large']['cruise_limits']
      for control in slc_controls(Profile.LARGE, state):
        left, top, right, bottom = control.bounds
        x1, x2 = [round(value - origin['x'] - slot['offsetX'] + slot['x']) for value in (left, right)]
        y1, y2 = [round(value - origin['y'] - slot['offsetY'] + slot['y']) for value in (top, bottom)]
        assert np.count_nonzero(alpha[y1:y2, x1:x2] > 200) > 50, control.label
        assert np.mean(alpha[y1:y2, x1:x2] == 0) > .60, 'Button border and label leave the camera visible'
      accept, reject = slc_controls(Profile.LARGE, state)
      gap_y = round((accept.bounds[3] + reject.bounds[1]) / 2 - origin['y'] - slot['offsetY'] + slot['y'])
      gap_x = round((accept.bounds[0] + accept.bounds[2]) / 2 - origin['x'] - slot['offsetX'] + slot['x'])
      assert alpha[gap_y, gap_x] == 0, 'The space between choices keeps the camera visible'
  finally:
    rl.unload_render_texture(target)
    if owns_context:
      rl.close_window()


def test_both_sign_styles_contain_text_and_arrows_at_each_profile_scale():
  from openpilot.starpilot.ui.large_speed_geometry import HORIZON_SIGN_SCALE, HORIZON_US_OUTLINE, HORIZON_VIENNA_RING_SCALE
  from openpilot.starpilot.ui.onroad_state import SIGN_PADDING
  from openpilot.starpilot.ui.speed_limit_widget import LABEL_SCALE, SpeedLimitWidget
  from unittest.mock import patch
  from openpilot.starpilot.ui.tests.test_unified_speed_native import state
  from openpilot.starpilot.ui.speed_limit_shapes import ATLAS_PATH, SPRITES, SPRITE_DENSITIES
  glyphs = {}
  painted_pixels = {}
  with Image.open(ATLAS_PATH) as atlas:
    for size in ('large', 'compact'):
      sx, sy, sw, sh = SPRITES[f'arrow_{size}']
      bbox = atlas.crop((sx, sy, sx+sw, sy+sh)).getchannel('A').point(lambda alpha: 255 if alpha > 40 else 0).getbbox()
      assert bbox is not None
      glyphs[size] = tuple(value / SPRITE_DENSITIES.get(f'arrow_{size}', 1)
                           for value in (bbox[0]-sw/2, bbox[1]-sh/2, bbox[2]-sw/2, bbox[3]-sh/2))
      rows, columns = np.nonzero(np.asarray(atlas.crop((sx, sy, sx+sw, sy+sh)).getchannel('A')) > 40)
      painted_pixels[size] = np.column_stack((columns+.5-sw/2, rows+.5-sh/2)) / SPRITE_DENSITIES.get(f'arrow_{size}', 1)
  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, 'Contained signs on both device profiles')
  try:
    for profile in Profile:
      with BitmapFonts(profile, default_font_directory()) as fonts:
        widget = SpeedLimitWidget(fonts, profile)
        scale = widget.scale
        positions = ((88, 75), (188, 95), (1642, 800)) if profile == Profile.LARGE else ((320, 16), (100, 0), (348, 96))
        for vienna, (source, heading), (posted, offset), elapsed, (saved_x, y), direction, retained in product(
            (False, True), (('map', 'OSM'), ('vision', 'VISION')),
            ((65, 5), (120, 10), (130, -10), (145, -137), (199, -191), (200, -192), (252, -244), (406, -261), (55, 0)),
            (0, 350_000_000, 2_100_000_000), positions, (-1, 1), (False, True)):
          case = (profile, vienna, source, posted, offset, elapsed, saved_x, y, direction, retained)
          current = state(observed_ns=10_000_000_000+elapsed)
          key = 'cruise_limits' if profile == Profile.LARGE else 'speed_limit'
          current.customization['layouts'][profile][key].update(x=saved_x, y=y)
          current = replace(current, speed_mps=(posted+offset+direction*2)/3.6,
            appearance=replace(current.appearance, use_vienna_sign=vienna),
            speed_limit=replace(current.speed_limit, source=source, speed_limit_mps=posted/3.6,
              pending_speed_limit_mps=posted/3.6, action_enabled=False, presentation_adjusted_limit_mps=(posted+offset)/3.6))
          if retained:
            current = replace(current, speed_limit=replace(current.speed_limit, kind=ObservationKind.STALE,
              speed_limit_mps=None, pending_speed_limit_mps=None, last_received_speed_limit_mps=posted/3.6,
              last_received_source=source, last_received_adjusted_limit_mps=(posted+offset)/3.6))
          bounds = speed_limit_bounds(profile, current)
          assert bounds is not None
          if profile == Profile.COMPACT:
            x, y = bounds[0] + 12, bounds[1] + SIGN_PADDING[profile][0]
          else:
            x, y = (bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2
          calls = []
          with patch.object(fonts, 'draw', lambda *args, sink=calls: sink.append(args)), \
               patch.object(widget.shapes, 'arrow') as arrow_draw:
            widget.render(current)
          calls = [call for call in calls if call[-1].a == 255]
          assert sum(call[0] == heading for call in calls) == 1, case
          assert all(call[0] != 'LIMIT' for call in calls), case
          ink = []
          for text, role, size, left, top, color in calls:
            a, b = fonts.horizontal_ink(text, role, size)
            c, d = fonts.vertical_ink(text, role, size)
            box = left + a, top + c, left + b, top + d
            if vienna:
              if profile == Profile.COMPACT:
                ring = scale
                cx, cy = x + 64 * scale, y + 72 * scale
              else:
                ring = HORIZON_VIENNA_RING_SCALE
                cx, cy = x, y
              assert all((px - cx) ** 2 + (py - cy) ** 2 <= (47 * ring) ** 2
                         for px, py in product((box[0], box[2]), (box[1], box[3]))), case
              expected = widget.pulse.color(rl.Color(244, 247, 245, 255), current.observed_ns / 1e9)
              assert (color.r, color.g, color.b, color.a) == (expected.r, expected.g, expected.b, expected.a), case
            elif profile == Profile.LARGE:
              half_w, half_h = HORIZON_US_OUTLINE[0] / 2, HORIZON_US_OUTLINE[1] / 2
              assert x - half_w + 4 <= box[0] < box[2] <= x + half_w - 4, case
              assert y - half_h + 4 <= box[1] < box[3] <= y + half_h - 4, case
            else:
              # The inner stroke ends at x+4/x+124; keep one clear pixel beside the glyphs.
              assert x + 5 * scale <= box[0] < box[2] <= x + 123 * scale, case
              assert y + 7 * scale <= box[1] < box[3] <= y + 137 * scale, case
            ink.append((text, box))
            label = 1 if role == FontRole.SET_SPEED or (vienna and role == FontRole.BOLD) else LABEL_SCALE[profile]
            ring_norm = (HORIZON_VIENNA_RING_SCALE / LARGE_SIGN_SCALE if vienna else HORIZON_SIGN_SCALE) if profile == Profile.LARGE else 1
            nominal_size = size / widget.text_scale / ring_norm / label
            if role == FontRole.BOLD and text == str(posted):
              assert (20 if vienna else 10) <= nominal_size <= 58.01, case
            elif role == FontRole.BOLD:
              assert 12 <= nominal_size <= 28.01, case
            elif role == FontRole.MEDIUM:
              assert 10 <= nominal_size <= (30 if vienna else 27) + .01, case
          if retained:
            arrow_draw.assert_not_called()
          else:
            arrow_draw.assert_called_once()
            size, ax, ay, arrow_direction, _ = arrow_draw.call_args.args
            assert size == 'compact', case
            assert arrow_direction == direction, case
            arrow_scale = arrow_draw.call_args.kwargs['scale']
            glyph = glyphs[size]
            left, top, right, bottom = glyph if direction > 0 else (-glyph[2], -glyph[3], -glyph[0], -glyph[1])
            arrow = ax + left * arrow_scale, ay + top * arrow_scale, ax + right * arrow_scale, ay + bottom * arrow_scale
            label_box = next(box for text, box in ink if text == heading)
            expected_gap = 6 * (HORIZON_VIENNA_RING_SCALE if vienna and profile == Profile.LARGE else scale)
            if not (profile == Profile.COMPACT and not vienna):
              assert label_box[2] < arrow[0]
            else:
              assert abs(arrow[0] - label_box[2] - expected_gap) <= 1, case
              assert abs((label_box[0] + arrow[2]) / 2 - (x + 64 * scale)) <= .5, case
            assert abs((label_box[1] + label_box[3]) / 2 - (arrow[1] + arrow[3]) / 2) <= 1.5, case
            if vienna:
              ring = HORIZON_VIENNA_RING_SCALE if profile == Profile.LARGE else scale
              cx, cy = (x, y) if profile == Profile.LARGE else (x + 64 * scale, y + 72 * scale)
              pixels = painted_pixels[size] * (arrow_scale if direction > 0 else -arrow_scale) + (ax, ay)
              assert np.all(np.linalg.norm(pixels - (cx, cy), axis=1) <= 47 * ring), case
              assert .95 * (label_box[3] - label_box[1]) <= arrow[3] - arrow[1] <= 1.25 * (label_box[3] - label_box[1]), case
            elif profile == Profile.LARGE:
              half_w, half_h = HORIZON_US_OUTLINE[0] / 2, HORIZON_US_OUTLINE[1] / 2
              assert x - half_w + 4 <= arrow[0] < arrow[2] <= x + half_w - 4, case
              assert y - half_h + 4 <= arrow[1] < arrow[3] <= y + half_h - 4, case
              assert label_box[2] + 4 <= arrow[0]
              assert arrow[3] + 6 <= next(box[1] for text, box in ink if text == str(posted))
            else:
              assert x + 7 * scale <= arrow[0] < arrow[2] <= x + 121 * scale, case
              assert y + 7 * scale <= arrow[1] < arrow[3] <= y + 137 * scale, case
              assert all(box[2] + 4 * scale <= arrow[0] for text, box in ink if text == heading), (case, ink, arrow)
              assert arrow[3] + 6 * scale <= next(box[1] for text, box in ink if text == str(posted))
            ink.append(('arrow', arrow))
          for index, (_, a) in enumerate(ink):
            for _, b in ink[index+1:]:
              assert not (a[0]<b[2] and a[2]>b[0] and a[1]<b[3] and a[3]>b[1]), (case, a, b)
        widget.close()
  finally:
    if owns_context:
      rl.close_window()


def test_sign_profiles_share_layout_and_keep_aligned_numbers():
  from unittest.mock import Mock, patch
  from openpilot.starpilot.ui.large_speed_geometry import HORIZON_SIGN_SCALE, HORIZON_VIENNA_RING_SCALE, US_SIGN_ASPECT, US_VISION_LABEL_FRACTION
  from openpilot.starpilot.ui.speed_limit_widget import LABEL_SCALE, SpeedLimitWidget
  from openpilot.starpilot.ui.tests.test_unified_speed_native import state
  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, 'Shared sign scale and sharpness fixture')
  try:
    with BitmapFonts(Profile.COMPACT, default_font_directory()) as small, BitmapFonts(Profile.LARGE, default_font_directory()) as large:
      for vienna, source, (value, offset), pending in product(
          (False, True), ('map', 'vision'), ((65, 5), (120, 10), (145, -137), (70, 0)), (False, True)):
        current = state()
        current = replace(current, appearance=replace(current.appearance, use_vienna_sign=vienna),
          speed_limit=replace(current.speed_limit, source=source, speed_limit_mps=value/3.6,
            pending_speed_limit_mps=value/3.6 if pending else None, action_enabled=False, presentation_adjusted_limit_mps=(value+offset)/3.6))
        drawn = []
        ring_ratio = HORIZON_VIENNA_RING_SCALE / LARGE_SIGN_SCALE
        for fonts in (small, large):
          widget = SpeedLimitWidget(fonts, fonts.profile)
          widget.shapes = Mock()
          calls = []
          with patch.object(fonts, 'draw', lambda *args, sink=calls: sink.append(args)):
            widget.render(current)
          calls = [call for call in calls if call[-1].a == 255]
          assert all(float(call[3]).is_integer() and float(call[4]).is_integer()
                     for call in calls if call[1] != FontRole.SET_SPEED)
          norm = (ring_ratio if vienna else HORIZON_SIGN_SCALE) if fonts.profile == Profile.LARGE else 1
          heading = calls[0][2] / (widget.text_scale * norm) / (1 if vienna else LABEL_SCALE[fonts.profile])
          if not vienna:
            assert heading <= 28
          elif fonts.profile == Profile.LARGE and not pending:
            assert 18 <= heading <= 21
          elif vienna and pending and source == 'vision':
            assert 14 <= round(heading) <= 18
          else:
            assert abs(heading - 18) < 1e-9
          drawn.append((widget, calls))
        small_widget, small_calls = drawn[0]
        large_widget, large_calls = drawn[1]
        small_center = next(getattr(small_widget.shapes, name).call_args.args[1] for name in ('outline', 'thick_outline', 'circle')
                            if getattr(small_widget.shapes, name).call_args)
        large_bounds = speed_limit_bounds(Profile.LARGE, current)
        assert large_bounds is not None
        large_center = (large_bounds[1] + large_bounds[3]) / 2
        large_center_x = (large_bounds[0] + large_bounds[2]) / 2
        assert [call[0] for call in small_calls] == [call[0] for call in large_calls]
        if not vienna:
          assert small_calls[1][1] == large_calls[1][1] == FontRole.SET_SPEED
        start = int(vienna and not pending)
        for a, b in zip(small_calls[start:], large_calls[start:], strict=True):
          large_norm = ring_ratio if vienna else HORIZON_SIGN_SCALE
          small_size = a[2] / small_widget.text_scale
          large_size = b[2] / large_widget.text_scale / large_norm
          assert (a[-1].r, a[-1].g, a[-1].b, a[-1].a) == (b[-1].r, b[-1].g, b[-1].b, b[-1].a)
          if vienna or a[1] == FontRole.SET_SPEED:
            assert abs(small_size - large_size) < .25
            small_x, large_x = (fonts_x + sum(f.horizontal_ink(*call[:3])) / 2 for f, fonts_x, call in ((small, a[3], a), (large, b[3], b)))
            assert abs((small_x - 314 - 64) - (large_x - large_center_x) / LARGE_SIGN_SCALE / large_norm) <= 1
            if vienna:
              assert abs((a[4] + sum(small.vertical_ink(*a[:3])) / 2 - small_center) -
                         (b[4] + sum(large.vertical_ink(*b[:3])) / 2 - large_center) / LARGE_SIGN_SCALE / large_norm) <= 1
          elif source == 'vision':
            left, right = large.horizontal_ink(*b[:3])
            max_heading_width = (220 if offset else 176) * US_SIGN_ASPECT * US_VISION_LABEL_FRACTION
            assert 0 < right - left <= max_heading_width + 1e-9
            assert large_size <= small_size * LABEL_SCALE[Profile.LARGE] + 1e-9
          else:
            assert small_size * .9 <= large_size <= small_size * LABEL_SCALE[Profile.LARGE] + 1e-9
        if pending:
          for widget in (small_widget, large_widget):
            asset, x, y, _, _ = widget.shapes.arrow.call_args.args
            assert asset == 'compact' and float(x).is_integer() and float(y).is_integer()
        else:
          small_widget.shapes.arrow.assert_not_called()
          large_widget.shapes.arrow.assert_not_called()
  finally:
    if owns_context:
      rl.close_window()


def test_v5_geometry_migrates_the_card():
  doc = default_document()
  doc['version'] = 5
  doc['speedSources'] = True
  doc['layouts']['large']['cruise_limits'].update(x=1550, y=638)
  doc['layouts']['large']['speed_limit_actions'] = {'x': 1550, 'y': 954, 'enabled': True}
  migrated = validate_document(doc)
  assert migrated['version'] == 22
  assert migrated['layouts']['large']['cruise_limits'] == default_document()['layouts']['large']['cruise_limits']
  assert 'speed_limit_actions' not in migrated['layouts']['large']
  assert migrated['speedSources'] is True
  assert doc['layouts']['large']['cruise_limits']['x'] == 1550
  assert validate_document(migrated) == migrated


def test_pending_choices_use_the_sign_with_separated_horizontal_targets():
  state = road()
  state = replace(state, slc_prompt_open=True, speed_limit=replace(state.speed_limit, pending_speed_limit_mps=25))
  accept, decline = slc_controls(Profile.LARGE, state)
  assert accept.bounds[3] < decline.bounds[1]
  assert accept.bounds[0] == decline.bounds[0] and accept.bounds[2] == decline.bounds[2]
  assert (accept.label, decline.label) == ('Accept', 'Reject')


def test_projection_v1_layout_migrates_without_losing_other_widgets():
  viewport = (2880, 1080)
  doc = default_layout_for_viewport(viewport)
  doc['version'] = 1
  doc['widgets']['speed_limit_actions'] = {'x': 88, 'y': 447, 'enabled': True}
  doc['widgets']['current_speed'].update(x=1400, y=100)
  migrated = validate_layout_for_viewport(doc, viewport)
  assert migrated['version'] == 7
  assert 'speed_limit_actions' not in migrated['widgets']
  assert migrated['widgets']['current_speed'] == doc['widgets']['current_speed']
  assert validate_layout_for_viewport(migrated, viewport) == migrated


def test_committed_projection_v1_right_edge_is_preserved_and_clamped():
  viewport = (1860, 1080)
  doc = default_layout_for_viewport(viewport)
  doc['version'] = 1
  doc['widgets']['cruise_limits'].update(x=1654, y=75)
  doc['widgets']['speed_limit_actions'] = {'x': 1654, 'y': 500, 'enabled': True}
  migrated = validate_layout_for_viewport(doc, viewport)
  card = migrated['widgets']['cruise_limits']
  assert confirmation_bounds('large', card['x'], card['y'], opened=True)[2] <= 1830
  assert confirmation_bounds('large', card['x']+1, card['y'], opened=True)[2] > 1830
  assert 'speed_limit_actions' not in migrated['widgets']



@pytest.mark.parametrize('wheel_confirmation', [False, True])
def test_chooser_binds_the_target_to_accept_and_keeps_all_native_ink_inside_its_control(wheel_confirmation):
  from unittest.mock import patch
  from openpilot.starpilot.ui.large_speed_geometry import PROMPT_SCALE
  from openpilot.starpilot.ui.speed_limit_widget import SpeedLimitWidget
  from openpilot.starpilot.ui.speed_limit_shapes import ATLAS_PATH, SPRITES, SPRITE_DENSITIES
  from openpilot.starpilot.ui.tests.test_slc_ui_actions import state
  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, 'Confirmation typography fixture')
  try:
    for profile in Profile:
      # The open prompt is drawn at finger size, the device's physical scale.
      scale = PROMPT_SCALE[profile]
      with BitmapFonts(profile, default_font_directory()) as fonts:
        widget = SpeedLimitWidget(fonts, profile)
        try:
          for metric, posted, offset, show_offset in ((False, 65, 5, True), (True, 120, 10, True),
                                                       (True, 50, -5, True), (False, 65, 5, False),
                                                       (True, 120, 10, False), (True, 50, -5, False),
                                                       (True, 110, 10, True), (True, 110, 10, False),
                                                       (False, 5, 0, False), (True, 5, 0, False)):
            current = state()
            factor = 3.6 if metric else 2.2369362921
            obs = replace(current.speed_limit, source='vision', speed_limit_mps=posted / factor,
                          pending_speed_limit_mps=posted / factor,
                          pending_adjusted_limit_mps=(posted + offset) / factor,
                          presentation_adjusted_limit_mps=(posted + offset) / factor)
            current = replace(current, speed_limit=obs, metric=metric, show_slc_offset=show_offset,
                              slc_wheel_confirmation_available=wheel_confirmation)
            notice_calls = []
            with patch.object(fonts, 'draw', lambda *args, sink=notice_calls: sink.append(args)):
              widget.render_confirmation(current)
            notice_calls = [call for call in notice_calls if call[-1].a == 255]
            notice_bounds = speed_limit_bounds(profile, current)
            assert notice_bounds is not None
            boxes = {}
            for text, role, size, x, y, _ in notice_calls:
              left, right = fonts.horizontal_ink(text, role, size)
              top, bottom = fonts.vertical_ink(text, role, size)
              boxes[text] = (x + left, y + top, x + right, y + bottom)
              if profile == Profile.LARGE:
                assert notice_bounds[0] + 8 <= x + left < x + right <= notice_bounds[2] - 8
                assert notice_bounds[1] + 2 <= y + top < y + bottom <= notice_bounds[3] - 4
              else:
                assert notice_bounds[0] + 8 * scale <= x + left < x + right <= notice_bounds[2] - 8 * scale
                assert notice_bounds[1] + 8 * scale <= y + top < y + bottom <= notice_bounds[3] - 4 * scale
            number = boxes[str(posted)]
            center_x = (notice_bounds[0] + notice_bounds[2]) / 2
            if profile == Profile.LARGE:
              assert (number[0] + number[2]) / 2 == pytest.approx(center_x)
            else:
              right = boxes[f'{offset:+d}'][2] if show_offset else number[2]
              assert (number[0] + right) / 2 == pytest.approx(center_x)
            assert boxes['VISION'][3] + 6 * scale <= number[1]
            assert number[3] + 6 * scale <= boxes['NEW LIMIT'][1]
            assert boxes['NEW LIMIT'][3] + 6 * scale <= boxes['ACCEPT' if wheel_confirmation else 'Tap to review'][1]
            if show_offset:
              assert boxes[f'{offset:+d}'][3] == pytest.approx(number[3])
              if profile == Profile.LARGE:
                assert boxes[f'{offset:+d}'][0] - number[2] == pytest.approx(5, abs=.5)
            else:
              assert f'{offset:+d}' not in boxes
            current = replace(current, slc_prompt_open=True)
            if posted == 110:
              document = default_document()
              document['showMaxSpeed'] = False
              document['layouts']['compact']['max_speed']['enabled'] = False
              current = replace(current, customization=document, speed_limit=replace(current.speed_limit,
                driver_override_active=True, override_basis='persistent', effective_cluster_target_mps=128 / 3.6))
            calls = []
            with patch.object(fonts, 'draw', lambda *args, sink=calls: sink.append(args)), \
                 patch.object(rl, 'draw_rectangle_rounded'), patch.object(rl, 'draw_rectangle_rounded_lines_ex'):
              widget.render_confirmation(current)
            calls = [call for call in calls if call[-1].a == 255]
            if posted == 110:
              context = 'Now: OVERRIDE 128'
            else:
              context = 'NEW LIMIT'
            assert [call[0] for call in calls] == [context, 'ACCEPT', str(posted + offset), 'REJECT', 'NEW LIMIT']
            bounds = speed_limit_bounds(profile, current)
            assert bounds is not None
            for text, role, size, x, y, _ in calls[:1]:
              left, right = fonts.horizontal_ink(text, role, size)
              top, bottom = fonts.vertical_ink(text, role, size)
              assert x + left >= bounds[0] + 10
              assert x + right <= bounds[2] - 10
              top_min, bot_max = (bounds[1] + 1, bounds[1] + 32) if profile == Profile.LARGE else (bounds[1] + 8, bounds[1] + 60)
              assert top_min <= y + top < y + bottom <= bot_max
            row_centers = []
            for control, content in zip(slc_controls(profile, current), (calls[1:3], calls[3:]), strict=True):
              label_bottom = 0
              btn_boxes = []
              cx, cy = (control.bounds[0] + control.bounds[2]) / 2, (control.bounds[1] + control.bounds[3]) / 2
              if profile == Profile.COMPACT:
                name = 'button_compact'
                sx, sy, sw, sh = SPRITES[name]
                with Image.open(ATLAS_PATH) as atlas:
                  alpha = np.asarray(atlas.crop((sx, sy, sx + sw, sy + sh)).getchannel('A'))
                horizontal = np.flatnonzero(alpha[sh // 2])
                vertical = np.flatnonzero(alpha[:, sw // 2])
                inner_left, inner_right = horizontal[horizontal < sw / 2][-1] + 1, horizontal[horizontal > sw / 2][0]
                inner_top, inner_bottom = vertical[vertical < sh / 2][-1] + 1, vertical[vertical > sh / 2][0]
                density = SPRITE_DENSITIES[name]
                interior = (cx + (inner_left - sw / 2) * scale / density, cy + (inner_top - sh / 2) * scale / density,
                            cx + (inner_right - sw / 2) * scale / density, cy + (inner_bottom - sh / 2) * scale / density)
                contour, padding = 1., 9 * scale
              else:
                interior = (control.bounds[0] + 3., control.bounds[1] + 3., control.bounds[2] - 3., control.bounds[3] - 3.)
                contour, padding = 0., 6.
              for text, role, size, x, y, _ in content:
                left, right = fonts.horizontal_ink(text, role, size)
                top, bottom = fonts.vertical_ink(text, role, size)
                btn_boxes.append((x + left, y + top, x + right, y + bottom))
                assert min(x + left - interior[0], interior[2] - x - right,
                           y + top - interior[1], interior[3] - y - bottom) - contour >= padding
                if text == control.label.upper():
                  label_bottom = y + bottom
                  assert (bottom - top) / (scale if profile == Profile.COMPACT else 1) * 25.4 / 300 >= 1.5
                else:
                  assert y + top >= label_bottom + 4
              assert (btn_boxes[0][0] + btn_boxes[0][2]) / 2 == pytest.approx(cx)
              assert (min(box[0] for box in btn_boxes[1:]) + max(box[2] for box in btn_boxes[1:])) / 2 == pytest.approx(cx)
              row_centers.append(tuple((box[1] + box[3]) / 2 - control.bounds[1] for box in btn_boxes))
              if control.label == 'Accept':
                assert abs((btn_boxes[0][1] + btn_boxes[1][3]) / 2 - cy) < 3 * scale
                if profile == Profile.COMPACT or posted != 110:
                  mm = (btn_boxes[1][3] - btn_boxes[1][1]) / (scale if profile == Profile.LARGE else 1) * 25.4 / 300
                  assert mm >= (2.3 if profile == Profile.LARGE else 2.7)
            assert row_centers[0] == pytest.approx(row_centers[1])
        finally:
          widget.close()
  finally:
    if owns_context:
      rl.close_window()


def test_horizon_slc_fixed_frames_and_scaled_layouts():
  from unittest.mock import patch
  from openpilot.starpilot.ui.large_speed_geometry import CARD_HEIGHT, HORIZON_US_OUTLINE, HORIZON_VIENNA_RING_SCALE, WIDTH
  from openpilot.starpilot.ui.speed_limit_widget import SpeedLimitWidget
  from openpilot.starpilot.ui.tests.test_unified_speed_native import state
  owns_context = not rl.is_window_ready()
  if owns_context:
    rl.init_window(128, 128, 'Horizon SLC spine and scale invariants')
  try:
    with BitmapFonts(Profile.LARGE, default_font_directory()) as fonts:
      for scale_pct, vienna, show_max in product((50, 75, 100, 125, 150), (False, True), (True, False)):
        s = scale_pct / 100
        doc = default_document()
        doc['showMaxSpeed'] = show_max
        doc['layouts']['large']['cruise_limits'].update(x=120, y=60, scale=scale_pct, opacity=0)
        base_steady = replace(state(metric=True, show_slc_offset=False), customization=doc,
                              appearance=replace(state().appearance, use_vienna_sign=vienna),
                              speed_limit=replace(state().speed_limit, source='map', accepted_source='map',
                                                  speed_limit_mps=65 / 3.6, accepted_speed_limit_mps=65 / 3.6,
                                                  accepted_adjusted_limit_mps=65 / 3.6, pending_speed_limit_mps=None,
                                                  presentation_adjusted_limit_mps=65 / 3.6))
        with_offset = replace(base_steady, show_slc_offset=True,
                              speed_limit=replace(base_steady.speed_limit, accepted_adjusted_limit_mps=75 / 3.6,
                                                  presentation_adjusted_limit_mps=75 / 3.6))
        frames = []
        for variant in (base_steady, with_offset):
          w = SpeedLimitWidget(fonts, Profile.LARGE)
          w.shapes = Mock()
          draws = []
          with patch.object(fonts, 'draw', lambda *args, sink=draws: sink.append(args)), \
               patch.object(rl, 'draw_rectangle_rounded_lines_ex') as us_outline:
            w.render(variant)
          if vienna:
            geom = (w.shapes.circle.call_args.args[:2], w.shapes.circle.call_args.kwargs['scale'])
          else:
            rec = us_outline.call_args.args[0]
            geom = ((rec.x, rec.y, rec.width, rec.height), HORIZON_US_OUTLINE)
          frames.append((geom, draws))
        # The Vienna ring stays fixed. The US sign grows vertically for the offset while keeping its center.
        if vienna:
          assert frames[0][0][0] == pytest.approx(frames[1][0][0])
          assert frames[0][0][1] == pytest.approx(HORIZON_VIENNA_RING_SCALE * s)
        else:
          (x0, y0, w0, h0), (x1, y1, w1, h1) = (frame[0][0] for frame in frames)
          assert (h0, h1) == pytest.approx((176 * s, HORIZON_US_OUTLINE[1] * s))
          assert (w0 / h0, w1 / h1) == pytest.approx((.8, .8))
          assert (x0 + w0 / 2, y0) == pytest.approx((x1 + w1 / 2, y1))

        card_w, card_h = WIDTH * s, CARD_HEIGHT * s
        notice_state = replace(state(metric=True, slc_wheel_confirmation_available=True), customization=doc,
                               speed_limit=replace(state().speed_limit, source='vision', pending_speed_limit_mps=70 / 3.6,
                                                   pending_adjusted_limit_mps=75 / 3.6))
        closed_b = speed_limit_bounds(Profile.LARGE, notice_state)
        assert closed_b is not None
        assert 120 <= closed_b[0] and closed_b[2] <= 120 + card_w + 1e-6
        assert 60 <= closed_b[1] and closed_b[3] <= 60 + card_h + 1e-6
        nw = SpeedLimitWidget(fonts, Profile.LARGE)
        nw.shapes = Mock()
        notice_calls = []
        with patch.object(fonts, 'draw', lambda *args, sink=notice_calls: sink.append(args)), \
             patch.object(rl, 'draw_line_ex'):
          nw.render_confirmation(notice_state)
        fg = [c for c in notice_calls if c[-1].a == 255]
        p_call = next(c for c in fg if c[0] == '70')
        p_l, p_r = fonts.horizontal_ink('70', p_call[1], p_call[2])
        o_call = next(c for c in fg if c[0] == '+5')
        o_l, _ = fonts.horizontal_ink('+5', o_call[1], o_call[2])
        # Speed stays dead-centered on column cx; +5 sits 5*s right of digit ink.
        assert (p_call[3] + (p_l + p_r) / 2) == pytest.approx((closed_b[0] + closed_b[2]) / 2, abs=.5)
        assert (o_call[3] + o_l) - (p_call[3] + p_r) == pytest.approx(5 * s, abs=.5)
        keys = [c.args[1] for c in nw.shapes.wheel_key.call_args_list]
        acc_c = next(c for c in fg if c[0] == 'ACCEPT')
        rej_c = next(c for c in fg if c[0] == 'REJECT')
        assert closed_b[0] + 6 * s < keys[0] < acc_c[3] < keys[1] < rej_c[3] < closed_b[2] - 6 * s

        open_state = replace(notice_state, slc_prompt_open=True)
        open_b = speed_limit_bounds(Profile.LARGE, open_state)
        assert open_b is not None
        assert 120 <= open_b[0] and open_b[2] <= 120 + card_w + 1e-6
        assert 60 <= open_b[1] and open_b[3] <= 60 + card_h + 1e-6
        controls = slc_controls(Profile.LARGE, open_state)
        assert len(controls) == 2
        assert controls[0].bounds[3] < controls[1].bounds[1]
        assert all(open_b[0] <= c.bounds[0] < c.bounds[2] <= open_b[2] and
                   open_b[1] <= c.bounds[1] < c.bounds[3] <= open_b[3] for c in controls)
  finally:
    if owns_context:
      rl.close_window()


def test_horizon_slc_black_background_opacity_and_sources():
  from unittest.mock import patch
  from openpilot.starpilot.ui.large_speed_geometry import CARD_HEIGHT, WIDTH
  from openpilot.starpilot.ui.onroad_large_widgets import UnifiedSpeedWidget
  from openpilot.starpilot.ui.onroad_state import SourceReading
  from openpilot.starpilot.ui.tests.test_unified_speed_native import fonts, state
  for scale_pct, opacity, sources_mode in product((75, 100), (0, 55), ('off', 'inline', 'card')):
    doc = default_document()
    doc['speedSources'] = sources_mode != 'off'
    doc['speedSourcesCard'] = sources_mode == 'card'
    doc['layouts']['large']['cruise_limits'].update(x=100, y=50, scale=scale_pct, opacity=opacity)
    current = replace(state(), customization=doc, speed_limit=replace(
      state().speed_limit, pending_speed_limit_mps=None,
      source_readings=(SourceReading('dashboard', True, 'valid', 20.), SourceReading('map', True, 'valid', 25.))))
    widget = UnifiedSpeedWidget(fonts(Profile.LARGE))
    widget.sign.shapes = Mock()
    with patch('openpilot.starpilot.ui.onroad_large_widgets.rl.draw_rectangle_rounded') as fill, \
         patch('openpilot.starpilot.ui.onroad_large_widgets.rl.draw_rectangle_rounded_lines_ex') as border, \
         patch('openpilot.starpilot.ui.onroad_large_widgets.rl.draw_rectangle'), \
         patch('openpilot.starpilot.ui.horizon.label'), \
         patch('openpilot.starpilot.ui.onroad_large_widgets.rl.draw_line_ex') as line, \
         patch('openpilot.starpilot.ui.onroad_large_widgets.draw_control_card') as card:
      widget.render(rl.Rectangle(30, 30, 1800, 1020), current)
    if opacity == 0:
      fill.assert_not_called()
      assert all(c.args[1] == .17 for c in border.call_args_list)
      assert card.called == (sources_mode == 'card')
    else:
      fill.assert_called_once()
      assert len(border.call_args_list) == 2
      bg_rec, _, _, bg_color = fill.call_args.args
      s = scale_pct / 100
      expected_h = (CARD_HEIGHT + (76 if sources_mode == 'inline' else 0)) * s
      assert (bg_rec.x, bg_rec.y, bg_rec.width, bg_rec.height) == pytest.approx((100, 50, WIDTH * s, expected_h))
      assert (bg_color.r, bg_color.g, bg_color.b, bg_color.a) == (0, 0, 0, round(255 * opacity / 100))
      assert line.call_count == (1 if sources_mode == 'inline' else 0)
      if sources_mode == 'card':
        card.assert_called_once()
        assert (card.call_args.kwargs['fill'].r, card.call_args.kwargs['fill'].a) == (0, round(255 * opacity / 100))
