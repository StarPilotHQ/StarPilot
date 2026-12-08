from dataclasses import dataclass
import json
import math
import struct

from openpilot.starpilot.saved_source import read_saved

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


def radar_word(settings) -> int:
  """The safety param for a radar startup without the pedal: 2, plus 4 for donor type 1 (panda: 0x2A9 position 1).
  The physical mounting (behind_nosecone) no longer selects the position, as in BogPilot, which hid that row."""
  return 6 if settings.donor_type == 1 else 2


def encode(mode, offset):
  if mode not in MODES:
    raise ValueError("Invalid radar mode")
  return json.dumps({"version": 1, "mode": mode, "offset": offset_float32(offset)},
                    sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


UPSIDE_DOWN_KEY = "NAPRadarUpsideDown"
DONOR_KEY = "TeslaPreAPRadarDonorType"
# BogPilot's TESLA_RADAR_DONOR_TYPES. Model X (2) needs a panda that accepts a position-2 param: not offered yet.
DONOR_TYPES = {0: "Model S pre-facelift", 1: "Model S facelift"}


def _read_donor(params):
  """TeslaPreAPRadarDonorType as (sources entry, value). Unset is 0 (BogPilot's default); anything else raises."""
  raw, readable = read_saved(params, DONOR_KEY, 8)
  if not readable or raw not in (None, b"0", b"1"):
    raise ValueError("Invalid radar donor type")
  return (DONOR_KEY, raw), 1 if raw == b"1" else 0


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
      donor_source, donor = _read_donor(params)
      sources += (source, donor_source)
      return RadarSettings(True, value["mode"] == "nosecone", offset, True, sources, upside_down, donor)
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
    donor_source, donor = _read_donor(params)
    sources += (source, donor_source)
    return RadarSettings(True, mount == b"1", offset, True, sources, upside_down, donor)
  except (OSError, TypeError, ValueError, OverflowError):
    return RadarSettings(False, False, 0.0, False, sources)
