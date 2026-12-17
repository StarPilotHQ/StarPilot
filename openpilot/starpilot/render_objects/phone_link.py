"""One outstanding SPO1 request for the display detector."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import select
import socket
import struct
import time

import numpy as np

from openpilot.starpilot.render_objects import student

PART = 1200
REQUEST = struct.Struct("<4sBBHHIQ")
REPLY = struct.Struct("<4sBBIQffH")
ROW = np.dtype([("index", "<u2"), ("values", "<f2", 16)])
MAX_ROWS = 120
FRESH_NS = 400_000_000
INTERVAL_NS = 66_666_667
PROBE_NS = 500_000_000
FAILOVER_NS = 4_000_000_000
RECOVER_REPLIES = 8
BURST = 8
COPIES = 2
COPY_GAP_S = .003
JPEG_QUALITY = 75
SILENT = "Phone silent"
ONLY = "phone only"


def _encode(packed):
  from PIL import Image

  z = packed[0]
  y = z[:4].reshape(2, 2, 192, 320).transpose(2, 0, 3, 1).reshape(384, 640)
  parts = []
  for plane in (y, z[4], z[5]):
    data = BytesIO()
    Image.fromarray(plane).save(data, "JPEG", quality=JPEG_QUALITY)
    parts.append(data.getvalue())
  return struct.pack("<III", *map(len, parts)) + b"".join(parts)


def _unpack(data, seq, sent_ns):
  if len(data) < REPLY.size:
    return None
  magic, kind, flags, number, stamp, _, _, count = REPLY.unpack_from(data)
  if (magic, kind, flags, number, stamp) != (b"SPO1", 2, 0, seq, sent_ns):
    return None
  if count > MAX_ROWS or len(data) != REPLY.size + count * ROW.itemsize:
    return None
  rows = np.frombuffer(data, ROW, offset=REPLY.size)
  ids = rows["index"]
  if np.any(ids >= student.OUTPUT[1]) or np.unique(ids).size != count or not np.isfinite(rows["values"]).all():
    return None
  packed = np.zeros(student.OUTPUT, np.float32)
  packed[0, :, :12] = -100.
  packed[0, ids] = rows["values"]
  return packed


def _exchange(address, seq, packed, send_by, expires):
  blob = _encode(packed)
  count = (len(blob) + PART - 1) // PART
  with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    sock.setblocking(False)
    sock.connect(address)
    sent = time.monotonic_ns()
    for copy in range(COPIES):
      for n in range(count):
        i = n if copy % 2 == 0 else count - 1 - n
        if time.monotonic_ns() >= send_by:
          return None
        header = REQUEST.pack(b"SPO1", 1, 0, i, count, seq, sent)
        while True:
          try:
            sock.send(header + blob[i * PART:(i + 1) * PART])
            break
          except BlockingIOError:
            if not select.select([], [sock], [], max(0, send_by - time.monotonic_ns()) / 1e9)[1]:
              return None
        if n % BURST == BURST - 1:
          select.select([], [], [], .0005)
      select.select([], [], [], COPY_GAP_S)
    while (left := expires - time.monotonic_ns()) > 0:
      if not select.select([sock], [], [], left / 1e9)[0]:
        break
      data = sock.recv(REPLY.size + MAX_ROWS * ROW.itemsize + 1)
      received = time.monotonic_ns()
      head = _unpack(data, seq, sent)
      if head is not None:
        return head, received, (received - sent) / 1e6
  return None


class PhoneLink:
  def __init__(self, host: str):
    name, sep, port = host.partition(":")
    self.host = host
    self.address = (name, int(port) if sep else 5601)
    if not name or not 0 < self.address[1] <= 65535:
      raise ValueError("invalid phone endpoint")
    self._worker = ThreadPoolExecutor(max_workers=1)
    self._seq = time.monotonic_ns() & 0xffffffff
    self._job = None
    self._next = self._expires = self._retry = 0
    self._received = self._rtt = None
    self._lost = self._replies = 0
    now = time.monotonic_ns()
    self.mode = "phone"
    self.reason = "starting"
    self.only = False
    self._last_ok = now
    self._good = 0
    self._probe_next = 0
    self._last_try = now

  def close(self):
    self._worker.shutdown(wait=False, cancel_futures=True)

  def discard(self):
    if self.mode == "phone":
      self._expires = 0

  def health(self):
    age = None if self._received is None else (time.monotonic_ns() - self._received) / 1e6
    return {"phone_age_ms": age, "phone_rtt_ms": self._rtt, "phone_lost": self._lost, "phone_replies": self._replies,
            "phone_mode": self.mode, "phone_reason": self.reason}

  def _switch(self, mode, reason):
    self.mode = mode
    self.reason = reason
    self._good = 0
    self._last_ok = time.monotonic_ns()

  def set_only(self, only: bool) -> None:
    if only == self.only:
      return
    self.only = only
    if only:
      self.mode = "phone"
      self._good = 0
      self._last_ok = time.monotonic_ns()
      self.reason = ONLY
    elif self.reason in (ONLY, SILENT):
      self.reason = "fallback on"

  def _check(self, now):
    if self.mode == "phone" and now - self._last_ok > FAILOVER_NS:
      if self.only:
        self.reason = SILENT
      else:
        self._switch("gpu", f"no replies {FAILOVER_NS // 1_000_000_000} s")

  def _answered(self, now, ok):
    if ok:
      self._last_ok = now
      if self.only and self.reason == SILENT:
        self.reason = ONLY
      if self.mode == "gpu":
        self._good += 1
        if self._good >= RECOVER_REPLIES:
          self._switch("phone", f"{RECOVER_REPLIES} steady replies")
    else:
      self._good = 0

  @property
  def throttled(self):
    return self.mode == "phone" and time.monotonic_ns() < self._next

  def submit(self, packed, capture_ns, drive_deadline):
    now = time.monotonic_ns()
    expires = capture_ns + FRESH_NS
    if now - self._last_try > FAILOVER_NS:
      self._last_ok = now
    self._last_try = now
    self._check(now)
    gate = max(self._next, self._retry) if self.mode == "phone" else self._probe_next
    if now < gate or not capture_ns <= now < min(expires, drive_deadline):
      return False
    if self._expires or (self._job is not None and not self._job.done()):
      return False
    self._seq = (self._seq + 1) & 0xffffffff or 1
    self._job = self._worker.submit(_exchange, self.address, self._seq, packed.copy(), min(expires, drive_deadline), expires)
    self._expires = expires
    self._next = now + INTERVAL_NS
    self._probe_next = now + PROBE_NS
    return True

  def poll(self):
    """Return (still waiting, packed head). Only the worker may wait for a datagram."""
    now = time.monotonic_ns()
    self._check(now)
    if not self._expires:
      return False, None
    if now < self._expires and not self._job.done():
      return self.mode == "phone", None
    result = None
    try:
      if now < self._expires:
        result = self._job.result()
    except Exception:
      result = None
    finally:
      self._expires = 0
      if result is None:
        self._lost += 1
        self._retry = now + 500_000_000
    self._answered(now, result is not None)
    if result is None:
      return False, None
    head, self._received, self._rtt = result
    self._replies += 1
    return False, head if self.mode == "phone" else None
