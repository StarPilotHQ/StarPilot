import random
import struct

import pytest

from openpilot.starpilot.system.carplay_guidance import config, link as l
from openpilot.starpilot.system.carplay_guidance.link import ACK, EAK, MARKER, RST, SYN, Link, Packet, PacketReader, Terms

PEER = Terms(window=3, max_packet=30, retransmit_ms=1000, ack_ms=100, max_retries=2, max_acks=2, sessions=((9, 0, 2),))
SILENT = PEER._replace(retransmit_ms=0, ack_ms=0, max_retries=0, max_acks=0)


def packets(link):
  return PacketReader(65535).feed(b''.join(link.take_output()))


def raise_link(terms=PEER, *, first=250, peer=100, eager=False):
  link = Link(config.TUNNEL_LINK if eager else config.BLUETOOTH_LINK, eager=eager, first_sequence=first)
  link.start(0)
  link.receive(MARKER, 0)
  link.receive(Packet(SYN | ACK, peer, first, 0, terms.encode()).encode(), 0)
  assert link.state == 'up'
  link.take_output()
  return link


def data(sequence, payload=b'x', ack=250, session=9):
  return Packet(ACK, sequence, ack, session, payload).encode()


def test_packet_layout():
  raw = Packet(ACK, 7, 8, 9, b'\x01\x02').encode()
  assert raw == bytes.fromhex('ff5a000c40070809') + bytes([-(0xff + 0x5a + 0x0c + 0x40 + 7 + 8 + 9) & 0xff]) + b'\x01\x02\xfd'
  assert len(Packet(ACK, 1, 2).encode()) == 9
  assert MARKER == b'\xff\x55\x02\x00\xee\x10'


def test_synchronisation_payload():
  raw = Terms(5, 2048, 1500, 300, 10, 4, ((1, 0, 2),)).encode()
  assert raw == struct.pack('>BBHHHBB', 1, 5, 2048, 1500, 300, 10, 4) + b'\x01\x00\x02'
  assert Terms.decode(raw) == Terms(5, 2048, 1500, 300, 10, 4, ((1, 0, 2),))
  for bad in (b'', raw[:9], raw[:-1], raw[:2] + b'\0\x0a' + raw[4:]):
    assert Terms.decode(bad) is None


def test_reader_survives_any_split_noise_and_damage():
  good = [Packet(ACK, i, 0, 1, bytes([i, 0xFF, 0x5A])) for i in range(20)]
  damaged_header = bytearray(good[0].encode())
  damaged_header[5] ^= 1
  damaged_body = bytearray(good[1].encode())
  damaged_body[-2] ^= 1
  stream = b'\xff\x5a\xff' + b''.join(bytes(damaged_header) + p.encode() + MARKER + b'\x00\xff' + bytes(damaged_body) for p in good)
  for seed in range(20):
    chance, reader, found = random.Random(seed), PacketReader(1000), []
    position = 0
    while position < len(stream):
      size = chance.randint(1, 40)
      found += reader.feed(stream[position:position + size])
      position += size
    assert found == good and reader.markers == 20 and len(reader.buffer) < 20


def test_reader_recovers_from_a_truncated_packet():
  reader = PacketReader(1000)
  cut = Packet(ACK, 1, 0, 1, b'a' * 50).encode()[:30]
  assert reader.feed(cut) == []
  whole = Packet(ACK, 2, 0, 1, b'b' * 50)
  assert reader.feed(whole.encode() + whole.encode()) == [whole, whole]


def test_reader_never_buffers_more_than_one_packet():
  reader = PacketReader(100)
  for _ in range(50):
    reader.feed(random.Random(1).randbytes(500))
    assert len(reader.buffer) <= 100


def test_bluetooth_waits_for_the_marker_and_repeats():
  link = Link(config.BLUETOOTH_LINK, eager=False, first_sequence=5)
  link.start(0)
  assert link.take_output() == [MARKER]
  link.poll(.5)
  assert link.take_output() == []
  link.poll(link.next_deadline())
  assert link.take_output() == [MARKER]
  link.receive(MARKER[:3], 1.1)
  link.receive(MARKER[3:], 1.2)
  assert [(p.flags, p.sequence) for p in packets(link)] == [(SYN, 5)]
  link.poll(2.3)
  assert [(p.flags, p.sequence) for p in packets(link)] == [(SYN, 5)]
  link.poll(l.BRING_UP_S)
  assert link.state == 'closed' and 'synchronisation' in link.reason


def test_tunnel_starts_at_once_and_tolerates_a_late_marker():
  link = Link(config.TUNNEL_LINK, eager=True, first_sequence=5)
  link.start(0)
  marker, syn = link.take_output()
  assert marker == MARKER and Terms.decode(PacketReader(999).feed(syn)[0].payload).unacknowledged
  link.receive(Packet(SYN | ACK, 1, 5, 0, SILENT.encode()).encode() + MARKER + data(2, b'hello'), 0)
  assert link.state == 'up' and link.received == 2


def test_syn_answer_must_match_and_repeats_are_acknowledged():
  link = Link(config.BLUETOOTH_LINK, eager=False, first_sequence=5)
  link.start(0)
  link.receive(MARKER, 0)
  link.receive(Packet(SYN | ACK, 1, 4, 0, PEER.encode()).encode() + Packet(SYN | ACK, 1, 5, 0, b'bad').encode(), 0)
  assert link.state == 'syn'
  answer = Packet(SYN | ACK, 1, 5, 0, PEER.encode()).encode()
  link.take_output()
  for _ in range(2):
    link.receive(answer, 0)
    assert packets(link) == [Packet(ACK, 5, 1)]


def test_window_split_numbering_and_acknowledgement():
  link = raise_link()
  link.send(bytes(range(100)), 0)
  sent = packets(link)
  assert [p.sequence for p in sent] == [251, 252, 253] and all(len(p.payload) == 20 and p.session == 9 for p in sent)
  link.receive(Packet(ACK, 100, 252).encode(), .1)
  assert [p.sequence for p in packets(link)] == [254, 255]
  link.receive(Packet(ACK, 100, 77).encode(), .1)
  assert len(link.sent) == 3   # an acknowledgement of something never sent changes nothing
  link.receive(Packet(ACK, 100, 255).encode(), .1)
  assert not link.sent and link.next_deadline() is None


def test_retransmission_then_failure():
  link = raise_link()
  link.send(b'x', 0)
  link.take_output()
  for attempt in (1, 2):
    link.poll(link.next_deadline())
    assert [p.sequence for p in packets(link)] == [251], attempt
  link.poll(3)
  assert link.state == 'closed' and link.reason == 'no acknowledgement' and link.next_deadline() is None


def test_missing_list_is_resent():
  link = raise_link()
  link.send(b'a' * 60, 0)
  link.take_output()
  link.receive(Packet(ACK | EAK, 100, 251, 0, bytes([252, 40])).encode(), .1)
  assert [p.sequence for p in packets(link)] == [252]


def test_loss_duplication_and_reordering_on_receive():
  link = raise_link(first=250, peer=253)
  assert link.receive(data(254, b'1'), 0) == [b'1']
  assert link.receive(data(1, b'4') + data(0, b'3'), 0) == []
  assert [(p.flags, p.ack, p.payload) for p in packets(link)] == [(ACK | EAK, 254, bytes([255, 0])), (ACK | EAK, 254, bytes([255]))]
  assert link.receive(data(255, b'2'), 0) == [b'2', b'3', b'4']
  assert packets(link)[-1] == Packet(ACK, 250, 1)
  assert link.receive(data(255, b'2'), 0) == []
  assert packets(link) == [Packet(ACK, 250, 1)]


def test_acknowledgement_timer_and_count():
  link = raise_link()
  link.receive(data(101), 0)
  assert packets(link) == [] and link.next_deadline() == pytest.approx(.1)
  link.poll(.1)
  assert packets(link) == [Packet(ACK, 250, 101)]
  link.receive(data(102) + data(103), .2)
  assert packets(link) == [Packet(ACK, 250, 103)]


def test_unacknowledged_link_keeps_nothing():
  link = raise_link(SILENT._replace(max_packet=100), eager=True)
  link.send(b'z' * 500, 0)
  assert len(packets(link)) == 6 and not link.sent and link.next_deadline() is None
  assert link.receive(data(101, b'a') + data(101, b'a') + data(102, b'b'), 0) == [b'a', b'b']
  assert packets(link) == []


def test_other_sessions_are_counted_but_not_delivered():
  link = raise_link()
  assert link.receive(data(101, session=3) + data(102, b'y'), 0) == [b'y']


def test_reset_and_close():
  link = raise_link()
  link.receive(Packet(RST, 0, 0).encode(), 0)
  assert link.state == 'closed'
  link.send(b'x', 0)
  assert link.take_output() == []
  link = raise_link()
  link.close()
  assert packets(link)[0].flags == RST and link.state == 'closed'


def test_output_is_bounded_before_the_link_is_up():
  link = Link(config.TUNNEL_LINK, eager=True)
  link.start(0)
  for _ in range(100):
    link.send(bytes(5000), 0)
  assert link.state == 'closed' and not link.pending


def test_two_links_over_a_bad_wire():
  """Our link against itself through loss, damage, duplication and reordering."""
  class Peer(Link):
    def _synchronised(self, packet, now):
      if packet.flags == SYN:
        self.received = self.peer_start = packet.sequence
        self.terms, self.state = Terms.decode(packet.payload), 'up'
        self.output.append(Packet(SYN | ACK, self.sequence, packet.sequence, 0, self.terms.encode()).encode())

  for seed in range(10):
    chance = random.Random(seed)
    a, b = Link(config.BLUETOOTH_LINK._replace(max_packet=64, max_retries=60), eager=False), Peer(config.BLUETOOTH_LINK, eager=False)
    now, got, back = 0., [], []
    a.start(now)
    b.start(now)
    message = chance.randbytes(3000)
    a.send(message, now)
    b.send(message[::-1], now)
    for _ in range(6000):
      for source, target, sink in ((a, b, got), (b, a, back)):
        wire = [bytearray(p) for p in source.take_output() for _ in range(chance.choice((0, 1, 1, 1, 1, 2)) if len(p) != 6 else 1)]
        if chance.random() < .2:
          chance.shuffle(wire)
        for raw in wire:
          if chance.random() < .05:
            raw[chance.randrange(len(raw))] ^= 1 << chance.randrange(8)
          sink += target.receive(bytes(raw), now)
      now += .05
      a.poll(now)
      b.poll(now)
      if len(b''.join(got)) == len(b''.join(back)) == 3000:
        break
    assert b''.join(got) == message and b''.join(back) == message[::-1], (seed, a.reason, b.reason)
