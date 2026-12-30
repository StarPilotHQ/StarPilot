"""ZeroG radar APIs 1 and 2. Decoder code only runs in a worker, never in card."""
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


def load(directory, platform, settings, fingerprint=None):
  spec = importlib.util.spec_from_file_location("_zerog_radar", directory / "radar.py", submodule_search_locations=[str(directory / "radar")])
  module = importlib.util.module_from_spec(spec)
  sys.modules[spec.name] = module
  spec.loader.exec_module(module)
  decoder = module.Radar(platform, settings) if fingerprint is None else module.Radar(platform, settings, fingerprint)
  inspect.signature(decoder.update).bind([], 0.)
  return decoder


def tracks(rows, id_limit=2**64):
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
    if (type(key) is not int or not 0 <= key < id_limit or key in seen or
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


def valid_health(status, reason):
  return (status in ("searching", "active", "lost", "blocked") and type(reason) is str and len(reason) <= 96 and reason.isprintable())


def report(rows):
  # radard excludes IDs at or above 2**32 from ordinary tracks. Reject them instead of losing a target.
  if type(rows) is list:
    rows = {"status": "active", "tracks": rows}
  if type(rows) is not dict or rows.keys() - {"status", "reason", "tracks"}:
    raise ValueError("Invalid radar report")
  status, reason = rows.get("status"), rows.get("reason", "")
  if not valid_health(status, reason):
    raise ValueError("Invalid radar status or reason")
  if (status == "active") != ("tracks" in rows):
    raise ValueError("Only active reports must include tracks")
  return status, reason, tracks(rows["tracks"], id_limit=2**32) if status == "active" else None


def report_path(manifest):
  from openpilot.starpilot.software import zerog_services
  if not re.fullmatch("[a-f0-9]{64}", manifest):
    raise ValueError("Invalid radar manifest")
  return zerog_services.current() / (manifest + ".radar")


def last_report(item):
  from openpilot.starpilot.software import zerog_services
  if not item.get("slot") or item["slot"] != os.environ.get("STARPILOT_ZEROG_SLOT"):
    return None
  try:
    data = zerog_services.read(report_path(item["manifest"]))
    status, reason = data.get("status"), data.get("reason")
    if valid_health(status, reason):
      return {"status": status, "reason": reason}
  except (OSError, ValueError):
    pass
  return None


def startup_snapshot(fingerprint):
  # Only observed receive buses, IDs and payload lengths. No frame contents or vehicle identifiers.
  if not isinstance(fingerprint, dict):
    raise ValueError("Invalid startup CAN fingerprint")
  buses = {}
  for bus, ids in fingerprint.items():
    if type(bus) is not int or bus < 0:
      raise ValueError("Invalid CAN bus")
    if bus >= 128:
      continue
    if not isinstance(ids, dict) or any(type(address) is not int or not 0 <= address <= 0x1fffffff or
                                       type(size) is not int or not 0 <= size <= 64 for address, size in ids.items()):
      raise ValueError("Invalid CAN ID or length")
    buses[bus] = dict(ids)
  snapshot = marshal.dumps(buses)
  if len(snapshot) > MAX_INPUT:
    raise ValueError("Oversized startup CAN fingerprint")
  return snapshot


def fault(*, temporary=False, can_error=False):
  from opendbc.car import structs
  data = structs.RadarData()
  data.errors.canError = can_error
  data.errors.radarFault = not temporary
  data.errors.radarUnavailableTemporary = temporary
  return data


class Radar:
  def __init__(self, directory, platform, settings, fingerprint=None):
    self.link = self.process = None
    self.failed = False
    self.last = self.latest_can = 0
    self.sent = {}
    self.api = 2 if fingerprint is not None else 1
    self.last_reply = 0
    self.health = ("searching", "Waiting for the first scan")
    self.report_fd = None
    self.published = None
    self.next_report = 0
    self.started = time.monotonic_ns()
    try:
      self.link, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
      with child:
        self.link.setblocking(False)
        if self.api == 2:
          self.link.send(startup_snapshot(fingerprint))
        self.process = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), str(directory), platform,
                                         json.dumps(settings), str(child.fileno()), str(self.api)], pass_fds=(child.fileno(),))
    except (OSError, ValueError, TypeError, OverflowError):
      self.failed = True
      self.health = ("lost", "Unable to start radar decoder")
    if self.api == 2:
      try:
        path = report_path(directory.name)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        self.report_fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
      except (OSError, ValueError):
        pass

  def publish_health(self, now):
    # One bounded write to boot-local RAM on change. Diagnostics must never decide radar validity.
    if self.report_fd is None or self.published == self.health or now < self.next_report:
      return
    self.next_report = now + 200_000_000
    status, reason = self.health
    raw = json.dumps({"status": status, "reason": reason}).encode()
    try:
      if os.pwrite(self.report_fd, raw.ljust(1280), 0) == 1280:
        self.published = self.health
    except OSError:
      pass

  def vehicle_fault(self):
    self.sent.clear()
    self.last = 0
    self.health = ("lost", "Vehicle radar or CAN fault")
    self.publish_health(time.monotonic_ns())

  def update(self, packets, speed, valid):
    now = time.monotonic_ns()
    if self.failed:
      self.publish_health(now)
      return fault(can_error=not valid)
    try:
      if self.process.poll() is not None:
        raise ValueError("Radar worker stopped")
      if not valid:
        self.vehicle_fault()
        return fault(can_error=True)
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
        if type(stamp) is int and self.sent.pop(stamp, False) and stamp > self.last_reply:
          self.last_reply = stamp
          if self.api == 1:
            latest = tracks(rows)
          else:
            status, reason, latest = report(rows)
            self.health = (status, reason)
          self.last = stamp if latest is not None else 0
      if self.last and now - self.last <= MAX_AGE_NS:
        return latest
      if self.api == 2 and now - (self.last_reply or self.started) > MAX_AGE_NS:
        self.health = ("lost", "No fresh radar report")
      return fault(temporary=self.api == 2 and self.health[0] in ("searching", "blocked"))
    except (ValueError, TypeError, OverflowError, OSError, RecursionError):
      self.failed = True
      self.health = ("lost", "Decoder stopped or returned invalid data")
      return fault(can_error=not valid)
    finally:
      if self.api == 2:
        self.publish_health(now)

  def close(self):
    if self.report_fd is not None:
      os.close(self.report_fd)
      self.report_fd = None
    if self.link is not None:
      self.link.close()
    if self.process is not None:
      if self.process.poll() is None:
        self.process.kill()
      self.process.wait()


def connect(cp, root, fingerprint=None):
  from openpilot.starpilot.zerog import read_state
  slot = os.environ.get("STARPILOT_ZEROG_SLOT", "")
  if not cp.radarUnavailable or not re.fullmatch("[0-9a-f]{64}", slot):
    return None
  owners = [item for item in read_state(root)["installed"] if item["enabled"] and item.get("slot") == slot and
            item.get("port", {}).get("radar") in (1, 2) and cp.carFingerprint in item["port"]["platforms"]]
  if not owners:
    return None
  owner, = owners
  if owner.get("consent") != owner["manifest"] or cp.dashcamOnly != owner["port"]["dashcam"]:
    raise ValueError("Wrong radar configuration or approval")
  snapshot = (fingerprint or {}) if owner["port"]["radar"] == 2 else None
  return Radar(root / "ports" / slot / location(owner["manifest"]), cp.carFingerprint, owner.get("settingValues", {}), snapshot)


if __name__ == "__main__":
  # card can run with realtime priority. Never pass that priority on to third-party code.
  os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
  os.nice(10)
  path, platform_id, values, fd, version = sys.argv[1:]
  if fd == "check":
    load(Path(path), platform_id, json.loads(values), {} if version == "2" else None)
  else:
    with socket.socket(fileno=int(fd)) as channel:
      startup = marshal.loads(channel.recv(MAX_INPUT)) if version == "2" else None
      worker(channel, load(Path(path), platform_id, json.loads(values), startup))
