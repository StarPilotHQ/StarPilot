"""Live Radar for the Tesla pre-AP Bosch radar: what the radar reports, for the Live Radar screen.

Port of NAP naponsp-alpha-prebuilt selfdrive/ui/radar/bosch_status.py (BoschRadarMonitor). It reads, and never sends:
  - the radar's tracks as card publishes them (radarTracks), so the lateral offset and upside-down setting are already
    applied exactly as openpilot uses them;
  - from the raw radar bus: 0x301 SGU lamps (HW fail, SGU fail, sensor dirty), the 0x501 alert matrix, and 0x2A9 (the
    car configuration the radar is sent: 4WD, position, EPAS type), which also shows the gateway feed is running.

Unlike NAP it never decodes or shows a VIN: 0x2B9 is ignored and the donor VIN is not read. The radar's VIN verdict is
shown only as the 0x501 vinValidity alert. Pure Python (no raylib, no messaging) so it is tested anywhere.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from openpilot.system.ui.lib.multilang import tr_noop

RADAR_BUS = 1
ADDR_SGU, ADDR_POINT0, ADDR_ALERT, ADDR_CAR_CONFIG = 0x301, 0x310, 0x501, 0x2A9
ADDRS = frozenset((ADDR_SGU, ADDR_POINT0, ADDR_ALERT, ADDR_CAR_CONFIG))

# DBC TeslaRadarSguInfo / TeslaRadarAlertMatrix (little-endian bit index).
SGU_DIRTY_BIT, SGU_HW_FAIL_BIT, SGU_FAIL_BIT = 44, 45, 46
ALERT_BITS: tuple[tuple[int, str], ...] = (
  (3, "adjustmentNotDone"), (4, "adjustmentReq"), (5, "adjustmentNotOk"), (6, "sensorBlinded"), (8, "configMismatch"),
  (11, "espMIA"), (12, "gtwMIA"), (13, "sccmMIA"), (36, "vinValidity"), (41, "xwdValidity"),
  (60, "radPositionMismatch"), (61, "strRackMismatch"),
)
# The alerts that mean "the radar refuses this car" (NAP's reject chips), with their short chip text.
REJECT_CHIPS = (("vinValidity", "VIN"), ("xwdValidity", "XWD"), ("radPositionMismatch", "POS"), ("strRackMismatch", "RACK"))

FREEZE_HOLD_S = 5.0
FREEZE_MIN_TRACKS = 4
# NAP's alignment area: a target 2.5-14.5 m ahead, within 1 m of the center line.
ALIGN_D_MIN, ALIGN_D_MAX, ALIGN_Y_MAX = 2.5, 14.5, 1.0
# Data older than this is shown as stale (the radar sends 0x301 at ~10 Hz, card publishes tracks at 20 Hz).
STALE_S = 1.0

# State labels, worst first (NAP health_label order).
WAIT_GTW, FAULT, FROZEN, CAN_ERROR, REJECTED, SGU_FAULT, UNAVAILABLE, NO_TRACKS, LIVE = (
  tr_noop("Waiting for gateway"), tr_noop("Fault"), tr_noop("Frozen"), tr_noop("CAN error"), tr_noop("Rejected"),
  tr_noop("SGU fault"), tr_noop("Unavailable"), tr_noop("No tracks"), tr_noop("Live"))
OK_STATES = frozenset((LIVE,))
WARN_STATES = frozenset((WAIT_GTW, REJECTED, SGU_FAULT, UNAVAILABLE))


def radar_bus(src: int) -> bool:
  """Bus 1 as received, and the panda's own sends on bus 1 (src 129)."""
  return (int(src) & 0x7F) == RADAR_BUS


def _bit(dat: bytes, index: int) -> bool:
  byte_i, bit_i = divmod(index, 8)
  return byte_i < len(dat) and bool((dat[byte_i] >> bit_i) & 1)


def decode_car_config(dat: bytes) -> tuple[bool, int, int]:
  """0x2A9 GTW_carConfig as sent to the radar: (4WD, radar position, EPAS type)."""
  lo = int.from_bytes(dat[:4], "little")
  hi = int.from_bytes(dat[4:8], "little")
  return bool(lo & 0x08), (hi >> 4) & 0x03, (hi >> 12) & 0x07


@dataclass(frozen=True)
class RadarTrack:
  track_id: int
  d_rel: float
  y_rel: float
  v_rel: float
  measured: bool

  @property
  def in_align_area(self) -> bool:
    return ALIGN_D_MIN <= self.d_rel <= ALIGN_D_MAX and abs(self.y_rel) <= ALIGN_Y_MAX


@dataclass(frozen=True)
class LiveRadarStatus:
  tracks: tuple[RadarTrack, ...] = ()
  hw_fail: bool = False
  sgu_fail: bool = False
  dirty: bool = False
  alerts: tuple[str, ...] = ()
  table_frozen: bool = False
  can_error: bool = False
  radar_fault: bool = False
  radar_unavailable: bool = False
  awd: bool | None = None
  position: int | None = None
  epas_type: int | None = None
  gtw_live: bool = False
  unique_raw: int = 0
  sgu_age_s: float | None = None
  tracks_age_s: float | None = None

  @property
  def rejects(self) -> tuple[str, ...]:
    return tuple(short for key, short in REJECT_CHIPS if key in self.alerts)

  @property
  def state(self) -> str:
    if not self.gtw_live and not self.tracks:
      return WAIT_GTW
    if self.radar_fault or self.hw_fail:
      return FAULT
    if self.table_frozen:
      return FROZEN
    if self.can_error:
      return CAN_ERROR
    if self.rejects:
      return REJECTED
    if self.sgu_fail:
      return SGU_FAULT
    if self.radar_unavailable:
      return UNAVAILABLE
    if not self.tracks:
      return NO_TRACKS
    return LIVE

  def align_tracks(self) -> tuple[RadarTrack, ...]:
    return tuple(t for t in self.tracks if t.in_align_area)

  def closest(self, tracks=None) -> RadarTrack | None:
    pool = self.tracks if tracks is None else tracks
    return min(pool, key=lambda t: t.d_rel, default=None)


class LiveRadarMonitor:
  def __init__(self):
    self._status = LiveRadarStatus()
    self._fingerprints: deque[tuple[float, tuple]] = deque()
    self._raw_seen: deque[tuple[float, bytes]] = deque()
    self._last_sgu_t: float | None = None
    self._last_tracks_t: float | None = None

  @property
  def status(self) -> LiveRadarStatus:
    return self._status

  def update(self, now: float, can_frames=(), radar_tracks=None) -> LiveRadarStatus:
    """`can_frames`: (address, data, src) tuples; `radar_tracks`: the latest radarTracks (car.RadarData) or None."""
    s = self._status
    hw_fail, sgu_fail, dirty, alerts = s.hw_fail, s.sgu_fail, s.dirty, s.alerts
    awd, position, epas_type, gtw_live = s.awd, s.position, s.epas_type, s.gtw_live
    can_error, radar_fault, radar_unavailable, tracks = s.can_error, s.radar_fault, s.radar_unavailable, s.tracks

    for addr, dat, src in can_frames:
      if addr not in ADDRS or not radar_bus(src):
        continue
      dat = bytes(dat)
      if addr == ADDR_SGU:
        hw_fail, sgu_fail, dirty = _bit(dat, SGU_HW_FAIL_BIT), _bit(dat, SGU_FAIL_BIT), _bit(dat, SGU_DIRTY_BIT)
        self._last_sgu_t = now
      elif addr == ADDR_ALERT:
        alerts = tuple(name for bit_i, name in ALERT_BITS if _bit(dat, bit_i))
      elif addr == ADDR_CAR_CONFIG and len(dat) >= 8:
        awd, position, epas_type = decode_car_config(dat)
        gtw_live = True
      elif addr == ADDR_POINT0:
        self._raw_seen.append((now, dat[:6]))

    if radar_tracks is not None:
      errors = radar_tracks.errors
      can_error, radar_fault = bool(errors.canError), bool(errors.radarFault)
      radar_unavailable = bool(errors.radarUnavailableTemporary)
      tracks = tuple(RadarTrack(int(p.trackId), float(p.dRel), float(p.yRel), float(p.vRel),
                                 bool(p.deprecated.measured))
                     for p in radar_tracks.points)
      self._last_tracks_t = now
      self._fingerprints.append((now, tuple((t.track_id, round(t.d_rel, 1), round(t.v_rel, 1)) for t in tracks)))

    for window in (self._raw_seen, self._fingerprints):
      while window and now - window[0][0] > FREEZE_HOLD_S:
        window.popleft()

    # NAP: four or more tracks that have not moved at all for 5 s means the radar's table has frozen.
    table_frozen = False
    if self._fingerprints and len(tracks) >= FREEZE_MIN_TRACKS:
      latest = self._fingerprints[-1][1]
      table_frozen = (now - self._fingerprints[0][0] >= FREEZE_HOLD_S - 1e-3 and bool(latest) and
                      all(fp == latest for _, fp in self._fingerprints))

    self._status = LiveRadarStatus(
      tracks=tracks, hw_fail=hw_fail, sgu_fail=sgu_fail, dirty=dirty, alerts=alerts, table_frozen=table_frozen,
      can_error=can_error, radar_fault=radar_fault, radar_unavailable=radar_unavailable, awd=awd, position=position,
      epas_type=epas_type, gtw_live=gtw_live, unique_raw=len({payload for _, payload in self._raw_seen}),
      sgu_age_s=None if self._last_sgu_t is None else now - self._last_sgu_t,
      tracks_age_s=None if self._last_tracks_t is None else now - self._last_tracks_t)
    return self._status
