"""Map overlay geometry (CPU) and rendering (STARPILOT_AUTO_GL_TEST=1 for a real GL context)."""

from dataclasses import replace
import json
import math
import os
import time
from collections import defaultdict
import threading
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np
import pytest

from openpilot.common.test import require_value
from openpilot.starpilot.navigation.offline_roads import TileStore
from openpilot.starpilot.navigation.road_tiles import (
  DATA_ZOOM, EXTENT, MAJOR, MINOR, MOTORWAY, STREET, TileKey, decode_road_tile, encode_road_tile, lat_lon, world_xy,
)
from openpilot.starpilot.ui.render_target import load_render_target
from openpilot.starpilot.ui.onroad_map import (
  CAR_ANCHOR, HEADING_DEADBAND_DEG, MAX_TURN_DEG_S, ZOOM_FAST_M_PER_PX, ZOOM_SLOW_M_PER_PX, CanvasRequest, MapFix, MapInput, MapOverlay, TileReader,
  build_canvas, line_strip, route_guidance, snap_to_route, split_route, zoom_for_speed, zoom_target,
)
from openpilot.starpilot.system.starport.tests import test_gpu_nv12

gl = test_gpu_nv12.gpu  # the shared GL context fixture, under this module's name

CENTER = (36.1147, -115.1728)


def test_line_strip_joins_lines_with_degenerate_triangles():
  points = np.array([[0, 0], [10, 0], [10, 10], [50, 50], [60, 50]], np.float32)
  offsets = np.array([0, 3, 5], np.int32)
  strip = line_strip(points, offsets, 2.0, (-100, -100, 100, 100))
  assert len(strip) == 2 * 5 + 2, "two vertices per point plus one repeat on each side of the join"
  assert np.allclose(strip[0], [0, -2]) and np.allclose(strip[1], [0, 2]), "right then left of travel (y down)"
  assert np.allclose(strip[5], strip[6]) and np.allclose(strip[7], strip[8]), "the bridge is zero-area"
  # Mitered corner: the outer offset sits on both edges' offset lines.
  assert np.allclose(strip[2], [12, -2]) and np.allclose(strip[3], [8, 2])


def test_line_strip_culls_offscreen_lines_and_caps_spikes():
  points = np.array([[500, 500], [510, 500], [0, 0], [10, 0], [0, 0]], np.float32)
  strip = line_strip(points, np.array([0, 2, 5], np.int32), 1.0, (-5, -5, 50, 50))
  assert len(strip) == 6 and strip[:, 0].max() < 20
  assert np.abs(strip).max() < 1.0 + 10 + 2.5, "a hairpin's miter is capped"
  assert line_strip(points[:2], np.array([0, 2], np.int32), 1.0, (-5, -5, 50, 50)).shape == (0, 2)


def test_split_route_at_the_car():
  route = np.array([[0, 0], [0, 10], [10, 10]], float)
  done, ahead = split_route(route, (0.5, 4.0))
  assert require_value(done).tolist() == [[0, 0], [0, 4]] and require_value(ahead).tolist() == [[0, 4], [0, 10], [10, 10]]
  assert split_route(None, (0, 0)) == (None, None)


def test_guidance_tracks_car_without_rebuilding_road_canvas():
  center = world_xy(*CENTER)
  route = np.array([(center[0], center[1] + .1), center, (center[0], center[1] - .1)])
  done, ahead = split_route(route, center)
  request = CanvasRequest(center, 1.0, 1536, ahead, done, ())
  canvas = build_canvas(request, {}, CENTER[0])
  assert canvas.layers == [], "driven route must not leave a bar baked into the road canvas"
  guidance = route_guidance(ahead, request, CENTER[0])
  position = (center[0], center[1] - .02)
  _, ahead = split_route(route, position)
  moved = route_guidance(ahead, request, CENTER[0])
  assert len(moved) == 2
  for (_, old), (_, new) in zip(guidance, moved, strict=True):
    assert new[:, 1].max() < old[:, 1].max(), "guidance ends at the live car, even with the same canvas"
  assert route_guidance(None, request, CENTER[0]) == []


def test_reroute_with_same_endpoints_updates_geometry(tmp_path):
  overlay = MapOverlay(tmp_path)
  try:
    route = ((36., -115.), (36.1, -115.1), (36.2, -115.2))
    overlay._route(route)
    assert overlay._route_world is not None
    previous = overlay._route_world.copy()
    overlay._route((route[0], (36.15, -115.1), route[2]))
    assert overlay._route_world is not None
    assert not np.array_equal(previous, overlay._route_world)
  finally:
    overlay.close()


def test_zoom_widens_with_speed():
  assert zoom_for_speed(0) == ZOOM_SLOW_M_PER_PX and zoom_for_speed(40) == ZOOM_FAST_M_PER_PX
  speeds = [zoom_for_speed(v) for v in range(40)]
  assert speeds == sorted(speeds)


def synthetic_tile(key):
  """A street grid, plus a north-south motorway and an east-west major road crossing at CENTER."""
  x, y = world_xy(*CENTER)
  mx, my = round((x % 1) * EXTENT), round((y % 1) * EXTENT)
  roads = {STREET: [], MINOR: [], MAJOR: [np.array([[0, my], [4096, my]])], MOTORWAY: [np.array([[mx, 0], [mx, 4096]])]}
  for i in range(256, 4096, 512):
    roads[STREET].append(np.array([[i, 0], [i, 4096]]))
    roads[STREET].append(np.array([[0, i], [4096, i]]))
    roads[MINOR].append(np.array([[i + 128, i], [i + 300, i + 200], [i + 128, i + 400]]))
  return encode_road_tile(roads)


def tiles_around(latitude, longitude, radius=2):
  x, y = world_xy(latitude, longitude)
  return [TileKey(DATA_ZOOM, int(x) + dx, int(y) + dy) for dy in range(-radius, radius + 1) for dx in range(-radius, radius + 1)]


def test_canvas_layers_order_and_highway_simplification():
  keys = tiles_around(*CENTER, 1)
  tiles = {key: decode_road_tile(key, synthetic_tile(key)) for key in keys}
  center = world_xy(*CENTER)
  route = np.array([center, (center[0], center[1] - 0.3)])
  slow_request = CanvasRequest(center, ZOOM_SLOW_M_PER_PX, 1536, route, None, tuple(keys))
  slow = build_canvas(slow_request, tiles, CENTER[0])
  fast = build_canvas(CanvasRequest(center, ZOOM_FAST_M_PER_PX, 1536, route, None, tuple(keys)), tiles, CENTER[0])
  assert slow.tiles_missing == 0
  # Casings, then fills; the route's glow and core are drawn on top of them.
  guidance = route_guidance(route, slow_request, CENTER[0])
  alphas = [color.a for color, _ in guidance]
  assert len(slow.layers) == 2 * 4 and len(guidance) == 2 and alphas[-2] < 255 and alphas[-1] == 255
  assert len(fast.layers) == 2 * 3, "minor roads drop out at highway zoom"
  covered = build_canvas(replace(slow_request, tiles=slow_request.tiles + (TileKey(14, 0, 0),), roads=False), tiles, CENTER[0])
  assert covered.layers == [] and covered.tiles_missing == 1, "Google tiles cover every road: none are built, missing ones still count"
  overview = build_canvas(CanvasRequest(center, 5.0, 1536, None, None, tuple(keys)), tiles, CENTER[0])
  assert len(overview.layers) == 2 * 2, "and streets when zoomed out further"
  missing = build_canvas(CanvasRequest(center, 1.0, 1536, None, None, tuple(keys) + (TileKey(14, 0, 0),)), tiles, CENTER[0])
  assert missing.tiles_missing == 1


def test_tile_reader_loads_from_disk_and_retries_missing(tmp_path):
  store = TileStore(tmp_path, min_free_bytes=0)
  key = TileKey(DATA_ZOOM, 10, 10)
  clock = [0.0]
  reader = TileReader(tmp_path, clock=lambda: clock[0])
  try:
    reader.want([key])
    time.sleep(0.2)
    assert reader.snapshot([key]) == {}
    store.write("cache", key, synthetic_tile(key))
    clock[0] += 10
    reader.want([key])
    deadline = time.monotonic() + 3
    while not reader.snapshot([key]) and time.monotonic() < deadline:
      time.sleep(0.02)
    assert key in reader.snapshot([key]) and reader.generation == 1
  finally:
    reader.close()


def test_tile_reader_finishes_canvas_larger_than_cache(tmp_path):
  from openpilot.starpilot.ui.onroad_map import TILE_CACHE
  store = TileStore(tmp_path, min_free_bytes=0)
  keys = [TileKey(DATA_ZOOM, x, 10) for x in range(TILE_CACHE + 1)]
  for key in keys:
    store.write("saved", key, encode_road_tile({}))
  reader = TileReader(tmp_path)
  finished = threading.Event()
  try:
    reader.want(keys)
    reader.submit(finished.set)
    assert finished.wait(2), "requested tiles must not evict each other and starve the canvas"
    assert len(reader.snapshot(keys)) == len(keys)
  finally:
    reader.close()


def test_snap_to_route_keeps_the_car_on_the_line_ahead():
  from openpilot.starpilot.navigation.road_tiles import meters_per_tile
  meter = 1 / meters_per_tile(CENTER[0])
  x, y = world_xy(*CENTER)
  out_and_back = np.array([(x, y), (x + 500 * meter, y), (x + 500 * meter, y - 10 * meter), (x, y - 10 * meter)])
  snapped = snap_to_route(out_and_back, (x + 100 * meter, y - 8 * meter), 90., 22 * meter)
  assert snapped is not None and snapped[1] == 0 and snapped[0] == pytest.approx((x + 100 * meter, y))
  assert snapped[2] == pytest.approx(90.)
  assert snap_to_route(out_and_back, (x + 100 * meter, y + 40 * meter), 90., 22 * meter) is None
  back = snap_to_route(out_and_back, (x + 100 * meter, y - 2 * meter), 270., 22 * meter)
  assert back is not None and back[1] == 2, "heading picks the leg the car is driving"
  resumed = snap_to_route(out_and_back, (x + 100 * meter, y - 2 * meter), None, 22 * meter, start=2)
  assert resumed is not None and resumed[1] == 2


def test_car_eases_onto_the_route_and_turns_with_it(tmp_path):
  from openpilot.starpilot.navigation.road_tiles import meters_per_tile
  overlay = MapOverlay(tmp_path)
  try:
    meter = 1 / meters_per_tile(CENTER[0])
    east = tuple(lat_lon(world_xy(*CENTER)[0] + i * 50 * meter, world_xy(*CENTER)[1]) for i in range(40))
    overlay._route(east)
    north_of_route = lat_lon(world_xy(*CENTER)[0] + 5 * meter, world_xy(*CENTER)[1] - 12 * meter)
    for frame in range(200):
      now = 100. + frame / 50
      overlay._advance(MapInput(MapFix(*north_of_route, 80., 0.2, now), east, True), now)
    assert overlay._world is not None and abs(overlay._world[1] - world_xy(*CENTER)[1]) < 0.5 * meter
    overlay._advance(MapInput(MapFix(*north_of_route, 80., 10., 104.), east, True), 104.)
    for frame in range(1, 300):
      now = 104. + frame / 50
      overlay._advance(MapInput(MapFix(*north_of_route, 80., 10., now), east, True), now)
    assert overlay._bearing == pytest.approx(90., abs=HEADING_DEADBAND_DEG)
    overlay._advance(MapInput(MapFix(*north_of_route, 80., 0.2, 200.), east, False), 200.)
    assert overlay._snap_index is None
  finally:
    overlay.close()


def test_lost_gps_marks_previous_position_stale(tmp_path):
  overlay = MapOverlay(tmp_path)
  try:
    overlay._advance(MapInput(MapFix(*CENTER, 0., 10., 100.)), 100.)
    assert overlay.status == "live"
    overlay._advance(MapInput(None), 106.)
    assert overlay.status == "waiting"
  finally:
    overlay.close()


def test_phone_map_keeps_moving_between_delayed_fixes(tmp_path):
  overlay = MapOverlay(tmp_path)
  try:
    data = MapInput(MapFix(*CENTER, 90., 20., 100.), source='phone')
    positions = []
    for frame in range(101):
      overlay._advance(data, 100. + frame / 50)
      assert overlay._world is not None
      positions.append(overlay._world[0])
    assert all(b > a for a, b in zip(positions, positions[1:], strict=False)), 'no one-second freeze between phone fixes'
    assert overlay.status == 'live'
  finally:
    overlay.close()


@pytest.mark.parametrize('speed, bearing', [(0., 90.), (20., None), (float('nan'), 90.)])
def test_phone_map_hold_does_not_invent_stationary_or_unknown_heading_movement(tmp_path, speed, bearing):
  overlay = MapOverlay(tmp_path)
  try:
    data = MapInput(MapFix(*CENTER, bearing, speed, 100.), source='phone')
    overlay._advance(data, 100.)
    initial = overlay._world
    for frame in range(1, 501):
      overlay._advance(data, 100. + frame / 50)
      assert overlay._world == initial
      assert overlay.status == 'live'
    overlay._advance(data, 110.001)
    assert overlay.status == 'waiting'
  finally:
    overlay.close()


@pytest.mark.parametrize('source, limit', [('phone', 2.5), ('comma', 1.), ('car', 1.)])
def test_map_prediction_is_bounded_separately_from_fix_hold(tmp_path, source, limit):
  from openpilot.starpilot.navigation.road_tiles import meters_per_tile
  overlay = MapOverlay(tmp_path)
  try:
    overlay._advance(MapInput(MapFix(*CENTER, 90., 20., 100.), source=source), 109.)
    x, y = world_xy(*CENTER)
    assert overlay._world == pytest.approx((x + 20. * limit / meters_per_tile(CENTER[0]), y))
  finally:
    overlay.close()


# ---------------------------------------------------------------- GL

def render_overlay(rl, tmp_path, bearing, width=560, height=420, opacity=1.0, route=True, steps=40):
  store = TileStore(tmp_path, min_free_bytes=0)
  for key in tiles_around(*CENTER):
    store.write("saved", key, synthetic_tile(key))
  clock = [100.0]
  overlay = MapOverlay(tmp_path, clock=lambda: clock[0])
  x, y = world_xy(*CENTER)
  path = tuple(lat_lon(x + dx, y + dy) for dx, dy in ((0, 0.2), (0, 0.02), (0.08, 0.02), (0.08, -0.4)))
  data = MapInput(MapFix(*CENTER, bearing, 3.0, clock[0]), path if route else ())
  try:
    for _ in range(steps):
      overlay.prepare(data, width, height)
      if overlay.has_roads and overlay._pending is overlay._canvas_request and overlay.reader.generation == overlay._generation_built:
        break
      time.sleep(0.05)
    overlay.prepare(data, width, height)
    target = rl.load_render_texture(width, height)
    rl.begin_texture_mode(target)
    rl.clear_background(rl.Color(70, 90, 70, 255))          # stands in for the camera
    overlay.draw(rl.Rectangle(0, 0, width, height), opacity)
    rl.end_texture_mode()
    image = load_render_target(target)
    rl.image_flip_vertical(image)
    pixels = np.frombuffer(image.data[:width * height * 4], np.uint8).reshape(height, width, 4).copy()
    rl.unload_image(image)
    rl.unload_render_texture(target)
    return pixels
  finally:
    overlay.close()


def yellow(pixels):
  r, g, b = (pixels[..., i].astype(int) for i in range(3))
  return (r > 200) & (g > 150) & (b < 140)


def test_overlay_draws_heading_up_roads_route_and_soft_edges(gl, tmp_path):
  rl = gl
  north = render_overlay(rl, tmp_path / "n", bearing=0.0)
  east = render_overlay(rl, tmp_path / "e", bearing=90.0)
  height, width = north.shape[:2]
  # The motorway runs north-south through the car: vertical when heading north, horizontal when heading east.
  if os.getenv("STARPILOT_MAP_PREVIEW_DIR"):
    for name, pixels in (("map_north.png", north), ("map_east.png", east)):
      image = rl.Image(np.ascontiguousarray(pixels), width, height, 1, 7)
      rl.export_image(image, os.path.join(os.environ["STARPILOT_MAP_PREVIEW_DIR"], name))
  ys, xs = np.nonzero(yellow(north))
  assert len(xs) > 200 and np.ptp(ys) > height * 0.6 and np.ptp(xs) < 40
  ys, xs = np.nonzero(yellow(east))
  assert len(xs) > 200 and np.ptp(xs) > width * 0.6 and np.ptp(ys) < 40
  # The car puck is white at its anchor; the corners fade to the camera underneath.
  car = north[int(height * CAR_ANCHOR), width // 2]
  assert car[:3].min() > 200
  assert np.abs(north[2, 2, :3].astype(int) - (70, 90, 70)).max() < 6
  # The route (violet) shows ahead of the car.
  r, g, b = (north[..., i].astype(int) for i in range(3))
  assert ((b > 200) & (r > 120) & (r < 210) & (g < 175)).sum() > 300


def test_overlay_opacity_fades_map_background(gl, tmp_path):
  rl = gl
  full = render_overlay(rl, tmp_path / "a", bearing=0.0, opacity=1.0, route=False).astype(int)
  half = render_overlay(rl, tmp_path / "b", bearing=0.0, opacity=0.35, route=False).astype(int)
  camera = np.array([70, 90, 70])
  center = (slice(100, 240), slice(100, 360))
  full_delta = np.abs(full[center][..., :3] - camera).mean()
  half_delta = np.abs(half[center][..., :3] - camera).mean()
  assert 0.25 < half_delta / full_delta < 0.45


def test_overlay_without_gps_waits_without_drawing_roads(gl, tmp_path):
  rl = gl
  overlay = MapOverlay(tmp_path)
  try:
    overlay.prepare(MapInput(None), 300, 220)
    assert overlay.status == "waiting" and not overlay.has_roads
    target = rl.load_render_texture(300, 220)
    rl.begin_texture_mode(target)
    overlay.draw(rl.Rectangle(0, 0, 300, 220), 0.7)
    rl.end_texture_mode()
    rl.unload_render_texture(target)
  finally:
    overlay.close()
  assert math.isfinite(EXTENT)


class FakeGpsMaster:
  """SubMaster shape that starpilot.gps.source.select_location reads."""

  def __init__(self):
    from types import SimpleNamespace
    self.ns = SimpleNamespace
    self.messages, self.valid, self.logMonoTime = {}, {}, {}
    self.updated = defaultdict(bool)

  def update(self, _timeout):
    pass

  def __getitem__(self, service):
    return self.messages[service]

  def put(self, service, stamp, **gps):
    fields = {"hasFix": True, "latitude": 36.1, "longitude": -115.1, "horizontalAccuracy": 5.0, "speed": 10.0,
              "bearingDeg": 90.0, "bearingAccuracyDeg": 5.0, **gps}
    if service == "starpilotCarState":
      self.messages[service] = self.ns(gps=self.ns(sourceMonoTime=stamp, **fields))
    else:
      from openpilot.starpilot.gps.source import GPS_SOURCES
      self.messages[service] = self.ns(source=GPS_SOURCES[service], **fields)
    self.valid[service], self.logMonoTime[service] = True, stamp


def test_map_feed_uses_navigation_gps_choice_with_car_fallback(monkeypatch):
  from openpilot.starpilot.gps.source import GPS_SOURCES
  from openpilot.starpilot.ui.onroad_map import MapFeed
  now = 50_000_000_000
  monkeypatch.setattr(time, "monotonic_ns", lambda: now)
  monkeypatch.setattr(time, "monotonic", lambda: now / 1e9)
  sm = FakeGpsMaster()
  for service in GPS_SOURCES:
    sm.valid[service], sm.logMonoTime[service] = False, 0
  acquisition = Mock(since=now / 1e9)
  acquisition.satellites.return_value = None
  feed = MapFeed(sm, acquisition=acquisition)
  assert feed.read().fix is None
  sm.put("starpilotCarState", now - 200_000_000, latitude=36.2)
  fix = feed.read().fix
  assert require_value(fix).latitude == 36.2 and require_value(fix).monotonic == (now - 200_000_000) / 1e9, "the car's GPS when no receiver has a fix"
  sm.put("gpsLocationExternal", now - 100_000_000, latitude=36.3, bearingAccuracyDeg=200.0)
  fix = feed.read().fix
  assert require_value(fix).latitude == 36.3 and require_value(fix).bearing is None, "a receiver wins; an unusable heading is dropped"
  for stated, passed_on in ((4.0, 4.0), (0.0, None)):
    sm.put("gpsLocationExternal", now - 100_000_000, latitude=36.3, bearingAccuracyDeg=stated)
    assert require_value(feed.read().fix).bearing_accuracy == passed_on
  nav = sm.ns(version=2, enabled=True, status="guiding", frameMonoTime=now, destinationName="Home",
              instruction=sm.ns(distanceMeters=120.0), route=[sm.ns(latitude=36.1, longitude=-115.1)])
  published = {"starpilotNavigation": sm.ns(navigation=nav)}
  class NavigationMaster(dict):
    valid = {"starpilotNavigation": True}
  navigation = NavigationMaster(published)
  assert feed.read(navigation).route == ((36.1, -115.1),)
  nav.frameMonoTime = now - 3_000_000_001
  assert feed.read(navigation).route == (), "a stopped route publisher must not leave stale guidance"


def test_measured_clock_stamps_fixes_when_measured_not_published():
  from openpilot.starpilot.ui.onroad_map import MeasuredClock
  clock = MeasuredClock()
  base, unix = 10_000_000_000, 1_796_394_399_000
  delays = [80, 30, 120, 30, 60]  # ms between measurement and publish
  stamps = [clock.stamp("ublox", base + i * 200_000_000 + d * 1_000_000, unix + i * 200) for i, d in enumerate(delays)]
  assert [s - base for s in stamps][1:] == [i * 200_000_000 + 30_000_000 for i in range(1, 5)], 'one steady delay, not each publish'
  assert clock.stamp("ublox", base + 800_000_000 + 60_000_000, unix + 800) == stamps[-1], 'the same fix read again'
  assert clock.stamp("other", base, 0) == base, 'no UTC stamp keeps the envelope'
  assert clock.stamp("ublox", base + 1_000_000_000, unix + 5_000) == base + 1_000_000_000, 'never later than published'


def test_map_feed_waiting_tracks_satellites_and_keeps_navigation_requested(monkeypatch):
  from openpilot.starpilot.ui.onroad_map import MapFeed
  clock = [50.0]
  monkeypatch.setattr(time, 'monotonic', lambda: clock[0])
  monkeypatch.setattr(time, 'monotonic_ns', lambda: int(clock[0] * 1e9))
  acquisition = Mock(since=50.0)
  acquisition.satellites.return_value = 3
  sm = FakeGpsMaster()
  feed = MapFeed(sm, acquisition=acquisition)
  nav = NS(enabled=True, destinationName='Home', status='waitingForLocation', version=2)
  navigation_sm = FakeGpsMaster()
  navigation_sm.messages['starpilotNavigation'] = NS(navigation=nav)
  navigation_sm.valid['starpilotNavigation'] = True
  clock[0] += 75
  data = feed.read(navigation_sm)
  assert (data.navigation_active, data.satellites, data.gps_wait_seconds) == (True, 3, 75)
  assert data.destination == 'Home'
  assert feed.read(navigation_sm, destination='Work').destination == 'Work'
  assert feed.read(navigation_sm, navigation_requested=False).navigation_active is False
  sm.put('starpilotCarState', int(clock[0] * 1e9))
  data = feed.read(navigation_sm)
  assert data.fix is not None and data.satellites is None and data.gps_wait_seconds == 0
  acquisition.reset.assert_called_once()
  clock[0] += 3
  # Keep the map position briefly, but show acquisition again when that fix becomes stale.
  acquisition.since = clock[0]
  data = feed.read(navigation_sm)
  assert data.fix is not None and data.satellites == 3
  assert feed.read(navigation_requested=True).navigation_active is True


@pytest.mark.parametrize('active', [True, False])
@pytest.mark.parametrize('satellites', [None, 1, 3])
@pytest.mark.parametrize('size', [(280, 200), (560, 420), (900, 600)])
def test_gps_status_card_is_inside_bottom_of_map(tmp_path, active, satellites, size):
  from openpilot.starpilot.ui.raylib import rl
  fonts = Mock()
  fonts.measure.side_effect = lambda text, _role, size: NS(width=len(text) * size * .65, height=size * 1.25)
  overlay = MapOverlay(tmp_path, fonts=fonts)
  try:
    overlay._advance(MapInput(None, navigation_active=active, satellites=satellites, gps_wait_seconds=75), 100)
    rect = rl.Rectangle(100, 200, *size)
    with patch('raylib_nb.draw_rectangle_rounded') as backgrounds:
      overlay._draw_gps_status(rect)
    detail = ('Searching for satellites' if satellites is None else
              f"{satellites} satellite{'s' if satellites != 1 else ''} locked")
    expected = (['Navigation active'] if active else []) + ['Waiting for GPS', f'{detail}  •  1:15']
    assert [call.args[0] for call in fonts.draw.call_args_list] == expected
    card, track, fill = [call.args[0] for call in backgrounds.call_args_list]
    from openpilot.starpilot.gps.acquisition import acquisition_progress
    assert fill.width == pytest.approx(track.width * acquisition_progress(satellites))
    assert card.y > rect.y + rect.height / 2
    assert card.y + card.height < rect.y + rect.height
    for call in fonts.draw.call_args_list:
      text, role, size, x, y, _ = call.args
      measured = fonts.measure(text, role, size)
      assert card.x <= x and x + measured.width <= card.x + card.width
      assert card.y <= y and y + measured.height < track.y
  finally:
    overlay.close()


def test_gps_source_chip_is_solid_and_inside_the_widget(tmp_path):
  from openpilot.starpilot.ui.raylib import rl
  fonts = Mock()
  fonts.measure.side_effect = lambda text, _role, size: NS(width=len(text) * size * .65, height=size * 1.25)
  overlay = MapOverlay(tmp_path, fonts=fonts)
  try:
    rect = rl.Rectangle(100, 200, 560, 420)
    for source, label in (("comma", "Comma GPS"), ("car", "Car GPS"), ("phone", "Phone GPS")):
      overlay._input = MapInput(MapFix(*CENTER, 0, 0, 100), source=source)
      fonts.draw.reset_mock()
      with patch('raylib_nb.draw_rectangle_rounded') as chip, patch('raylib_nb.draw_rectangle_rounded_lines_ex'):
        overlay._draw_source_chip(rect)
      assert [call.args[0] for call in fonts.draw.call_args_list] == [label]
      assert chip.call_args.args[3].a == 255 and fonts.draw.call_args.args[5].a == 255
      box = chip.call_args.args[0]
      assert rect.x < box.x and box.x + box.width < rect.x + rect.width and box.y >= rect.y
    fonts.draw.reset_mock()
    overlay._input = MapInput(MapFix(*CENTER, 0, 0, 100))
    overlay._draw_source_chip(rect)
    assert not fonts.draw.called
  finally:
    overlay.close()


def test_starting_navigation_overlay_until_route_is_drawn(tmp_path):
  from openpilot.starpilot.ui.raylib import rl
  fonts = Mock()
  fonts.measure.side_effect = lambda text, _role, size: NS(width=len(text) * size * .65, height=size * 1.25)
  overlay = MapOverlay(tmp_path, fonts=fonts)
  try:
    rect = rl.Rectangle(100, 200, 560, 420)
    overlay._input = MapInput(MapFix(*CENTER, 0, 0, 100), navigation_active=True)
    with patch('raylib_nb.draw_rectangle_rounded') as card:
      overlay._draw_starting_navigation(rect)
    assert [call.args[0] for call in fonts.draw.call_args_list] == ['Starting navigation', 'Finding your route…']
    assert card.call_args.args[3].a == 255, 'solid whatever the map opacity'
    assert all(call.args[5].a == 255 for call in fonts.draw.call_args_list)
    fonts.draw.reset_mock()
    overlay._input = MapInput(MapFix(*CENTER, 0, 0, 100), navigation_active=True, destination='Work')
    with patch('raylib_nb.draw_rectangle_rounded'):
      overlay._draw_starting_navigation(rect)
    assert [call.args[0] for call in fonts.draw.call_args_list] == ['Starting navigation', 'to Work', 'Finding your route…']
    fonts.draw.reset_mock()
    overlay._input = MapInput(MapFix(*CENTER, 0, 0, 100), navigation_active=True, destination='A' * 40)
    overlay._route_world = np.zeros((2, 2))
    with patch('raylib_nb.draw_rectangle_rounded'):
      overlay._draw_starting_navigation(rect)
    assert [call.args[0] for call in fonts.draw.call_args_list] == ['Starting navigation', 'to ' + 'A' * 31 + '…']
  finally:
    overlay.close()


def test_lost_route_only_restores_starting_overlay_after_ten_seconds(tmp_path):
  clock = [100.0]
  overlay = MapOverlay(tmp_path, clock=lambda: clock[0])
  try:
    route = tuple((CENTER[0] + i * 1e-4, CENTER[1]) for i in range(4))
    fix = MapFix(*CENTER, 0, 0, 100)
    def step(data):
      overlay._input = data
      overlay._route(data.route)
      overlay._track_route(data, clock[0])
      return overlay._starting_navigation()
    assert step(MapInput(fix, (), True))            # never had a route: show immediately
    clock[0] += 5
    assert not step(MapInput(fix, route, True))
    clock[0] += 5
    assert not step(MapInput(fix, (), True))        # brief gap: no flash
    clock[0] += 6
    assert step(MapInput(fix, (), True))
  finally:
    overlay.close()


def test_starting_overlay_stays_up_briefly_when_the_route_loads_fast(tmp_path):
  clock = [100.0]
  overlay = MapOverlay(tmp_path, clock=lambda: clock[0])
  try:
    route = tuple((CENTER[0] + i * 1e-4, CENTER[1]) for i in range(4))
    fix = MapFix(*CENTER, 0, 0, 100)
    def step(data):
      overlay._input = data
      overlay._route(data.route)
      overlay._track_route(data, clock[0])
      return overlay._starting_navigation()
    assert step(MapInput(fix, (), True))
    clock[0] += .5
    assert step(MapInput(fix, route, True)), 'route already loaded, still readable'
    clock[0] += 4.4
    assert step(MapInput(fix, route, True))
    clock[0] += .2
    assert not step(MapInput(fix, route, True))
    assert not step(MapInput(fix, (), False))
    clock[0] += 1
    assert step(MapInput(fix, (), True)), 'a new navigation starts the card again'
    assert not step(MapInput(fix, (), False)), 'ending navigation drops it at once'
  finally:
    overlay.close()


def test_losing_gps_shows_waiting_even_with_a_cached_map_position(tmp_path):
  overlay = MapOverlay(tmp_path)
  try:
    overlay._advance(MapInput(MapFix(*CENTER, 0, 0, 100)), 100)
    assert overlay.status == 'live'
    overlay._advance(MapInput(MapFix(*CENTER, 0, 0, 100)), 103)
    assert overlay.status == 'waiting' and overlay._world is not None
    overlay._advance(MapInput(None), 106)
    assert overlay.status == 'waiting'
    overlay._advance(MapInput(MapFix(*CENTER, 0, 0, 107)), 107)
    assert overlay.status == 'live'
  finally:
    overlay.close()


def test_route_stays_bright_at_minimum_map_opacity(gl, tmp_path):
  full = render_overlay(gl, tmp_path / "full", bearing=0.0, opacity=1.0)
  faded = render_overlay(gl, tmp_path / "faded", bearing=0.0, opacity=0.15)
  r, g, b = (full[..., i].astype(int) for i in range(3))
  core = (b > 245) & (r > 130) & (r < 210) & (g < 180)
  assert core.sum() > 100
  assert np.abs(full[core, :3].astype(int) - faded[core, :3].astype(int)).mean() < 3
  assert np.abs(faded[2, 2, :3].astype(int) - (70, 90, 70)).max() < 6


class FakeNavigationMaster(FakeGpsMaster):
  def put_route(self, stamp, points, status="guiding"):
    from types import SimpleNamespace as ns
    from openpilot.starpilot.navigation.wire import VERSION
    route = [ns(latitude=lat, longitude=lon) for lat, lon in points]
    self.messages["starpilotNavigation"] = ns(navigation=ns(version=VERSION, status=status, route=route,
                                                           enabled=True, destinationName='Home', frameMonoTime=time.monotonic_ns(),
                                                           instruction=ns(distanceMeters=120.0)))
    self.valid["starpilotNavigation"], self.logMonoTime["starpilotNavigation"] = True, stamp


def test_map_feed_decodes_the_route_once_per_navigation_message(monkeypatch):
  from openpilot.starpilot.gps.source import GPS_SOURCES
  from openpilot.starpilot.navigation import wire
  from openpilot.starpilot.ui.onroad_map import MapFeed
  sm = FakeNavigationMaster()
  for service in GPS_SOURCES:
    sm.valid[service], sm.logMonoTime[service] = False, 0
  decoded = []
  clock = [100.0]
  monkeypatch.setattr(time, 'monotonic', lambda: clock[0])
  monkeypatch.setattr(time, 'monotonic_ns', lambda: int(clock[0] * 1e9))
  real = wire.navigation_state
  monkeypatch.setattr(wire, "navigation_state", lambda envelope: decoded.append(1) or real(envelope))
  acquisition = Mock(since=time.monotonic())
  acquisition.satellites.return_value = 3
  feed = MapFeed(sm, acquisition=acquisition)
  points = [(36.0 + i * 1e-4, -115.0) for i in range(400)]
  sm.put_route(1, points)
  first = feed.read(sm).route
  assert len(first) == 400 and all(feed.read(sm).route is first for _ in range(20))
  assert len(decoded) == 1, "same navigation message: no re-decode"
  clock[0] += .6
  acquisition.satellites.return_value = 4
  cached = feed.read(sm)
  assert cached.route is first and cached.navigation_active and cached.satellites == 4
  assert cached.gps_wait_seconds == pytest.approx(.6)
  assert len(decoded) == 1, 'GPS status advances without decoding the cached route'
  assert feed.read(sm, navigation_requested=False).navigation_active is False
  assert not feed.read().navigation_active and feed.read().route == ()
  sm.put_route(2, points)
  assert feed.read(sm).route is first and len(decoded) == 2, "a new message with the same route keeps the same tuple"
  sm.put_route(3, points[1:])
  assert feed.read(sm).route == tuple(points[1:])
  sm.put_route(4, points, status="idle")
  assert feed.read(sm).route == ()
  sm.valid['starpilotNavigation'] = False
  assert not feed.read(sm).navigation_active and feed.read(sm).route == ()


def test_cached_map_route_expires_without_a_new_navigation_message(monkeypatch):
  from openpilot.starpilot.ui.onroad_map import MapFeed
  clock = [100.0]
  monkeypatch.setattr(time, 'monotonic', lambda: clock[0])
  monkeypatch.setattr(time, 'monotonic_ns', lambda: int(clock[0] * 1e9))
  sm = FakeNavigationMaster()
  acquisition = Mock(since=clock[0])
  acquisition.satellites.return_value = None
  feed = MapFeed(sm, acquisition=acquisition)
  points = [(36.0, -115.0), (36.1, -115.1)]
  sm.put_route(1, points)
  assert feed.read(sm).route == tuple(points)
  clock[0] += 3.1
  assert feed.read(sm).route == (), 'a cached message must not extend the guidance lease'
  sm.put_route(2, points)
  assert feed.read(sm).route == tuple(points)


def guidance_overlay(tmp_path, monkeypatch, clock):
  from openpilot.starpilot.ui import onroad_map
  overlay = MapOverlay(tmp_path, clock=lambda: clock[0])
  x, y = world_xy(*CENTER)
  route = tuple(lat_lon(x, y + 0.02 - i * 1e-4) for i in range(400))       # due north through the car, 400 points
  overlay._route(route)
  overlay._latitude, overlay._m_per_px, overlay._world = CENTER[0], ZOOM_SLOW_M_PER_PX, (x, y)
  overlay._canvas_request = CanvasRequest((x, y), ZOOM_SLOW_M_PER_PX, 1024, None, None, ())
  builds = []
  real = onroad_map.route_guidance
  monkeypatch.setattr(onroad_map, "route_guidance", lambda *args: builds.append(1) or real(*args))
  for name in ("begin_texture_mode", "end_texture_mode", "clear_background", "begin_blend_mode", "end_blend_mode",
               "draw_rectangle", "draw_texture_pro", "rl_push_matrix", "rl_pop_matrix", "rl_translatef", "rl_rotatef",
               "rl_scalef", "draw_triangle_strip", "draw_circle_v", "draw_triangle"):
    monkeypatch.setattr(onroad_map.rl, name, lambda *args: None)
  overlay._canvas = onroad_map.rl.RenderTexture()
  overlay._guidance = onroad_map.rl.RenderTexture()
  return overlay, route, builds


def test_guidance_is_not_rebuilt_every_frame(tmp_path, monkeypatch):
  from openpilot.starpilot.navigation.road_tiles import meters_per_tile
  from openpilot.starpilot.ui.onroad_map import GUIDANCE_SLACK_PX
  overlay, route, builds = guidance_overlay(tmp_path, monkeypatch, [100.0])
  try:
    overlay._compose_layer(400, 300, True)
    assert len(builds) == 1 and overlay._route_layers
    slack = GUIDANCE_SLACK_PX * ZOOM_SLOW_M_PER_PX / meters_per_tile(CENTER[0])
    x, y = overlay._world
    for step in range(1, 11):                                              # creeping forward, under the slack
      overlay._world = (x, y - slack * 0.09 * step)
      overlay._route(route)
      overlay._compose_layer(400, 300, True)
    assert len(builds) == 1, "consecutive frames on the same route and canvas reuse the guidance"
    overlay._world = (x, y - slack * 1.5)
    overlay._compose_layer(400, 300, True)
    assert len(builds) == 2, "past the slack, guidance is trimmed at the car again"
    overlay._route(route[1:])
    overlay._compose_layer(400, 300, True)
    assert len(builds) == 3, "a new route rebuilds"
    overlay._canvas_request = CanvasRequest(overlay._world, ZOOM_SLOW_M_PER_PX, 1024, None, None, ())
    overlay._compose_layer(400, 300, True)
    assert len(builds) == 4, "a new road canvas rebuilds"
  finally:
    overlay._canvas = None
    overlay.close()


def test_visible_runs_keeps_only_stretches_that_reach_the_bounds():
  from openpilot.starpilot.ui.onroad_map import visible_runs
  bounds = (0.0, 0.0, 100.0, 100.0)
  inside = np.array([[10, 10], [50, 50], [90, 20]], np.float32)
  points, offsets = visible_runs(inside, bounds)
  assert points is inside and offsets.tolist() == [0, 3]
  # Leaves through the top, wanders far away, comes back in on the left.
  route = np.array([[50, 50], [50, -20], [300, -300], [300, 300], [-20, 60], [40, 60]], np.float32)
  points, offsets = visible_runs(route, bounds)
  assert offsets.tolist() == [0, 2, 5]   # the diagonal back in from (300, 300) touches the bounds near (0, 75)
  np.testing.assert_array_equal(points, route[[0, 1, 3, 4, 5]])
  # A segment crossing the bounds with both ends outside is kept.
  points, offsets = visible_runs(np.array([[-50, 50], [150, 50]], np.float32), bounds)
  assert offsets.tolist() == [0, 2]
  points, offsets = visible_runs(np.array([[200, 200], [300, 300]], np.float32), bounds)
  assert len(points) == 0 and len(offsets) == 1


def test_culled_guidance_draws_the_same_inside_the_canvas():
  from openpilot.starpilot.ui.onroad_map import line_strip
  x, y = world_xy(*CENTER)
  request = CanvasRequest((x, y), ZOOM_SLOW_M_PER_PX, 1024, None, None, ())
  # 300 points heading north for many canvases: only the first stretch is on this one.
  route = np.array([(x + 0.0001 * math.sin(i / 7), y - i * 0.004) for i in range(300)])
  layers = route_guidance(route, request, CENTER[0])
  assert len(layers) == 2
  from openpilot.starpilot.navigation.road_tiles import meters_per_tile
  from openpilot.starpilot.ui.onroad_map import REFERENCE_M_PER_PX, SUPERSAMPLE
  points = ((route - request.center) * meters_per_tile(CENTER[0]) * SUPERSAMPLE / request.m_per_px + request.side / 2).astype(np.float32)
  width_scale = SUPERSAMPLE * min(1.35, max(0.7, math.sqrt(REFERENCE_M_PER_PX / request.m_per_px)))
  full = line_strip(points, np.array([0, len(points)], np.int32), 7.0 * width_scale / 2, (-8.0, -8.0, 1032.0, 1032.0))
  core = layers[1][1]
  assert len(core) < len(full) / 3, "most of the route is off this canvas"
  inside = (full[:, 1] > 0) & (full[:, 1] < 1024)
  assert np.isin(full[inside].view(np.complex64), core.view(np.complex64)).all(), "the on-canvas strip is unchanged"


def test_map_feed_subscribes_to_registered_gps_carriers(monkeypatch):
  import sys
  from openpilot.cereal.services import SERVICE_LIST
  from openpilot.starpilot.ui.onroad_map import MapFeed

  subscriptions = []

  def submaster(services):
    assert len(services) == len(set(services))
    assert set(services) <= SERVICE_LIST.keys()
    assert {"gpsLocationExternal", "gpsLocation", "starpilotCarState"} <= set(services)
    assert "phoneGps" not in services
    assert services.count("starpilotNavigation") == 1
    subscriptions.extend(services)
    return NS()

  messaging = NS(SubMaster=submaster)
  from openpilot import cereal
  monkeypatch.setattr(cereal, "messaging", messaging, raising=False)
  monkeypatch.setitem(sys.modules, "openpilot.cereal.messaging", messaging)
  feed = MapFeed(acquisition=NS())
  assert feed.sm is not None
  assert subscriptions


def test_zoom_closes_in_before_a_maneuver_and_never_widens():
  assert zoom_target(25., None) == zoom_for_speed(25.)
  assert zoom_target(25., 1000.) == zoom_for_speed(25.)
  assert zoom_target(25., 250.) < zoom_for_speed(25.)
  assert zoom_target(25., 20.) == pytest.approx(ZOOM_SLOW_M_PER_PX)
  assert zoom_target(2., 60.) <= zoom_for_speed(2.)


def test_route_zoom_ignores_speed_and_closes_in_only_for_turns():
  from openpilot.starpilot.ui.onroad_map import ZOOM_ROUTE_M_PER_PX, MapFeed
  assert {zoom_target(v, 2000., guided=True) for v in (5., 15., 30.)} == {ZOOM_ROUTE_M_PER_PX}
  assert zoom_target(30., None, guided=True) == ZOOM_ROUTE_M_PER_PX
  assert zoom_target(30., 20., guided=True) == pytest.approx(ZOOM_SLOW_M_PER_PX)
  def nav(kind, modifier):
    return NS(status='guiding', instruction=NS(distanceMeters=120., maneuverType=kind, maneuverModifier=modifier))
  assert MapFeed._maneuver(nav('turn', 'left')) == 120.
  assert MapFeed._maneuver(nav('off ramp', 'slight right')) == 120.
  assert MapFeed._maneuver(nav('continue', 'straight')) is None, "a straight-on step is not a corner"
  assert MapFeed._maneuver(nav('new name', 'none')) is None
  assert MapFeed._maneuver(nav('continue', 'left')) == 120., "a 'continue' that bends still zooms"


def test_stopped_overview_waits_then_yields_to_a_close_maneuver():
  assert zoom_target(0., None, 29.) == ZOOM_SLOW_M_PER_PX
  assert zoom_target(0., None, 31.) == ZOOM_FAST_M_PER_PX
  assert zoom_target(0., 30., 60.) == ZOOM_SLOW_M_PER_PX


def test_overview_starts_after_standing_still_and_drops_when_moving(tmp_path):
  overlay = MapOverlay(tmp_path)
  try:
    still = MapInput(MapFix(*CENTER, 0., 0., 100.))
    overlay._advance(still, 100.)
    overlay._advance(still, 131.)
    assert overlay._stopped_since == 100.
    overlay._advance(MapInput(MapFix(*CENTER, 0., 8., 132.)), 132.)
    assert overlay._stopped_since is None
  finally:
    overlay.close()


def test_map_rotation_ignores_heading_wobble_and_turns_gently(tmp_path):
  overlay = MapOverlay(tmp_path)
  try:
    clock = 100.
    def step(bearing, speed=15.):
      nonlocal clock
      clock += .05
      overlay._advance(MapInput(MapFix(*CENTER, bearing, speed, clock)), clock)
    step(90.)
    assert overlay._bearing == 90.
    for i in range(40):
      step(90. + (2.5 if i % 2 else -2.5))
    assert overlay._bearing == 90., "GPS heading wobble leaves the map still"
    for _ in range(20):
      step(180., speed=2.)
    assert overlay._bearing == 90., "creeping along, the map holds its rotation"
    step(180.)
    assert 0 < overlay._bearing - 90. <= MAX_TURN_DEG_S * .05 + 1e-9, "a real turn rotates the map, but gently"
    for _ in range(80):
      step(180.)
    assert abs(overlay._bearing - 180.) < HEADING_DEADBAND_DEG + 1e-9
  finally:
    overlay.close()


def test_north_up_keeps_the_map_still_and_centers_the_car(tmp_path):
  overlay = MapOverlay(tmp_path)
  try:
    overlay._advance(MapInput(MapFix(*CENTER, 120., 15., 100.)), 100.)
    assert (overlay._rotation, overlay._anchor) == (120., CAR_ANCHOR)
    overlay.north_up = True
    assert (overlay._rotation, overlay._anchor) == (0., .5)
    assert overlay._bearing == 120., "the car marker keeps its real heading"
  finally:
    overlay.close()


def test_map_stays_still_along_a_kinked_straight_route(tmp_path):
  from openpilot.starpilot.navigation.road_tiles import meters_per_tile
  overlay = MapOverlay(tmp_path)
  try:
    meter = 1 / meters_per_tile(CENTER[0])
    x0, y0 = world_xy(*CENTER)
    # A straight east road whose simplified line zigzags 1.5 m every 15 m: each segment is ~6 degrees off.
    route = tuple(lat_lon(x0 + i * 15 * meter, y0 + (1.5 * meter if i % 2 else 0.)) for i in range(200))
    overlay._route(route)
    bearings = []
    for frame in range(400):
      now = 100. + frame / 20
      car = lat_lon(x0 + (20 + 15 * now - 1500) * meter, y0 + .75 * meter)
      overlay._advance(MapInput(MapFix(*car, 90. + (3. if frame % 7 < 3 else -3.), 15., now), route, True), now)
      if frame > 40:
        bearings.append(overlay._bearing)
    assert max(bearings) - min(bearings) < 1.0, "route kinks and GPS noise do not twist the map"
    assert min(bearings) == pytest.approx(90., abs=HEADING_DEADBAND_DEG)
  finally:
    overlay.close()


def test_road_name_waits_before_replacing_and_clears_when_empty(tmp_path):
  overlay = MapOverlay(tmp_path)
  try:
    overlay._track_name('Main Street', 10.)
    overlay._track_name('Main Street', 11.6)
    assert overlay._name == 'Main Street'
    overlay._track_name('Side Road', 12.)
    overlay._track_name('Side Road', 13.)
    assert overlay._name == 'Main Street', 'a brief side road does not flicker in'
    overlay._track_name('Main Street', 13.2)
    overlay._track_name('Side Road', 14.)
    overlay._track_name('Side Road', 15.6)
    assert overlay._name == 'Side Road'
    overlay._track_name('', 16.)
    assert overlay._name == ''
  finally:
    overlay.close()


def test_map_feed_reports_maneuver_distance_and_road_name(monkeypatch):
  from openpilot.starpilot.ui.onroad_map import MapFeed
  clock = [100.0]
  monkeypatch.setattr(time, 'monotonic', lambda: clock[0])
  monkeypatch.setattr(time, 'monotonic_ns', lambda: int(clock[0] * 1e9))
  sm = FakeNavigationMaster()
  acquisition = Mock(since=clock[0])
  acquisition.satellites.return_value = None
  feed = MapFeed(sm, acquisition=acquisition)
  sm.put_route(1, [(36.0, -115.0), (36.1, -115.1)])
  sm.messages["starpilotNavigation"].navigation.instruction = NS(distanceMeters=240.)
  sm.updated["mapdOut"] = True
  sm.valid["mapdOut"] = True
  sm.messages["mapdOut"] = NS(roadName="", wayName="Main Street")
  data = feed.read(sm)
  assert (data.maneuver_distance_m, data.road_name) == (240., "Main Street")
  clock[0] += 2.9
  sm.updated["mapdOut"] = False
  data = feed.read(sm)
  assert data.road_name == "Main Street", "a brief gap in mapd does not blink the name away"
  clock[0] += .2
  data = feed.read(sm)
  assert data.maneuver_distance_m is None, "no stale distance once the route lease lapses"
  assert data.road_name == "", "road names expire when mapd stops publishing"
  sm.updated["mapdOut"] = True
  sm.messages["mapdOut"] = NS(roadName="", wayName="")
  assert feed.read(sm).road_name == "", "unnamed roads do not inherit the preceding road's name"
  sm.messages["mapdOut"] = NS(roadName="Desert Inn Road", wayName="")
  assert feed.read(sm).road_name == "Desert Inn Road"
  sm.valid["mapdOut"] = False
  assert feed.read(sm).road_name == "", "an invalid road match clears its name"


def google_overlay(tmp_path):
  import io
  from PIL import Image
  from openpilot.starpilot.navigation.google_tiles import GoogleTileStore, key_digest, tiles_in_radius
  from openpilot.starpilot.ui.onroad_google_map import GoogleRaster
  key = "AIzaSyFixtureKey_0123456789abcdef"
  settings = tmp_path / "settings.json"
  settings.write_text(json.dumps({"mapProvider": "google", "googleKey": key}))
  store = GoogleTileStore(tmp_path / "google")
  # Each pixel carries its own position inside its tile, so any misplacement or flip shows in the colors.
  x, y = np.meshgrid(np.arange(256), np.arange(256))
  for tile in tiles_in_radius(*CENTER, 1500.0, 17):
    pixels = np.stack((x, y, np.full_like(x, 60 + 120 * (tile.x % 2)), np.full_like(x, 255)), axis=-1).astype(np.uint8)
    out = io.BytesIO()
    Image.fromarray(pixels, "RGBA").save(out, "PNG")
    store.write(key_digest(key), tile, out.getvalue(), 3600)
  raster = GoogleRaster(tmp_path / "google", settings=settings, want=tmp_path / "want.json")
  return MapOverlay(tmp_path / "roads", raster=raster)


def test_google_tiles_line_up_with_the_car_and_heading(gl, tmp_path):
  rl = gl
  overlay = google_overlay(tmp_path)
  width, height = 560, 420
  data = MapInput(MapFix(*CENTER, 0.0, 3.0, time.monotonic() + 3600), ())
  try:
    for _ in range(80):
      overlay.prepare(data, width, height)
      if overlay._raster_drawn and overlay.raster.generation == overlay._raster_generation and not overlay.raster._decoded:
        break
      time.sleep(0.05)
    overlay.prepare(data, width, height)
    assert overlay._raster_drawn > 4 and overlay.has_roads
    from openpilot.starpilot.ui.onroad_map import RASTER_SUPERSAMPLE, SUPERSAMPLE
    assert overlay._canvas_request.supersample == RASTER_SUPERSAMPLE
    side = math.ceil(MapOverlay._reach(width, height) * 2 * 1.6 * RASTER_SUPERSAMPLE / 64) * 64
    canvas_width = require_value(overlay._canvas).texture.width if overlay._cpu is None else require_value(overlay._cpu.canvas).shape[1]
    assert canvas_width == side < math.ceil(MapOverlay._reach(width, height) * 2 * 1.6 * SUPERSAMPLE / 64) * 64
    assert len(overlay.raster._textures) <= max(16, len(overlay.raster._wanted) + 8)
    target = rl.load_render_texture(width, height)
    rl.begin_texture_mode(target)
    rl.clear_background(rl.Color(0, 0, 0, 255))
    overlay.draw(rl.Rectangle(0, 0, width, height), 1.0)
    rl.end_texture_mode()
    image = load_render_target(target)
    rl.image_flip_vertical(image)
    pixels = np.frombuffer(image.data[:width * height * 4], np.uint8).reshape(height, width, 4).copy()
    rl.unload_image(image)
    rl.unload_render_texture(target)
  finally:
    overlay.close()
  # Heading north, 60 screen pixels left of the car is 60 * 0.9 m west of it.
  from openpilot.starpilot.navigation.road_tiles import meters_per_tile
  cx, cy = world_xy(*CENTER, 17)
  expected_x = (cx - 60 * ZOOM_SLOW_M_PER_PX / meters_per_tile(CENTER[0], 17)) % 1 * 256
  r, g = pixels[int(height * CAR_ANCHOR), width // 2 - 60, :2].astype(int)
  assert abs(r - expected_x) <= 4 and abs(g - cy % 1 * 256) <= 4
  # 60 pixels above the car is north of it: the same column, a smaller row in the tile (or the tile above).
  r2, g2 = pixels[int(height * CAR_ANCHOR) - 60, width // 2, :2].astype(int)
  assert abs(r2 - cx % 1 * 256) <= 4 and abs(g2 - (cy - 60 * ZOOM_SLOW_M_PER_PX / meters_per_tile(CENTER[0], 17)) % 1 * 256) <= 4
  assert json.loads((tmp_path / "want.json").read_text())["tiles"]


def test_google_layer_is_off_unless_google_is_chosen(tmp_path):
  from openpilot.starpilot.ui.onroad_google_map import chosen_key
  path = tmp_path / "settings.json"
  assert chosen_key(path) == ""
  path.write_text(json.dumps({"mapProvider": "mapbox", "googleKey": "AIzaSyFixtureKey_0123456789abcdef"}))
  assert chosen_key(path) == ""
  path.write_text(json.dumps({"mapProvider": "google", "googleKey": "AIzaSyFixtureKey_0123456789abcdef"}))
  assert chosen_key(path) == "AIzaSyFixtureKey_0123456789abcdef"


def test_composition_reuses_only_unchanged_layers(tmp_path, monkeypatch):
  overlay = MapOverlay(tmp_path)
  draws = []
  monkeypatch.setattr(overlay, '_compose_layer', lambda w, h, guidance: draws.append(guidance))
  try:
    overlay._canvas = Mock()
    overlay._canvas_request = CanvasRequest((1., 2.), 1.0, 64, None, None, ())
    overlay._world = (1., 2.)
    overlay._compose(400, 300)
    overlay._compose(400, 300)
    assert draws == [False, True]
    draws.clear()
    overlay._world = (2., 3.)
    overlay._compose(400, 300)
    assert draws == [False]
    draws.clear()
    overlay._bearing += 1
    overlay._compose(400, 300)
    assert draws == [False, True]
    draws.clear()
    overlay.north_up = True
    overlay._compose(400, 300)
    assert draws == [False, True]
    draws.clear()
    overlay._route(((1., 2.), (3., 4.)))
    overlay._compose(400, 300)
    overlay._world = (3., 4.)
    overlay._compose(400, 300)
    assert draws == [True, False, True]
  finally:
    overlay._canvas = None
    overlay.close()


def test_cached_guidance_matches_full_resolution_redraw(gl, tmp_path, monkeypatch):
  cached = render_overlay(gl, tmp_path / "cached", bearing=27.0)

  def redraw(overlay, width, height):
    overlay._compose_layer(width, height, False)
    overlay._compose_layer(width, height, True)

  monkeypatch.setattr(MapOverlay, "_compose", redraw)
  reference = render_overlay(gl, tmp_path / "reference", bearing=27.0)
  assert np.array_equal(cached, reference)


def test_software_canvas_planned_under_google_tiles_rebuilds_its_roads_if_one_goes_missing(tmp_path):
  overlay = MapOverlay(tmp_path)
  try:
    overlay._cpu = Mock()
    request = CanvasRequest(world_xy(*CENTER), 1.0, 512, None, None, (), roads=False)
    geometry = build_canvas(request, {}, CENTER[0])
    with patch.object(overlay, "_advance_canvas"), patch.object(overlay, "_schedule") as schedule, \
         patch.object(overlay, "_raster_covers", return_value=True):
      overlay._draw_canvas(geometry)
      schedule.assert_not_called()
      assert overlay._cpu.start.call_args.args[1] == ()
      overlay._raster_covers.return_value = False
      overlay._draw_canvas(geometry)
      rebuilt = schedule.call_args.args[0]
      assert rebuilt.roads and rebuilt.center == request.center and rebuilt.tiles == request.tiles
  finally:
    overlay._cpu = None
    overlay.close()


def test_software_canvas_drops_tiles_removed_from_the_raster_cache(tmp_path, monkeypatch):
  from openpilot.starpilot.ui.onroad_map_cpu import CpuMap

  key = TileKey(14, 10, 10)
  raster = Mock(generation=1)
  raster.textures.return_value = {}
  overlay = MapOverlay(tmp_path, raster=raster)
  try:
    composer = CpuMap((0, 0, 0, 0))
    overlay._cpu = composer
    request = CanvasRequest(world_xy(*CENTER), 1.0, 64, None, None, (), raster=(key,))
    geometry = build_canvas(request, {}, CENTER[0])
    composer.canvas = np.full((64, 64, 4), 255, dtype=np.uint8)
    composer.pasted[key] = np.full((4, 4, 4), 255, dtype=np.uint8)
    redraw = Mock()
    monkeypatch.setattr(overlay, "_draw_canvas", redraw)
    assert overlay._paste_raster(geometry) == 0
    assert composer.canvas is None and not composer.pasted
    redraw.assert_called_once_with(geometry)
  finally:
    overlay.close()


def test_replacing_a_pending_request_drops_late_canvas_geometry(tmp_path):
  overlay = MapOverlay(tmp_path)
  overlay.reader.close()
  jobs = []
  overlay.reader = Mock(generation=0, snapshot=Mock(return_value={}), submit=jobs.append)
  try:
    first = CanvasRequest((1., 2.), 1.0, 64, None, None, ())
    second = replace(first, center=(2., 3.))
    overlay._schedule(first)
    jobs[0]()
    assert overlay._ready is not None and overlay._ready.request is first
    overlay._schedule(second)
    jobs[0]()
    assert overlay._ready is None
    jobs[1]()
    ready = require_value(overlay._ready)
    assert ready.request is second
  finally:
    overlay.close()
