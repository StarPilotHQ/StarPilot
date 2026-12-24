"""SRP-6a server (RFC 5054)."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import NamedTuple


class Group(NamedTuple):
  prime: int
  generator: int
  size: int


# RFC 3526 group 15.
GROUP_3072 = Group(int(
  'FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DDEF9519B3CD3A431B302B0A6DF25F1437' +
  '4FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7EDEE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF05' +
  '98DA48361C55D39A69163FA8FD24CF5F83655D23DCA3AD961C62F356208552BB9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B' +
  'E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF6955817183995497CEA956AE515D2261898FA051015728E5A8AAAC42DAD33170D04507A33' +
  'A85521ABDF1CBA64ECFB850458DBEF0A8AEA71575D060C7DB3970F85A6E1E4C7ABF5AE8CDB0933D71E8C94E04A25619DCEE3D2261AD2EE6BF12FFA06D98A0864' +
  'D87602733EC86A64521F2B18177B200CBBE117577A615D6C770988C0BAD946E208E24FA074E5AB3143DB5BFCE0FD108E4B82D120A93AD2CAFFFFFFFFFFFFFFFF', 16),
  5, 384)


def plain(value: int) -> bytes:
  return value.to_bytes((value.bit_length() + 7) // 8 or 1, 'big')


class SrpServer:
  def __init__(self, user: bytes, password: bytes, *, salt: bytes | None = None, secret: int | None = None,
               group: Group = GROUP_3072, digest=hashlib.sha512):
    self.user, self.group, self.digest = user, group, digest
    self.salt = secrets.token_bytes(16) if salt is None else salt
    prime, generator, size = group
    self.multiplier = self._number(plain(prime), self._pad(generator))
    self.exponent = self._number(self.salt, digest(user + b':' + password).digest())
    self.verifier = pow(generator, self.exponent, prime)
    while True:
      self.secret = int.from_bytes(secrets.token_bytes(32), 'big') if secret is None else secret
      self.public = (self.multiplier * self.verifier + pow(generator, self.secret, prime)) % prime
      # A leading zero byte is hashed differently by padding and non-padding clients; avoid sending one.
      if secret is not None or self.public >> (8 * (size - 1)):
        break

  def _pad(self, value: int) -> bytes:
    return value.to_bytes(self.group.size, 'big')

  def _hash(self, *parts: bytes) -> bytes:
    return self.digest(b''.join(parts)).digest()

  def _number(self, *parts: bytes) -> int:
    return int.from_bytes(self._hash(*parts), 'big')

  @property
  def public_bytes(self) -> bytes:
    return self._pad(self.public)

  def shared(self, client_public: int) -> int:
    prime = self.group.prime
    if client_public % prime == 0:
      raise ValueError('Invalid client public key')
    scramble = self._number(self._pad(client_public % prime), self._pad(self.public))
    return pow(client_public * pow(self.verifier, scramble, prime), self.secret, prime)

  def verify(self, client_public: bytes, proof: bytes) -> tuple[bytes, bytes] | None:
    """Returns the session key and our proof, or None for a wrong code."""
    if not 0 < len(client_public) <= self.group.size:
      return None
    try:
      shared = self.shared(int.from_bytes(client_public, 'big'))
    except ValueError:
      return None
    prime, generator, _ = self.group
    mask = bytes(a ^ b for a, b in zip(self._hash(plain(prime)), self._hash(plain(generator)), strict=True))
    # Clients disagree on whether a shared secret with a leading zero byte keeps it; the two are the same otherwise.
    for encoded in (self._pad(shared), plain(shared)):
      key = self._hash(encoded)
      expected = self._hash(mask, self._hash(self.user), self.salt, client_public, self.public_bytes, key)
      if hmac.compare_digest(expected, proof):
        return key, self._hash(client_public, expected, key)
    return None
