"""Parked device maintenance, connection preferences and next-drive driving options."""

from openpilot.starpilot.longitudinal.voacc import KEY, DESCRIPTION
from openpilot.starpilot.longitudinal.enhanced_stop_hold import KEY as HOLD_KEY, LABEL as HOLD_LABEL, DESCRIPTION as HOLD_DESCRIPTION
from openpilot.starpilot.ui.calibration_reset import calibration_reset
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.system.starport import head_unit_fixes
from openpilot.starpilot.ui.feature_settings_state import HEADING_PREFIX, FeatureRow, FeatureSettingsState, SettingLevel


STARPORT_WIFI_KEY = "StarPortDedicatedWifi"
STARPORT_WIFI_DESCRIPTION = ("Experimental. Join the car's Wi-Fi on a second interface so the comma stays on home Wi-Fi or your " +
                       "phone hotspot during wireless StarPort.")
SAFE_MODE = "SafeMode"
RECORDING_SETTINGS = {"RecordAudio": "Microphone Recording", "RecordFront": "Cabin Camera Recording & Uploads"}
CALIBRATION_RESET = "reset_calibration"
CALIBRATION_RESET_DESCRIPTION = "Clear camera and steering calibration. The device recalibrates on the next drive."
STARPORT_HEVC_KEY = "StarPortAllowHevc"
STARPORT_HEVC_DESCRIPTION = ("Experimental. Only for a car that offers H.265 and no H.264 video. Cars that offer H.264 are not " +
                             "affected.")
STARPORT_KEYFRAME_TEST_KEY = "StarPortKeyframeTest"
STARPORT_KEYFRAME_TEST_DESCRIPTION = ("Experimental test for a car that only takes H.265. Sends every frame as a keyframe and logs the car's " +
                                      "acknowledgments. H.264 cars are not affected.")
STARPORT_TALL_HEVC_KEY = "StarPortTallHevc"
STARPORT_TALL_HEVC_DESCRIPTION = ("Experimental test for a car that only takes H.265. Uses the car's 1080x1920 screen mode instead of " +
                                  "720x1280 when it offers one. Needs Allow H.265 video on. H.264 cars are not affected.")
STARPORT_UNACKED_VIDEO_KEY = "StarPortUnackedVideo"
STARPORT_UNACKED_VIDEO_DESCRIPTION = ("Experimental. For a car that shows video but never acknowledges it, so the picture freezes " +
                                      "and reconnects every few seconds. Sends video without waiting for acknowledgments, on " +
                                      "H.264 or H.265.")
STARPORT_PATIENT_TCP_KEY = "StarPortPatientConnect"
STARPORT_WIRED_HANDSFREE_KEY = "StarPortWiredHandsFree"
STARPORT_WIRED_HANDSFREE_DESCRIPTION = ("Experimental. For a car that stays on its own screen over USB, or shows Bluetooth connecting. " +
                                        "Connects hands-free to the car and sends the Bluetooth pairing request before asking for the " +
                                        "screen, as a phone does. Pair the comma in the car's Bluetooth menu first. It may take the " +
                                        "car's hands-free link from your phone.")
STARPORT_USB_PHONE_KEY = "StarPortUsbPhone"
STARPORT_USB_PHONE_DESCRIPTION = ("Experimental. For a car that sees the comma over USB but never starts Android Auto. Presents the " +
                                  "comma to the car as an Android phone until the car asks for Android Auto, as a phone plugged " +
                                  "into its port does.")
STARPORT_PATIENT_TCP_DESCRIPTION = ("Experimental. For a wireless adapter that hands over its Wi-Fi but then refuses the connection, " +
                                    "as if it is still starting up. Keeps trying for up to a minute instead of about 15 seconds.")
STARPORT_EXPERIMENTS_KEY = "StarPortHeadUnitExperiments"
STARPORT_EXPERIMENTS_DESCRIPTION = ("Shows experimental fixes for specific cars and dongles, each with its own switch. Turn off to use the " +
                                    "standard connection for every car.")
STARPORT_EXPERIMENT_PREFIX = "StarPortExperiment:"
DRIVER_MONITORING_RESET = "reset_driver_monitoring"
DRIVER_MONITORING_RESET_DESCRIPTION = "Clear saved wheel-side detection. Automatic detection restarts on the next drive."


class DeviceSettingsOwner:
  def __init__(self, params, authorized, *, starport=None):
    self.params = params
    self.authorized = authorized
    self.starport = starport  # returns the StarPort daemon client

  def _starport_status(self):
    if self.starport is None:
      return None
    try:
      status = self.starport().call("status")["status"]
      return status if isinstance(status, dict) else None
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
      return None  # the service is off; there is nothing to configure

  def _starport_rows(self, parked):
    """StarPort connection options, available while the daemon runs."""
    held = "Park the vehicle to change this setting."
    rows = []
    status = self._starport_status()
    if status is None:
      return ()

    def toggle(key, label, field, description, default="Off"):
      on = bool(status.get(field))
      rows.append(FeatureRow(key, label, "On" if on else "Off", b"1" if on else b"0", ("Off", "On"), available=parked,
                             reason=description if parked else held, default_value=default))

    def heading(key, label, reason):
      rows.append(FeatureRow(HEADING_PREFIX + key, label, "", reason=reason, collapsed=True))

    fixes = head_unit_fixes.experimental_entries() if status.get("head_unit_experiments") else ()
    chosen = set(status.get("head_unit_experiment_rules") or ())

    def fix_rows(group):
      for entry in fixes:
        if entry["group"] == group:
          on = entry["id"] in chosen
          rows.append(FeatureRow(STARPORT_EXPERIMENT_PREFIX + entry["id"], entry["label"], "On" if on else "Off", b"1" if on else b"0",
                                 ("Off", "On"), available=parked, default_value="Off",
                                 reason=f"Experimental. {entry['evidence']}" if parked else held))

    toggle(STARPORT_EXPERIMENTS_KEY, "Try experimental fixes", "head_unit_experiments", STARPORT_EXPERIMENTS_DESCRIPTION)
    toggle(STARPORT_WIFI_KEY, "Stay on Wi-Fi", "dedicated_wifi_interface", STARPORT_WIFI_DESCRIPTION, default="On")
    for group in ("GM", "Ford"):
      if any(entry["group"] == group for entry in fixes):
        heading("starport_experiments_" + group.lower(), group, f"Experimental fixes for {group} screens.")
        fix_rows(group)
    heading("starport_polestar", "Polestar 2", "H.265 video options and tests.")
    toggle(STARPORT_HEVC_KEY, "Allow H.265 video", "allow_hevc", STARPORT_HEVC_DESCRIPTION)
    toggle(STARPORT_TALL_HEVC_KEY, "H.265 at 1080x1920", "tall_hevc", STARPORT_TALL_HEVC_DESCRIPTION)
    toggle(STARPORT_KEYFRAME_TEST_KEY, "Keyframe-only video test", "keyframe_test", STARPORT_KEYFRAME_TEST_DESCRIPTION)
    toggle(STARPORT_UNACKED_VIDEO_KEY, "Unacknowledged video", "unacked_video", STARPORT_UNACKED_VIDEO_DESCRIPTION)
    heading("starport_usb", "Wired (USB) cars", "For cars that don't start Android Auto over the cable.")
    toggle(STARPORT_WIRED_HANDSFREE_KEY, "Wired hands-free", "wired_handsfree", STARPORT_WIRED_HANDSFREE_DESCRIPTION)
    toggle(STARPORT_USB_PHONE_KEY, "Present as a phone over USB", "usb_phone", STARPORT_USB_PHONE_DESCRIPTION)
    heading("starport_adapter", "Wireless adapters", "For dongles that are slow or fail to connect.")
    toggle(STARPORT_PATIENT_TCP_KEY, "Wait longer for the adapter", "patient_tcp", STARPORT_PATIENT_TCP_DESCRIPTION)
    fix_rows("Adapters")
    return tuple(rows)

  def _recording_unlocked(self, key):
    if key != "RecordFront":
      return True
    raw, readable = read_saved(self.params, "RecordFrontLock", 8)
    return readable and raw in (None, b"0")

  def _recording_rows(self, parked):
    rows = []
    for key, label in RECORDING_SETTINGS.items():
      raw, readable = read_saved(self.params, key, 8)
      valid = readable and raw in (None, b"0", b"1")
      reason = ("Saved setting unavailable." if not valid else
                "Cabin camera recording is locked by device policy." if not self._recording_unlocked(key) else
                "Park the vehicle to change recording settings." if not parked else "")
      rows.append(FeatureRow(key, label, ("On" if raw == b"1" else "Off") if valid else "Unavailable",
                             raw, ("Off", "On") if valid else (), available=not reason, reason=reason))
    return tuple(rows)

  def _driver_monitoring_reset_allowed(self):
    return self.authorized() and not self.params.get_bool("IsDriverViewEnabled")

  def _calibration_reset_allowed(self):
    return self.authorized() and not calibration_reset.pending and not self.params.get_bool("OnroadCycleRequested")

  def _driving_rows(self, parked):
    raw, readable = read_saved(self.params, KEY, 8)
    valid = readable and raw in (None, b"0", b"1")
    row = FeatureRow(KEY, "Use VOACC", ("On" if raw == b"1" else "Off") if valid else "Invalid saved value",
                     raw, ("Off", "On") if valid else (), available=parked and valid,
                     reason=(DESCRIPTION if parked else "Park the vehicle to change this setting.") if valid else
                            "Invalid saved value", default_value="Off", level=SettingLevel.ADVANCED)
    hold_raw, hold_readable = read_saved(self.params, HOLD_KEY, 8)
    hold_valid = hold_readable and hold_raw in (None, b"0", b"1")
    hold_row = FeatureRow(HOLD_KEY, HOLD_LABEL, ("On" if hold_raw == b"1" else "Off") if hold_valid else "Invalid saved value",
                          hold_raw, ("Off", "On") if hold_valid else (), available=parked and hold_valid,
                          reason=(HOLD_DESCRIPTION if parked else "Park the vehicle to change this setting.") if hold_valid else
                                 "Invalid saved value", default_value="Off", level=SettingLevel.ADVANCED)
    safe, readable = read_saved(self.params, SAFE_MODE, 8)
    valid = readable and safe in (None, b"0", b"1")
    reason = ("For troubleshooting. Limits StarPilot features and can restore factory cruise control on the next drive."
              if parked else "Park the vehicle to change this setting.")
    safe_row = FeatureRow(SAFE_MODE, "Safe Mode", ("On" if safe == b"1" else "Off") if valid else "Unavailable",
                          safe, available=parked and valid, reason=reason if valid else "Invalid saved value", level=SettingLevel.ADVANCED)
    return row, hold_row, safe_row

  def _reset_rows(self):
    rhd_raw, rhd_readable = read_saved(self.params, "IsRhdDetected", 8)
    reset_available = self._driver_monitoring_reset_allowed() and rhd_readable
    reset_reason = (DRIVER_MONITORING_RESET_DESCRIPTION if reset_available else
                    "Park the vehicle and close driver camera preview before resetting driver monitoring.")
    reset_row = FeatureRow(DRIVER_MONITORING_RESET, "Reset Driver Monitoring", "Ready" if reset_available else "Unavailable",
                           rhd_raw if rhd_readable else None, available=reset_available, reason=reset_reason)
    calibration_raw, calibration_readable = read_saved(self.params, "CalibrationParams", 1024 * 1024)
    calibration_available = self._calibration_reset_allowed() and calibration_readable
    calibration_row = FeatureRow(CALIBRATION_RESET, "Reset Calibration", "Ready" if calibration_available else "Unavailable",
                                 calibration_raw if calibration_readable else None, available=calibration_available,
                                 reason=CALIBRATION_RESET_DESCRIPTION if calibration_available else
                                        "Park the vehicle and wait for any pending reset to finish.")
    return reset_row, calibration_row

  def snapshot(self, page="starport_options"):
    parked = self.authorized()
    if page == "developer":
      title, rows = "Developer driving options", self._driving_rows(parked) + self._reset_rows()
    elif page == "starport_options":
      title, rows = "StarPort", self._starport_rows(parked)
    elif page == "recording":
      title, rows = "Recording & Uploads", self._recording_rows(parked)
    else:
      raise ValueError("Unknown device settings page")
    return FeatureSettingsState(page, title, "Changes apply from the next StarPort connection." if page == "starport_options" else
                                "Changes apply next drive.", rows, parked)

  def apply(self, request):
    if request.key == CALIBRATION_RESET:
      if request.value != "confirm" or not self._calibration_reset_allowed():
        return False
      current, readable = read_saved(self.params, "CalibrationParams", 1024 * 1024)
      if not readable or current != request.expected:
        return False
      return calibration_reset.request(self.params)

    if request.key == DRIVER_MONITORING_RESET:
      if request.value != "confirm" or not self._driver_monitoring_reset_allowed():
        return False
      current, readable = read_saved(self.params, "IsRhdDetected", 8)
      if not readable or current != request.expected:
        return False
      try:
        self.params.remove("IsRhdDetected")
        self.params.put_bool("OnroadCycleRequested", True, block=True)
      except (OSError, RuntimeError, TypeError, ValueError):
        return False
      return True
    if request.key == STARPORT_WIFI_KEY:
      return self._apply_starport(request, "dedicated_wifi_interface", "set_dedicated_wifi")
    if request.key == STARPORT_HEVC_KEY:
      return self._apply_starport(request, "allow_hevc", "set_allow_hevc")
    if request.key == STARPORT_KEYFRAME_TEST_KEY:
      return self._apply_starport(request, "keyframe_test", "set_keyframe_test")
    if request.key == STARPORT_TALL_HEVC_KEY:
      return self._apply_starport(request, "tall_hevc", "set_tall_hevc")
    if request.key == STARPORT_UNACKED_VIDEO_KEY:
      return self._apply_starport(request, "unacked_video", "set_unacked_video")
    if request.key == STARPORT_PATIENT_TCP_KEY:
      return self._apply_starport(request, "patient_tcp", "set_patient_tcp")
    if request.key == STARPORT_WIRED_HANDSFREE_KEY:
      return self._apply_starport(request, "wired_handsfree", "set_wired_handsfree")
    if request.key == STARPORT_USB_PHONE_KEY:
      return self._apply_starport(request, "usb_phone", "set_usb_phone")
    if request.key == STARPORT_EXPERIMENTS_KEY:
      return self._apply_starport(request, "head_unit_experiments", "set_head_unit_experiments")
    if request.key.startswith(STARPORT_EXPERIMENT_PREFIX):
      return self._apply_experiment_rule(request)
    if request.key == SAFE_MODE and not request.confirmation:
      return False
    if (request.key not in (KEY, HOLD_KEY, SAFE_MODE, *RECORDING_SETTINGS) or
        request.value not in ("Off", "On") or request.expected not in (None, b"0", b"1")):
      return False
    result = commit_exact(self.params, key=request.key, max_bytes=8, raw=b"1" if request.value == "On" else b"0",
                          expected=request.expected, authorized=lambda: self.authorized() and self._recording_unlocked(request.key),
                          temp_prefix=".device-settings-")
    return result.committed and result.verified

  def _apply_starport(self, request, field, command):
    status, client = self._starport_status(), self.starport
    enabled = None if status is None else bool(status.get(field))
    if (enabled is None or client is None or request.value not in ("Off", "On") or request.expected != (b"1" if enabled else b"0") or
        not self.authorized()):
      return False
    try:
      client().call(command, enabled=request.value == "On")
    except (OSError, RuntimeError, ValueError):
      return False
    status = self._starport_status()
    return status is not None and bool(status.get(field)) == (request.value == "On")

  def _apply_experiment_rule(self, request):
    rule_id = request.key.removeprefix(STARPORT_EXPERIMENT_PREFIX)
    status, client = self._starport_status(), self.starport
    if status is None or client is None or rule_id not in head_unit_fixes.experiment_ids() or not self.authorized():
      return False
    on = rule_id in (status.get("head_unit_experiment_rules") or ())
    if request.value not in ("Off", "On") or request.expected != (b"1" if on else b"0"):
      return False
    try:
      client().call("set_head_unit_experiment_rule", rule=rule_id, enabled=request.value == "On")
    except (OSError, RuntimeError, ValueError):
      return False
    status = self._starport_status()
    return status is not None and (rule_id in (status.get("head_unit_experiment_rules") or ())) == (request.value == "On")
