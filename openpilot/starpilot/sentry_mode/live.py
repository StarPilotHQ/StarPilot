"""Parked wide camera recorder. Only the motion loop can authorize capture or publish an event."""
from collections import deque
import threading
import time

from openpilot.starpilot.sentry_mode.storage import MAX_CLIP_BYTES
from openpilot.starpilot.sentry_mode.tracking import Tracker
from openpilot.starpilot.sentry_mode.preferences import Preferences
from openpilot.starpilot.sentry_mode.evidence import Obstruction
from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.galaxy.camera_request import boot_ns, sentry_lease

SECOND = 1_000_000_000
KEYFRAME = 0x8


class Buffer:
  def __init__(self):
    self.frames = deque()
    self.size = 0
    self.dimensions = (0, 0)
    self.pending = {}
    self.alerts = deque(maxlen=4)
    self.recent = deque(maxlen=6)
    self.people = deque(maxlen=55)
    self.context = deque(maxlen=55)

  def observe(self, stamp, jpeg, person):
    self.recent.append((stamp, jpeg))
    if person:
      self.people.append((stamp, jpeg))
    while self.people and stamp - self.people[0][0] > 10 * SECOND:
      self.people.popleft()

  def evidence(self, stamp):
    for seen, jpeg in reversed(self.people):
      if 0 <= stamp - seen <= 10 * SECOND:
        return jpeg, {"personAgeMs": (stamp - seen) // 1_000_000}
    for seen, jpeg in reversed(self.recent):
      if 0 <= stamp - seen <= 5 * SECOND // 2:
        return jpeg, {}
    return None, {}

  def observations(self, stamp):
    result = {}
    for seen, near, vehicle, approach in reversed(self.context):
      if not 0 <= stamp - seen <= 10 * SECOND:
        continue
      age = (stamp - seen) // 1_000_000
      if vehicle:
        result.setdefault("vehicleAgeMs", age)
      if approach:
        result.setdefault("approachAgeMs", age)
      if near:
        result.setdefault("nearSeconds", min(86400, near))
    return result

  def append(self, stamp, key, packet):
    if not self.frames and not key:
      return
    self.frames.append((stamp, key, packet))
    self.size += len(packet)
    retain = (46 if self.pending else 16) * SECOND
    while self.frames and (self.size > MAX_CLIP_BYTES or stamp - self.frames[0][0] > retain or not self.frames[0][1]):
      self.size -= len(self.frames.popleft()[2])

  def finish(self, now, flush=False):
    for event_id, impact in list(self.pending.items()):
      if not flush and now < impact + 30 * SECOND:
        continue
      del self.pending[event_id]
      start = max((ts for ts, key, _ in self.frames if key and ts <= impact - 15 * SECOND), default=0)
      packets = [data for ts, _, data in self.frames if start <= ts <= impact + 30 * SECOND]
      if packets:
        yield event_id, packets


class Detector:
  """Motion gate for the parked DSP detector."""
  def __init__(self, net, preferences=None):
    self.preferences = preferences or Preferences()
    self.obstruction = Obstruction()
    self.obscured = False
    import cv2
    self.cv = cv2
    self.reference = None
    self.last_scan = self.busy_until = self.quiet_since = 0
    self.net = net

  def detect(self, frame, now):
    import numpy as np
    w, h, stride = frame.width, frame.height, frame.stride
    if not (128 <= h <= 4096 and 128 <= w <= stride <= 8192 and len(frame.data) >= h * stride):
      return None
    offset = frame.uv_offset
    if h % 2 or w % 2 or offset < h * stride or len(frame.data) < offset + h // 2 * stride:
      return None
    y = np.frombuffer(frame.data, np.uint8, count=h * stride).reshape(h, stride)[:, :w]
    # Compare with the last full scan so slow movement accumulates between checks.
    thumb = self.cv.resize(y, (80, 48))
    self.obscured = self.preferences.obstruction and self.obstruction.observe(now, thumb, self.preferences.obstruction_delay)
    if self.reference is None:
      self.quiet_since = now
    else:
      delta = self.cv.absdiff(thumb, self.reference)
      if np.count_nonzero(delta > 20) >= 16:
        self.busy_until = now + 2 * SECOND
        self.quiet_since = now
      interval = 2 * SECOND if now - self.quiet_since >= 10 * SECOND else SECOND
      if not self.obscured and now >= self.busy_until and now - self.last_scan < interval:
        return None
    self.reference = thumb
    self.last_scan = now
    from openpilot.starpilot.sentry_mode.people import detect_people
    uv = np.frombuffer(frame.data, np.uint8, count=stride * (h // 2), offset=offset).reshape(h // 2, stride)[:, :w]
    boxes, self.cars, image = detect_people(self.net, y, uv.reshape(h // 2, w // 2, 2), vehicles=self.preferences.vehicle,
                                             person_score=self.preferences.person_score, vehicle_score=self.preferences.vehicle_score)
    if boxes or self.cars:
      self.quiet_since = now
      self.busy_until = now + 2 * SECOND
    ok, jpg = self.cv.imencode(".jpg", image, [self.cv.IMWRITE_JPEG_QUALITY, 85])
    return (jpg.tobytes(), boxes) if ok else None


def still(cv, frame):
  """A small JPEG of a camera frame."""
  import numpy as np
  w, h, stride, offset = frame.width, frame.height, frame.stride, frame.uv_offset
  if w % 2 or h % 2 or not 128 <= w <= stride or h < 128 or offset < h * stride or len(frame.data) < offset + h // 2 * stride:
    return None
  y = np.frombuffer(frame.data, np.uint8, count=h * stride).reshape(h, stride)[:, :w]
  uv = np.frombuffer(frame.data, np.uint8, count=h // 2 * stride, offset=offset).reshape(h // 2, stride)[:, :w].reshape(h // 2, w // 2, 2)
  width, height = 640, round(320 * h / w) * 2
  small = cv.cvtColorTwoPlane(cv.resize(y, (width, height), interpolation=cv.INTER_AREA),
                              cv.resize(uv, (width // 2, height // 2), interpolation=cv.INTER_AREA), cv.COLOR_YUV2BGR_NV12)
  ok, jpg = cv.imencode(".jpg", small, [cv.IMWRITE_JPEG_QUALITY, 85])
  return jpg.tobytes() if ok else None


class Live:
  def __init__(self, store):
    self.store = store
    self.preferences = Preferences()
    self.cabin = Buffer()
    self.progress = {}
    self.vision_retry = False
    self.failed_cameras = set()
    self.saving = set()
    self.lock = threading.Lock()
    self.buffer = Buffer()
    self.until = self.renew = 0
    self.workers = []
    self.retry = 0

  def health(self):
    now = boot_ns()
    if now < self.retry:
      return "Restarting camera and detection"
    if now >= self.until:
      return "Continuous capture paused"
    parts = []
    for key, label in (("wide", "Wide buffer"), ("cabin", "Cabin buffer"), ("vision", "DSP detection")):
      if key != "cabin" or self.preferences.cabin:
        if key == "vision" and self.vision_retry:
          parts.append("DSP retrying")
          continue
        stamp = self.progress.get(key)
        parts.append(label + (" active" if stamp is not None and 0 <= now - stamp < 4 * SECOND else " waiting"))
    if self.failed_cameras:
      parts.append("Clip save failed")
    return " · ".join(parts)

  def recording(self):
    """Events whose clips are still being collected or written, newest last, with their cameras."""
    clips = {}
    with self.lock:
      for camera, buffer in (("wide", self.buffer), ("cabin", self.cabin)):
        for event_id in [event_id for event_id, saving in self.saving if saving == camera] + list(buffer.pending):
          clips.setdefault(event_id, []).append(camera)
    return clips

  def update(self, armed):
    now = boot_ns()
    failed = any(not worker.is_alive() for worker in self.workers)
    if self.workers and self.until and any(now - (stamp or self.started) > 12 * SECOND
                                          for key, stamp in self.progress.items() if key != "vision" or not self.vision_retry):
      failed = True
    if not armed or failed or (self.workers and now >= self.until):
      self.until = 0
      if self.renew:
        try:
          sentry_lease(False)
        except OSError:
          cloudlog.exception("Sentry lease will expire automatically")
        self.renew = 0
      if failed:
        self.retry = now + 10 * SECOND
      if self.workers and not any(worker.is_alive() for worker in self.workers):
        self.workers.clear()
        self.buffer = Buffer()
        self.cabin = Buffer()
      return
    if now < self.retry:
      return
    if now >= self.renew:
      try:
        sentry_lease(True)
      except OSError:
        self.until = 0
        self.retry = now + 10 * SECOND
        cloudlog.exception("Sentry video lease unavailable")
        return
      self.renew = now + SECOND
    self.until = now + SECOND
    if not self.workers:
      self.started = now
      self.vision_retry = False
      self.failed_cameras.clear()
      self.progress = {"wide": None, "vision": None}
      targets = [self.run, self.vision]
      if self.preferences.cabin:
        self.progress["cabin"] = None
        targets.extend((self.run_cabin, self.cabin_stills))
      for target in targets:
        worker = threading.Thread(target=target, daemon=True)
        worker.start()
        self.workers.append(worker)

  def close(self):
    self.update(False)
    for worker in self.workers:
      worker.join(timeout=1)

  def vision(self):
    from openpilot.starpilot.sentry_mode.people import person_net
    while boot_ns() < self.until:
      try:
        with person_net() as net:
          self.scan(Detector(net, self.preferences))
      except Exception:
        # A DSP restart should not interrupt recording or the motion loop.
        if not self.vision_retry:
          cloudlog.exception("Sentry DSP unavailable")
        self.vision_retry = True
        self.progress["vision"] = None
        retry = boot_ns() + 4 * SECOND
        while boot_ns() < min(self.until, retry):
          time.sleep(0.1)

  def cabin_stills(self):
    """Keeps a recent cabin photo for events. Losing it never interrupts recording."""
    from msgq.visionipc import VisionIpcClient
    from openpilot.cereal.visionipc import VisionStreamType
    client = None
    failed = False
    while boot_ns() < self.until:
      try:
        if client is None:
          import cv2
          client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_CABIN, True)
        frame = client.recv(timeout_ms=100) if client.is_connected() or client.connect(False) else None
        age = boot_ns() - client.timestamp_eof if frame is not None else -1
        jpeg = still(cv2, frame) if 0 <= age < SECOND else None
        if jpeg:
          with self.lock:
            self.cabin.observe(time.monotonic_ns() - age, jpeg, False)
          failed = False
      except Exception:
        if not failed:
          cloudlog.exception("Sentry cabin photo unavailable")
        failed = True
        client = None
      time.sleep(1)

  def scan(self, detector):
    from msgq.visionipc import VisionIpcClient
    from openpilot.cereal.visionipc import VisionStreamType
    settings = detector.preferences
    tracker = Tracker(settings.growth, settings.duration)
    vehicles = Tracker(settings.vehicle_growth, vehicle=True)
    client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_WIDE_ROAD, True)
    deadline = boot_ns() + 8 * SECOND
    while boot_ns() < self.until and not client.connect(False):
      if boot_ns() > deadline:
        raise TimeoutError("Waiting for wide camera")
      time.sleep(0.1)
    last_received = boot_ns()
    while boot_ns() < self.until:
      started = boot_ns()
      if started - last_received > 6 * SECOND:
        raise TimeoutError("Wide camera frames stalled")
      if not client.is_connected() and not client.connect(False):  # camerad restarts when the cameras in use change.
        time.sleep(0.1)
        continue
      frame = client.recv(timeout_ms=100)
      if frame is None:
        continue
      now = boot_ns()
      age = now - client.timestamp_eof
      if not 0 <= age < SECOND or now >= self.until:
        continue
      last_received = now
      stamp = time.monotonic_ns() - age
      result = detector.detect(frame, now)
      if result and boot_ns() < self.until:
        with self.lock:
          jpeg, boxes = result
          self.progress["vision"] = boot_ns()
          self.vision_retry = False
          events = tracker.update(stamp, boxes)
          self.buffer.observe(stamp, jpeg, tracker.confirmed)
          approach = "approach" in events
          if settings.vehicle:
            events.extend(vehicles.update(stamp, detector.cars))
          if detector.obscured:
            events.append("obstruction")
          self.buffer.context.append((stamp, tracker.near_seconds, vehicles.confirmed, approach))
          for trigger in events:
            self.buffer.alerts.append((trigger, stamp, jpeg))
      time.sleep(max(0, 0.2 - (boot_ns() - started) / SECOND))

  def next_alert(self, preferences, now):
    with self.lock:
      while self.buffer.alerts and boot_ns() < self.until:
        # A frame may arrive between the owner sampling its clock and taking this lock.
        if self.buffer.alerts[0][1] > now:
          break
        trigger, stamp, jpeg = self.buffer.alerts.popleft()
        if getattr(preferences, trigger) and 0 <= now - stamp <= SECOND:
          return trigger, stamp, jpeg
    return None

  def record(self, kind, stamp, permitted, *, trigger=None, jpeg=None, muted=False, peak=None):
    if jpeg is None and trigger in (None, "impact"):
      with self.lock:
        jpeg, details = self.buffer.evidence(stamp) if boot_ns() < self.until else (None, {})
    else:
      details = {}
    if not jpeg and not trigger and boot_ns() >= self.until:
      return None
    if trigger in (None, "impact") and boot_ns() < self.until:
      with self.lock:
        details.update(self.buffer.observations(stamp))
    if peak is not None:
      details["peakMg"] = peak
    if trigger == "linger":
      details["lingerSeconds"] = self.preferences.duration
    if trigger:
      details["trigger"] = trigger
    if muted:
      details["muted"] = True
    images = {"wide": jpeg} if jpeg else {}
    if self.preferences.cabin and boot_ns() < self.until:
      with self.lock:
        cabin, _ = self.cabin.evidence(stamp)
      if cabin:
        images["cabin"] = cabin
    receipt = self.store.record(kind, stamp, images=images, details=details, permitted=permitted,
                                cameras=2 if self.preferences.cabin else 1)
    with self.lock:
      self.buffer.pending[receipt.event_id] = stamp
      if self.preferences.cabin:
        self.cabin.pending[receipt.event_id] = stamp
    return receipt

  def save(self, now, flush=False, camera="wide"):
    buffer = self.cabin if camera == "cabin" else self.buffer
    with self.lock:
      clips = list(buffer.finish(now, flush))
      self.saving.update((event_id, camera) for event_id, _ in clips)
    for event_id, packets in clips:
      try:
        self.store.save_clip(event_id, packets, camera, buffer.dimensions)
        self.failed_cameras.discard(camera)
      except Exception:
        self.failed_cameras.add(camera)
        cloudlog.exception("Sentry video unavailable")
      finally:
        with self.lock:
          self.saving.discard((event_id, camera))

  def run_cabin(self):
    self.run("cabin")

  def run(self, camera="wide"):
    stream = "livestreamCabinEncodeData" if camera == "cabin" else "livestreamWideRoadEncodeData"
    buffer = self.cabin if camera == "cabin" else self.buffer
    try:
      from openpilot.cereal import messaging
      sock = messaging.sub_sock(stream, timeout=100)
      previous = None
      while boot_ns() < self.until:
        msg = messaging.recv_one(sock)
        if msg is None or not msg.valid or boot_ns() >= self.until:
          continue
        data = getattr(msg, stream)
        stamp = time.monotonic_ns() - (boot_ns() - data.idx.timestampEof)
        if not 0 <= time.monotonic_ns() - stamp < SECOND:
          continue
        key = bool(data.idx.flags & KEYFRAME)
        packet = data.header + data.data
        dimensions = (int(data.width), int(data.height))
        if previous is not None and (data.idx.frameId != previous + 1 or dimensions != buffer.dimensions):
          self.save(stamp, flush=True, camera=camera)
          with self.lock:
            buffer.frames.clear()
            buffer.size = 0
        previous = data.idx.frameId
        with self.lock:
          buffer.dimensions = dimensions
          buffer.append(stamp, key, packet)
          if buffer.frames:
            self.progress[camera] = boot_ns()
        self.save(stamp, camera=camera)
    except Exception:
      cloudlog.exception("Sentry Live stopped, using motion snapshots")
    finally:
      self.save(time.monotonic_ns(), flush=True, camera=camera)
