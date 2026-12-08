"""One startup record of the pedal calibration as read and as loaded (pre-AP Model S only; diagnostics, no decisions).

Logged with cloudlog at ERROR level, like car_helpers' "fingerprinted" record: logmessaged then publishes it on both
logMessage (rlog) and errorLogMessage (rlog and qlog), so the first log of every drive shows it.
"""
from opendbc.car import structs
from opendbc.car.tesla.values import CAR
from opendbc.car.tesla.preap.pedal_contract import D, M1, float32
from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.car.tesla.pedal_preferences import KEYS
from openpilot.starpilot.saved_source import read_saved

EVENT = 'tesla_preap_pedal_calibration'


def _as_read(params, name):
  value, readable = read_saved(params, name, 64)
  if not readable:
    return '<unreadable>'
  return None if value is None else value.decode('utf-8', 'backslashreplace')


def _coast_zero(saved):
  try:
    factor, zero = float32(float(saved['NAPPedalCalibFactor'])), float32(float(saved['NAPPedalCalibZero']))
    return float(float32(zero - 1.0 / factor))
  except (TypeError, ValueError, OverflowError, ZeroDivisionError):
    return None


def dashcam_reason(cp, settings, radar):
  """Why startup refused this car (diagnostics and the settings screen only; nothing decides on it)."""
  if settings is not None and not settings.valid:
    return settings.reason
  if radar is not None and not radar.valid:
    return 'radar_settings_invalid'
  if cp.fingerprintSource == structs.CarParams.FingerprintSource.fixed:
    return 'fixed_vehicle_selection'
  return 'not_admitted'


def record(cp, settings, radar, loaded, params):
  """The record for this car, or None for any other car. `loaded` is the calibration pedal_startup.install returned."""
  if cp.brand != 'tesla' or cp.carFingerprint != CAR.TESLA_MODEL_S_PREAP:
    return None
  saved = {name: _as_read(params, name) for name in KEYS}
  if loaded is not None:
    mode, reason = 'pedal_active', ''
  elif cp.dashcamOnly:
    mode, reason = 'dashcam_only', dashcam_reason(cp, settings, radar)
  else:
    mode, reason = 'stock_cruise', ''
  coast = float(loaded.zero) if loaded is not None else _coast_zero(saved)
  return {
    'mode': mode,
    'reason': reason,
    'saved': saved,
    'coast_zero': coast,
    'coast_zero_raw': None if coast is None else round((coast - D) / M1),
    'loaded': None if loaded is None else {'factor': float(loaded.factor), 'zero': float(loaded.zero), 'bus': int(loaded.bus)},
    'pedal_enabled': None if settings is None else bool(settings.enabled),
    'pedal_valid': None if settings is None else bool(settings.valid),
    'radar_valid': None if radar is None else bool(radar.valid),
    'radar_upside_down': None if radar is None else bool(getattr(radar, 'upside_down', False)),
    'radar_donor_type': None if radar is None else int(getattr(radar, 'donor_type', 0)),
    'radar_epas_type': None if radar is None else int(getattr(radar, 'epas_type', 0)),
    'radar_donor_vin_set': None if radar is None else bool(getattr(radar, 'donor_vin', '')),
    'radar_ignore_hw_fail': None if radar is None else bool(getattr(radar, 'ignore_hw_fail', False)),
    'safety_model': str(cp.safetyConfigs[0].safetyModel) if len(cp.safetyConfigs) else None,
    'safety_param': int(cp.safetyConfigs[0].safetyParam) if len(cp.safetyConfigs) else None,
  }


def log_startup(cp, settings, radar, loaded, params):
  try:
    fields = record(cp, settings, radar, loaded, params)
    if fields is not None:
      cloudlog.event(EVENT, error=True, **fields)
  except Exception:
    pass  # A diagnostic record can never stop startup.
