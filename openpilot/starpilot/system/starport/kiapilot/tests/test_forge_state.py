"""Unit tests for KiaPilot backend state, trip tracking, weekly summaries, and persistence."""

from __future__ import annotations

import enum
import json
import math
from types import SimpleNamespace

import pytest

from openpilot.starpilot.system.starport.kiapilot.state import (
  MAX_FILE_BYTES,
  MAX_STORED_TRIPS,
  MIN_RECAP_DISTANCE_M,
  PARK_SPEED_THRESHOLD_MPS,
  RECAP_COUNTDOWN_S,
  SCHEMA_VERSION,
  WEEKLY_DAYS,
  KiaPilotStore,
  PersistedKiaData,
  SavedPlace,
  TripRecap,
  TripTracker,
  build_weekly_summary,
  compute_smoothness_score,
  is_alert_active,
  is_parked_safe,
)


class _DummyGear(enum.Enum):
  unknown = 0
  park = 1
  drive = 2
  reverse = 3


def _car(*, can_valid=True, gear="park", v_ego=0.0, a_ego=0.0):
  return SimpleNamespace(canValid=can_valid, gearShifter=gear, vEgo=v_ego, aEgo=a_ego)


# ---------------------------------------------------------------------------
# is_parked_safe & is_alert_active
# ---------------------------------------------------------------------------

def test_is_parked_safe_fail_closed():
  assert is_parked_safe(started=False, car=None) is True
  assert is_parked_safe(started=True, car=None) is False
  assert is_parked_safe(started=True, car=_car(can_valid=False, gear="park", v_ego=0.0)) is False
  assert is_parked_safe(started=True, car=_car(can_valid=True, gear="drive", v_ego=0.0)) is False
  assert is_parked_safe(started=True, car=_car(can_valid=True, gear="reverse", v_ego=0.0)) is False
  assert is_parked_safe(started=True, car=_car(can_valid=True, gear=_DummyGear.drive, v_ego=0.0)) is False
  assert is_parked_safe(started=True, car=_car(can_valid=True, gear="park", v_ego=PARK_SPEED_THRESHOLD_MPS)) is False
  assert is_parked_safe(started=True, car=_car(can_valid=True, gear="park", v_ego=0.5)) is False
  assert is_parked_safe(started=True, car=_car(can_valid=True, gear="park", v_ego=-0.5)) is False
  assert is_parked_safe(started=True, car=_car(can_valid=True, gear="park", v_ego=float("nan"))) is False
  assert is_parked_safe(started=True, car=_car(can_valid=True, gear="park", v_ego=float("inf"))) is False
  assert is_parked_safe(started=True, car=_car(can_valid=True, gear="park", v_ego=True)) is False
  assert is_parked_safe(started=True, car=_car(can_valid=True, gear="park", v_ego=None)) is False

  assert is_parked_safe(started=True, car=_car(can_valid=True, gear="park", v_ego=0.0)) is True
  assert is_parked_safe(started=True, car=_car(can_valid=True, gear="PARK", v_ego=-0.05)) is True
  assert is_parked_safe(started=True, car=_car(can_valid=True, gear=_DummyGear.park, v_ego=0.1)) is True


def test_is_alert_active():
  assert is_alert_active(None) is False
  assert is_alert_active(SimpleNamespace(size="none", critical=False), alert_size_none="none") is False
  assert is_alert_active(SimpleNamespace(size="small", critical=False), alert_size_none="none") is True
  assert is_alert_active(SimpleNamespace(size="none", critical=True), alert_size_none="none") is True
  assert is_alert_active(SimpleNamespace(critical=True)) is True
  assert is_alert_active(SimpleNamespace(critical=False)) is False


# ---------------------------------------------------------------------------
# compute_smoothness_score
# ---------------------------------------------------------------------------

def test_compute_smoothness_score_empty_and_smooth():
  assert compute_smoothness_score([]) == (100, 0, ())
  assert compute_smoothness_score([float("nan"), True]) == (100, 0, ())

  score, hard, curve = compute_smoothness_score([0.0] * 10)
  assert score == 100
  assert hard == 0
  assert len(curve) == 24
  assert all(0.0 <= v <= 1.0 for v in curve)


def test_compute_smoothness_score_hard_brakes_and_resampling():
  harsh = [0.0, -0.5, -3.0, -3.5, -0.2, 0.1] * 10
  score, hard, curve = compute_smoothness_score(harsh)
  assert hard == 20
  assert 0 <= score < 70
  assert len(curve) == 24
  assert max(curve) > 0.7
  assert all(0.0 <= v <= 1.0 for v in curve)

  # Single sample edge case
  s1, h1, c1 = compute_smoothness_score([-2.8])
  assert h1 == 1
  assert 0 <= s1 <= 100
  assert len(c1) == 24


# ---------------------------------------------------------------------------
# build_weekly_summary
# ---------------------------------------------------------------------------

def _make_trip(ended_at_s: float, *, distance_m: float = 1609.344, duration_s: float = 120.0,
               engaged_ratio: float = 0.75, score: int = 90) -> TripRecap:
  return TripRecap(
    started_at_s=ended_at_s - duration_s,
    ended_at_s=ended_at_s,
    duration_s=duration_s,
    distance_m=distance_m,
    engaged_ratio=engaged_ratio,
    avg_speed_mps=distance_m / max(duration_s, 1.0),
    max_speed_mps=25.0,
    smoothness_score=score,
    hard_brake_count=0,
    braking_curve=(0.0,) * 24,
    destination_label="Work",
    personal_best=score,
  )


def test_build_weekly_summary_window_and_metrics():
  now = 1_766_600_000.0
  t_today = _make_trip(now - 60, distance_m=3218.688, duration_s=200.0, engaged_ratio=0.8, score=92)
  t_yesterday = _make_trip(now - 86400, distance_m=1609.344, duration_s=100.0, engaged_ratio=0.5, score=80)
  t_old = _make_trip(now - 10 * 86400, distance_m=16093.44, duration_s=600.0, engaged_ratio=1.0, score=99)

  summary = build_weekly_summary([t_old, t_yesterday, t_today], now, personal_best=85)
  assert len(summary.days) == WEEKLY_DAYS
  assert summary.days[-1].is_today is True
  assert sum(1 for d in summary.days if d.is_today) == 1
  assert summary.total_miles == pytest.approx(3.0, rel=1e-4)
  # Duration-weighted engaged_pct: (0.8*200 + 0.5*100) / 300 * 100 = 70.0
  assert summary.engaged_pct == pytest.approx(70.0, rel=1e-4)
  assert summary.avg_score == pytest.approx(86.0, rel=1e-4)
  assert summary.personal_best == 99


# ---------------------------------------------------------------------------
# KiaPilotStore security & persistence
# ---------------------------------------------------------------------------

def test_store_roundtrip_places_and_prefs(tmp_path):
  now = 1_766_600_000.0
  store = KiaPilotStore(tmp_path / "kiapilot")
  assert store.load(now_epoch_s=now) == PersistedKiaData()

  trip = _make_trip(now - 30, score=94)
  data = store.record_trip(trip, now_epoch_s=now)
  assert len(data.trips) == 1
  assert data.personal_best == 94

  place_a = SavedPlace("p1", "Home", "123 Main St", 38.25, -85.75, now)
  place_b = SavedPlace("p2", "Charger", "456 EV Way", 38.30, -85.70, now + 1)
  store.save_recent(place_a)
  data = store.save_recent(place_b)
  assert [p.place_id for p in data.recents] == ["p2", "p1"]
  data = store.save_recent(place_a)
  assert [p.place_id for p in data.recents] == ["p1", "p2"]

  data = store.toggle_favorite(place_a)
  assert [p.place_id for p in data.favorites] == ["p1"]
  data = store.toggle_favorite(place_a)
  assert data.favorites == ()

  data = store.set_hud_compact(True)
  assert data.hud_compact is True
  reloaded = store.load(now_epoch_s=now)
  assert reloaded.hud_compact is True
  assert len(reloaded.trips) == 1


def test_store_prunes_old_trips_and_caps_max_stored(tmp_path):
  now = 1_766_600_000.0
  store = KiaPilotStore(tmp_path / "kiapilot")
  old_trip = _make_trip(now - 9 * 86400, score=70)
  store.record_trip(old_trip, now_epoch_s=now - 8 * 86400)
  assert store.load(now_epoch_s=now).trips == ()

  # Cap at MAX_STORED_TRIPS = 200
  many = [_make_trip(now - (250 - i) * 60, score=80) for i in range(215)]
  persisted = PersistedKiaData(trips=tuple(many), personal_best=80)
  store._save(persisted)
  loaded = store.load(now_epoch_s=now)
  assert len(loaded.trips) <= MAX_STORED_TRIPS


def test_store_rejects_corrupt_oversized_and_bad_schema(tmp_path):
  root = tmp_path / "kiapilot"
  root.mkdir()
  store = KiaPilotStore(root)
  target = store.path

  # Corrupt JSON
  target.write_text("{not-json", encoding="utf-8")
  assert store.load() == PersistedKiaData()

  # Oversized file (> MAX_FILE_BYTES)
  target.write_bytes(b" " * (MAX_FILE_BYTES + 10))
  assert store.load() == PersistedKiaData()

  # Wrong schema version
  target.write_text(json.dumps({"schema_version": 999, "trips": []}), encoding="utf-8")
  assert store.load() == PersistedKiaData()

  # Bool masquerading as int for schema_version
  target.write_text(json.dumps({"schema_version": True, "trips": []}), encoding="utf-8")
  assert store.load() == PersistedKiaData()

  # Bool masquerading as int in personal_best
  target.write_text(json.dumps({"schema_version": SCHEMA_VERSION, "personal_best": True, "trips": []}), encoding="utf-8")
  assert store.load() == PersistedKiaData()


def test_store_refuses_symlinks(tmp_path, monkeypatch):
  store = KiaPilotStore(tmp_path / "kiapilot")
  monkeypatch.setattr("os.path.islink", lambda p: True)
  assert store.load() == PersistedKiaData()
  with pytest.raises(ValueError, match="symlink"):
    store.set_hud_compact(True)


# ---------------------------------------------------------------------------
# TripTracker state machine
# ---------------------------------------------------------------------------

def test_trip_tracker_startup_micro_move_and_full_recap_flow(tmp_path):
  store = KiaPilotStore(tmp_path / "kiapilot")
  tracker = TripTracker(store)
  epoch = 1_766_600_000.0
  mono = 1_000_000_000

  # Fresh startup in Park -> home
  snap = tracker.update(started=True, car=_car(gear="park", v_ego=0.0), engaged=False,
                        mode_label=None, alert_active=False, now_mono_ns=mono, now_epoch_s=epoch)
  assert snap.screen == "home"
  assert snap.parked is True
  assert snap.recap_countdown_s == 0.0
  assert snap.allow_interactive_ui is True

  # Micro-move (< 0.2 mi) -> discarded, back to home
  mono += 1_000_000_000
  snap = tracker.update(started=True, car=_car(gear="drive", v_ego=5.0), engaged=False,
                        mode_label="Manual", alert_active=False, now_mono_ns=mono, now_epoch_s=epoch + 1)
  assert snap.screen == "onroad"
  mono += 10_000_000_000  # 10s * 5 m/s = 50m < 321.8688m
  snap = tracker.update(started=True, car=_car(gear="drive", v_ego=5.0), engaged=False,
                        mode_label="Manual", alert_active=False, now_mono_ns=mono, now_epoch_s=epoch + 11)
  assert snap.active_distance_m == pytest.approx(50.0)
  mono += 1_000_000_000
  snap = tracker.update(started=True, car=_car(gear="park", v_ego=0.0), engaged=False,
                        mode_label=None, alert_active=False, now_mono_ns=mono, now_epoch_s=epoch + 12)
  assert snap.screen == "home"
  assert snap.last_recap is None
  assert len(store.load(now_epoch_s=epoch + 12).trips) == 0

  # Real trip (>= 0.2 mi) -> recap with 10s countdown
  mono += 1_000_000_000
  tracker.update(started=True, car=_car(gear="drive", v_ego=20.0, a_ego=0.1), engaged=True,
                 mode_label="StarPilot", alert_active=False, destination_label="Airport",
                 now_mono_ns=mono, now_epoch_s=epoch + 13)
  mono += 20_000_000_000  # 20s * 20 m/s = 400m >= MIN_RECAP_DISTANCE_M
  snap = tracker.update(started=True, car=_car(gear="drive", v_ego=20.0, a_ego=-0.2), engaged=True,
                        mode_label="StarPilot", alert_active=False, destination_label="Airport",
                        now_mono_ns=mono, now_epoch_s=epoch + 33)
  assert snap.active_distance_m >= MIN_RECAP_DISTANCE_M

  mono += 1_000_000_000
  snap = tracker.update(started=True, car=_car(gear="park", v_ego=0.0), engaged=False,
                        mode_label=None, alert_active=False, now_mono_ns=mono, now_epoch_s=epoch + 34)
  assert snap.screen == "recap"
  assert snap.recap_countdown_s == pytest.approx(RECAP_COUNTDOWN_S)
  assert snap.last_recap is not None
  assert snap.last_recap.destination_label == "Airport"
  assert len(snap.persisted.trips) == 1

  # Countdown decrements by 4s -> still recap
  mono += 4_000_000_000
  snap = tracker.update(started=True, car=_car(gear="park", v_ego=0.0), engaged=False,
                        mode_label=None, alert_active=False, now_mono_ns=mono, now_epoch_s=epoch + 38)
  assert snap.screen == "recap"
  assert snap.recap_countdown_s == pytest.approx(6.0)

  # Countdown expires -> auto home
  mono += 6_000_000_000
  snap = tracker.update(started=True, car=_car(gear="park", v_ego=0.0), engaged=False,
                        mode_label=None, alert_active=False, now_mono_ns=mono, now_epoch_s=epoch + 44)
  assert snap.screen == "home"
  assert snap.recap_countdown_s == 0.0


def test_trip_tracker_dismiss_shift_out_and_alert_gate(tmp_path):
  store = KiaPilotStore(tmp_path / "kiapilot")
  tracker = TripTracker(store)
  epoch = 1_766_600_000.0
  mono = 1_000_000_000

  # Drive > 0.2 mi then park -> recap
  tracker.update(started=True, car=_car(gear="drive", v_ego=25.0), engaged=True,
                 mode_label="StarPilot", alert_active=False, now_mono_ns=mono, now_epoch_s=epoch)
  mono += 20_000_000_000
  tracker.update(started=True, car=_car(gear="drive", v_ego=25.0), engaged=True,
                 mode_label="StarPilot", alert_active=False, now_mono_ns=mono, now_epoch_s=epoch + 20)
  mono += 1_000_000_000
  snap = tracker.update(started=True, car=_car(gear="park", v_ego=0.0), engaged=False,
                        mode_label=None, alert_active=True, now_mono_ns=mono, now_epoch_s=epoch + 21)
  assert snap.screen == "recap"
  assert snap.alert_active is True
  assert snap.allow_interactive_ui is False

  # Tap-to-skip dismiss_recap()
  tracker.dismiss_recap()
  mono += 100_000_000
  snap = tracker.update(started=True, car=_car(gear="park", v_ego=0.0), engaged=False,
                        mode_label=None, alert_active=False, now_mono_ns=mono, now_epoch_s=epoch + 22)
  assert snap.screen == "home"
  assert snap.recap_countdown_s == 0.0

  # Another trip -> recap -> shift out of park snaps immediately to onroad
  mono += 1_000_000_000
  tracker.update(started=True, car=_car(gear="drive", v_ego=25.0), engaged=False,
                 mode_label=None, alert_active=False, now_mono_ns=mono, now_epoch_s=epoch + 23)
  mono += 20_000_000_000
  tracker.update(started=True, car=_car(gear="drive", v_ego=25.0), engaged=False,
                 mode_label=None, alert_active=False, now_mono_ns=mono, now_epoch_s=epoch + 43)
  mono += 1_000_000_000
  snap = tracker.update(started=True, car=_car(gear="park", v_ego=0.0), engaged=False,
                        mode_label=None, alert_active=False, now_mono_ns=mono, now_epoch_s=epoch + 44)
  assert snap.screen == "recap"

  mono += 1_000_000_000
  snap = tracker.update(started=True, car=_car(gear="drive", v_ego=2.0), engaged=False,
                        mode_label=None, alert_active=False, now_mono_ns=mono, now_epoch_s=epoch + 45)
  assert snap.screen == "onroad"
  assert snap.recap_countdown_s == 0.0
