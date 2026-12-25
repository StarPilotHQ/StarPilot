"""Google traffic-as-route coloring for the KiaPilot left-quarter map overlay.

Behavior:
- Inactive map (Free Drive, no active route): show surrounding Google traffic tiles.
- Active navigation route: traffic segments serve as the route indicator itself
  (green / amber / red), falling back to blue when traffic info is unavailable.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

TRAFFIC_GREEN = (34, 197, 94, 255)
TRAFFIC_AMBER = (245, 158, 11, 255)
TRAFFIC_RED = (239, 68, 68, 255)
ROUTE_BLUE_FALLBACK = (59, 130, 246, 255)
ROUTE_CASING = (5, 8, 15, 218)

SPEED_COLORS: dict[str, tuple[int, int, int, int]] = {
  "NORMAL": TRAFFIC_GREEN,
  "LOW": TRAFFIC_GREEN,
  "MODERATE": TRAFFIC_AMBER,
  "SLOW": TRAFFIC_AMBER,
  "HEAVY": TRAFFIC_RED,
  "SEVERE": TRAFFIC_RED,
  "TRAFFIC_JAM": TRAFFIC_RED,
}


@dataclass(frozen=True)
class TrafficSegment:
  start_idx: int
  end_idx: int
  color: tuple[int, int, int, int]
  category: str  # "green", "amber", "red", or "blue"


def should_show_tile_traffic(navigation_active: bool) -> bool:
  """Show ambient Google traffic tiles only when NOT on an active route."""
  return not navigation_active


def color_for_speed_category(category: str | None) -> tuple[int, int, int, int]:
  if not category:
    return ROUTE_BLUE_FALLBACK
  return SPEED_COLORS.get(str(category).upper(), ROUTE_BLUE_FALLBACK)


def color_for_delay_ratio(duration_s: float | None, static_duration_s: float | None) -> tuple[int, int, int, int]:
  """Zero-extra-cost traffic color from step duration vs staticDuration; blue when unavailable."""
  if duration_s is None or static_duration_s is None or static_duration_s <= 0 or duration_s < 0:
    return ROUTE_BLUE_FALLBACK
  ratio = duration_s / static_duration_s
  if ratio <= 1.15:
    return TRAFFIC_GREEN
  if ratio <= 1.45:
    return TRAFFIC_AMBER
  return TRAFFIC_RED


def _label_for_color(color: tuple[int, int, int, int]) -> str:
  if color == TRAFFIC_GREEN:
    return "green"
  if color == TRAFFIC_AMBER:
    return "amber"
  if color == TRAFFIC_RED:
    return "red"
  return "blue"


def build_traffic_segments(num_points: int, *,
                           intervals: Sequence[dict] | None = None,
                           step_ratios: Sequence[tuple[int, int, float | None, float | None]] | None = None) -> list[TrafficSegment]:
  """Convert route traffic annotations into contiguous colored polyline segments.

  Any uncovered stretch defaults to ROUTE_BLUE_FALLBACK so the active route always stays visible.
  """
  if num_points < 2:
    return []
  last_idx = num_points - 1
  raw: list[TrafficSegment] = []

  if intervals:
    for item in intervals:
      s = max(0, min(last_idx, int(item.get("startPolylinePointIndex", 0))))
      e = max(0, min(last_idx, int(item.get("endPolylinePointIndex", last_idx))))
      if e > s:
        col = color_for_speed_category(item.get("speed"))
        raw.append(TrafficSegment(s, e, col, _label_for_color(col)))
  elif step_ratios:
    for s_idx, e_idx, dur, static_dur in step_ratios:
      s = max(0, min(last_idx, int(s_idx)))
      e = max(0, min(last_idx, int(e_idx)))
      if e > s:
        col = color_for_delay_ratio(dur, static_dur)
        raw.append(TrafficSegment(s, e, col, _label_for_color(col)))

  if not raw:
    return [TrafficSegment(0, last_idx, ROUTE_BLUE_FALLBACK, "blue")]

  # Sort and fill any gaps with blue fallback so the route is never broken.
  raw.sort(key=lambda seg: (seg.start_idx, seg.end_idx))
  filled: list[TrafficSegment] = []
  cursor = 0
  for seg in raw:
    if seg.start_idx > cursor:
      filled.append(TrafficSegment(cursor, seg.start_idx, ROUTE_BLUE_FALLBACK, "blue"))
    start = max(cursor, seg.start_idx)
    if seg.end_idx > start:
      if filled and filled[-1].color == seg.color and filled[-1].end_idx == start:
        prev = filled[-1]
        filled[-1] = TrafficSegment(prev.start_idx, seg.end_idx, prev.color, prev.category)
      else:
        filled.append(TrafficSegment(start, seg.end_idx, seg.color, seg.category))
      cursor = seg.end_idx
  if cursor < last_idx:
    filled.append(TrafficSegment(cursor, last_idx, ROUTE_BLUE_FALLBACK, "blue"))
  return filled
