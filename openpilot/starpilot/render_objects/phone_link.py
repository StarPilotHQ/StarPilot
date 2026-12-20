"""One outstanding SPO1 request for the display detector."""
from io import BytesIO
from collections import deque
import os
import select
import math
import socket
import struct
import threading
import time
from time import thread_time
from typing import NamedTuple

import numpy as np

from openpilot.starpilot.render_objects import student

PART = 1200
REQUEST = struct.Struct("<4sBBHHIQ")
REPLY = struct.Struct("<4sBBIQffH")
ROW = np.dtype([("index", "<u2"), ("values", "<f2", 16)])
MASK = struct.Struct("<4sBBHHIQfHH")
MASK_W, MASK_H, MASK_CHUNKS = 160, 96, 4
MASK_BYTES = MASK_W * MASK_H // 4
MASK_PENDING = 4
SENT_KEEP = 16
MAX_ROWS = 120
FRESH_NS = 400_000_000
INTERVAL_NS = 66_666_667
DUAL_INTERVAL_NS = 50_000_000
WIDE_RETRY_NS = 1_000_000_000
PROBE_NS = 500_000_000
FAILOVER_NS = 4_000_000_000
RECOVER_REPLIES = 8
BURST = 8
COPIES = 2
LOSS_WINDOW = 40
COPY_GAP_S = .003
JPEG_QUALITY = 75
SILENT = "Phone silent"
ONLY = "phone only"


def _encode(packed):
  from openpilot.starpilot.render_objects.detect import cv2

  z = packed[0]
  y = z[:4].reshape(2, 2, 192, 320).transpose(2, 0, 3, 1).reshape(384, 640)
  parts = []
  for plane in (y, z[4], z[5]):
    if cv2 is not None:
      parts.append(cv2.imencode(".jpg", np.ascontiguousarray(plane), [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])[1].tobytes())
      continue
    from PIL import Image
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


class PhoneMask(NamedTuple):
  seq: int
  sent_ns: int
  model_ms: float
  codes: np.ndarray  # (MASK_H, MASK_W) uint8: bit 0 drivable road, bit 1 lane line, over the sent frame at 4x down


def mask_codes(bits: bytes, width: int = MASK_W, height: int = MASK_H) -> np.ndarray:
  """2 bits a pixel, 4 pixels a byte, first pixel in the low bits, rows first."""
  b = np.frombuffer(bits, np.uint8)
  return np.stack([(b >> shift) & 3 for shift in (0, 2, 4, 6)], -1).reshape(height, width)


class MaskAssembler:
  """Joins the phone's road mask chunks (SPO1 type 3) by seq; a mask missing a chunk is dropped once newer ones crowd it out."""

  def __init__(self):
    self.parts = {}
    self.done = deque(maxlen=SENT_KEEP)
    self.bad = self.incomplete = 0

  def add(self, data) -> PhoneMask | None:
    if len(data) < MASK.size:
      self.bad += 1
      return None
    magic, kind, version, index, count, seq, sent, ms, width, height = MASK.unpack_from(data)
    size = (MASK_BYTES + MASK_CHUNKS - 1) // MASK_CHUNKS
    if (magic, kind, version, count, width, height) != (b"SPO1", 3, 1, MASK_CHUNKS, MASK_W, MASK_H) or index >= count or \
       len(data) - MASK.size != min(size, MASK_BYTES - index * size) or not math.isfinite(ms):
      self.bad += 1
      return None
    key = (seq, sent)
    if key in self.done:
      return None
    part = self.parts.setdefault(key, {})
    part[index] = bytes(data[MASK.size:])
    if len(part) < count:
      while len(self.parts) > MASK_PENDING:
        del self.parts[next(iter(self.parts))]
        self.incomplete += 1
      return None
    del self.parts[key]
    self.done.append(key)
    return PhoneMask(seq, sent, float(ms), mask_codes(b"".join(part[i] for i in range(count))))


def _route(data, on_mask):
  """True when the datagram is a road mask chunk, which never reaches the detector reply parser."""
  if len(data) > 4 and data[4] == 3:
    if on_mask is not None:
      on_mask(data)
    return True
  return False


def _drain(sock, on_mask):
  while True:
    try:
      data = sock.recv(PART + MASK.size + 64)
    except (BlockingIOError, InterruptedError):
      return
    _route(data, on_mask)


def _exchange(address, seq, packed, send_by, expires, allowed=None, info=None, copies=1, get_sock=None, on_mask=None):
  info = {} if info is None else info
  t0 = time.monotonic_ns()
  blob = _encode(packed)
  info["encode_ms"] = (time.monotonic_ns() - t0) / 1e6
  info["why"] = "timeout"
  count = (len(blob) + PART - 1) // PART
  if get_sock is None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as own:
      own.setblocking(False)
      own.connect(address)
      return _talk(own, seq, blob, count, send_by, expires, allowed, info, copies, on_mask)
  sock = get_sock()
  _drain(sock, on_mask)
  return _talk(sock, seq, blob, count, send_by, expires, allowed, info, copies, on_mask)


def _talk(sock, seq, blob, count, send_by, expires, allowed, info, copies, on_mask):
  sent = time.monotonic_ns()
  info["sent_ns"] = sent
  for copy in range(copies):
    for n in range(count):
      i = n if copy % 2 == 0 else count - 1 - n
      header = REQUEST.pack(b"SPO1", 1, 0, i, count, seq, sent)
      while True:
        if allowed is not None and not allowed():
          info["why"] = "hold"
          return None
        if time.monotonic_ns() >= send_by:
          info["why"] = "stale"
          return None
        try:
          sock.send(header + blob[i * PART:(i + 1) * PART])
          break
        except BlockingIOError:
          if not select.select([], [sock], [], max(0, send_by - time.monotonic_ns()) / 1e9)[1]:
            info["why"] = "stale"
            return None
      if n % BURST == BURST - 1:
        select.select([], [], [], .0005)
    select.select([], [], [], COPY_GAP_S)
  while (left := expires - time.monotonic_ns()) > 0:
    if not select.select([sock], [], [], min(left / 1e9, .02))[0]:
      if allowed is not None and not allowed():
        info["why"] = "hold"
        break
      continue
    data = sock.recv(REPLY.size + MAX_ROWS * ROW.itemsize + 1)
    received = time.monotonic_ns()
    if _route(data, on_mask):
      continue
    head = _unpack(data, seq, sent)
    if head is not None:
      return head, received, (received - sent) / 1e6
  return None


def _thread_sched(tid):
  try:
    with open(f"/proc/self/task/{int(tid)}/stat") as f:
      fields = f.read().rsplit(")", 1)[1].split()
    with open(f"/proc/self/task/{int(tid)}/status") as f:
      cpus = next(line.split(":", 1)[1].strip() for line in f if line.startswith("Cpus_allowed_list"))
    return {"policy": {"0": "other", "3": "batch", "5": "idle"}.get(fields[38], fields[38]), "nice": int(fields[16]), "cpus": cpus}
  except (OSError, TypeError, ValueError, IndexError, StopIteration):
    return None


class PhoneFrame(NamedTuple):
  packed: np.ndarray
  width: int
  height: int
  frame_id: int
  eof_ns: int
  wide: bool = False


class PhoneSender(threading.Thread):
  def __init__(self, link, camera, wide_camera):
    super().__init__(name="PhoneSender", daemon=True)
    self.link = link
    self.camera_factory = camera
    self.wide_factory = wide_camera
    self.wide = None
    self.wide_retry = 0

  def _read_wide(self):
    try:
      if self.wide is None:
        self.wide = self.wide_factory()
      frame = self.wide.read()
      if frame is not None and 0 <= time.monotonic_ns() - frame.eof_ns < FRESH_NS:
        return frame
    except Exception:
      self.wide = None
    self.wide_retry = time.monotonic_ns() + WIDE_RETRY_NS
    return None

  def run(self):
    try:
      os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
    except (AttributeError, OSError):
      pass
    try:
      os.setpriority(os.PRIO_PROCESS, 0, 0)
    except (AttributeError, OSError):
      pass
    try:
      os.sched_setaffinity(0, range(os.sysconf("SC_NPROCESSORS_CONF")))
    except (AttributeError, OSError):
      pass

    camera = None
    wide_epoch = None
    while (epoch := self.link.wait_ready()) is not None:
      self.link.thread_cpu_ms = thread_time() * 1e3
      dual = self.wide_factory is not None and self.link.mode == "phone" and time.monotonic_ns() >= self.wide_retry
      if dual and wide_epoch == epoch:
        wide_epoch = None
        frame = self._read_wide()
        if frame is None:
          self.link.skip_wide()
        else:
          self.link.send(frame, epoch, DUAL_INTERVAL_NS)
        continue
      try:
        if camera is None:
          camera = self.camera_factory()
        frame = camera.read()
      except Exception:
        camera = None
        time.sleep(.1)
        continue
      if frame is not None:
        sent = self.link.send(frame, epoch, DUAL_INTERVAL_NS if dual else INTERVAL_NS)
        wide_epoch = epoch if dual and sent else None


class PhoneLink:
  def __init__(self, host: str, camera, wide_camera=None):
    name, sep, port = host.partition(":")
    self.host = host
    self.address = (name, int(port) if sep else 5601)
    if not name or not 0 < self.address[1] <= 65535:
      raise ValueError("invalid phone endpoint")
    self._ready = threading.Condition()
    self._closed = False
    self._deadline = self._epoch = 0
    self._latest = None
    self._seq = time.monotonic_ns() & 0xffffffff
    self._next = 0
    self._received = self._rtt = None
    self._lost = self._replies = 0
    self._wide_replies = 0
    now = time.monotonic_ns()
    self.mode = "phone"
    self.reason = "starting"
    self.only = False
    self._last_ok = now
    self._good = 0
    self._probe_next = 0
    self._last_try = now
    self.thread_cpu_ms = 0.
    self.copies = 1
    self._outcomes = deque(maxlen=LOSS_WINDOW)
    self._cpu_mark = 0.
    self._sock = None
    self._masks = MaskAssembler()
    self._sent = {}
    self._mask = None
    self._mask_total = 0
    self._window_reset()

    self.sender = PhoneSender(self, camera, wide_camera)
    self.sender.start()

  def close(self):
    with self._ready:
      self._closed = True
      self._deadline = 0
      self._epoch += 1
      self._ready.notify()
    self.sender.join(timeout=.5)
    self._drop_socket()

  def _drop_socket(self):
    if self._sock is not None:
      try:
        self._sock.close()
      except OSError:
        pass
      self._sock = None

  def _socket(self):
    if self._sock is None:
      sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
      sock.setblocking(False)
      sock.connect(self.address)
      self._sock = sock
    return self._sock

  def _on_mask(self, data):
    """Sender thread only. A finished mask is kept with the frame it was made from, by seq."""
    mask = self._masks.add(data)
    if mask is None:
      return
    with self._ready:
      frame = self._sent.get(mask.seq)
      sent = None if frame is None else frame[0] if frame[0] is not None else frame[2].get("sent_ns")
      if sent != mask.sent_ns:
        self._win["mask_unmatched"] += 1
        return
      self._mask = mask, frame[1], time.monotonic_ns()
      self._mask_total += 1
      self._win["masks"] += 1
      if len(self._win_mask_ms) < 1000:
        self._win_mask_ms.append(mask.model_ms)

  def take_mask(self):
    """(PhoneMask, the PhoneFrame it came from, received ns) once per new mask, else None."""
    with self._ready:
      out, self._mask = self._mask, None
      return out

  def update(self, deadline, hold=True):
    """Refresh permission to send and consume the latest reply. A hold also drops in-flight work; a lapsed health deadline only stops new sends."""
    with self._ready:
      now = time.monotonic_ns()
      if deadline <= now:
        if self._deadline and hold:
          self._epoch += 1
        self._latest = None
      else:
        if now - self._last_try > FAILOVER_NS:
          self._last_ok = now
        self._last_try = now
        self._check(now)
        if self._deadline <= now:
          self._ready.notify()
      self._deadline = deadline
      result, self._latest = self._latest, None
      return self.mode, result

  def wait_ready(self):
    with self._ready:
      while not self._closed:
        now = time.monotonic_ns()
        if now >= self._deadline:
          self._ready.wait()
        elif now < (gate := self._gate()):
          self._ready.wait((gate - now) / 1e9)
        else:
          return self._epoch
    return None

  def _gate(self):
    return self._next if self.mode == "phone" else self._probe_next

  def skip_wide(self):
    with self._ready:
      self._next += INTERVAL_NS - DUAL_INTERVAL_NS

  def health(self):
    with self._ready:
      age = None if self._received is None else (time.monotonic_ns() - self._received) / 1e6
      return {"phone_age_ms": age, "phone_rtt_ms": self._rtt, "phone_lost": self._lost, "phone_replies": self._replies,
              "phone_replies_narrow": self._replies - self._wide_replies, "phone_replies_wide": self._wide_replies,
              "phone_mode": self.mode, "phone_reason": self.reason, "phone_masks": self._mask_total}

  def _switch(self, mode, reason):
    self.mode = mode
    self.reason = reason
    self._good = 0
    self._last_ok = time.monotonic_ns()

  def set_only(self, only: bool) -> None:
    with self._ready:
      if only == self.only:
        return
      self.only = only
      if only:
        self._switch("phone", ONLY)
      elif self.reason in (ONLY, SILENT):
        self.reason = "fallback on"
      self._ready.notify()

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

  def _window_reset(self):
    self._win = {"sent": 0, "sent_wide": 0, "replies": 0, "replies_wide": 0, "timeout": 0, "hold": 0, "stale": 0, "send_error": 0, "late": 0, "skipped_stale": 0,
                 "masks": 0, "mask_unmatched": 0}
    self._win_mask_ms = []
    self._win_errors = {}
    if hasattr(self, "_masks"):
      self._masks.bad = self._masks.incomplete = 0
    self._win_rtt = []
    self._win_encode = []
    self._win_rows = []
    self._win_logit = None
    self._win_start = time.monotonic_ns()

  def window(self):
    with self._ready:
      seconds = max(1e-9, (time.monotonic_ns() - self._win_start) / 1e9)
      out = {f"phone_win_{k}": v for k, v in self._win.items()}
      out["phone_win_sent_per_s"] = round(self._win["sent"] / seconds, 2)
      out["phone_win_replies_per_s"] = round(self._win["replies"] / seconds, 2)
      rtt = np.array(self._win_rtt) if self._win_rtt else None
      out["phone_win_rtt_ms_p50_p95_max"] = None if rtt is None else [round(float(np.percentile(rtt, q)), 1) for q in (50, 95, 100)]
      out["phone_win_rows_mean"] = round(float(np.mean(self._win_rows)), 1) if self._win_rows else None
      out["phone_win_logit_max"] = None if self._win_logit is None else round(self._win_logit, 2)
      out["phone_win_encode_ms_p50"] = round(float(np.median(self._win_encode)), 1) if self._win_encode else None
      out["phone_win_copies"] = self.copies
      out["phone_win_send_errors"] = dict(self._win_errors)
      out["phone_win_masks_per_s"] = round(self._win["masks"] / seconds, 2)
      out["phone_win_mask_model_ms_p50"] = round(float(np.median(self._win_mask_ms)), 1) if self._win_mask_ms else None
      out["phone_win_mask_bad"], out["phone_win_mask_incomplete"] = self._masks.bad, self._masks.incomplete
      out["phone_sender_sched"] = _thread_sched(getattr(self.sender, "native_id", None))
      out["phone_sender_cpu_ms"] = round(self.thread_cpu_ms - self._cpu_mark, 1)
      self._cpu_mark = self.thread_cpu_ms
      self._window_reset()
      return out

  def send(self, frame, epoch, interval_ns=INTERVAL_NS):
    """Return whether the request ran in this epoch, including a lost reply."""
    def allowed():
      return epoch == self._epoch

    expires = frame.eof_ns + FRESH_NS
    with self._ready:
      now = time.monotonic_ns()
      if not allowed() or now >= self._deadline or now < self._gate():
        return False
      if not frame.eof_ns <= now < expires:
        self._win["skipped_stale"] += 1
        return False
      self._seq = (self._seq + 1) & 0xffffffff or 1
      self._next = now + interval_ns
      self._probe_next = now + PROBE_NS
      self._win["sent"] += 1
      self._win["sent_wide"] += frame.wide
      seq = self._seq
      info = {}
      self._sent[seq] = [None, frame, info]
      while len(self._sent) > SENT_KEEP:
        del self._sent[next(iter(self._sent))]
    try:
      result = _exchange(self.address, seq, frame.packed, expires, expires, allowed, info=info, copies=self.copies,
                         get_sock=self._socket, on_mask=self._on_mask)
    except Exception as error:
      result = None
      info["why"] = "send_error"
      info["error"] = getattr(error, "errno", None) and f"{type(error).__name__}:{error.errno}" or type(error).__name__
      self._drop_socket()
    with self._ready:
      if seq in self._sent:
        self._sent[seq][0] = info.get("sent_ns", -1)
        self._sent[seq][2] = {}
      if "error" in info:
        self._win_errors[info["error"]] = self._win_errors.get(info["error"], 0) + 1
      if "encode_ms" in info and len(self._win_encode) < 1000:
        self._win_encode.append(info["encode_ms"])
      if epoch != self._epoch:
        self._win["hold"] += 1
        return False
      now = time.monotonic_ns()
      if now >= expires and result is not None:
        result = None
        info["why"] = "late"
      if result is None:
        self._win[info.get("why", "timeout")] += 1
      self._outcomes.append(result is None and info.get("why", "timeout") == "timeout")
      lost = sum(self._outcomes)
      if lost >= 3:
        self.copies = COPIES
      elif lost <= 1:
        self.copies = 1
      self._answered(now, result is not None)
      if result is None:
        self._lost += 1
        self._next = now + interval_ns
        return True
      head, self._received, self._rtt = result
      self._replies += 1
      self._win["replies"] += 1
      self._win["replies_wide"] += frame.wide
      self._wide_replies += frame.wide
      if len(self._win_rtt) < 1000:
        self._win_rtt.append(self._rtt)
      if isinstance(head, np.ndarray) and head.shape == student.OUTPUT and len(self._win_rows) < 1000:
        logits = head[0, :, :12].max(1)
        live = logits > -100.
        self._win_rows.append(int(live.sum()))
        if live.any():
          self._win_logit = max(float(logits[live].max()), -1e9 if self._win_logit is None else self._win_logit)
      if self.mode == "phone":
        self._latest = frame, head, self._rtt
      return True
