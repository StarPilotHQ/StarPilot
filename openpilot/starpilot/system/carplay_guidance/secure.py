"""Key derivation and the encrypted framing shared by the control, event and data connections."""
from __future__ import annotations

import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

TAG = 16
FRAME = 1024                # what we send; larger frames are accepted


class SecurityError(ValueError):
  pass


def derive(secret: bytes, salt: str, info: str) -> bytes:
  return HKDF(algorithm=hashes.SHA512(), length=32, salt=salt.encode(), info=info.encode()).derive(secret)


def seal_text(key: bytes, nonce: str, data: bytes) -> bytes:
  return ChaCha20Poly1305(key).encrypt(nonce.encode().rjust(12, b'\0'), data, None)


def open_text(key: bytes, nonce: str, data: bytes) -> bytes:
  try:
    return ChaCha20Poly1305(key).decrypt(nonce.encode().rjust(12, b'\0'), data, None)
  except (InvalidTag, ValueError):
    raise SecurityError('Encrypted value did not verify') from None


class Sealer:
  def __init__(self, key: bytes):
    self.cipher = ChaCha20Poly1305(key)
    self.counter = 0

  def seal(self, data: bytes) -> bytes:
    frames = []
    for start in range(0, len(data), FRAME):
      chunk = data[start:start + FRAME]
      size = struct.pack('<H', len(chunk))
      frames.append(size + self.cipher.encrypt(struct.pack('<4xQ', self.counter), chunk, size))
      self.counter += 1
    return b''.join(frames)


class Opener:
  """The two-byte length bounds the buffer to one frame."""
  def __init__(self, key: bytes):
    self.cipher = ChaCha20Poly1305(key)
    self.counter = 0
    self.buffer = bytearray()

  def feed(self, data: bytes) -> bytes:
    self.buffer += data
    position, plain = 0, []
    while len(self.buffer) - position >= 2:
      size = bytes(self.buffer[position:position + 2])
      end = position + 2 + size[0] + (size[1] << 8) + TAG
      if len(self.buffer) < end:
        break
      try:
        plain.append(self.cipher.decrypt(struct.pack('<4xQ', self.counter), bytes(self.buffer[position + 2:end]), size))
      except InvalidTag:
        raise SecurityError('Encrypted frame did not verify') from None
      self.counter += 1
      position = end
    del self.buffer[:position]
    return b''.join(plain)
