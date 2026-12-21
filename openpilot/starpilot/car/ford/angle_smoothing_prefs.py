"""Persistent user preference storage for Ford Angle Anti-Weave Smoothing (BluePilot #171).

Stored in `/data/starpilot/aviator-angle-smoothing.json` so no C++ `params_keys.h`
rebuild is required while staying atomic, readable by both card (3 s poll) and Stratosphere.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from openpilot.starpilot.car.ford.angle_smoothing import MENU_DEFAULT, MENU_MAX, MENU_MIN

SMOOTHING_PREFS_FILENAME = "aviator-angle-smoothing.json"


def _default_storage_root() -> Path:
  from openpilot.starpilot.storage import starpilot_storage_root
  return starpilot_storage_root()


def clamp_menu(value: Any, fallback: float = MENU_DEFAULT) -> float:
  try:
    v = float(value)
  except (TypeError, ValueError):
    return fallback
  if v != v:  # NaN
    return fallback
  return round(min(MENU_MAX, max(MENU_MIN, v)), 2)


def read_angle_smoothing_prefs(storage_root: Path | None = None) -> tuple[bool, float]:
  """Return (enabled, menu_strength) — defaults to (True, 1.6) when no file exists."""
  root = storage_root if storage_root is not None else _default_storage_root()
  path = root / SMOOTHING_PREFS_FILENAME
  if not path.is_file():
    return True, MENU_DEFAULT
  try:
    raw = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    if isinstance(raw, dict):
      enabled = bool(raw.get("enabled", True))
      menu = clamp_menu(raw.get("menu", MENU_DEFAULT))
      return enabled, menu
  except Exception:
    pass
  return True, MENU_DEFAULT


def write_angle_smoothing_prefs(
  *,
  enabled: bool,
  menu: float,
  storage_root: Path | None = None,
) -> dict[str, Any]:
  root = storage_root if storage_root is not None else _default_storage_root()
  path = root / SMOOTHING_PREFS_FILENAME
  clean = {"enabled": bool(enabled), "menu": clamp_menu(menu)}
  path.parent.mkdir(parents=True, exist_ok=True)
  tmp = path.with_suffix(".json.tmp")
  tmp.write_text(json.dumps(clean, indent=2) + "\n", encoding="utf-8")
  os.replace(tmp, path)
  return clean
