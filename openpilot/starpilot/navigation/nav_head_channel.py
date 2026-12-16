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


def publish(frame: Frame, path: Path | None = None):
  path = path or default_path()
  tmp = path.with_suffix(f'.{os.getpid()}.tmp')
  values = np.concatenate((frame.path.reshape(60), frame.probs, [frame.ds]), dtype='<f4')
  tmp.write_bytes(SNAPSHOT_HEADER.pack(frame.frame_id, frame.stamp_ns, frame.valid) + values.tobytes())
  os.replace(tmp, path)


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
