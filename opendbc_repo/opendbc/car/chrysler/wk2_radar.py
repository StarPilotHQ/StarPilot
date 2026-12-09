"""Jeep Grand Cherokee 2019-21 (WK2) fusion-radar decoder and phantom filter.

Only used for WK2 2019-21 fingerprints with alpha longitudinal enabled. The
private fusion DBC's LAT_DIST scale is wrong for this radar (it decodes to
about -995 m), and the ten c_/d_ message slots are not stable track IDs: objects
move between slots. Publishing those slots directly is what produced the
phantom leads in https://github.com/commaai/openpilot/issues/26842.

This module decodes the raw frames, re-associates slot measurements into
stable tracks, and only publishes tracks that are persistent and whose range
changes consistently with the radar's own reported range rate. Mirror ghosts
and multipath returns fail that consistency check. Downstream consumers still
never let radar act alone: radard only uses radar to refine a vision lead, and
the planner only uses stationary radar objects to limit acceleration.

Decoding, measured on 2026-11-28 WK2 routes:
  c_ LONG_DIST  bits 34|11 Motorola, 1/16 m/LSB. Calibrated on ~1,560 stationary
                roadside tracks: with the DBC's 0.073 m/LSB their range closed at
                1.164x GPS-corrected ego speed. Matches vision leads within 0.6 m at 3-8 m.
  c_ bearing    bits 18|11 Motorola (the DBC's LAT_DIST), ~-0.0256 deg/LSB,
                zero at raw 1034, positive raw delta = right of center. Fitted with
                oncoming-lane clustering (vision leads give ~-0.021, wide spread);
                the larger value keeps off-path objects further from the path.
  d_ REL_SPEED  bits 17|10 Motorola, 0.25 m/s/LSB, zero at raw 512. Agrees with
                the LONG_DIST derivative to 1% over ~3,900 tracks.
"""
import math
from dataclasses import dataclass, field

C_ADDRS = tuple(range(0x2C2, 0x2D4 + 2, 2))
D_ADDRS = tuple(range(0x2A2, 0x2B4 + 2, 2))
RADAR_BUS = 1

LONG_DIST_SCALE = 0.0625
BEARING_ZERO_RAW = 1034
BEARING_RAD_PER_LSB = math.radians(-0.0256)
REL_SPEED_SCALE = 0.25
REL_SPEED_OFFSET = -128.

MIN_RANGE = 1.5
MAX_RANGE = 150.
MAX_BEARING = math.radians(12.)

# Association gates between a slot measurement and a predicted track.
GATE_RANGE = 2.5
GATE_LATERAL = 2.0
GATE_SPEED = 2.0

# Track confirmation: persistent and kinematically self-consistent.
CONFIRM_HITS = 10            # ~0.4 s at 25 Hz
MAX_MISSES = 5               # consecutive radar cycles without a match
RANGE_RATE_ALPHA = 0.15      # EWMA on measured range rate
MAX_RATE_RESIDUAL = 1.5      # m/s between d(range)/dt and reported REL_SPEED
MIN_CYCLE_DT = 0.02
MAX_CYCLE_DT = 0.2


@dataclass
class Measurement:
  d_rel: float
  y_rel: float
  v_rel: float


def decode_c(dat: bytes) -> tuple[float, float] | None:
  """Return (range, lateral) from a c_ frame, or None when the slot is empty/out of view."""
  if len(dat) < 6:
    return None
  long_dist = (((dat[4] & 0x07) << 8) | dat[5]) * LONG_DIST_SCALE
  bearing = ((((dat[2] & 0x07) << 8) | dat[3]) - BEARING_ZERO_RAW) * BEARING_RAD_PER_LSB
  if not MIN_RANGE <= long_dist <= MAX_RANGE or abs(bearing) > MAX_BEARING:
    return None
  # Bearing is right-positive in raw counts; the scale is negative so y is left-positive.
  return long_dist, long_dist * math.tan(bearing)


def decode_d(dat: bytes) -> float | None:
  if len(dat) < 4:
    return None
  return (((dat[2] & 0x03) << 8) | dat[3]) * REL_SPEED_SCALE + REL_SPEED_OFFSET


@dataclass
class Track:
  track_id: int
  meas: Measurement
  t: float
  hits: int = 1
  misses: int = 0
  range_rate: float | None = None
  rate_residual: float = field(default=float('inf'))

  @property
  def confirmed(self) -> bool:
    return self.hits >= CONFIRM_HITS and self.rate_residual <= MAX_RATE_RESIDUAL

  def predict(self, t: float) -> float:
    return self.meas.d_rel + self.meas.v_rel * (t - self.t)

  def update(self, meas: Measurement, t: float) -> None:
    dt = t - self.t
    if MIN_CYCLE_DT <= dt <= MAX_CYCLE_DT:
      rate = (meas.d_rel - self.meas.d_rel) / dt
      self.range_rate = rate if self.range_rate is None else self.range_rate + RANGE_RATE_ALPHA * (rate - self.range_rate)
      residual = abs(self.range_rate - meas.v_rel)
      self.rate_residual = residual if math.isinf(self.rate_residual) else \
        self.rate_residual + RANGE_RATE_ALPHA * (residual - self.rate_residual)
    self.meas = meas
    self.t = t
    self.hits += 1
    self.misses = 0


class Wk2RadarTracker:
  """Turns per-slot measurements into persistent, kinematically consistent tracks."""

  def __init__(self):
    self.tracks: dict[int, Track] = {}
    self.next_id = 0
    self.slot_c: dict[int, tuple[float, float] | None] = {}
    self.slot_v: dict[int, float | None] = {}

  def reset(self) -> None:
    self.tracks.clear()
    self.slot_c.clear()
    self.slot_v.clear()

  def add_frame(self, address: int, dat: bytes) -> None:
    if address in C_ADDRS:
      self.slot_c[C_ADDRS.index(address)] = decode_c(dat)
    elif address in D_ADDRS:
      self.slot_v[D_ADDRS.index(address)] = decode_d(dat)

  def measurements(self) -> list[Measurement]:
    out = []
    for slot, pos in self.slot_c.items():
      v_rel = self.slot_v.get(slot)
      if pos is not None and v_rel is not None:
        out.append(Measurement(pos[0], pos[1], v_rel))
    return out

  def step(self, t: float) -> list[Track]:
    """Associate the current cycle's measurements; return confirmed tracks."""
    pending = self.measurements()
    # A slot that stops reporting must miss, not replay its last measurement.
    self.slot_c.clear()
    self.slot_v.clear()
    candidates = []
    for tid, trk in self.tracks.items():
      d_pred = trk.predict(t)
      for i, m in enumerate(pending):
        dd, dy, dv = abs(m.d_rel - d_pred), abs(m.y_rel - trk.meas.y_rel), abs(m.v_rel - trk.meas.v_rel)
        if dd < GATE_RANGE and dy < GATE_LATERAL and dv < GATE_SPEED:
          candidates.append((dd / GATE_RANGE + dy / GATE_LATERAL + dv / GATE_SPEED, tid, i))

    matched_tracks, matched_meas = set(), set()
    for _, tid, i in sorted(candidates):
      if tid in matched_tracks or i in matched_meas:
        continue
      self.tracks[tid].update(pending[i], t)
      matched_tracks.add(tid)
      matched_meas.add(i)

    for tid in list(self.tracks):
      if tid not in matched_tracks:
        self.tracks[tid].misses += 1
        if self.tracks[tid].misses > MAX_MISSES:
          del self.tracks[tid]

    for i, m in enumerate(pending):
      if i not in matched_meas:
        self.tracks[self.next_id] = Track(self.next_id, m, t)
        self.next_id = (self.next_id + 1) % 1_000_000

    return [trk for trk in self.tracks.values() if trk.confirmed and trk.misses == 0]
