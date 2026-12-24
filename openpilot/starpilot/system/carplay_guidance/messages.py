"""Control-session messages: encoding, bounded reassembly and tolerant parameter access."""
from __future__ import annotations

from collections.abc import Iterable
import struct

START = b'\x40\x40'
HEADER = 6
MAX_MESSAGE = 0xFFFF

START_IDENTIFICATION = 0x1D00
IDENTIFICATION_INFORMATION = 0x1D01
IDENTIFICATION_ACCEPTED = 0x1D02
IDENTIFICATION_REJECTED = 0x1D03
CERTIFICATE_REQUEST = 0xAA00
CERTIFICATE = 0xAA01
CHALLENGE = 0xAA02
CHALLENGE_RESPONSE = 0xAA03
AUTHENTICATION_FAILED = 0xAA04
AUTHENTICATION_SUCCEEDED = 0xAA05
CARPLAY_AVAILABILITY = 0x4300
CARPLAY_START_SESSION = 0x4301
WIRELESS_CARPLAY_UPDATE = 0x4E0D
TRANSPORT_IDENTIFIER = 0x4E0E
WIFI_REQUEST = 0x5702
WIFI_CONFIGURATION = 0x5703
START_GUIDANCE = 0x5200
ROUTE_UPDATE = 0x5201
MANEUVER_UPDATE = 0x5202
STOP_GUIDANCE = 0x5203
LANE_UPDATE = 0x5204


class MessageError(ValueError):
  pass


def u8(value: int) -> bytes:
  return struct.pack('>B', value)


def u16(value: int) -> bytes:
  return struct.pack('>H', value)


def u32(value: int) -> bytes:
  return struct.pack('>I', value)


def text(value: str) -> bytes:
  return value.replace('\0', '').encode() + b'\0'


def u16_array(values: Iterable[int]) -> bytes:
  return b''.join(u16(value) for value in values)


def parameters(items: Iterable[tuple[int, bytes]]) -> bytes:
  """Also the body of a group parameter."""
  return b''.join(struct.pack('>HH', len(data) + 4, number) + data for number, data in items)


def encode(message_id: int, items: Iterable[tuple[int, bytes]] = ()) -> bytes:
  body = parameters(items)
  if len(body) + HEADER > MAX_MESSAGE:
    raise MessageError('Message is too long')
  return START + struct.pack('>HH', len(body) + HEADER, message_id) + body


class Parameters:
  """A parameter list. A missing or badly sized value reads as None."""
  def __init__(self, data: bytes):
    self.items: list[tuple[int, bytes]] = []
    position = 0
    while position < len(data):
      if len(data) - position < 4:
        raise MessageError('Truncated parameter')
      length, number = struct.unpack_from('>HH', data, position)
      if length < 4 or position + length > len(data):
        raise MessageError('Invalid parameter length')
      self.items.append((number, data[position + 4:position + length]))
      position += length

  def __contains__(self, number: int) -> bool:
    return any(item == number for item, _ in self.items)

  def all(self, number: int) -> list[bytes]:
    return [data for item, data in self.items if item == number]

  def raw(self, number: int) -> bytes | None:
    return next((data for item, data in self.items if item == number), None)

  def uint(self, number: int) -> int | None:
    data = self.raw(number)
    return int.from_bytes(data, 'big') if data is not None and len(data) in (1, 2, 4, 8) else None

  def int16(self, number: int) -> int | None:
    data = self.raw(number)
    return struct.unpack('>h', data)[0] if data is not None and len(data) == 2 else None

  def text(self, number: int) -> str | None:
    data = self.raw(number)
    return None if data is None else data.split(b'\0', 1)[0].decode('utf-8', 'replace')

  def array(self, number: int, *, signed: bool = False) -> list[int] | None:
    data = self.raw(number)
    if data is None or len(data) % 2:
      return None
    return [value for value, in struct.iter_unpack('>h' if signed else '>H', data)]

  def groups(self, number: int) -> list[Parameters]:
    return [Parameters(data) for data in self.all(number)]


class Message:
  def __init__(self, number: int, body: bytes):
    self.id = number
    self.params = Parameters(body)


class MessageReader:
  """Joins payloads into messages. A bad message is dropped and counted; the length field bounds the buffer."""
  def __init__(self):
    self.buffer = bytearray()
    self.dropped = 0
    self.lost = False       # between a damaged message and the next good start

  def feed(self, data: bytes) -> list[Message]:
    self.buffer += data
    messages = []
    position = 0
    while True:
      start = self.buffer.find(START, position)
      if start < 0:
        # The last byte may be the first half of the next start mark.
        end = len(self.buffer) - (1 if self.buffer.endswith(START[:1]) else 0)
        self.lost = self.lost or end > position
        position = end
        break
      self.lost = self.lost or start > position
      position = start
      if len(self.buffer) - start < HEADER:
        break
      if self.lost and self.buffer[start + 2] == START[0]:
        position += 1       # noise that ended in the mark's own byte
        continue
      length, number = struct.unpack_from('>HH', self.buffer, start + 2)
      if length < HEADER:
        self.dropped += 1
        self.lost = True
        position += 2
        continue
      if len(self.buffer) - start < length:
        break
      try:
        messages.append(Message(number, bytes(self.buffer[start + HEADER:start + length])))
      except MessageError:
        self.dropped += 1
      self.lost = False
      position += length
    del self.buffer[:position]
    return messages
