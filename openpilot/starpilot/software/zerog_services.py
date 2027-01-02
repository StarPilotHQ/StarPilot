"""Optional ZeroG event supervisor. Slow services never hold up another worker or a vehicle process."""
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import resource
import signal
import socket
import subprocess
import sys
import tempfile
import time

from openpilot.starpilot.software import zerog_extensions as ext, zerog_policy as policy
from openpilot.starpilot.zerog import ROOT, safe_mode

PACKET = 8192
RSS_KB = 96 * 1024
TIMEOUT = 2.0
STARTUP_TIMEOUT = 8.0
SHORTCUT_LIFETIME = .75


def runtime(slot, boot):
  import re
  if not re.fullmatch("[0-9a-f]{64}", slot) or not re.fullmatch("[0-9a-f]{32}", boot):
    raise ValueError("No active ZeroG boot")
  return Path("/dev/shm") / ("zerog-" + boot + "-" + slot[:12])


def current():
  return runtime(os.environ.get("STARPILOT_ZEROG_SLOT", ""), os.environ.get("STARPILOT_ZEROG_BOOT", ""))


def write(path, raw):
  with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
    try:
      stream.write(raw)
      stream.flush()
      os.replace(stream.name, path)
    finally:
      Path(stream.name).unlink(missing_ok=True)


def read(path):
  try:
    if not path.is_symlink() and path.stat().st_size <= PACKET:
      result = json.loads(path.read_bytes())
      if type(result) is dict:
        return result
  except (OSError, ValueError, RecursionError):
    pass
  return {}


def encode(value):
  raw = json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
  if len(raw) > PACKET:
    raise ValueError("Event exceeds the ZeroG limit")
  return raw


def output(value):
  import math
  if value is None:
    return {}
  if type(value) is not dict or len(value) > 32:
    raise ValueError("Return a small dictionary or None")
  for key, field in value.items():
    if not isinstance(key, str) or len(key) > 64 or not key.isidentifier():
      raise ValueError("Invalid output key")
    if isinstance(field, list) and len(field) <= 64 and all(type(v) in (float, int) and math.isfinite(v) for v in field):
      continue
    if type(field) not in (float, int, bool, str) or len(str(field)) > 128 or not str(field).isprintable():
      raise ValueError("Invalid output field")
  encode(value)
  return value


class Context:
  """Local storage is explicit. Event data and last output stay in memory."""
  def __init__(self, root, base, item, items, *, worker_name=None):
    from openpilot.starpilot.software.zerog_plan import optional_versions
    self.optional = optional_versions(item, items)
    self.settings = dict(item.get("settingValues", {}))
    self._private = ext.secret_files(root, item)
    self._topics = [] if worker_name else ext.spec(item).get("service", {}).get("publish", [])
    if worker_name:
      from openpilot.starpilot.software.zerog_snapshots import Snapshots
      self.snapshots = Snapshots(root, item, worker_name)
    self.outbox = {}
    self.libraries = ext.libraries(base, item, items)
    self.files = base / ext.location(item["manifest"])
    self.state = {}
    self.storage = None
    if "storage" in ext.spec(item)["access"]:
      import hashlib
      identity = [item["source"], item["id"]]
      if worker_name:
        identity.append(worker_name)
      key = hashlib.sha256(encode(identity)).hexdigest()
      self.storage = root / "storage" / key
      self.state = read(self.storage)

  def secret(self, key):
    paths = self._private[key]
    try:
      path = ext.saved_secret(paths)
      return path.read_text() if path else None
    except FileNotFoundError:
      return None

  def emit(self, topic, data):
    if topic not in self._topics:
      raise ValueError("Undeclared message topic")
    self.outbox[topic] = output(data)
    if len(encode(self.outbox)) > 1024:
      raise ValueError("Keep messages under 1 KiB per batch")

  def save(self):
    if self.storage is None:
      raise PermissionError("Declare storage access before saving")
    self.storage.parent.mkdir(mode=0o700, exist_ok=True)
    write(self.storage, encode(self.state))


def linux_peak_kib(pid):
  # ru_maxrss can include the supervisor's footprint before exec. VmHWM belongs to the current image.
  for line in Path(f"/proc/{pid}/status").read_bytes().splitlines():
    if line.startswith(b"VmHWM:"):
      _, value, unit = line.split()
      if unit == b"kB" and value.isdigit():
        return int(value)
  raise ValueError("Worker memory information unavailable")


def reply(link, elapsed, limited, *, data=None, messages=None, steps=None):
  usage = resource.getrusage(resource.RUSAGE_SELF)
  peak = linux_peak_kib("self") if sys.platform == "linux" else usage.ru_maxrss // (1024 if sys.platform == "darwin" else 1)
  link.sendall(encode({"data": data, "messages": messages or {}, "dataLimited": limited, "steps": steps,
                       "elapsed": elapsed, "rss": peak, "cpu": round(usage.ru_utime + usage.ru_stime, 6)}))


def run_steps(link, step, context, interval, budget):
  """Run on the child's own clock. Only heartbeat replies cross the supervisor socket."""
  import select
  due = steps = peak = denied = 0
  first = True
  if not link.recv(PACKET):
    return
  # A stalled supervisor cannot renew permission to keep running in the current mode.
  expires = time.monotonic() + TIMEOUT
  while (start := time.monotonic()) < expires:
    if start >= due:
      step(context)
      elapsed = time.monotonic() - start
      if elapsed >= TIMEOUT:
        raise TimeoutError("Worker step timed out")
      steps += 1
      peak = max(peak, int(elapsed * 1e6))
      # Skip missed periods. Do not run catch-up batches after a slow step.
      due = start + interval if elapsed < interval else start + elapsed + interval
    if not first:
      if not select.select([link], [], [], max(0., min(due, expires) - time.monotonic()))[0]:
        continue
      if not link.recv(PACKET):
        return
      expires = time.monotonic() + TIMEOUT
    first = False
    reply(link, peak, bool(budget and budget.denied != denied), steps=steps)
    denied = budget.denied if budget else 0
    peak = 0


def sound_event(events, sounds):
  # A module can listen to the generic edge and bind a more specific clip for the same sample.
  return next((name for name in ext.DRIVE_EVENTS if name in events and name in sounds),
              next((name for name in events if name in sounds), None))


def worker(root, slot, manifest, link, *, metered=False, worker_name=None):
  if hasattr(os, "sched_setscheduler"):
    os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
  os.nice(10)
  if sys.platform == "linux":
    # A manager kill must not leave an orphan running package code.
    import ctypes
    parent = os.getppid()
    if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) or parent == 1 or os.getppid() != parent:
      return
  items = ext.active(root, slot)
  item = next(i for i in items if i["manifest"] == manifest)
  base = root / "ports" / slot
  budget = None
  if "network" not in ext.spec(item)["access"]:
    def local_only(event, args):
      if event == "socket.__new__" and args[1] in (socket.AF_INET, socket.AF_INET6):
        raise PermissionError("This service has no network access")
    sys.addaudithook(local_only)
  elif metered:
    from openpilot.starpilot.software import zerog_meter
    budget = zerog_meter.install(root, write)
  context = Context(root, base, item, items, worker_name=worker_name)
  if worker_name:
    cfg = ext.spec(item)["workers"][worker_name]
    if not ext.enabled(cfg, context.settings):
      return
    module = ext.code_module(base, item, items, "worker_" + worker_name)
    return run_steps(link, module.step, context, cfg.get("intervalMs", 1000) / 1000, budget)
  module = ext.code_module(base, item, items, "service")
  sounds = ext.spec(item).get("sounds", {})
  player = None
  try:
    while raw := link.recv(PACKET):
      start = time.monotonic_ns()
      data = json.loads(raw)
      result = None
      context.outbox.clear()
      denied = budget.denied if budget else 0
      play_until = data.pop("_playUntil", 0.)
      clip = sound_event(data, sounds) if sounds else None
      for event, payload in data.items():
        previous = budget.denied if budget else 0
        try:
          value = module.handle(event, payload, context)
        except OSError:
          # HTTP clients can wrap a quota error. Keep local callbacks alive when a transfer was refused.
          if not budget or budget.denied == previous:
            raise
          continue
        if value is not None:
          result = output(value)
        if event == clip and (event not in ext.DRIVE_EVENTS or time.monotonic() <= play_until) and (player is None or player.poll() is not None):
          player = subprocess.Popen(["aplay", "-q", str(base / ext.location(manifest) / sounds[event].removeprefix("extension/"))])
      reply(link, (time.monotonic_ns() - start) // 1000, bool(budget and budget.denied != denied), data=result, messages=context.outbox)
  finally:
    if player is not None and player.poll() is None:
      player.kill()
      player.wait()


def worker_path(directory, item, name):
  return directory / (item["manifest"] + "-" + name)


class Service:
  def __init__(self, item, directory, root=ROOT, *, worker_name=None):
    self.root, self.item, self.worker_name = root, item, worker_name
    cfg = ext.spec(item)
    self.config = dict(cfg["workers"][worker_name], events=["tick"], period=1) if worker_name else cfg["service"]
    self.events = set(self.config["events"])
    self.drive_clips = self.events.intersection(cfg.get("sounds", {}), ext.DRIVE_EVENTS)
    self.outbox = {}
    self.filters = {tuple(pair) for pair in self.config.get("can", [])}
    self.network = "network" in ext.spec(item)["access"]
    self.metered = False
    self.path = worker_path(directory, item, worker_name) if worker_name else directory / item["manifest"]
    self.child = self.link = self.stderr = None
    self.tail = b""
    self.deadline = self.next_tick = self.next_report = 0.
    self.failed = False
    self.pending = {}
    self.metrics = {"calls": 0, "maxUs": 0, "status": "Waiting"}
    self.last = None
    self.cpu_start = None
    self.window_start = 0.
    self.next_check = 0.

  def report(self, status, now):
    self.metrics["status"] = status
    self.metrics["updated"] = round(now, 2)
    write(self.path.with_suffix(".status"), encode(self.metrics))
    self.next_report = now + 5

  def start(self, now):
    self.link, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    self.link.setblocking(False)
    env = {k: v for k, v in os.environ.items() if k in ("PYTHONPATH", "PATH", "LD_LIBRARY_PATH", "LANG", "VIRTUAL_ENV")}
    env.update(PYTHONNOUSERSITE="1", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", PYTHONDONTWRITEBYTECODE="1")
    args = [sys.executable, "-B", "-m", __name__, str(self.root), self.item["slot"], self.item["manifest"], str(peer.fileno())]
    if self.worker_name:
      args.append("--worker=" + self.worker_name)
    if self.metered:
      args.append("--metered")
    with peer:
      self.child = subprocess.Popen(args, env=env, pass_fds=(peer.fileno(),), start_new_session=True, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    self.stderr = self.child.stderr
    os.set_blocking(self.stderr.fileno(), False)
    self.tail = b""
    self.metrics.pop("errorTail", None)
    self.next_check = now + 1
    self.metrics.update(calls=0, maxUs=0, peakKiB=0, cpuPercent=0.)
    self.cpu_start = None
    self.next_report = 0.

  def drain_errors(self):
    # Bound memory and work per poll, including for a noisy worker.
    if self.stderr:
      with suppress(BlockingIOError):
        data = os.read(self.stderr.fileno(), 65536)
        if data:
          self.tail = (self.tail + data)[-8192:]
        else:
          self.stderr.close()
          self.stderr = None

  def error_tail(self):
    text = self.tail.decode("utf-8", "replace")
    if len(self.tail) == 8192:
      text = text.partition("\n")[2]
    for paths in ext.secret_files(self.root, self.item).values():
      if path := ext.saved_secret(paths):
        if value := path.read_text():
          text = text.replace(value, "[redacted]")
    lines = []
    for line in text.splitlines()[-6:]:
      if re.search(r"(?i)://|authorization|bearer |(?:password|token|secret|api[_-]?key)\W*[:=]", line):
        line = "[redacted]"
      lines.append("".join(c for c in line if c.isprintable()))
    return "\n".join(lines).strip()[-512:]

  def stop(self):
    if self.child:
      try:
        os.killpg(self.child.pid, signal.SIGKILL)
      except ProcessLookupError:
        pass
      self.child.wait(timeout=2)
      self.child = None
    if self.stderr:
      with suppress(OSError):
        self.drain_errors()
      if self.stderr:
        self.stderr.close()
        self.stderr = None
    if self.link:
      self.link.close()
      self.link = None
    self.deadline = 0.
    if self.worker_name:
      self.next_tick = 0.
    self.pending.clear()
    self.outbox.clear()

  def fail(self, reason, now):
    self.failed = True
    self.metrics["ready"] = False
    self.stop()
    if self.tail:
      with suppress(OSError, ValueError):
        if detail := self.error_tail():
          self.metrics["errorTail"] = detail
      self.tail = b""
    # A full runtime directory must not stop the other workers.
    with suppress(OSError):
      self.path.unlink(missing_ok=True)
      self.report(reason, now)

  def measure(self, cpu, rss, now):
    self.metrics["peakKiB"] = max(rss, self.metrics.get("peakKiB", 0))
    if rss > RSS_KB:
      self.fail("Memory limit", now)
      return
    if self.cpu_start is None:
      self.cpu_start, self.window_start = cpu, now
    elapsed = now - self.window_start
    usage = max(0., 100 * (cpu - self.cpu_start) / max(.1, elapsed))
    self.metrics["cpuPercent"] = round(usage, 2)
    if elapsed >= 10:
      if usage > 10:
        self.fail("CPU limit", now)
      self.cpu_start, self.window_start = cpu, now
    self.next_check = now + 1

  def check_idle(self, now):
    # Threads can keep working after handle() returns. Sample idle workers once a second.
    if sys.platform == "linux" and now >= self.next_check:
      fields = Path(f"/proc/{self.child.pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()
      cpu = (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
      self.measure(cpu, linux_peak_kib(self.child.pid), now)

  def collect(self, now):
    if not self.child or self.failed:
      return
    self.drain_errors()
    if self.child.poll() is not None:
      return self.fail("Worker stopped", now)
    if not self.deadline:
      self.check_idle(now)
      if not self.failed and now >= self.next_report and self.metrics.get("status") == "Running":
        self.report("Running", now)
      return
    if now >= self.deadline:
      return self.fail("Timed out", now)
    try:
      raw = self.link.recv(PACKET)
    except BlockingIOError:
      if not self.metrics["calls"]:
        self.check_idle(now)
      return
    if not raw:
      return self.fail("Worker stopped", now)
    packet = json.loads(raw)
    self.measure(float(packet["cpu"]), int(packet["rss"]), now)
    if self.failed:
      return
    self.deadline = 0.
    messages = packet.get("messages", {})
    if (type(messages) is not dict or len(encode(messages)) > 1024 or
        any(name not in self.config.get("publish", ()) for name in messages)):
      raise ValueError("Invalid service message")
    for name, data in messages.items():
      self.outbox[name] = output(data)
    self.metrics["calls"] += 1
    if self.worker_name:
      self.metrics["steps"] = packet["steps"]
    if self.network:
      self.metrics["dataLimited"] = bool(packet.get("dataLimited"))
    self.metrics["maxUs"] = max(self.metrics["maxUs"], int(packet["elapsed"]))
    if packet["data"] is not None:
      value = encode(output(packet["data"]))
      if value != self.last:
        write(self.path, value)
        self.last = value
    if self.metrics["calls"] == 1 or now >= self.next_report:
      self.report("Running", now)

  def shortcut(self, now, drive):
    # A busy handler can take the press on its next turn only if it is still fresh and from this drive.
    if self.metrics.get("shortcutDrive") != drive or now >= self.next_report:
      self.metrics["shortcutDrive"] = drive
      self.report(self.metrics["status"], now)
    path = self.path.with_suffix(".shortcut")
    if (drive and self.deadline) or not path.exists():
      return
    request = read(path)
    path.unlink(missing_ok=True)
    stamp = request.get("time")
    key = request.get("id")
    if (drive and request.get("drive") == drive and type(stamp) in (int, float) and 0 <= now - stamp <= SHORTCUT_LIFETIME
        and isinstance(key, str) and key in self.config["shortcuts"]):
      self.pending["shortcut"] = {"id": key}

  def send(self, changes, driving, now, *, online=False, metered=False, allow_clips=False, drive_id=0):
    if self.failed:
      return
    mode = self.config.get("mode", "always")
    paused = (self.network and not online) or (mode != "always" and (driving is None or (mode == "driving") != driving))
    if "action" in self.events:
      ready = driving is False and not paused
      if not ready:
        self.pending.pop("action", None)
        self.path.with_suffix(".request").unlink(missing_ok=True)
      if self.metrics.get("ready") != ready or now >= self.next_report:
        self.metrics["ready"] = ready
        self.report(self.metrics["status"], now)
    # Re-open network services when the transport changes so an existing socket cannot carry over.
    changed = self.network and self.metered != metered
    if changed:
      self.metered = metered
      self.metrics.pop("dataLimited", None)
    if "shortcut" in self.events:
      self.shortcut(now, drive_id if driving and not paused and not changed else 0)
    if paused or changed:
      if self.child:
        self.stop()
        self.path.unlink(missing_ok=True)
        self.last = None
        self.report("Waiting", now)
      if paused:
        return
    if "startup" in self.events and self.child is None:
      self.pending["startup"] = {}
    if "tick" in self.events and now >= self.next_tick:
      self.next_tick = now + self.config.get("period", 5)
      self.pending["tick"] = {"time": now}
    for name, data in changes.items():
      if name == "can":
        self.pending.pop("can", None)
        frames = [data[pair] for pair in self.filters if pair in data]
        if frames:
          self.pending["can"] = {"frames": frames}
      elif name == "message":
        latest = self.pending.get("message", {}).copy()
        for key in self.config.get("subscribe", []):
          pair = self.item["source"], key
          if pair in data:
            batch = {**latest, key: data[pair]}
            if len(encode(batch)) <= 2048:
              latest = batch
        if latest:
          self.pending["message"] = latest
      elif name in self.events:
        self.pending[name] = data
    if "action" in self.events and driving is False:
      request = self.path.with_suffix(".request")
      if request.exists():
        action = read(request)
        request.unlink(missing_ok=True)
        if now < action.get("expires", 0):
          self.pending["action"] = {"id": action["id"]}
    if self.drive_clips and not self.drive_clips.isdisjoint(self.pending):
      # A busy handler still receives the events, without playing a late or offroad sound.
      if "_playUntil" not in self.pending:
        self.pending["_playUntil"] = now + .5
      if not allow_clips or not driving:
        self.pending["_playUntil"] = 0.
    if self.pending and not self.deadline:
      if self.child is None:
        self.start(now)
      self.link.send(encode(self.pending))
      self.deadline = now + (TIMEOUT if self.metrics["calls"] else STARTUP_TIMEOUT)
      self.pending.clear()


def project(message, keys):
  result = {}
  for name in keys:
    value = message
    for field in name.split("."):
      value = getattr(value, field)
    result[name] = list(value) if name.endswith(".v") else value
  return result


class Events:
  def __init__(self, events, *, drive_clips=False):
    self.requested = set(events)
    self.driving = self.last_driving = self.engaged = None
    self.last_power = 0.
    self.online = self.metered = False
    self.streams = {"power"}
    if self.requested & {"engage", "disengage"}:
      self.streams.add("controls")
    self.streams.update(self.requested.intersection(ext.STREAMS))
    self.streams = sorted(self.streams)
    topics = {ext.STREAMS[k][0] for k in self.streams}
    self.drive_events = None
    if self.requested.intersection(ext.DRIVE_EVENTS):
      from openpilot.starpilot.software.zerog_audio import DriveEvents
      self.drive_events = DriveEvents(self.requested)
      topics.update(self.drive_events.topics)
    self.drive_clips = drive_clips
    if drive_clips:
      topics.add("selfdriveState")
    self.topics = sorted(topics)

  def sample(self, sm, now):
    changes = {}
    for event in self.streams:
      topic, fields = ext.STREAMS[event]
      if not sm.updated[topic] or not sm.valid[topic] or not sm.alive[topic]:
        continue
      try:
        data = project(sm[topic], fields)
        encode(data)
      except (AttributeError, ValueError, TypeError, OverflowError):
        continue
      if event == "power":
        stamp = sm.logMonoTime[topic] / 1e9
        if not 0 <= now - stamp <= 3:
          self.online, self.metered, self.driving = False, False, None
          continue
        device = sm[topic]
        self.online, self.metered = policy.network_status(device)
        driving = bool(data["started"])
        # Missing data pauses workers. Only a confirmed state change starts or ends a trip.
        if self.last_driving != driving:
          self.last_driving = driving
          changes["onroad" if driving else "offroad"] = {}
        self.driving, self.last_power = driving, stamp
      if event == "controls":
        engaged = bool(data["enabled"])
        if self.engaged is not None and self.engaged != engaged:
          changes["engage" if engaged else "disengage"] = {}
        self.engaged = engaged
      if event in self.requested:
        changes[event] = data
    if now - self.last_power > 3 or not sm.valid["deviceState"] or not sm.alive["deviceState"]:
      self.driving = None
      self.online = self.metered = False
    if self.drive_events is not None:
      drive = int(sm["deviceState"].startedMonoTime) if self.driving else 0
      changes.update(self.drive_events.sample(sm, int(now * 1e9), drive))
    return changes


def can_sample(sock, wanted, now):
  from openpilot.cereal import messaging
  frames = {}
  for _ in range(48):
    packet = messaging.recv_one_or_none(sock)
    if packet is None:
      break
    if not packet.valid or not 0 <= now - packet.logMonoTime <= 350_000_000:
      continue
    for frame in packet.can:
      pair = (frame.src, frame.address)
      if pair in wanted and len(frame.dat) <= 64:
        frames[pair] = {"bus": pair[0], "address": pair[1], "data": frame.dat.hex(), "timestamp": packet.logMonoTime}
  return frames


def sample_messages(services):
  data = {}
  for service in services:
    if service.outbox:
      for name, fields in service.outbox.items():
        data[service.item["source"], service.item["id"] + "/" + name] = fields
      service.outbox.clear()
  return data


def supervise(services, sm, events, root):
  import select
  filters = set().union(*(s.filters for s in services))
  if filters:
    from openpilot.cereal import messaging
    can = messaging.sub_sock("can", conflate=False)
  messages = any(s.config.get("publish") for s in services)
  workers = any(s.worker_name for s in services)
  shortcuts = "shortcut" in events.requested
  interval = .25 if len(events.topics) > 1 or filters or messages or workers or shortcuts else 1.
  next_sample = 0.
  while any(not s.failed for s in services):
    now = time.monotonic()
    sample = now >= next_sample
    if sample:
      if safe_mode(root):
        return
      sm.update(0)
      now = time.monotonic()
      changes = events.sample(sm, now)
      drive_id = int(sm["deviceState"].startedMonoTime) if shortcuts and events.driving else 0
      allow_clips = False
      if events.drive_clips:
        from openpilot.starpilot.software.zerog_audio import clip_allowed
        allow_clips = clip_allowed(sm, int(now * 1e9))
      if filters:
        changes["can"] = can_sample(can, filters, time.monotonic_ns())
      if messages:
        changes["message"] = sample_messages(services)
      if workers and ("onroad" in changes or "offroad" in changes):
        # Stop workers from the previous phase before starting the next group.
        services.sort(key=lambda s: s.config.get("mode") == ("driving" if events.driving else "parked"))
      next_sample = now + interval
    links = []
    for service in services:
      try:
        service.collect(now)
        if sample:
          service.send(changes, events.driving, now, online=events.online, metered=events.metered, allow_clips=allow_clips,
                       drive_id=drive_id)
        if service.deadline:
          links.append(service.link)
        if service.stderr:
          links.append(service.stderr)
      except (ValueError, TypeError, OSError, KeyError, IndexError, OverflowError, RecursionError):
        service.fail("Worker error", now)
    select.select(links, [], [], max(0., next_sample - time.monotonic()))


def configured(items, directory, root=ROOT):
  services = []
  for item in items:
    cfg = ext.spec(item)
    settings = item.get("settingValues", {})
    if cfg.get("service") and ext.enabled(cfg["service"], settings):
      services.append(Service(item, directory, root))
    for name, worker_cfg in cfg.get("workers", {}).items():
      if ext.enabled(worker_cfg, settings):
        services.append(Service(item, directory, root, worker_name=name))
  return services


def main():
  from openpilot.cereal import messaging
  slot = os.environ["STARPILOT_ZEROG_SLOT"]
  directory = current()
  directory.mkdir(mode=0o700, exist_ok=True)
  items = ext.active(ROOT, slot)
  services = configured(items, directory)
  if not services:
    return
  events = Events(set.union(*(s.events for s in services)), drive_clips=any(s.drive_clips for s in services))
  sm = messaging.SubMaster(events.topics, ignore_avg_freq=events.topics)
  try:
    supervise(services, sm, events, ROOT)
  finally:
    for service in services:
      service.stop()


if __name__ == "__main__":
  with socket.socket(fileno=int(sys.argv[4])) as channel:
    name = next((arg.removeprefix("--worker=") for arg in sys.argv[5:] if arg.startswith("--worker=")), None)
    try:
      worker(Path(sys.argv[1]), sys.argv[2], sys.argv[3], channel, metered="--metered" in sys.argv[5:], worker_name=name)
    except Exception:
      # Emit the traceback before closing the socket wakes the supervisor.
      import traceback
      traceback.print_exc()
      raise SystemExit(1) from None
