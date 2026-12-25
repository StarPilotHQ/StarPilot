"""Comprehensive Prism UI tests for KiaPilot HUD, Parked Screens, Search Overlay, and Controller."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
import time

import pytest

from openpilot.starpilot.system.starport.kiapilot import EV6_REAR_ASSET
from openpilot.starpilot.system.starport.kiapilot.controller import KiaPilotController
from openpilot.starpilot.system.starport.kiapilot.hud import (
  HudData,
  KiaPilotHud,
  clamp_map_opacity,
  compute_hud_layout,
  format_center_slot,
  format_lead_gap,
  format_speed_limit_override,
  render_traffic_route,
)
from openpilot.starpilot.system.starport.kiapilot.parked_screens import (
  ParkedScreens,
  countdown_progress,
  scene_palette,
  select_time_of_day,
)
from openpilot.starpilot.system.starport.kiapilot.search_overlay import SearchOverlay
from openpilot.starpilot.system.starport.kiapilot.state import (
  KiaPilotStore,
  RECAP_COUNTDOWN_S,
  SavedPlace,
  TripRecap,
  TripTracker,
  build_weekly_summary,
)
from openpilot.starpilot.system.starport.kiapilot.traffic_route import (
  PlaceCandidate,
  PlacesSearchWorker,
  ROUTE_COLOR_FALLBACK,
  ROUTE_COLOR_JAM,
  ROUTE_COLOR_NORMAL,
  ROUTE_COLOR_SLOW,
  TrafficInterval,
)


class FakeRL:
  """Recording fake raylib surface for CPU-only Windows/Linux unit tests."""

  WHITE = (255, 255, 255, 255)
  BLACK = (0, 0, 0, 255)

  class TextureFilter:
    TEXTURE_FILTER_BILINEAR = 1

  def __init__(self, *, fail_image: bool = False):
    self.calls: list[tuple] = []
    self.fail_image = fail_image
    self.loaded_images: list[str] = []
    self.unloaded_images: list[object] = []
    self.unloaded_textures: list[object] = []

  def Color(self, r, g, b, a):
    return (int(r), int(g), int(b), int(a))

  def Rectangle(self, x, y, w, h):
    return SimpleNamespace(x=float(x), y=float(y), width=float(w), height=float(h))

  def Vector2(self, x, y):
    return (float(x), float(y))

  def draw_rectangle(self, x, y, w, h, color):
    self.calls.append(("rect", x, y, w, h, color))

  def draw_rectangle_gradient_v(self, x, y, w, h, top_col, bot_col):
    self.calls.append(("grad_v", x, y, w, h, top_col, bot_col))

  def draw_rectangle_rounded(self, rect, roundness, segs, color):
    self.calls.append(("rrect", rect, color))

  def draw_rectangle_rounded_lines_ex(self, rect, roundness, segs, thick, color):
    self.calls.append(("rrect_lines", rect, thick, color))

  def draw_circle(self, cx, cy, r, color):
    self.calls.append(("circle", cx, cy, r, color))

  def draw_circle_lines(self, cx, cy, r, color):
    self.calls.append(("circle_lines", cx, cy, r, color))

  def draw_ellipse(self, cx, cy, rx, ry, color):
    self.calls.append(("ellipse", cx, cy, rx, ry, color))

  def draw_line_ex(self, v1, v2, thick, color):
    self.calls.append(("line", v1, v2, thick, color))

  def load_image(self, path: str):
    self.loaded_images.append(path)
    if self.fail_image:
      return SimpleNamespace(data=None, width=0, height=0)
    return SimpleNamespace(data=b"png", width=640, height=360)

  def unload_image(self, image):
    self.unloaded_images.append(image)

  def load_texture_from_image(self, image):
    return SimpleNamespace(id=42, width=image.width, height=image.height)

  def set_texture_filter(self, tex, filt):
    self.calls.append(("tex_filter", tex.id, filt))

  def draw_texture_pro(self, tex, src, dst, origin, rot, tint):
    self.calls.append(("tex_pro", tex.id, dst, tint))

  def unload_texture(self, tex):
    self.unloaded_textures.append(tex)


class FakeFonts:
  def __init__(self):
    self.drawn: list[tuple[str, object, int, float, float, object]] = []

  def measure(self, text: str, role, size: int):
    return SimpleNamespace(width=len(text) * size * 0.55, height=float(size))

  def draw(self, text: str, role, size: int, x: float, y: float, color=None):
    self.drawn.append((text, role, size, x, y, color))

  @property
  def texts(self) -> list[str]:
    return [entry[0] for entry in self.drawn]


FONT_ROLES = SimpleNamespace(BOLD="bold", MEDIUM="medium", REGULAR="regular", BRAND="brand")
ALERT_SIZES = SimpleNamespace(NONE="none", SMALL="small", MID="mid", FULL="full")


def _make_native(rl, *, car_getter=None, started: bool = True):
  ui_state = SimpleNamespace(
    started=started,
    started_frame=1,
    sm=object(),
    projection_read_only=True,
    _offroad_transition_callbacks=[],
    is_onroad=lambda: started,
  )
  return SimpleNamespace(
    rl=rl,
    ui_state=ui_state,
    font_role=FONT_ROLES,
    alert_size=ALERT_SIZES,
    display_message=lambda _sm, name, _now_ns, after_frame=0: (car_getter() if name == "carState" and car_getter else None),
  )


def _tap(handler, x: float, y: float) -> bool:
  d = handler("down", x, y)
  u = handler("up", x, y)
  return bool(d or u)


def test_no_top_level_raylib_nb_or_fcntl_imports():
  kiapilot_dir = Path(__file__).resolve().parents[1]
  for name in ("hud.py", "parked_screens.py", "search_overlay.py", "controller.py"):
    tree = ast.parse((kiapilot_dir / name).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
      if isinstance(node, ast.Import):
        for alias in node.names:
          assert alias.name not in ("raylib_nb", "fcntl"), f"{name} imports {alias.name}"
      elif isinstance(node, ast.ImportFrom):
        assert node.module not in ("raylib_nb", "fcntl"), f"{name} imports from {node.module}"


def test_hud_proportions_on_2880x1080_and_scaling():
  layout = compute_hud_layout(2880, 1080, nav_active=True, map_opacity=0.85)
  # Top-center speed pill: centered horizontally, ~2.2% top margin
  tx, ty, tw, th = layout.top_speed_rect
  assert pytest.approx(tx + tw / 2.0, abs=1.0) == 1440.0
  assert pytest.approx(ty, abs=1.0) == 1080 * 0.022

  # Slim half-height bottom HUD pill: ~8.6% height (~92.88px), ~1.8% bottom margin, ~1.2% side margins
  bx, by, bw, bh = layout.bottom_pill_rect
  assert pytest.approx(bh, abs=1.0) == 1080 * 0.086
  assert pytest.approx(bx, abs=1.0) == 2880 * 0.012
  assert pytest.approx(2880 - (bx + bw), abs=1.0) == 2880 * 0.012
  assert pytest.approx(1080 - (by + bh), abs=1.0) == 1080 * 0.018

  # Left-quarter map overlay: ~24.5% width and opacity clamped to <= 0.50
  mx, my, mw, mh = layout.map_rect
  assert pytest.approx(mw / 2880.0, abs=0.005) == 0.245
  assert layout.map_opacity == 0.50
  assert clamp_map_opacity(0.95) == 0.50
  assert clamp_map_opacity(0.35) == 0.35
  assert layout.end_nav_rect is not None

  # Proportional scaling to 1920x720
  scaled = compute_hud_layout(1920, 720, nav_active=False)
  assert pytest.approx(scaled.bottom_pill_rect[3] / 720.0, abs=0.002) == 0.086
  assert pytest.approx(scaled.map_rect[2] / 1920.0, abs=0.005) == 0.245
  assert scaled.end_nav_rect is None


def test_mutcd_limit_superscript_and_max_speed_and_center_slot():
  assert format_speed_limit_override(5) == "+5"
  assert format_speed_limit_override(-5) == "-5"
  assert format_speed_limit_override(0) is None
  assert format_speed_limit_override(None) is None

  # Dynamic center slot priority: slowdown (amber) > traffic > road name
  assert format_center_slot("US 41", "Curve ahead", 7) == ("Curve ahead", "amber")
  assert format_center_slot("US 41", "", 6) == ("Traffic 6 min", "traffic")
  assert format_center_slot("US 41", "", 0) == ("US 41", "normal")
  assert format_center_slot("US 41", None, None) == ("US 41", "normal")

  # Render HUD and verify MUTCD LIMIT, superscript +5, MAX 70, and KIAPILOT mark appear
  rl = FakeRL()
  fonts = FakeFonts()
  hud = KiaPilotHud(2880, 1080)
  hud.render(
    rl,
    fonts,
    FONT_ROLES,
    HudData(
      speed_mph=68,
      speed_limit_mph=65,
      speed_limit_override_mph=5,
      max_speed_mph=70,
      road_name="US 41",
      lateral_engaged=True,
      longitudinal_engaged=True,
    ),
  )
  assert "68" in fonts.texts
  assert "MPH" in fonts.texts
  assert "LIMIT" in fonts.texts
  assert "65" in fonts.texts
  assert "+5" in fonts.texts
  assert "MAX" in fonts.texts
  assert "70" in fonts.texts
  assert "US 41" in fonts.texts
  assert "KIAPILOT" in fonts.texts

  # Zero override hides superscript
  fonts2 = FakeFonts()
  hud.render(
    rl,
    fonts2,
    FONT_ROLES,
    HudData(speed_mph=55, speed_limit_mph=55, speed_limit_override_mph=0, max_speed_mph=55),
  )
  assert "+0" not in fonts2.texts
  assert "0" not in fonts2.texts


def test_close_only_lead_gap():
  assert format_lead_gap(1.4) == "1.4 s"
  assert format_lead_gap(0.5) == "0.5 s"
  assert format_lead_gap(1.99) == "2.0 s"
  assert format_lead_gap(2.0) is None
  assert format_lead_gap(3.2) is None
  assert format_lead_gap(0.0) is None
  assert format_lead_gap(-0.5) is None
  assert format_lead_gap(None) is None

  rl = FakeRL()
  fonts_close = FakeFonts()
  hud = KiaPilotHud(2880, 1080)
  hud.render(rl, fonts_close, FONT_ROLES, HudData(speed_mph=62, lead_gap_s=1.4))
  assert "1.4 s" in fonts_close.texts

  fonts_far = FakeFonts()
  hud.render(rl, fonts_far, FONT_ROLES, HudData(speed_mph=62, lead_gap_s=2.4))
  assert not any(t.endswith(" s") for t in fonts_far.texts)


def test_traffic_as_route_colors_blue_fallback_and_offroute_suppression():
  pts = [(100.0 + i * 20.0, 300.0) for i in range(6)]
  intervals = (
    TrafficInterval(0, 2, "NORMAL"),
    TrafficInterval(2, 4, "SLOW"),
    TrafficInterval(4, 5, "TRAFFIC_JAM"),
  )
  rl = FakeRL()
  info = render_traffic_route(rl, pts, intervals, has_active_route=True)
  assert info["show_offroute_traffic"] is False
  assert [s.color for s in info["segments"]] == [ROUTE_COLOR_NORMAL, ROUTE_COLOR_SLOW, ROUTE_COLOR_JAM]
  line_colors = [c[4] for c in rl.calls if c[0] == "line"]
  assert line_colors == [
    ROUTE_COLOR_NORMAL,
    ROUTE_COLOR_NORMAL,
    ROUTE_COLOR_SLOW,
    ROUTE_COLOR_SLOW,
    ROUTE_COLOR_JAM,
  ]

  # Empty traffic -> blue fallback and off-route traffic shown when not navigating
  rl_fb = FakeRL()
  fb_info = render_traffic_route(rl_fb, pts, (), has_active_route=False)
  assert fb_info["show_offroute_traffic"] is True
  assert len(fb_info["segments"]) == 1
  assert fb_info["segments"][0].color == ROUTE_COLOR_FALLBACK
  assert all(c[4] == ROUTE_COLOR_FALLBACK for c in rl_fb.calls if c[0] == "line")


def test_time_of_day_scenes_and_ev6_home_shortcuts(tmp_path):
  assert select_time_of_day(5) == "sunrise"
  assert select_time_of_day(7) == "sunrise"
  assert select_time_of_day(8) == "day"
  assert select_time_of_day(16) == "day"
  assert select_time_of_day(17) == "sunset"
  assert select_time_of_day(19) == "sunset"
  assert select_time_of_day(20) == "night"
  assert select_time_of_day(23) == "night"
  assert select_time_of_day(0) == "night"
  assert select_time_of_day(4) == "night"
  assert select_time_of_day(29) == "sunrise"  # modulo 24

  for tod in ("sunrise", "day", "sunset", "night"):
    pal = scene_palette(tod)
    assert len(pal.sky_top) == 4 and len(pal.sky_bottom) == 4
    assert len(pal.horizon_glow) == 4 and len(pal.road_tint) == 4

  # EV6 Yacht Blue asset exists and loads lazily via load_image/load_texture_from_image
  assert EV6_REAR_ASSET.exists()
  rl = FakeRL()
  fonts = FakeFonts()
  screens = ParkedScreens(2880, 1080)
  store = KiaPilotStore(tmp_path)
  tracker = TripTracker(store)
  snap = tracker.update(started=False, car=None, engaged=False, mode_label=None, alert_active=False, now_mono_ns=1_000, now_epoch_s=1_700_000_000.0)
  hits = screens.render_home(rl, fonts, FONT_ROLES, snap, local_hour=18, weather_text="76°F Clear")
  assert screens.last_tod == "sunset"
  assert set(hits.keys()) == {"nav_home", "nav_work", "nav_search"}
  assert len(rl.loaded_images) == 1
  assert len(rl.unloaded_images) == 1
  assert any(c[0] == "tex_pro" for c in rl.calls)
  assert "76°F Clear" in fonts.texts
  screens.unload(rl)
  assert len(rl.unloaded_textures) == 1

  # Graceful fallback when image load fails
  rl_fail = FakeRL(fail_image=True)
  screens_fail = ParkedScreens(2880, 1080)
  screens_fail.render_home(rl_fail, FakeFonts(), FONT_ROLES, snap, local_hour=10)
  assert not any(c[0] == "tex_pro" for c in rl_fail.calls)


def test_parked_recap_countdown_weekly_bars_and_tap_to_jump(tmp_path):
  assert countdown_progress(10.0) == 1.0
  assert countdown_progress(5.0) == 0.5
  assert countdown_progress(0.0) == 0.0
  assert countdown_progress(-2.0) == 0.0

  now_epoch = 1_735_000_000.0
  recap = TripRecap(
    started_at_s=now_epoch - 600,
    ended_at_s=now_epoch,
    duration_s=600.0,
    distance_m=6437.376,  # 4.0 miles
    engaged_ratio=0.88,
    avg_speed_mps=10.7,
    max_speed_mps=25.0,
    smoothness_score=92,
    hard_brake_count=1,
    braking_curve=(0.1, 0.2, 0.85, 0.3, 0.1),
    personal_best=95,
  )
  store = KiaPilotStore(tmp_path)
  persisted = store.record_trip(recap, now_epoch_s=now_epoch)
  weekly = build_weekly_summary(persisted.trips, now_epoch, personal_best=persisted.personal_best)

  # Simulate controller driving -> parked -> recap -> tap countdown to jump immediately to Home
  parked_car = SimpleNamespace(canValid=True, gearShifter="park", vEgo=0.0, aEgo=0.0, cruiseState=SimpleNamespace(enabled=False, speed=0.0))
  drive_car = SimpleNamespace(canValid=True, gearShifter="drive", vEgo=20.0, aEgo=0.0, cruiseState=SimpleNamespace(enabled=True, speed=22.0))
  car_ref = [drive_car]
  rl = FakeRL()
  fonts = FakeFonts()
  native = _make_native(rl, car_getter=lambda: car_ref[0])
  ctrl = KiaPilotController(native, fonts, width=2880, height=1080, store=store, enabled=True)

  no_alert = SimpleNamespace(size=ALERT_SIZES.NONE, critical=False)
  state = SimpleNamespace(engaged=True, speed_limit=None, road_name="I-75")

  # Drive 25s at 20 m/s = 500m (> MIN_RECAP_DISTANCE_M)
  t_ns = 1_000_000_000
  assert ctrl.render_onroad(state, real_alert=no_alert, now_ns=t_ns, now_epoch_s=now_epoch) is False
  t_ns += 25_000_000_000
  assert ctrl.render_onroad(state, real_alert=no_alert, now_ns=t_ns, now_epoch_s=now_epoch + 25.0) is False

  # Shift into Park -> Recap screen replaces onroad with 10s countdown
  car_ref[0] = parked_car
  t_ns += 1_000_000_000
  assert ctrl.render_onroad(state, real_alert=no_alert, now_ns=t_ns, now_epoch_s=now_epoch + 26.0) is True
  assert ctrl.last_snapshot is not None
  assert ctrl.last_snapshot.screen == "recap"
  assert ctrl.last_snapshot.recap_countdown_s == pytest.approx(RECAP_COUNTDOWN_S)
  assert len(ctrl.last_snapshot.weekly.days) == 7
  assert any("Home in 10s" in t for t in fonts.texts)
  assert any("Weekly driving summary" in t for t in fonts.texts)

  # Tap countdown pill -> immediately dismisses recap to Home
  dismiss_rect = next(r for r in ctrl.parked_screens.hit_rects if r.action == "dismiss_recap")
  assert _tap(ctrl.handle_touch, dismiss_rect.x + 10, dismiss_rect.y + 10) is True
  assert ctrl.last_snapshot.screen == "home"
  ctrl.close()


def test_search_overlay_keyboard_autocomplete_and_both_entry_points(tmp_path):
  candidates = [
    PlaceCandidate(place_id="p1", title="Venice Beach", subtitle="Venice, FL", latitude=27.0998, longitude=-82.4543),
    PlaceCandidate(place_id="p2", title="Venice Pier", subtitle="Harbor Dr S", latitude=27.0710, longitude=-82.4530),
  ]
  fake_clock = [0.0]

  worker = PlacesSearchWorker(
    search_fn=lambda q, tok: candidates,
    resolve_fn=None,
    debounce_s=0.4,
    clock=lambda: fake_clock[0],
  )
  selected: list[SavedPlace] = []
  try:
    overlay = SearchOverlay(2880, 1080, worker=worker, on_select_destination=selected.append)
    overlay.open()
    rl = FakeRL()
    fonts = FakeFonts()
    overlay.render(rl, fonts, FONT_ROLES)

    def tap_action(action: str):
      rect = next(r for r in overlay._hit_rects if r.action == action)
      assert _tap(overlay.handle_touch, rect.x + 5, rect.y + 5) is True

    # Type "VEN" + extra "X" then Backspace -> "VEN"
    for act in ("key:V", "key:E", "key:N", "key:X", "key:BACKSPACE"):
      tap_action(act)
    assert overlay.query == "VEN"

    # Advance debounce clock and wait briefly for background worker
    fake_clock[0] += 0.5
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
      snap = worker.poll()
      if snap.status == "ready" and len(snap.results) == 2:
        break
      time.sleep(0.01)

    overlay.render(rl, fonts, FONT_ROLES)
    assert any(r.action == "result:0" for r in overlay._hit_rects)

    # Clear & re-type to verify CLEAR button
    tap_action("key:CLEAR")
    assert overlay.query == ""
    for act in ("key:V", "key:E", "key:N"):
      tap_action(act)
    fake_clock[0] += 0.5
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
      snap = worker.poll()
      if snap.status == "ready" and len(snap.results) == 2:
        break
      time.sleep(0.01)
    overlay.render(rl, fonts, FONT_ROLES)

    # Tap first autocomplete result -> resolves & triggers callback & closes overlay
    tap_action("result:0")
    assert overlay.is_open is False
    assert len(selected) == 1
    assert selected[0].label == "Venice Beach"
    assert selected[0].latitude == pytest.approx(27.0998)

    # Test Close button
    overlay.open()
    overlay.render(rl, fonts, FONT_ROLES)
    tap_action("action:CLOSE")
    assert overlay.is_open is False
  finally:
    worker.close()

  # Verify Search button opens overlay from BOTH Onroad HUD and Parked EV6 Home
  rl = FakeRL()
  fonts = FakeFonts()
  drive_car = SimpleNamespace(canValid=True, gearShifter="drive", vEgo=15.0, aEgo=0.0, cruiseState=SimpleNamespace(enabled=True, speed=20.0))
  park_car = SimpleNamespace(canValid=True, gearShifter="park", vEgo=0.0, aEgo=0.0, cruiseState=SimpleNamespace(enabled=False, speed=0.0))
  car_ref = [drive_car]
  native = _make_native(rl, car_getter=lambda: car_ref[0])
  ctrl = KiaPilotController(native, fonts, width=2880, height=1080, store=KiaPilotStore(tmp_path), enabled=True)
  no_alert = SimpleNamespace(size=ALERT_SIZES.NONE, critical=False)
  state = SimpleNamespace(engaged=True, speed_limit=None, road_name="US 41")

  # 1) Onroad -> tap Search
  ctrl.render_onroad(state, real_alert=no_alert, now_ns=1_000_000_000, now_epoch_s=1_735_000_000.0)
  onroad_search = next(r for r in ctrl.hud.hit_rects if r.action == "nav_search")
  assert _tap(ctrl.handle_touch, onroad_search.x + 10, onroad_search.y + 10) is True
  assert ctrl.search_overlay.is_open is True
  ctrl.search_overlay.close()

  # 2) Parked Home -> tap Search
  car_ref[0] = park_car
  ctrl.render_onroad(state, real_alert=no_alert, now_ns=2_000_000_000, now_epoch_s=1_735_000_001.0)
  home_search = next(r for r in ctrl.parked_screens.hit_rects if r.action == "nav_search")
  assert _tap(ctrl.handle_touch, home_search.x + 10, home_search.y + 10) is True
  assert ctrl.search_overlay.is_open is True
  ctrl.close()


def test_bastion_safety_invariants_alert_non_occlusion_exit_priority_and_park_exit(tmp_path):
  park_car = SimpleNamespace(canValid=True, gearShifter="park", vEgo=0.0, aEgo=0.0, cruiseState=SimpleNamespace(enabled=False, speed=0.0))
  drive_car = SimpleNamespace(canValid=True, gearShifter="drive", vEgo=12.0, aEgo=0.0, cruiseState=SimpleNamespace(enabled=False, speed=0.0))
  car_ref = [park_car]
  rl = FakeRL()
  fonts = FakeFonts()
  native = _make_native(rl, car_getter=lambda: car_ref[0])
  ctrl = KiaPilotController(native, fonts, width=2880, height=1080, store=KiaPilotStore(tmp_path), enabled=True)

  no_alert = SimpleNamespace(size=ALERT_SIZES.NONE, critical=False)
  critical_alert = SimpleNamespace(size=ALERT_SIZES.FULL, critical=True)
  state = SimpleNamespace(engaged=False, speed_limit=None, road_name="US 41")

  # Open search keyboard while parked
  assert ctrl.render_onroad(state, real_alert=no_alert, now_ns=1_000_000_000, now_epoch_s=1_735_000_000.0) is True
  ctrl.search_overlay.open()
  assert ctrl.search_overlay.is_open is True

  # Critical alert fires -> MUST suppress ALL overlays, close keyboard, cancel touch, return False
  rl.calls.clear()
  fonts.drawn.clear()
  assert ctrl.render_onroad(state, real_alert=critical_alert, now_ns=2_000_000_000, now_epoch_s=1_735_000_001.0) is False
  assert ctrl.search_overlay.is_open is False
  assert rl.calls == []
  assert fonts.drawn == []
  assert ctrl.handle_touch("down", 100.0, 100.0) is False

  # Shift out of Park -> snaps immediately back to Onroad HUD
  car_ref[0] = drive_car
  assert ctrl.render_onroad(state, real_alert=no_alert, now_ns=3_000_000_000, now_epoch_s=1_735_000_002.0) is False
  assert ctrl.last_snapshot is not None
  assert ctrl.last_snapshot.parked is False
  assert ctrl.last_snapshot.screen == "onroad"

  # Disabled controller (KIAPILOT_UI=0) draws nothing and handles no touches
  rl_off = FakeRL()
  ctrl_off = KiaPilotController(_make_native(rl_off, car_getter=lambda: drive_car), FakeFonts(), width=2880, height=1080, store=KiaPilotStore(tmp_path), enabled=False)
  assert ctrl_off.render_onroad(state, real_alert=no_alert, now_ns=4_000_000_000, now_epoch_s=1_735_000_003.0) is False
  assert rl_off.calls == []
  assert ctrl_off.handle_touch("down", 10.0, 10.0) is False
  ctrl.close()
  ctrl_off.close()


def test_projection_exit_touch_always_wins_over_kiapilot(tmp_path):
  """Verify ProjectionOnroad.handle_touches checks exit.touch BEFORE kiapilot and cancels kiapilot touch."""
  proj_path = Path(__file__).resolve().parents[2] / "projection_onroad.py"
  source = proj_path.read_text(encoding="utf-8")
  tree = ast.parse(source)
  handle_touches = None
  for node in ast.walk(tree):
    if isinstance(node, ast.FunctionDef) and node.name == "handle_touches":
      handle_touches = node
      break
  assert handle_touches is not None

  src_segment = ast.get_source_segment(source, handle_touches) or ""
  exit_idx = src_segment.find("self.exit.touch(")
  cancel_idx = src_segment.find("self.kiapilot.cancel_touch()")
  kia_idx = src_segment.find("self.kiapilot.handle_touch(")
  assert 0 <= exit_idx < cancel_idx < kia_idx, (
    f"Expected self.exit.touch -> self.kiapilot.cancel_touch -> self.kiapilot.handle_touch, got {(exit_idx, cancel_idx, kia_idx)}"
  )

  # Runtime check on KiaPilotController.cancel_touch clearing active press & keyboard touch
  rl = FakeRL()
  fonts = FakeFonts()
  drive_car = SimpleNamespace(canValid=True, gearShifter="drive", vEgo=10.0, aEgo=0.0, cruiseState=SimpleNamespace(enabled=False, speed=0.0))
  ctrl = KiaPilotController(_make_native(rl, car_getter=lambda: drive_car), fonts, width=2880, height=1080, store=KiaPilotStore(tmp_path), enabled=True)
  ctrl.render_onroad(SimpleNamespace(engaged=False, speed_limit=None, road_name=""), real_alert=SimpleNamespace(size=ALERT_SIZES.NONE, critical=False), now_ns=1_000_000_000, now_epoch_s=1_735_000_000.0)
  search_btn = next(r for r in ctrl.hud.hit_rects if r.action == "nav_search")
  assert ctrl.handle_touch("down", search_btn.x + 5, search_btn.y + 5) is True
  ctrl.cancel_touch()
  assert ctrl._pressed is None
  ctrl.close()
