from types import SimpleNamespace
from typing import cast

import numpy as np
import pytest

from openpilot.starpilot.system.starport import display_engine as de


class _Engine:
  def __init__(self):
    self.released, self.made = [], 0

  def handle(self, fd):
    return fd + 1000

  def framebuffer(self, *args):
    self.made += 1
    return self.made

  def release(self, framebuffer, handle):
    self.released.append((framebuffer, handle))


class _Frame:
  def __init__(self, fd):
    self.fd, self.width, self.height, self.stride, self.uv_offset = fd, 64, 32, 64, 2048


def test_video_buffers_reuse_and_never_drop_a_shown_buffer():
  now = [0.0]
  engine = _Engine()
  videos = de.VideoBuffers(cast(de.DisplayEngine, engine), clock=lambda: now[0])
  first = videos.framebuffer(_Frame(1))
  assert videos.framebuffer(_Frame(1)) == first and engine.made == 1
  now[0] = 10.0  # a stall: everything is idle
  videos.evict({first})
  assert engine.released == []
  second = videos.framebuffer(_Frame(2))
  videos.evict({second})
  assert engine.released == [(first, 1001)]


def test_unreadable_failed_marker_turns_the_engine_off(tmp_path, monkeypatch):
  marker = tmp_path / "failed"
  marker.write_text("compose failed")
  monkeypatch.setattr(de, "FAILED_PATH", marker)
  assert not de.recovery_due(1e9) and de.gave_up()  # unreadable: off until boot


def test_failures_back_off_then_stay_off_until_boot(tmp_path, monkeypatch):
  monkeypatch.setattr(de, "FAILED_PATH", tmp_path / "failed")
  assert de.recovery_due(0.0)
  now = 100.0
  for delay in (30, 60, 120, 240):
    retry_at = de.record_failure("compose failed", now)
    assert retry_at == now + delay
    assert not de.recovery_due(retry_at - 1) and de.recovery_due(retry_at)  # ty: ignore[unsupported-operator, invalid-argument-type]
    now = retry_at + 1  # failed again soon after its retry  # ty: ignore[unsupported-operator]
  assert de.record_failure("compose failed", now) is None
  assert not de.recovery_due(now + 1e6)


def test_a_stable_engine_starts_its_failure_count_over(tmp_path, monkeypatch):
  monkeypatch.setattr(de, "FAILED_PATH", tmp_path / "failed")
  retry_at = de.record_failure("compose failed", 0.0)
  assert de.record_failure("compose failed", retry_at + 1) == retry_at + 1 + 60  # ty: ignore[unsupported-operator]
  later = retry_at + 1 + 60 + de.STABLE_S  # ty: ignore[unsupported-operator]
  assert de.record_failure("compose failed", later) == later + 30


class _RecoveryEngine:
  last_error = 0

  def __init__(self):
    self.resets = 0

  def reset(self):
    self.resets += 1

  def close(self):
    pass

  def ready(self):
    return True


class _RecoveryCompositor:
  frame_bytes = 4 * 4 * 3 // 2

  def __init__(self):
    self.engine, self.layers, self.ok, self.composed = _RecoveryEngine(), [], False, 0
    self.closed = False
    self._written = None
    self.pixels = np.full(self.frame_bytes, 7, np.uint8)

  def begin(self):
    self.layers = []

  def compose(self, screen):
    self.composed += 1
    return self.ok

  def finish(self):
    return memoryview(self.pixels)

  def close(self):
    self.closed = True


class _RecoverySoftware:
  direct = True

  def __init__(self):
    self._frame = np.zeros((4, 4, 4), np.uint8)
    self._visible = self._frame
    self._screen = np.zeros((4, 4, 4), np.uint8)


def test_a_broken_engine_is_tried_again_with_backoff(tmp_path, monkeypatch):
  monkeypatch.setattr(de, "FAILED_PATH", tmp_path / "failed")
  now = [0.0]
  compositor = _RecoveryCompositor()
  readback = de.ComposedReadback(cast(de.Compositor, compositor), _RecoverySoftware(), None, clock=lambda: now[0])

  def frame():
    readback.clear()
    readback.start(None)
    pixels = bytes(readback.finish())
    readback.release()
    return pixels

  for _ in range(de.MAX_MISSES):
    frame()
  assert readback.broken and compositor.engine.resets == 1
  now[0] = 29.0
  frame()
  assert readback.broken and compositor.composed == de.MAX_MISSES  # not tried before its backoff
  now[0] = 30.0
  frame()  # tried again: the first miss breaks it at once, and the next wait is longer
  assert readback.broken and compositor.composed == de.MAX_MISSES + 1
  assert not de.recovery_due(30.0 + 59) and de.recovery_due(30.0 + 60)
  now[0] = 90.0
  compositor.ok = True
  assert frame() == bytes(compositor.pixels)
  assert not readback.broken and not readback._probation
  compositor.ok = False
  frame()  # past probation, a single miss is not a failure
  assert not readback.broken and readback.misses == 1


@pytest.mark.parametrize("step, error", (("compose", OSError(5, "commit")), ("compose", KeyError("csc_v1")), ("finish", OSError(5, "close"))))
def test_an_engine_error_falls_back_to_the_cpu(tmp_path, monkeypatch, step, error):
  monkeypatch.setattr(de, "FAILED_PATH", tmp_path / "failed")
  compositor = _RecoveryCompositor()
  compositor.ok = True

  def fail(*_args):
    raise error

  monkeypatch.setattr(compositor, step, fail)
  readback = de.ComposedReadback(cast(de.Compositor, compositor), _RecoverySoftware(), None, clock=lambda: 0.0)
  for _ in range(de.MAX_MISSES):
    assert len(_frame(readback)) == readback.size
  assert readback.broken and de._failure() is not None


def test_release_survives_an_engine_error(tmp_path, monkeypatch):
  monkeypatch.setattr(de, "FAILED_PATH", tmp_path / "failed")
  compositor, lines = _RecoveryCompositor(), []
  compositor.ok, compositor._written = True, object()

  def fail():
    raise OSError(5, "close")

  monkeypatch.setattr(compositor, "finish", fail)
  readback = de.ComposedReadback(cast(de.Compositor, compositor), _RecoverySoftware(), None, log=lines.append)
  readback.clear()
  readback.start(None)
  readback.release()
  assert not readback.pending and len(lines) == 1


def test_close_drops_the_video_buffers_when_the_engine_does_not_turn_off():
  from unittest.mock import Mock
  comp = _compositor()
  comp._videos = Mock()
  comp.engine.reset.side_effect = OSError(5, "commit")
  comp.close()
  comp._videos.close.assert_called_once_with()


@pytest.mark.parametrize("step", ("handle", "framebuffer"))
@pytest.mark.parametrize("picture", (lambda comp: comp.scratch("a", 8, 8), lambda comp: comp.shade_picture("a", 8, 8, lambda _: None)))
def test_a_picture_that_fails_gives_its_buffer_back(step, picture):
  comp = _compositor()
  getattr(comp.engine, step).side_effect = RuntimeError("import failed")
  with pytest.raises(RuntimeError):
    picture(comp)
  comp.engine.discard.assert_called_once()


def test_an_unmappable_buffer_is_freed(monkeypatch):
  calls = []
  monkeypatch.setattr(de.fcntl, "ioctl", lambda _fd, request, _data: calls.append(request))

  def fail(*_args):
    raise OSError(12, "mmap")

  monkeypatch.setattr(de.mmap, "mmap", fail)
  monkeypatch.setattr(de.os, "close", lambda _fd: None)
  with pytest.raises(OSError):
    de.IonBuffer(3, 4096)
  assert calls[-1] == de._ION_IOC_FREE


def test_rgba_to_nv12_matches_the_encoder_on_flat_colors():
  pytest.importorskip("cv2")
  rgba = np.zeros((4, 4, 4), np.uint8)
  rgba[:] = (40, 60, 90, 255)
  out = np.empty(4 * 4 * 3 // 2, np.uint8)
  de.rgba_to_nv12(rgba, out)
  r, g, b = 40, 60, 90
  y = ((66 * r + 129 * g + 25 * b + 128) >> 8) + 16
  u = ((-38 * r - 74 * g + 112 * b + 128) >> 8) + 128
  v = ((112 * r - 94 * g - 18 * b + 128) >> 8) + 128
  assert abs(int(out[0]) - y) <= 1 and abs(int(out[16]) - u) <= 1 and abs(int(out[17]) - v) <= 1


def test_checking_writeback_does_not_consume_the_fence():
  import os
  engine = object.__new__(de.DisplayEngine)
  reader, writer = os.pipe()
  try:
    engine._fence = reader
    assert not engine.ready()
    os.write(writer, b"x")
    assert engine.ready() and engine.ready()
    assert engine.wait() and engine._fence == -1
    assert engine.ready()
  finally:
    os.close(writer)
    if engine._fence >= 0:
      os.close(reader)


def _compositor(rgb=(4, 5, 6), scalers=(1, 2, 3), second_rects=None):
  from unittest.mock import Mock
  engine = Mock(width=64, height=32, rgb_planes=list(rgb), video_planes=list(scalers), scalers=list(scalers),
                second_rects=dict(second_rects or {}))
  engine.valid = lambda layers: de.DisplayEngine.valid(engine, layers)
  engine.buffer.return_value.array.side_effect = lambda shape: np.zeros(shape, dtype=np.uint8)
  engine.framebuffer.side_effect = iter(range(100, 150))
  engine.buffer.return_value.map = bytearray(64 * 32 * 4)
  comp = de.Compositor(engine, 2, 4, 60, 24)
  comp.min_pixels = 0
  return comp


def test_transparent_map_keeps_earlier_pixels_under_it_and_later_hud_on_top():
  comp = _compositor()
  bottom_up = np.arange(32, dtype=np.uint8).reshape(2, 4, 4)
  expected = bottom_up[::-1].copy()
  picture = np.full_like(bottom_up, 100)
  assert comp.overlay('nav_map', picture, de.Rect(5, 6, 4, 2), bottom_up, immutable=True)
  assert not bottom_up.any()
  assert np.array_equal(comp.scratch(('under', 'nav_map'), 4, 2)[1], expected)
  assert np.array_equal(comp.scratch('nav_map', 4, 2)[1], picture)
  assert comp.compose(np.zeros((24, 60, 4), np.uint8))
  under, panel, hud = comp.engine.write.call_args.args[1]
  assert under.target == panel.target == de.Rect(7, 10, 4, 2)
  assert [under.plane, panel.plane, hud.plane] == [5, 4, 6]


def test_plane_pressure_never_clears_software_pixels_or_steals_the_camera():
  comp = _compositor(rgb=(4, 5), scalers=(1,))
  pixels = np.ones((8, 8, 4), np.uint8)
  under = pixels.copy()
  target = de.Rect(0, 0, 8, 8)
  assert not comp.overlay('pip_left', pixels, target, under)
  assert not comp.layers and np.array_equal(under, pixels)
  assert comp.overlay('ground', pixels, target, under, opaque=True)
  assert not under.any()
  blob = de.csc_blob(np.eye(3), (0, 0, 0))
  assert comp.video(_Frame(3), de.VideoPlacement(target, target, False), blob)
  assert [layer.plane for layer in comp.layers] == [4, 1]


def test_album_scaling_resets_video_conversion_and_decimation():
  comp = _compositor()
  source = np.ones((40, 80, 4), np.uint8)
  target = de.Rect(0, 0, 32, 16)
  assert comp.overlay('album', source, target, np.zeros((16, 32, 4), np.uint8))
  art, = comp.layers
  assert art.plane == 1 and not any(layer.csc for layer in comp.layers)
  props = {k: v for _, _, k, v in de.DisplayEngine._layer(comp.engine, art, 0)}
  assert props['csc_v1'] == props['h_decimate'] == props['v_decimate'] == 0
  assert props['SRC_W'] == 80 << 16 and props['CRTC_W'] == 32
  video = de.Layer(1, 5, de.Rect(0, 0, 1344, 760), de.Rect(0, 0, 240, 136), csc=123)
  props = {k: v for _, _, k, v in de.DisplayEngine._layer(comp.engine, video, 0)}
  assert props['h_decimate'] == props['v_decimate'] == 1 and props['csc_v1'] == 123


def test_overlay_buffers_are_reused_and_retired_after_successful_writeback():
  comp = _compositor()
  target = de.Rect(0, 0, 8, 8)
  picture = np.full((8, 8, 4), 20, np.uint8)
  assert comp.overlay('clock', picture, target, np.zeros_like(picture), immutable=True)
  previous, old = comp.scratch('clock', 8, 8)
  comp.begin()
  assert comp.overlay('clock', picture + 5, target, np.zeros_like(picture), immutable=True)
  assert comp.layers[0].framebuffer == previous and np.array_equal(old, picture + 5)
  comp.begin()
  comp.scratch('clock', 16, 16)
  comp.engine.discard.assert_not_called()
  assert comp.compose(np.zeros((24, 60, 4), np.uint8))
  assert comp.finish() is not None
  comp.engine.discard.assert_called_once()


def test_rejected_overlay_disables_extras_without_losing_the_video_pipeline():
  comp = _compositor()
  picture = np.zeros((8, 8, 4), np.uint8)
  assert comp.overlay('clock', picture, de.Rect(0, 0, 8, 8), picture)
  comp.engine.write.return_value = False
  assert not comp.compose(np.zeros((24, 60, 4), np.uint8))
  comp.begin()
  assert not comp.overlay('clock', picture, de.Rect(0, 0, 8, 8), picture)
  assert comp.video(_Frame(1), de.VideoPlacement(de.Rect(0, 0, 8, 8), de.Rect(0, 0, 8, 8), False), de.csc_blob(np.eye(3), (0, 0, 0)))


def test_all_camera_planes_and_two_blind_spots_share_one_backdrop(monkeypatch):
  from unittest.mock import Mock
  comp = _compositor(rgb=(4, 5, 6, 7))
  comp.camera_pending = False
  road = de.Rect(0, 0, 60, 24)
  comp.layers = [de.Layer(i, 20 + i, road, road, csc=1) for i in (1, 2, 3)]
  screen = np.zeros((24, 60, 4), np.uint8)
  screen[8:16, 4:56] = [22, 11, 9, 120]
  earlier = screen.copy()
  readback = de.ComposedReadback(comp, Mock(_screen=screen), Mock())
  monkeypatch.setattr(readback, '_on_screen', lambda: True)
  comp.pip_targets = {'pip_left': de.Rect(4, 8, 8, 8), 'pip_right': de.Rect(48, 8, 8, 8)}
  picture = np.full((8, 8, 4), 100, np.uint8)
  assert not readback.shade(0, 0, 60, [1])
  assert not readback.overlay('nav_map', picture, (4, 8, 8, 8))
  assert np.array_equal(earlier, screen)
  assert readback.overlay('pip_left', picture, (4, 8, 8, 8))
  screen[8:16, 5] = [255, 0, 0, 255]
  assert readback.overlay('pip_right', picture, (48, 8, 8, 8))
  assert not comp.pip_targets
  assert comp.compose(screen)
  layers = comp.engine.write.call_args.args[1]
  assert len(layers) == len({layer.plane for layer in layers}) == 7
  assert layers[3].target == de.Rect(6, 12, 52, 8)
  assert np.array_equal(comp.scratch(('under', 'pip_left'), 52, 8)[1], earlier[::-1][8:16, 4:56])
  assert layers[4].target == de.Rect(6, 12, 8, 8)
  assert layers[5].target == de.Rect(50, 12, 8, 8)
  assert tuple(comp._ui_content[9, 5]) == (255, 0, 0, 255)
  assert layers[-1].framebuffer == comp._ui_fb
  comp.begin()
  assert not comp.promoted and not comp.pip_targets


def test_reservation_leaves_spare_planes_usable_and_resets_each_frame():
  comp = _compositor()
  comp.camera_pending = False
  comp.pip_targets['pip_right'] = de.Rect(0, 0, 8, 8)
  picture = np.full((8, 8, 4), 100, np.uint8)
  under = picture.copy()
  assert comp.overlay('nav_map', picture, de.Rect(0, 0, 8, 8), under)
  assert not comp.overlay('clock', picture, de.Rect(0, 0, 8, 8), picture.copy())
  comp.begin()
  assert not comp.pip_targets
  assert comp.overlay('clock', picture, de.Rect(0, 0, 8, 8), picture.copy())


def _picture_planes(comp):
  return [layer.plane for layer in comp.layers]


def test_second_rectangles_share_pipes_already_showing_a_picture_or_the_ui():
  comp = _compositor(second_rects={4: 14, 5: 15, 6: 16})
  comp.camera_pending = False
  picture = np.full((8, 8, 4), 100, np.uint8)
  target = de.Rect(0, 0, 8, 8)
  assert comp.overlay('weather', picture, target, np.ones((8, 8, 4), np.uint8))
  # The picture takes the UI pipe's second rectangle and what was under it the first free pipe.
  assert _picture_planes(comp) == [4, 16]
  assert comp.overlay('nav_map', picture, target, np.ones((8, 8, 4), np.uint8))
  assert _picture_planes(comp) == [4, 16, 5, 14]
  assert comp.compose(np.zeros((24, 60, 4), np.uint8))
  shown = [layer.plane for layer in comp.engine.write.call_args.args[1]]
  assert shown == [4, 16, 5, 14, 6] and comp.engine.valid(comp.engine.write.call_args.args[1])


def test_a_second_rectangle_never_shows_without_its_pipe():
  engine = object.__new__(de.DisplayEngine)
  engine.second_rects = {4: 14}
  rect = de.Rect(0, 0, 8, 8)

  def layer(plane):
    return de.Layer(plane, 1, rect, rect)
  assert engine.valid([layer(4), layer(14)])
  assert not engine.valid([layer(14), layer(5)])
  assert engine.valid([layer(p) for p in range(de.MAX_STAGES)])
  assert not engine.valid([layer(p) for p in range(de.MAX_STAGES + 1)])
  engine.wait = lambda: pytest.fail("an invalid set must not reach the engine")  # ty: ignore[invalid-assignment, invalid-argument-type]
  assert not engine.write(0, [layer(14)]) and engine.last_error == 22


def test_reset_turns_second_rectangles_off_before_their_pipes():
  engine = object.__new__(de.DisplayEngine)
  engine.second_rects, engine.video_planes, engine.rgb_planes = {4: 14}, [1], [4, 6]
  engine.crtc, engine.connector, engine._fence = 7, 8, -1
  engine._active, engine._shown = True, {4, 14}
  commits = []
  engine._commit = lambda items, flags: commits.append({obj for obj, *_ in items}) or 0
  engine.reset()
  # The second commit turns each pipe's planes off together, should the first have been refused.
  assert commits[0] == {14} and {1, 4, 6, 14} <= commits[1]


def test_layers_stop_at_the_blend_stage_limit():
  comp = _compositor(rgb=(4, 5, 6), second_rects={4: 14, 5: 15, 6: 16})
  comp.camera_pending = False
  rect = de.Rect(0, 0, 8, 8)
  comp.layers = [de.Layer(100 + i, 1, rect, rect, csc=1) for i in range(de.MAX_STAGES - 2)]
  picture = np.full((8, 8, 4), 100, np.uint8)
  assert not comp.overlay('nav_map', picture, rect, np.ones((8, 8, 4), np.uint8))  # it and what is under it: one too many
  assert comp.overlay('clock', picture, rect, np.zeros((8, 8, 4), np.uint8))
  assert comp.room() == 0 and comp.free_graphics() == ([], [])
  assert not comp.video(_Frame(1), de.VideoPlacement(rect, rect, False), de.csc_blob(np.eye(3), (0, 0, 0)))


def test_bigger_pictures_keep_their_planes_from_smaller_ones_drawn_first():
  comp = _compositor(rgb=(4, 5), scalers=())
  picture = np.full((8, 8, 4), 100, np.uint8)
  empty = np.zeros((8, 8, 4), np.uint8)
  small, big = de.Rect(0, 0, 4, 4), de.Rect(0, 0, 8, 8)
  assert comp.overlay('weather', picture[:4, :4], small, empty[:4, :4])
  assert not comp.overlay('nav_map', picture, big, empty)
  comp.begin()
  assert not comp.overlay('weather', picture[:4, :4], small, empty[:4, :4])
  assert comp.overlay('nav_map', picture, big, empty)
  comp.begin()
  # The map is gone: the next frame the weather card has the plane again.
  assert not comp.overlay('weather', picture[:4, :4], small, empty[:4, :4])
  comp.begin()
  assert comp.overlay('weather', picture[:4, :4], small, empty[:4, :4])


def test_small_pictures_stay_on_the_cpu_unless_they_are_blind_spot_bubbles():
  comp = _compositor()
  comp.camera_pending = False
  comp.min_pixels = 64
  picture = np.full((4, 4, 4), 100, np.uint8)
  assert not comp.overlay('clock', picture, de.Rect(0, 0, 4, 4), np.zeros_like(picture))
  assert not comp._asked and not comp.layers
  comp.pip_targets['pip_left'] = de.Rect(0, 0, 4, 4)
  assert comp.overlay('pip_left', picture, de.Rect(0, 0, 4, 4), np.zeros_like(picture))
  big = np.full((8, 8, 4), 100, np.uint8)
  assert comp.overlay('nav_map', big, de.Rect(0, 0, 8, 8), np.zeros_like(big))


def test_reservations_count_blend_stages_not_only_planes():
  comp = _compositor(rgb=(4, 5, 6), scalers=(1,))
  comp.camera_pending = False
  rect = de.Rect(0, 0, 8, 8)
  comp.layers = [de.Layer(100 + i, 1, rect, rect, csc=1) for i in range(de.MAX_STAGES - 3)]
  rgb, scalers = comp.free_graphics()
  assert (rgb, scalers) == ([4, 5], [1]) and comp.capacity(rgb, scalers) == 2
  comp.pip_targets['pip_left'] = rect
  picture = np.full((8, 8, 4), 100, np.uint8)
  # Three free planes but two stages: the bubble and what is under it need both.
  assert not comp.overlay('clock', picture, rect, np.zeros_like(picture))
  assert comp.overlay('pip_left', picture, rect, np.ones_like(picture))
  assert comp.room() == 0


def test_a_picture_no_scaling_plane_can_take_holds_nothing_back():
  comp = _compositor(rgb=(4, 5), scalers=(1,))
  comp.camera_pending = False
  big, small = de.Rect(0, 0, 8, 8), de.Rect(0, 0, 4, 4)
  comp.layers = [de.Layer(1, 1, big, big, csc=1)]  # the camera holds the only scaling plane
  art = np.full((16, 16, 4), 100, np.uint8)
  clock = np.full((4, 4, 4), 100, np.uint8)
  for _ in range(2):
    assert not comp.overlay('album', art, big, np.zeros((8, 8, 4), np.uint8))
    assert comp.overlay('clock', clock, small, np.zeros_like(clock))
    assert not comp._asked.get('album')
    comp.begin()
    comp.camera_pending = False
    comp.layers = [de.Layer(1, 1, big, big, csc=1)]


def test_a_bigger_scaled_picture_only_holds_a_scaling_plane():
  comp = _compositor(rgb=(4, 5), scalers=(1,))
  comp.camera_pending = False
  big, small = de.Rect(0, 0, 8, 8), de.Rect(0, 0, 4, 4)
  art = np.full((16, 16, 4), 100, np.uint8)
  clock = np.full((4, 4, 4), 100, np.uint8)
  assert comp.overlay('album', art, big, np.zeros((8, 8, 4), np.uint8))
  comp.begin()
  comp.camera_pending = False
  # The clock comes first now and needs no scaling plane: the album's is not its to take, nor to keep from it.
  assert comp.overlay('clock', clock, small, np.zeros_like(clock))
  assert comp.overlay('album', art, big, np.zeros((8, 8, 4), np.uint8))
  assert _picture_planes(comp) == [4, 1]


def test_a_smaller_picture_keeping_what_is_under_it_leaves_the_bigger_ones_scaling_plane():
  comp = _compositor(rgb=(4, 5), scalers=(1,))
  comp.camera_pending = False
  big, small = de.Rect(0, 0, 8, 8), de.Rect(0, 0, 4, 4)
  art = np.full((16, 16, 4), 100, np.uint8)
  widget = np.full((4, 4, 4), 100, np.uint8)
  assert comp.overlay('album', art, big, np.zeros((8, 8, 4), np.uint8))
  for _ in range(2):
    comp.begin()
    comp.camera_pending = False
    # One RGB plane and the scaling plane are free: the widget's backdrop would take the scaling plane.
    assert not comp.overlay('widget', widget, small, np.ones_like(widget))
    assert comp.overlay('album', art, big, np.zeros((8, 8, 4), np.uint8))
    assert _picture_planes(comp) == [1]


def test_a_smaller_picture_leaves_the_last_blend_stage_to_a_bigger_scaled_one():
  comp = _compositor(rgb=(4, 5, 6), scalers=(1, 2))
  rect = de.Rect(0, 0, 8, 8)
  art = np.full((16, 16, 4), 100, np.uint8)
  widget = np.full((4, 4, 4), 100, np.uint8)
  fill = [de.Layer(100 + i, 1, rect, rect, csc=1) for i in range(de.MAX_STAGES - 2)]

  def frame():
    comp.begin()
    comp.camera_pending = False
    comp.layers = list(fill)
  frame()
  assert comp.room() == 1 and comp.overlay('album', art, rect, np.zeros((8, 8, 4), np.uint8))
  for _ in range(2):
    frame()
    assert not comp.overlay('widget', widget, de.Rect(0, 0, 4, 4), np.zeros_like(widget))
    assert comp.overlay('album', art, rect, np.zeros((8, 8, 4), np.uint8))


def test_the_ui_plane_shows_raylibs_rows_upside_down_inside_uneven_margins():
  from unittest.mock import Mock
  engine = Mock(width=10, height=8, rgb_planes=[4], second_rects={})
  ui = np.zeros((8, 10, 4), np.uint8)
  engine.buffer.return_value.array.return_value = ui
  engine.framebuffer.side_effect = iter(range(100, 110))
  comp = de.Compositor(engine, 1, 1, 6, 4)  # 1 above the content, 3 below
  screen = np.zeros((4, 6, 4), np.uint8)
  screen[:, :, 0] = np.arange(4)[:, None]  # Raylib's rows, the bottom one first
  assert comp.compose(screen)
  ui_layer = engine.write.call_args.args[1][-1]
  assert ui_layer.rotation == de._ROTATE_0 | de._REFLECT_Y
  shown = ui[::-1]  # what the plane shows
  assert list(shown[1:5, 1, 0]) == [3, 2, 1, 0] and (shown[0] == de.MARGIN_COLOR).all() and (shown[5:] == de.MARGIN_COLOR).all()
  assert (shown[1:5, 0] == de.MARGIN_COLOR).all() and (shown[1:5, 7:] == de.MARGIN_COLOR).all()


def test_writeback_acquires_display_state_without_requesting_a_display_fence():
  from unittest.mock import Mock
  engine = object.__new__(de.DisplayEngine)
  engine._lib = Mock()
  engine._lib.drmModeAtomicCommit.return_value = 0
  engine._master = 10
  engine._display_locks = [(109, de._OBJ_CRTC, "OUT_FENCE_PTR", 0)]
  engine._prop = lambda obj, kind, name: name  # ty: ignore[invalid-assignment]
  properties = []
  engine._add_property = lambda request, obj, prop, value: properties.append((obj, prop, value)) or len(properties)  # ty: ignore[invalid-assignment]
  assert engine._commit([(161, de._OBJ_CRTC, "OUT_FENCE_PTR", 123)], de._NONBLOCK) == 0
  assert properties == [(109, "OUT_FENCE_PTR", 0), (161, "OUT_FENCE_PTR", 123)]
  engine._add_property = lambda *args: -1  # ty: ignore[invalid-assignment]
  with pytest.raises(OSError):
    engine._commit([], de._NONBLOCK)
  engine._lib.drmModeAtomicCommit.assert_called_once()
  assert engine._lib.drmModeAtomicFree.call_count == 2


def test_video_retirement_waits_for_successful_writeback_and_shutdown_detaches_before_release():
  from unittest.mock import Mock
  comp = _compositor()
  comp._videos = Mock()
  target = de.Rect(0, 0, 8, 8)
  comp.layers = [de.Layer(1, 21, target, target, csc=1)]
  screen = np.zeros((24, 60, 4), np.uint8)
  comp.engine.wait.side_effect = [False, True]
  assert comp.compose(screen)
  assert comp.finish() is None
  comp._videos.evict.assert_not_called()
  assert comp.compose(screen)
  comp.begin()
  assert comp.finish() is not None
  comp._videos.evict.assert_called_once_with({21})
  order = []
  comp.engine.reset.side_effect = lambda: order.append("reset")
  comp._videos.close.side_effect = lambda: order.append("close")
  comp.close()
  assert order == ["reset", "close"]


def test_writeback_lock_retries_handoff_but_leaves_a_persistent_owner_alone(tmp_path, monkeypatch):
  import fcntl
  path = tmp_path / "display.lock"
  with path.open("w") as owner, path.open("r+") as other:
    de._lock_writeback(owner.fileno())
    now = [0.0]
    monkeypatch.setattr(de.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(de.time, "sleep", lambda delay: now.__setitem__(0, now[0] + delay))
    with pytest.raises(BlockingIOError, match="previous renderer"):
      de._lock_writeback(other.fileno())
    assert 0.5 <= now[0] < 0.55
    monkeypatch.setattr(de.time, "sleep", lambda delay: fcntl.flock(owner, fcntl.LOCK_UN))
    de._lock_writeback(other.fileno())
    with pytest.raises(BlockingIOError):
      fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _frame(readback):
  readback.clear()
  readback.start(None)
  pixels = bytes(readback.finish())
  readback.release()
  return pixels


def _engine_platform(tmp_path, monkeypatch, outcomes):
  """Writeback status in a file, and a DisplayEngine that fails with each exception in outcomes, then opens."""
  monkeypatch.setattr(de, "FAILED_PATH", tmp_path / "failed")
  monkeypatch.setattr(de, "available", lambda: True)
  status = tmp_path / "status"
  status.write_text("connected")
  monkeypatch.setattr(de, "WRITEBACK_STATUS", status)
  compositor = _RecoveryCompositor()
  compositor.ok = True
  opened = []

  def engine(width, height):
    opened.append((width, height))
    if outcomes:
      raise outcomes.pop(0)
    return compositor.engine

  monkeypatch.setattr(de, "DisplayEngine", engine)
  monkeypatch.setattr(de, "Compositor", lambda engine, *args: compositor)
  return status, compositor, opened


def _settle(readback):
  if readback._opening is not None:
    readback._opening[0].join(timeout=5)


def test_an_engine_that_fails_to_open_at_startup_is_opened_in_the_background(tmp_path, monkeypatch):
  status, compositor, opened = _engine_platform(tmp_path, monkeypatch, [FileNotFoundError("no DRM master socket yet")])
  status.write_text("disconnected")  # not ready at startup: still a readback, on the CPU
  now = [0.0]
  readback = de.compose_readback(_RecoverySoftware(), 0, 0, None, log=lambda message: None, clock=lambda: now[0])
  assert readback is not None and readback.broken and readback.compositor is None and opened == []
  assert len(_frame(readback)) == readback.size  # NV12 from the CPU meanwhile
  status.write_text("connected")
  now[0] = 29.0
  _frame(readback)
  assert readback._opening is None
  now[0] = 30.0
  _frame(readback)  # starts an open on its own thread; this frame is still drawn on the CPU
  assert readback.broken and readback._opening is not None
  _settle(readback)
  _frame(readback)  # the socket was missing: the next wait is longer
  assert len(opened) == 1 and readback.broken and readback._retry_at == 30.0 + 60
  now[0] = 90.0
  _frame(readback)
  _settle(readback)
  assert _frame(readback) == bytes(compositor.pixels)
  assert readback.compositor is compositor and not readback.broken
  assert not de.FAILED_PATH.exists()  # opens that fail are this renderer's backoff, not a broken engine
  readback.close()
  assert compositor.closed and readback.compositor is None


def test_opens_that_keep_failing_stop_for_the_session_only(tmp_path, monkeypatch):
  _, _, opened = _engine_platform(tmp_path, monkeypatch, [BlockingIOError("previous renderer")] * 10)
  now = [0.0]
  readback = de.compose_readback(_RecoverySoftware(), 0, 0, None, log=lambda message: None, clock=lambda: now[0])
  assert readback is not None
  while readback._retry_at is not None:
    now[0] = readback._retry_at
    _frame(readback)
    _settle(readback)
    _frame(readback)
  assert len(opened) == de.MAX_RECOVERIES + 1 and readback.broken
  assert not de.gave_up()  # the next renderer tries again


def test_a_new_renderer_waits_out_a_compose_failure_and_stops_after_giving_up(tmp_path, monkeypatch):
  _, _, opened = _engine_platform(tmp_path, monkeypatch, [])
  de.record_failure("compose failed", 0.0)
  readback = de.compose_readback(_RecoverySoftware(), 0, 0, None, log=lambda message: None, clock=lambda: 10.0)
  assert readback is not None and readback.broken and opened == []
  now = 30.0
  for _ in range(de.MAX_RECOVERIES):
    now = de.record_failure("compose failed", now + 1) or now
  assert de.gave_up()
  assert de.compose_readback(_RecoverySoftware(), 0, 0, None, clock=lambda: 1e9) is None


class _DisplayLibrary:
  """drmMode's answers for a panel on CRTC 1 and a free writeback pipeline on CRTC 2. planes is (id, CRTC, formats)."""

  def __init__(self, planes):
    self.planes = {plane: (crtc, formats) for plane, crtc, formats in planes}

  @staticmethod
  def _at(**fields):
    return SimpleNamespace(contents=SimpleNamespace(**fields))

  def drmModeGetResources(self, _fd):
    return self._at(crtcs=[1, 2], count_crtcs=2, connectors=[10, 11], count_connectors=2)

  def drmModeGetConnector(self, _fd, connector):
    return self._at(id=connector, type=16 if connector == 10 else de._CONNECTOR_VIRTUAL, encoder_id=20 if connector == 10 else 0)

  def drmModeGetEncoder(self, _fd, _encoder):
    return self._at(crtc_id=1)

  def drmModeGetPlaneResources(self, _fd):
    return self._at(planes=list(self.planes), count_planes=len(self.planes))

  def drmModeGetPlane(self, _fd, plane):
    crtc, formats = self.planes[plane]
    return self._at(id=plane, crtc_id=crtc, fb_id=int(crtc == 1), possible_crtcs=3, formats=formats, count_formats=len(formats))

  def drmModeCreatePropertyBlob(self, *_args):
    return 0


@pytest.mark.parametrize("layers, on_screen, expected", [
  ((), 1, [32, 33]),                # nothing asked for, so every free plane is the car view's
  (("smaller",), 1, [32, 33]),
  (("camera",), 1, [32]),           # the UI's own plane is a video plane too; the camera's isn't up yet
  (("camera",), 2, [32, 33]),       # the camera has its plane, so nothing is held back
])
def test_the_comma_screens_camera_keeps_a_plane(monkeypatch, layers, on_screen, expected):
  video, rgb = (de.NV12, de.AB24), (de.AB24,)
  taken = [(30 - i, 1, video) for i in range(on_screen)]
  engine = de.DisplayEngine.__new__(de.DisplayEngine)
  engine.__dict__.update(_lib=_DisplayLibrary([*taken, (32, 0, video), (33, 0, video), (40, 0, rgb)]), _fd=3,
                         video_planes=[], rgb_planes=[], scalers=[])
  monkeypatch.setattr(engine, "_mode_for", lambda _connector: de._Mode())
  monkeypatch.setattr(engine, "_primary_plane", lambda _plane: None)
  monkeypatch.setattr(de, "asked_screen_layers", lambda _device: frozenset(layers))
  engine._discover()
  assert engine.video_planes == expected and engine.scalers == expected and engine.rgb_planes == [40]
