"""Private modeld features and the latest display-only navigation prediction."""
import os
import struct
import time
from pathlib import Path
from typing import NamedTuple

import numpy as np

ENDPOINT = 'navHeadFeatures'
FEATURE_HEADER = struct.Struct('<IQQf')  # frame id, camera EOF, monotonic ns, speed
HIDDEN_SIZE = 16384
SNAPSHOT_HEADER = struct.Struct('<IQ?3x')  # frame id, feature time, valid
SNAPSHOT_SIZE = SNAPSHOT_HEADER.size + (20 * 3 + 3 + 1) * 4


def enabled(params) -> bool:
  from openpilot.common.params import UnknownKeyName
  try:
    return params.get_bool('NavHeadDisplay')
  except (UnknownKeyName, OSError, RuntimeError):
    return False


def feature_socket(params):
  try:
    if enabled(params):
      from openpilot.cereal import messaging
      return messaging.pub_sock(ENDPOINT)
  except Exception:
    pass
  return None


def send_features(sock, model_output, meta, v_ego):
  try:
    hidden = model_output.get('hidden_state')
    if hidden is not None and hidden[0].size == HIDDEN_SIZE:
      header = FEATURE_HEADER.pack(meta.frame_id, meta.timestamp_eof, time.monotonic_ns(), v_ego)
      sock.send(header + hidden[0].astype('<f4', copy=False).tobytes())
  except Exception:
    pass


class Frame(NamedTuple):
  frame_id: int
  stamp_ns: int
  path: np.ndarray
  probs: np.ndarray
  ds: float
  valid: bool = True


def default_path() -> Path:
  return Path('/dev/shm') / f"starpilot_nav_head{os.environ.get('OPENPILOT_PREFIX', '')}"


def encode(frame: Frame) -> bytes:
  values = np.concatenate((frame.path.reshape(60), frame.probs, [frame.ds]), dtype='<f4')
  return SNAPSHOT_HEADER.pack(frame.frame_id, frame.stamp_ns, frame.valid) + values.tobytes()


def publish(frame: Frame, path: Path | None = None):
  path = path or default_path()
  tmp = path.with_suffix(f'.{os.getpid()}.tmp')
  tmp.write_bytes(encode(frame))
  os.replace(tmp, path)


class FrameLog:
  """Every published prediction, appended as snapshot records so drives can be scored against openpilot's path."""
  MAX_BYTES = 64 << 20
  KEEP = 40

  def __init__(self, folder: Path):
    self.folder = folder
    self.path = None
    self.size = 0

  def write(self, frame: Frame):
    try:
      self._write(frame)
    except OSError:
      self.size = self.MAX_BYTES

  def _write(self, frame: Frame):
    if self.path is None:
      self.folder.mkdir(parents=True, exist_ok=True)
      self.path = self.folder / f"navhead-{time.strftime('%Y%m%d-%H%M%S')}-{time.monotonic_ns()}.bin"
      for old in sorted(self.folder.glob('navhead-*.bin'), key=lambda f: f.stat().st_mtime)[:-(self.KEEP - 1)]:
        old.unlink(missing_ok=True)
    if self.size + SNAPSHOT_SIZE > self.MAX_BYTES:
      return
    with self.path.open('ab') as f:
      f.write(encode(frame))
    self.size += SNAPSHOT_SIZE


def read_log(path: Path) -> list[Frame]:
  data = path.read_bytes()
  frames = []
  for offset in range(0, len(data) - SNAPSHOT_SIZE + 1, SNAPSHOT_SIZE):
    frame_id, stamp_ns, valid = SNAPSHOT_HEADER.unpack_from(data, offset)
    values = np.frombuffer(data, '<f4', count=64, offset=offset + SNAPSHOT_HEADER.size)
    frames.append(Frame(frame_id, stamp_ns, values[:60].reshape(20, 3), values[60:63], float(values[63]), valid))
  return frames


def latest(path: Path | None = None) -> Frame | None:
  try:
    with (path or default_path()).open('rb') as f:
      data = f.read(SNAPSHOT_SIZE + 1)
  except OSError:
    return None
  if len(data) != SNAPSHOT_SIZE:
    return None
  frame_id, stamp_ns, valid = SNAPSHOT_HEADER.unpack_from(data)
  if not valid or not 0 <= time.monotonic_ns() - stamp_ns <= 500_000_000:
    return None
  values = np.frombuffer(data, '<f4', offset=SNAPSHOT_HEADER.size)
  if not np.isfinite(values).all():
    return None
  return Frame(frame_id, stamp_ns, values[:60].reshape(20, 3), values[60:63], float(values[63]))
