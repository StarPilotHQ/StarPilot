"""One-time startup migration for the Nate-testing Corolla's saved follow settings."""
import hashlib
import json
from pathlib import Path

from openpilot.starpilot.longitudinal.profile_preferences import read_profile_health
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.software.update_sources import GITHUB, official_origin

DEVICE_HASH = "3add3ba8efc746696a0e6fcf3c2d91b9bee4008f39dc51f5d726892ee88982bd"
PRESET = Path(__file__).with_name("presets") / "wider-following.json"
ORIGINAL = {"RelaxedFollow": 0.5, "RelaxedFollowHigh": 3.0, "StandardFollow": 1.45, "StandardFollowHigh": 1.2}


def enroll(params, origin: str, channel: str, storage: Path) -> None:
  if channel != "Nate-testing" or official_origin(origin) != official_origin(GITHUB):
    return
  device, readable = read_saved(params, "DongleId", 64)
  if not readable or not device or hashlib.sha256(device).hexdigest() != DEVICE_HASH:
    return
  marker = storage / "wider-following-v1"
  if marker.exists() or marker.is_symlink():
    return

  health = read_profile_health(params)
  if not health.master_on or not health.dependencies_valid or (health.document and health.document["enabled"]):
    return
  if any(health.number(key) != 0.5 for key in ("AggressiveFollow", "AggressiveFollowHigh")):
    return
  target = json.loads(PRESET.read_text())
  if target != {"RelaxedFollow": 2.6, "RelaxedFollowHigh": 3.0, "StandardFollow": 1.9, "StandardFollowHigh": 1.9}:
    raise ValueError("Unexpected wider following preset")

  # Only accept the recorded settings or a prefix of our own interrupted writes.
  current = {key: health.number(key) for key in ORIGINAL}
  pending = storage / "wider-following-v1.pending"
  if pending.is_symlink() or (current != ORIGINAL and not pending.is_file()):
    return
  expected = ORIGINAL.copy()
  for key in ORIGINAL:
    if current == expected:
      break
    expected[key] = target[key]
  if current != expected:
    return

  storage.mkdir(parents=True, exist_ok=True)
  pending.touch()
  for key, old in current.items():
    if old != target[key]:
      params.put(key, target[key], block=True)
      if read_profile_health(params).number(key) != target[key]:
        raise OSError(f"Failed to verify {key}")
  pending.replace(marker)
