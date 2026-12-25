"""Unit tests for the KiaPilot 8:3 EV6 StarPort custom UI."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

from openpilot.starpilot.system.starport.kiapilot import EV6_REAR_ASSET, kiapilot_ui_enabled
from openpilot.starpilot.system.starport.kiapilot.destination_search import DestinationSearchOverlay
from openpilot.starpilot.system.starport.kiapilot.drive_tracker import KiaPilotDriveTracker, PARKED_RECAP_SECONDS
from openpilot.starpilot.system.starport.kiapilot.hud import (
  build_bottom_pill_data,
  compute_left_quarter_rects,
  is_vehicle_parked,
)
from openpilot.starpilot.system.starport.kiapilot.scenes import scene_for_hour
from openpilot.starpilot.system.starport.kiapilot.traffic_route import (
  ROUTE_BLUE_FALLBACK,
  TRAFFIC_AMBER,
  TRAFFIC_GREEN,
  TRAFFIC_RED,
  build_traffic_segments,
  color_for_delay_ratio,
  should_show_tile_traffic,
)


def test_ev6_yacht_blue_asset_bundled():
  assert EV6_REAR_ASSET.exists()
  assert EV6_REAR_ASSET.stat().st_size > 10_000


def test_kiapilot_flag_default_and_env_override(monkeypatch):
  monkeypatch.delenv("KIAPILOT_UI", raising=False)
  assert kiapilot_ui_enabled() is True
  monkeypatch.setenv("KIAPILOT_UI", "0")
  assert kiapilot_ui_enabled() is False


def test_time_of_day_scenes():
  assert scene_for_hour(6).name == "Sunrise"
  assert scene_for_hour(13).name == "Day"
  assert scene_for_hour(18).name == "Sunset"
  assert scene_for_hour(22).name == "Night"
  assert scene_for_hour(2).name == "Night"


def test_parked_detection_on_gear_shifter():
  park = "park"
  assert is_vehicle_parked(ui_started=False, car_state=None, park_gear_value=park) is True
  assert is_vehicle_parked(ui_started=True, car_state=SimpleNamespace(gearShifter="park", vEgo=0.0), park_gear_value=park) is True
  assert is_vehicle_parked(ui_started=True, car_state=SimpleNamespace(gearShifter="drive", vEgo=0.0), park_gear_value=park) is False
  assert is_vehicle_parked(ui_started=True, car_state=SimpleNamespace(gearShifter="park", vEgo=3.0), park_gear_value=park) is False


def test_drive_tracker_recap_weekly_summary_and_10s_countdown(tmp_path):
  now = [1000.0]
  today = date(2026, 12, 24)
  tracker = KiaPilotDriveTracker(tmp_path / "weekly.json", clock=lambda: now[0], today_fn=lambda: today)

  # Fresh startup in Park goes straight to EV6 Home (no recap).
  assert tracker.update(is_parked=True, v_ego=0.0, a_ego=0.0, engaged=False) == "home"

  # Drive ~1.0 mile (~1610m) at 20 m/s over 85 seconds with 1 hard brake.
  assert tracker.update(is_parked=False, v_ego=20.0, a_ego=0.0, engaged=True) == "onroad"
  for step in range(1, 86):
    now[0] += 1.0
    accel = -3.6 if step == 40 else 0.0
    assert tracker.update(is_parked=False, v_ego=20.0, a_ego=accel, engaged=True) == "onroad"

  # Shift into Park -> triggers Recap with 10s countdown!
  now[0] += 1.0
  assert tracker.update(is_parked=True, v_ego=0.0, a_ego=0.0, engaged=False) == "recap"
  assert tracker.last_recap is not None
  assert tracker.last_recap.miles >= 1.0
  assert tracker.last_recap.hard_brakes == 1
  assert 9.0 <= tracker.recap_seconds_remaining() <= PARKED_RECAP_SECONDS

  # Weekly summary has 7 days and records today's miles.
  weekly = tracker.weekly_summary()
  assert len(weekly.days) == 7
  assert weekly.days[-1].is_today is True
  assert weekly.days[-1].miles >= 1.0
  assert weekly.engaged_pct >= 95

  # After 5 seconds, still in recap.
  now[0] += 5.0
  assert tracker.update(is_parked=True, v_ego=0.0, a_ego=0.0, engaged=False) == "recap"
  assert 4.5 <= tracker.recap_seconds_remaining() <= 5.5

  # After 10 seconds total, auto-transitions to EV6 Home!
  now[0] += 5.5
  assert tracker.update(is_parked=True, v_ego=0.0, a_ego=0.0, engaged=False) == "home"
  assert tracker.recap_seconds_remaining() == 0.0

  # Persistence check: reloading from disk preserves today's weekly summary.
  reloaded = KiaPilotDriveTracker(tmp_path / "weekly.json", clock=lambda: now[0], today_fn=lambda: today)
  assert reloaded.weekly_summary().total_miles == weekly.total_miles


def test_traffic_as_route_and_blue_fallback():
  assert should_show_tile_traffic(navigation_active=False) is True
  assert should_show_tile_traffic(navigation_active=True) is False

  # Explicit traffic intervals with uncovered tail -> blue fallback on tail.
  segs = build_traffic_segments(
    20,
    intervals=[
      {"startPolylinePointIndex": 0, "endPolylinePointIndex": 5, "speed": "NORMAL"},
      {"startPolylinePointIndex": 5, "endPolylinePointIndex": 10, "speed": "SLOW"},
      {"startPolylinePointIndex": 10, "endPolylinePointIndex": 14, "speed": "TRAFFIC_JAM"},
    ],
  )
  assert [(s.start_idx, s.end_idx, s.color) for s in segs] == [
    (0, 5, TRAFFIC_GREEN),
    (5, 10, TRAFFIC_AMBER),
    (10, 14, TRAFFIC_RED),
    (14, 19, ROUTE_BLUE_FALLBACK),
  ]

  # No traffic info at all -> entire route is blue fallback.
  fallback_only = build_traffic_segments(10)
  assert len(fallback_only) == 1 and fallback_only[0].color == ROUTE_BLUE_FALLBACK

  # Zero-cost delay ratio helper
  assert color_for_delay_ratio(100, 100) == TRAFFIC_GREEN
  assert color_for_delay_ratio(130, 100) == TRAFFIC_AMBER
  assert color_for_delay_ratio(180, 100) == TRAFFIC_RED
  assert color_for_delay_ratio(None, 100) == ROUTE_BLUE_FALLBACK


def test_bottom_pill_offset_on_speed_limit_and_close_only_gap():
  # 68 mph current, 65 mph limit + 5 mph offset, 70 mph max, close lead at 1.4s
  mps = 1.0 / 2.23693629
  pill = build_bottom_pill_data(
    speed_mps=68 * mps,
    set_speed_mps=70 * mps,
    speed_limit_mps=65 * mps,
    speed_limit_offset_mps=5 * mps,
    road_name="US 41",
    lateral_engaged=True,
    longitudinal_engaged=True,
    lead_distance_m=68 * mps * 1.4,
  )
  assert pill.speed_mph == 68
  assert pill.limit_mph == 65
  assert pill.limit_offset_mph == 5
  assert pill.max_mph == 70
  assert pill.center_text == "US 41"
  assert pill.center_kind == "road"
  assert pill.lead_gap_s == 1.4

  # Far lead (>= 2.0s) hides gap; curve slowdown overrides road name in center slot
  pill_curve = build_bottom_pill_data(
    speed_mps=41 * mps,
    set_speed_mps=55 * mps,
    speed_limit_mps=55 * mps,
    road_name="US 41",
    slowdown_reason="Curve ahead",
    lead_distance_m=41 * mps * 2.8,
  )
  assert pill_curve.lead_gap_s is None
  assert pill_curve.center_text == "Curve ahead"
  assert pill_curve.center_kind == "curve"


def test_left_quarter_8_3_proportions():
  rects = compute_left_quarter_rects(2880, 1080, nav_active=True)
  _, _, map_w, map_h = rects["map"]
  # Left quarter width (~24.5% of 2880) and generous map height (>60% of 1080!)
  assert 680 <= map_w <= 740
  assert map_h >= 650


def test_destination_search_keyboard_and_selection():
  selected = []

  class FakeOwner:
    def read_routing(self):
      return {"revision": "r1", "recents": [], "favorites": [], "enabled": True, "token": "k"}

    def select(self, place, revision, auth):
      assert auth() is True
      selected.append((place, revision))

  overlay = DestinationSearchOverlay(
    owner_getter=lambda: FakeOwner(),
    key_getter=lambda: "fake-key",
    text_search_fn=lambda k, q, p: [{"name": q, "latitude": 27.04, "longitude": -82.23}],
  )
  overlay.open()
  rects = overlay.build_layout(2880, 1080)
  key_s = next(r for r in rects if r.action == "key:S")
  key_r = next(r for r in rects if r.action == "key:R")
  key_q = next(r for r in rects if r.action == "key:Q")
  assert overlay.handle_touch("up", key_s.x + 5, key_s.y + 5, 2880, 1080) is True
  assert overlay.handle_touch("up", key_r.x + 5, key_r.y + 5, 2880, 1080) is True
  assert overlay.handle_touch("up", key_q.x + 5, key_q.y + 5, 2880, 1080) is True
  assert overlay.query == "SRQ"

  # Direct pick of a place with coordinates selects via NavigationOwner and closes overlay
  overlay._pick_result({"name": "Venice Pier", "latitude": 27.07, "longitude": -82.45})
  assert overlay.is_open is False
  assert len(selected) == 1 and selected[0][0]["name"] == "Venice Pier"
  overlay.close_resources()
