"""KiaPilot backend state, trip tracking, weekly summaries, and hardened JSON persistence."""

from __future__ import annotations

import datetime as _dt
import json
import math
import os
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

MIN_RECAP_DISTANCE_M = 321.8688  # 0.2 miles
RECAP_COUNTDOWN_S = 10.0
PARK_SPEED_THRESHOLD_MPS = 0.2
MAX_FILE_BYTES = 64 * 1024
MAX_STORED_TRIPS = 200
WEEKLY_DAYS = 7
SCHEMA_VERSION = 1

_METERS_PER_MILE = 1609.344
_HARD_BRAKE_MPS2 = -2.8
_CURVE_POINTS = 24
_MAX_SAVED_PLACES = 50
_STORE_FILENAME = "weekly_summary.json"

SpeedBand = Literal["NORMAL", "SLOW", "TRAFFIC_JAM", "UNKNOWN"]
ParkedScreen = Literal["onroad", "recap", "home"]


@dataclass(frozen=True)
class DaySummary:
  day_iso: str
  day_label: str
  miles: float
  trip_count: int
  engaged_ratio: float
  avg_score: float
  is_today: bool


@dataclass(frozen=True)
class WeeklySummary:
  days: tuple[DaySummary, ...]
  total_miles: float
  engaged_pct: float
  avg_score: float
  personal_best: int


@dataclass(frozen=True)
class SavedPlace:
  place_id: str
  label: str
  subtitle: str
  latitude: float
  longitude: float
  saved_at_s: float


@dataclass(frozen=True)
class TripRecap:
  started_at_s: float
  ended_at_s: float
  duration_s: float
  distance_m: float
  engaged_ratio: float
  avg_speed_mps: float
  max_speed_mps: float
  smoothness_score: int
  hard_brake_count: int
  braking_curve: tuple[float, ...]
  destination_label: str = ""
  personal_best: int = 0


@dataclass(frozen=True)
class PersistedKiaData:
  trips: tuple[TripRecap, ...] = ()
  recents: tuple[SavedPlace, ...] = ()
  favorites: tuple[SavedPlace, ...] = ()
  personal_best: int = 0
  hud_compact: bool = False


@dataclass(frozen=True)
class KiaPilotSnapshot:
  started: bool
  parked: bool
  alert_active: bool
  screen: ParkedScreen
  recap_countdown_s: float
  allow_interactive_ui: bool
  v_ego_mps: float
  gear: str
  engaged: bool
  mode_label: str | None
  active_trip_s: float
  active_distance_m: float
  last_recap: TripRecap | None
  weekly: WeeklySummary
  persisted: PersistedKiaData


def _is_finite_number(value: object) -> bool:
  return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_exact_int(value: object) -> bool:
  return isinstance(value, int) and not isinstance(value, bool)


def _gear_is_park(gear: object) -> bool:
  if gear is None:
    return False
  try:
    from openpilot.starpilot.drive_state.forward import GearShifter
    if gear == GearShifter.park:
      return True
  except Exception:
    pass
  name = getattr(gear, "name", None)
  if isinstance(name, str) and name.strip().lower() == "park":
    return True
  return isinstance(gear, str) and gear.strip().lower() == "park" or str(gear).strip().lower() == "park"


def _gear_to_str(gear: object) -> str:
  if gear is None:
    return "unknown"
  name = getattr(gear, "name", None)
  if isinstance(name, str) and name:
    return name.lower()
  text = str(gear).strip()
  if "." in text:
    text = text.rsplit(".", 1)[-1]
  return text.lower() or "unknown"


def is_parked_safe(*, started: bool, car) -> bool:
  """Fail-closed parked detection.

  Returns True when offroad (not started), or when car telemetry is valid,
  gear is park, and ego speed is finite and below PARK_SPEED_THRESHOLD_MPS.
  """
  if not started:
    return True
  if car is None:
    return False
  try:
    can_valid = getattr(car, "canValid", False)
    if not bool(can_valid):
      return False
    gear = getattr(car, "gearShifter", None)
    if not _gear_is_park(gear):
      return False
    v_ego = getattr(car, "vEgo", None)
    if not _is_finite_number(v_ego):
      return False
    return abs(float(v_ego)) < PARK_SPEED_THRESHOLD_MPS
  except Exception:
    return False


def is_alert_active(real_alert, alert_size_none=None) -> bool:
  """Return True when an active or critical driver alert must take priority."""
  if real_alert is None:
    return False
  size_active = alert_size_none is not None and getattr(real_alert, "size", alert_size_none) != alert_size_none
  critical = bool(getattr(real_alert, "critical", False))
  return size_active or critical


def compute_smoothness_score(accel_samples: Sequence[float]) -> tuple[int, int, tuple[float, ...]]:
  """Compute (score 0..100, hard_brake_count, 24-point normalized braking curve)."""
  valid = [float(a) for a in accel_samples if _is_finite_number(a)]
  if not valid:
    return 100, 0, ()

  hard_brake_count = sum(1 for a in valid if a <= _HARD_BRAKE_MPS2)

  n = len(valid)
  rms_accel = math.sqrt(sum(a * a for a in valid) / n)
  if n > 1:
    mean_delta = sum(abs(valid[i] - valid[i - 1]) for i in range(1, n)) / (n - 1)
  else:
    mean_delta = 0.0

  hard_penalty = min(50.0, hard_brake_count * 8.0)
  accel_penalty = max(0.0, rms_accel - 0.3) * 14.0
  delta_penalty = max(0.0, mean_delta - 0.2) * 10.0
  score = int(round(max(0.0, min(100.0, 100.0 - (hard_penalty + accel_penalty + delta_penalty)))))

  intensities = [min(1.0, max(0.0, (-a) / 4.0)) for a in valid]
  if n == 1:
    curve = [intensities[0]] * _CURVE_POINTS
  elif n < _CURVE_POINTS:
    curve = []
    for i in range(_CURVE_POINTS):
      pos = i * (n - 1) / (_CURVE_POINTS - 1)
      lo = int(math.floor(pos))
      hi = min(n - 1, lo + 1)
      frac = pos - lo
      val = intensities[lo] * (1.0 - frac) + intensities[hi] * frac
      curve.append(val)
  else:
    curve = []
    for i in range(_CURVE_POINTS):
      start = (i * n) // _CURVE_POINTS
      end = max(start + 1, ((i + 1) * n) // _CURVE_POINTS)
      curve.append(max(intensities[start:end]))

  normalized = tuple(round(min(1.0, max(0.0, v)), 4) for v in curve)
  return score, hard_brake_count, normalized


def build_weekly_summary(trips: Sequence[TripRecap], now_epoch_s: float, personal_best: int = 0) -> WeeklySummary:
  """Build a 7-day rolling local-time summary ending today."""
  today = _dt.datetime.fromtimestamp(now_epoch_s).date()
  window_dates = [today - _dt.timedelta(days=offset) for offset in range(WEEKLY_DAYS - 1, -1, -1)]
  buckets: dict[_dt.date, list[TripRecap]] = {d: [] for d in window_dates}

  best = max(0, int(personal_best))
  for trip in trips:
    best = max(best, int(trip.smoothness_score), int(trip.personal_best))
    trip_date = _dt.datetime.fromtimestamp(trip.ended_at_s).date()
    if trip_date in buckets:
      buckets[trip_date].append(trip)

  day_summaries: list[DaySummary] = []
  window_trips: list[TripRecap] = []
  for d in window_dates:
    day_trips = buckets[d]
    window_trips.extend(day_trips)
    miles = sum(t.distance_m for t in day_trips) / _METERS_PER_MILE
    count = len(day_trips)
    if count > 0:
      total_dur = sum(max(0.0, t.duration_s) for t in day_trips)
      if total_dur > 0.0:
        eng_ratio = sum(t.engaged_ratio * max(0.0, t.duration_s) for t in day_trips) / total_dur
      else:
        eng_ratio = sum(t.engaged_ratio for t in day_trips) / count
      avg_sc = sum(t.smoothness_score for t in day_trips) / count
    else:
      eng_ratio = 0.0
      avg_sc = 0.0
    day_summaries.append(DaySummary(
      day_iso=d.isoformat(),
      day_label=d.strftime("%a"),
      miles=miles,
      trip_count=count,
      engaged_ratio=min(1.0, max(0.0, eng_ratio)),
      avg_score=avg_sc,
      is_today=(d == today),
    ))

  total_miles = sum(d.miles for d in day_summaries)
  if window_trips:
    total_dur = sum(max(0.0, t.duration_s) for t in window_trips)
    if total_dur > 0.0:
      w_eng = sum(t.engaged_ratio * max(0.0, t.duration_s) for t in window_trips) / total_dur
    else:
      w_eng = sum(t.engaged_ratio for t in window_trips) / len(window_trips)
    engaged_pct = min(100.0, max(0.0, w_eng * 100.0))
    avg_score = sum(t.smoothness_score for t in window_trips) / len(window_trips)
  else:
    engaged_pct = 0.0
    avg_score = 0.0

  return WeeklySummary(
    days=tuple(day_summaries),
    total_miles=total_miles,
    engaged_pct=engaged_pct,
    avg_score=avg_score,
    personal_best=best,
  )


def _trip_to_dict(trip: TripRecap) -> dict:
  return {
    "started_at_s": float(trip.started_at_s),
    "ended_at_s": float(trip.ended_at_s),
    "duration_s": float(trip.duration_s),
    "distance_m": float(trip.distance_m),
    "engaged_ratio": float(trip.engaged_ratio),
    "avg_speed_mps": float(trip.avg_speed_mps),
    "max_speed_mps": float(trip.max_speed_mps),
    "smoothness_score": int(trip.smoothness_score),
    "hard_brake_count": int(trip.hard_brake_count),
    "braking_curve": [float(v) for v in trip.braking_curve],
    "destination_label": str(trip.destination_label),
    "personal_best": int(trip.personal_best),
  }


def _trip_from_dict(raw: object) -> TripRecap | None:
  if not isinstance(raw, dict):
    return None
  required_nonneg_floats = ("started_at_s", "ended_at_s", "duration_s", "distance_m", "avg_speed_mps", "max_speed_mps")
  for key in required_nonneg_floats:
    val = raw.get(key)
    if not _is_finite_number(val) or float(val) < 0.0:
      return None
  eng = raw.get("engaged_ratio")
  if not _is_finite_number(eng) or not (0.0 <= float(eng) <= 1.0):
    return None
  score = raw.get("smoothness_score")
  if not _is_exact_int(score) or not (0 <= score <= 100):
    return None
  hard_brakes = raw.get("hard_brake_count")
  if not _is_exact_int(hard_brakes) or hard_brakes < 0:
    return None
  curve_raw = raw.get("braking_curve")
  if not isinstance(curve_raw, list) or len(curve_raw) > 64:
    return None
  curve: list[float] = []
  for item in curve_raw:
    if not _is_finite_number(item) or not (0.0 <= float(item) <= 1.0):
      return None
    curve.append(float(item))
  dest = raw.get("destination_label", "")
  if not isinstance(dest, str):
    return None
  pb = raw.get("personal_best", 0)
  if not _is_exact_int(pb) or not (0 <= pb <= 100):
    return None
  return TripRecap(
    started_at_s=float(raw["started_at_s"]),
    ended_at_s=float(raw["ended_at_s"]),
    duration_s=float(raw["duration_s"]),
    distance_m=float(raw["distance_m"]),
    engaged_ratio=float(eng),
    avg_speed_mps=float(raw["avg_speed_mps"]),
    max_speed_mps=float(raw["max_speed_mps"]),
    smoothness_score=score,
    hard_brake_count=hard_brakes,
    braking_curve=tuple(curve),
    destination_label=dest[:128],
    personal_best=pb,
  )


def _place_to_dict(place: SavedPlace) -> dict:
  return {
    "place_id": str(place.place_id),
    "label": str(place.label),
    "subtitle": str(place.subtitle),
    "latitude": float(place.latitude),
    "longitude": float(place.longitude),
    "saved_at_s": float(place.saved_at_s),
  }


def _place_from_dict(raw: object) -> SavedPlace | None:
  if not isinstance(raw, dict):
    return None
  for key in ("place_id", "label", "subtitle"):
    if not isinstance(raw.get(key), str):
      return None
  lat = raw.get("latitude")
  lon = raw.get("longitude")
  saved_at = raw.get("saved_at_s")
  if not _is_finite_number(lat) or not (-90.0 <= float(lat) <= 90.0):
    return None
  if not _is_finite_number(lon) or not (-180.0 <= float(lon) <= 180.0):
    return None
  if not _is_finite_number(saved_at) or float(saved_at) < 0.0:
    return None
  return SavedPlace(
    place_id=raw["place_id"][:128],
    label=raw["label"][:128],
    subtitle=raw["subtitle"][:256],
    latitude=float(lat),
    longitude=float(lon),
    saved_at_s=float(saved_at),
  )


def _prune_trips(trips: Sequence[TripRecap], now_epoch_s: float) -> tuple[TripRecap, ...]:
  cutoff = now_epoch_s - WEEKLY_DAYS * 86400.0
  kept = [t for t in trips if t.ended_at_s >= cutoff]
  kept.sort(key=lambda t: t.ended_at_s)
  if len(kept) > MAX_STORED_TRIPS:
    kept = kept[-MAX_STORED_TRIPS:]
  return tuple(kept)


class KiaPilotStore:
  """Atomic, symlink-safe, size-bounded JSON store for KiaPilot weekly & places state."""

  def __init__(self, root: Path | None = None):
    self._root = Path(root) if root is not None else None

  @property
  def root(self) -> Path:
    if self._root is None:
      from openpilot.starpilot.storage import starpilot_storage_root
      self._root = starpilot_storage_root() / "kiapilot"
    return self._root

  @property
  def path(self) -> Path:
    return self.root / _STORE_FILENAME

  def _check_no_symlinks(self) -> bool:
    """Return True if neither root nor target path is a symlink."""
    root = self.root
    target = self.path
    if os.path.islink(root) or root.is_symlink():
      return False
    if os.path.islink(target) or target.is_symlink():
      return False
    return True

  def _load_unpruned(self) -> PersistedKiaData:
    if not self._check_no_symlinks():
      return PersistedKiaData()
    target = self.path
    if not target.exists():
      return PersistedKiaData()
    try:
      with open(target, "rb") as handle:
        raw_bytes = handle.read(MAX_FILE_BYTES + 1)
    except OSError:
      return PersistedKiaData()
    if len(raw_bytes) > MAX_FILE_BYTES:
      return PersistedKiaData()
    try:
      payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
      return PersistedKiaData()
    if not isinstance(payload, dict):
      return PersistedKiaData()
    if not _is_exact_int(payload.get("schema_version")) or payload["schema_version"] != SCHEMA_VERSION:
      return PersistedKiaData()

    personal_best = payload.get("personal_best", 0)
    if not _is_exact_int(personal_best) or not (0 <= personal_best <= 100):
      return PersistedKiaData()
    hud_compact = payload.get("hud_compact", False)
    if not isinstance(hud_compact, bool):
      return PersistedKiaData()

    trips_raw = payload.get("trips", [])
    recents_raw = payload.get("recents", [])
    favorites_raw = payload.get("favorites", [])
    if not isinstance(trips_raw, list) or not isinstance(recents_raw, list) or not isinstance(favorites_raw, list):
      return PersistedKiaData()

    trips: list[TripRecap] = []
    for item in trips_raw:
      parsed = _trip_from_dict(item)
      if parsed is None:
        return PersistedKiaData()
      trips.append(parsed)

    recents: list[SavedPlace] = []
    for item in recents_raw:
      parsed = _place_from_dict(item)
      if parsed is None:
        return PersistedKiaData()
      recents.append(parsed)

    favorites: list[SavedPlace] = []
    for item in favorites_raw:
      parsed = _place_from_dict(item)
      if parsed is None:
        return PersistedKiaData()
      favorites.append(parsed)

    return PersistedKiaData(
      trips=tuple(trips[-MAX_STORED_TRIPS:]),
      recents=tuple(recents[:_MAX_SAVED_PLACES]),
      favorites=tuple(favorites[:_MAX_SAVED_PLACES]),
      personal_best=personal_best,
      hud_compact=hud_compact,
    )

  def load(self, now_epoch_s: float | None = None) -> PersistedKiaData:
    data = self._load_unpruned()
    if not data.trips:
      return data
    now = time.time() if now_epoch_s is None else float(now_epoch_s)
    pruned_trips = _prune_trips(data.trips, now)
    return PersistedKiaData(
      trips=pruned_trips,
      recents=data.recents,
      favorites=data.favorites,
      personal_best=data.personal_best,
      hud_compact=data.hud_compact,
    )

  def _save(self, data: PersistedKiaData) -> PersistedKiaData:
    if not self._check_no_symlinks():
      raise ValueError("Refusing to write KiaPilot store through a symlink")
    root = self.root
    root.mkdir(parents=True, exist_ok=True)
    if not self._check_no_symlinks():
      raise ValueError("Refusing to write KiaPilot store through a symlink")
    if os.name == "posix":
      try:
        os.chmod(root, 0o700)
      except OSError:
        pass

    trips = list(data.trips[-MAX_STORED_TRIPS:])
    recents = list(data.recents[:_MAX_SAVED_PLACES])
    favorites = list(data.favorites[:_MAX_SAVED_PLACES])

    def _serialize() -> bytes:
      doc = {
        "schema_version": SCHEMA_VERSION,
        "trips": [_trip_to_dict(t) for t in trips],
        "recents": [_place_to_dict(p) for p in recents],
        "favorites": [_place_to_dict(p) for p in favorites],
        "personal_best": int(data.personal_best),
        "hud_compact": bool(data.hud_compact),
      }
      return json.dumps(doc, separators=(",", ":"), ensure_ascii=True).encode("utf-8")

    encoded = _serialize()
    while len(encoded) > MAX_FILE_BYTES and trips:
      trips.pop(0)
      encoded = _serialize()
    while len(encoded) > MAX_FILE_BYTES and recents:
      recents.pop()
      encoded = _serialize()

    fd, tmp_name = tempfile.mkstemp(dir=root, prefix=".weekly_summary-", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
      with os.fdopen(fd, "wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
      if os.name == "posix":
        try:
          os.chmod(tmp_path, 0o600)
        except OSError:
          pass
      if not self._check_no_symlinks():
        raise ValueError("Refusing to replace symlink target in KiaPilot store")
      os.replace(tmp_path, self.path)
    except BaseException:
      tmp_path.unlink(missing_ok=True)
      raise

    return PersistedKiaData(
      trips=tuple(trips),
      recents=tuple(recents),
      favorites=tuple(favorites),
      personal_best=int(data.personal_best),
      hud_compact=bool(data.hud_compact),
    )

  def record_trip(self, recap: TripRecap, now_epoch_s: float | None = None) -> PersistedKiaData:
    now = time.time() if now_epoch_s is None else float(now_epoch_s)
    current = self.load(now_epoch_s=now)
    trips = _prune_trips((*current.trips, recap), now)
    best = max(current.personal_best, int(recap.smoothness_score), int(recap.personal_best))
    updated = PersistedKiaData(
      trips=trips,
      recents=current.recents,
      favorites=current.favorites,
      personal_best=min(100, max(0, best)),
      hud_compact=current.hud_compact,
    )
    return self._save(updated)

  def save_recent(self, place: SavedPlace) -> PersistedKiaData:
    current = self._load_unpruned()
    filtered = [p for p in current.recents if p.place_id != place.place_id]
    recents = (place, *filtered)[:_MAX_SAVED_PLACES]
    updated = PersistedKiaData(
      trips=current.trips,
      recents=recents,
      favorites=current.favorites,
      personal_best=current.personal_best,
      hud_compact=current.hud_compact,
    )
    return self._save(updated)

  def toggle_favorite(self, place: SavedPlace) -> PersistedKiaData:
    current = self._load_unpruned()
    exists = any(p.place_id == place.place_id for p in current.favorites)
    if exists:
      favorites = tuple(p for p in current.favorites if p.place_id != place.place_id)
    else:
      favorites = (place, *current.favorites)[:_MAX_SAVED_PLACES]
    updated = PersistedKiaData(
      trips=current.trips,
      recents=current.recents,
      favorites=favorites,
      personal_best=current.personal_best,
      hud_compact=current.hud_compact,
    )
    return self._save(updated)

  def set_hud_compact(self, compact: bool) -> PersistedKiaData:
    current = self._load_unpruned()
    updated = PersistedKiaData(
      trips=current.trips,
      recents=current.recents,
      favorites=current.favorites,
      personal_best=current.personal_best,
      hud_compact=bool(compact),
    )
    return self._save(updated)


class TripTracker:
  """Stateful drive/parked/recap tracker producing immutable KiaPilotSnapshots."""

  def __init__(self, store: KiaPilotStore):
    self.store = store
    self._persisted: PersistedKiaData = store.load()
    self._screen: ParkedScreen = "home"
    self._recap_countdown_s: float = 0.0
    self._last_recap: TripRecap | None = None
    self._was_driving: bool = False
    self._last_mono_ns: int | None = None

    self._trip_started_epoch_s: float = 0.0
    self._active_trip_s: float = 0.0
    self._active_distance_m: float = 0.0
    self._engaged_s: float = 0.0
    self._max_speed_mps: float = 0.0
    self._accel_samples: list[float] = []
    self._destination_label: str = ""

  def dismiss_recap(self) -> None:
    if self._screen == "recap":
      self._screen = "home"
      self._recap_countdown_s = 0.0

  def _reset_active_trip(self) -> None:
    self._trip_started_epoch_s = 0.0
    self._active_trip_s = 0.0
    self._active_distance_m = 0.0
    self._engaged_s = 0.0
    self._max_speed_mps = 0.0
    self._accel_samples.clear()
    self._destination_label = ""

  def update(
    self,
    *,
    started: bool,
    car,
    engaged: bool,
    mode_label: str | None,
    alert_active: bool,
    destination_label: str = "",
    now_mono_ns: int,
    now_epoch_s: float,
  ) -> KiaPilotSnapshot:
    parked = is_parked_safe(started=started, car=car)

    if self._last_mono_ns is None:
      dt = 0.0
    else:
      dt = max(0.0, (int(now_mono_ns) - self._last_mono_ns) / 1e9)
    self._last_mono_ns = int(now_mono_ns)

    raw_v = getattr(car, "vEgo", 0.0) if car is not None else 0.0
    v_ego_mps = float(raw_v) if _is_finite_number(raw_v) else 0.0
    raw_a = getattr(car, "aEgo", None) if car is not None else None
    a_ego = float(raw_a) if _is_finite_number(raw_a) else None
    gear = _gear_to_str(getattr(car, "gearShifter", None) if car is not None else None)

    if not parked:
      self._screen = "onroad"
      self._recap_countdown_s = 0.0
      just_started_driving = not self._was_driving
      if just_started_driving:
        self._was_driving = True
        self._reset_active_trip()
        self._trip_started_epoch_s = float(now_epoch_s)
        self._destination_label = str(destination_label)
      elif dt > 0.0:
        self._active_trip_s += dt
        self._active_distance_m += abs(v_ego_mps) * dt
        if engaged:
          self._engaged_s += dt
      self._max_speed_mps = max(self._max_speed_mps, abs(v_ego_mps))
      if a_ego is not None:
        self._accel_samples.append(a_ego)
      if destination_label:
        self._destination_label = str(destination_label)
    else:
      if self._was_driving:
        self._was_driving = False
        if self._active_distance_m >= MIN_RECAP_DISTANCE_M:
          score, hard_brakes, curve = compute_smoothness_score(self._accel_samples)
          duration_s = max(0.0, self._active_trip_s)
          engaged_ratio = min(1.0, max(0.0, self._engaged_s / duration_s)) if duration_s > 0.0 else 0.0
          avg_speed = (self._active_distance_m / duration_s) if duration_s > 0.0 else 0.0
          new_best = max(self._persisted.personal_best, score)
          recap = TripRecap(
            started_at_s=self._trip_started_epoch_s,
            ended_at_s=float(now_epoch_s),
            duration_s=duration_s,
            distance_m=self._active_distance_m,
            engaged_ratio=engaged_ratio,
            avg_speed_mps=avg_speed,
            max_speed_mps=self._max_speed_mps,
            smoothness_score=score,
            hard_brake_count=hard_brakes,
            braking_curve=curve,
            destination_label=self._destination_label or str(destination_label),
            personal_best=new_best,
          )
          self._persisted = self.store.record_trip(recap, now_epoch_s=now_epoch_s)
          self._last_recap = recap
          self._screen = "recap"
          self._recap_countdown_s = RECAP_COUNTDOWN_S
        else:
          self._screen = "home"
          self._recap_countdown_s = 0.0
        self._reset_active_trip()
      else:
        if self._screen == "recap":
          self._recap_countdown_s = max(0.0, self._recap_countdown_s - dt)
          if self._recap_countdown_s <= 0.0:
            self._screen = "home"
            self._recap_countdown_s = 0.0

    weekly = build_weekly_summary(
      self._persisted.trips,
      float(now_epoch_s),
      personal_best=self._persisted.personal_best,
    )

    return KiaPilotSnapshot(
      started=bool(started),
      parked=parked,
      alert_active=bool(alert_active),
      screen=self._screen,
      recap_countdown_s=self._recap_countdown_s,
      allow_interactive_ui=not bool(alert_active),
      v_ego_mps=v_ego_mps,
      gear=gear,
      engaged=bool(engaged),
      mode_label=mode_label,
      active_trip_s=self._active_trip_s,
      active_distance_m=self._active_distance_m,
      last_recap=self._last_recap,
      weekly=weekly,
      persisted=self._persisted,
    )
