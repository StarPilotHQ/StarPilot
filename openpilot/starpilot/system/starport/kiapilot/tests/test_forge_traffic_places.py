"""Unit tests for KiaPilot traffic-as-route coloring, interval remapping, and PlacesSearchWorker."""

from __future__ import annotations

import threading
import time
import uuid

import pytest

from openpilot.starpilot.system.starport.kiapilot.state import SavedPlace
from openpilot.starpilot.system.starport.kiapilot.traffic_route import (
  ROUTE_COLOR_FALLBACK,
  ROUTE_COLOR_JAM,
  ROUTE_COLOR_NORMAL,
  ROUTE_COLOR_SLOW,
  PlaceCandidate,
  PlacesSearchWorker,
  TrafficInterval,
  build_traffic_segments,
  remap_intervals,
  sanitize_search_query,
  should_show_offroute_traffic_layer,
  summarize_traffic,
  traffic_color_for_speed,
)


def _wait_for(predicate, timeout_s: float = 2.0) -> bool:
  deadline = time.monotonic() + timeout_s
  while time.monotonic() < deadline:
    if predicate():
      return True
    time.sleep(0.005)
  return False


# ---------------------------------------------------------------------------
# Traffic layer, colors, remapping, segmentation, and summary
# ---------------------------------------------------------------------------

def test_offroute_traffic_layer_and_colors():
  assert should_show_offroute_traffic_layer(has_active_route=True) is False
  assert should_show_offroute_traffic_layer(has_active_route=False) is True

  assert traffic_color_for_speed("NORMAL") == ROUTE_COLOR_NORMAL
  assert traffic_color_for_speed("SLOW") == ROUTE_COLOR_SLOW
  assert traffic_color_for_speed("TRAFFIC_JAM") == ROUTE_COLOR_JAM
  assert traffic_color_for_speed("UNKNOWN") == ROUTE_COLOR_FALLBACK
  assert traffic_color_for_speed(None) == ROUTE_COLOR_FALLBACK
  assert traffic_color_for_speed("BOGUS") == ROUTE_COLOR_FALLBACK


def test_remap_intervals_unthinned_and_thinned():
  raw = [
    {"startPolylinePointIndex": 0, "endPolylinePointIndex": 50, "speed": "NORMAL"},
    {"startPolylinePointIndex": 50, "endPolylinePointIndex": 80, "speed": "SLOW"},
    {"startPolylinePointIndex": 80, "endPolylinePointIndex": 99, "speed": "TRAFFIC_JAM"},
    # Invalid entries that must be dropped cleanly
    {"startPolylinePointIndex": 10, "endPolylinePointIndex": 10, "speed": "NORMAL"},
    {"startPolylinePointIndex": 20, "endPolylinePointIndex": 5, "speed": "SLOW"},
    {"startPolylinePointIndex": True, "endPolylinePointIndex": 10, "speed": "NORMAL"},
    {"startPolylinePointIndex": 0, "endPolylinePointIndex": "10", "speed": "NORMAL"},
  ]
  unthinned = remap_intervals(raw, 100, limit=2000)
  assert unthinned == (
    TrafficInterval(0, 50, "NORMAL"),
    TrafficInterval(50, 80, "SLOW"),
    TrafficInterval(80, 99, "TRAFFIC_JAM"),
  )

  # Thinned route: 4001 points -> limit 2000 -> stride = ceil(4000 / 1999) = 3
  # kept indices: 0, 3, 6, ..., 3999, 4000 -> thinned_count = 1335 (last idx = 1334)
  raw_long = [
    {"startPolylinePointIndex": 0, "endPolylinePointIndex": 1500, "speed": "NORMAL"},
    {"startPolylinePointIndex": 1500, "endPolylinePointIndex": 4000, "speed": "TRAFFIC_JAM"},
  ]
  thinned = remap_intervals(raw_long, 4001, limit=2000)
  assert len(thinned) == 2
  assert thinned[0] == TrafficInterval(0, 500, "NORMAL")
  assert thinned[1].start_idx == 500
  assert thinned[1].end_idx == 1334
  assert thinned[1].speed == "TRAFFIC_JAM"


def test_build_traffic_segments_gaps_and_fallback():
  assert build_traffic_segments(1, []) == ()

  fallback = build_traffic_segments(10, [])
  assert len(fallback) == 1
  assert fallback[0].start_idx == 0 and fallback[0].end_idx == 9
  assert fallback[0].speed == "UNKNOWN" and fallback[0].color == ROUTE_COLOR_FALLBACK

  # Leading gap, middle gap, trailing gap, plus adjacent merge
  intervals = [
    TrafficInterval(2, 4, "NORMAL"),
    TrafficInterval(4, 6, "NORMAL"),
    TrafficInterval(8, 9, "TRAFFIC_JAM"),
  ]
  segs = build_traffic_segments(11, intervals)
  assert [(s.start_idx, s.end_idx, s.speed, s.color) for s in segs] == [
    (0, 2, "UNKNOWN", ROUTE_COLOR_FALLBACK),
    (2, 6, "NORMAL", ROUTE_COLOR_NORMAL),
    (6, 8, "UNKNOWN", ROUTE_COLOR_FALLBACK),
    (8, 9, "TRAFFIC_JAM", ROUTE_COLOR_JAM),
    (9, 10, "UNKNOWN", ROUTE_COLOR_FALLBACK),
  ]


def test_summarize_traffic_ratios():
  coords = [[0.0, float(i)] for i in range(11)]  # 10 spans
  summary_empty = summarize_traffic(coords, [])
  assert summary_empty.has_live_traffic is False
  assert summary_empty.normal_ratio == 0.0

  intervals = [
    TrafficInterval(0, 5, "NORMAL"),
    TrafficInterval(5, 8, "SLOW"),
    TrafficInterval(8, 10, "TRAFFIC_JAM"),
  ]
  summary = summarize_traffic(coords, intervals)
  assert summary.has_live_traffic is True
  assert summary.normal_ratio == pytest.approx(0.5)
  assert summary.slow_ratio == pytest.approx(0.3)
  assert summary.jam_ratio == pytest.approx(0.2)


# ---------------------------------------------------------------------------
# sanitize_search_query & PlacesSearchWorker
# ---------------------------------------------------------------------------

def test_sanitize_search_query():
  assert sanitize_search_query("  hello\x00\x07world\x7f\n  ") == "helloworld"
  assert sanitize_search_query("a" * 200, max_len=128) == "a" * 128
  assert sanitize_search_query("  ") == ""


def test_places_worker_debounce_min_chars_dedup_and_session_token():
  now = [100.0]
  calls: list[tuple[str, str]] = []

  def search_fn(query: str, token: str):
    calls.append((query, token))
    return [PlaceCandidate("pid1", f"Result for {query}", "Louisville, KY", 38.25, -85.75)]

  worker = PlacesSearchWorker(search_fn, debounce_s=0.1, min_chars=1, clock=lambda: now[0])
  try:
    # Enforces minimums: debounce >= 0.4, min_chars >= 3
    assert worker.debounce_s >= 0.4
    assert worker.min_chars >= 3

    # Short query (< 3 chars) stays idle, never fires
    worker.set_query("ab")
    assert worker.poll().status == "idle"
    now[0] += 1.0
    time.sleep(0.03)
    assert calls == []

    # Valid query debounces until 0.4s elapsed
    worker.set_query("coffee")
    assert worker.poll().status == "debouncing"
    now[0] += 0.2
    time.sleep(0.03)
    assert calls == []

    now[0] += 0.25
    assert _wait_for(lambda: worker.poll().status == "ready")
    assert len(calls) == 1
    first_token = calls[0][1]
    assert uuid.UUID(first_token).version == 4
    assert worker.poll().results[0].title == "Result for coffee"

    # Duplicate consecutive query is suppressed
    worker.set_query("coffee")
    now[0] += 1.0
    time.sleep(0.03)
    assert len(calls) == 1

    # Next keystroke in same session reuses the same UUIDv4 token
    worker.set_query("coffee shop")
    now[0] += 0.5
    assert _wait_for(lambda: len(calls) == 2 and worker.poll().status == "ready")
    assert calls[1][1] == first_token

    # clear() rotates the session token
    worker.clear()
    assert worker.poll().status == "idle"
    assert worker.session_token != first_token
  finally:
    worker.close()


def test_places_worker_stale_response_discarded_and_cap_enforced():
  now = [0.0]
  gate = threading.Event()
  started_first = threading.Event()

  def search_fn(query: str, token: str):
    if query == "first":
      started_first.set()
      gate.wait(timeout=2.0)
      return [PlaceCandidate("p_old", "Stale", "Old")]
    return [PlaceCandidate("p_new", f"Fresh {query}", "New")]

  worker = PlacesSearchWorker(search_fn, max_calls=2, clock=lambda: now[0])
  try:
    worker.set_query("first")
    now[0] += 0.5
    assert started_first.wait(timeout=1.0)

    # While "first" is blocked in flight, user types "second"
    worker.set_query("second")
    now[0] += 0.5
    # Release "first" — its stale response must be discarded, then "second" runs
    gate.set()
    assert _wait_for(lambda: worker.poll().status == "ready" and worker.poll().query == "second")
    snap = worker.poll()
    assert snap.results[0].place_id == "p_new"
    assert snap.calls_used == 2

    # Third call hits max_calls=2 cap
    worker.set_query("third")
    now[0] += 0.5
    assert _wait_for(lambda: worker.poll().status == "capped")
    assert worker.poll().calls_used == 2
  finally:
    worker.close()


def test_places_worker_resolve_and_error_handling():
  now = [0.0]
  resolve_tokens: list[str] = []

  def search_fn(query: str, token: str):
    if query == "boom":
      raise RuntimeError("secret-api-key-should-not-leak")
    return [PlaceCandidate("p42", "EV Charger", "Downtown")]

  def resolve_fn(candidate: PlaceCandidate, token: str):
    resolve_tokens.append(token)
    return SavedPlace(candidate.place_id, candidate.title, candidate.subtitle, 38.2527, -85.7585, 1234.0)

  worker = PlacesSearchWorker(search_fn, resolve_fn=resolve_fn, max_calls=5, clock=lambda: now[0])
  try:
    initial_token = worker.session_token
    worker.set_query("charger")
    now[0] += 0.5
    assert _wait_for(lambda: worker.poll().status == "ready")
    cand = worker.poll().results[0]

    worker.request_resolve(cand)
    assert _wait_for(lambda: worker.take_resolved() is not None or False)
    # Wait properly without consuming twice
    worker.request_resolve(cand)
    resolved = None
    for _ in range(100):
      resolved = worker.take_resolved()
      if resolved is not None:
        break
      time.sleep(0.01)
    assert resolved is not None
    assert resolved.place_id == "p42"
    assert resolve_tokens[0] == initial_token
    assert worker.session_token != initial_token

    # Error handling does not crash or leak exception message
    worker.set_query("boom")
    now[0] += 0.5
    assert _wait_for(lambda: worker.poll().status == "error")
    assert "secret-api-key" not in (worker.poll().error or "")
  finally:
    worker.close()
