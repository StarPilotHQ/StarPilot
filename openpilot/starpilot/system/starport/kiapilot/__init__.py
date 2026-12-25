"""KiaPilot modular StarPort Android Auto UI for 2022 Kia EV6 (8:3 ultrawide)."""

from __future__ import annotations

import os
from pathlib import Path

from openpilot.starpilot.system.starport.kiapilot.state import (
  MAX_FILE_BYTES,
  MAX_STORED_TRIPS,
  MIN_RECAP_DISTANCE_M,
  PARK_SPEED_THRESHOLD_MPS,
  RECAP_COUNTDOWN_S,
  SCHEMA_VERSION,
  WEEKLY_DAYS,
  DaySummary,
  KiaPilotSnapshot,
  KiaPilotStore,
  ParkedScreen,
  PersistedKiaData,
  SavedPlace,
  SpeedBand,
  TripRecap,
  TripTracker,
  WeeklySummary,
  build_weekly_summary,
  compute_smoothness_score,
  is_alert_active,
  is_parked_safe,
)
from openpilot.starpilot.system.starport.kiapilot.traffic_route import (
  ROUTE_COLOR_FALLBACK,
  ROUTE_COLOR_JAM,
  ROUTE_COLOR_NORMAL,
  ROUTE_COLOR_SLOW,
  PlaceCandidate,
  PlacesSearchWorker,
  SearchSnapshot,
  TrafficInterval,
  TrafficSegment,
  TrafficSummary,
  build_traffic_segments,
  remap_intervals,
  sanitize_search_query,
  should_show_offroute_traffic_layer,
  summarize_traffic,
  traffic_color_for_speed,
)

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
EV6_REAR_ASSET = ASSETS_DIR / "ev6_yacht_blue_rear.png"


# Enabled by default on the KiaPilot fork; set KIAPILOT_UI=0 to fall back to stock StarPort.
def kiapilot_ui_enabled() -> bool:
  return os.environ.get("KIAPILOT_UI", "1").strip().lower() not in ("0", "false", "no", "off")


__all__ = [
  "ASSETS_DIR",
  "EV6_REAR_ASSET",
  "MAX_FILE_BYTES",
  "MAX_STORED_TRIPS",
  "MIN_RECAP_DISTANCE_M",
  "PARK_SPEED_THRESHOLD_MPS",
  "RECAP_COUNTDOWN_S",
  "ROUTE_COLOR_FALLBACK",
  "ROUTE_COLOR_JAM",
  "ROUTE_COLOR_NORMAL",
  "ROUTE_COLOR_SLOW",
  "SCHEMA_VERSION",
  "WEEKLY_DAYS",
  "DaySummary",
  "KiaPilotSnapshot",
  "KiaPilotStore",
  "ParkedScreen",
  "PersistedKiaData",
  "PlaceCandidate",
  "PlacesSearchWorker",
  "SavedPlace",
  "SearchSnapshot",
  "SpeedBand",
  "TrafficInterval",
  "TrafficSegment",
  "TrafficSummary",
  "TripRecap",
  "TripTracker",
  "WeeklySummary",
  "build_traffic_segments",
  "build_weekly_summary",
  "compute_smoothness_score",
  "is_alert_active",
  "is_parked_safe",
  "kiapilot_ui_enabled",
  "remap_intervals",
  "sanitize_search_query",
  "should_show_offroute_traffic_layer",
  "summarize_traffic",
  "traffic_color_for_speed",
]
