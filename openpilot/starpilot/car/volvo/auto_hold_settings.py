"""Parked preference for the Volvo V40 Auto Brake Hold (OFF by default): stopped in D with ACC on (standby) and the foot on the
brake for 0.4 s, OP presses Set for the driver once per stop so the car's own brake hold latches, as the driver's own Set at
0 km/h with the brake on does. Leaving the hold is the car's: the gas (OP's own Cancel follows within 0.2 s) or a tap of the
brake. It comes back only after the car has moved above 1.5 km/h, so tapping the brake out of it never latches it again at
the same stop (handoff 0.48/0.50).

Its own flag file (CarControllerParams.C1_AUTO_HOLD_FLAG), a standalone toggle next to the Alpha Longitudinal core (handoff
0.61): volvo_c1.h allows the Set only with the brake-test permission, which Alpha Longitudinal on the V40 always has. On only
while parked, Off always."""

import os

from opendbc.car.volvo.values import CAR, CarControllerParams, VolvoSafetyFlags
from openpilot.starpilot.ui.feature_settings_state import FeatureRow
from openpilot.starpilot.vehicle_selection import read_selection

KEY = 'VolvoC1AutoHold'
LABEL = 'Auto Brake Hold (alpha)'
# Handoff 0.70: the car's own hold limit (route a4: 251.4 s) and the 200 s warning in the text. The gate is the brake light at
# 0 km/h (any pedal press), not a pressure threshold
DESCRIPTION = ("Automatically holds the brake at 0 km/h in D after 0.4 s with your foot on the brake (requires ACC main " +
               "switch on). Releases on gas or brake tap. Volvo hardware max hold is ~4 min (240-250 s); a warning alert " +
               "sounds at 200 s.")
FLAG = CarControllerParams.C1_AUTO_HOLD_FLAG


def enabled(path: str = FLAG) -> bool:
  try:
    return os.path.isfile(path)
  except OSError:
    return False


def capability(owner):
  """The V40 with Alpha Longitudinal (which carries the panda's brake-test permission the Set needs)."""
  cp = owner.vehicle_params()
  if cp is None or cp.brand != 'volvo' or cp.carFingerprint != CAR.VOLVO_V40 or not cp.openpilotLongitudinalControl:
    return None
  if not any(cfg.safetyParam & VolvoSafetyFlags.C1_BRAKE_TEST for cfg in cp.safetyConfigs):
    return None
  selection = read_selection(owner.params)
  return (str(cp.carFingerprint), str(cp.brand), selection.raw) if selection.readable and selection.valid else None


def row(owner, parked: bool, cap) -> FeatureRow:
  on = enabled()
  # Off is always allowed; On only while parked
  allowed = on or (parked and owner.authority('parked_preferences'))
  reason = DESCRIPTION if allowed else 'Can be turned on only while parked'
  return FeatureRow(KEY, LABEL, 'On' if on else 'Off', b'1' if on else b'0', ('Off', 'On'), available=allowed,
                    default_value='Off', capability=cap, reason=reason)


def apply(owner, request, path: str = FLAG) -> bool:
  if not request.confirmation or request.value not in ('Off', 'On') or request.dependencies:
    return False
  turning_on = request.value == 'On'
  if (request.capability is None or request.capability != capability(owner) or
      request.vehicle_fingerprint != owner.vehicle_fingerprint() or
      request.expected not in (None, b'0', b'1') or (request.expected is not None and request.expected != (b'1' if enabled(path) else b'0'))):
    return False
  if turning_on and not owner.authority('parked_preferences'):
    return False
  try:
    if turning_on:
      with open(path, 'a'):
        pass
    else:
      try:
        os.remove(path)
      except FileNotFoundError:
        pass
  except OSError:
    return False
  return enabled(path) == turning_on
