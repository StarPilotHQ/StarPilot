from dataclasses import replace

from openpilot.common.hardware import HARDWARE
from openpilot.starpilot.favorites import actions as favorite_actions
from openpilot.starpilot.favorites.actions import SET_SPEED, mapped_actions, saved_navigation_actions
from openpilot.starpilot.favorites.layout_actions import layout_actions
from openpilot.starpilot.favorites.owner import FavoritesOwner
from openpilot.starpilot.favorites.zerog_shortcuts import shortcuts
from openpilot.starpilot.galaxy.settings import ALPHA_LONG_NOTICE, SettingsGateway
from openpilot.starpilot.navigation.owner import NavigationOwner


def _can_assign(option, old, new):
  if option.reason != ALPHA_LONG_NOTICE:
    return True
  # Preserve existing shortcuts on unrelated saves. Clearing, replacing and disabling remain possible.
  return (new["key"] == old["key"] and new.get("value") == old.get("value") and
          (not new["enabled"] or old["enabled"]) and (not new["show_onroad"] or old["show_onroad"]))


class FavoritesGateway:
  def __init__(self, params, context=None):
    self.settings = SettingsGateway(params, context)
    self.owner = FavoritesOwner(params, self.actions, lambda: True)
    self.navigation = NavigationOwner()

  def close(self):
    self.settings.close()
    self.navigation.close()

  def actions(self):
    context = self.settings.context.sample()
    locked = set()
    alpha_off = False

    def feature_state(page):
      nonlocal alpha_off
      state, page_locked, _, page_off, _ = self.settings._state_marks(page, context)
      locked.update(page_locked)
      alpha_off = alpha_off or page_off
      return state
    actions = mapped_actions(feature_state, lambda _request: False,
                             lambda: self.settings._state("appearance", context), lambda _request: False)
    # When the loaded vehicle configuration lacks Alpha Longitudinal, say so on the settings and driving actions it blocks.
    if alpha_off:
      speed = {favorite_actions.EXPERIMENTAL, favorite_actions.CYCLE_PERSONALITY, favorite_actions.INCREASE_SPEED,
               favorite_actions.DECREASE_SPEED, favorite_actions.SET_SPEED, favorite_actions.FORCE_COAST,
               favorite_actions.PULSE_GLIDE, favorite_actions.TRAFFIC, favorite_actions.ACCEPT_LIMIT,
               favorite_actions.REJECT_LIMIT}
      actions = {key: replace(action, available=False, reason=ALPHA_LONG_NOTICE) if key in locked or key in speed else action
                 for key, action in actions.items()}
    # Galaxy only assigns slots; the device's own profile decides which layout a toggle edits.
    profile = "compact" if HARDWARE.get_device_type() == "mici" else "large"
    actions.update(layout_actions(self.settings.params, profile, lambda: False))
    actions.update(saved_navigation_actions(self.navigation, lambda: False))
    actions.update(shortcuts())
    return actions

  def snapshot(self):
    return project_snapshot(self.owner.snapshot())

  def save(self, payload, *, session_valid):
    if type(payload) is not dict or set(payload) != {"revision", "slots"}:
      raise ValueError("Invalid Quick Select request")
    return project_snapshot(self.owner.save(payload["slots"], payload["revision"], authorized=session_valid, can_assign=_can_assign))


def project_snapshot(snapshot):
  return {
    "slots": [{"enabled": slot.enabled, "show_onroad": slot.show_onroad, "key": slot.key, "label": slot.label[:32],
               **({"value": slot.value} if slot.key == SET_SPEED else {})} for slot in snapshot.slots],
    "states": [{"index": slot.index, "kind": slot.kind, "stateLabel": slot.state_label,
                "available": slot.available, "reason": slot.reason} for slot in snapshot.slots],
    "options": [{"key": option.key, "label": option.label, "kind": option.kind, "section": option.section,
                 "stateLabel": option.state_label, "available": option.available, "reason": option.reason,
                 **({"alphaLong": True} if option.reason == ALPHA_LONG_NOTICE else {})} for option in snapshot.options],
    "revision": snapshot.revision, "editable": snapshot.configurable, "valid": snapshot.valid,
  }
