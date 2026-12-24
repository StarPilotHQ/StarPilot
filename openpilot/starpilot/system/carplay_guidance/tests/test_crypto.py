import datetime
import hashlib
import json
import os
import random
import stat

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
import pytest

from openpilot.starpilot.system.carplay_guidance import credentials, pairing, secure
from openpilot.starpilot.system.carplay_guidance.srp import GROUP_3072, Group, SrpServer
from openpilot.starpilot.system.carplay_guidance.store import MAX_PHONES, ReceiverStore
from openpilot.starpilot.system.carplay_guidance.tests.fake_iphone import SrpClient, bundle, check_signature, make_credentials


def test_hkdf_rfc5869_case_1():
  derived = HKDF(hashes.SHA256(), 42, bytes(range(13)), bytes(range(0xF0, 0xFA))).derive(b'\x0b' * 22)
  assert derived.hex() == '3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf34007208d5b887185865'


def test_chacha20_poly1305_rfc8439_section_2_8_2():
  key, nonce = bytes(range(0x80, 0xA0)), bytes.fromhex('070000004041424344454647')
  text = b"Ladies and Gentlemen of the class of '99: If I could offer you only one tip for the future, sunscreen would be it."
  sealed = ChaCha20Poly1305(key).encrypt(nonce, text, bytes.fromhex('50515253c0c1c2c3c4c5c6c7'))
  assert sealed[:16].hex() == 'd31a8d34648e60db7b86afbc53ef7ec2' and sealed[-16:].hex() == '1ae10b594f09e26a7e902ecbd0600691'


def test_srp_rfc5054_appendix_b():
  prime = int('EEAF0AB9ADB38DD69C33F80AFA8FC5E86072618775FF3C0B9EA2314C9C256576D674DF7496EA81D3383B4813D692C6E0E0D5D8E250B98BE4' +
              '8E495C1D6089DAD15DC7D7B46154D6B6CE8EF4AD69B15D4982559B297BCF1885C529F566660E57EC68EDBC3C05726CC02FD4CBF4976EAA9A' +
              'FD5138FE8376435B9FC61D2FC0EB06E3', 16)
  server = SrpServer(b'alice', b'password123', salt=bytes.fromhex('BEB25379D1A8581EB5A727673A2441EE'),
                     secret=int('E487CB59D31AC550471E81F00F6928E01DDA08E974A004F49E61F5D105284D20', 16),
                     group=Group(prime, 2, 128), digest=hashlib.sha1)
  assert server.multiplier == int('7556AA045AEF2CDD07ABAF0F665C3E818913186F', 16)
  assert server.exponent == int('94B7555AABE9127CC58CCF4993DB6CF84D16C124', 16)
  client = pow(2, int('60975527035CF2AD1989806F0407210BC81EDC04E2762A56AFD529DDDA2D4393', 16), prime)
  assert server._number(server._pad(client), server.public_bytes) == int('CE38B9593487DA98554ED47D70A7AE5F462EF019', 16)
  assert server.shared(client) == int('B0DC82BABCF30674AE450C0287745E7990A3381F63B387AAF271A10D233861E359B48220F7C4693C9AE12B0A6F67809F' +
                                      '0876E2D013800D6C41BB59B6D5979B5C00A172B4A2A5903A0BDCAF8A709585EB2AFAFA8F3499B200210DCC1F10EB3394' +
                                      '3CD67FC88A2F39A4BE5BEC4EC0A3212DC346D7E474B29EDE8A469FFECA686E5A', 16)


def test_group_15_matches_its_definition():
  # RFC 3526: 2^3072 - 2^3008 - 1 + 2^64 * (floor(2^2942 pi) + 1690314)
  one = 1 << 3006

  def arctan(x):
    term = total = one // x
    n, sign = 3, -1
    while term:
      term //= x * x
      total += sign * (term // n)
      n, sign = n + 2, -sign
    return total

  pi = 4 * (4 * arctan(5) - arctan(239))
  assert GROUP_3072.prime == 2 ** 3072 - 2 ** 3008 - 1 + 2 ** 64 * ((pi >> 64) + 1690314)


def test_srp_right_wrong_and_hostile():
  server, client = SrpServer(b'Pair-Setup', b'3939'), SrpClient(b'3939')
  assert len(server.salt) == 16 and len(server.public_bytes) == 384
  key, proof = server.verify(client.public, client.prove(server.salt, server.public_bytes))
  assert key == client.key and proof == client.server_proof()
  wrong = SrpClient(b'0000')
  assert server.verify(wrong.public, wrong.prove(server.salt, server.public_bytes)) is None
  for value in (b'', bytes(384), GROUP_3072.prime.to_bytes(384, 'big'), bytes(385)):
    assert server.verify(value, bytes(64)) is None


@pytest.mark.parametrize('keep_zero', [True, False])
def test_srp_accepts_both_encodings_of_a_short_secret(keep_zero):
  # A small group makes the leading zero byte common.
  group = Group(0xFFFFFFFFFFFFFFC5, 2, 8)
  for exponent in range(3, 5000):
    server = SrpServer(b'u', b'p', salt=b's' * 16, secret=12345, group=group, digest=hashlib.sha512)
    public = pow(2, exponent, group.prime)
    shared = server.shared(public)
    if shared >> 56 == 0:
      break
  key = server._hash(shared.to_bytes(8, 'big') if keep_zero else shared.to_bytes(7, 'big'))
  mask = bytes(a ^ b for a, b in zip(server._hash(group.prime.to_bytes(8, 'big')), server._hash(b'\2'), strict=True))
  client = public.to_bytes(8, 'big')
  assert server.verify(client, server._hash(mask, server._hash(b'u'), server.salt, client, server.public_bytes, key))[0] == key


def test_frames():
  key, text = os.urandom(32), random.Random(1).randbytes(5000)
  raw = secure.Sealer(key).seal(text)
  assert raw[:2] == b'\0\x04' and raw[2:1026] != text[:1024]
  opener = secure.Opener(key)
  assert b''.join(opener.feed(raw[i:i + 100]) for i in range(0, len(raw), 100)) == text and not opener.buffer
  big = ChaCha20Poly1305(key).encrypt(bytes(12), bytes(60000), (60000).to_bytes(2, 'little'))
  assert secure.Opener(key).feed((60000).to_bytes(2, 'little') + big) == bytes(60000)


def test_frames_refuse_damage_replay_and_wrong_key():
  key = os.urandom(32)
  first = secure.Sealer(key).seal(b'hello')
  for raw in (first[:-1] + bytes([first[-1] ^ 1]), b'\x04' + first[1:]):
    with pytest.raises(secure.SecurityError):
      secure.Opener(key).feed(raw)
  opener = secure.Opener(key)
  assert opener.feed(first) == b'hello'
  with pytest.raises(secure.SecurityError):
    opener.feed(first)
  with pytest.raises(secure.SecurityError):
    secure.Opener(os.urandom(32)).feed(first)


def test_tlv():
  value = bytes(range(256)) * 2
  raw = pairing.tlv_encode([(6, b'\1'), (3, value), (4, b'')])
  assert raw[:5] == b'\x06\x01\x01\x03\xff' and pairing.tlv_decode(raw) == {6: b'\1', 3: value, 4: b''}
  assert pairing.tlv_decode(pairing.tlv_encode([(3, bytes(255)), (4, b'x')])) == {3: bytes(255), 4: b'x'}
  for bad in (b'\1', b'\1\5abc', b'\6\1\1\3\1a\6\1\2'):
    with pytest.raises(pairing.PairingError):
      pairing.tlv_decode(bad)


def test_pairing_refuses_steps_out_of_order_and_floods(tmp_path):
  store = ReceiverStore(tmp_path / 'identity.json')
  state = pairing.Pairing(store)
  for body in (b'\x06\x01\x03', b'\x06\x01\x05'):
    assert pairing.tlv_decode(state.setup(body))[7] == b'\2'
  assert pairing.tlv_decode(state.verification(b'\x06\x01\x03'))[7] == b'\2'
  with pytest.raises(pairing.PairingError):
    state.verification(pairing.tlv_encode([(6, b'\1'), (3, bytes(32))]))
  with pytest.raises(pairing.PairingError):
    for _ in range(10):
      state.setup(b'\x06\x01\x01')


@pytest.mark.parametrize('body', [b'', b'\1' + bytes(31), b'\2' + b'\x09' * 32, b'\1' + bytes(32), b'\1' + b'\x09' * 33])
def test_auth_setup_refuses_bad_requests(body):
  key, certificate = make_credentials()
  with pytest.raises(pairing.PairingError):
    pairing.auth_setup(body, credentials.AccessoryCredentials(key, certificate))


def test_store_is_private_permanent_and_bounded(tmp_path):
  path = tmp_path / 'private' / 'identity.json'
  store = ReceiverStore(path)
  assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
  for number in range(MAX_PHONES + 3):
    store.remember(b'phone%d' % number, bytes([number]) * 32)
  again = ReceiverStore(path)
  for name in ('public', 'device_id', 'display_id', 'touch_id', 'serial'):
    assert getattr(again, name) == getattr(store, name)
  assert again.phone_key(b'phone0') is None and again.phone_key(b'phone10') == b'\x0a' * 32
  assert int(store.device_id[:2], 16) & 3 == 2 and len(store.device_id) == 17
  assert ReceiverStore(tmp_path / 'other.json').device_id != store.device_id
  path.write_text(json.dumps({'version': 1, 'phones': []}))
  assert ReceiverStore(path).public != store.public


def test_credentials_install_and_sign(tmp_path):
  key, certificate = make_credentials()
  (tmp_path / 'k').write_bytes(key)
  (tmp_path / 'c').write_bytes(certificate)
  directory = tmp_path / 'store' / 'accessory'
  with pytest.raises(credentials.NotInstalled):
    credentials.load(directory)
  before = credentials.fingerprint(directory)
  credentials.install(directory, tmp_path / 'k', tmp_path / 'c')
  assert credentials.fingerprint(directory) != before
  assert stat.S_IMODE(directory.stat().st_mode) == 0o700 and [stat.S_IMODE(p.stat().st_mode) for p in directory.iterdir()] == [0o600] * 2
  loaded = credentials.load(directory)
  assert loaded.certificate == certificate
  check_signature(certificate, loaded.sign(b'd' * 32), b'd' * 32)
  with pytest.raises(credentials.CredentialError, match='20-byte'):
    loaded.sign(bytes(20))
  private = serialization.load_pem_private_key(key, None)
  der = private.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption())
  credentials.AccessoryCredentials(der, certificate)


def test_credentials_refused(tmp_path):
  key, certificate = make_credentials()
  p384, p384_certificate = make_credentials(ec.SECP384R1())
  other = rsa.generate_private_key(65537, 2048).private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
  two = bundle(serialization.load_pem_private_key(key, None), datetime, count=2)
  for pair, reason in (((key, make_credentials()[1]), 'belong'), ((p384, p384_certificate), 'P-256'), ((other, certificate), 'P-256'),
                       ((b'nonsense', certificate), 'readable'), ((key, b'nonsense'), 'PKCS#7'), ((key, two), 'exactly one')):
    with pytest.raises(credentials.CredentialError, match=reason):
      credentials.AccessoryCredentials(*pair)
  (tmp_path / 'k').write_bytes(key + b'\n' * credentials.MAX_FILE)
  (tmp_path / 'c').write_bytes(certificate)
  with pytest.raises(credentials.CredentialError, match='too large'):
    credentials.install(tmp_path / 'store', tmp_path / 'k', tmp_path / 'c')
  assert not (tmp_path / 'store').exists()
