from dataclasses import dataclass, field
import json
import math
import struct

from openpilot.starpilot.saved_source import read_saved
from opendbc.car.tesla.preap.constants import HOST_RADAR_CONFIG

DOCUMENT_KEY = "TeslaPreAPRadarConfig"
MAX_BYTES = 1024
MODES = ("off", "front", "nosecone")
# Largest accepted lateral mounting offset (m), as NAP's settings (nap_content.py: -2..2). A saved value outside it is
# never clamped or guessed: the whole radar configuration is invalid (dashcam-only until repaired).
OFFSET_LIMIT = 2.0


def offset_float32(value):
  if isinstance(value, bool):
    raise ValueError("Invalid radar offset")
  value = struct.unpack("f", struct.pack("f", float(value)))[0]
  if not math.isfinite(value) or not -OFFSET_LIMIT <= value <= OFFSET_LIMIT:
    raise ValueError("Invalid radar offset")
  return value


@dataclass(frozen=True)
class RadarSettings:
  enabled: bool
  behind_nosecone: bool
  offset: float
  valid: bool
  sources: tuple = ()
  # NAP's NAPRadarUpsideDown: the radar is mounted upside down, so it reports left/right mirrored.
  upside_down: bool = False
  # BogPilot's TeslaRadarDonorType: which car the radar came from, sent to the radar as GTW_radarPosition in 0x2A9.
  donor_type: int = 0
  # NAP's NAPRadarEpasType: the donor car's steering rack, sent to the radar in 0x2A9.
  epas_type: int = 0
  # The donor car's VIN ("" = this car), from a private file, never a Params key; kept out of repr and logs.
  donor_vin: str = field(default="", repr=False)
  # A Read Radar VIN request waiting for the next start (needs the host radar config, safety-param bit 16).
  read_requested: bool = False
  # Ignore Radar Hardware Fault (BogPilot semantics), frozen at startup.
  ignore_hw_fail: bool = False


def host_radar_config(settings) -> bool:
  """Whether this start needs the host radar config (safety-param bit 16, 0x560): only for what the plain words cannot say, a
  Model X position, a nonzero EPAS type, a donor VIN, or a pending Read Radar VIN (the panda allows the read only then).
  Everything else keeps the plain words, so an existing working setup starts exactly as before."""
  return settings.donor_type == 2 or settings.epas_type != 0 or settings.donor_vin != "" or settings.read_requested


def radar_word(settings) -> int:
  """The safety param for a radar startup without the pedal: 2, plus 4 for donor type 1 (panda: 0x2A9 position 1), or 18
  with the host radar config, which then streams the position itself. The physical mounting (behind_nosecone) no longer
  selects the position, as in BogPilot, which hid that row."""
  if host_radar_config(settings):
    return 2 | HOST_RADAR_CONFIG
  return 6 if settings.donor_type == 1 else 2


def encode(mode, offset):
  if mode not in MODES:
    raise ValueError("Invalid radar mode")
  return json.dumps({"version": 1, "mode": mode, "offset": offset_float32(offset)},
                    sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


UPSIDE_DOWN_KEY = "NAPRadarUpsideDown"
DONOR_KEY = "TeslaPreAPRadarDonorType"
# BogPilot's TESLA_RADAR_DONOR_TYPES (the 0x2A9 radar position).
DONOR_TYPES = {0: "Model S pre-facelift", 1: "Model S facelift", 2: "Model X"}
EPAS_KEY = "TeslaPreAPRadarEpasType"
# NAP's donor EPAS types (the 0x2A9 EPAS type).
EPAS_TYPES = {0: "Bosch L538", 1: "Bosch L405", 2: "Mando FGR64", 3: "VGR66", 4: "VGR66 Gen3"}
IGNORE_HW_FAIL_KEY = "TeslaPreAPRadarIgnoreHwFail"
READ_VIN_KEY = "TeslaPreAPRadarReadVin"


def _read_choice(params, key, choices):
  """A small integer setting as (sources entry, value). Unset is 0; anything else outside the choices raises."""
  raw, readable = read_saved(params, key, 8)
  allowed = {str(value).encode(): value for value in choices}
  if not readable or (raw is not None and raw not in allowed):
    raise ValueError(f"Invalid {key}")
  return (key, raw), 0 if raw is None else allowed[raw]


def _read_flag(params, key):
  raw, readable = read_saved(params, key, 8)
  if not readable or raw not in (None, b"0", b"1"):
    raise ValueError(f"Invalid {key}")
  return (key, raw), raw == b"1"


def _read_donor(params):
  """Donor type, EPAS type, donor VIN, pending read and ignore-HW-fail as (sources, fields). The VIN file is not a Params
  key and stays out of the sources; an unreadable or malformed one raises."""
  from openpilot.starpilot.car.tesla.radar_donor_vin_store import read_donor_vin
  donor_source, donor = _read_choice(params, DONOR_KEY, DONOR_TYPES)
  epas_source, epas = _read_choice(params, EPAS_KEY, EPAS_TYPES)
  read_source, read_requested = _read_flag(params, READ_VIN_KEY)
  ignore_source, ignore = _read_flag(params, IGNORE_HW_FAIL_KEY)
  vin, vin_ok = read_donor_vin()
  if not vin_ok:
    raise ValueError("Invalid radar donor VIN")
  fields = {"donor_type": donor, "epas_type": epas, "donor_vin": vin, "read_requested": read_requested, "ignore_hw_fail": ignore}
  return (donor_source, epas_source, read_source, ignore_source), fields


def _read_upside_down(params):
  """NAPRadarUpsideDown as (sources entry, value). Unset is off; anything unreadable or not 0/1 raises, so the
  caller marks the whole radar configuration invalid instead of guessing an orientation."""
  raw, readable = read_saved(params, UPSIDE_DOWN_KEY, 8)
  if not readable or raw not in (None, b"0", b"1"):
    raise ValueError("Invalid radar orientation")
  return (UPSIDE_DOWN_KEY, raw), raw == b"1"


def read_radar_settings(params):
  sources = ()
  try:
    document, readable = read_saved(params, DOCUMENT_KEY, MAX_BYTES)
    sources = ((DOCUMENT_KEY, document),)
    if not readable:
      return RadarSettings(False, False, 0.0, False, sources)
    if document is not None:
      def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
          if key in result:
            raise ValueError("Duplicate radar configuration key")
          result[key] = value
        return result

      value = json.loads(document, object_pairs_hook=unique_pairs)
      if (not isinstance(value, dict) or set(value) != {"version", "mode", "offset"} or
          type(value["version"]) is not int or value["version"] != 1 or value["mode"] not in MODES or
          type(value["offset"]) not in (int, float)):
        raise ValueError("Invalid radar configuration")
      offset = offset_float32(value["offset"])
      if value["mode"] == "off":
        return RadarSettings(False, False, offset, True, sources)
      # The document has no orientation field; the NAP flag applies to it too (read only when the radar is used).
      source, upside_down = _read_upside_down(params)
      donor_sources, donor = _read_donor(params)
      sources += (source, *donor_sources)
      return RadarSettings(True, value["mode"] == "nosecone", offset, True, sources, upside_down, **donor)
    enabled, enabled_ok = read_saved(params, "NAPRadarEnabled", 8)
    mount, mount_ok = read_saved(params, "NAPRadarBehindNosecone", 8)
    sources += (("NAPRadarEnabled", enabled), ("NAPRadarBehindNosecone", mount))
    flags_valid = bool(enabled_ok and mount_ok and enabled in (None, b"0", b"1") and mount in (None, b"0", b"1"))
    if not flags_valid or (mount == b"1" and enabled != b"1"):
      return RadarSettings(False, False, 0.0, False, sources)
    if enabled != b"1":
      return RadarSettings(False, False, 0.0, True, sources)
    raw, offset_ok = read_saved(params, "NAPRadarOffset", 64)
    sources += (("NAPRadarOffset", raw),)
    offset = offset_float32(0.0 if raw is None else float(raw))
    if not offset_ok:
      return RadarSettings(True, mount == b"1", offset, False, sources)
    source, upside_down = _read_upside_down(params)
    donor_sources, donor = _read_donor(params)
    sources += (source, *donor_sources)
    return RadarSettings(True, mount == b"1", offset, True, sources, upside_down, **donor)
  except (OSError, TypeError, ValueError, OverflowError):
    return RadarSettings(False, False, 0.0, False, sources)
