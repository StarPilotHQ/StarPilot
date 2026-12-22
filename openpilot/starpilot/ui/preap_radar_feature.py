"""Tesla pre-AP Model S settings (Vehicle Settings): startup status, pedal interceptor, radar retrofit.

Parked hardware setup, applied after the next startup. Every row writes only the params the port already reads at
startup (`pedal_preferences.read_pedal_settings`, `radar_settings.read_radar_settings`, `preap_adaptive`); nothing is
read live by a controller. Shown for this car whatever the last startup decided (dashcam-only, fixed vehicle selection,
stock or pedal profile), so a refused setup can be repaired on the device.
"""
from opendbc.car.tesla.preap.constants import HOST_RADAR_CONFIG, NO_PEDAL_ACC_WORDS, PEDAL_WORDS
from opendbc.car.tesla.values import CAR
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.car.tesla.radar_settings import (DOCUMENT_KEY, DONOR_KEY, DONOR_TYPES, EPAS_KEY, EPAS_TYPES,
                                                         IGNORE_HW_FAIL_KEY, MAX_BYTES, OFFSET_LIMIT, READ_VIN_KEY,
                                                         UPSIDE_DOWN_KEY, encode, read_radar_settings)
from openpilot.starpilot.car.tesla.pedal_preferences import check_calibration, read_pedal_settings
from openpilot.starpilot.car.tesla.pedal_presence import SEEN_LAST, SEEN_NOW, decode_last
from openpilot.starpilot.ui.feature_settings_state import FeatureRow, SettingLevel

ENABLED, DONE, BUS, FACTOR, ZERO, ADAPTIVE = ("NAPPedalEnabled", "NAPPedalCalibDone", "NAPPedalCanBus",
                                              "NAPPedalCalibFactor", "NAPPedalCalibZero", "NAPAdaptiveAccel")
CALIBRATION, PEDAL_STATUS, CALIBRATE = "preap_pedal:calibration", "preap_pedal:status", "preap_pedal:calibrate"
STATUS, RADAR_MODE = "preap:status", "preap_radar:mode"
DONOR_VIN, READ_VIN, LIVE_RADAR = "preap_radar:donor_vin", "preap_radar:read_vin", "preap_radar:live_radar"
NOT_SET = "Not set"
VIN_SET = "Set"
EDIT_BUTTON, READ_BUTTON, OPEN_BUTTON = "EDIT", "READ", "OPEN"
# Read Radar VIN status texts (radar_vin_read.STATUS_*): fixed words, never the VIN.
READ_STATUS = {"reading": "Reading", "saved": "Saved: applies after restart", "engaged": "Disengage first",
               "stopped": "Stopped", "wait_park": "Shift to Park to read",
               "timeout": "No answer from the radar", "failed": "Read failed", "error": "Read failed"}
READ_WAITING = "Waiting for the next car start"
READ_REQUESTED = "Requested"
# Pages (NAP's grouping: the main Vehicle Settings page keeps the status and the everyday pedal controls; the pedal
# hardware setup and the radar each get a sub-page, as NAP's "Pedal Hardware" and "Radar Settings").
MAIN_PAGE, PEDAL_PAGE, RADAR_PAGE = "vehicle", "vehicle/pedal", "vehicle/radar"
PAGES = (MAIN_PAGE, PEDAL_PAGE, RADAR_PAGE)
PAGE_TITLES = {PEDAL_PAGE: "Pedal setup", RADAR_PAGE: "Bosch Radar"}
# Upstream's pedal-less ACC (stock-cruise regen only, no interceptor): a plain on/off that Galaxy may change too.
NO_PEDAL_ACC_KEY = "NAPNoPedalACCEnabled"
MAIN_KEYS = (STATUS, PEDAL_STATUS, ENABLED, CALIBRATE, NO_PEDAL_ACC_KEY)
PEDAL_KEYS = (BUS, ADAPTIVE, CALIBRATION)
# The radar page lists its rows in this order; RADAR_SETUP_KEYS are shown only while the radar is on or a saved value
# needs repair.
RADAR_KEYS = (RADAR_MODE, LIVE_RADAR, DONOR_KEY, EPAS_KEY, DONOR_VIN, READ_VIN, "preap_radar:offset", UPSIDE_DOWN_KEY,
              IGNORE_HW_FAIL_KEY)
RADAR_SETUP_KEYS = frozenset(RADAR_KEYS[1:])
# Rows whose button the device UI handles (preap_actions.py); they are never settings writes through apply().
ACTION_KEYS = frozenset((CALIBRATE, DONOR_VIN, READ_VIN, LIVE_RADAR))
# The calibration values are never typed or chosen here: as in both references, they are written only from a
# measurement of this pedal (pedal_capture.py, BogPilot's driver-press capture). The calibration row shows the saved
# values and can only clear them ("Not set"). BogPilot's "Calibrate Pedal" row opens its guided calibration
# (preap_pedal_cal.py, on the device screen only); it is a button, never a settings write.
KEYS = frozenset(("preap_radar:mode", "preap_radar:offset", UPSIDE_DOWN_KEY, DONOR_KEY, EPAS_KEY, IGNORE_HW_FAIL_KEY, ENABLED, BUS,
                  CALIBRATION, ADAPTIVE, NO_PEDAL_ACC_KEY))
# Written only from the device screen, never through the Galaxy network UI (NAP sunnylink write_policy.py: "Local UI
# remains the only writer for hardware/calibration"). Galaxy shows them read-only and refuses them on confirm.
DEVICE_ONLY = frozenset(("preap_radar:mode", "preap_radar:offset", UPSIDE_DOWN_KEY, DONOR_KEY, EPAS_KEY, DONOR_VIN, READ_VIN,
                         LIVE_RADAR, IGNORE_HW_FAIL_KEY, ENABLED, BUS, CALIBRATION, CALIBRATE, ADAPTIVE))
DEVICE_ONLY_REASON = "Change this on the device screen. Pedal and radar hardware setup is device-only (as NAP)."
REASONS = {
  "fixed_vehicle_selection": "Vehicle Selection is set to a fixed car. Set it to Auto: this car must be identified " +
                             "from its CAN traffic.",
  "radar_settings_invalid": "The saved radar settings are invalid. Repair them in Bosch Radar below.",
  "not_admitted": "This setup was not accepted. The startup log record tesla_preap_pedal_calibration has details.",
}
PEDAL_REASON = "The pedal is on but its saved calibration is not usable (see Comma Pedal). Calibrate it or turn the Pedal Interceptor off."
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


def pedal_status(snapshot, bus_now, bus_last, calibration_label):
  """(value, reason) of the one Comma Pedal status row. Detected = heard on its bus now, while the car is on."""
  if snapshot.armed:
    return "Calibrating", "The guided calibration is running."
  calibrated = snapshot.calibrated and calibration_label is not None
  state = ("Calibrated" if calibrated else "Recalibrate: scale out of range" if snapshot.out_of_range else None)
  if snapshot.live and bus_now is not None:
    head = f"Detected on bus {bus_now}"
    state = state or ("Needs calibration (last try failed)" if snapshot.failed else "Needs calibration")
  else:
    head = "Not detected"
    state = state or "Not calibrated"
  details = [calibration_label] if calibrated else []
  if head == "Not detected" and bus_last is not None:
    details.append(f"Last seen on bus {bus_last}")
  reason = " · ".join(details) if details else "The pedal is detected when the car is on and its 0x552 feedback is heard."
  return f"{head} · {state}", reason


def _label(factor_raw, zero_raw):
  factor, zero = _number(factor_raw, 1.0), _number(zero_raw, 0.0)
  if factor is None or zero is None:
    return None
  return f"Factor {factor:.4f} / zero {zero:.4f}"


class PreAPRadarFeature:
  """The whole pre-AP section (name kept: the radar rows were its first rows)."""
  def __init__(self, owner):
    self.owner = owner
    self.started = lambda: False   # the device UI sets this to "the car is on" (the pedal can only be heard then)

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
    common = {"capability": capable, "vehicle_fingerprint": owner.vehicle_fingerprint()}
    radar = read_radar_settings(owner.params)
    pedal = read_pedal_settings(owner.params)
    rows = [self._status_row(cp, pedal, radar, common)]
    rows += self._radar_rows(radar, allowed, common, cp)
    rows += self._pedal_rows(allowed, common)
    rows += self._no_pedal_acc_rows(pedal, allowed, common)
    return rows

  def _no_pedal_acc_rows(self, pedal, allowed, common):
    toggle, readable = self._saved(NO_PEDAL_ACC_KEY, 8)
    if not (pedal.valid and not pedal.enabled and readable and toggle in (None, b"0", b"1")):
      return []
    return [FeatureRow(NO_PEDAL_ACC_KEY, "Pedal-less Adaptive Cruise", "On" if toggle == b"1" else "Off", toggle,
                       choices=("Off", "On"), available=allowed, level=SettingLevel.SIMPLE,
                       reason="After restart, pull the cruise stalk twice within 0.4 s for ACC. One pull steers only. Regen only. You must brake.", **common)]

  def page_rows(self, page):
    """The rows shown on one page (rows() keeps every row, so writes are found whichever page shows them)."""
    every = self.rows()
    if not every:
      return []
    by_key = {row.key: row for row in every}
    common = {"capability": every[0].capability, "vehicle_fingerprint": every[0].vehicle_fingerprint}
    if page == PEDAL_PAGE:
      return [by_key[key] for key in PEDAL_KEYS if key in by_key]
    if page == RADAR_PAGE:
      mode = by_key.get(RADAR_MODE)
      radar_on = mode is not None and mode.value == "On"
      return [by_key[key] for key in RADAR_KEYS if key in by_key and
              (key not in RADAR_SETUP_KEYS or radar_on or by_key[key].repair_value)]
    if page != MAIN_PAGE:
      return []
    rows = [by_key[key] for key in MAIN_KEYS if key in by_key]
    if any(key in by_key for key in PEDAL_KEYS):
      bus = by_key.get(BUS)
      rows.append(FeatureRow("", PAGE_TITLES[PEDAL_PAGE], bus.value if bus is not None else "", page=PEDAL_PAGE,
                             available=True, reason="Pedal CAN bus, adaptive acceleration and the saved calibration.", **common))
    mode = by_key.get(RADAR_MODE)
    rows.append(FeatureRow("", PAGE_TITLES[RADAR_PAGE], mode.value if mode is not None else "", page=RADAR_PAGE,
                           available=True, reason="Retrofit radar: on/off, donor car, mounting offset and orientation.",
                           **common))
    return rows

  def _status_row(self, cp, pedal, radar, common):
    from openpilot.starpilot.car.tesla.pedal_calibration_log import dashcam_reason
    if cp.dashcamOnly:
      value = "Dashcam only"
      code = dashcam_reason(cp, pedal, radar)
      reason = REASONS.get(code, PEDAL_REASON if not pedal.valid else REASONS["not_admitted"])
    elif len(cp.safetyConfigs) and int(cp.safetyConfigs[0].safetyParam) in PEDAL_WORDS:
      value, reason = "Pedal cruise", "openpilot steers and drives the pedal interceptor."
    elif len(cp.safetyConfigs) and int(cp.safetyConfigs[0].safetyParam) in NO_PEDAL_ACC_WORDS:
      value, reason = "Pedal-less ACC", "openpilot steers and slows with regen through the car's cruise; the driver brakes."
    else:
      value, reason = "Steering, stock cruise", "openpilot steers; speed stays with the car's own cruise."
    return FeatureRow(STATUS, "Pre-AP status", value, reason=reason, **common)

  def _seen(self):
    """(bus heard this start, last bus ever heard), each None when unknown."""
    now, now_ok = self._saved(SEEN_NOW, 8)
    last, last_ok = self._saved(SEEN_LAST, 64)
    return (int(now) if now_ok and now in (b"0", b"2") else None), (decode_last(last) if last_ok else None)

  def _read_status(self, saved, cp):
    """The Read Radar VIN row's value: the runner's last status, or whether a request waits for the next start."""
    status, status_ok = self._saved("TeslaPreAPRadarVinReadStatus", 32)
    text = READ_STATUS.get(status.decode("ascii", "ignore"), "") if status_ok and status is not None else ""
    if saved.read_requested and text not in (READ_STATUS["reading"], READ_STATUS["wait_park"]):
      word = int(cp.safetyConfigs[0].safetyParam) if len(cp.safetyConfigs) else 0
      text = READ_REQUESTED if word & HOST_RADAR_CONFIG else READ_WAITING
    return text

  def _radar_rows(self, saved, allowed, common, cp):
    source = dict(saved.sources).get(DOCUMENT_KEY)
    # BogPilot's "Pre-AP: Bosch Radar" toggle. Its "Behind Nosecone" row is hidden there: the mounting does not change
    # what is sent to the radar; the Donor Type below does (0x2A9 GTW_radarPosition).
    rows = [FeatureRow(RADAR_MODE, "Bosch Radar", ("On" if saved.enabled else "Off") if saved.valid else
                       "Invalid saved configuration", source, choices=("Off", "On") if saved.valid else (),
                       repair_value="" if saved.valid else "Off", available=allowed, dependencies=saved.sources,
                       reason="Turn on only if a Tesla Bosch radar is fitted on the radar bus. Radar leads then feed openpilot. " +
                              "If the radar reports a fault or stops answering, openpilot will not engage and shows an " +
                              "alert. " + APPLIES, level=SettingLevel.ADVANCED, **common),
            FeatureRow("preap_radar:offset", "Radar lateral offset", str(saved.offset) if saved.valid else "Invalid saved configuration",
                       source, step=0.05 if saved.valid else 0.0, minimum=-OFFSET_LIMIT, maximum=OFFSET_LIMIT, unit="m",
                       repair_value="" if saved.valid else "0.0", available=allowed,
                       dependencies=saved.sources, reason=APPLIES + " At most 2 m either way.", level=SettingLevel.ADVANCED,
                       **common)]
    if saved.valid and saved.enabled:
      # NAP's "Live Radar" [Open] (layouts/settings/nap.py): a read-only live view of the radar; nothing is written.
      rows.append(FeatureRow(LIVE_RADAR, "Live Radar", "", actions=((OPEN_BUTTON, True),), available=True,
                             reason="Shows the radar live: its tracks on a plot and in a table, its fault lamps, and whether " +
                                    "it refuses this car. Use it to check the radar is working and aligned. Read only; " +
                                    "openpilot keeps running.", **common))
      donor_raw, _ = self._saved(DONOR_KEY, 8)
      rows.append(FeatureRow(DONOR_KEY, "Radar Donor Type", DONOR_TYPES[saved.donor_type], donor_raw,
                             choices=tuple(DONOR_TYPES.values()), available=allowed,
                             reason="The car the radar came from (BogPilot's Radar Donor Type, default pre-facelift). It is " +
                                    "sent to the radar as its mounting position; if it does not match, the radar can refuse " +
                                    "the car and openpilot then follows camera leads only. " + APPLIES,
                             **common))
      epas_raw, _ = self._saved(EPAS_KEY, 8)
      rows.append(FeatureRow(EPAS_KEY, "Radar Donor EPAS Type", EPAS_TYPES[saved.epas_type], epas_raw,
                             choices=tuple(EPAS_TYPES.values()), available=allowed,
                             reason="The steering rack of the car the radar came from (NAP's Donor EPAS Type, default Bosch " +
                                    "L538). It is sent to the radar with its position. " + APPLIES, **common))
      rows.append(FeatureRow(DONOR_VIN, "Radar Donor VIN", VIN_SET if saved.donor_vin else NOT_SET,
                             actions=((EDIT_BUTTON, allowed),), available=allowed,
                             reason="The VIN of the car the radar came from, if the radar reports a VIN fault. The radar then " +
                                    "sees that VIN instead of this car's. Leave it empty for a radar from this car. Typed with " +
                                    "the car off; stored on the device only, never in the logs. " + APPLIES, **common))
      rows.append(FeatureRow(READ_VIN, "Read Radar VIN", self._read_status(saved, cp), actions=((READ_BUTTON, True),),
                             available=True,
                             reason="Reads the VIN stored in the radar and saves it as the donor VIN. Read only: nothing is " +
                                    "written to the radar. Runs with the car on and parked, never while engaged; the first " +
                                    "read after setting up the radar waits for the next car start.", **common))
    raw, readable = self._saved(UPSIDE_DOWN_KEY, 8)
    valid = readable and raw in (None, b"0", b"1")
    rows.append(FeatureRow(UPSIDE_DOWN_KEY, "Radar mounted upside down",
                           ("On" if raw == b"1" else "Off") if valid else "Invalid saved choice", raw,
                           choices=("Off", "On") if valid else (), repair_value="" if valid else "Off",
                           available=allowed, reason=APPLIES + " Mirrors radar left/right (NAP).", **common))
    raw, readable = self._saved(IGNORE_HW_FAIL_KEY, 8)
    valid = readable and raw in (None, b"0", b"1")
    rows.append(FeatureRow(IGNORE_HW_FAIL_KEY, "Ignore Radar Hardware Fault",
                           ("On" if raw == b"1" else "Off") if valid else "Invalid saved choice", raw,
                           choices=("Off", "On") if valid else (), repair_value="" if valid else "Off", available=allowed,
                           reason="Turn on only if the radar keeps reporting a hardware fault while it works. openpilot can " +
                                  "then engage, but radar points stay out of speed control: it follows camera leads and " +
                                  "shows the radar-not-ready warning. Other radar faults are unchanged. " + APPLIES, **common))
    return rows

  def _pedal_rows(self, allowed, common):
    raw = {key: self._saved(key) for key in (ENABLED, DONE, BUS, FACTOR, ZERO, ADAPTIVE)}
    if not all(ok for _, ok in raw.values()):
      return [FeatureRow(ENABLED, "Pedal Interceptor", "Unreadable saved settings", reason=APPLIES, **common)]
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
      rows.append(FeatureRow(ENABLED, "Pedal Interceptor", label if on or calibration is not None else "Off (calibrate the pedal first)",
                             enabled, choices=choices if label in choices else (),
                             repair_value="Off" if on and calibration is None else "",
                             available=allowed, dependencies=deps,
                             reason=APPLIES + (" Openpilot drives the pedal; needs a usable calibration." if calibration is not None
                                               else " Turn on after calibrating the pedal."), **common))
    else:
      rows.append(FeatureRow(ENABLED, "Pedal Interceptor", "Invalid saved choice", enabled, repair_value="Off",
                             available=allowed, dependencies=deps, reason=APPLIES, **common))
    bus_label = {None: "Bus 2", b"2": "Bus 2", b"0": "Bus 0"}.get(value[BUS])
    rows.append(FeatureRow(BUS, "Pedal CAN bus", bus_label or "Invalid saved choice", value[BUS],
                           choices=("Bus 0", "Bus 2") if bus_label else (), repair_value="" if bus_label else "Bus 2",
                           available=allowed, dependencies=deps, reason=APPLIES + " The interceptor's bus (normally 2).",
                           **common))
    current = _label(value[FACTOR], value[ZERO]) if value[DONE] == b"1" and calibration is not None else None
    shown = current or (NOT_SET if value[DONE] != b"1" else "Saved calibration not usable")
    usable = shown not in (NOT_SET, "Saved calibration not usable")
    rows.append(FeatureRow(CALIBRATION, "Saved calibration", shown, value[DONE],
                           choices=(shown, NOT_SET) if usable else (), repair_value="" if shown == NOT_SET or usable else NOT_SET,
                           available=allowed, dependencies=deps,
                           reason=APPLIES + " Measured from this pedal (Calibrate Pedal). \"Not set\" clears it and turns the pedal off.", **common))
    # BogPilot's two pedal rows (phase2_vehicle.py): the live status, and the button that opens the guided calibration.
    # The button is always tappable for this car: when calibration cannot start, the tap says why (BogPilot's alerts).
    from openpilot.starpilot.ui import preap_pedal_cal as cal
    try:
      started = bool(self.started())
    except Exception:
      started = False
    bus_now, bus_last = self._seen()
    status, status_reason = pedal_status(cal.read_snapshot(self.owner.params, started), bus_now, bus_last, current)
    rows.append(FeatureRow(PEDAL_STATUS, cal.STATUS_TITLE, status, reason=status_reason, **common))
    rows.append(FeatureRow(CALIBRATE, cal.CALIBRATE_TITLE, "", actions=((cal.CALIBRATE_BUTTON, True),), available=True,
                           reason=cal.CALIBRATE_DESCRIPTION, **common))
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
      if request.key in (DONOR_KEY, EPAS_KEY):
        labels = DONOR_TYPES if request.key == DONOR_KEY else EPAS_TYPES
        value = next((k for k, label in labels.items() if label == request.value), None)
        return value is not None and self._write(request.key, str(value).encode(), 8, authorized)
      if request.key in (UPSIDE_DOWN_KEY, IGNORE_HW_FAIL_KEY, ENABLED, ADAPTIVE, NO_PEDAL_ACC_KEY):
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
      return False
    except (ValueError, TypeError, OverflowError):
      return False

  def _apply_radar(self, request, authorized):
    saved = read_radar_settings(self.owner.params)
    if request.key == "preap_radar:mode":
      if request.value not in ("Off", "On") or (not saved.valid and request.value != "Off"):
        return False
      # On keeps a saved mounting (front/nosecone, display-free now); from Off it saves "front".
      mode = "off" if request.value == "Off" else ("nosecone" if saved.behind_nosecone else "front")
      if request.value == "Off" and not saved.valid and not self._repair_donor(authorized):
        return False
      raw = encode(mode, saved.offset if saved.valid else 0.0)
    else:
      if not saved.valid and request.value != "0.0":
        return False
      mode = "nosecone" if saved.behind_nosecone else "front" if saved.enabled else "off"
      raw = encode(mode, request.value)  # raises outside +-OFFSET_LIMIT
    result = commit_exact(self.owner.params, key=DOCUMENT_KEY, max_bytes=MAX_BYTES, raw=raw, expected=request.expected,
                          authorized=authorized, temp_prefix=".preap-radar-")
    return result.committed and result.verified

  def _repair_donor(self, authorized):
    """Repairing Off resets each unreadable or invalid donor setting to its default, and drops an unusable VIN file."""
    from openpilot.starpilot.car.tesla.radar_donor_vin_store import read_donor_vin, write_donor_vin
    for key, allowed, default in ((DONOR_KEY, (b"0", b"1", b"2"), b"0"), (EPAS_KEY, (b"0", b"1", b"2", b"3", b"4"), b"0"),
                                  (READ_VIN_KEY, (b"0", b"1"), b"0"), (IGNORE_HW_FAIL_KEY, (b"0", b"1"), b"0")):
      raw, readable = self._saved(key, 8)
      if readable and raw not in (None, *allowed) and not self._write(key, default, 8, authorized):
        return False
    _, vin_ok = read_donor_vin()
    if not vin_ok:
      if not authorized():
        return False
      write_donor_vin("")
    return True

  # ---------- device-screen actions (preap_actions.py)
  def _action_authorized(self, capability_, fingerprint):
    return bool(self.owner.authority("parked_preferences") and capability(self.owner.vehicle_params()) == capability_ and
                capability_ is not None and self.owner.vehicle_fingerprint() == fingerprint)

  def save_donor_vin(self, vin, capability_, fingerprint) -> bool:
    """Store a donor VIN (17 letters and digits) or clear it (""). Never logs the VIN."""
    from opendbc.car.tesla.preap.radar_donor import normalize_radar_donor_vin
    from openpilot.starpilot.car.tesla.radar_donor_vin_store import write_donor_vin
    if type(vin) is not str or (vin != "" and normalize_radar_donor_vin(vin) != vin) or not self._action_authorized(capability_, fingerprint):
      return False
    try:
      write_donor_vin(vin)
      return True
    except (OSError, ValueError):
      return False

  def request_vin_read(self, capability_, fingerprint) -> bool:
    if not self._action_authorized(capability_, fingerprint) or not read_radar_settings(self.owner.params).enabled:
      return False
    self.owner.params.remove("TeslaPreAPRadarVinReadStatus")
    return self._write(READ_VIN_KEY, b"1", 8, lambda: self._action_authorized(capability_, fingerprint))


__all__ = ["PreAPRadarFeature", "KEYS", "capability"]
