"""Finite legacy-key mapping to current authoritative settings owners."""

import hashlib

from openpilot.starpilot.favorites.state import FavoriteAction
from openpilot.starpilot.ui.feature_settings_state import row_change

BOOKMARK = "__starpilot_controller_action__:bookmark"
INCREASE_SPEED = "__starpilot_controller_action__:increase_speed"
DECREASE_SPEED = "__starpilot_controller_action__:decrease_speed"
FORCE_COAST = "__starpilot_controller_action__:force_coast"
PULSE_GLIDE = "__starpilot_controller_action__:pulse_and_glide"
DISENGAGE = "__starpilot_controller_action__:disengage_openpilot"
TOGGLE_AOL = "__starpilot_controller_action__:toggle_aol"
SET_SPEED = "__starpilot_controller_action__:set_speed"
ACCEPT_LIMIT = "__starpilot_controller_action__:accept_speed_limit"
REJECT_LIMIT = "__starpilot_controller_action__:reject_speed_limit"
SELFIE = "__starpilot_controller_action__:selfie"
EXPERIMENTAL = "ExperimentalMode"
SCREEN_OFF = "__starpilot_controller_action__:toggle_screen_off"
END_NAVIGATION = "__starpilot_controller_action__:end_navigation"
NAVIGATE_TO = "__starpilot_controller_action__:navigate_to:"
TRAFFIC = "__starpilot_controller_action__:traffic_mode"
SWITCHBACK = "__starpilot_controller_action__:switchback_mode"
CYCLE_PERSONALITY = "__starpilot_controller_action__:cycle_driving_personality"

# Saved preference shortcuts retain the current owner's authority and dependencies.
FEATURE_KEYS = {
  "slc": ("SpeedLimitController", "ShowSpeedLimits", "SLCConfirmation"),
  "lane": ("LaneCentering", "LaneCenteringPauseOnSignal"),
  "curve": ("CurveSpeedController", "CurveSpeedControllerNoLead", "ShowCSCStatus"),
  "aol": ("AlwaysOnLateral", "NostalgiaMode"),
  "profiles": ("CustomPersonalities",),
}
ACTION_LABELS = {"SLCConfirmation": "Change Limit Confirmation Mode"}
# Slots saved with a retired visibility key stay assigned and read as unavailable.
APPEARANCE_KEYS = ("DriverCamera", "StockConfidenceBallWidget", "HideLeadMarker", "LeadInfo", "SignalMetrics", "BlindSpotMetrics",
                   "CameraView")


def _row_action(row, apply, section):
  request = row_change(row)
  allowed = (row.available and not row.repair_value and row.value in row.choices and
             2 <= len(row.choices) <= 5 and request is not None and not request.confirmation)
  token = hashlib.sha256(repr(row).encode()).hexdigest()
  return FavoriteAction(row.key, ACTION_LABELS.get(row.key, row.label), "toggle" if row.choices == ("Off", "On") else "enum", row.value,
                        allowed, "" if allowed else row.reason or "Available while parked with the required feature enabled",
                        token, (lambda: apply(request)) if allowed else None, section)


def mapped_actions(feature_snapshot, feature_apply, appearance_snapshot, appearance_apply, *, requested_keys=None):
  actions = {}
  for page, keys in FEATURE_KEYS.items():
    if requested_keys is not None and not requested_keys.intersection(keys):
      continue
    state = feature_snapshot(page)
    for row in state.rows:
      if row.key in keys and (requested_keys is None or row.key in requested_keys):
        actions[row.key] = _row_action(row, feature_apply, state.title)
  if requested_keys is None or requested_keys.intersection(APPEARANCE_KEYS):
    appearance = appearance_snapshot()
    for row in appearance.rows:
      if row.key in APPEARANCE_KEYS and (requested_keys is None or row.key in requested_keys):
        actions[row.key] = _row_action(row, appearance_apply, "Visual")
  actions[BOOKMARK] = FavoriteAction(BOOKMARK, "Bookmark", reason="Use this control on the device")
  actions[END_NAVIGATION] = FavoriteAction(END_NAVIGATION, "End Navigation", reason="No active navigation route", section="Navigation")
  actions[CYCLE_PERSONALITY] = FavoriteAction(CYCLE_PERSONALITY, "Cycle Driving Personality", kind="enum", state_label="On device",
                                            reason="Use this control on the device")
  for key, label in ((INCREASE_SPEED, "Increase Set Speed"), (DECREASE_SPEED, "Decrease Set Speed"),
                     (SET_SPEED, "Set Speed To"), (ACCEPT_LIMIT, "Accept Speed Limit"),
                     (REJECT_LIMIT, "Reject Speed Limit"), (FORCE_COAST, "Force Coasting"),
                     (PULSE_GLIDE, "Pulse and Glide"), (DISENGAGE, "Disengage Openpilot"),
                     (TOGGLE_AOL, "Toggle AOL"),
                     (TRAFFIC, "Traffic Mode"), (SWITCHBACK, "Switchback Mode"), (SCREEN_OFF, "Toggle Screen Off"), (SELFIE, "Selfie")):
    actions[key] = FavoriteAction(key, label, kind="toggle" if key in (TRAFFIC, SWITCHBACK, SCREEN_OFF) else "action",
                                  reason="Use the qualified control on the device", section="Driving")
  return actions if requested_keys is None else {key: action for key, action in actions.items() if key in requested_keys}


def end_navigation_action(owner, authorized):
  action = FavoriteAction(END_NAVIGATION, "End Navigation", reason="No active navigation route", section="Navigation")
  try:
    route = owner.read_routing()
    if route["destination"] is None:
      return action
  except (OSError, ValueError):
    return FavoriteAction(END_NAVIGATION, action.label, reason="Navigation is unavailable", section=action.section)
  revision = route["revision"]

  def end_navigation():
    if not authorized():
      return False
    try:
      owner.clear(revision, authorized)
    except (OSError, ValueError):
      return False
    return True

  return FavoriteAction(END_NAVIGATION, action.label, available=True, reason="", token=revision,
                        invoke=end_navigation, section=action.section)


def saved_navigation_actions(owner, authorized):
  try:
    settings = owner.read()
  except (OSError, ValueError):
    return {}
  if not settings["favorites"]:
    return {}
  revision = settings["revision"]
  available = bool(settings["enabled"] and settings["token"] and authorized())

  def navigate(identity):
    if not authorized():
      return False
    try:
      owner.select_favorite(identity, revision, authorized)
    except (OSError, ValueError):
      return False
    return True

  actions = {}
  for place in settings["favorites"]:
    key = NAVIGATE_TO + place["id"]
    name = ''.join(char if char.isprintable() else ' ' for char in place["name"]).strip()[:32]
    prefix = place["label"].title() + ": " if "label" in place else ""
    actions[key] = FavoriteAction(key, f"Go to {prefix}{name or 'Saved place'}", available=available, token=revision,
                                  invoke=lambda identity=place["id"]: navigate(identity), section="Navigation")
  return actions
