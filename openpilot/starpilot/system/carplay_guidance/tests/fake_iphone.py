"""A simulated iPhone, written separately from the receiver code: blocking sockets, its own framing and pairing."""
import hashlib
import hmac
import os
import plistlib
import queue
import socket
import struct
import threading
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, utils, x25519
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import NameOID

MARKER = b'\xff\x55\x02\x00\xee\x10'
TUNNEL_UUID = 'E9459FD0-BCAD-4C45-820F-1E72447EF2F2'


def make_credentials(curve=None):
  """(PEM key, DER PKCS#7) made up for one test."""
  import datetime
  key = ec.generate_private_key(curve or ec.SECP256R1())
  return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), bundle(key, datetime)


def bundle(key, datetime, count=1):
  name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'throwaway test accessory')])
  start = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
  certificates = [x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(serial + 1)
                  .not_valid_before(start).not_valid_after(start + datetime.timedelta(days=3650)).sign(key, hashes.SHA256())
                  for serial in range(count)]
  return pkcs7.serialize_certificates(certificates, serialization.Encoding.DER)


def param(number, data=b''):
  return struct.pack('>HH', len(data) + 4, number) + data


def message(number, *params):
  body = b''.join(params)
  return b'@@' + struct.pack('>HH', len(body) + 6, number) + body


def split_params(data):
  result = []
  while data:
    length, number = struct.unpack('>HH', data[:4])
    assert 4 <= length <= len(data)
    result.append((number, data[4:length]))
    data = data[length:]
  return result


def packet(flags, sequence, ack, session=0, payload=b''):
  size = 9 + (len(payload) + 1 if payload else 0)
  head = struct.pack('>HHBBBB', 0xFF5A, size, flags, sequence, ack, session)
  head += bytes([(256 - sum(head) % 256) % 256])
  return head + (payload + bytes([(256 - sum(payload) % 256) % 256]) if payload else b'')


def split_packets(buffer):
  """-> packets, rest. The stream from the comma is expected to be perfect."""
  packets = []
  while buffer:
    if buffer[:6] == MARKER:
      packets.append('marker')
      buffer = buffer[6:]
      continue
    if len(buffer) < 9:
      break
    start, size, flags, sequence, ack, session = struct.unpack('>HHBBBB', buffer[:8])
    assert start == 0xFF5A and sum(buffer[:9]) % 256 == 0
    if len(buffer) < size:
      break
    body = buffer[9:size]
    assert sum(body) % 256 == 0
    packets.append((flags, sequence, ack, session, body[:-1]))
    buffer = buffer[size:]
  return packets, buffer


class Accessory:
  """The phone's end of one iAP2 link."""
  def __init__(self, send, certificate, *, reliable, reject=None):
    self.send_bytes, self.certificate, self.reliable = send, certificate, reliable
    self.reject = reject
    self.buffer, self.text = b'', b''
    self.sequence, self.heard, self.control = 200, 0, 0
    self.identification = []
    self.received = []
    self.ready = threading.Event()
    self.up = False
    self.challenge = os.urandom(32)
    self.on_message = lambda number, params: None

  def write(self, data):
    self.sequence = (self.sequence + 1) % 256
    self.send_bytes(packet(0x40, self.sequence, self.heard, self.control, data))

  def receive(self, data):
    packets, self.buffer = split_packets(self.buffer + data)
    for item in packets:
      if item == 'marker':
        if self.reliable:
          self.send_bytes(MARKER)
        continue
      flags, sequence, _, session, body = item
      if flags == 0x80:
        self.heard = sequence
        self.control = body[10]
        timing = struct.pack('>HHBB', 1000, 100, 5, 2) if self.reliable else bytes(6)
        assert (body[4:10] == bytes(6)) is not self.reliable
        self.send_bytes(packet(0xC0, self.sequence, sequence, 0, bytes([1, 4]) + struct.pack('>H', 700) + timing + body[10:13]))
      elif flags == 0x40 and not body:
        if not self.up:
          self.up = True
          self.write(message(0x1D00))
      elif body:
        assert sequence == (self.heard + 1) % 256 and session == self.control
        self.heard = sequence
        if self.reliable:
          self.send_bytes(packet(0x40, self.sequence, self.heard))
        self.text += body
        self.messages()

  def messages(self):
    while len(self.text) >= 6:
      assert self.text[:2] == b'@@'
      size, number = struct.unpack('>HH', self.text[2:6])
      if len(self.text) < size:
        return
      body, self.text = self.text[6:size], self.text[size:]
      self.handle(number, split_params(body))

  def handle(self, number, params):
    self.received.append(number)
    values = dict(params)
    if number == 0x1D01:
      self.identification.append(values)
      if self.reject is not None and (refusal := self.reject(len(self.identification))) is not None:
        self.write(message(0x1D03, *refusal))
      else:
        self.write(message(0x1D02))
        self.write(message(0xAA00))
    elif number == 0xAA01:
      assert values[0] == self.certificate
      self.write(message(0xAA02, param(0, self.challenge)))
    elif number == 0xAA03:
      check_signature(self.certificate, values[0], self.challenge)
      self.write(message(0xAA05))
    elif number == 0x5200:
      assert {1, 2, 3} <= set(values)
      self.ready.set()
    self.on_message(number, values)


def check_signature(certificate, signature, digest):
  assert len(signature) == 64
  der = utils.encode_dss_signature(int.from_bytes(signature[:32], 'big'), int.from_bytes(signature[32:], 'big'))
  key = pkcs7.load_der_pkcs7_certificates(certificate)[0].public_key()
  key.verify(der, digest, ec.ECDSA(utils.Prehashed(hashes.SHA256())))


def hkdf(secret, salt, info):
  return HKDF(hashes.SHA512(), 32, salt.encode(), info.encode()).derive(secret)


class SealedSocket:
  def __init__(self, sock, write_key, read_key):
    self.sock, self.write_cipher, self.read_cipher = sock, ChaCha20Poly1305(write_key), ChaCha20Poly1305(read_key) if read_key else None
    self.writes = self.reads = 0

  def send(self, data, chunk=4000):
    out = b''
    for start in range(0, len(data), chunk):
      part = data[start:start + chunk]
      size = struct.pack('<H', len(part))
      out += size + self.write_cipher.encrypt(bytes(4) + struct.pack('<Q', self.writes), part, size)
      self.writes += 1
    self.sock.sendall(out)

  def exactly(self, count):
    data = b''
    while len(data) < count:
      part = self.sock.recv(count - len(data))
      if not part:
        raise ConnectionError('closed')
      data += part
    return data

  def recv(self):
    size = self.exactly(2)
    data = self.read_cipher.decrypt(bytes(4) + struct.pack('<Q', self.reads), self.exactly(int.from_bytes(size, 'little') + 16), size)
    self.reads += 1
    return data


class PlainSocket:
  def __init__(self, sock):
    self.sock = sock

  def send(self, data):
    self.sock.sendall(data)

  def recv(self):
    data = self.sock.recv(65536)
    if not data:
      raise ConnectionError('closed')
    return data


def read_message(channel, buffer=b''):
  while b'\r\n\r\n' not in buffer:
    buffer += channel.recv()
  head, rest = buffer.split(b'\r\n\r\n', 1)
  start, *lines = head.decode().split('\r\n')
  headers = {name.lower(): value for name, value in (line.split(': ', 1) for line in lines)}
  while len(rest) < int(headers['content-length']):
    rest += channel.recv()
  size = int(headers['content-length'])
  return start, headers, rest[:size], rest[size:]


def tlv(*items):
  out = b''
  for kind, value in items:
    while len(value) > 255:
      out += bytes([kind, 255]) + value[:255]
      value = value[255:]
    out += bytes([kind, len(value)]) + value
  return out


def untlv(data):
  result, last = {}, None
  while data:
    kind, size = data[0], data[1]
    result[kind] = result.get(kind, b'') + data[2:2 + size] if last == kind else data[2:2 + size]
    last = kind if size == 255 else None
    data = data[2 + size:]
  return result


def raw(key):
  return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


class SrpClient:
  def __init__(self, code):
    from openpilot.starpilot.system.carplay_guidance.srp import GROUP_3072
    self.n, self.g = GROUP_3072.prime, GROUP_3072.generator
    self.code = code
    self.secret = int.from_bytes(os.urandom(32), 'big')
    self.public = pow(self.g, self.secret, self.n).to_bytes(384, 'big')

  def prove(self, salt, server_public):
    def h(*parts):
      return hashlib.sha512(b''.join(parts)).digest()

    n = self.n.to_bytes(384, 'big')
    k = int.from_bytes(h(n, self.g.to_bytes(384, 'big')), 'big')
    u = int.from_bytes(h(self.public, server_public), 'big')
    x = int.from_bytes(h(salt, h(b'Pair-Setup:' + self.code)), 'big')
    shared = pow(int.from_bytes(server_public, 'big') - k * pow(self.g, x, self.n), self.secret + u * x, self.n)
    self.key = h(shared.to_bytes(384, 'big'))
    group = bytes(a ^ b for a, b in zip(h(n), h(b'\x05'), strict=True))
    self.proof = h(group, h(b'Pair-Setup'), salt, self.public, server_public, self.key)
    return self.proof

  def server_proof(self):
    return hashlib.sha512(self.public + self.proof + self.key).digest()


class FakeIPhone:
  def __init__(self, certificate, *, reject=None, code=b'3939', timing=True):
    self.certificate, self.reject, self.code, self.timing = certificate, reject, code, timing
    self.identifier, self.key = b'fake-phone-' + os.urandom(4).hex().encode(), ed25519.Ed25519PrivateKey.generate()
    self.comma_key = None
    self.sequence = 0
    self.threads, self.sockets = [], []
    self.errors = queue.Queue()
    self.offer = queue.Queue()
    self.event_ready = threading.Event()
    self.timing_answers = queue.Queue()
    self.commands = 0
    self.tunnel = None
    self.package_sequence = 0

  def run(self, work, *args):
    def guarded():
      try:
        work(*args)
      except (ConnectionError, OSError):
        pass
      except Exception as error:
        self.errors.put(error)

    thread = threading.Thread(target=guarded, daemon=True)
    thread.start()
    self.threads.append(thread)

  def check(self):
    if not self.errors.empty():
      raise self.errors.get()

  def close(self):
    for sock in self.sockets:
      try:
        sock.shutdown(socket.SHUT_RDWR)
      except OSError:
        pass
      sock.close()
    for thread in self.threads:
      thread.join(5)
      assert not thread.is_alive()

  # Bluetooth
  def bluetooth(self, sock):
    self.bluetooth_socket = sock
    self.sockets.append(sock)
    self.radio = Accessory(sock.sendall, self.certificate, reliable=True, reject=self.reject)

    def received(number, params):
      if number == 0x5200:
        self.radio.write(message(0x4E0E))
      elif number == 0x5703:
        self.wifi = params
        self.radio.write(message(0x4300))
      elif number == 0x4301:
        self.offer.put(params)
    self.radio.on_message = received

    def read():
      while data := sock.recv(4096):
        self.radio.receive(data)
    self.run(read)

  # AirPlay
  def connect(self, address, port):
    self.address = address
    self.control = socket.create_connection((address, port), 5)
    self.control.settimeout(5)
    self.sockets.append(self.control)
    self.channel = PlainSocket(self.control)

  def request(self, method, path, body=b'', *, split=False):
    self.sequence += 1
    data = f'{method} {path} RTSP/1.0\r\nCSeq: {self.sequence}\r\nContent-Length: {len(body)}\r\n\r\n'.encode() + body
    if split:
      for start in range(0, len(data), 7):
        self.channel.send(data[start:start + 7])
    else:
      self.channel.send(data)
    start, headers, reply, rest = read_message(self.channel)
    assert not rest and headers['cseq'] == str(self.sequence) and start.startswith('RTSP/1.0 ')
    self.headers = headers
    return int(start.split()[1]), reply

  def pair_setup(self):
    _, reply = self.request('POST', '/pair-setup', tlv((0, b'\0'), (6, b'\x01')))
    items = untlv(reply)
    assert items[6] == b'\x02' and len(items[2]) == 16
    client = SrpClient(self.code)
    proof = client.prove(items[2], items[3])
    _, reply = self.request('POST', '/pair-setup', tlv((6, b'\x03'), (3, client.public), (4, proof)))
    items = untlv(reply)
    assert items[6] == b'\x04'
    if 7 in items:
      return items[7]
    assert hmac.compare_digest(items[4], client.server_proof())
    key = ChaCha20Poly1305(hkdf(client.key, 'Pair-Setup-Encrypt-Salt', 'Pair-Setup-Encrypt-Info'))
    signed = hkdf(client.key, 'Pair-Setup-Controller-Sign-Salt', 'Pair-Setup-Controller-Sign-Info') + self.identifier + raw(self.key.public_key())
    inner = tlv((1, self.identifier), (3, raw(self.key.public_key())), (10, self.key.sign(signed)))
    _, reply = self.request('POST', '/pair-setup', tlv((6, b'\x05'), (5, key.encrypt(b'\0\0\0\0PS-Msg05', inner, None))))
    items = untlv(reply)
    assert items[6] == b'\x06'
    inner = untlv(key.decrypt(b'\0\0\0\0PS-Msg06', items[5], None))
    self.comma_key, self.comma_name = inner[3], inner[1]
    signed = hkdf(client.key, 'Pair-Setup-Accessory-Sign-Salt', 'Pair-Setup-Accessory-Sign-Info') + inner[1] + inner[3]
    ed25519.Ed25519PublicKey.from_public_bytes(inner[3]).verify(inner[10], signed)
    return None

  def pair_verify(self):
    private = x25519.X25519PrivateKey.generate()
    ours = raw(private.public_key())
    _, reply = self.request('POST', '/pair-verify', tlv((6, b'\x01'), (3, ours)))
    items = untlv(reply)
    theirs = items[3]
    self.shared = private.exchange(x25519.X25519PublicKey.from_public_bytes(theirs))
    key = ChaCha20Poly1305(hkdf(self.shared, 'Pair-Verify-Encrypt-Salt', 'Pair-Verify-Encrypt-Info'))
    inner = untlv(key.decrypt(b'\0\0\0\0PV-Msg02', items[5], None))
    if self.comma_key is not None:
      ed25519.Ed25519PublicKey.from_public_bytes(self.comma_key).verify(inner[10], theirs + inner[1] + ours)
    inner = tlv((1, self.identifier), (10, self.key.sign(ours + self.identifier + theirs)))
    _, reply = self.request('POST', '/pair-verify', tlv((6, b'\x03'), (5, key.encrypt(b'\0\0\0\0PV-Msg03', inner, None))))
    items = untlv(reply)
    assert items[6] == b'\x04'
    if 7 in items:
      return False
    self.channel = SealedSocket(self.control, hkdf(self.shared, 'Control-Salt', 'Control-Write-Encryption-Key'),
                                hkdf(self.shared, 'Control-Salt', 'Control-Read-Encryption-Key'))
    return True

  def auth_setup(self):
    private = x25519.X25519PrivateKey.generate()
    ours = raw(private.public_key())
    _, reply = self.request('POST', '/auth-setup', b'\x01' + ours)
    theirs, size = reply[:32], int.from_bytes(reply[32:36], 'big')
    certificate, rest = reply[36:36 + size], reply[36 + size:]
    assert certificate == self.certificate and int.from_bytes(rest[:4], 'big') == len(rest) - 4
    shared = private.exchange(x25519.X25519PublicKey.from_public_bytes(theirs))
    key, vector = hashlib.sha1(b'AES-KEY' + shared).digest()[:16], hashlib.sha1(b'AES-IV' + shared).digest()[:16]
    decryptor = Cipher(algorithms.AES(key), modes.CTR(vector)).decryptor()
    check_signature(certificate, decryptor.update(rest[4:]) + decryptor.finalize(), hashlib.sha256(theirs + ours).digest())

  def plist(self, method, path, value):
    status, body = self.request(method, path, plistlib.dumps(value, fmt=plistlib.FMT_BINARY) if value is not None else b'')
    return status, plistlib.loads(body) if body else {}

  def setup_session(self):
    self.clock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    self.clock.bind((self.address, 0))
    self.clock.settimeout(5)
    self.sockets.append(self.clock)
    status, reply = self.plist('SETUP', 'rtsp://comma/1', {'timingPort': self.clock.getsockname()[1]})
    if status != 200:
      return status
    self.timing_port = reply['timingPort']
    self.event_port = reply['eventPort']
    assert 'iAPChannel' in reply['enabledFeatures']
    if self.timing:
      self.run(self._clock)
    return status

  def _clock(self):
    while True:
      data, address = self.clock.recvfrom(100)
      assert len(data) == 32 and data[0] == 0x80
      if data[1] == 0xD2:
        self.clock.sendto(b'\x80\xd3' + data[2:8] + data[24:32] + bytes(16), address)
      else:
        self.timing_answers.put(data)

  def open_streams(self, seed):
    self.seed = seed
    _, reply = self.plist('SETUP', 'rtsp://comma/1', {'streams': [
      {'type': 110}, {'type': 96}, {'type': 130, 'clientTypeUUID': TUNNEL_UUID, 'seed': seed, 'streamConnectionID': 77}]})
    streams = {stream['type']: stream for stream in reply['streams']}
    assert set(streams) == {110, 130} and streams[130]['streamConnectionID'] == 77 and streams[130]['streamID'] == 1
    self.screen_port, self.tunnel_port = streams[110]['dataPort'], streams[130]['dataPort']

  def open_socket(self, port):
    sock = socket.create_connection((self.address, port), 5)
    self.sockets.append(sock)
    return sock

  def open_events(self):
    self.events = SealedSocket(self.open_socket(self.event_port), hkdf(self.shared, 'Events-Salt', 'Events-Read-Encryption-Key'),
                               hkdf(self.shared, 'Events-Salt', 'Events-Write-Encryption-Key'))

    def read():
      rest = b''
      while True:
        start, headers, body, rest = read_message(self.events, rest)
        if start.startswith('RTSP/1.0 200'):
          self.event_ready.set()
          continue
        assert start == 'POST /command RTSP/1.0'
        value = plistlib.loads(body)
        assert value['type'] == 'iAPSendMessage'
        self.events.send(f'RTSP/1.0 200 OK\r\nCSeq: {headers["cseq"]}\r\nContent-Length: 0\r\n\r\n'.encode())
        self.commands += 1
        self.tunnel.receive(value['params']['data'])
    self.run(read)

  def open_tunnel(self):
    key = hkdf(self.shared, 'DataStream-Salt' + str(self.seed % 2 ** 64), 'DataStream-Output-Encryption-Key')
    self.tunnel_socket = self.open_socket(self.tunnel_port)
    self.data = SealedSocket(self.tunnel_socket, key, None)
    self.tunnel = Accessory(self.package, self.certificate, reliable=False, reject=self.reject)
    self.package(b'ignore me', b'sync')
    self.package(MARKER)

  def package(self, data, command=b'comm'):
    self.package_sequence += 1
    self.data.send(struct.pack('>I', len(data) + 32) + b'iap2'.ljust(12, b'\0') + command + struct.pack('>Q', self.package_sequence) + bytes(4) + data)

  def arrive_on_wifi(self, address, port, seed=-12345):
    """Everything from joining the hotspot to an authenticated tunnel."""
    self.connect(address, port)
    if not self.pair_verify():
      assert self.pair_setup() is None
      assert self.pair_verify()
    assert self.setup_session() == 200
    self.open_streams(seed)
    self.open_tunnel()
    time.sleep(.05)         # the tunnel's first output has to wait for the event channel
    self.open_events()
    assert self.tunnel.ready.wait(5), self.errors.queue

  # Guidance
  def route(self, *, state=1, current=None, distance=None, app='Maps', supported=1, extra=()):
    params = [param(0, struct.pack('>H', self.component)), param(1, bytes([state]))]
    if current is not None:
      params.append(param(13, struct.pack('>HH', current, current + 1)))
    if distance is not None:
      params.append(param(10, struct.pack('>I', distance)))
    if app is not None:
      params += [param(19, app.encode() + b'\0'), param(20, bytes([supported]))]
    self.tunnel.write(message(0x5201, *params, *extra))

  def maneuver(self, index, kind, road='', *, exit_info=None, lanes=None):
    params = [param(0, struct.pack('>H', self.component)), param(1, struct.pack('>H', index)), param(3, bytes([kind])), param(4, road.encode() + b'\0')]
    if exit_info is not None:
      params.append(param(13, exit_info.encode() + b'\0'))
    if lanes is not None:
      params.append(param(12, struct.pack('>H', lanes)))
    self.tunnel.write(message(0x5202, *params))

  @property
  def component(self):
    return struct.unpack('>H', dict(split_params(self.tunnel.identification[-1][30]))[0])[0]
