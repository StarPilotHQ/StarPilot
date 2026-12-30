"""The software map's CPU composition: masked edge bands, shifted pictures, premultiplied tiles."""

import io
from types import SimpleNamespace as NS

import numpy as np
import pytest

from openpilot.starpilot.navigation.road_tiles import TileKey
from openpilot.starpilot.ui import onroad_map_cpu as cpu
from openpilot.starpilot.ui.onroad_google_map import decode_png


def shader(width, height, units_wide, units_high):
  """The GPU mask shader's shade (top * edge) and rim at each output pixel, in floats."""
  y, x = np.mgrid[:height, :width]
  ux, uy = (x + .5) * units_wide / width, (y + .5) * units_high / height
  radius, feather = min(units_wide, units_high) * .09, max(10., min(units_wide, units_high) * .07)
  q = np.stack((np.abs(ux - units_wide / 2) - (units_wide / 2 - radius), np.abs(uy - units_high / 2) - (units_high / 2 - radius)))
  outside = np.hypot(np.maximum(q[0], 0), np.maximum(q[1], 0)) + np.minimum(np.maximum(q[0], q[1]), 0) - radius
  smooth = lambda t: np.clip(t, 0, 1) ** 2 * (3 - 2 * np.clip(t, 0, 1))  # noqa: E731
  edge, top = smooth(-outside / feather), smooth(uy / units_high / .22) * .35 + .65
  return top * edge, (1 - smooth(np.abs(outside + feather) / 1.6)) * .14 * top


def test_middle_and_bands_tile_the_widget_and_only_bands_are_masked():
  mask = cpu.Mask(373, 310, 560, 465)
  covered = np.zeros((310, 373), int)
  for x, y, w, h in [mask.middle, *mask.bands]:
    covered[y:y + h, x:x + w] += 1
  assert (covered == 1).all()
  shade, rim = shader(373, 310, 560, 465)
  x, y, w, h = mask.middle
  assert w * h > 0.4 * 373 * 310
  assert (np.rint(shade[y:y + h, x:x + w] * 255) == 255).all() and (np.rint(rim[y:y + h, x:x + w] * 255) == 0).all()


def test_bands_match_the_shader_mask_and_fade_with_opacity():
  pytest.importorskip("cv2")
  mask = cpu.Mask(200, 150, 300, 225)
  rng = np.random.default_rng(1)
  picture = rng.integers(0, 256, (150, 200, 4), np.uint8)
  picture[..., :3] = np.minimum(picture[..., :3], picture[..., 3:])           # premultiplied
  shade, rim = shader(200, 150, 300, 225)
  for amount in (255, 90):
    for band in mask.bands:
      x, y, w, h = band
      expected = np.minimum(picture[y:y + h, x:x + w] * shade[y:y + h, x:x + w, None] + rim[y:y + h, x:x + w, None] * amount, 255)
      assert np.abs(mask.band(picture, band, amount).astype(int) - expected).max() <= 2
      faded = np.rint(picture * (amount / 255)).astype(np.uint8)       # an unfaded picture, faded as it is masked
      assert np.abs(mask.band(picture, band, amount, amount).astype(int) - mask.band(faded, band, amount)).max() <= 1


def test_straight_colors_for_raylibs_cpu_triangles():
  assert cpu.straight((50, 20, 0, 128)) == (100, 40, 0, 128)
  assert cpu.straight(NS(r=10, g=20, b=30, a=255)) == (10, 20, 30, 255)
  assert cpu.packed((1, 2, 3, 4)) == 0x04030201


def test_sprites_are_premultiplied_and_smooth():
  pytest.importorskip("cv2")
  pixels = cpu.sprite(21, [((100, 0, 0, 100), cpu.circle_points(10.5, 10.5, 8))])
  assert (pixels[..., 0] <= pixels[..., 3]).all() and pixels[10, 10].tolist() == [100, 0, 0, 100]
  assert 0 < pixels[10, 2, 3] < 100 or 0 < pixels[10, 3, 3] < 100                 # an antialiased edge


class FakeRl:
  def __init__(self):
    self.blits = []
    self.cpu = NS(blit=lambda *args: self.blits.append(args), target_raylib=lambda: None, target=lambda *args: None)
    self.Rectangle = lambda x, y, w, h: (x, y, w, h)
    self.Vector2 = lambda x, y: (x, y)
    self.WHITE = (255, 255, 255, 255)

  def rl_push_matrix(self):
    pass

  def rl_pop_matrix(self):
    pass


@pytest.fixture
def fake(monkeypatch):
  rl = FakeRl()
  monkeypatch.setattr(cpu, "rl", rl)
  monkeypatch.setattr(cpu, "load_identity", lambda: None)
  monkeypatch.setattr(cpu, "modelview_transform", lambda: (1.0, 1.0, 0.0, 0.0))
  return rl


def overlay_at(world, bearing=0.0, north_up=False):
  from openpilot.starpilot.ui.onroad_map import CAR_ANCHOR

  request = NS(side=512, center=(10.0, 20.0), m_per_px=1.0, supersample=1.0)
  return NS(_widget_size=(200, 150), _canvas_request=request, _world=world, _latitude=0.0, _m_per_px=1.0, _bearing=bearing,
            _rotation=0.0 if north_up else bearing, _anchor=0.5 if north_up else CAR_ANCHOR,
            status="waiting", _software_route=lambda: None)


def test_a_moving_car_shifts_the_picture_until_it_turns_or_leaves_the_margin(fake, monkeypatch):
  pytest.importorskip("cv2")
  from openpilot.starpilot.navigation.road_tiles import meters_per_tile
  pixel = 1.0 / meters_per_tile(0.0)                                          # world units per canvas pixel here
  placed = []
  original = cpu.CpuMap._place
  monkeypatch.setattr(cpu.CpuMap, "_place", lambda self, *args: (placed.append(args), original(self, *args)))
  composer = cpu.CpuMap((4, 6, 10, 132))
  composer.build(512, [])
  rect = NS(x=0, y=0, width=200, height=150)
  composer.draw(overlay_at((10.0, 20.0)), rect, 1.0, 0.0)
  assert len(placed) == 1
  composer.draw(overlay_at((10.0, 20.0 - 5 * pixel)), rect, 1.0, 0.1)         # 5 px ahead: the same picture, shifted
  assert len(placed) == 1
  composer.draw(overlay_at((10.0, 20.0 - 5 * pixel), bearing=1.0), rect, 1.0, 0.2)
  assert len(placed) == 2 and not placed[-1][-1], "a turn rotates the canvas again, quickly while it turns"
  composer.draw(overlay_at((10.0, 20.0 - 5 * pixel), bearing=1.0), rect, 1.0, 0.3)
  assert len(placed) == 2
  composer.draw(overlay_at((10.0, 20.0 - 5 * pixel), bearing=1.0), rect, 1.0, 0.2 + cpu.REFINE_AFTER_S)
  assert len(placed) == 3 and placed[-1][-1], "once settled, the turn is resampled smoothly"
  composer.draw(overlay_at((10.0, 20.0 - (5 + 2 * cpu.MARGIN) * pixel), bearing=1.0), rect, 1.0, 1.0)
  assert len(placed) == 4, "past the margin, the picture is rebuilt around the car"


def test_the_shifted_picture_lines_up_with_a_fresh_rotation(fake):
  pytest.importorskip("cv2")
  from openpilot.starpilot.navigation.road_tiles import meters_per_tile
  pixel = 1.0 / meters_per_tile(0.0)
  composer = cpu.CpuMap((0, 0, 0, 0))
  composer.build(512, [])
  assert composer.canvas is not None
  rng = np.random.default_rng(2)
  composer.canvas[:] = rng.integers(0, 256, (512, 512, 4), np.uint8)
  composer.canvas[..., 3] = 255
  composer.version += 1
  rect = NS(x=0, y=0, width=200, height=150)
  composer.draw(overlay_at((10.0, 20.0), bearing=30.0), rect, 1.0, 10.0)
  shifted_at = (10.0 + 7 * pixel, 20.0 - 4 * pixel)
  composer.draw(overlay_at(shifted_at, bearing=30.0), rect, 1.0, 11.0)
  assert composer._picture is not None and composer._mask is not None
  shifted = composer._picture, composer._bands
  middle = fake.blits[-1 - len(composer._mask[1].bands)]
  sx, sy, sw, sh = middle[5]
  view = shifted[0][int(sy):int(sy + sh), int(sx):int(sx + sw)].astype(int)
  fresh = cpu.CpuMap((0, 0, 0, 0))
  fresh.canvas, fresh.version = composer.canvas, 1
  fresh.draw(overlay_at(shifted_at, bearing=30.0), rect, 1.0, 10.0)
  fresh.draw(overlay_at(shifted_at, bearing=30.0), rect, 1.0, 11.0)          # settled: smooth
  assert fresh._picture is not None and fresh._mask is not None
  fx, fy, fw, fh = fake.blits[-1 - len(fresh._mask[1].bands)][5]
  reference = fresh._picture[int(fy):int(fy + fh), int(fx):int(fx + fw)].astype(int)
  # Whole-pixel shifts differ from a fresh rotation by under a pixel: compare away from edges, through a blur.
  import cv2
  a, b = (cv2.blur(image.astype(np.float32), (5, 5))[8:-8, 8:-8] for image in (view, reference))
  assert np.abs(a - b).mean() < 12


def test_switching_to_north_up_rebuilds_the_canvas_and_turns_the_puck(fake, monkeypatch):
  pytest.importorskip("cv2")
  composer = cpu.CpuMap((0, 0, 0, 0))
  composer.build(512, [])
  transforms = []
  place = composer._place

  def record(transform, size, steady):
    transforms.append(transform)
    place(transform, size, steady)

  monkeypatch.setattr(composer, "_place", record)
  rect = NS(x=0, y=0, width=200, height=150)
  composer.draw(overlay_at((10.0, 20.0), 90), rect, 1.0, 10.0)
  composer.draw(overlay_at((10.0, 20.0), 90, north_up=True), rect, 1.0, 10.1)
  assert len(transforms) == 2
  np.testing.assert_allclose(transforms[1] @ [256, 256, 1], [100, 75])
  np.testing.assert_array_equal(transforms[1][:, :2], np.eye(2))
  pointing_up = composer._puck_sprite(1.0, 0.0)
  pointing_right = composer._puck_sprite(1.0, 90.0)
  up, _ = np.nonzero((pointing_up[..., :3] == 255).all(axis=2))
  _, right = np.nonzero((pointing_right[..., :3] == 255).all(axis=2))
  center = (pointing_up.shape[0] - 1) / 2
  assert center - up.min() > up.max() - center
  assert right.max() - center > center - right.min()


def test_google_tiles_decode_premultiplied_for_the_software_map():
  from PIL import Image
  image = Image.new("P", (4, 4))
  image.putpalette([200, 100, 50] * 256)
  image.info["transparency"] = 0
  buffer = io.BytesIO()
  image.save(buffer, "PNG")
  decoded = decode_png(buffer.getvalue(), premultiplied=True)
  assert decoded is not None
  width, height, pixels = decoded
  rgba = np.frombuffer(pixels, np.uint8).reshape(height, width, 4)
  assert (width, height) == (4, 4) and rgba[..., 3].max() == 0 and rgba[..., :3].max() == 0


def test_opaque_tiles_are_scaled_straight_into_the_canvas_and_others_are_blended(monkeypatch):
  cv2 = pytest.importorskip("cv2")
  blended = []
  monkeypatch.setattr(cpu, "cpu_target", lambda pixels: __import__("contextlib").nullcontext())
  monkeypatch.setattr(cpu, "blit", lambda pixels, src, x, y: blended.append((src, x, y)))
  canvas = np.zeros((64, 64, 4), np.uint8)
  tile = np.random.default_rng(2).integers(0, 256, (16, 16, 4), np.uint8)
  tile[..., 3] = 255
  cpu.paste_tile(canvas, tile, 10.2, 20.4, 24.0)
  assert not blended
  assert (canvas[20:44, 10:34] == cv2.resize(tile, (24, 24), interpolation=cv2.INTER_LINEAR)).all()
  assert canvas[:20].max() == 0 and canvas[44:].max() == 0
  cpu.paste_tile(canvas, tile, 50, 0, 24.0)             # past the canvas's edge: clipped by the blit
  translucent = tile.copy()
  translucent[0, 0, 3] = 0
  cpu.paste_tile(canvas, translucent, 0, 0, 24.0)       # not opaque: blended over what is under it
  assert [(x, y) for _, x, y in blended] == [(50, 0), (0, 0)]


def test_a_new_canvas_is_drawn_in_steps_and_shown_only_once_whole(fake, monkeypatch):
  pytest.importorskip("cv2")
  pieces = []
  fake.cpu.TRIANGLE_STRIP = 5
  fake.cpu.triangles = lambda points, colors, mode: pieces.append(points.copy())
  monkeypatch.setattr(cpu, "STRIP_VERTICES", 6)
  monkeypatch.setattr(cpu, "FILL_ROWS", 16)
  strip = np.arange(2 * 23, dtype=np.float32).reshape(-1, 2)
  composer = cpu.CpuMap((4, 6, 10, 132))
  composer.build(32, [])
  old, version = composer.canvas, composer.version
  tile = np.full((8, 8, 4), 255, np.uint8)
  request = NS(center=(0.0, 0.0), side=64)
  composer.start(64, [((1, 2, 3, 255), strip)], (request, {TileKey(1, 0, 0): tile}, 8.0, 1))
  steps = 0
  while not composer.advance(0.0):
    steps += 1
    assert composer.canvas is old and composer.version == version and composer.building
  assert steps == 64 // 16 + 4 + 1 and not composer.building       # 4 bands of glass, 4 strip pieces, then the tile
  canvas = composer.canvas
  assert canvas is not None and canvas is not old and canvas.shape == (64, 64, 4) and composer.version == version + 1
  assert (canvas[32:41, 32:41] == 255).all() and canvas[0, 0].tolist() == [4, 6, 10, 132]
  assert len(composer.pasted) == 1
  triangles = [piece[i:i + 3].tolist() for piece in pieces for i in range(len(piece) - 2)]
  assert triangles == [strip[i:i + 3].tolist() for i in range(len(strip) - 2)], "each triangle once, in order"
  assert all(np.flatnonzero((strip == piece[0]).all(1))[0] % 2 == 0 for piece in pieces), "every piece keeps the winding"


def test_new_tiles_are_pasted_a_few_per_frame(fake):
  pytest.importorskip("cv2")
  composer = cpu.CpuMap((0, 0, 0, 0))
  composer.build(64, [])
  request = NS(center=(0.0, 0.0), side=64)
  textures = {TileKey(2, x, 0): np.full((4, 4, 4), 255, np.uint8) for x in range(3)}
  assert composer.paste(request, textures, 4.0, 2, 0.0) == (1, False) and len(composer.pasted) == 1
  assert composer.paste(request, textures, 4.0, 2) == (3, True) and len(composer.pasted) == 3
