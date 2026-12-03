"""Parked SLC preference for supported Hyundai factory ACC profiles."""

from dataclasses import replace

from opendbc.car.hyundai.canfd_stock_aol import stock_slc_eligible as eligible, stock_slc_selected as selected
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.vehicle_selection import read_selection

KEY = 'SLCCruiseAdjustments'


def slc_configurable(cp, params):
  return eligible(cp) and (selected(cp) or (params is not None and read_saved(params, KEY, 8) == (b'1', True)))


def capability(owner):
  cp = owner.vehicle_params()
  selection = read_selection(owner.params)
  return (str(cp.carFingerprint), str(cp.brand), selection.raw) if eligible(cp) and selection.readable and selection.valid else None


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
    temp_prefix='.slc-cruise-adjustments-',
  ).verified


def rows(owner, parked):
  identity = capability(owner)
  if identity is None:
    return ()
  row = owner._bool_row(KEY, "SLC Cruise Adjustments", parked and owner.authority("parked_preferences"),
                        "Use Adopt Speed Limit to change the factory ACC set speed. Applies after the next startup.")
  return (replace(row, available=row.available and owner._readable(KEY), capability=identity),)
