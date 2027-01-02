"""Strict optional saved Sentry motion policy; no legacy-key adoption."""

from dataclasses import dataclass, field
import json
import math
import re
from typing import Any

from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.sentry_mode.policy import Settings


KEY = "SentryMotionPreferences"
MAX_BYTES = 1024
MAX_QUIET_WIFI = 8
NETWORK_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
ALERT_DEFAULTS = {"approach": False, "linger": False, "impact": True, "vehicle": False, "obstruction": False, "cabin": False}
LIMITS = {
  "person_score": (35, 25, 85, 5, "%"),
  "growth": (35, 20, 100, 5, "%"),
  "duration": (15, 5, 120, 5, "s"),
  "vehicle_score": (70, 70, 95, 5, "%"),
  "vehicle_growth": (50, 50, 100, 5, "%"),
  "obstruction_delay": (8, 5, 60, 1, "s"),
  "threshold": (20, 10, 100, 5, "g"),
  "cooldown": (0, 0, 60, 1, "min"),
}


@dataclass(frozen=True)
class Preferences:
  enabled: bool = False
  settings: Settings = field(default_factory=Settings)
  live: bool = False
  approach: bool = False
  linger: bool = False
  impact: bool = True
  vehicle: bool = False
  obstruction: bool = False
  cabin: bool = False
  growth: int = 35
  duration: int = 15
  threshold: int = 20
  person_score: int = 35
  vehicle_score: int = 70
  vehicle_growth: int = 50
  obstruction_delay: int = 8
  cooldown: int = 0
  quiet_wifi: tuple[str, ...] = ()  # networkd IDs of the saved networks where Sentry stays off


@dataclass(frozen=True)
class SavedPreferences:
  raw: bytes | None
  readable: bool
  valid: bool
  preferences: Preferences = field(default_factory=Preferences)


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
  result: dict[str, object] = {}
  for key, value in pairs:
    if key in result:
      raise ValueError("duplicate Sentry preference")
    result[key] = value
  return result


def _valid_networks(value: object) -> bool:
  return (isinstance(value, (list, tuple)) and len(value) <= MAX_QUIET_WIFI and
          all(type(item) is str and NETWORK_ID.fullmatch(item) for item in value) and list(value) == sorted(set(value)))


def decode(raw: bytes) -> Preferences | None:
  if len(raw) > MAX_BYTES:
    return None
  try:
    data = json.loads(raw, object_pairs_hook=_unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
    if not isinstance(data, dict) or set(data) - {"live", "quietWifi", *ALERT_DEFAULTS, *LIMITS} != {"version", "enabled", "sensitivity", "warningTimeSeconds"}:
      return None
    if type(data["version"]) is not int or data["version"] != 1 or type(data["enabled"]) is not bool:
      return None
    if any(type(data.get(key, False)) is not bool for key in ("live", *ALERT_DEFAULTS)):
      return None
    if not _valid_networks(data.get("quietWifi", [])):
      return None
    limits = {k: data.get(k, spec[0]) for k, spec in LIMITS.items()}
    if any(type(v) is not int or not LIMITS[k][1] <= v <= LIMITS[k][2] for k, v in limits.items()):
      return None
    # Older documents shared the approach limit between people and vehicles.
    if "vehicle_growth" not in data:
      limits["vehicle_growth"] = max(50, limits["growth"])
    sensitivity, warning = data["sensitivity"], data["warningTimeSeconds"]
    if (type(sensitivity) not in (float, int) or type(warning) not in (float, int) or
        not math.isfinite(sensitivity) or not math.isfinite(warning)):
      return None
    return Preferences(data["enabled"], Settings(float(sensitivity), float(warning)), data.get("live", False),
                       **{k: data.get(k, default) for k, default in ALERT_DEFAULTS.items()}, **limits,
                       quiet_wifi=tuple(data.get("quietWifi", [])))
  except (UnicodeDecodeError, ValueError, TypeError, OverflowError, RecursionError):
    return None


def encode(preferences: Preferences) -> bytes:
  if not isinstance(preferences, Preferences) or type(preferences.enabled) is not bool or type(preferences.live) is not bool:
    raise ValueError("invalid Sentry preferences")
  settings = Settings(preferences.settings.sensitivity, preferences.settings.warning_time_seconds)
  data = {"version": 1, "enabled": preferences.enabled,
          "sensitivity": settings.sensitivity, "warningTimeSeconds": settings.warning_time_seconds}
  for key, default in ALERT_DEFAULTS.items():
    value = getattr(preferences, key)
    if type(value) is not bool:
      raise ValueError("invalid Sentry alert")
    if value != default:
      data[key] = value
  for key, (default, low, high, _, _) in LIMITS.items():
    value = getattr(preferences, key)
    if type(value) is not int or not low <= value <= high:
      raise ValueError("invalid Sentry limit")
    if value != default or (key == "vehicle_growth" and preferences.growth > 50):
      data[key] = value
  if preferences.live:
    data["live"] = True
  if not _valid_networks(preferences.quiet_wifi):
    raise ValueError("invalid Sentry networks")
  if preferences.quiet_wifi:
    data["quietWifi"] = list(preferences.quiet_wifi)
  raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
  if len(raw) > MAX_BYTES:
    raise ValueError("oversized Sentry preferences")
  return raw


def read_preferences(params: Any) -> SavedPreferences:
  raw, readable = read_saved(params, KEY, MAX_BYTES)
  if not readable:
    return SavedPreferences(raw, False, False)
  if raw is None:
    return SavedPreferences(None, True, True)
  preferences = decode(raw)
  return SavedPreferences(raw, True, preferences is not None, preferences or Preferences())


def enabled(params: Any) -> bool:
  saved = read_preferences(params)
  return saved.readable and saved.valid and saved.preferences.enabled
