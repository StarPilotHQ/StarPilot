"""Tesla pre-AP Model S settings (Vehicle Settings): startup status, pedal interceptor, radar retrofit.

Parked hardware setup, applied after the next startup. Every row writes only the params the port already reads at
startup (`pedal_preferences.read_pedal_settings`, `radar_settings.read_radar_settings`, `preap_adaptive`); nothing is
read live by a controller. Shown for this car whatever the last startup decided (dashcam-only, fixed vehicle selection,
stock or pedal profile), so a refused setup can be repaired on the device.
"""
from opendbc.car.tesla.values import CAR
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.car.tesla.radar_settings import (DOCUMENT_KEY, MAX_BYTES, OFFSET_LIMIT, UPSIDE_DOWN_KEY, encode,
                                                         read_radar_settings)
from openpilot.starpilot.car.tesla.pedal_preferences import check_calibration, read_pedal_settings
from openpilot.starpilot.car.tesla.pedal_presence import SEEN_LAST, SEEN_NOW, decode_last
from openpilot.starpilot.car.tesla.pedal_capture import ARMED, STATUS as CAPTURE_STATUS
from openpilot.starpilot.ui.feature_settings_state import SettingLevel, FeatureRow

ENABLED, DONE, BUS, FACTOR, ZERO, ADAPTIVE = ("NAPPedalEnabled", "NAPPedalCalibDone", "NAPPedalCanBus",
                                              "NAPPedalCalibFactor", "NAPPedalCalibZero", "NAPAdaptiveAccel")
CALIBRATION, MEASURE = "preap_pedal:calibration", "preap_pedal:measure"
STATUS, PEDAL_SEEN = "preap:status", "preap:pedal_seen"
NOT_SET = "Not set"
# The calibration values are never typed or chosen here: as in both references, they are written only from a
# measurement of this pedal (pedal_capture.py, BogPilot's driver-press capture). The calibration row shows the saved
# values and can only clear them ("Not set"); the measure row arms or cancels the capture.
KEYS = frozenset(("preap_radar:mode", "preap_radar:offset", UPSIDE_DOWN_KEY, ENABLED, BUS, CALIBRATION, MEASURE, ADAPTIVE))
# Written only from the device screen, never through the Galaxy network UI (NAP sunnylink write_policy.py: "Local UI
# remains the only writer for hardware/calibration"). Galaxy shows them read-only and refuses them on confirm.
DEVICE_ONLY = frozenset(("preap_radar:mode", "preap_radar:offset", UPSIDE_DOWN_KEY, ENABLED, BUS, CALIBRATION, MEASURE,
                         ADAPTIVE))
DEVICE_ONLY_REASON = "Change this on the device screen. Pedal and radar hardware setup is device-only (as NAP)."
REASONS = {
  "fixed_vehicle_selection": "Vehicle Selection is set to a fixed car. Set it to Auto: this car must be identified "
                             "from its CAN traffic.",
  "radar_settings_invalid": "The saved radar settings are invalid. Repair them below.",
  "not_admitted": "This setup was not accepted. The startup log record tesla_preap_pedal_calibration has details.",
}
PEDAL_REASON = "The pedal is on but its saved calibration is not usable. Measure the pedal below or turn the pedal off."
APPLIES = "Parked hardware setup. Applies after restart."


def capability(cp):
  try:
    if cp is None or cp.brand != "tesla" or cp.carFingerprint != CAR.TESLA_MODEL_S_PREAP or cp.notCar:
      return None
    return (str(cp.carFingerprint), str(cp.fingerprintSource), bool(cp.dashcamOnly), bool(cp.passive), int(cp.flags),
            int(cp.alternativeExperience), tuple((str(s.safetyModel), int(s.safetyParam)) for s in cp.safetyConfigs))
  except (AttributeError, TypeError, ValueError, OverflowError):
    return None


def _number(raw, default):
  try:
    return float(raw) if raw is not None else default
  except (TypeError, ValueError):
    return None


def _label(factor_raw, zero_raw):
  factor, zero = _number(factor_raw, 1.0), _number(zero_raw, 0.0)
  if factor is None or zero is None:
    return None
  return f"Factor {factor:.4f} / zero {zero:.4f}"


MEASURE_HELP = ("Car on, in Park, stopped, feet off the pedals. Start, wait about 2 s, then press the accelerator slowly to the "
                "floor and let go. Listen only: nothing is sent to the car. Saved values are used from the next start.")
STAGE_TEXT = {"coast": "Measuring: keep your feet off the pedals", "coast_ok": "Now press the accelerator slowly to the floor",
              "saved": "Saved", "failed": "Failed", "": "Not running"}


def _capture_status(raw):
  import json
  try:
    value = json.loads(raw) if raw is not None else None
    if isinstance(value, dict) and value.get("version") == 1 and value.get("stage") in STAGE_TEXT:
      return value["stage"], str(value.get("message", ""))[:300]
  except (TypeError, ValueError, UnicodeDecodeError):
    pass
  return "", ""


class PreAPRadarFeature:
  """The whole pre-AP section (name kept: the radar rows were its first rows)."""
  def __init__(self, owner):
    self.owner = owner

  def _saved(self, key, limit=64):
    return read_saved(self.owner.params, key, limit)

  # ---------- rows
  def rows(self):
    owner = self.owner
    cp = owner.vehicle_params()
    capable = capability(cp)
    if capable is None:
      return []
    allowed = owner.authority("parked_preferences")
    common = dict(capability=capable, vehicle_fingerprint=owner.vehicle_fingerprint())
    radar = read_radar_settings(owner.params)
    pedal = read_pedal_settings(owner.params)
    rows = [self._status_row(cp, pedal, radar, common), self._seen_row(common)]
    rows += self._radar_rows(radar, allowed, common)
    rows += self._pedal_rows(allowed, common)
    return rows

  def _status_row(self, cp, pedal, radar, common):
    from openpilot.starpilot.car.tesla.pedal_calibration_log import dashcam_reason
    if cp.dashcamOnly:
      value = "Dashcam only"
      code = dashcam_reason(cp, pedal, radar)
      reason = REASONS.get(code, PEDAL_REASON if not pedal.valid else REASONS["not_admitted"])
    elif len(cp.safetyConfigs) and int(cp.safetyConfigs[0].safetyParam) in (1, 3, 7):
      value, reason = "Pedal cruise", "openpilot steers and drives the pedal interceptor."
    else:
      value, reason = "Steering, stock cruise", "openpilot steers; speed stays with the car's own cruise."
    return FeatureRow(STATUS, "Last startup", value, reason=reason, **common)

  def _seen_row(self, common):
    now, now_ok = self._saved(SEEN_NOW, 8)
    last, last_ok = self._saved(SEEN_LAST, 64)
    if now_ok and now in (b"0", b"2"):
      value = f"Seen on bus {now.decode()}"
    elif last_ok and decode_last(last) is not None:
      value = f"Not seen yet this start (last seen on bus {decode_last(last)})"
    else:
      value = "Not seen"
    return FeatureRow(PEDAL_SEEN, "Pedal interceptor", value,
                      reason="0x552 feedback seen on the CAN bus while the car is on. Display only.", **common)

  def _radar_rows(self, saved, allowed, common):
    source = dict(saved.sources).get(DOCUMENT_KEY)
    mode = "Behind nosecone" if saved.behind_nosecone else "Front" if saved.enabled else "Off"
    rows = [FeatureRow("preap_radar:mode", "Hardware radar", mode if saved.valid else "Invalid saved configuration", source,
                       choices=("Off", "Front", "Behind nosecone") if saved.valid else (),
                       repair_value="" if saved.valid else "Off", available=allowed,
                       dependencies=saved.sources, reason=APPLIES, level=SettingLevel.ADVANCED, **common),
            FeatureRow("preap_radar:offset", "Radar lateral offset", str(saved.offset) if saved.valid else "Invalid saved configuration",
                       source, step=0.05 if saved.valid else 0.0, minimum=-OFFSET_LIMIT, maximum=OFFSET_LIMIT, unit="m",
                       repair_value="" if saved.valid else "0.0", available=allowed,
                       dependencies=saved.sources, reason=APPLIES + " At most 2 m either way.", level=SettingLevel.ADVANCED, **common)]
    raw, readable = self._saved(UPSIDE_DOWN_KEY, 8)
    valid = readable and raw in (None, b"0", b"1")
    rows.append(FeatureRow(UPSIDE_DOWN_KEY, "Radar mounted upside down",
                           ("On" if raw == b"1" else "Off") if valid else "Invalid saved choice", raw,
                           choices=("Off", "On") if valid else (), repair_value="" if valid else "Off",
                           available=allowed, reason=APPLIES + " Mirrors radar left/right (NAP).", level=SettingLevel.ADVANCED, **common))
    return rows

  def _pedal_rows(self, allowed, common):
    raw = {key: self._saved(key) for key in (ENABLED, DONE, BUS, FACTOR, ZERO, ADAPTIVE)}
    if not all(ok for _, ok in raw.values()):
      return [FeatureRow(ENABLED, "Pedal interceptor", "Unreadable saved settings", reason=APPLIES, **common)]
    value = {key: v for key, (v, _) in raw.items()}
    deps = tuple((key, value[key]) for key in (ENABLED, DONE, BUS, FACTOR, ZERO))
    try:
      calibration, _ = check_calibration(value[DONE], value[BUS], value[FACTOR], value[ZERO])
    except (TypeError, ValueError, OverflowError):
      calibration = None
    rows = []
    enabled = value[ENABLED]
    if enabled in (None, b"0", b"1"):
      on = enabled == b"1"
      choices = ("Off", "On") if calibration is not None else ("Off",)
      label = "On" if on else "Off"
      rows.append(FeatureRow(ENABLED, "Pedal interceptor", label if on or calibration is not None else "Off (set a calibration first)",
                             enabled, choices=choices if label in choices else (),
                             repair_value="Off" if on and calibration is None else "",
                             available=allowed, dependencies=deps,
                             reason=APPLIES + (" Openpilot drives the pedal; needs a usable calibration." if calibration is not None
                                               else " Turn on after setting a calibration."), **common))
    else:
      rows.append(FeatureRow(ENABLED, "Pedal interceptor", "Invalid saved choice", enabled, repair_value="Off",
                             available=allowed, dependencies=deps, reason=APPLIES, **common))
    bus_label = {None: "Bus 2", b"2": "Bus 2", b"0": "Bus 0"}.get(value[BUS])
    rows.append(FeatureRow(BUS, "Pedal CAN bus", bus_label or "Invalid saved choice", value[BUS],
                           choices=("Bus 0", "Bus 2") if bus_label else (), repair_value="" if bus_label else "Bus 2",
                           available=allowed, dependencies=deps, reason=APPLIES + " The interceptor's bus (normally 2).",
                           **common))
    current = _label(value[FACTOR], value[ZERO]) if value[DONE] == b"1" and calibration is not None else None
    shown = current or (NOT_SET if value[DONE] != b"1" else "Saved calibration not usable")
    usable = shown not in (NOT_SET, "Saved calibration not usable")
    rows.append(FeatureRow(CALIBRATION, "Pedal calibration", shown, value[DONE],
                           choices=(shown, NOT_SET) if usable else (), repair_value="" if shown == NOT_SET or usable else NOT_SET,
                           available=allowed, dependencies=deps,
                           reason=APPLIES + " Measured from this pedal (below). \"Not set\" clears it and turns the pedal off.", **common))
    armed_raw, armed_ok = self._saved(ARMED, 8)
    status_raw, status_ok = self._saved(CAPTURE_STATUS, 512)
    stage, message = _capture_status(status_raw if status_ok else None)
    armed = armed_ok and armed_raw == b"1"
    measure = (STAGE_TEXT[stage] if armed or stage else "Not running") + (f": {message}" if message else "")
    rows.append(FeatureRow(MEASURE, "Measure pedal calibration", measure, armed_raw if armed_ok else None,
                           choices=("Cancel",) if armed else ("Start",), available=allowed and armed_ok,
                           reason=MEASURE_HELP, **common))
    adaptive = value[ADAPTIVE]
    valid = adaptive in (None, b"0", b"1")
    rows.append(FeatureRow(ADAPTIVE, "Adaptive acceleration", ("Off" if adaptive == b"0" else "On") if valid else "Invalid saved choice",
                           adaptive, choices=("Off", "On") if valid else (), repair_value="" if valid else "On",
                           available=allowed, reason=APPLIES + " Pedal cruise only (NAP).", **common))
    return rows

  # ---------- writes
  def _write(self, key, raw, max_bytes, authorized):
    current, readable = self._saved(key, max_bytes)
    if not readable:
      return False
    if current == raw:
      return True
    result = commit_exact(self.owner.params, key=key, max_bytes=max_bytes, raw=raw, expected=current,
                          authorized=authorized, temp_prefix=".preap-setup-")
    return result.committed and result.verified

    pedal = read_pedal_settings(owner.params)
    toggle, readable = read_saved(owner.params, NO_PEDAL_ACC_KEY, 8)
    if pedal.valid and not pedal.enabled and readable and toggle in (None, b"0", b"1"):
      rows.append(FeatureRow(NO_PEDAL_ACC_KEY, "Pedal-less Adaptive Cruise", "On" if toggle == b"1" else "Off", toggle,
        choices=("Off", "On"), available=allowed, capability=capable, vehicle_fingerprint=owner.vehicle_fingerprint(),
        reason="Pre-AP only. Regen slowing only. Driver handles braking. Applies after restart.", level=SettingLevel.SIMPLE))
    return rows

  def apply(self, request):
    if request.key not in KEYS or request.related_source is not None or request.direction or request.display_unit:
      return False
    row = next((row for row in self.rows() if row.key == request.key), None)
    if (row is None or not row.available or request.capability != row.capability or request.dependencies != row.dependencies or
        request.expected != row.source or request.vehicle_fingerprint != row.vehicle_fingerprint):
      return False
    if request.value not in row.choices and request.value != row.repair_value and request.key != "preap_radar:offset":
      return False

    # The displayed source and dependencies were matched above; a multi-param write changes them as it goes, so each
    # write re-checks only that the car, its startup decision and the parked authority are unchanged.
    def authorized():
      return bool(self.owner.authority("parked_preferences") and capability(self.owner.vehicle_params()) == request.capability and
                  self.owner.vehicle_fingerprint() == request.vehicle_fingerprint)

    try:
      if request.key in ("preap_radar:mode", "preap_radar:offset"):
        return self._apply_radar(request, authorized)
      if request.key in (UPSIDE_DOWN_KEY, ENABLED, ADAPTIVE):
        if request.value not in ("Off", "On"):
          return False
        return self._write(request.key, b"1" if request.value == "On" else b"0", 8, authorized)
      if request.key == BUS:
        if request.value not in ("Bus 0", "Bus 2"):
          return False
        return self._write(BUS, b"0" if request.value == "Bus 0" else b"2", 64, authorized)
      if request.key == CALIBRATION:
        if request.value != NOT_SET:
          return request.value == row.value   # re-selecting the saved calibration writes nothing
        return self._write(ENABLED, b"0", 8, authorized) and self._write(DONE, b"0", 8, authorized)
      if request.key == MEASURE:
        if request.value not in ("Start", "Cancel"):
          return False
        return self._write(ARMED, b"1" if request.value == "Start" else b"0", 8, authorized)
      return False
    except (ValueError, TypeError, OverflowError):
      return False

  def _apply_radar(self, request, authorized):
    saved = read_radar_settings(self.owner.params)
    if request.key == "preap_radar:mode":
      if request.value not in ("Off", "Front", "Behind nosecone") or (not saved.valid and request.value != "Off"):
        return False
      mode = {"Off": "off", "Front": "front", "Behind nosecone": "nosecone"}[request.value]
      raw = encode(mode, saved.offset if saved.valid else 0.0)
    else:
      if not saved.valid and request.value != "0.0":
        return False
      mode = "nosecone" if saved.behind_nosecone else "front" if saved.enabled else "off"
      raw = encode(mode, request.value)  # raises outside +-OFFSET_LIMIT
    result = commit_exact(self.owner.params, key=DOCUMENT_KEY, max_bytes=MAX_BYTES, raw=raw, expected=request.expected,
                          authorized=authorized, temp_prefix=".preap-radar-")
    return result.committed and result.verified


__all__ = ["PreAPRadarFeature", "KEYS", "capability"]
