"""Shared native and Galaxy stop settings and wheel assignments."""

from __future__ import annotations

from openpilot.starpilot.conditional_mode.button_actions import (
  BUTTON_PREFIX, MEDIA_KEYS, DISTANCE_KEYS, capture_sources, commit_assignment, display_action, media_capability,
  distance_capability, assignment_capability, runtime_map_ready,
)

from openpilot.starpilot.conditional_mode.actions import (
  DOCUMENT_KEY, PREFIX, RESET, commit, edit, field_limit, stock_document,
)
from openpilot.starpilot.conditional_mode.preferences import (
  MAX_DOCUMENT_BYTES, PreferenceError, SavedPreferences, decode_preferences,
)
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.ui.feature_settings_state import SettingLevel, FeatureRow, FeatureSettingsRequest


MEDIA_LABELS = ("MODE press", "MODE long press", "MODE very long press",
                "Star button", "Star button long press", "Star button very long press")



def _display(number: float) -> str:
  return f"{number:.2f}".rstrip("0").rstrip(".") if number else "0"


def confirmation_question(request: FeatureSettingsRequest, label: str = "", unit: str = "") -> str:
  if request.key == RESET:
    return "Replace the invalid saved stop settings with defaults?"
  value = f"{request.value} {unit}".rstrip()
  target = f"{label.lower()} to" if label else "to"
  return f"Set {target} {value}?"


class ConditionalFeature:
  def __init__(self, owner):
    self.owner = owner

  def _source(self):
    document, readable = read_saved(self.owner.params, DOCUMENT_KEY, MAX_DOCUMENT_BYTES)
    units, unit_readable = read_saved(self.owner.params, "IsMetric", 8)
    metric = units is None or units == b"0" or units == b"1"
    return document, units, readable and unit_readable, metric, units == b"1"

  def _media_rows(self, document: bytes | None, safe: bytes | None, safe_readable: bool,
                  *, config_valid: bool) -> list[FeatureRow]:
    cp = self.owner.vehicle_params()
    gm = distance_capability(cp)
    switchback_only = not gm and cp is not None and not cp.openpilotLongitudinalControl
    capability = gm or media_capability(cp, switchback_only=switchback_only)
    keys = DISTANCE_KEYS if gm else MEDIA_KEYS
    labels = ("Distance press", "Distance long press", "Distance very long press") if gm else MEDIA_LABELS
    if capability is None:
      return []
    sources = capture_sources(self.owner.params, document, safe)
    enabled = (self.owner.authority("switchback_wheel" if switchback_only else "conditional_wheel") and config_valid and
               safe_readable and safe in (None, b"0", b"1") and sources.readable)
    ready = runtime_map_ready(sources, cp=cp) and all(display_action(sources.raw(key))[0] != "Unsupported saved action"
                                                for key in keys)
    rows = [] if ready else [FeatureRow("", "Button assignments",
                       "Review saved actions",
                       reason="Some saved actions are not supported. Choose Off for those buttons before assigning a new action.")]
    for key, label in zip(keys, labels, strict=True):
      raw = sources.raw(key)
      value, choices, repair = display_action(raw)
      if gm:
        if raw not in (None, b"0", b"6"):
          value, choices, repair = "Unsupported saved action", (), "Off"
        else:
          choices = ("Off", "Toggle traffic mode")
      if switchback_only:
        choices = ("Off", "Switchback Mode") if sources.readable else ()
      rows.append(FeatureRow(BUTTON_PREFIX + key, label, value if sources.readable else "Unavailable saved action",
                             raw, choices if sources.readable else (), available=enabled,
                             reason=("Toggle Traffic Mode from this button. May take effect this drive." if gm else
                                     "Choose this button action. May take effect this drive.") if enabled else
                                    "Reload to read saved button actions",
                             vehicle_fingerprint=self.owner.vehicle_fingerprint(), capability=capability,
                             dependencies=sources.dependencies, repair_value=repair if sources.readable else "", default_value="Off"))
    return rows

  def wheel_rows(self) -> list[FeatureRow]:
    document, _, readable, _, _ = self._source()
    safe, safe_readable = read_saved(self.owner.params, "SafeMode", 8)
    try:
      if document is not None:
        decode_preferences(document)
      valid = readable
    except PreferenceError:
      valid = False
    return self._media_rows(document, safe, safe_readable, config_valid=valid)

  def rows(self, page: str, parked: bool) -> list[FeatureRow]:
    if page != "profiles":
      return []
    document, units, readable, valid_units, metric = self._source()
    allowed = self.owner.authority("preferences")
    repair_allowed = parked and self.owner.authority("parked_preferences")
    unavailable = "Saved settings are unavailable"
    dependencies = (("IsMetric", units),)
    if not readable:
      return [FeatureRow("", "Saved choices", "Unavailable", reason="Saved source cannot be read; no changes allowed")]
    try:
      preferences = SavedPreferences() if document is None else decode_preferences(document)
    except PreferenceError:
      return [FeatureRow("", "Saved choices", "Invalid", reason="Existing bytes remain unchanged until explicit reset"),
              FeatureRow(RESET, "Restore stop settings defaults", "", document,
                         available=repair_allowed, reason="Replaces the invalid document after review",
                         dependencies=dependencies)]
    option = preferences.cem
    defaults = decode_preferences(stock_document()).cem
    displayed = _display(option.model_stop_s)
    return [
      FeatureRow(PREFIX + "cem:stop_lights", "Stop lights", "On" if option.stop_lights else "Off",
                 document, ("Off", "On"), default_value="On" if defaults.stop_lights else "Off",
                 available=allowed, reason="" if allowed else unavailable, dependencies=dependencies),
      FeatureRow(PREFIX + "cem:model_stop_s", "Model stop time", displayed if valid_units else "Invalid saved units",
                 document, default_value=_display(defaults.model_stop_s), step=0.1 if valid_units else 0.0,
                 minimum=0.0, maximum=max(field_limit("cem", "model_stop_s", metric), float(displayed)),
                 unit="s" if valid_units else "", available=allowed and valid_units,
                 reason=("Invalid saved units" if not valid_units else "" if allowed else unavailable),
                 dependencies=dependencies, display_unit="s" if valid_units else "", level=SettingLevel.ADVANCED),
    ]

  def apply(self, request: FeatureSettingsRequest) -> bool:
    if request.key.startswith(BUTTON_PREFIX):
      key = request.key.removeprefix(BUTTON_PREFIX)
      if key not in (*MEDIA_KEYS, *DISTANCE_KEYS) or not request.vehicle_fingerprint or request.capability is None:
        return False
      cp = self.owner.vehicle_params()
      switchback_only = key in MEDIA_KEYS and cp is not None and not cp.openpilotLongitudinalControl
      if switchback_only and request.value not in ("Off", "Switchback Mode"):
        return False
      def authorized_button() -> bool:
        return bool(self.owner.vehicle_fingerprint() == request.vehicle_fingerprint and
                    (media_capability(self.owner.vehicle_params(), switchback_only=True) if switchback_only else
                     assignment_capability(self.owner.vehicle_params(), key)) == request.capability and
                    self.owner.authority("switchback_wheel" if switchback_only else "conditional_wheel"))
      result = commit_assignment(self.owner.params, key=key, choice=request.value,
                                 expected=request.expected, dependencies=request.dependencies,
                                 authorized=authorized_button)
      return result.committed and result.verified
    if request.key not in (RESET, PREFIX + "cem:stop_lights", PREFIX + "cem:model_stop_s"):
      return False
    document, units, readable, valid_units, metric = self._source()
    if not readable or request.expected != document or request.dependencies != (("IsMetric", units),):
      return False

    def authorized() -> bool:
      return self.owner.authority("parked_preferences" if request.key == RESET else "preferences")

    try:
      if request.key == RESET:
        if request.value != "confirm" or not request.confirmation or document is None:
          return False
        try:
          decode_preferences(document)
          return False
        except PreferenceError:
          raw = stock_document()
      else:
        preferences = SavedPreferences() if document is None else decode_preferences(document)
        unit = "s" if request.key.endswith(":model_stop_s") else ""
        if not valid_units or request.display_unit != unit:
          return False
        raw = edit(preferences, request.key, request.value, metric=metric)
    except (PreferenceError, ValueError, TypeError, OverflowError):
      return False
    result = commit(self.owner.params, raw, document, units, authorized)
    return result.committed and result.verified
