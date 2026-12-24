"""Supervise the original Galaxy FRPC route only while a private pairing exists."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading

from openpilot.starpilot.galaxy.remote import RemotePairing
from openpilot.starpilot.galaxy.frpc_asset import bundled_frpc_path
from openpilot.starpilot.galaxy.window_scaling import WindowScaling


def frpc_binary() -> str | None:
  override = os.environ.get('STARPILOT_FRPC_BIN')
  if override:
    return override if Path(override).is_file() and os.access(override, os.X_OK) else None
  return bundled_frpc_path() or shutil.which('frpc')


def supervise_tunnel(stop: threading.Event, pairing: RemotePairing, *, remote_port: int = 8084, auth_port: int = 8083,
                     scaling: WindowScaling | None = None, interval: float = 1) -> None:
  scaling = scaling if scaling is not None else WindowScaling()
  reconnect = threading.Event()

  # the probe can take seconds, so it stays out of the tunnel loop
  def guard():
    while not stop.wait(interval):
      if scaling.update():
        reconnect.set()

  guard_thread = threading.Thread(target=guard, name='galaxy-window-scaling', daemon=True)
  guard_thread.start()
  process = None
  active_slug = None
  config_path = None
  # A config is removed when the tunnel stops, but the comma powers off at the end of a drive without stopping it,
  # leaving one behind each time. Only this supervisor writes them, and none is in use before it starts one.
  try:
    for stale in Path(pairing.root).glob('.frpc-*.toml'):
      stale.unlink(missing_ok=True)
  except OSError:
    pass
  try:
    while not stop.wait(interval):
      restart = reconnect.is_set()
      reconnect.clear()
      record = pairing.read()
      slug = record['slug'] if record else None
      if process is not None and (restart or slug != active_slug or process.poll() is not None):
        if process.poll() is None:
          process.terminate()
          try:
            process.wait(timeout=5)
          except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)
        process = None
        active_slug = None
        if config_path is not None:
          Path(config_path).unlink(missing_ok=True)
          config_path = None
      binary = frpc_binary() if slug and process is None else None
      if slug and binary and process is None:
        fd, config_path = tempfile.mkstemp(prefix='.frpc-', suffix='.toml', dir=pairing.root)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
          stream.write(pairing.frpc_config(slug, remote_port, auth_port))
        process = subprocess.Popen([binary, '-c', config_path], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        active_slug = slug
  finally:
    guard_thread.join(timeout=6)
    if process is not None and process.poll() is None:
      process.terminate()
      try:
        process.wait(timeout=5)
      except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=2)
    if config_path is not None:
      Path(config_path).unlink(missing_ok=True)
