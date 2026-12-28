"""Extra curve-speed preferences and runtime slippery-road state without schema/C++ edits."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import tempfile

DOCUMENT_KEY = 'CurveComfortData'
COMFORT_KEY = 'curve:comfort'
SLIPPERY_KEY = 'curve:slippery'
MAP_AHEAD_KEY = 'curve:map_ahead'
EXTRA_KEYS = frozenset((COMFORT_KEY, SLIPPERY_KEY, MAP_AHEAD_KEY))

COMFORT_CHOICES = ('Relaxed', 'Normal', 'Spirited')
COMFORT_SCALES = {
  'Relaxed': 0.85,
  'Normal': 1.0,
  'Spirited': 1.15,
}
DEFAULT_COMFORT = 'Normal'

SLIPPERY_WEATHER_REDUCTION = 0.15
ESP_LATCH_NS = 10 * 60 * 1_000_000_000
FORD_SLIPPERY_TTL_NS = 5_000_000_000
FORD_SLIPPERY_MODES = frozenset((7, 8, 9))
EXTRA_PREFS_LIMIT = 4096
EXTRA_PREFS_FILENAME = '.curve_extra_prefs.json'
FORD_SLIPPERY_FILENAME = 'starpilot-ford-slippery.json'


@dataclass(frozen=True)
class CurveExtraPrefs:
  comfort: str = DEFAULT_COMFORT
  slippery: bool = True
  map_ahead: bool = True

  @property
  def comfort_scale(self) -> float:
    return COMFORT_SCALES[self.comfort]


@dataclass(frozen=True)
class ExtraPrefsRead:
  prefs: CurveExtraPrefs
  raw: bytes | None
  valid: bool
  readable: bool


def extra_prefs_path(params) -> Path:
  return Path(params.get_param_path(DOCUMENT_KEY)).parent.parent / EXTRA_PREFS_FILENAME


def _unique_object(items):
  result = {}
  for key, value in items:
    if key in result:
      raise ValueError('duplicate JSON key')
    result[key] = value
  return result


def encode_extra_prefs(prefs: CurveExtraPrefs) -> bytes:
  if (prefs.comfort not in COMFORT_SCALES or
      type(prefs.slippery) is not bool or type(prefs.map_ahead) is not bool):
    raise ValueError('invalid extra curve preferences')
  payload = {
    'version': 1,
    'comfort': prefs.comfort,
    'slippery': prefs.slippery,
    'map_ahead': prefs.map_ahead,
  }
  return json.dumps(payload, allow_nan=False, separators=(',', ':')).encode()


def decode_extra_prefs(raw: bytes | None) -> tuple[CurveExtraPrefs, bool]:
  if raw is None:
    return CurveExtraPrefs(), True
  try:
    data = json.loads(raw, object_pairs_hook=_unique_object)
  except (ValueError, UnicodeDecodeError, RecursionError, OverflowError):
    return CurveExtraPrefs(), False
  if (type(data) is not dict or set(data) != {'version', 'comfort', 'slippery', 'map_ahead'} or
      type(data['version']) is not int or data['version'] != 1 or
      data['comfort'] not in COMFORT_SCALES or
      type(data['slippery']) is not bool or type(data['map_ahead']) is not bool):
    return CurveExtraPrefs(), False
  return CurveExtraPrefs(comfort=data['comfort'], slippery=data['slippery'], map_ahead=data['map_ahead']), True


def _read_bounded(path: Path, max_bytes: int) -> tuple[bytes | None, bool]:
  flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
  try:
    fd = os.open(path, flags)
  except FileNotFoundError:
    return None, True
  except OSError:
    return None, False
  try:
    chunks = []
    remaining = max_bytes + 1
    while remaining > 0:
      chunk = os.read(fd, remaining)
      if not chunk:
        break
      chunks.append(chunk)
      remaining -= len(chunk)
    raw = b''.join(chunks)
    if len(raw) > max_bytes:
      return None, False
    return raw, True
  except OSError:
    return None, False
  finally:
    os.close(fd)


def read_extra_prefs(params) -> ExtraPrefsRead:
  raw, readable = _read_bounded(extra_prefs_path(params), EXTRA_PREFS_LIMIT)
  if not readable:
    return ExtraPrefsRead(CurveExtraPrefs(), None, False, False)
  prefs, valid = decode_extra_prefs(raw)
  return ExtraPrefsRead(prefs, raw, valid, True)


def write_extra_prefs(params, prefs: CurveExtraPrefs, *, expected: bytes | None,
                      authorized: Callable[[], bool]) -> bool:
  if not authorized():
    return False
  try:
    raw = encode_extra_prefs(prefs)
  except ValueError:
    return False
  if len(raw) > EXTRA_PREFS_LIMIT:
    return False
  destination = extra_prefs_path(params)
  root = destination.parent
  temporary = None
  lock_fd = None
  try:
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix='.tmp_curve_extra_', dir=root, delete=False) as staging:
      temporary = staging.name
      staging.write(raw)
      staging.flush()
      os.fsync(staging.fileno())
    lock_fd = os.open(root / '.lock', os.O_CREAT | os.O_RDONLY, 0o775)
    try:
      fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
      return False
    current, readable = _read_bounded(destination, EXTRA_PREFS_LIMIT)
    if not readable or current != expected or not authorized():
      return False
    os.replace(temporary, destination)
    temporary = None
    directory_fd = os.open(root, os.O_RDONLY)
    try:
      os.fsync(directory_fd)
    finally:
      os.close(directory_fd)
    actual, readable = _read_bounded(destination, EXTRA_PREFS_LIMIT)
    return readable and actual == raw
  except OSError:
    return False
  finally:
    if lock_fd is not None:
      os.close(lock_fd)
    if temporary is not None:
      try:
        os.unlink(temporary)
      except FileNotFoundError:
        pass


def ford_slippery_state_path() -> Path:
  return Path(tempfile.gettempdir()) / FORD_SLIPPERY_FILENAME


def write_ford_slippery_mode(slippery: bool, now_ns: int, *, path: Path | None = None) -> None:
  """Publish Ford CD6 Slippery/Deep-Conditions status best-effort without crashing on ENOSPC."""
  target = path or ford_slippery_state_path()
  tmp = target.with_suffix('.tmp')
  payload = json.dumps({'mono_ns': int(now_ns), 'slippery': bool(slippery)}, separators=(',', ':')).encode()
  try:
    with open(tmp, 'wb') as out:
      out.write(payload)
    os.replace(tmp, target)
  except OSError:
    try:
      tmp.unlink(missing_ok=True)
    except OSError:
      pass


def read_ford_slippery_mode(now_ns: int, *, path: Path | None = None) -> bool:
  """Read fresh Ford CD6 Slippery/Deep-Conditions mode; fail closed to False when stale/missing."""
  target = path or ford_slippery_state_path()
  raw, readable = _read_bounded(target, 256)
  if not readable or raw is None:
    return False
  try:
    data = json.loads(raw)
    if type(data) is not dict:
      return False
    mono_ns = data.get('mono_ns')
    slippery = data.get('slippery')
    if type(mono_ns) is not int or type(slippery) is not bool:
      return False
    return slippery and 0 <= now_ns - mono_ns <= FORD_SLIPPERY_TTL_NS
  except (ValueError, UnicodeDecodeError):
    return False
