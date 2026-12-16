"""Building tiles decoded and meshed in a process of their own, so the 3D view never waits on Python's lock for them.

Requests and replies are pickles over stdin and stdout: (key, path) in, (True, BuildingMesh) or (False, error) out.
The process ends when its stdin closes."""
from __future__ import annotations

import os
import pickle
import subprocess
import sys
import threading
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]


def mesh(key: tuple, path: str):
  from openpilot.starpilot.navigation.building_tiles import decode_building_tile
  from openpilot.starpilot.navigation.road_tiles import TileKey
  from openpilot.starpilot.ui.birds_eye_map import building_mesh
  return building_mesh(decode_building_tile(TileKey(*key), Path(path).read_bytes()))


class MesherError(Exception):
  pass


class Mesher:
  """The parent's end: one worker process, started on first use and again if it dies."""

  def __init__(self):
    self._lock = threading.Lock()
    self._proc: subprocess.Popen | None = None

  def _start(self) -> subprocess.Popen:
    if self._proc is None or self._proc.poll() is not None:
      env = dict(os.environ)
      env["PYTHONPATH"] = os.pathsep.join(p for p in (str(_ROOT), env.get("PYTHONPATH", "")) if p)
      self._proc = subprocess.Popen([sys.executable, "-m", "openpilot.starpilot.ui.building_mesher"], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, env=env, close_fds=True)
    return self._proc

  def __call__(self, key: tuple, path: Path):
    with self._lock:
      proc = self._start()
      try:
        pickle.dump((key, str(path)), proc.stdin, protocol=pickle.HIGHEST_PROTOCOL)
        proc.stdin.flush()
        ok, value = pickle.load(proc.stdout)
      except (OSError, EOFError, pickle.UnpicklingError):
        self._stop()
        raise
    if not ok:
      raise MesherError(value)
    return value

  def _stop(self) -> None:
    proc, self._proc = self._proc, None
    if proc is not None:
      try:
        proc.kill()
        proc.wait(timeout=2)
      except Exception:
        pass

  def close(self) -> None:
    self._stop()


def main() -> None:
  out = os.fdopen(os.dup(1), "wb")
  os.dup2(2, 1)
  inp = sys.stdin.buffer
  while True:
    try:
      key, path = pickle.load(inp)
    except EOFError:
      return
    try:
      reply = (True, mesh(key, path))
    except Exception as error:
      reply = (False, f"{type(error).__name__}: {error}")
    pickle.dump(reply, out, protocol=pickle.HIGHEST_PROTOCOL)
    out.flush()


if __name__ == "__main__":
  main()
