"""Parked Redneck Cruise preference for classic Hyundai ESCC and conventional cruise."""

from dataclasses import replace

from opendbc.car.hyundai import escc
from opendbc.car.hyundai.software_cruise import eligible, selected
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.vehicle_selection import read_selection

KEY = 'RedneckCruise'


def slc_configurable(cp, params):
  return eligible(cp) and (selected(cp) or (params is not None and read_saved(params, KEY, 8) == (b'1', True)))


def capability(owner):
  cp = owner.vehicle_params()
  selection = read_selection(owner.params)
  if not selection.readable or not selection.valid:
    return None
  if escc.eligible(cp):
    return str(cp.carFingerprint), str(cp.brand), selection.raw, "escc"
  return (str(cp.carFingerprint), str(cp.brand), selection.raw) if eligible(cp) else None


def apply(owner, request):
  if not request.confirmation or request.value not in ('Off', 'On') or request.dependencies:
    return False

  def authorized():
    return bool(
      owner.authority('parked_preferences')
      and request.capability is not None
      and request.capability == capability(owner)
      and request.vehicle_fingerprint == owner.vehicle_fingerprint()
      and request.expected in (None, b'0', b'1')
    )

  return commit_exact(
    owner.params,
    key=KEY,
    max_bytes=8,
    expected=request.expected,
    raw=b'1' if request.value == 'On' else b'0',
    authorized=authorized,
    temp_prefix='.redneck-cruise-',
  ).verified


def rows(owner, parked):
  identity = capability(owner)
  if identity is None:
    return ()
  description = ("Use the ESCC radar harness with Alpha Long after restart. Requires the module on the radar bus. "
                 "Without it, cruise stays factory." if identity[-1] == "escc" else
                 "Adjusts factory cruise speed using Resume and Set. Applies after the next startup.")
  row = owner._bool_row(KEY, "Redneck Cruise", parked and owner.authority("parked_preferences"), description)
  return (replace(row, available=row.available and owner._readable(KEY), capability=identity),)
