import random

import pytest

from openpilot.starpilot.system.carplay_guidance import config, messages as m
from openpilot.starpilot.system.carplay_guidance.accessory import MAX_REPLIES, READY_S, Accessory, AccessoryChannel, Identity, WifiOffer
from openpilot.starpilot.system.carplay_guidance.link import MARKER, Link
from openpilot.starpilot.system.carplay_guidance.tests.fake_iphone import message, param, split_params


class Recorder:
  def __init__(self):
    self.stages, self.seen, self.refusals = [], [], []

  def stage(self, name):
    self.stages.append(name)

  def message(self, link, number):
    self.seen.append(number)

  def refused(self, link, parameters, messages):
    self.refusals.append((parameters, messages))


class Signer:
  certificate = b'certificate bytes'

  def sign(self, digest):
    return digest * 2


OFFER = WifiOffer('Net', 'secret pass', 36, '10.0.0.1', 7000, bytes(range(6)))


def make(wifi=lambda: OFFER):
  guidance = []
  accessory = Accessory('tunnel', Identity('S1', '02:00:00:00:00:01', bytes(32), bytes(6), 'Net'), Signer(), wifi, guidance.append, Recorder())
  return accessory, guidance


def say(accessory, number, *params):
  replies = []
  for msg in m.MessageReader().feed(message(number, *params)):
    for reply in accessory.handle(msg):
      assert reply[:2] == b'@@' and int.from_bytes(reply[2:4], 'big') == len(reply)
      replies.append((int.from_bytes(reply[4:6], 'big'), split_params(reply[6:])))
  return replies


def numbers(data):
  return [int.from_bytes(data[i:i + 2], 'big') for i in range(0, len(data), 2)]


def test_message_codec():
  raw = m.encode(0x5200, [(0, m.u16(3)), (1, b'')])
  assert raw == bytes.fromhex('4040 0010 5200 0006 0000 0003 0004 0001'.replace(' ', ''))
  params = m.Parameters(m.parameters([(1, m.text('Å')), (2, m.u32(7)), (3, m.u16_array([1, 65535])), (4, b'abc'), (5, m.parameters([(9, b'\xff\xff')]))]))
  assert params.text(1) == 'Å' and params.uint(2) == 7 and params.array(3) == [1, 65535] and params.array(3, signed=True) == [1, -1]
  assert params.uint(4) is None and params.array(4) is None and params.uint(99) is None and params.text(99) is None
  assert params.groups(5)[0].int16(9) == -1 and params.uint(1) is None
  for bad in (b'\0', b'\0\3\0\0', b'\0\x08\0\0ab'):
    with pytest.raises(m.MessageError):
      m.Parameters(bad)
  with pytest.raises(m.MessageError):
    m.encode(1, [(0, bytes(65530))])


def test_messages_split_joined_and_damaged():
  good = [message(0x5201, param(1, bytes([i]))) for i in range(5)]
  stream = b'junk@' + good[0] + good[1] + b'@@\0\2xx' + good[2] + b'@@\0\x09\x52\x01\0\0\0' + good[3] + b'noise' + good[4]
  for seed in range(10):
    chance, reader, found, position = random.Random(seed), m.MessageReader(), [], 0
    while position < len(stream):
      size = chance.randint(1, 9)
      found += reader.feed(stream[position:position + size])
      position += size
    assert [msg.params.uint(1) for msg in found] == [0, 1, 2, 3, 4] and reader.dropped == 2 and len(reader.buffer) <= 1


def test_identification_contents():
  accessory, _ = make()
  (number, items), = say(accessory, m.START_IDENTIFICATION)
  values = dict(items)
  assert number == m.IDENTIFICATION_INFORMATION and set(values) == {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 12, 13, 17, 24, 30}
  assert values[0] == b'StarPilot\0' and values[3] == b'S1\0' and values[8] == b'\0'
  assert numbers(values[6]) == [0xAA01, 0xAA03, 0x4301, 0x5703, 0x5200, 0x5203]
  assert set(numbers(values[7])) == {0xAA00, 0xAA02, 0xAA04, 0xAA05, 0x4300, 0x4E0D, 0x4E0E, 0x5702, 0x5201, 0x5202, 0x5204}
  components = {dict(split_params(values[key]))[0] for key in (17, 24, 30)}
  assert len(components) == 3
  assert [key for key, _ in split_params(values[24])] == [0, 1, 2, 3, 4, 5]
  assert [key for key, _ in split_params(values[30])] == list(range(9))


def test_guidance_starts_only_after_both_steps_in_either_order():
  for order in ((m.IDENTIFICATION_ACCEPTED, m.AUTHENTICATION_SUCCEEDED), (m.AUTHENTICATION_SUCCEEDED, m.IDENTIFICATION_ACCEPTED)):
    accessory, guidance = make()
    assert say(accessory, m.ROUTE_UPDATE) == [] and not guidance
    assert say(accessory, order[0]) == []
    (number, items), = say(accessory, order[1])
    assert number == m.START_GUIDANCE and items == [(0, m.u16(config.GUIDANCE_COMPONENT)), (1, b''), (2, b''), (3, b'')]
    say(accessory, m.ROUTE_UPDATE)
    assert len(guidance) == 1
    assert accessory.farewell()[0][4:6] == b'\x52\x03' and accessory.farewell() == []


def test_authentication():
  accessory, _ = make()
  assert say(accessory, m.CERTIFICATE_REQUEST) == [(m.CERTIFICATE, [(0, b'certificate bytes')])]
  assert say(accessory, m.CHALLENGE, param(0, b'c' * 32)) == [(m.CHALLENGE_RESPONSE, [(0, b'c' * 64)])]
  assert say(accessory, m.CHALLENGE, param(0, b'c' * 20)) == [] and '20-byte' in accessory.failure
  accessory, _ = make()
  say(accessory, m.AUTHENTICATION_FAILED)
  assert accessory.failure == 'authentication refused' and say(accessory, m.START_IDENTIFICATION) == []


def test_wifi_and_session_offers_are_bounded():
  accessory, _ = make()
  (number, items), = say(accessory, m.WIFI_REQUEST)
  assert number == m.WIFI_CONFIGURATION and items == [(0, bytes(range(6))), (1, b'Net\0'), (2, b'secret pass\0'), (3, b'\2'), (4, b'\x24')]
  (number, items), = say(accessory, m.CARPLAY_AVAILABILITY)
  values = dict(items)
  assert number == m.CARPLAY_START_SESSION and values[2] == m.u32(7000) and values[3] == b'02:00:00:00:00:01\0'
  assert dict(split_params(values[1])) == {0: b'Net\0', 1: b'secret pass\0', 2: b'\x24', 3: b'10.0.0.1\0', 4: b'\2'}
  assert values[4] == b'00' * 32 + b'\0' and values[5] == b'950.7.1\0'
  assert sum(len(say(accessory, m.TRANSPORT_IDENTIFIER)) for _ in range(20)) == MAX_REPLIES - 1
  assert sum(len(say(accessory, m.CARPLAY_AVAILABILITY)) for _ in range(20)) == MAX_REPLIES - 1
  accessory, _ = make(wifi=lambda: None)
  assert say(accessory, m.WIFI_REQUEST) == say(accessory, m.CARPLAY_AVAILABILITY) == []


def test_refused_messages_are_removed_once():
  accessory, _ = make()
  say(accessory, m.START_IDENTIFICATION)
  (number, items), = say(accessory, m.IDENTIFICATION_REJECTED, param(6, m.u16(0x5203)), param(7, m.u16_array([0x4E0D, 0x4E0E])))
  values = dict(items)
  assert number == m.IDENTIFICATION_INFORMATION and 0x5203 not in numbers(values[6]) and 0x4E0D not in numbers(values[7])
  assert not accessory.failure and accessory.recorder.refusals == [(['6', '7'], [0x5203, 0x4E0D, 0x4E0E])]
  assert say(accessory, m.IDENTIFICATION_REJECTED, param(7, m.u16(0x5201))) == [] and accessory.failure


@pytest.mark.parametrize('params', [(), (param(6),), (param(6, b'\1'),), (param(6, m.u16(0xAA01)),),
                                    (param(24, param(3)),), (param(6, m.u16(0x5203)), param(9))])
def test_other_refusals_stop_and_are_recorded(params):
  accessory, _ = make()
  say(accessory, m.START_IDENTIFICATION)
  assert say(accessory, m.IDENTIFICATION_REJECTED, *params) == [] and accessory.failure == 'identification refused'
  assert len(accessory.recorder.refusals) == 1


def test_refusal_names_items_inside_groups():
  accessory, _ = make()
  say(accessory, m.IDENTIFICATION_REJECTED, param(24, param(3) + param(5)), param(9))
  assert accessory.recorder.refusals[0][0] == ['24.3', '24.5', '9']


def test_channel_gives_up_on_a_phone_that_never_authenticates():
  accessory, _ = make()
  link = Link(config.TUNNEL_LINK, eager=True, first_sequence=0)
  channel = AccessoryChannel(link, accessory)
  channel.start(0)
  from openpilot.starpilot.system.carplay_guidance.link import ACK, SYN, Packet
  channel.receive(MARKER + Packet(SYN | ACK, 1, 0, 0, link.proposal.encode()).encode(), 1)
  assert channel.next_deadline() == 1 + READY_S
  channel.poll(1 + READY_S)
  assert channel.closed and channel.failure == 'not identified in time'
