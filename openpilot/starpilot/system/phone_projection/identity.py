from __future__ import annotations

import hashlib
import json
import os
import socket
import uuid
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from openpilot.starpilot.system.phone_projection.bluez import IAP2_UUID


class AirPlayIdentity:
  """Our own Ed25519 receiver identity (not the Apple accessory key), kept across runs."""

  def __init__(self, path: Path):
    try:
      saved = json.loads(path.read_text())
      self.private = ed25519.Ed25519PrivateKey.from_private_bytes(bytes.fromhex(saved["private"]))
      self.pairing_id = saved["pairing_id"]
    except (OSError, ValueError, KeyError):
      self.private = ed25519.Ed25519PrivateKey.generate()
      self.pairing_id = str(uuid.uuid4()).upper()
      raw = self.private.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
      path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
      fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
      with os.fdopen(fd, "w") as f:
        json.dump({"private": raw.hex(), "pairing_id": self.pairing_id}, f)
    self.public = self.private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)

  @property
  def device_id(self) -> str:
    digest = bytearray(hashlib.sha256(self.public).digest()[:6])
    digest[0] = (digest[0] & 0xFC) | 0x02
    return ":".join(f"{b:02X}" for b in digest)


def iap2_socket(address: str, timeout: float = 15.0) -> socket.socket:
  from openpilot.starpilot.system.starport.sdp import SDP_PSM, build_request, parse_response, rfcomm_channel
  sdp = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)
  sdp.settimeout(timeout)
  try:
    sdp.connect((address, SDP_PSM))
    collected, continuation = bytearray(), b""
    for _ in range(8):
      sdp.send(build_request(continuation, service=uuid.UUID(IAP2_UUID)))
      attributes, continuation = parse_response(sdp.recv(4096))
      collected += attributes
      if not continuation:
        break
  finally:
    sdp.close()
  channel = rfcomm_channel(bytes(collected))
  if channel is None:
    raise OSError("The iPhone does not offer CarPlay over Bluetooth")
  sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
  sock.settimeout(timeout)
  sock.connect((address, channel))
  sock.settimeout(None)
  return sock
