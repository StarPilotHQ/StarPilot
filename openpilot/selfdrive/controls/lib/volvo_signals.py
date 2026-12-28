"""Volvo V40: mapped traffic lights ahead, for OP's stop braking.

The driving model sees a red light only 4-5 s ahead (routes 37/38/3e), too late at 50 km/h for the V40's 2-3 s brake
build-up. OpenStreetMap has the lights where the driver stops (4-5 m from the mapped node on routes 37 and 3e). The
list lives on the device only (SIGNALS_PATH, a JSON file built on-device from OpenStreetMap): {"signals": [[lat, lon], ...]}.
A light counts as ahead when it is within AHEAD_M in front along the GPS bearing and near the line of travel. It can't
tell red from green: the model still decides whether to stop; the map gives the distance and an early heads-up.
"""
import json
import math
import os
import time

SIGNALS_PATH = "/data/volvo_c1_signals.json"
AHEAD_M = 250.
CROSS_MIN_M = 12.  # off the line of travel: at least this, or CROSS_FRACTION of the distance ahead
CROSS_FRACTION = 0.15
MIN_SPEED = 3.  # m/s, below it the GPS bearing isn't reliable
MAX_ACCURACY_M = 15.
RELOAD_S = 10.
M_PER_DEG = 111320.


def ahead_m(lat: float, lon: float, bearing_deg: float, signals) -> float:
  """Distance along the bearing to the nearest light ahead near the line of travel; 0 when none."""
  b = math.radians(bearing_deg)
  sin_b, cos_b = math.sin(b), math.cos(b)
  m_per_deg_lon = M_PER_DEG * math.cos(math.radians(lat))
  span_lat, span_lon = AHEAD_M / M_PER_DEG, AHEAD_M / max(m_per_deg_lon, 1.)
  best = 0.
  for s_lat, s_lon in signals:
    if abs(s_lat - lat) > span_lat or abs(s_lon - lon) > span_lon:
      continue
    north, east = (s_lat - lat) * M_PER_DEG, (s_lon - lon) * m_per_deg_lon
    along = east * sin_b + north * cos_b
    cross = abs(east * cos_b - north * sin_b)
    if 0. < along <= AHEAD_M and cross <= max(CROSS_MIN_M, CROSS_FRACTION * along) and (best == 0. or along < best):
      best = along
  return best


class SignalLocator:
  def __init__(self, path: str = SIGNALS_PATH):
    self.path = path
    self.signals: list = []
    self.mtime = None
    self.checked = -RELOAD_S
    self.value = 0.

  def reload(self, now: float) -> None:
    if now - self.checked < RELOAD_S:
      return
    self.checked = now
    try:
      mtime = os.path.getmtime(self.path)
      if mtime != self.mtime:
        with open(self.path) as f:
          self.signals = [(float(a), float(b)) for a, b in json.load(f)["signals"]]
        self.mtime = mtime
    except (OSError, ValueError, KeyError, TypeError):
      self.signals, self.mtime = [], None

  def update(self, has_fix: bool, lat: float, lon: float, bearing_deg: float, speed: float, accuracy_m: float,
             now: float | None = None) -> float:
    self.reload(time.monotonic() if now is None else now)
    return self.locate(has_fix, lat, lon, bearing_deg, speed, accuracy_m)

  def locate(self, has_fix, lat, lon, bearing_deg, speed, accuracy_m):
    ok = (has_fix and self.signals and speed >= MIN_SPEED and 0. < accuracy_m <= MAX_ACCURACY_M and
          math.isfinite(lat) and math.isfinite(lon) and math.isfinite(bearing_deg))
    self.value = ahead_m(lat, lon, bearing_deg, self.signals) if ok else 0.
    return self.value
