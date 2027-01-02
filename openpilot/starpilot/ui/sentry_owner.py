"""Saved Sentry motion choices, separate from actual parked sensor arming."""

from collections.abc import Callable
from dataclasses import replace
import math

from openpilot.starpilot.sentry_mode.actions import WriteResult, commit
from openpilot.starpilot.sentry_mode.policy import Settings
from openpilot.starpilot.sentry_mode.status import STATES, RuntimeStatus
from openpilot.starpilot.sentry_mode.preferences import ALERT_DEFAULTS, LIMITS, MAX_QUIET_WIFI, Preferences, encode, read_preferences
from openpilot.starpilot.ui.feature_settings_state import FeatureRow, FeatureSettingsRequest, FeatureSettingsState


RESET = "sentry:reset"
ENABLED = "sentry:enabled"
LIVE = "sentry:live"
SENSITIVITY = "sentry:sensitivity"
WARNING = "sentry:warning"
COOLDOWN = "sentry:cooldown"
WIFI = "sentry:wifi:"  # followed by the saved network's ID
# Saved acceleration changes in m/s² for sensitivity 1 to 10. A still car reads up to about 0.018.
SENSITIVITY_LEVELS = (0.5, 0.35, 0.25, 0.17, 0.12, 0.08, 0.06, 0.04, 0.03, 0.02)
# Saved jolts in hundredths of g for bump sensitivity 1 to 10.
BUMP_LEVELS = (100, 80, 60, 45, 35, 30, 25, 20, 15, 10)
EXTRAS = {"sentry:vehicle": "Vehicle approaching", "sentry:obstruction": "Camera view obscured", "sentry:cabin": "Record cabin video"}
NUMERIC = {
  "person_score": "Minimum person score", "growth": "Person approach size increase", "duration": "Lingering time",
  "vehicle_score": "Minimum vehicle score", "vehicle_growth": "Vehicle approach size increase",
  "obstruction_delay": "Limited visibility delay", "threshold": "Bump sensitivity",
}
ALERTS = {"sentry:approach": "Person approaching", "sentry:linger": "Person lingering", "sentry:impact": "Strong movement alerts"}


def sensitivity_level(threshold: float, levels: tuple[float, ...] = SENSITIVITY_LEVELS) -> int:
  """The closest level, for values saved before there were levels."""
  return 1 + min(range(len(levels)), key=lambda i: abs(math.log(levels[i] / threshold)))


class SentryOwner:
  def __init__(self, params, parked: Callable[[], bool], *, status: RuntimeStatus | None = None,
               networks: Callable[[], dict[str, str]] = dict):
    self.params, self.parked = params, parked
    self.networks = networks  # names of the saved Wi-Fi networks by ID
    self.last_write = WriteResult(False, False)
    self.status = status if status is not None else RuntimeStatus()

  def snapshot(self) -> FeatureSettingsState:
    saved = read_preferences(self.params)
    parked = self.parked()
    allowed = parked and saved.readable
    label, reason = self.status.runtime_snapshot(saved)
    if not parked and (label == "Monitoring motion" or label.startswith("Arming")):
      label, reason = "Not armed", "Waiting for confirmation that the car is parked"
    elif not parked and label == "Waiting for monitor":
      label, reason = STATES["disabled_onroad"]
    status = f"{label}: {reason}."
    monitor = f"{status} Motion events can include camera snapshots. Notification settings are in Cameras & Monitoring."
    rows: list[FeatureRow] = []
    if not saved.readable:
      rows.append(FeatureRow("", "Saved motion settings", "Unavailable",
                             reason="Saved source cannot be read; no changes allowed"))
    elif not saved.valid:
      rows.extend((FeatureRow("", "Saved motion settings", "Invalid",
                              reason="Existing saved bytes remain unchanged until explicit reset"),
                   FeatureRow(RESET, "Reset saved motion settings", "Off and defaults", saved.raw,
                              available=allowed, reason="Replaces invalid motion settings with Off and defaults")))
    else:
      settings = saved.preferences.settings
      reason = "See monitor status above" if allowed else "Turn off the vehicle to change Sentry settings"
      rows.extend((FeatureRow(ENABLED, "Use parked motion monitoring", "On" if saved.preferences.enabled else "Off",
                              saved.raw, ("Off", "On"), available=allowed, reason=reason),
                   FeatureRow(LIVE, "Enhanced Sentry", "On" if saved.preferences.live else "Off", saved.raw, ("Off", "On"),
                              available=allowed and saved.preferences.enabled,
                              reason=("Keeps the wide camera recording and checks for people. Uses more battery." if saved.preferences.enabled
                                      else "Enable parked motion monitoring first") if allowed else reason),
                   FeatureRow(SENSITIVITY, "Motion sensitivity", str(sensitivity_level(settings.sensitivity)), saved.raw,
                              step=1, minimum=1, maximum=len(SENSITIVITY_LEVELS), available=allowed,
                              reason="Higher values detect smaller movements" if allowed else reason),
                   FeatureRow(WARNING, "Warning persistence", f"{settings.warning_time_seconds:.1f}", saved.raw,
                              step=0.1, minimum=0.1, maximum=10.0, unit="s", available=allowed,
                              reason="Controls how much motion is needed before a warning" if allowed else reason)))
      if saved.preferences.enabled:
        default, low, high, step, unit = LIMITS["cooldown"]
        rows.append(FeatureRow(COOLDOWN, "Cooldown between events", str(saved.preferences.cooldown), saved.raw,
                               step=step, minimum=low, maximum=high, unit=unit, available=allowed, default_value=str(default),
                               reason="0 saves every event" if allowed else reason))
        rows.extend(FeatureRow(WIFI + network, f"Pause on {name}", "On" if network in saved.preferences.quiet_wifi else "Off",
                               saved.raw, ("Off", "On"), available=allowed, default_value="Off", reason="" if allowed else reason)
                    for network, name in self.networks().items())
      if saved.preferences.live and saved.preferences.enabled:
        for field, label in NUMERIC.items():
          default, low, high, step, unit = LIMITS[field]
          value = getattr(saved.preferences, field)
          evidence = "Higher values require stronger evidence"
          if field == "threshold":
            value, default = sensitivity_level(value, BUMP_LEVELS), sensitivity_level(default, BUMP_LEVELS)
            low, high, step, unit, evidence = 1, len(BUMP_LEVELS), 1, "", "Higher values detect smaller bumps"
          rows.append(FeatureRow("sentry:" + field, label, str(value), saved.raw,
                                 step=step, minimum=low, maximum=high, unit=unit, available=allowed,
                                 default_value=str(default), reason=evidence if allowed else reason))
        for key, label in (EXTRAS | ALERTS).items():
          value = getattr(saved.preferences, key.split(":")[1])
          rows.append(FeatureRow(key, label, "On" if value else "Off", saved.raw, ("Off", "On"), available=allowed,
                                 reason=("Saves interior footage with events" if key == "sentry:cabin" else
                                         "Send through enabled motion channels") if allowed else reason))
    initial = Preferences()
    defaults = {ENABLED: 'Off', LIVE: 'Off', SENSITIVITY: str(sensitivity_level(initial.settings.sensitivity)),
                WARNING: f'{initial.settings.warning_time_seconds:.1f}'}
    defaults.update({f"sentry:{key}": "On" if default else "Off" for key, default in ALERT_DEFAULTS.items()})
    rows = [replace(row, default_value=defaults[row.key]) if row.key in defaults else row for row in rows]
    return FeatureSettingsState(page="sentry", title="Sentry motion settings",
                                subtitle=monitor, subtitle_accent=status,
                                subtitle_tone="ok" if label == "Monitoring motion" else "warn",
                                rows=tuple(rows), parked=parked)

  def apply(self, request: FeatureSettingsRequest) -> bool:
    self.last_write = WriteResult(False, False)
    if not request.confirmation or not self.parked():
      return False
    saved = read_preferences(self.params)
    if not saved.readable or saved.raw != request.expected:
      return False
    if request.key == RESET:
      if saved.valid or saved.raw is None or request.value != "confirm":
        return False
      target = Preferences()
    else:
      if not saved.valid:
        return False
      preferences = saved.preferences
      if request.key == ENABLED:
        if request.value not in ("On", "Off"):
          return False
        target = replace(preferences, enabled=request.value == "On")
      elif request.key == LIVE:
        if not preferences.enabled or request.value not in ("On", "Off"):
          return False
        target = replace(preferences, live=request.value == "On")
      elif request.key in {"sentry:" + field for field in LIMITS}:
        field = request.key.split(":")[1]
        low, high = (1, len(BUMP_LEVELS)) if field == "threshold" else LIMITS[field][1:3]
        try:
          value = float(request.value)
        except (TypeError, ValueError, OverflowError):
          return False
        if not preferences.enabled or not (preferences.live or field == "cooldown") or not value.is_integer() or not low <= value <= high:
          return False
        target = replace(preferences, **{field: BUMP_LEVELS[int(value) - 1] if field == "threshold" else int(value)})
      elif request.key.startswith(WIFI):
        network, known = request.key.removeprefix(WIFI), self.networks()
        if not preferences.enabled or network not in known or request.value not in ("On", "Off"):
          return False
        chosen = ({*preferences.quiet_wifi} & {*known}) - {network} | ({network} if request.value == "On" else set())
        if len(chosen) > MAX_QUIET_WIFI:
          return False
        target = replace(preferences, quiet_wifi=tuple(sorted(chosen)))
      elif request.key in ALERTS or request.key in EXTRAS:
        if not preferences.enabled or not preferences.live or request.value not in ("On", "Off"):
          return False
        target = replace(preferences, **{request.key.split(":")[1]: request.value == "On"})
      elif request.key in (SENSITIVITY, WARNING):
        try:
          number = float(request.value)
          if request.key == SENSITIVITY:
            if not number.is_integer() or not 1 <= number <= len(SENSITIVITY_LEVELS):
              return False
            settings = Settings(SENSITIVITY_LEVELS[int(number) - 1], preferences.settings.warning_time_seconds)
          else:
            settings = Settings(preferences.settings.sensitivity, number)
        except (ValueError, TypeError, OverflowError):
          return False
        target = replace(preferences, settings=settings)
      else:
        return False
    self.last_write = commit(self.params, encode(target), saved.raw, self.parked)
    return self.last_write.verified
