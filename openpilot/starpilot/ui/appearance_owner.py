"""Parked, source-bound edits for supported onroad visibility controls."""

from collections.abc import Callable
from dataclasses import replace
import json
import math

from openpilot.starpilot.car.brake_lights import detected_vehicle
from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.ui.onroad_customization import MAX_BYTES, PARAM_KEY, decode_document, default_document
from openpilot.starpilot.ui.appearance_preferences import (CAMERA_LABELS, DEFAULTS, LEAD_INFO_LABELS, MAX_RAW_BYTES,
                                                          RETIRED_DISPLAY_KEYS, read_camera_view, read_lead_info, read_visibility)
from openpilot.starpilot.ui.feature_settings_state import FeatureRow, FeatureSettingsRequest, FeatureSettingsState, SettingLevel
from openpilot.starpilot.ui.presentation import Profile


POPOUT_LABELS = {"card": "Full card", "pill": "Compact"}

# Widget visibility, the stopped timer and Rainbow Road live in the onroad customization document.
LABELS = {
  "DeveloperSidebar": "Developer Sidebar",
  "HidePersonalityAlerts": "Hide Personality Alerts",
  "ShowBrakeStatus": "Wheel brake and acceleration colors",
  "WheelBrakeLights": "Light wheel with brake lights",
  "DriverCamera": "Driver Camera on Reverse",
  "StockConfidenceBallWidget": "Use StarPilot Widgets",
  "HideLeadMarker": "Lead Indicator",
  "LeadInfo": "Lead Info",
  "SignalMetrics": "C4 turn signal animation",
  "BlindSpotMetrics": "C4 red blind-spot border",
}


VISUAL_SWITCHES = {
  "DisablePostDriveStats": ("disablePostDriveStats", "Disable post drive stats", "Skip the 15-second drive recap after parking."),
  "ReduceBorderAnimations": ("reduceBorderAnimations", "Reduce border animations", "Sweep once per change. Border glows still play."),
  "DisableBorderAnimations": ("disableBorderAnimations", "Turn off border animations", "Keep the gradient without sweeps or glow. Overrides Reduce."),
}


class AppearanceOwner:
  def __init__(self, params, parked: Callable[[], bool], vehicle_params=lambda: None):
    self.params = params
    self.parked = parked
    self.vehicle_params = vehicle_params

  def _wheel_settings(self):
    # A lamp preference can survive a vehicle change. Include it in the source
    # check even when hidden so turning on pedal colors still clears it.
    return {key: read_visibility(self.params, key) for key in ("ShowBrakeStatus", "PedalsOnUI", "WheelBrakeLights")}

  def snapshot(self, profile: Profile, *, include_large: bool = False) -> FeatureSettingsState:
    parked = self.parked()
    compact_only = ("StockConfidenceBallWidget", "DriverCamera")
    keys = tuple(key for key in DEFAULTS if key not in compact_only and key in LABELS) if profile == Profile.LARGE else \
      ("DriverCamera", "StockConfidenceBallWidget", "HidePersonalityAlerts", "ShowBrakeStatus", "WheelBrakeLights",
       "HideLeadMarker", "LeadInfo", "SignalMetrics", "BlindSpotMetrics")
    if profile == Profile.COMPACT and include_large:
      keys = ("DeveloperSidebar", *keys)
    rows = []
    if profile == Profile.COMPACT:
      saved_camera = read_camera_view(self.params)
      camera_valid = saved_camera.value is not None and saved_camera.readable
      rows.append(FeatureRow("CameraView", "Camera View",
                             CAMERA_LABELS[saved_camera.value] if camera_valid else "Invalid saved choice",
                             source=saved_camera.raw, choices=CAMERA_LABELS, available=parked and saved_camera.readable,
                             reason="" if camera_valid else "Saved choice cannot be read" if not saved_camera.readable else "Choose Standard to repair",
                             repair_value="Standard" if saved_camera.readable and not camera_valid else ""))
    wheel = self._wheel_settings()
    for key in keys:
      if key in ("ShowBrakeStatus", "WheelBrakeLights"):
        vehicle = detected_vehicle(self.params, self.vehicle_params()) if key == "WheelBrakeLights" else None
        if key == "WheelBrakeLights" and vehicle is None:
          continue
        saved = wheel[key]
        readable = all(item.readable for item in wheel.values())
        alias = wheel["PedalsOnUI"] if key == "ShowBrakeStatus" else None
        valid = readable and saved.value is not None and (alias is None or alias.value is not None)
        value = ("On" if saved.value or (alias and alias.value) else "Off") if valid else "Invalid saved choice"
        dependencies = tuple((k, item.raw) for k, item in wheel.items() if k != key)
        rows.append(FeatureRow(key, LABELS[key], value, source=saved.raw, choices=("Off", "On"),
                               available=parked and readable, dependencies=dependencies, related_source=vehicle,
                               reason="" if valid else "Saved choice cannot be read" if not readable else "Choose Off to repair",
                               repair_value="Off" if readable and not valid else ""))
        continue
      if key == "LeadInfo":
        saved = read_lead_info(self.params)
        marker = read_visibility(self.params, "HideLeadMarker")
        valid = saved.mode is not None and saved.readable
        marker_on = marker.readable and marker.value is False
        rows.append(FeatureRow(key, LABELS[key], LEAD_INFO_LABELS[saved.mode] if valid else "Invalid saved choice",
                               source=saved.flag.raw, related_source=saved.mode_raw,
                               choices=LEAD_INFO_LABELS if valid else (), available=parked and saved.readable and marker_on,
                               reason="Turn on Lead Indicator first" if not marker_on else
                                      "Saved choice cannot be read" if not saved.readable else
                                      "Choose Off to repair" if not valid else "",
                               dependencies=(("HideLeadMarker", marker.raw),),
                               repair_value="Off" if saved.readable and not valid else ""))
        continue
      saved = read_visibility(self.params, key)
      valid = saved.value is not None and saved.readable
      displayed = not saved.value if key in ("HideLeadMarker", "StockConfidenceBallWidget") else saved.value
      value = ("On" if displayed else "Off") if valid else "Invalid saved choice"
      reason = ("" if valid else "Saved choice cannot be read" if not saved.readable else "Choose default to repair")
      default_displayed = not DEFAULTS[key] if key in ("HideLeadMarker", "StockConfidenceBallWidget") else DEFAULTS[key]
      repair = ("On" if default_displayed else "Off") if saved.readable and not valid else ""
      rows.append(FeatureRow(key, LABELS[key], value, source=saved.raw, choices=("Off", "On"),
                             available=parked and saved.readable, reason=reason, repair_value=repair))
    defaults = {key: ('On' if (not value if key in ('HideLeadMarker', 'StockConfidenceBallWidget') else value) else 'Off')
                for key, value in DEFAULTS.items()}
    defaults.update(CameraView='Standard', LeadInfo='Off')
    rows = tuple(replace(row, default_value=defaults[row.key]) if row.key in defaults else row for row in rows)
    raw, document = self._motion_source()
    # Galaxy edits this same switch in its per-screen widget editor.
    if not include_large:
      for key, (field, label, hint) in VISUAL_SWITCHES.items():
        rows += (FeatureRow(key, label, ("On" if document.get(field) else "Off") if document is not None else "Unavailable",
                            source=raw, choices=("Off", "On"), available=parked and document is not None, default_value="Off",
                            reason="Repair the saved layout in Colors & Layout" if document is None else
                                   "Turn off the car and wait for Offroad to change visual settings." if not parked else hint),)
      rows += (FeatureRow(f"TurnByTurn:{profile}", "Turn-by-turn",
                          ("On" if document["layouts"][str(profile)]["nav_card"]["enabled"] else "Off") if document is not None else "Unavailable",
                          source=raw, choices=("Off", "On"), available=parked and document is not None, default_value="On",
                          reason="On the comma screen only; StarPort has its own layout" if document is not None else
                                 "Repair the saved layout in Colors & Layout"),)
      shown = document is not None and document["layouts"][str(profile)]["nav_card"]["enabled"]
      rows += (FeatureRow(f"TurnByTurnAutoHide:{profile}", "Turn-by-turn only when needed",
                          ("On" if document.get("navAutoHide") else "Off") if document is not None else "Unavailable",
                          source=raw, choices=("Off", "On"), available=parked and shown, default_value="Off",
                          reason="Shrinks to the turn icon until a turn, maneuver or lane change is coming up" if shown else
                                 "Turn on Turn-by-turn first" if document is not None else
                                 "Repair the saved layout in Colors & Layout"),)
      if profile == Profile.COMPACT:
        auto = shown and document.get("navAutoHide") is True
        rows += (FeatureRow("TurnByTurnPopout", "Turn-by-turn pop-out",
                            POPOUT_LABELS[document.get("navPopout", "card")] if document is not None else "Unavailable",
                            source=raw, choices=tuple(POPOUT_LABELS.values()), available=parked and auto, default_value="Full card",
                            reason="What opens from the nav icon when a turn is coming up" if auto else
                                   "Turn on Turn-by-turn only when needed first" if document is not None else
                                   "Repair the saved layout in Colors & Layout"),)
    if profile == Profile.LARGE:
      rows += (FeatureRow('ReduceMotion', 'Reduce Quick Select motion',
                          ('On' if document.get('reduceMotion') else 'Off') if document is not None else 'Unavailable', source=raw,
                          choices=('Off', 'On'), available=parked and document is not None, default_value='Off',
                          reason='Show Quick Select without transitions' if document is not None else 'Repair the saved layout in Colors & Layout'),)
    return FeatureSettingsState(page="appearance", title="Onroad HUD" if profile == Profile.LARGE else "Visuals",
                                subtitle="Display preferences; border highlights apply to C4 only.",
                                rows=tuple(rows), parked=parked)

  def developer_snapshot(self) -> FeatureSettingsState:
    raw, document = self._motion_source()
    valid = document is not None
    value = f"{document.get('speedDisplayOffset', 0):g}" if document is not None else "Unavailable"
    row = FeatureRow("SpeedDisplayOffset", "Speed display adjustment", value, source=raw,
                     step=0.1, minimum=-5., maximum=5., unit="%", default_value="0",
                     available=self.parked() and valid,
                     level=SettingLevel.ADVANCED,
                     reason=("0% leaves the display unchanged. Lower if the comma reads too high; raise if it reads too low. " +
                             "Only changes displayed vehicle speed, not cruise speed or vehicle control.") if valid else
                            "Repair the saved driving-screen layout first.")
    return FeatureSettingsState("developer", "Developer", "Advanced display calibration for every vehicle.",
                                (row,), self.parked())

  def apply(self, request: FeatureSettingsRequest) -> bool:
    if request.key == "SpeedDisplayOffset":
      raw, document = self._motion_source()
      if document is None or request.expected != raw or type(request.value) is not str:
        return False
      try:
        value = float(request.value)
      except ValueError:
        return False
      if not math.isfinite(value) or not -5 <= value <= 5:
        return False
      value = round(value, 1)
      if value:
        document['speedDisplayOffset'] = value
      else:
        document.pop('speedDisplayOffset', None)
      result = commit_exact(self.params, key=PARAM_KEY, max_bytes=MAX_BYTES,
                            raw=json.dumps(document, separators=(',', ':')).encode(), expected=raw,
                            authorized=self.parked, temp_prefix='.appearance-')
      return result.committed and result.verified
    if request.key in ('TurnByTurn:large', 'TurnByTurn:compact'):
      raw, document = self._motion_source()
      if document is None or request.expected != raw or request.value not in ('Off', 'On'):
        return False
      document['layouts'][request.key.split(':')[1]]['nav_card']['enabled'] = request.value == 'On'
      result = commit_exact(self.params, key=PARAM_KEY, max_bytes=MAX_BYTES,
                            raw=json.dumps(document, separators=(',', ':')).encode(), expected=raw,
                            authorized=self.parked, temp_prefix='.appearance-')
      return result.committed and result.verified
    if request.key in ('TurnByTurnAutoHide:large', 'TurnByTurnAutoHide:compact'):
      raw, document = self._motion_source()
      if (document is None or request.expected != raw or request.value not in ('Off', 'On') or
          not document['layouts'][request.key.split(':')[1]]['nav_card']['enabled']):
        return False
      if request.value == 'On':
        document['navAutoHide'] = True
      else:
        document.pop('navAutoHide', None)
      result = commit_exact(self.params, key=PARAM_KEY, max_bytes=MAX_BYTES,
                            raw=json.dumps(document, separators=(',', ':')).encode(), expected=raw,
                            authorized=self.parked, temp_prefix='.appearance-')
      return result.committed and result.verified
    if request.key == 'TurnByTurnPopout':
      raw, document = self._motion_source()
      choice = next((key for key, label in POPOUT_LABELS.items() if label == request.value), None)
      if (document is None or request.expected != raw or choice is None or document.get('navAutoHide') is not True or
          not document['layouts']['compact']['nav_card']['enabled']):
        return False
      if choice == 'pill':
        document['navPopout'] = 'pill'
      else:
        document.pop('navPopout', None)
      result = commit_exact(self.params, key=PARAM_KEY, max_bytes=MAX_BYTES,
                            raw=json.dumps(document, separators=(',', ':')).encode(), expected=raw,
                            authorized=self.parked, temp_prefix='.appearance-')
      return result.committed and result.verified
    if request.key == 'ReduceMotion' or request.key in VISUAL_SWITCHES:
      raw, document = self._motion_source()
      if document is None or request.expected != raw or request.value not in ('Off', 'On'):
        return False
      if request.key == 'ReduceMotion':
        document['reduceMotion'] = request.value == 'On'
      else:
        field = VISUAL_SWITCHES[request.key][0]
        if request.value == 'On':
          document[field] = True
        else:
          document.pop(field, None)
      result = commit_exact(self.params, key=PARAM_KEY, max_bytes=MAX_BYTES,
                            raw=json.dumps(document, separators=(',', ':')).encode(), expected=raw,
                            authorized=self.parked, temp_prefix='.appearance-')
      return result.committed and result.verified
    if request.key in ("ShowBrakeStatus", "WheelBrakeLights"):
      return self._save_wheel_feedback(request)
    if request.key == "LeadInfo":
      return self._save_lead_info(request)
    if request.key == "CameraView" and request.value in CAMERA_LABELS:
      raw = str(CAMERA_LABELS.index(request.value)).encode()
      max_bytes = 8
    elif request.key in DEFAULTS and request.key not in RETIRED_DISPLAY_KEYS and request.value in ("Off", "On"):
      desired = (request.value != "On") if request.key in ("HideLeadMarker", "StockConfidenceBallWidget") else request.value == "On"
      raw = b"1" if desired else b"0"
      max_bytes = MAX_RAW_BYTES
    else:
      return False
    result = commit_exact(self.params, key=request.key, max_bytes=max_bytes, raw=raw, expected=request.expected,
                          authorized=self.parked, temp_prefix=".appearance-")
    return result.committed and result.verified

  def _motion_source(self):
    raw, readable = read_saved(self.params, PARAM_KEY, MAX_BYTES)
    if not readable:
      return raw, None
    try:
      return raw, default_document() if raw is None else decode_document(raw)
    except (ValueError, TypeError, UnicodeError, RecursionError):
      return raw, None

  def _save_wheel_feedback(self, request: FeatureSettingsRequest) -> bool:
    saved = self._wheel_settings()
    selected = request.key
    dependencies = tuple((k, item.raw) for k, item in saved.items() if k != selected)
    if (request.value not in ("Off", "On") or any(not item.readable for item in saved.values()) or
        request.expected != saved[selected].raw or request.dependencies != dependencies):
      return False
    expected = {k: item.raw for k, item in saved.items()}

    def authorized():
      current = self._wheel_settings()
      if selected == "WheelBrakeLights":
        vehicle = detected_vehicle(self.params, self.vehicle_params())
        if vehicle is None or vehicle != request.related_source:
          return False
      return (self.parked() and
              all(item.readable and item.raw == expected[k] for k, item in current.items()))

    # Clear the competing mode (including the legacy pedal alias) before enabling.
    if request.value == "On":
      order = [k for k in saved if k != selected and saved[k].value is not False] + [selected]
    else:
      order = ["PedalsOnUI", selected] if selected == "ShowBrakeStatus" else [selected]
    for key in order:
      desired = b"1" if key == selected and request.value == "On" else b"0"
      if expected[key] == desired:
        continue
      result = commit_exact(self.params, key=key, max_bytes=MAX_RAW_BYTES, raw=desired,
                            expected=expected[key], authorized=authorized, temp_prefix=".wheel-feedback-")
      if not result.committed or not result.verified:
        return False
      expected[key] = desired
    return authorized()

  def _save_lead_info(self, request: FeatureSettingsRequest) -> bool:
    if request.value not in LEAD_INFO_LABELS:
      return False
    saved = read_lead_info(self.params)
    marker = read_visibility(self.params, "HideLeadMarker")
    if (not saved.readable or saved.flag.raw != request.expected or saved.mode_raw != request.related_source or
        not marker.readable or marker.value is not False or
        request.dependencies != (("HideLeadMarker", marker.raw),) or
        saved.mode is None and request.value != "Off"):
      return False

    desired_mode = str(LEAD_INFO_LABELS.index(request.value)).encode()
    desired_flag = b"0" if request.value == "Off" else b"1"
    flag_raw, mode_raw = saved.flag.raw, saved.mode_raw

    def authorized(expected_flag: bytes | None, expected_mode: bytes | None) -> bool:
      current = read_lead_info(self.params)
      current_marker = read_visibility(self.params, "HideLeadMarker")
      return (self.parked() and current.readable and current.flag.raw == expected_flag and
              current.mode_raw == expected_mode and current_marker.readable and current_marker.value is False and
              current_marker.raw == marker.raw)

    def write(key: str, raw: bytes, expected: bytes | None, expected_flag: bytes | None,
              expected_mode: bytes | None) -> bool:
      result = commit_exact(self.params, key=key, max_bytes=MAX_RAW_BYTES, raw=raw, expected=expected,
                            authorized=lambda: authorized(expected_flag, expected_mode), temp_prefix=".lead-info-")
      return result.committed and result.verified

    if desired_flag == b"0" and flag_raw != b"0":
      if not write("LeadInfo", b"0", flag_raw, flag_raw, mode_raw):
        return False
      flag_raw = b"0"
    if mode_raw != desired_mode:
      if not write("LeadInfoMode", desired_mode, mode_raw, flag_raw, mode_raw):
        return False
      mode_raw = desired_mode
    if desired_flag == b"1" and flag_raw != b"1":
      if not write("LeadInfo", b"1", flag_raw, flag_raw, mode_raw):
        return False
      flag_raw = b"1"
    return authorized(flag_raw, mode_raw)
