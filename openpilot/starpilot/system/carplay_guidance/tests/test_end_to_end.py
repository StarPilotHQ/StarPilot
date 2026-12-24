import asyncio
import json
import plistlib
import socket
import struct
import threading
import time
from types import SimpleNamespace

import pytest

from openpilot.starpilot.navigation.phone import PhoneNavigationPublisher, read_phone_navigation
from openpilot.starpilot.system.carplay_guidance import airplay, credentials, daemon
from openpilot.starpilot.system.carplay_guidance.bluetooth import BluetoothError, Phone
from openpilot.starpilot.system.carplay_guidance.settings import Layout
from openpilot.starpilot.system.carplay_guidance.tests.fake_iphone import FakeIPhone, make_credentials, message, packet, param

HOST = '127.0.0.1'
SECRET = 'very private pass'


def until(check, seconds=5.):
  deadline = time.monotonic() + seconds
  while time.monotonic() < deadline:
    if check():
      return True
    time.sleep(.01)
  return False


class Comma:
  """The real service on its own thread, with a socketpair for Bluetooth and localhost for the hotspot."""
  def __init__(self, tmp_path, *, install=True):
    self.layout = Layout(tmp_path / 'store', tmp_path / 'status.json')
    self.key, self.certificate = make_credentials()
    if install:
      (tmp_path / 'k').write_bytes(self.key)
      (tmp_path / 'c').write_bytes(self.certificate)
      credentials.install(self.layout.credentials, tmp_path / 'k', tmp_path / 'c')
    self.path = tmp_path / 'navigation.json'
    self.logs = []
    self.phones = []        # sockets waiting to be handed over as Bluetooth connections
    self.calls = 0
    self.hotspot = daemon.Hotspot('Net', SECRET, 36, HOST, bytes(range(6)))
    self.ready = threading.Event()
    self.service = None
    self.thread = None

  def connect(self):
    self.calls += 1
    if not self.phones:
      raise BluetoothError('phoneAway', 'The paired iPhone did not answer')
    return Phone('AA:AA:AA:AA:AA:AA', 'BB:BB:BB:BB:BB:BB', True), self.phones.pop(0)

  def pair(self):
    ours, theirs = socket.socketpair()
    self.phones.append(ours)
    return theirs

  def start(self):
    async def run():
      self.loop = asyncio.get_running_loop()
      self.service = daemon.Service(self.layout, hotspot=self.read_hotspot, connect=self.connect, publisher=PhoneNavigationPublisher(self.path),
                                    log=self.logs.append, port=0, backoff_s=.05)
      self.ready.set()
      await self.service.run()

    self.thread = threading.Thread(target=lambda: asyncio.run(run()), daemon=True)
    self.thread.start()
    assert self.ready.wait(5)
    return self

  def read_hotspot(self):
    if isinstance(self.hotspot, Exception):
      raise self.hotspot
    return self.hotspot

  @property
  def port(self):
    assert until(lambda: self.service.server is not None and self.service.server.port)
    return self.service.server.port

  @property
  def live(self):
    return read_phone_navigation(time.monotonic_ns(), self.path)

  def shows(self, text, seconds=5.):
    return until(lambda: (self.live or {}).get('instruction') == text, seconds)

  def ended(self, seconds=5.):
    return until(lambda: self.path.exists() and self.live is None and json.loads(self.path.read_text())['active'] is False, seconds)

  @property
  def stages(self):
    return [name for _, name in self.service.diagnostics.stages]

  def stop(self):
    if self.thread is not None and self.thread.is_alive():
      started = time.monotonic()
      self.loop.call_soon_threadsafe(self.service.stop)
      self.thread.join(4)
      assert not self.thread.is_alive(), 'shutdown must beat the manager'
      return time.monotonic() - started
    return 0.


@pytest.fixture
def comma(tmp_path):
  before = set(threading.enumerate())
  value = Comma(tmp_path)
  yield value
  value.stop()
  assert until(lambda: not {t for t in threading.enumerate() if t.name.startswith('carplay')} - before)


@pytest.fixture
def phones(comma):
  made = []

  def make(**options):
    phone = FakeIPhone(comma.certificate, **options)
    made.append(phone)
    return phone

  yield make
  comma.stop()
  for phone in made:
    phone.close()
    phone.check()


def drive_to_guidance(comma, phone, *, bluetooth=True):
  if bluetooth:
    phone.bluetooth(comma.pair())
  comma.start()
  port = comma.port
  if bluetooth:
    offer = phone.offer.get(timeout=5)
    assert struct.unpack('>I', offer[2])[0] == port
  phone.arrive_on_wifi(HOST, port)


def test_whole_trip(comma, phones):
  phone = phones()
  drive_to_guidance(comma, phone)
  assert phone.wifi[1] == b'Net\0' and phone.wifi[2] == SECRET.encode() + b'\0'
  assert phone.radio.identification[0][17] == phone.tunnel.identification[0][17]
  phone.auth_setup()
  status, info = phone.plist('GET', '/info', None)
  assert status == 200 and info['deviceID'] == phone.comma_name.decode() and info['bluetoothIDs'] == ['BB:BB:BB:BB:BB:BB']
  for method in ('RECORD', 'FLUSH', 'OPTIONS', 'SET_PARAMETER', 'GET_PARAMETER', 'UNHEARD-OF'):
    assert phone.request(method, 'rtsp://comma/1', split=True) == (200, b'')
  assert phone.request('POST', '/feedback', bytes(100)) == (200, b'')

  screen = phone.open_socket(phone.screen_port)
  screen.settimeout(5)
  screen.sendall(bytes(4_000_000))
  phone.timing_probe = b'\x80\xd2\0\x07' + bytes(20) + b'12345678'
  phone.clock.sendto(phone.timing_probe, (HOST, phone.timing_port))
  assert phone.timing_answers.get(timeout=5)[8:16] == b'12345678'

  phone.maneuver(1, 1, 'Main Street', lanes=3)
  phone.tunnel.write(message(0x5204, param(0, struct.pack('>H', phone.component)), param(1, b'\0\3'),
                             param(2, param(0, b'\0\0') + param(1, b'\2') + param(2, struct.pack('>hh', -90, 0)) + param(3, struct.pack('>h', -90)))))
  phone.route(current=1, distance=420, extra=[param(4, b'Secret Place\0'), param(16, b'\0\3'), param(18, b'\1')])
  assert comma.shows('Main Street'), (comma.stages, phone.errors.queue)
  live = comma.live
  assert live['source'] == 'carPlay' and live['maneuverModifier'] == 'left' and live['distanceMeters'] == 420
  assert live['lanes'] == [{'active': True, 'directions': ['left', 'straight'], 'activeDirection': 'left'}]

  phone.plist('POST', '/command', {'type': 'disableBluetooth', 'params': {}})
  phone.bluetooth_socket.settimeout(5)
  assert until(lambda: 'bluetooth ended' in comma.stages)
  time.sleep(.3)
  phone.maneuver(2, 23, 'I-15 South', exit_info='12A')
  phone.route(current=2, distance=900)
  assert comma.shows('Exit 12A: I-15 South')
  assert comma.calls == 1

  phone.route(state=0)
  assert comma.ended()
  phone.maneuver(5, 14, 'Fork Road')
  phone.route(current=5, distance=10)
  assert comma.shows('Fork Road')
  assert phone.plist('TEARDOWN', 'rtsp://comma/1', {'streams': [{'type': 130}]})[0] == 200
  assert comma.ended()
  assert phone.plist('TEARDOWN', 'rtsp://comma/1', None)[0] == 200
  assert until(lambda: comma.service.server.session is None)

  assert comma.stop() < 2
  record = json.loads(comma.layout.record.read_text())
  assert record['sourceApp'] == 'Maps' and record['sourceSupportsGuidance'] is True and {1, 14, 23} <= set(record['maneuverTypes'])
  assert '5201' in record['messages']['tunnel'] and '4300' in record['messages']['bluetooth']
  written = json.dumps(record) + comma.layout.status.read_text() + '\n'.join(comma.logs)
  for private in (SECRET, 'Secret Place', 'Main Street', 'AA:AA', 'BB:BB', comma.service.store.serial, comma.service.store.device_id):
    assert private not in written


def test_known_phone_returns_without_pair_setup(comma, phones):
  first = phones()
  drive_to_guidance(comma, first)
  first.close()
  assert until(lambda: comma.service.server.session is None)
  comma.stop()
  again = phones()
  again.identifier, again.key, again.comma_key = first.identifier, first.key, first.comma_key
  comma.ready.clear()
  comma.start()
  again.connect(HOST, comma.port)
  assert again.pair_verify()


def test_wrong_code_and_wrong_key(comma, phones):
  comma.start()
  phone = phones(code=b'0000')
  phone.connect(HOST, comma.port)
  assert phone.pair_setup() == b'\x02'
  assert not phone.pair_verify()
  assert phone.plist('SETUP', 'rtsp://comma/1', {'timingPort': 1})[0] == 403
  liar = phones()
  liar.connect(HOST, comma.port)
  assert liar.pair_setup() is None
  from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
  right, liar.key = liar.key, Ed25519PrivateKey.generate()
  assert not liar.pair_verify()
  liar.key = right
  assert liar.pair_verify()
  liar.control.sendall(b'\x05\0' + bytes(21))       # not sealed with the session key
  assert liar.control.recv(100) == b''


def test_only_one_phone_and_a_lost_control_connection(comma, phones):
  first, second = phones(), phones()
  drive_to_guidance(comma, first, bluetooth=False)
  first.maneuver(1, 2, 'Main Street')
  first.route(current=1, distance=100)
  assert comma.shows('Main Street')
  second.connect(HOST, comma.port)
  assert second.pair_setup() is None and second.pair_verify()
  assert second.setup_session() == 453
  assert comma.live is not None
  replacement = phones()
  replacement.identifier, replacement.key, replacement.comma_key = first.identifier, first.key, first.comma_key
  replacement.arrive_on_wifi(HOST, comma.port, seed=2 ** 63 + 5)
  assert comma.ended()
  assert first.control.recv(10) == b''
  replacement.maneuver(1, 1, 'Side Street')
  replacement.route(current=1, distance=100)
  assert comma.shows('Side Street')
  replacement.control.shutdown(socket.SHUT_RDWR)
  assert comma.ended()


def test_refused_identification_is_reduced_then_recorded(comma, phones):
  def drop_one(attempt):
    return [param(6, b'\x52\x03')] if attempt == 1 else None

  phone = phones(reject=drop_one)
  drive_to_guidance(comma, phone)
  assert len(phone.tunnel.identification) == 2 and b'\x52\x03' not in phone.tunnel.identification[1][6]
  comma.stop()
  assert json.loads(comma.layout.record.read_text())['refused'][0] == {'link': 'bluetooth', 'parameters': ['6'], 'messages': ['5203']}


def test_refused_identification_stops_and_says_why(comma, phones):
  phone = phones(reject=lambda attempt: [param(24, param(3))])
  phone.bluetooth(comma.pair())
  comma.start()
  assert until(lambda: comma.layout.record.exists())
  assert until(lambda: json.loads(comma.layout.record.read_text())['refused'])
  record = json.loads(comma.layout.record.read_text())
  assert record['refused'][0]['parameters'] == ['24.3'] and record['detail'] == 'identification refused'
  assert until(lambda: comma.calls > 1)       # and it keeps trying, calmly


def test_damaged_tunnel_ends_guidance(comma, phones):
  phone = phones()
  drive_to_guidance(comma, phone, bluetooth=False)
  phone.maneuver(1, 1, 'Main Street')
  phone.route(current=1, distance=100)
  assert comma.shows('Main Street')
  phone.tunnel_socket.sendall(b'\x10\0' + bytes(32))
  assert comma.ended()
  assert until(lambda: any('did not verify' in name for name in comma.stages))


def test_duplicate_and_damaged_link_packets_inside_the_tunnel(comma, phones):
  phone = phones()
  drive_to_guidance(comma, phone, bluetooth=False)
  link = phone.tunnel
  phone.maneuver(1, 1, 'Main Street')
  old = packet(0x40, link.sequence, link.heard, link.control, message(0x5201, param(1, b'\0')))
  damaged = bytearray(packet(0x40, link.sequence + 1, link.heard, link.control, message(0x5201, param(1, b'\0'))))
  damaged[-1] ^= 1
  phone.route(current=1, distance=100)
  phone.package(old + bytes(damaged) + b'\xff')
  link.write(message(0x5204, param(0, struct.pack('>H', phone.component)), param(1, b'\0\1'), param(2, b'\0\x99\0\0')))   # damage inside a group
  phone.route(distance=90)
  assert until(lambda: (comma.live or {}).get('distanceMeters') == 90)


@pytest.mark.parametrize('garbage', [b'\r\n\r\n', b'GET / HTTP/1.1\r\nContent-Length: 9999999999\r\n\r\n', b'\xff' * 20000,
                                     b'POST /pair-setup RTSP/1.0\r\nContent-Length: 1\r\n\r\n\6',
                                     b'POST /pair-verify RTSP/1.0\r\nContent-Length: 3\r\n\r\n\6\1\1',
                                     b'POST /auth-setup RTSP/1.0\r\nContent-Length: 0\r\n\r\n'])
def test_hostile_control_input_only_ends_its_connection(comma, phones, garbage):
  comma.start()
  sock = socket.create_connection((HOST, comma.port), 5)
  sock.settimeout(5)
  sock.sendall(garbage)
  try:
    assert sock.recv(1000) == b''
  except ConnectionResetError:
    pass
  sock.close()
  phone = phones()
  phone.connect(HOST, comma.port)
  assert phone.pair_setup() is None and phone.pair_verify()


def test_silent_phone_is_noticed(comma, phones, monkeypatch):
  monkeypatch.setattr(airplay, 'TIMING_INTERVAL_S', .1)
  monkeypatch.setattr(airplay, 'SILENCE_S', .8)
  phone = phones()
  drive_to_guidance(comma, phone, bluetooth=False)
  phone.maneuver(1, 1, 'Main Street')
  phone.route(current=1, distance=100)
  assert comma.shows('Main Street')
  time.sleep(1.2)
  assert comma.live is not None       # timing replies alone keep the session
  phone.clock.close()
  assert comma.ended()
  assert until(lambda: 'session ended: phone went silent' in comma.stages)


def test_a_session_without_a_tunnel_ends(comma, phones, monkeypatch):
  monkeypatch.setattr(airplay, 'TIMING_INTERVAL_S', .05)
  monkeypatch.setattr(airplay, 'TUNNEL_WAIT_S', .2)
  phone = phones()
  comma.start()
  phone.connect(HOST, comma.port)
  assert phone.pair_setup() is None and phone.pair_verify() and phone.setup_session() == 200
  assert until(lambda: 'session ended: no guidance tunnel' in comma.stages)
  assert phone.control.recv(10) == b''


def test_stream_ports_accept_only_the_phone():
  session = SimpleNamespace(closed=False, peer='10.0.0.5')
  for peer, admitted in ((('10.0.0.5', 1), True), (('10.0.0.6', 1), False), (None, False)):
    transport = SimpleNamespace(get_extra_info=lambda name, peer=peer: peer)
    assert airplay.PhoneSession.admit(session, transport) is admitted


def test_waits_calmly_and_says_why(tmp_path):
  comma = Comma(tmp_path, install=False).start()
  try:
    assert until(lambda: comma.service.diagnostics.state == 'noKey')
    assert comma.calls == 0 and until(lambda: json.loads(comma.layout.status.read_text())['state'] == 'noKey' if comma.layout.status.exists() else False)
  finally:
    comma.stop()
  other = tmp_path / 'other'
  other.mkdir()
  comma = Comma(other)
  comma.hotspot = daemon.NotReady('hotspotOff', 'Turn on the comma hotspot')
  comma.start()
  try:
    assert until(lambda: comma.service.diagnostics.state == 'hotspotOff')
  finally:
    comma.stop()


def test_shutdown_does_not_wait_for_a_blocked_bluetooth_call(comma):
  release, entered = threading.Event(), threading.Event()
  ours, theirs = socket.socketpair()

  def blocked():
    entered.set()
    release.wait(10)
    return Phone('A', '', True), ours

  comma.connect = blocked
  comma.start()
  assert entered.wait(5)
  assert comma.stop() < 1
  release.set()
  with theirs:
    theirs.settimeout(5)
    assert theirs.recv(1) == b''      # the late connection was closed, not leaked


def test_idle_session_uses_little_cpu(comma, phones):
  phone = phones()
  drive_to_guidance(comma, phone, bluetooth=False)
  phone.maneuver(1, 1, 'Main Street')
  phone.route(current=1, distance=100)
  assert comma.shows('Main Street')
  start = time.process_time()
  time.sleep(2)
  assert time.process_time() - start < .1


def test_phone_commands_on_the_event_channel_are_answered(comma, phones):
  phone = phones()
  drive_to_guidance(comma, phone, bluetooth=False)
  phone.event_ready.clear()
  body = plistlib.dumps({'type': 'x'}, fmt=plistlib.FMT_BINARY)
  phone.events.send(b'POST /command RTSP/1.0\r\nCSeq: 1\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
  assert phone.event_ready.wait(5)
