"""SN04 display-only sender. No listener, production registration, persistent state or SPO1 exchange.

The future paired-session owner must call open() only after consent, clock sync and
dictionary negotiation. Its bind callback securely provisions the receiver and
returns a fresh DatagramChannel. Tag samples at acquisition with the active generation.
No such provider is installed here. Use one serialized, low-priority owner.
"""
from collections import deque
import secrets
import socket
import struct
import time

HEADER = struct.Struct("<4s16sIIBBBB")
CAMERA = struct.Struct("<IQQ")
ROAD = struct.Struct("<4s16sIQQQI6f693h")
EGO = struct.Struct("<Q3f")
PART = 1200 - HEADER.size - 16
MS = 1_000_000
TTL = (200 * MS, 200 * MS, 175 * MS, 100 * MS)
INTERVAL = (50 * MS, 50 * MS, 40 * MS, 20 * MS)
UINT32 = (1 << 32) - 1
MAX_BYTES = 320 * 1024
MAX_PACKETS = 320


def _stamp(value):
  return type(value) is int and 0 < value < 1 << 63


def _planes(data):
  if type(data) is not bytes or not 24 <= len(data) <= 65536:
    return False
  offset = 12
  for n in struct.unpack_from("<3I", data):
    end = offset + n
    if n < 4 or end > len(data) or data[offset:offset+2] != b"\xff\xd8" or data[end-2:end] != b"\xff\xd9":
      return False
    offset = end
  return offset == len(data)


class DatagramChannel:
  """Exclusive connected socket supplied by the grant owner. No queue, DNS or retries."""
  def __init__(self, sock):
    if sock.type != socket.SOCK_DGRAM or sock.gettimeout() != 0:
      raise ValueError("expected a nonblocking datagram socket")
    self._peer = sock.getpeername()
    self._sock = sock

  def revoke(self):
    # The grant owner closes its socket.
    self._sock = None

  def valid(self):
    sock = self._sock
    return sock is not None and sock.gettimeout() == 0 and sock.getpeername() == self._peer

  def try_send(self, packet):
    if not self.valid() or not 0 < len(packet) <= 1200:
      return False
    try:
      return self._sock.send(packet, getattr(socket, "MSG_DONTWAIT", 0)) == len(packet)
    except BlockingIOError:
      return False


class _Sender:
  MAGIC = b"SN04"

  def __init__(self, clock=time.monotonic_ns):
    self._clock = clock
    self._busy = False
    self._channel = None
    self._traffic = deque()
    self._bytes = 0
    self.close()

  def close(self):
    if self._channel is not None:
      self._channel.revoke()
    self._channel = self._cipher = None
    self._generation = None

  def open(self, *, opt_in=False, bind=None, calibration=0, start_ns=0, expires_ns=0):
    """start_ns is s1 of the verified clock exchange. Renewal always rotates keys."""
    self.close()
    if self._busy or opt_in is not True or bind is None or type(calibration) is not int or not 0 < calibration <= UINT32:
      return False
    if not _stamp(start_ns) or not _stamp(expires_ns) or not 0 < expires_ns - start_ns <= 5000 * MS:
      return False
    self._busy = True
    try:
      from cryptography.hazmat.primitives.ciphers.aead import AESGCM

      self._last = self._clock()
      self._deadline = expires_ns
      if not _stamp(self._last) or not start_ns <= self._last < expires_ns:
        return False
      self._calibration = calibration
      self._generation = secrets.token_bytes(16)
      key = AESGCM.generate_key(bit_length=256)
      self._cipher = AESGCM(key)
      self._seq = [0] * 4
      self._stamp = [0] * 4
      self._next = [0] * 4
      channel = bind(self._generation, calibration, key, expires_ns)
      if type(channel) is not DatagramChannel:
        self.close()
        return False
      self._channel = channel
      if not self._check():
        return False
      self._start = self._last  # No buffered data captured before bind completed.
      return True
    except Exception:
      self.close()
      return False
    finally:
      self._busy = False

  def _check(self):
    if self._channel is not None and self._cipher is not None and self._channel.valid() is True:
      now = self._clock()
      if _stamp(now) and self._last <= now < self._deadline:
        self._last = now
        return True
    self.close()
    return False

  def _fits(self, count, size):
    while self._traffic and self._last - self._traffic[0][0] >= 1000 * MS:
      self._bytes -= self._traffic.popleft()[1]
    return len(self._traffic) + count <= MAX_PACKETS and self._bytes + size <= MAX_BYTES

  def _send(self, stream, stamp, publication, pack, generation, earliest):
    if self._busy or self._channel is None or not _stamp(stamp) or not _stamp(publication):
      return False
    self._busy = True
    try:
      if not self._check() or type(generation) is not bytes or generation != self._generation:
        return False
      if min(stamp, earliest) < self._start or not self._stamp[stream] < stamp <= publication <= self._last:
        return False
      if self._last < self._next[stream] or self._last - stamp > TTL[stream]:
        return False
      if self._seq[stream] >= UINT32:
        self.close()
        return False
      seq = self._seq[stream] + 1
      data = pack(seq)
      # Consume the sequence even on a partial write. Never retry a fragment.
      self._seq[stream] = seq
      self._stamp[stream] = stamp
      self._next[stream] = self._last + INTERVAL[stream]
      count = (len(data) + PART - 1) // PART
      if not self._fits(count, len(data) + count * (HEADER.size + 16)):
        return False
      for i in range(count):
        header = HEADER.pack(self.MAGIC, self._generation, self._calibration, seq, stream, i, count, 0)
        fragment = data[i * PART:(i + 1) * PART]
        packet = header + self._cipher.encrypt(header[20:], fragment, header)
        if not self._check() or self._last - stamp > TTL[stream]:
          return False
        # Charge attempts, including drops. Renewals do not reset the rolling budget.
        self._traffic.append((self._last, len(packet)))
        self._bytes += len(packet)
        if not self._channel.try_send(packet) or not self._check():
          return False
      return True
    except Exception:
      self.close()
      return False
    finally:
      self._busy = False

  def ego(self, publication_ns, speed, acceleration, yaw_rate, *, generation):
    if not all(type(v) in (int, float) and -3.4e38 <= v <= 3.4e38 for v in (speed, acceleration, yaw_rate)):
      return False
    return self._send(3, publication_ns, publication_ns, lambda _: EGO.pack(publication_ns, speed, acceleration, yaw_rate), generation, publication_ns)

  def road(self, eof_ns, publication_ns, pose_ns, calibration, confidence, xyz_cm2, *, generation):
    """RD03 pose_ns zero is unknown. XYZ samples are signed counts of 2 cm, never clipped."""
    if self._channel is None or type(calibration) is not int or calibration != self._calibration:
      return False
    if not _stamp(publication_ns) or type(pose_ns) is not int or not 0 <= pose_ns <= publication_ns:
      return False
    if not isinstance(confidence, (list, tuple)) or len(confidence) != 6:
      return False
    if not all(type(v) in (int, float) and 0 <= v <= (1 if i < 4 else 3.4e38) for i, v in enumerate(confidence)):
      return False
    if not isinstance(xyz_cm2, (list, tuple)) or len(xyz_cm2) != 693 or not all(type(v) is int and -32768 <= v <= 32767 for v in xyz_cm2):
      return False

    def pack(seq):
      return ROAD.pack(b"RD03", self._generation, seq, eof_ns, publication_ns, pose_ns, calibration, *confidence, *xyz_cm2)

    return self._send(2, eof_ns, publication_ns, pack, generation, pose_ns or eof_ns)


class SceneSender(_Sender):
  def camera(self, camera, frame, exposure_ns, eof_ns, calibration, planes, *, generation):
    """Raw packed JPEG planes. Reject unknown exposure. No compensated pose."""
    if type(camera) is not int or camera not in (0, 1) or type(frame) is not int or not 0 <= frame <= UINT32:
      return False
    if type(exposure_ns) is not int or not _stamp(eof_ns) or not 0 < exposure_ns <= eof_ns or not _planes(planes):
      return False
    if self._channel is None or type(calibration) is not int or calibration != self._calibration:
      return False
    return self._send(camera, eof_ns, eof_ns, lambda _: CAMERA.pack(frame, exposure_ns, eof_ns) + planes, generation, exposure_ns)


class SofSceneSender(_Sender):
  """SN05: the camera record carries the kernel SOF, never an exposure claim."""
  MAGIC = b"SN05"

  def camera_sof(self, camera, frame, sof_ns, eof_ns, calibration, planes, *, generation):
    if type(camera) is not int or camera not in (0, 1) or type(frame) is not int or not 0 <= frame <= UINT32:
      return False
    if type(sof_ns) is not int or not _stamp(eof_ns) or not 0 < sof_ns < eof_ns or not _planes(planes):
      return False
    if self._channel is None or type(calibration) is not int or calibration != self._calibration:
      return False
    return self._send(camera, eof_ns, eof_ns, lambda _: CAMERA.pack(frame, sof_ns, eof_ns) + planes, generation, sof_ns)
