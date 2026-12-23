"""Remember vehicles whose port has supplied a real stop-lamp observation."""

from hashlib import sha256
import re

from openpilot.starpilot.saved_source import read_saved

KEY = "BrakeLightVehicles"
MAX_VEHICLES = 32
IDENTITY = re.compile(rb"[0-9a-f]{64}")


def _identity(cp) -> bytes | None:
  fingerprint = getattr(cp, "carFingerprint", "")
  if not fingerprint or getattr(cp, "notCar", False):
    return None
  # A model fingerprint can be shared by different trims. Do not store raw VINs.
  vin = getattr(cp, "carVin", "")
  if not vin or vin == "0" * 17:
    vin = ""
  return sha256(f"{fingerprint}\0{vin}".encode()).hexdigest().encode()


def _known(params) -> list[bytes] | None:
  raw, readable = read_saved(params, KEY, 65 * MAX_VEHICLES)
  return (raw or b"").splitlines() if readable else None


def valid_saved(raw: bytes) -> bool:
  lines = raw.split(b"\n")
  return 0 < len(lines) <= MAX_VEHICLES and all(IDENTITY.fullmatch(line) for line in lines)


def detected_vehicle(params, cp) -> bytes | None:
  identity = _identity(cp)
  return identity if identity and identity in (_known(params) or ()) else None


def pending_update(params, cp) -> bytes | None:
  """Prepare at startup. Only queue the write after the first fresh sample."""
  identity = _identity(cp)
  if not identity:
    return None
  known = _known(params)
  if known is None or identity in known:
    return None
  return b"\n".join([identity, *known[:MAX_VEHICLES - 1]])
