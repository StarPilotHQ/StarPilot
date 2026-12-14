"""Whether the saved Alpha Longitudinal switch leaves StarPilot without speed control.

The car setup Galaxy reads comes from the last drive or, while parked, from what the car could do, so it does not
follow the saved switch until the next drive. These helpers say when the switch decides speed control and give copies
of the car setup with StarPilot speed control off or on, so settings pages can show what the switch blocks.
"""
from functools import lru_cache

from openpilot.starpilot.saved_source import read_saved


@lru_cache(maxsize=32)
def _switch_dependent(platform: str) -> bool:
  """True when this car model gets StarPilot speed control only with Alpha Longitudinal on."""
  try:
    from opendbc.car import gen_empty_fingerprint
    from opendbc.car.car_helpers import interfaces
    interface = interfaces[platform]
    off = interface.get_params(platform, gen_empty_fingerprint(), [], False, False, False)
    on = interface.get_params(platform, gen_empty_fingerprint(), [], True, False, False)
    return bool(on.openpilotLongitudinalControl and not off.openpilotLongitudinalControl)
  except Exception:  # unknown model or interface error: show settings as before
    return False


def alpha_long_switch_off(params, cp, *, switch_offered=False) -> bool:
  """True when the car needs Alpha Longitudinal for StarPilot speed control and the switch is saved Off."""
  try:
    if cp is None or not getattr(cp, "alphaLongitudinalAvailable", False) or not getattr(cp, "carFingerprint", ""):
      return False
    # Other platforms opt in only through Galaxy's existing vehicle/build capability check.
    if not switch_offered and getattr(cp, "brand", "") != "tesla":
      return False
    if getattr(cp, "notCar", False) or getattr(cp, "passive", False) or getattr(cp, "dashcamOnly", False):
      return False
    release, release_readable = read_saved(params, "IsReleaseBranch", 8)
    if not release_readable or release not in (None, b"0", b"1"):
      return False
    if release == b"1" and not (switch_offered and cp.brand == "ford"):
      return False
    raw, readable = read_saved(params, "AlphaLongitudinalEnabled", 8)
    if not readable or raw not in (None, b"0"):
      return False
    return _switch_dependent(str(cp.carFingerprint))
  except (AttributeError, OSError, TypeError, ValueError):
    return False


def with_longitudinal(cp, enabled: bool):
  """A copy of the car setup with StarPilot speed control set, or None when it cannot be copied."""
  try:
    builder = cp.as_builder()
    builder.openpilotLongitudinalControl = bool(enabled)
    return builder.as_reader()
  except Exception:
    return None
