"""Tesla dash speed match: hold the true speed at which the car's own speedometer shows the set speed.

The Tesla port controls DI_speed.DI_vehicleSpeed (true speed) to the set speed, but the dash shows DI_speed.DI_uiSpeed,
which over-reads by about 1.2 % (a Model 3: +0.3 mph at 30, +0.9 mph at 77). From about 70 mph that
rounds up, so the dash sat one above the set speed. The comma shows the dash's own number (carstate vEgoCluster), and
this learns each car's over-read while driving instead of using a table measured on one car, so other tires, wheels
and models get their own figure.

How: at steady speed the dash number minus the true speed is averaged in 4 m/s bands. A band is used once it has
MIN_SAMPLES; with none learned nothing changes. The held speed is set - over(held), only ever lower than the set
speed and by at most MAX_RATIO of it plus one mph. Only the driver's or the speed-limit controller's selected speed is
corrected, never curve, navigation or other ceilings. Saved per car (its VIN, or its fingerprint when the VIN can't be read) so a drive starts with what earlier ones
learned. Pure Python apart from the file, so it tests on the PC.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

MPH_TO_MS = 0.44704
BAND_MPS = 4.0
BAND_MIN_MPS = 4.0                # bands start at 4 m/s (9 mph); lower speeds are not learned
BANDS = 10                        # up to 44 m/s (98 mph)
MIN_SAMPLES = 600                 # 30 s of steady driving at the planner's 20 Hz before a band is used
MAX_SAMPLES = 20_000              # then a running average over about the last 17 minutes in that band
STEADY_ACCEL = 0.15               # m/s^2: samples only while the speed is steady
MIN_APPLY_MPS = 10.0 * MPH_TO_MS  # below this the correction is under a tenth of a mph: leave stop-and-go alone
MAX_RATIO = 0.03                  # never more than 3 % of the speed + 1 mph (Tesla's over-read is about 1.2 %)
MAX_EXTRA_MPS = 1.0 * MPH_TO_MS
SAVE_EVERY_S = 120.0
TESLA_PLATFORMS = ('TESLA_MODEL_3', 'TESLA_MODEL_Y', 'TESLA_MODEL_X')
VERSION = 1


def default_path() -> Path:
  if os.environ.get('STARPILOT_DASH_SPEED_PATH'):  # tests and tools never touch the car's own file
    return Path(os.environ['STARPILOT_DASH_SPEED_PATH'])
  if os.path.isdir('/data'):
    return Path('/data/starpilot/tesla_dash_speed.json')
  return Path(os.path.expanduser('~/.comma/starpilot/tesla_dash_speed.json'))


def enabled(CP) -> bool:
  """The modern Tesla port with openpilot longitudinal: only it reads DI_uiSpeed and holds a target."""
  try:
    return str(CP.carFingerprint) in TESLA_PLATFORMS and bool(CP.openpilotLongitudinalControl)
  except AttributeError:
    return False


def car_key(CP) -> str:
  """What the saved file is kept under: the VIN, or the fingerprint when the car didn't answer the VIN query (openpilot
  then reports 17 zeros, as on a Model 3 checked on 8 Dec 2026), so a comma moved to another model starts afresh."""
  vin = str(getattr(CP, 'carVin', '') or '')
  if len(vin) == 17 and vin.strip('0'):
    return vin
  fingerprint = str(getattr(CP, 'carFingerprint', '') or '')
  return f'fingerprint:{fingerprint}' if fingerprint else ''


def _band(true_mps: float) -> int | None:
  i = int((true_mps - BAND_MIN_MPS) // BAND_MPS)
  return i if 0 <= i < BANDS else None


def _valid_band(i: int, b: list[float]) -> bool:
  """A saved band as observe() leaves it: its mean speed inside the band and a believable over-read."""
  if len(b) != 3 or not all(math.isfinite(x) for x in b) or not 0 <= b[0] <= MAX_SAMPLES:
    return False
  if b[0] == 0:
    return True
  low = BAND_MIN_MPS + i * BAND_MPS
  return low <= b[1] < low + BAND_MPS and abs(b[2]) <= MAX_RATIO * b[1] + 2 * MAX_EXTRA_MPS


class DashSpeed:
  def __init__(self, vin: str = '', path: Path | None = None, now_s: float = 0.0):
    self.vin = str(vin or '')
    self.path = path if path is not None else default_path()
    # per band: [samples, mean true speed, mean dash - true], m/s
    self.bands = [[0.0, 0.0, 0.0] for _ in range(BANDS)]
    self.dirty = False
    self.last_save_s = now_s
    self._load()

  # ---- learning
  def observe(self, v_ego: float, v_cluster: float, a_ego: float, *, standstill: bool = False) -> None:
    """One carState sample. v_cluster is the dash's own number (vEgoCluster) in m/s."""
    if standstill or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in (v_ego, v_cluster, a_ego)):
      return
    if abs(a_ego) > STEADY_ACCEL or v_cluster <= 0 or v_cluster == v_ego:  # equal = the port's fallback, not the dash
      return
    band = _band(v_ego)
    if band is None:
      return
    over = v_cluster - v_ego
    if abs(over) > MAX_RATIO * v_ego + 2 * MAX_EXTRA_MPS:  # a stale or glitched dash number
      return
    b = self.bands[band]
    n = min(b[0] + 1.0, MAX_SAMPLES)
    b[1] += (v_ego - b[1]) / n
    b[2] += (over - b[2]) / n
    b[0] = n
    self.dirty = True

  def learned(self) -> list[tuple[float, float]]:
    """(mean true speed, mean over-read) of the bands that have enough samples, slowest first."""
    return [(b[1], b[2]) for b in self.bands if b[0] >= MIN_SAMPLES]

  def overread_mps(self, true_mps: float) -> float:
    """How far this car's dash reads above a true speed (m/s), from what it has learned; 0 before that."""
    points = self.learned()
    if not points or not math.isfinite(true_mps) or true_mps <= 0:
      return 0.0
    if true_mps <= points[0][0]:
      over = points[0][1] * true_mps / points[0][0]
    elif true_mps >= points[-1][0]:
      over = points[-1][1] * true_mps / points[-1][0]
    else:
      over = points[-1][1]
      for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
        if true_mps <= x1 and x1 > x0:
          over = y0 + (y1 - y0) * (true_mps - x0) / (x1 - x0)
          break
    return min(max(over, 0.0), MAX_RATIO * true_mps + MAX_EXTRA_MPS)

  def planner_target(self, selected_mps: float) -> float:
    """True speed to hold so the dash shows selected_mps: the fixed point of target + over(target) == selected."""
    if not math.isfinite(selected_mps) or selected_mps < MIN_APPLY_MPS:
      return selected_mps
    target = selected_mps
    for _ in range(4):  # the over-read is nearly proportional; two passes are within 1e-4 m/s
      target = selected_mps - self.overread_mps(target)
    return min(target, selected_mps)

  # ---- saving
  def _load(self) -> None:
    if not self.vin:  # no car key: learn for this drive only
      return
    try:
      data = json.loads(self.path.read_text())
      if data.get('version') != VERSION or data.get('vin') != self.vin or len(data.get('bands', ())) != BANDS:
        return
      bands = [[float(x) for x in b] for b in data['bands']]
      if all(_valid_band(i, b) for i, b in enumerate(bands)):
        self.bands = bands
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
      pass

  def maybe_save(self, now_s: float, *, force: bool = False) -> bool:
    if not self.vin:
      return False
    if not self.dirty or (not force and now_s - self.last_save_s < SAVE_EVERY_S):
      return False
    self.last_save_s = now_s
    try:
      self.path.parent.mkdir(parents=True, exist_ok=True)
      tmp = self.path.with_suffix('.tmp')
      tmp.write_text(json.dumps({'version': VERSION, 'vin': self.vin, 'bands': self.bands}))
      os.replace(tmp, self.path)
      self.dirty = False
      return True
    except OSError:
      return False
