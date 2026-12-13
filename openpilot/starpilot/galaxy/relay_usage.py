"""This comma's monthly video through the owner's Cloudflare relay, kept under the free 1,000 GB."""

import json
from pathlib import Path
import threading
import time

from openpilot.common.utils import atomic_write

CAP_BYTES = 998 * 10**9
# TURN framing and retransmits
OVERHEAD = 1.05
FILE = 'live-relay-usage-v1.json'
_lock = threading.Lock()


def _path(root=None):
  if root is None:
    from openpilot.starpilot.storage import galaxy_storage_root
    root = galaxy_storage_root()
  return Path(root) / FILE


def month(now=None):
  return time.strftime('%Y-%m', time.gmtime(now))


def used(root=None, now=None):
  """An unreadable or corrupt count reads as the whole allowance, so the relay fails closed."""
  try:
    with _path(root).open('rb') as stream:
      record = json.loads(stream.read(1024))
  except FileNotFoundError:
    return 0
  except (OSError, ValueError):
    return CAP_BYTES
  if type(record) is not dict or type(record.get('month')) is not str or type(record.get('bytes')) is not int:
    return CAP_BYTES
  return max(record['bytes'], 0) if record['month'] == month(now) else 0


def add(count, root=None, now=None):
  path = _path(root)
  with _lock:
    total = used(root, now) + max(int(count * OVERHEAD), 0)
    with atomic_write(str(path), overwrite=True) as stream:
      json.dump({'month': month(now), 'bytes': total}, stream)
  return total


def exhausted(root=None, now=None):
  return used(root, now) >= CAP_BYTES


def meter(connection, counted, root=None):
  """Count what a libdatachannel peer sent since counted while its selected pair is relayed; returns (sent, exhausted)."""
  from libdatachannel import Candidate
  sent = connection.bytes_sent()
  delta = max(sent - counted, 0)
  local, remote = Candidate(), Candidate()
  relayed = connection.get_selected_candidate_pair(local, remote) and Candidate.Type.Relayed in (local.type(), remote.type())
  if relayed and delta:
    return sent, add(delta, root) >= CAP_BYTES
  return sent, bool(relayed) and exhausted(root)
