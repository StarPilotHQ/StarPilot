"""Google traffic-as-route coloring, interval remapping, and non-blocking Places search worker."""

from __future__ import annotations

import inspect
import math
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from openpilot.starpilot.system.starport.kiapilot.state import SavedPlace, SpeedBand

ROUTE_COLOR_NORMAL = (46, 232, 108, 255)      # green
ROUTE_COLOR_SLOW = (255, 159, 46, 255)        # amber
ROUTE_COLOR_JAM = (255, 59, 78, 255)          # red
ROUTE_COLOR_FALLBACK = (59, 130, 246, 255)    # blue fallback when no traffic data

_VALID_SPEEDS: dict[str, SpeedBand] = {
  "NORMAL": "NORMAL",
  "SLOW": "SLOW",
  "TRAFFIC_JAM": "TRAFFIC_JAM",
}


@dataclass(frozen=True)
class TrafficInterval:
  start_idx: int
  end_idx: int
  speed: SpeedBand


@dataclass(frozen=True)
class TrafficSegment:
  start_idx: int
  end_idx: int
  speed: SpeedBand
  color: tuple[int, int, int, int]


@dataclass(frozen=True)
class TrafficSummary:
  intervals: tuple[TrafficInterval, ...] = ()
  segments: tuple[TrafficSegment, ...] = ()
  normal_ratio: float = 0.0
  slow_ratio: float = 0.0
  jam_ratio: float = 0.0
  has_live_traffic: bool = False


@dataclass(frozen=True)
class PlaceCandidate:
  place_id: str
  title: str
  subtitle: str
  latitude: float | None = None
  longitude: float | None = None


@dataclass(frozen=True)
class SearchSnapshot:
  query: str
  status: Literal["idle", "debouncing", "loading", "ready", "capped", "error"]
  results: tuple[PlaceCandidate, ...] = ()
  calls_used: int = 0
  calls_cap: int = 25
  error: str | None = None


def should_show_offroute_traffic_layer(has_active_route: bool) -> bool:
  """Suppress off-route Google traffic tiles while navigating; show them in Free Drive."""
  return not bool(has_active_route)


def _normalize_speed(speed: str | None) -> SpeedBand:
  if not isinstance(speed, str):
    return "UNKNOWN"
  return _VALID_SPEEDS.get(speed.strip().upper(), "UNKNOWN")


def traffic_color_for_speed(speed: str | None) -> tuple[int, int, int, int]:
  band = _normalize_speed(speed)
  if band == "NORMAL":
    return ROUTE_COLOR_NORMAL
  if band == "SLOW":
    return ROUTE_COLOR_SLOW
  if band == "TRAFFIC_JAM":
    return ROUTE_COLOR_JAM
  return ROUTE_COLOR_FALLBACK


def remap_intervals(
  raw_intervals: Sequence[Mapping],
  raw_point_count: int,
  *,
  limit: int = 2000,
) -> tuple[TrafficInterval, ...]:
  """Bounds-check and remap Google speedReadingIntervals across google_routes.thin() stride."""
  if (
    not raw_intervals
    or not isinstance(raw_point_count, int)
    or isinstance(raw_point_count, bool)
    or raw_point_count < 2
    or not isinstance(limit, int)
    or isinstance(limit, bool)
    or limit < 2
  ):
    return ()

  if raw_point_count <= limit:
    stride = 1
    thinned_count = raw_point_count
  else:
    stride = math.ceil((raw_point_count - 1) / (limit - 1))
    last_kept_raw = ((raw_point_count - 1) // stride) * stride
    thinned_count = ((raw_point_count - 1) // stride) + 1 + (1 if last_kept_raw != raw_point_count - 1 else 0)

  raw_last = raw_point_count - 1
  thinned_last = thinned_count - 1
  remapped: list[TrafficInterval] = []

  for item in raw_intervals:
    if not isinstance(item, Mapping):
      continue
    start_raw = item.get("startPolylinePointIndex", 0)
    end_raw = item.get("endPolylinePointIndex")
    if (
      not isinstance(start_raw, int)
      or isinstance(start_raw, bool)
      or not isinstance(end_raw, int)
      or isinstance(end_raw, bool)
    ):
      continue
    if end_raw <= start_raw or end_raw <= 0 or start_raw >= raw_last:
      continue

    clamped_s = max(0, min(raw_last, start_raw))
    clamped_e = max(0, min(raw_last, end_raw))
    if clamped_e <= clamped_s:
      continue

    t_start = clamped_s // stride
    if clamped_e >= raw_last:
      t_end = thinned_last
    else:
      t_end = min(thinned_last, math.ceil(clamped_e / stride))

    t_start = max(0, min(thinned_last, t_start))
    t_end = max(0, min(thinned_last, t_end))
    if t_end <= t_start:
      continue

    remapped.append(TrafficInterval(t_start, t_end, _normalize_speed(item.get("speed"))))

  remapped.sort(key=lambda iv: (iv.start_idx, iv.end_idx))
  return tuple(remapped)


def build_traffic_segments(point_count: int, intervals: Sequence[TrafficInterval]) -> tuple[TrafficSegment, ...]:
  """Cover [0, point_count - 1] cleanly; gaps and empty traffic get blue UNKNOWN fallback."""
  if not isinstance(point_count, int) or isinstance(point_count, bool) or point_count < 2:
    return ()
  last_idx = point_count - 1

  valid: list[TrafficInterval] = []
  for iv in intervals:
    if not isinstance(iv, TrafficInterval):
      continue
    s = max(0, min(last_idx, int(iv.start_idx)))
    e = max(0, min(last_idx, int(iv.end_idx)))
    if e > s:
      valid.append(TrafficInterval(s, e, _normalize_speed(iv.speed)))

  if not valid:
    return (TrafficSegment(0, last_idx, "UNKNOWN", ROUTE_COLOR_FALLBACK),)

  valid.sort(key=lambda iv: (iv.start_idx, iv.end_idx))
  segments: list[TrafficSegment] = []
  cursor = 0

  def _append(start: int, end: int, speed: SpeedBand) -> None:
    if end <= start:
      return
    color = traffic_color_for_speed(speed)
    if segments and segments[-1].speed == speed and segments[-1].color == color and segments[-1].end_idx == start:
      prev = segments[-1]
      segments[-1] = TrafficSegment(prev.start_idx, end, speed, color)
    else:
      segments.append(TrafficSegment(start, end, speed, color))

  for iv in valid:
    if iv.start_idx > cursor:
      _append(cursor, iv.start_idx, "UNKNOWN")
    start = max(cursor, iv.start_idx)
    if iv.end_idx > start:
      _append(start, iv.end_idx, iv.speed)
      cursor = iv.end_idx

  if cursor < last_idx:
    _append(cursor, last_idx, "UNKNOWN")

  return tuple(segments)


def summarize_traffic(
  coordinates: Sequence[Sequence[float]],
  intervals: Sequence[TrafficInterval],
) -> TrafficSummary:
  """Build traffic segments, per-band ratios, and live-traffic flag."""
  point_count = len(coordinates)
  segments = build_traffic_segments(point_count, intervals)
  if point_count < 2 or not segments:
    return TrafficSummary(intervals=tuple(intervals), segments=segments)

  total_span = float(point_count - 1)
  normal_span = sum(seg.end_idx - seg.start_idx for seg in segments if seg.speed == "NORMAL")
  slow_span = sum(seg.end_idx - seg.start_idx for seg in segments if seg.speed == "SLOW")
  jam_span = sum(seg.end_idx - seg.start_idx for seg in segments if seg.speed == "TRAFFIC_JAM")
  has_live = (normal_span + slow_span + jam_span) > 0

  return TrafficSummary(
    intervals=tuple(intervals),
    segments=segments,
    normal_ratio=normal_span / total_span,
    slow_ratio=slow_span / total_span,
    jam_ratio=jam_span / total_span,
    has_live_traffic=has_live,
  )


def sanitize_search_query(raw: str, max_len: int = 128) -> str:
  """Strip ASCII control chars (0x00-0x1f, 0x7f), trim whitespace, and clamp length."""
  if not isinstance(raw, str):
    return ""
  cleaned = "".join(ch for ch in raw if 0x20 <= ord(ch) != 0x7F).strip()
  return cleaned[: max(0, int(max_len))]


def _accepts_two_args(fn: Callable) -> bool:
  try:
    sig = inspect.signature(fn)
  except (TypeError, ValueError):
    return True
  positional = 0
  for param in sig.parameters.values():
    if param.kind == inspect.Parameter.VAR_POSITIONAL:
      return True
    if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
      positional += 1
  return positional >= 2


def _coerce_candidates(raw_results: object) -> tuple[PlaceCandidate, ...]:
  if not isinstance(raw_results, Sequence) or isinstance(raw_results, (str, bytes)):
    return ()
  out: list[PlaceCandidate] = []
  for item in raw_results:
    if isinstance(item, PlaceCandidate):
      out.append(item)
    elif isinstance(item, Mapping):
      pid = str(item.get("place_id") or item.get("placeId") or "")
      title = str(item.get("title") or item.get("label") or item.get("name") or "")
      subtitle = str(item.get("subtitle") or item.get("address") or "")
      lat = item.get("latitude")
      lon = item.get("longitude")
      out.append(PlaceCandidate(
        place_id=pid,
        title=title,
        subtitle=subtitle,
        latitude=float(lat) if isinstance(lat, (int, float)) and not isinstance(lat, bool) and math.isfinite(lat) else None,
        longitude=float(lon) if isinstance(lon, (int, float)) and not isinstance(lon, bool) and math.isfinite(lon) else None,
      ))
  return tuple(out)


def _coerce_saved_place(result: object, fallback: PlaceCandidate) -> SavedPlace | None:
  if isinstance(result, SavedPlace):
    return result
  if isinstance(result, Mapping):
    lat = result.get("latitude")
    lon = result.get("longitude")
    if (
      isinstance(lat, (int, float))
      and not isinstance(lat, bool)
      and math.isfinite(lat)
      and isinstance(lon, (int, float))
      and not isinstance(lon, bool)
      and math.isfinite(lon)
    ):
      return SavedPlace(
        place_id=str(result.get("place_id") or fallback.place_id),
        label=str(result.get("label") or result.get("title") or fallback.title),
        subtitle=str(result.get("subtitle") or fallback.subtitle),
        latitude=float(lat),
        longitude=float(lon),
        saved_at_s=float(result.get("saved_at_s") or time.time()),
      )
  return None


class PlacesSearchWorker:
  """Daemon background worker for debounced, session-tokenized, call-capped Places search."""

  def __init__(
    self,
    search_fn,
    resolve_fn=None,
    *,
    debounce_s: float = 0.4,
    min_chars: int = 3,
    max_chars: int = 128,
    max_calls: int = 25,
    clock=time.monotonic,
  ):
    self._search_fn = search_fn
    self._resolve_fn = resolve_fn
    self._search_takes_token = _accepts_two_args(search_fn)
    self._resolve_takes_token = _accepts_two_args(resolve_fn) if resolve_fn is not None else False
    self.debounce_s = max(0.4, float(debounce_s))
    self.min_chars = max(3, int(min_chars))
    self.max_chars = max(1, int(max_chars))
    self.max_calls = max(0, int(max_calls))
    self._clock = clock
    self._uses_custom_clock = clock is not time.monotonic

    self._lock = threading.Lock()
    self._cond = threading.Condition(self._lock)
    self._closed = False

    self._session_token: str = str(uuid.uuid4())
    self._request_id: int = 0
    self._query: str = ""
    self._status: Literal["idle", "debouncing", "loading", "ready", "capped", "error"] = "idle"
    self._results: tuple[PlaceCandidate, ...] = ()
    self._calls_used: int = 0
    self._error: str | None = None

    self._pending_query: str | None = None
    self._pending_req_id: int = 0
    self._pending_due_s: float = 0.0
    self._last_executed_query: str | None = None

    self._pending_resolve: tuple[int, PlaceCandidate] | None = None
    self._resolved_place: SavedPlace | None = None

    self._thread = threading.Thread(target=self._run, name="kiapilot-places-search", daemon=True)
    self._thread.start()

  @property
  def session_token(self) -> str:
    with self._lock:
      return self._session_token

  def set_query(self, raw: str) -> None:
    cleaned = sanitize_search_query(raw, self.max_chars)
    now = float(self._clock())
    with self._cond:
      if self._closed:
        return
      if cleaned == self._query and self._status in ("debouncing", "loading", "ready", "capped"):
        return
      self._query = cleaned
      self._error = None
      self._request_id += 1
      req_id = self._request_id

      if len(cleaned) < self.min_chars:
        self._pending_query = None
        self._results = ()
        self._status = "idle"
        self._cond.notify_all()
        return

      if cleaned == self._last_executed_query and self._status == "ready":
        self._pending_query = None
        self._cond.notify_all()
        return

      if self._calls_used >= self.max_calls:
        self._pending_query = None
        self._status = "capped"
        self._cond.notify_all()
        return

      self._pending_query = cleaned
      self._pending_req_id = req_id
      self._pending_due_s = now + self.debounce_s
      self._status = "debouncing"
      self._cond.notify_all()

  def request_resolve(self, candidate: PlaceCandidate) -> None:
    with self._cond:
      if self._closed:
        return
      if self._resolve_fn is None:
        if candidate.latitude is not None and candidate.longitude is not None:
          self._resolved_place = SavedPlace(
            place_id=candidate.place_id,
            label=candidate.title,
            subtitle=candidate.subtitle,
            latitude=float(candidate.latitude),
            longitude=float(candidate.longitude),
            saved_at_s=time.time(),
          )
          self._session_token = str(uuid.uuid4())
        return
      if self._calls_used >= self.max_calls:
        self._status = "capped"
        self._cond.notify_all()
        return
      self._request_id += 1
      self._pending_resolve = (self._request_id, candidate)
      self._cond.notify_all()

  def take_resolved(self) -> SavedPlace | None:
    with self._lock:
      place = self._resolved_place
      self._resolved_place = None
      return place

  def poll(self) -> SearchSnapshot:
    with self._lock:
      return SearchSnapshot(
        query=self._query,
        status=self._status,
        results=self._results,
        calls_used=self._calls_used,
        calls_cap=self.max_calls,
        error=self._error,
      )

  def clear(self) -> None:
    with self._cond:
      self._request_id += 1
      self._query = ""
      self._status = "idle"
      self._results = ()
      self._error = None
      self._pending_query = None
      self._pending_resolve = None
      self._resolved_place = None
      self._last_executed_query = None
      self._session_token = str(uuid.uuid4())
      self._cond.notify_all()

  def close(self) -> None:
    with self._cond:
      self._closed = True
      self._cond.notify_all()
    if self._thread.is_alive():
      self._thread.join(timeout=2.0)

  def _run(self) -> None:
    while True:
      resolve_job: tuple[int, PlaceCandidate, str] | None = None
      search_job: tuple[int, str, str] | None = None

      with self._cond:
        while not self._closed:
          if self._pending_resolve is not None:
            req_id, candidate = self._pending_resolve
            self._pending_resolve = None
            if self._calls_used >= self.max_calls:
              self._status = "capped"
              continue
            self._calls_used += 1
            token = self._session_token
            resolve_job = (req_id, candidate, token)
            break

          if self._pending_query is not None:
            now = float(self._clock())
            remaining = self._pending_due_s - now
            if remaining <= 0.0:
              q = self._pending_query
              req_id = self._pending_req_id
              self._pending_query = None
              if q == self._last_executed_query and self._results:
                self._status = "ready"
                continue
              if self._calls_used >= self.max_calls:
                self._status = "capped"
                continue
              self._calls_used += 1
              self._status = "loading"
              token = self._session_token
              search_job = (req_id, q, token)
              break
            wait_s = min(remaining, 0.01) if self._uses_custom_clock else remaining
            self._cond.wait(timeout=max(0.001, wait_s))
            continue

          self._cond.wait()

        if self._closed:
          return

      if resolve_job is not None:
        req_id, candidate, token = resolve_job
        try:
          if self._resolve_takes_token:
            raw = self._resolve_fn(candidate, token)
          else:
            raw = self._resolve_fn(candidate)
          resolved = _coerce_saved_place(raw, candidate)
        except Exception:
          with self._lock:
            if req_id == self._request_id:
              self._status = "error"
              self._error = "Place lookup failed"
          continue

        with self._lock:
          if req_id == self._request_id:
            self._resolved_place = resolved
            self._session_token = str(uuid.uuid4())
        continue

      if search_job is not None:
        req_id, query, token = search_job
        try:
          if self._search_takes_token:
            raw = self._search_fn(query, token)
          else:
            raw = self._search_fn(query)
          candidates = _coerce_candidates(raw)
        except Exception:
          with self._lock:
            if req_id == self._request_id:
              self._status = "error"
              self._results = ()
              self._error = "Place search failed"
          continue

        with self._lock:
          if req_id == self._request_id:
            self._results = candidates
            self._last_executed_query = query
            self._status = "ready"
            self._error = None
