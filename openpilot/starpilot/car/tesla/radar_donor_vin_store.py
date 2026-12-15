"""The Tesla pre-AP radar donor VIN, kept outside openpilot Params.

A VIN is personal data, so it is not a Params key: Params are copied into initData and the logs, settings dumps and backups.
It lives in one private file under the StarPilot storage root (directory 0700, file 0600, exactly 17 bytes). Nothing here
logs or returns the VIN anywhere but to the caller.
"""
import os
from pathlib import Path
import stat

from opendbc.car.tesla.preap.radar_donor import VIN_LEN, normalize_radar_donor_vin
from openpilot.starpilot.storage import starpilot_storage_root


def donor_vin_path() -> Path:
  return starpilot_storage_root() / "tesla" / "radar_donor_vin"


def read_donor_vin(path: Path | None = None) -> tuple[str, bool]:
  """(VIN, readable). No file is ("", True). A file that is not private, not regular or not a VIN is ("", False)."""
  path = donor_vin_path() if path is None else path
  descriptor = None
  try:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid() or info.st_size != VIN_LEN:
      return "", False
    raw = os.read(descriptor, VIN_LEN + 1)
    vin = normalize_radar_donor_vin(raw)
    return (vin, True) if vin.encode() == raw else ("", False)
  except FileNotFoundError:
    return "", True
  except (OSError, UnicodeError):
    return "", False
  finally:
    if descriptor is not None:
      os.close(descriptor)


def write_donor_vin(vin: str, path: Path | None = None) -> None:
  """Replace the donor VIN atomically; "" removes it. Raises ValueError for anything but a 17-character VIN."""
  path = donor_vin_path() if path is None else path
  if vin == "":
    path.unlink(missing_ok=True)
    return
  if type(vin) is not str or normalize_radar_donor_vin(vin) != vin:
    raise ValueError("Invalid donor VIN")
  path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
  os.chmod(path.parent, 0o700)
  temporary = path.with_name(path.name + ".tmp")
  temporary.unlink(missing_ok=True)
  descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
  try:
    os.write(descriptor, vin.encode("ascii"))
    os.fsync(descriptor)
  finally:
    os.close(descriptor)
  os.replace(temporary, path)
  directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
  try:
    os.fsync(directory)
  finally:
    os.close(directory)
