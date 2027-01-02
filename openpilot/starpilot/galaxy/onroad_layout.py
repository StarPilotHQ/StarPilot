import copy
import hashlib
import json
from collections.abc import Callable

from openpilot.starpilot.saved_document import commit_exact
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.ui.appearance_owner import AppearanceOwner
from openpilot.starpilot.ui.appearance_preferences import read_lead_info
from openpilot.starpilot.ui.feature_settings_state import FeatureSettingsRequest
from openpilot.starpilot.ui.onroad_customization import (
  MAX_BYTES, PARAM_KEY, customization_metadata, decode_document, default_document, road_card_widget, validate_document,
)
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.wheel_rotation import read_rotation, take_rotation, write_rotation
from openpilot.starpilot.galaxy.setting_descriptions import description

# Display preferences edited with the layout but saved in their own params. Groups order the editor.
DISPLAY_GROUPS = {
  "DeveloperSidebar": "Big layout",
  "ShowBrakeStatus": "widget", "WheelBrakeLights": "widget", "StockConfidenceBallWidget": "widget",
  "HideLeadMarker": "Lead car", "LeadInfo": "Lead car",
  "CameraView": "Camera (Small layout)", "DriverCamera": "Camera (Small layout)",
  "HidePersonalityAlerts": "Alerts and borders", "SignalMetrics": "Alerts and borders", "BlindSpotMetrics": "Alerts and borders",
}


class LayoutChanged(Exception):
  pass


def _road_cards():
  from openpilot.starpilot.galaxy import zerog_panels
  try:
    return zerog_panels.road_cards()
  except (OSError, ValueError, TypeError, KeyError, AttributeError):
    # A damaged module must not lock the user out of the layout editor.
    return {}


def add_road_cards(name, profile, layout, defaults, order, cards, *, viewport=None):
  for key in layout.keys() - profile["widgets"].keys() - cards.keys():
    del layout[key]
    if order is not None:
      order.remove(key)
  for key, card in cards.items():
    widget = road_card_widget(name, card["side"], card, viewport=viewport)
    profile["widgets"][key] = {**widget, **card, "colors": {}}
    defaults[key] = widget["default"].copy()
    saved = layout.get(key, {})
    # Keep position and visibility across upgrades from fixed cards or changes of shape.
    placed = layout[key] = {field: saved.get(field, value) for field, value in defaults[key].items()}
    bounds = widget.get("bounds", profile["bounds"])
    for axis, extent in (("x", "width"), ("y", "height")):
      size = placed.get("size", placed.get(extent))
      placed[axis] = min(placed[axis], bounds[axis] + bounds[extent] - size)
    for stack in (profile["widgetOrder"], order):
      if stack is not None and key not in stack:
        stack.insert(stack.index("car_exit") if viewport else len(stack), key)


def validate_road_cards(layout, cards):
  if ({key for key in layout if key.startswith("zerog_")} != cards.keys() or
      any(("size" in layout[key]) != (card.get("shape") == "round") for key, card in cards.items())):
    raise ValueError("Invalid ZeroG road cards")


def retain_road_cards(layout, order, previous, cards):
  dormant = [key for key in previous if key.startswith("zerog_") and key not in cards]
  for key in dormant[:2 - len(cards)]:
    layout[key] = previous[key]
    if order is not None:
      order.insert(order.index("car_exit") if "car_exit" in order else len(order), key)


def _revision(raw: bytes | None, rows=(), rotation: bytes | None = None, cards=None) -> str:
  digest = hashlib.sha256(b"\x00" if raw is None else b"\x01" + raw)
  digest.update(b"\x00" if rotation is None else b"\x01" + rotation)
  for row in rows:
    digest.update(repr((row.key, row.source, row.related_source, row.dependencies)).encode())
  if cards:
    digest.update(json.dumps(cards, sort_keys=True).encode())
  return digest.hexdigest()


class OnroadLayoutOwner:
  def __init__(self, params, parked: Callable[[], bool], vehicle_params=lambda: None):
    self.params = params
    self.parked = parked
    self.vehicle_params = vehicle_params

  def _display_rows(self):
    rows = AppearanceOwner(self.params, self.parked, self.vehicle_params).snapshot(Profile.COMPACT, include_large=True).rows
    order = list(DISPLAY_GROUPS)
    return tuple(sorted((row for row in rows if row.key in DISPLAY_GROUPS), key=lambda row: order.index(row.key)))

  def snapshot(self) -> dict:
    raw, readable = read_saved(self.params, PARAM_KEY, MAX_BYTES)
    valid = readable
    document = default_document()
    if raw is not None:
      try:
        document = decode_document(raw)
      except (ValueError, TypeError, UnicodeError, RecursionError):
        valid = False
    rotation, rotation_readable = read_rotation(self.params)
    take_rotation(document)
    if rotation_readable and rotation == b'1':
      document['layouts']['large']['steering_wheel']['rotate'] = True
    parked = self.parked()
    rows = self._display_rows()
    lead_readable = read_lead_info(self.params).readable
    # The editor merges these into its draft as document["display"]; the saved layout never holds them.
    display = {
      "rows": [{"key": row.key, "label": row.label, "group": DISPLAY_GROUPS[row.key], "choices": list(row.choices),
                # Lead info follows the draft's Lead indicator, not the saved one.
                "available": row.available or row.key == "LeadInfo" and parked and lead_readable and bool(row.choices),
                "reason": description(row), "requires": "HideLeadMarker" if row.key == "LeadInfo" else ""} for row in rows],
      "values": {row.key: row.value for row in rows},
      "defaults": {row.key: row.default_value for row in rows if row.default_value is not None},
    }
    from openpilot.starpilot.car.ford.rear_fog import main_bus
    metadata = customization_metadata()
    for profile in metadata["profiles"].values():
      profile["widgets"]["rear_fog"]["hidden"] = main_bus(self.vehicle_params()) is None
    cards = _road_cards()
    defaults = default_document()
    for name, profile in metadata["profiles"].items():
      add_road_cards(name, profile, document["layouts"][name], defaults["layouts"][name], document.get("widgetOrder", {}).get(name), cards)
    return {"document": document, "defaults": defaults, "revision": _revision(raw, rows, rotation, cards),
            "metadata": metadata, "editable": readable and rotation_readable and parked, "valid": valid,
            "activeProfile": None, "display": display, "failed": []}

  def save(self, payload: dict, *, session_valid: Callable[[], bool]) -> dict:
    if (type(payload) is not dict or set(payload) != {"revision", "document"} or type(payload["revision"]) is not str or
        type(payload["document"]) is not dict):
      raise ValueError("Invalid layout request")
    document = copy.copy(payload["document"])
    display = document.pop("display", {})
    rows = {row.key: row for row in self._display_rows()}
    if (type(display) is not dict or not display.keys() <= rows.keys() or
        display.get("ShowBrakeStatus") == display.get("WheelBrakeLights") == "On" or
        any(type(value) is not str or value != rows[key].value and value not in rows[key].choices
            for key, value in display.items())):
      raise ValueError("Invalid display preferences")
    document = validate_document(document)
    rotate = take_rotation(document)
    source, readable = read_saved(self.params, PARAM_KEY, MAX_BYTES)
    rotation, rotation_readable = read_rotation(self.params)
    if not readable or not rotation_readable:
      raise OSError("Saved layout is unavailable")
    cards = _road_cards()
    if payload["revision"] != _revision(source, tuple(rows.values()), rotation, cards):
      raise LayoutChanged("Saved layout changed; reload before saving")
    for layout in document["layouts"].values():
      validate_road_cards(layout, cards)

    # Keep disabled cards' positions until an active card needs the space.
    if source and b'"zerog_' in source and len(cards) < 2:
      try:
        previous = decode_document(source)
      except (ValueError, TypeError, UnicodeError, RecursionError):
        previous = None
      if previous:
        for name, layout in document["layouts"].items():
          retain_road_cards(layout, document.get("widgetOrder", {}).get(name), previous["layouts"][name], cards)
    encoded = json.dumps(document, separators=(",", ":"), allow_nan=False).encode()
    if len(encoded) > MAX_BYTES:
      raise ValueError("Layout is too large")

    def authorized():
      return session_valid() and self.parked()

    # Rotation-only saves must not rewrite or create the layout document.
    layout_changed = encoded != source
    if layout_changed and rotate != (rotation == b'1'):
      try:
        current = decode_document(source) if source is not None else default_document()
        take_rotation(current)
        layout_changed = current != document
      except (ValueError, TypeError, UnicodeError, RecursionError):
        pass
    if layout_changed:
      result = commit_exact(self.params, key=PARAM_KEY, max_bytes=MAX_BYTES, raw=encoded, expected=source,
                            authorized=lambda: authorized() and read_rotation(self.params) == (rotation, True),
                            temp_prefix=".onroad-layout-")
      if not result.committed or not result.verified:
        raise LayoutChanged("Layout could not be saved; check that the device is parked and reload")
    elif not authorized():
      raise LayoutChanged("Layout could not be saved; check that the device is parked and reload")
    expected_layout = encoded if layout_changed else source
    failed = []
    if rotate != (rotation == b'1'):
      if not write_rotation(self.params, rotate, rotation,
                            lambda: authorized() and read_saved(self.params, PARAM_KEY, MAX_BYTES) == (expected_layout, True)):
        failed.append("Rotate with steering")
    failed += self._save_display(display, rows, session_valid)
    return {**self.snapshot(), "failed": failed}

  def disable_map(self, session_valid: Callable[[], bool]) -> bool:
    """Turn the Big-screen map off when Android Auto has taken it; True when it was on."""
    raw, readable = read_saved(self.params, PARAM_KEY, MAX_BYTES)
    if not readable or raw is None:
      return False
    try:
      document = json.loads(raw)
      placed = document["layouts"]["large"]["nav_map"]
    except (ValueError, KeyError, TypeError):
      return False
    if type(placed) is not dict or placed.get("enabled") is not True:
      return False
    placed["enabled"] = False
    result = commit_exact(self.params, key=PARAM_KEY, max_bytes=MAX_BYTES,
                          raw=json.dumps(document, separators=(",", ":"), allow_nan=False).encode(), expected=raw,
                          authorized=lambda: session_valid() and self.parked(), temp_prefix=".onroad-layout-")
    return bool(result.committed and result.verified)

  def _save_display(self, display, rows, session_valid) -> list[str]:
    changes = [key for key, value in display.items() if value != rows[key].value]
    # Lead info can change only while the Lead indicator is shown.
    if "HideLeadMarker" in changes and "LeadInfo" in changes:
      changes.remove("LeadInfo")
      changes.insert(changes.index("HideLeadMarker") + (display["HideLeadMarker"] == "On"), "LeadInfo")
    owner = AppearanceOwner(self.params, lambda: session_valid() and self.parked(), self.vehicle_params)
    failed = []
    for key in changes:
      row = {row.key: row for row in self._display_rows()}[key]
      request = FeatureSettingsRequest(key, row.source, display[key], related_source=row.related_source,
                                       dependencies=row.dependencies)
      if not row.available or not owner.apply(request):
        failed.append(row.label)
    return failed
