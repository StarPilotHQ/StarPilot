"""Unprivileged manager process; EOF or expired heartbeats revoke root's lease."""
import json
import os
import signal
import subprocess
import threading
import time

from openpilot.starpilot.galaxy.companion import CompanionRegistry
from openpilot.starpilot.galaxy.hotspot import STATUS_PATH, bounded_json
from openpilot.starpilot.system.pipe_worker import spawn


def stop_worker(child):
  try:
    child.stdin.close()
  except OSError:
    pass
  try:
    child.wait(timeout=12)
  except subprocess.TimeoutExpired:
    pass  # The root worker independently expires its pipe lease.


def main():
  from openpilot.common.hardware import PC
  if PC or os.environ.get('OPENPILOT_PREFIX'):
    raise RuntimeError('Uplink requires the primary comma instance')
  registry = CompanionRegistry()
  stop = threading.Event()
  for sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, lambda *_: stop.set())
  child = None
  try:
    while not stop.is_set():
      try:
        hotspot = bounded_json(STATUS_PATH)
        enabled = registry.enabled() and hotspot.get('active') is True and 0 <= time.monotonic() - hotspot['updated'] < 10
        lease = registry.lease() if enabled else None
        if child is not None and (not lease or child.poll() is not None):
          stop_worker(child)
          child = None
        if lease and child is None:
          child = spawn('starpilot-companion-uplink', 'openpilot.starpilot.galaxy.companion_uplink_worker', stdout=subprocess.DEVNULL)
        if child is not None:
          stdin = child.stdin
          if stdin is None:
            raise OSError("Phone uplink lease pipe unavailable")
          stdin.write(json.dumps({'lease': lease, 'updated': time.monotonic()}).encode() + b'\n')
          stdin.flush()
      except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        if child is not None:
          stop_worker(child)
          child = None
      stop.wait(1)
  finally:
    if child is not None:
      stop_worker(child)


if __name__ == '__main__':
  main()
