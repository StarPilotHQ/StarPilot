from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from openpilot.starpilot.system.starport import retained_ui


@pytest.fixture
def scene(monkeypatch):
  monkeypatch.setattr(retained_ui, "modelview_transform", lambda: (1., 1., 0., 0.))
  monkeypatch.setattr(retained_ui, "load_identity", lambda: None)
  screen = np.zeros((36, 40, 4), dtype=np.uint8)
  rl = Mock()
  rl.Rectangle.side_effect = lambda *args: args

  def blit(pixels, _w, _h, _stride, _flip, _src, dst, *_):
    x, y, w, h = dst
    under = screen[::-1][y:y + h, x:x + w]
    under[pixels[..., 3] == 255] = pixels[pixels[..., 3] == 255]

  rl.cpu.blit.side_effect = blit
  placed = {"x": 10, "y": 11, "width": 12, "height": 13, "enabled": True}
  doc = {"widgets": {"nav_map": placed}}
  layout = SimpleNamespace(customization=doc, map=Mock(), onroad=Mock())
  readback = SimpleNamespace(rl=rl, _screen=screen, broken=False)
  state = SimpleNamespace(alert=SimpleNamespace(size='none'), reverse_driver_camera=False, appearance=SimpleNamespace(camera_view=1))
  layers = retained_ui.RetainedUI(readback, layout)
  layers.begin(True, 100.)
  return layers, state, screen


def test_new_camera_pixels_survive_a_retained_overlay(scene):
  layers, state, screen = scene
  def draw():
    screen[::-1][11, 10] = (1, 2, 3, 255)
  panel = Mock(side_effect=draw)
  layers.draw('nav_map', state, panel)
  screen[:] = 17
  layers.begin(True, 100.05)
  layers.draw('nav_map', state, panel)
  assert panel.call_count == 1
  assert tuple(screen[::-1][11, 10]) == (1, 2, 3, 255)
  assert np.all(screen[::-1][12, 10] == 17)
  assert layers.stats() == {'nav_map': 1}
  layers.begin(True, 100.1)
  layers.draw('nav_map', state, panel)
  assert panel.call_count == 2


@pytest.mark.parametrize('change', ['alert', 'camera', 'layout', 'offroad', 'engine', 'pending', 'move'])
def test_invalidations_never_hide_live_content(scene, change):
  layers, state, _ = scene
  panel = Mock()
  layers.draw('nav_map', state, panel)
  if change == 'alert':
    state.alert.size = 'full'
  elif change == 'camera':
    state.appearance.camera_view = 2
  elif change == 'layout':
    layers.layout.customization = layers.document.copy()
  elif change == 'engine':
    layers.readback.broken = True
  elif change == 'move':
    layers.document['widgets']['nav_map']['x'] += 1
  layers.begin(change != 'offroad', 100.01)
  layers.draw('nav_map', state, panel, pending=change == 'pending')
  assert panel.call_count == 2
  assert not layers.stats()


def test_camera_and_alerts_run_every_frame_even_under_pressure(scene):
  layers, state, _ = scene
  layers.finish(.061)
  direct, inset = Mock(), Mock()
  for i in range(2):
    layers.begin(True, 100 + i * .05)
    layers.draw('road_camera', state, direct)
    layers.draw('current_speed', state, direct)
    layers.draw('driver_monitor', state, direct)
    layers.draw('nav_map', state, inset)
  assert layers.layout.map.canvas_budget_s == .003
  assert direct.call_count == 6 and inset.call_count == 1
  layers.finish(.025)
  layers.begin(True, 100.1)
  assert layers.layout.map.canvas_budget_s == .008


def test_camera_and_live_hud_refresh_independently_of_map_work(scene):
  layers, state, _ = scene
  layers.readback.overlay = Mock(return_value=True)
  draw_map, camera, speed = Mock(), Mock(), Mock()
  layers.layout.camera_stream = 0
  for i in range(3):
    layers.begin(True, 100 + i * .05)
    assert layers.map_retained() == layers.camera_pass == (i == 1)
    layers.draw('road_camera', state, camera)
    layers.draw('nav_map', state, draw_map)
    layers.draw('current_speed', state, speed)
  assert camera.call_count == speed.call_count == 3
  assert draw_map.call_count == 2
  calls = layers.readback.overlay.call_args_list
  assert calls[0].args[1] is calls[1].args[1] and calls[1].args[1] is not calls[2].args[1]
  layers.rl.cpu.blit.assert_not_called()


def test_cached_music_controls_keep_art_under_the_text_when_a_plane_runs_out(scene):
  layers, _, screen = scene
  layers.readback.overlay = Mock(side_effect=[True, True, False, True])
  rect = SimpleNamespace(x=3, y=4, width=32, height=16)
  art = ('url', (64, 64, bytes([255, 255, 255, 255]) * 64 * 64))

  def card():
    assert layers.cover(rect, 8, .5, art, (80, 78, 92))
    screen[::-1][12, 15] = (255, 255, 255, 255)

  draw = Mock(side_effect=card)
  layers._layer('now_playing', (3, 4, 32, 16), 100., .095, draw)
  layers.rl.cpu.blit.side_effect = None
  layers._layer('now_playing', (3, 4, 32, 16), 100.05, .095, draw)
  draw.assert_called_once()
  assert [c.args[0] for c in layers.readback.overlay.call_args_list] == ['album', 'now_playing'] * 2
  assert layers.rl.cpu.blit.call_args.args[6] == (3, 4, 32, 16)


def test_cover_is_rounded_tinted_and_premultiplied_before_hardware_scaling(scene):
  layers, _, _ = scene
  rect = SimpleNamespace(x=3, y=4, width=32, height=16)
  art = ('url', (64, 64, bytes([255, 255, 255, 255]) * 64 * 64))
  layers.readback.overlay = Mock(return_value=True)
  for _ in range(2):
    assert layers.cover(rect, 8, .5, art, (80, 78, 92))
  first, second = layers.readback.overlay.call_args_list
  key, picture, target = first.args
  assert key == 'album' and target == (3, 4, 32, 16)
  assert picture is second.args[1] and picture.shape == (32, 64, 4)
  assert tuple(picture[0, 0]) == (0, 0, 0, 0)
  assert tuple(picture[16, 32]) == (40, 39, 46, 128)
  assert not layers.cover(rect, 8, .5, ('url', None), (80, 78, 92))


def test_clipped_bubble_falls_back_without_losing_the_mask(scene, monkeypatch):
  from openpilot.starpilot.system.starport import display_engine
  layers, _, _ = scene
  rect = SimpleNamespace(x=3, y=4, width=10, height=10)
  layers.readback.overlay = Mock(return_value=True)
  monkeypatch.setattr(display_engine, 'SCISSOR', [display_engine.Rect(5, 5, 24, 24)])
  picture = np.zeros((10, 10, 4), np.uint8)
  assert not layers.picture('pip_left', picture, rect)
  layers.readback.overlay.assert_not_called()
  rect.x = rect.y = 8
  assert layers.picture('pip_right', picture, rect)
  layers.readback.overlay.assert_called_once_with('pip_right', picture, (8, 8, 10, 10))


def test_widget_clip_is_restored_before_software_blit_and_next_camera(scene, monkeypatch):
  from openpilot.starpilot.system.starport import display_engine as de
  layers, state, _ = scene
  parent = de.Rect(0, 0, 40, 36)
  monkeypatch.setattr(de, 'SCISSOR', [parent])
  layers.rl._orig_begin_scissor_mode.side_effect = lambda *args: de.SCISSOR.__setitem__(0, de.Rect(*args))
  clips = []
  layers.rl.cpu.blit.side_effect = lambda *args: clips.append(de.SCISSOR[0])
  layers.readback.compositor = SimpleNamespace(pip_targets={})
  left = SimpleNamespace(x=1, y=1, width=12, height=12)
  for now in (100., 100.01):
    layers.begin(True, now)
    layers.draw('nav_map', state, lambda: de.SCISSOR.__setitem__(0, de.Rect(20, 0, 20, 36)))
    layers.plan_pips({'left': left}, {'left'})
    assert layers.readback.compositor.pip_targets.pop('pip_left') == de.Rect(1, 1, 12, 12)
  assert clips == [parent, parent]
  layers.rl._orig_begin_scissor_mode.assert_called_once_with(0, 0, 40, 36)


def test_busy_map_preparation_and_blit_agree(scene):
  layers, state, _ = scene
  layers.layout.camera_stream = 0
  layers.finish(.066)
  route = Mock()
  for i, expected in enumerate([False, True, False, True, False, True]):
    layers.begin(True, 100. + i * .05)
    calls = route.call_count
    assert layers.map_retained() == expected
    layers.draw('nav_map', state, route)
    assert (route.call_count == calls) == expected
  assert route.call_count == 3
  layers.begin(True, 100.4)
  assert not layers.map_retained()


def test_content_keyed_widget_outlives_its_interval_until_what_it_shows_changes(scene):
  layers, _, _ = scene
  draw = Mock()
  for now, content in ((100., 'a'), (100.2, 'a'), (100.4, 'a'), (100.5, 'b'), (102.6, 'b')):
    layers.begin(True, now)
    layers._layer('nav_card', (3, 4, 10, 10), now, .095, draw, content)
  assert draw.call_count == 3  # first frame, the change, and the CONTENT_MAX_AGE refresh
