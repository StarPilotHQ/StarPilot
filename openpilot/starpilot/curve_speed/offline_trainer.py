"""Parked offline rlog/qlog pre-training for Curve Speed Controller comfort calibration."""

from __future__ import annotations

import bz2
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
import io
from pathlib import Path
import time

from openpilot.starpilot.curve_speed.learning import LearnedCurve, MAX_COMFORT, MIN_CURVATURE, finite_number
from openpilot.starpilot.curve_speed.runtime import CRUISING_SPEED, LEAD_CLEAR_NS


DEFAULT_MAX_SEGMENTS = 40
DEFAULT_DEADLINE_S = 15.0
MAX_LOG_BYTES = 64 * 1024 * 1024
EVAL_INTERVAL_NS = 50_000_000
MAX_GAP_NS = 600_000_000
SIGNAL_FRESH_NS = 1_000_000_000
OFFLINE_SETTLE_NS = 1_000_000_000
OFFLINE_MIN_CURVE_ACCEL = 1.25
OFFLINE_MAX_CURVE_ACCEL = 3.5
OFFLINE_MAX_BRAKE_ACCEL = -2.5
LEAD_CLEAR_DIST_M = 50.0
TARGET_PROGRESS = 95.0

# Prefer qlog (10 Hz carState/controlsState, 4 Hz radarState, ~15x smaller & 5x faster than rlog).
LOG_CANDIDATES = ('qlog.zst', 'qlog.bz2', 'qlog', 'rlog.zst', 'rlog.bz2', 'rlog')


@dataclass(frozen=True)
class OfflineTrainResult:
  curve: LearnedCurve
  segments_scanned: int
  samples_added: int


def discover_segments(log_root: Path, *, max_segments: int = DEFAULT_MAX_SEGMENTS) -> list[Path]:
  """Find newest closed route segments (skipping active .lock segments)."""
  if max_segments <= 0 or not log_root.is_dir():
    return []
  found: list[tuple[int, Path]] = []
  try:
    entries = list(log_root.iterdir())
  except OSError:
    return []
  for entry in entries:
    try:
      if not entry.is_dir() or (entry / '.lock').exists():
        continue
      for filename in LOG_CANDIDATES:
        candidate = entry / filename
        if candidate.is_file() and not candidate.is_symlink():
          stat = candidate.stat()
          if 0 < stat.st_size <= MAX_LOG_BYTES:
            found.append((stat.st_mtime_ns, candidate))
            break
    except OSError:
      continue
  found.sort(key=lambda item: item[0], reverse=True)
  return [path for _mtime, path in found[:max_segments]]


def iter_log_events(path: Path) -> Iterator[object]:
  """Stream Cap'n Proto Event records from a local rlog/qlog file safely."""
  import capnp
  from openpilot.cereal import log as capnp_log
  try:
    raw = path.read_bytes()
    if not raw or len(raw) > MAX_LOG_BYTES:
      return
    name = path.name
    if name.endswith('.bz2') or raw.startswith(b'BZh9'):
      data = bz2.decompress(raw)
    elif name.endswith('.zst') or raw.startswith(b'\x28\xB5\x2F\xFD'):
      import zstandard as zstd
      dctx = zstd.ZstdDecompressor()
      with dctx.stream_reader(io.BytesIO(raw)) as reader:
        data = reader.read()
    else:
      data = raw
    for event in capnp_log.Event.read_multiple_bytes(data):
      yield event
  except (OSError, EOFError, ValueError, capnp.KjException):
    return
  except Exception:
    return


def train_from_events(events: Iterable[object], curve: LearnedCurve, *,
                      deadline: float | None = None) -> int:
  """Extract qualified manual-driving curve observations from a chronological event stream."""
  added = 0
  last_eval_ns = 0
  last_lead_ns = 0
  settle_start_ns = 0

  cs = None
  cs_ns = 0
  cc_long_active = False
  cc_ns = 0
  curvature: float | None = None
  ctrl_ns = 0
  lead_present = True
  lead_d_rel = 0.0
  radar_ns = 0

  checked = 0
  for event in events:
    checked += 1
    if deadline is not None and (checked & 0xFF) == 0 and time.monotonic() > deadline:
      break
    try:
      which = event.which()
    except Exception:
      continue
    if which not in ('carState', 'carControl', 'controlsState', 'radarState'):
      continue
    try:
      t_ns = int(event.logMonoTime)
    except (AttributeError, TypeError, ValueError):
      continue
    if t_ns <= 0:
      continue

    if which == 'carControl':
      try:
        cc_long_active = bool(event.carControl.longActive)
        cc_ns = t_ns
      except (AttributeError, TypeError):
        pass
      continue
    if which == 'controlsState':
      try:
        val = float(event.controlsState.curvature)
        if finite_number(val) and abs(val) <= 0.1:
          curvature = val
          ctrl_ns = t_ns
      except (AttributeError, TypeError, ValueError):
        pass
      continue
    if which == 'radarState':
      try:
        lead = event.radarState.leadOne
        lead_present = bool(getattr(lead, 'present', getattr(lead, 'status', False)))
        lead_d_rel = float(getattr(lead, 'dRel', 0.0))
        radar_ns = t_ns
      except (AttributeError, TypeError, ValueError):
        lead_present = True
      continue

    # carState drives our 20 Hz qualification ticks.
    try:
      cs = event.carState
      cs_ns = t_ns
    except AttributeError:
      continue

    if last_eval_ns and (t_ns <= last_eval_ns or t_ns - last_eval_ns > MAX_GAP_NS):
      last_lead_ns = 0
      settle_start_ns = 0
      if t_ns <= last_eval_ns:
        last_eval_ns = t_ns
        continue
    if last_eval_ns and t_ns - last_eval_ns < EVAL_INTERVAL_NS:
      continue
    dt_ns = (t_ns - last_eval_ns) if last_eval_ns else EVAL_INTERVAL_NS
    last_eval_ns = t_ns

    # Require fresh synchronized signals inside the segment (1.0 s accommodates 4 Hz qlog radarState).
    if (curvature is None or not (0 <= cs_ns - ctrl_ns <= SIGNAL_FRESH_NS) or
        not (0 <= cs_ns - radar_ns <= SIGNAL_FRESH_NS) or
        (cc_ns > 0 and not (0 <= cs_ns - cc_ns <= SIGNAL_FRESH_NS))):
      settle_start_ns = 0
      continue

    try:
      can_valid = bool(cs.canValid) and not bool(cs.canTimeout)
      v_ego = float(cs.vEgo)
      a_ego = float(cs.aEgo)
      blinker = bool(cs.leftBlinker or cs.rightBlinker)
      gas_pressed = bool(cs.gasPressed)
      brake_pressed = bool(cs.brakePressed)
    except (AttributeError, TypeError, ValueError):
      settle_start_ns = 0
      continue

    has_close_lead = lead_present and (not finite_number(lead_d_rel) or lead_d_rel <= LEAD_CLEAR_DIST_M)
    if has_close_lead:
      last_lead_ns = t_ns
      settle_start_ns = 0
      continue
    if not last_lead_ns:
      last_lead_ns = t_ns

    long_active = cc_long_active if cc_ns > 0 else False
    manual = (not long_active) or gas_pressed or brake_pressed
    if (not can_valid or not manual or blinker or
        not (finite_number(v_ego) and CRUISING_SPEED < v_ego <= 100.0) or
        not (finite_number(a_ego) and a_ego > OFFLINE_MAX_BRAKE_ACCEL) or
        t_ns - last_lead_ns < LEAD_CLEAR_NS):
      settle_start_ns = 0
      continue

    if not settle_start_ns:
      settle_start_ns = t_ns
    if t_ns - settle_start_ns < OFFLINE_SETTLE_NS:
      continue

    mag_k = abs(curvature)
    lat_accel = mag_k * v_ego * v_ego
    if (mag_k >= MIN_CURVATURE and
        OFFLINE_MIN_CURVE_ACCEL <= lat_accel <= OFFLINE_MAX_CURVE_ACCEL):
      # Match live 20 Hz observation cadence when ingesting 10 Hz qlog ticks.
      repeats = 2 if 85_000_000 <= dt_ns <= 150_000_000 else 1
      clamped_lat = min(lat_accel, MAX_COMFORT)
      for _ in range(repeats):
        curve.observe(mag_k, clamped_lat)
        added += 1

  return added


def train_from_recent_drives(log_root: str | Path | None = None,
                             existing_curve: LearnedCurve | None = None, *,
                             max_segments: int = DEFAULT_MAX_SEGMENTS,
                             deadline_s: float = DEFAULT_DEADLINE_S,
                             events_loader: Callable[[Path], Iterable[object]] | None = None) -> OfflineTrainResult:
  """Scan recent closed drive logs and merge manual cornering samples into a copy of existing_curve."""
  base_doc = existing_curve.document() if existing_curve is not None else None
  working = LearnedCurve.load(base_doc).curve
  if log_root is None:
    from openpilot.system.hardware.hw import Paths
    root = Path(Paths.log_root())
  else:
    root = Path(log_root)

  segments = discover_segments(root, max_segments=max_segments)
  loader = events_loader or iter_log_events
  deadline = time.monotonic() + max(0.5, float(deadline_s))
  scanned = 0
  total_added = 0

  for seg_path in segments:
    if time.monotonic() > deadline or working.progress >= TARGET_PROGRESS:
      break
    scanned += 1
    total_added += train_from_events(loader(seg_path), working, deadline=deadline)

  return OfflineTrainResult(curve=working, segments_scanned=scanned, samples_added=total_added)
