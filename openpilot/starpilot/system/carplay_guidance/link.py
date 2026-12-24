"""The accessory side of the packet link under the control session. No I/O: bytes and times in, bytes out."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import secrets
import struct
from typing import NamedTuple

from openpilot.starpilot.system.carplay_guidance.config import CONTROL_SESSION, CONTROL_SESSION_VERSION, LinkProposal

MARKER = bytes.fromhex('ff550200ee10')
SYNC = b'\xff\x5a'
SYN, ACK, EAK, RST = 0x80, 0x40, 0x20, 0x10
HEADER = 9
OVERHEAD = HEADER + 1
LINK_VERSION = 1

HELLO_S = 1.0               # a phone that just woke up answers the next one
BRING_UP_S = 30.0
MAX_PENDING = 256 * 1024
MAX_WINDOW = 127            # half the sequence space, so old and new numbers cannot be confused


def checksum(data: bytes) -> int:
  return -sum(data) & 0xFF


class Packet(NamedTuple):
  flags: int
  sequence: int
  ack: int
  session: int = 0
  payload: bytes = b''

  def encode(self) -> bytes:
    length = HEADER + (len(self.payload) + 1 if self.payload else 0)
    header = SYNC + struct.pack('>HBBBB', length, self.flags, self.sequence, self.ack, self.session)
    data = header + bytes([checksum(header)])
    return data + self.payload + bytes([checksum(self.payload)]) if self.payload else data


class PacketReader:
  """Finds packets and markers in a byte stream and skips damage up to the next possible start."""
  def __init__(self, limit: int):
    self.limit = limit
    self.buffer = bytearray()
    self.markers = 0
    self.damaged = 0

  def feed(self, data: bytes) -> list[Packet]:
    self.buffer += data
    buffer, end, position, packets = self.buffer, len(self.buffer), 0, []
    while True:
      position = buffer.find(b'\xff', position)
      if position < 0:
        position = end
        break
      left = end - position
      if left < 2:
        break
      if buffer[position + 1] == SYNC[1]:
        if left < HEADER:
          break
        length, flags, sequence, ack, session = struct.unpack_from('>HBBBB', buffer, position + 2)
        if sum(buffer[position:position + HEADER]) & 0xFF or not HEADER <= length <= self.limit:
          self.damaged += 1
          position += 2
          continue
        if left < length:
          break
        if length > HEADER and sum(buffer[position + HEADER:position + length]) & 0xFF:
          # Part of this packet may be missing, so its length cannot be trusted to find the next one.
          self.damaged += 1
          position += 2
          continue
        packets.append(Packet(flags, sequence, ack, session, bytes(buffer[position + HEADER:position + length - 1])))
        position += length
      elif MARKER.startswith(head := bytes(buffer[position:position + len(MARKER)])):
        if len(head) < len(MARKER):
          break
        self.markers += 1
        position += len(MARKER)
      else:
        position += 1
    del buffer[:position]
    return packets


class Terms(NamedTuple):
  """The synchronisation payload."""
  window: int
  max_packet: int
  retransmit_ms: int
  ack_ms: int
  max_retries: int
  max_acks: int
  sessions: tuple[tuple[int, int, int], ...] = ()

  def encode(self) -> bytes:
    return struct.pack('>BBHHHBB', LINK_VERSION, *self[:6]) + b''.join(bytes(entry) for entry in self.sessions)

  @classmethod
  def decode(cls, data: bytes) -> Terms | None:
    if len(data) < 10 or (len(data) - 10) % 3:
      return None
    values = struct.unpack_from('>BBHHHBB', data)
    if values[2] <= OVERHEAD:
      return None
    return cls(*values[1:], sessions=tuple((data[i], data[i + 1], data[i + 2]) for i in range(10, len(data), 3)))

  @property
  def unacknowledged(self) -> bool:
    return not (self.retransmit_ms or self.ack_ms or self.max_retries or self.max_acks)


@dataclass
class _Sent:
  sequence: int
  payload: bytes
  at: float
  resends: int = 0


class Link:
  """``eager`` starts synchronising without waiting for the phone's marker."""
  def __init__(self, proposal: LinkProposal, *, eager: bool, first_sequence: int | None = None):
    self.proposal = Terms(*proposal, sessions=((CONTROL_SESSION, 0, CONTROL_SESSION_VERSION),))
    self.eager = eager
    self.terms = self.proposal
    self.session = CONTROL_SESSION
    self.reader = PacketReader(proposal.max_packet)
    self.state = 'new'      # new, marker, syn, up, closed
    self.reason = ''
    self.sequence = secrets.randbelow(256) if first_sequence is None else first_sequence
    self.received = 0       # the last in-order number from the phone
    self.peer_start = 0
    self.output: list[bytes] = []
    self.pending: deque[bytes] = deque()
    self.pending_size = 0
    self.sent: deque[_Sent] = deque()
    self.early: dict[int, Packet] = {}
    self.gaps = 0
    self.unacked = 0
    self.ack_at: float | None = None
    self.hello_at = 0.0
    self.expires_at = 0.0

  def start(self, now: float) -> None:
    self.state = 'syn' if self.eager else 'marker'
    self.expires_at = now + BRING_UP_S
    self._hello(now)

  def take_output(self) -> list[bytes]:
    output, self.output = self.output, []
    return output

  def send(self, payload: bytes, now: float) -> None:
    if self.state == 'closed':
      return
    self.pending.append(payload)
    self.pending_size += len(payload)
    if self.pending_size > MAX_PENDING:
      self._close('output backlog')
      return
    self._flush(now)

  def receive(self, data: bytes, now: float) -> list[bytes]:
    """Returns control-session payloads in order."""
    delivered: list[bytes] = []
    if self.state in ('new', 'closed'):
      return delivered
    for packet in self.reader.feed(data):
      self._packet(packet, now, delivered)
      if self.state == 'closed':
        break
    if self.state == 'marker' and self.reader.markers:
      self.state = 'syn'
      self._hello(now)
    return delivered

  def poll(self, now: float) -> None:
    if self.state in ('marker', 'syn'):
      if now >= self.expires_at:
        self._close('no answer to ' + ('marker' if self.state == 'marker' else 'synchronisation'))
      elif now >= self.hello_at:
        self._hello(now)
    elif self.state == 'up':
      if self.ack_at is not None and now >= self.ack_at:
        self._acknowledge()
      for entry in list(self.sent):
        if now >= entry.at + self.terms.retransmit_ms / 1000 and not self._resend(entry, now):
          return

  def next_deadline(self) -> float | None:
    if self.state in ('marker', 'syn'):
      return min(self.hello_at, self.expires_at)
    if self.state != 'up':
      return None
    deadlines = [entry.at + self.terms.retransmit_ms / 1000 for entry in self.sent]
    if self.ack_at is not None:
      deadlines.append(self.ack_at)
    return min(deadlines, default=None)

  def close(self) -> None:
    if self.state == 'up':
      self.output.append(Packet(RST, self.sequence, self.received).encode())
    if self.state != 'closed':
      self._close('closed')

  def _close(self, reason: str) -> None:
    self.state, self.reason = 'closed', reason
    self.pending.clear()
    self.sent.clear()
    self.early.clear()

  def _hello(self, now: float) -> None:
    if not self.reader.markers:
      self.output.append(MARKER)
    if self.state == 'syn':
      self.output.append(Packet(SYN, self.sequence, 0, 0, self.proposal.encode()).encode())
    self.hello_at = now + HELLO_S

  def _packet(self, packet: Packet, now: float, delivered: list[bytes]) -> None:
    if packet.flags & RST:
      if self.state == 'up':
        self._close('reset by the phone')
      return
    if packet.flags & SYN:
      self._synchronised(packet, now)
      return
    if self.state != 'up':
      return
    if packet.flags & ACK:
      self._acknowledged(packet.ack)
    if packet.flags & EAK:
      missing = set(packet.payload)
      for entry in list(self.sent):
        if entry.sequence in missing and not self._resend(entry, now):
          return
    elif packet.payload:
      self._data(packet, now, delivered)
    self._flush(now)

  def _synchronised(self, packet: Packet, now: float) -> None:
    if not packet.flags & ACK:
      return
    if self.state == 'up':
      if packet.sequence == self.peer_start:
        self._acknowledge()
      return
    terms = Terms.decode(packet.payload)
    if self.state != 'syn' or terms is None or packet.ack != self.sequence:
      return
    ours = self.proposal if not self.proposal.unacknowledged else terms
    self.terms = terms if terms.unacknowledged else terms._replace(retransmit_ms=terms.retransmit_ms or ours.retransmit_ms or 1000,
                                                                   max_acks=max(1, terms.max_acks), max_retries=max(1, terms.max_retries))
    self.terms = self.terms._replace(window=min(MAX_WINDOW, max(1, terms.window)))
    self.session = next((number for number, kind, _ in terms.sessions if kind == 0 and number), CONTROL_SESSION)
    self.peer_start = self.received = packet.sequence
    self.state = 'up'
    self._acknowledge()
    self._flush(now)

  def _acknowledged(self, number: int) -> None:
    if self.sent:
      count = ((number - self.sent[0].sequence) & 0xFF) + 1
      if count <= len(self.sent):
        for _ in range(count):
          self.sent.popleft()

  def _data(self, packet: Packet, now: float, delivered: list[bytes]) -> None:
    ahead = (packet.sequence - self.received) & 0xFF
    if self.terms.unacknowledged:
      if 1 <= ahead <= MAX_WINDOW:
        self.gaps += ahead > 1
        self._deliver(packet, delivered)
      return
    if not 1 <= ahead <= max(self.proposal.window, self.terms.window):
      self._acknowledge()
      return
    if ahead > 1:
      self.early.setdefault(packet.sequence, packet)
      newest = max((number - self.received) & 0xFF for number in self.early)
      missing = bytes(number for number in ((self.received + step) & 0xFF for step in range(1, newest)) if number not in self.early)
      self.output.append(Packet(ACK | EAK, self.sequence, self.received, 0, missing).encode())
      return
    self._deliver(packet, delivered)
    while (following := self.early.pop((self.received + 1) & 0xFF, None)) is not None:
      self._deliver(following, delivered)
    if self.unacked >= self.terms.max_acks:
      self._acknowledge()
    elif self.ack_at is None:
      self.ack_at = now + self.terms.ack_ms / 1000

  def _deliver(self, packet: Packet, delivered: list[bytes]) -> None:
    self.received = packet.sequence
    self.unacked += 1
    if packet.session in (self.session, CONTROL_SESSION):
      delivered.append(packet.payload)

  def _acknowledge(self) -> None:
    self.unacked, self.ack_at = 0, None
    self.output.append(Packet(ACK, self.sequence, self.received).encode())

  def _transmit(self, sequence: int, payload: bytes) -> None:
    self.unacked, self.ack_at = 0, None
    self.output.append(Packet(ACK, sequence, self.received, self.session, payload).encode())

  def _resend(self, entry: _Sent, now: float) -> bool:
    if entry.resends >= self.terms.max_retries:
      self._close('no acknowledgement')
      return False
    entry.resends += 1
    entry.at = now
    self._transmit(entry.sequence, entry.payload)
    return True

  def _flush(self, now: float) -> None:
    size = self.terms.max_packet - OVERHEAD
    while self.state == 'up' and self.pending and (self.terms.unacknowledged or len(self.sent) < self.terms.window):
      payload = self.pending.popleft()
      if len(payload) > size:
        self.pending.appendleft(payload[size:])
        payload = payload[:size]
      self.pending_size -= len(payload)
      self.sequence = (self.sequence + 1) & 0xFF
      self._transmit(self.sequence, payload)
      if not self.terms.unacknowledged:
        self.sent.append(_Sent(self.sequence, payload, now))
