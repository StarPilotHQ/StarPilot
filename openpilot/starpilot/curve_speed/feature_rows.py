from dataclasses import replace

from openpilot.starpilot.curve_speed.extra_prefs import (
  COMFORT_CHOICES,
  COMFORT_KEY,
  DEFAULT_COMFORT,
  MAP_AHEAD_KEY,
  SLIPPERY_KEY,
  read_extra_prefs,
  write_extra_prefs,
)


def curve_extra_rows(params, row_cls, *, allowed: bool) -> list:
  extra = read_extra_prefs(params)
  unavailable = "Unavailable with the current vehicle or feature settings"
  return [
    row_cls(
      COMFORT_KEY, "Cornering Comfort",
      extra.prefs.comfort if extra.valid else "Invalid saved value",
      extra.raw,
      COMFORT_CHOICES if extra.valid else (),
      available=allowed and extra.readable,
      repair_value=DEFAULT_COMFORT if extra.readable and not extra.valid else "",
      default_value=DEFAULT_COMFORT,
      reason=("Saved preference unreadable or too large" if not extra.readable else
              "Invalid saved value; select Normal to repair" if not extra.valid else
              "Scales target cornering force for Curve Speed Controller and Gentle Curve Slowdown"
              if allowed else unavailable),
    ),
    row_cls(
      SLIPPERY_KEY, "Slippery Road Slowdown",
      ("On" if extra.prefs.slippery else "Off") if extra.valid else "Invalid saved value",
      extra.raw,
      ("Off", "On") if extra.valid else (),
      available=allowed and extra.readable,
      repair_value="On" if extra.readable and not extra.valid else "",
      default_value="On",
      reason=("Saved preference unreadable or too large" if not extra.readable else
              "Invalid saved value; select On to repair" if not extra.valid else
              "Reduces cornering speed after ABS/ESC activity or in Ford Slippery and Deep Conditions drive modes"
              if allowed else unavailable),
    ),
    row_cls(
      MAP_AHEAD_KEY, "Map-Ahead Curve Preview",
      ("On" if extra.prefs.map_ahead else "Off") if extra.valid else "Invalid saved value",
      extra.raw,
      ("Off", "On") if extra.valid else (),
      available=allowed and extra.readable,
      repair_value="On" if extra.readable and not extra.valid else "",
      default_value="On",
      reason=("Saved preference unreadable or too large" if not extra.readable else
              "Invalid saved value; select On to repair" if not extra.valid else
              "Uses active navigation routes and offline map advisories to slow early for blind curves"
              if allowed else unavailable),
    ),
  ]


def curve_pretrain_row(row_cls, learning, *, parked: bool, allowed: bool, vehicle_fingerprint: str | None):
  return row_cls(
    "curve_pretrain", "Learn from Recent Drives", "", learning.sources[0][1],
    available=parked and allowed and learning.pretrainable,
    reason=("Scans recent closed drive logs for manual cornering without a lead vehicle"
            if parked and allowed and learning.pretrainable else
            "Invalid saved learning; reset before pre-training" if not learning.valid else
            "Park to pre-train from recent drives" if not parked else
            "Saved learning is currently in use"),
    vehicle_fingerprint=vehicle_fingerprint, dependencies=learning.sources,
  )


def apply_curve_extra(owner, request) -> bool:
  if (not request.vehicle_fingerprint or request.related_source is not None or
      request.display_unit or request.direction or request.dependencies):
    return False

  def authorized_extra() -> bool:
    return owner.vehicle_fingerprint() == request.vehicle_fingerprint and owner.authority("long")

  if not authorized_extra():
    return False
  extra = read_extra_prefs(owner.params)
  if not extra.readable or extra.raw != request.expected:
    return False
  key = request.key
  if key == COMFORT_KEY:
    if request.value not in COMFORT_CHOICES:
      return False
    updated = replace(extra.prefs, comfort=request.value)
  elif key == SLIPPERY_KEY:
    if request.value not in ("Off", "On"):
      return False
    updated = replace(extra.prefs, slippery=request.value == "On")
  elif key == MAP_AHEAD_KEY:
    if request.value not in ("Off", "On"):
      return False
    updated = replace(extra.prefs, map_ahead=request.value == "On")
  else:
    return False
  return write_extra_prefs(owner.params, updated, expected=request.expected, authorized=authorized_extra)
