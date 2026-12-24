"""HomeKit pair-setup and pair-verify, accessory side, and the auth-setup signature exchange. No I/O."""
from __future__ import annotations

import hashlib
import struct
from typing import Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from openpilot.starpilot.system.carplay_guidance.secure import SecurityError, derive, open_text, seal_text
from openpilot.starpilot.system.carplay_guidance.srp import SrpServer

METHOD, IDENTIFIER, SALT, PUBLIC_KEY, PROOF, ENCRYPTED, STATE, ERROR, SIGNATURE = 0, 1, 2, 3, 4, 5, 6, 7, 10
AUTHENTICATION_ERROR = b'\x02'
USER, CODE = b'Pair-Setup', b'3939'
MAX_IDENTIFIER = 128
MAX_FAILURES = 5            # each attempt costs a 3072-bit exponentiation


class PairingError(ValueError):
  pass


class PhoneStore(Protocol):
  key: Ed25519PrivateKey
  public: bytes
  device_id: str

  def phone_key(self, identifier: bytes) -> bytes | None: ...
  def remember(self, identifier: bytes, public_key: bytes) -> None: ...


def tlv_encode(items: list[tuple[int, bytes]]) -> bytes:
  result = bytearray()
  for kind, value in items:
    for start in range(0, len(value) or 1, 255):
      chunk = value[start:start + 255]
      result += bytes((kind, len(chunk))) + chunk
  return bytes(result)


def tlv_decode(data: bytes) -> dict[int, bytes]:
  result: dict[int, bytes] = {}
  position, previous = 0, (-1, 0)
  while position < len(data):
    if position + 2 > len(data) or position + 2 + data[position + 1] > len(data):
      raise PairingError('Truncated pairing data')
    kind, size = data[position], data[position + 1]
    value = data[position + 2:position + 2 + size]
    if previous == (kind, 255):
      result[kind] += value
    elif kind in result:
      raise PairingError('Repeated pairing item')
    else:
      result[kind] = value
    previous = kind, size
    position += 2 + size
  return result


def _raw(key) -> bytes:
  return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _agree(private: X25519PrivateKey, peer: bytes) -> bytes:
  try:
    return private.exchange(X25519PublicKey.from_public_bytes(peer))
  except ValueError:
    raise PairingError('Invalid key exchange value') from None


def _signed(public_key: bytes, signature: bytes, data: bytes) -> bool:
  try:
    Ed25519PublicKey.from_public_bytes(public_key).verify(signature, data)
    return True
  except (InvalidSignature, ValueError):
    return False


class Pairing:
  """The pairing state of one connection. ``shared`` is set once a known phone has proved itself."""
  def __init__(self, store: PhoneStore):
    self.store = store
    self.srp: SrpServer | None = None
    self.session_key: bytes | None = None
    self.verify: tuple[bytes, bytes, bytes] | None = None   # ours, theirs, shared secret
    self.shared: bytes | None = None
    self.phone = b''
    self.failures = 0

  def _error(self, state: int) -> bytes:
    self.srp = self.session_key = self.verify = None
    self.failures += 1
    if self.failures > MAX_FAILURES:
      raise PairingError('Too many failed pairing attempts')
    return tlv_encode([(STATE, bytes([state])), (ERROR, AUTHENTICATION_ERROR)])

  def setup(self, body: bytes) -> bytes:
    items = tlv_decode(body)
    state = items.get(STATE)
    if state == b'\x01' and items.get(METHOD, b'\0') == b'\0':
      self.failures += self.srp is not None
      if self.failures > MAX_FAILURES:
        raise PairingError('Too many pairing attempts')
      self.srp, self.session_key = SrpServer(USER, CODE), None
      return tlv_encode([(STATE, b'\x02'), (SALT, self.srp.salt), (PUBLIC_KEY, self.srp.public_bytes)])
    if state == b'\x03' and self.srp is not None:
      result = self.srp.verify(items.get(PUBLIC_KEY, b''), items.get(PROOF, b''))
      if result is None:
        return self._error(4)
      self.srp = None
      self.session_key, proof = result
      return tlv_encode([(STATE, b'\x04'), (PROOF, proof)])
    if state == b'\x05' and self.session_key is not None:
      return self._exchange(self.session_key, items.get(ENCRYPTED, b''))
    if state in (b'\x01', b'\x03', b'\x05'):
      return self._error(state[0] + 1)
    raise PairingError('Unexpected pair-setup state')

  def _exchange(self, session_key: bytes, encrypted: bytes) -> bytes:
    key = derive(session_key, 'Pair-Setup-Encrypt-Salt', 'Pair-Setup-Encrypt-Info')
    try:
      items = tlv_decode(open_text(key, 'PS-Msg05', encrypted))
    except (SecurityError, PairingError):
      return self._error(6)
    identifier, public_key = items.get(IDENTIFIER, b''), items.get(PUBLIC_KEY, b'')
    signed = derive(session_key, 'Pair-Setup-Controller-Sign-Salt', 'Pair-Setup-Controller-Sign-Info') + identifier + public_key
    if not 1 <= len(identifier) <= MAX_IDENTIFIER or not _signed(public_key, items.get(SIGNATURE, b''), signed):
      return self._error(6)
    self.store.remember(identifier, public_key)
    self.session_key = None
    ours, name = self.store.public, self.store.device_id.encode()
    signature = self.store.key.sign(derive(session_key, 'Pair-Setup-Accessory-Sign-Salt', 'Pair-Setup-Accessory-Sign-Info') + name + ours)
    reply = tlv_encode([(IDENTIFIER, name), (PUBLIC_KEY, ours), (SIGNATURE, signature)])
    return tlv_encode([(STATE, b'\x06'), (ENCRYPTED, seal_text(key, 'PS-Msg06', reply))])

  def verification(self, body: bytes) -> bytes:
    items = tlv_decode(body)
    state = items.get(STATE)
    if state == b'\x01':
      theirs, private = items.get(PUBLIC_KEY, b''), X25519PrivateKey.generate()
      ours, secret, name = _raw(private.public_key()), _agree(private, theirs), self.store.device_id.encode()
      self.verify = ours, theirs, secret
      signature = self.store.key.sign(ours + name + theirs)
      reply = tlv_encode([(IDENTIFIER, name), (SIGNATURE, signature)])
      return tlv_encode([(STATE, b'\x02'), (PUBLIC_KEY, ours), (ENCRYPTED, seal_text(self._verify_key(secret), 'PV-Msg02', reply))])
    if state != b'\x03':
      raise PairingError('Unexpected pair-verify state')
    if self.verify is None:
      return self._error(4)
    ours, theirs, secret = self.verify
    try:
      items = tlv_decode(open_text(self._verify_key(secret), 'PV-Msg03', items.get(ENCRYPTED, b'')))
    except (SecurityError, PairingError):
      return self._error(4)
    identifier = items.get(IDENTIFIER, b'')
    known = self.store.phone_key(identifier)
    if known is None or not _signed(known, items.get(SIGNATURE, b''), theirs + identifier + ours):
      return self._error(4)
    self.verify, self.shared, self.phone = None, secret, identifier
    return tlv_encode([(STATE, b'\x04')])

  @staticmethod
  def _verify_key(secret: bytes) -> bytes:
    return derive(secret, 'Pair-Verify-Encrypt-Salt', 'Pair-Verify-Encrypt-Info')


def auth_setup(body: bytes, signer) -> bytes:
  if len(body) != 33 or body[0] != 1:
    raise PairingError('Invalid auth-setup request')
  theirs, private = body[1:], X25519PrivateKey.generate()
  ours, secret = _raw(private.public_key()), _agree(private, theirs)
  signature = signer.sign(hashlib.sha256(ours + theirs).digest())
  key, vector = (hashlib.sha1(label + secret).digest()[:16] for label in (b'AES-KEY', b'AES-IV'))
  encryptor = Cipher(algorithms.AES(key), modes.CTR(vector)).encryptor()
  signature = encryptor.update(signature) + encryptor.finalize()
  return ours + struct.pack('>I', len(signer.certificate)) + signer.certificate + struct.pack('>I', len(signature)) + signature
