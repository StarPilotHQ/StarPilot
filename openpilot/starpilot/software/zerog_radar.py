"""ZeroG radar API v1. Decoder code only runs in a worker, never in card."""
import importlib.util
import inspect
import json
import marshal
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time

MAX_AGE_NS = 200_000_000
MAX_TRACKS = 128
MAX_INPUT = 131072
MAX_OUTPUT = 32768


def location(manifest):
  if not re.fullmatch("[a-f0-9]{64}", manifest):
    raise ValueError("Invalid radar manifest")
  return ".zerog-radar/" + manifest


def load(directory, platform, settings):
  spec = importlib.util.spec_from_file_location("_zerog_radar", directory / "radar.py", submodule_search_locations=[str(directory / "radar")])
  module = importlib.util.module_from_spec(spec)
  sys.modules[spec.name] = module
  spec.loader.exec_module(module)
  decoder = module.Radar(platform, settings)
  inspect.signature(decoder.update).bind([], 0.)
  return decoder


def tracks(rows):
  from opendbc.car import structs
  if type(rows) is not list or len(rows) > MAX_TRACKS:
    raise ValueError("Expected a list of radar tracks")
  seen = set()
  data = structs.RadarData()
  points = data.init("points", len(rows))
  for point, row in zip(points, rows, strict=True):
    if type(row) is not list or len(row) != 4:
      raise ValueError("Expected trackId, dRel, yRel, vRel")
    key, distance, lateral, speed = row
    if (type(key) is not int or not 0 <= key < 2**64 or key in seen or
        any(type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 10000 for v in row[1:]) or distance < 0):
      raise ValueError("Invalid or duplicate radar track")
    seen.add(key)
    point.trackId, point.dRel, point.yRel, point.vRel = key, distance, lateral, speed
  return data


def worker(link, decoder):
  while packet := link.recv(MAX_INPUT):
    # Only the parent writes to this socket. Child responses are untrusted, bounded JSON.
    stamp, batches, speed = marshal.loads(packet)
    rows = decoder.update(batches, speed)
    if rows is not None:
      reply = json.dumps([stamp, rows], allow_nan=False, separators=(",", ":")).encode()
      if len(reply) > MAX_OUTPUT:
        raise ValueError("Radar scan is too large")
      link.sendall(reply)


def fault():
  from opendbc.car import structs
  data = structs.RadarData()
  data.errors.radarFault = True
  return data


class Radar:
  def __init__(self, directory, platform, settings):
    self.link, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    self.link.setblocking(False)
    self.failed = False
    self.last = self.latest_can = 0
    self.sent = {}
    with child:
      self.process = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), str(directory), platform,
                                       json.dumps(settings), str(child.fileno())], pass_fds=(child.fileno(),))

  def update(self, packets, speed, valid):
    if self.failed:
      return fault()
    now = time.monotonic_ns()
    try:
      if self.process.poll() is not None:
        raise ValueError("Radar worker stopped")
      if not valid:
        self.sent.clear()
        self.last = 0
        data = fault()
        data.errors.canError = True
        return data
      while self.sent and now - next(iter(self.sent)) > MAX_AGE_NS:
        self.sent.pop(next(iter(self.sent)))
      # Never wait on a decoder. A backed-up socket drops input, and stale scans fault.
      fresh = [(ts, [frame for frame in frames if frame[2] < 128]) for ts, frames in packets
               if self.latest_can < ts <= now and now - ts < MAX_AGE_NS]
      if fresh and any(batch for _, batch in fresh):
        self.latest_can = max(ts for ts, batch in fresh if batch)
        body = marshal.dumps((self.latest_can, fresh, speed))
        if len(body) > MAX_INPUT:
          raise ValueError("Oversized CAN batch")
        try:
          self.link.send(body)
          self.sent[self.latest_can] = True
        except BlockingIOError:
          pass
      latest = None
      for _ in range(4):
        try:
          raw = self.link.recv(MAX_OUTPUT + 1)
        except BlockingIOError:
          break
        if not raw or len(raw) > MAX_OUTPUT:
          raise ValueError("Invalid decoder response")
        stamp, rows = json.loads(raw)
        if type(stamp) is int and self.sent.pop(stamp, False) and stamp > self.last:
          latest = tracks(rows)
          self.last = stamp
      return latest if self.last and now - self.last <= MAX_AGE_NS else fault()
    except (ValueError, TypeError, OverflowError, OSError, RecursionError):
      self.failed = True
      return fault()

  def close(self):
    self.link.close()
    if self.process.poll() is None:
      self.process.kill()
    self.process.wait()


def connect(cp, root):
  from openpilot.starpilot.zerog import read_state
  slot = os.environ.get("STARPILOT_ZEROG_SLOT", "")
  if not cp.radarUnavailable or not re.fullmatch("[0-9a-f]{64}", slot):
    return None
  owners = [item for item in read_state(root)["installed"] if item["enabled"] and item.get("slot") == slot and
            item.get("port", {}).get("radar") == 1 and cp.carFingerprint in item["port"]["platforms"]]
  if not owners:
    return None
  owner, = owners
  if owner.get("consent") != owner["manifest"] or cp.dashcamOnly != owner["port"]["dashcam"]:
    raise ValueError("Wrong radar configuration or approval")
  return Radar(root / "ports" / slot / location(owner["manifest"]), cp.carFingerprint, owner.get("settingValues", {}))


if __name__ == "__main__":
  # card can run with realtime priority. Never pass that priority on to third-party code.
  os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
  os.nice(10)
  path, platform_id, values, fd = sys.argv[1:]
  instance = load(Path(path), platform_id, json.loads(values))
  if fd != "check":
    with socket.socket(fileno=int(fd)) as channel:
      worker(channel, instance)
