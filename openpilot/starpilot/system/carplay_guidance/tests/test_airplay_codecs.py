import plistlib
import struct

import pytest

from openpilot.starpilot.system.carplay_guidance import config, rtsp, tunnel
from openpilot.starpilot.system.carplay_guidance.info import info, touch_descriptor


def test_rtsp_split_joined_and_echo():
  raw = b'POST /command RTSP/1.0\r\ncseq: 4\r\nContent-Length: 3\r\n\r\nabcGET /info?x=1 RTSP/1.0\r\nCSeq: 5\r\n\r\nrest'
  for step in (1, 5, 1000):
    reader, found = rtsp.RtspReader(), []
    for start in range(0, len(raw), step):
      reader.push(raw[start:start + step])
      while (message := reader.pop()) is not None:
        found.append(message)
    assert [(msg.method, msg.path, msg.body) for msg in found] == [('POST', '/command', b'abc'), ('GET', '/info', b'')]
    assert reader.take_rest() == b'rest'
    assert found[0].reply(200, b'ok', 'text/x') == b'RTSP/1.0 200 OK\r\nCSeq: 4\r\nContent-Type: text/x\r\nContent-Length: 2\r\n\r\nok'
  reader = rtsp.RtspReader()
  reader.push(b'RTSP/1.0 200\r\nContent-Length: 0\r\n\r\n')
  assert reader.pop().is_response


@pytest.mark.parametrize('raw', [b'garbage\r\n\r\n', b'GET / RTSP/1.0\r\nnocolon\r\n\r\n', b'GET / RTSP/1.0\r\nContent-Length: -1\r\n\r\n',
                                 b'GET / RTSP/1.0\r\nContent-Length: 99999999\r\n\r\n', 'GET / RTSP/1.0\r\nContent-Length: ²\r\n\r\n'.encode('latin-1'),
                                 b'A' * rtsp.MAX_HEAD])
def test_rtsp_refuses(raw):
  reader = rtsp.RtspReader()
  reader.push(raw)
  with pytest.raises(rtsp.RtspError):
    reader.pop()


@pytest.mark.parametrize('body', [b'bplist00', b'x', plistlib.dumps({'a': 1}), plistlib.dumps([1], fmt=plistlib.FMT_BINARY), b'bplist00' + b'\xff' * 40])
def test_property_lists_are_checked(body):
  with pytest.raises(rtsp.RtspError):
    rtsp.RtspMessage(('POST', '/', 'RTSP/1.0'), {}, body).plist()


def test_info():
  value = plistlib.loads(plistlib.dumps(info('02:00:00:00:00:01', 'DISPLAY', 'ab' * 16, 'AA:BB:CC:DD:EE:FF'), fmt=plistlib.FMT_BINARY))
  assert value['features'] == sum(1 << bit for bit in config.FEATURE_BITS) and value['statusFlags'] == 4
  display, touch = value['displays'][0], value['hidDevices'][0]
  assert display['type'] == 110 and touch['displayUUID'] == display['uuid'] and value['bluetoothIDs'] == ['AA:BB:CC:DD:EE:FF']
  assert display['viewAreas'][0]['safeArea']['drawUIOutsideSafeArea'] is False and not display['features'] & 2
  assert not any('audio' in key.lower() for key in value)


def test_touch_descriptor_is_well_formed():
  raw, position, depth, bits, sizes = touch_descriptor(800, 480), 0, 0, 0, {}
  while position < len(raw):
    prefix = raw[position]
    size = (0, 1, 2, 4)[prefix & 3]
    value = int.from_bytes(raw[position + 1:position + 1 + size], 'little')
    tag = prefix & 0xFC
    depth += (tag == 0xA0) - (tag == 0xC0)
    sizes[tag] = value
    if tag == 0x80:
      bits += sizes[0x74] * sizes[0x94]
    position += 1 + size
  assert depth == 0 and position == len(raw) and bits == 40


def package(data, command=b'comm'):
  return struct.pack('>I', 32 + len(data)) + bytes(12) + command + bytes(12) + data


def test_packages():
  raw = package(b'one') + package(b'skip', b'sync') + package(b'') + package(b'two')
  for step in (1, 13, 1000):
    reader = tunnel.PackageReader()
    assert b''.join(reader.feed(raw[i:i + step]) for i in range(0, len(raw), step)) == b'onetwo' and not reader.buffer
  for size in (0, 31, 2 ** 32 - 1):
    with pytest.raises(tunnel.PackageError):
      tunnel.PackageReader().feed(struct.pack('>I', size) + bytes(28))


def test_seed_is_unsigned():
  assert tunnel.data_salt(5) == 'DataStream-Salt5' and tunnel.data_salt(-1) == 'DataStream-Salt18446744073709551615'


def test_timing():
  mono = [500_000_000]
  clock = tunnel.NtpClock(lambda: 1_000_000_000, lambda: mono[0])
  assert clock.now() == (1 + 2_208_988_800) << 32
  mono[0] += 500_000_000
  assert clock.now() & 0xFFFFFFFF == 1 << 31
  request = tunnel.timing_request(77)
  assert len(request) == 32 and request[:8] == bytes.fromhex('80d2000700000000') and request[24:] == struct.pack('>Q', 77)
  answer = tunnel.timing_answer(request, 88, 99)
  assert answer[1] == 0xD3 and struct.unpack('>QQQ', answer[8:]) == (77, 88, 99)
  assert tunnel.is_timing_reply(answer) and tunnel.timing_answer(answer, 1, 2) is None and tunnel.timing_answer(b'', 1, 2) is None
