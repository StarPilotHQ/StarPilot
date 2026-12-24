"""Packages on the iAP2 data stream, and the timing packets."""
from __future__ import annotations

import struct
import time

HEADER = struct.Struct('>I12s4sQ4x')
MAX_PACKAGE = 256 * 1024    # the largest link packet is far smaller
CARRY = b'comm'

NTP_EPOCH = 2_208_988_800   # seconds from 1900 to 1970
TIMING = struct.Struct('>BBHIQQQ')
TIMING_REQUEST, TIMING_REPLY = 0xD2, 0xD3


class PackageError(ValueError):
  pass


def data_salt(seed: int) -> str:
  return 'DataStream-Salt' + str(seed & 0xFFFFFFFFFFFFFFFF)


class PackageReader:
  def __init__(self):
    self.buffer = bytearray()

  def feed(self, data: bytes) -> bytes:
    """Returns the link bytes and skips other packages."""
    self.buffer += data
    position, carried = 0, []
    while len(self.buffer) - position >= HEADER.size:
      size, _, command, _ = HEADER.unpack_from(self.buffer, position)
      if not HEADER.size <= size <= MAX_PACKAGE:
        raise PackageError('Invalid package size')
      if len(self.buffer) - position < size:
        break
      if command == CARRY:
        carried.append(bytes(self.buffer[position + HEADER.size:position + size]))
      position += size
    del self.buffer[:position]
    return b''.join(carried)


class NtpClock:
  """Wall time at start plus monotonic time, so a clock correction does not disturb a session."""
  def __init__(self, wall_ns=time.time_ns, mono_ns=time.monotonic_ns):
    self.mono_ns = mono_ns
    self.offset = wall_ns() - mono_ns()

  def now(self) -> int:
    seconds, nanoseconds = divmod(self.mono_ns() + self.offset, 1_000_000_000)
    return ((seconds + NTP_EPOCH) & 0xFFFFFFFF) << 32 | (nanoseconds << 32) // 1_000_000_000


def timing_request(now: int) -> bytes:
  return TIMING.pack(0x80, TIMING_REQUEST, 7, 0, 0, 0, now)


def timing_answer(packet: bytes, received: int, now: int) -> bytes | None:
  if len(packet) != TIMING.size or packet[0] != 0x80 or packet[1] != TIMING_REQUEST:
    return None
  return TIMING.pack(0x80, TIMING_REPLY, 7, 0, TIMING.unpack(packet)[6], received, now)


def is_timing_reply(packet: bytes) -> bool:
  return len(packet) == TIMING.size and packet[0] == 0x80 and packet[1] == TIMING_REPLY
