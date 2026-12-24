"""The receiver's own identity and the phones that paired with it. One private file, kept for good."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import uuid

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from openpilot.starpilot.system.carplay_guidance.credentials import write_private

MAX_PHONES = 8              # a household's phones; the oldest makes room
MAX_FILE = 16 * 1024


class ReceiverStore:
  def __init__(self, path: Path):
    self.path = path
    self.phones: dict[str, str] = {}
    value = self._read()
    if value is None:
      self.key = Ed25519PrivateKey.generate()
      self.display_id, self.touch_id = str(uuid.uuid4()).upper(), uuid.uuid4().hex
      self._save()
    else:
      self.key, self.display_id, self.touch_id, self.phones = value
    self.public = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    digest = bytearray(hashlib.sha256(b'starpilot receiver' + self.public).digest())
    digest[0] = digest[0] & 0xFC | 0x02   # a locally administered, single-device address
    self.device_id = ':'.join(f'{value:02X}' for value in digest[:6])
    self.serial = digest[6:12].hex().upper()

  def _read(self):
    try:
      fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
      return None
    with os.fdopen(fd, 'rb') as stream:
      raw = stream.read(MAX_FILE + 1)
    try:
      value = json.loads(raw)
      phones = value['phones']
      if (len(raw) > MAX_FILE or not re.fullmatch('[0-9A-F-]{36}', value['displayId']) or not re.fullmatch('[0-9a-f]{32}', value['touchId']) or
          not isinstance(phones, dict) or any(len(bytes.fromhex(item)) != 32 for item in phones.values())):
        return None
      return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(value['privateKey'])), value['displayId'], value['touchId'], phones
    except (ValueError, KeyError, TypeError):
      # An unreadable identity cannot be repaired; phones pair again with the new one.
      return None

  def _save(self) -> None:
    self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    private = self.key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    write_private(self.path, json.dumps({'version': 1, 'privateKey': private.hex(), 'displayId': self.display_id, 'touchId': self.touch_id,
                                         'phones': self.phones}).encode())

  def phone_key(self, identifier: bytes) -> bytes | None:
    saved = self.phones.get(identifier.hex())
    return None if saved is None else bytes.fromhex(saved)

  def remember(self, identifier: bytes, public_key: bytes) -> None:
    self.phones.pop(identifier.hex(), None)
    while len(self.phones) >= MAX_PHONES:
      self.phones.pop(next(iter(self.phones)))
    self.phones[identifier.hex()] = public_key.hex()
    self._save()
