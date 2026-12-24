"""Settings that only take effect after the car or the comma restarts, and saved changes still waiting for one.

CAR: usually read when the driving processes start. Aggressive Cooling is loaded by hardwared at ignition
or startup and can still be pending while the car is in Offroad mode.
COMMA: read once by a process that runs all the time (or at boot), so the comma has to restart.

A waiting change is cleared by evidence, not by time: a new boot id for the comma; a new boot id or a changed
RouteCount (loggerd counts every drive start) for the car. A car setting changed while the car is on without needing a
restart (a switch turned Off, say) is kept quietly until then, so the value the drive started with is not forgotten.
"""

from openpilot.starpilot.car.hyundai.settings import AEB_ICON_KEYS
import hashlib
import json
import os
import threading
import time
from pathlib import Path

from openpilot.starpilot.parked_evidence import host_parked

CAR, COMMA = "car", "comma"
QUIET = "quiet"  # remembers the value this drive started with; never shown
KINDS = (CAR, COMMA, QUIET)

# When the restart is needed. ALWAYS: every change. TURNING_ON: only turning the switch On (turning it Off is
# live). STARTUP_ACTIONS: a button moved to or from an action that card fixes at startup.
ALWAYS, TURNING_ON, STARTUP_ACTIONS = "always", "on", "startup-actions"
# Wheel pause/AOL actions (wheel_actions.ACTIONS 3, 4, 9) and the Tesla three-finger tap's AOL choice (TeslaAOLScreenTap).
STARTUP_ACTION_LABELS = frozenset(("Pause steering", "Pause longitudinal", "Toggle AOL", "Always On Lateral on/off"))
# Action rows save the same word every time; each press is a change.
ACTION_VALUES = frozenset(("Reset", "confirm"))

# Galaxy row keys that take effect on a new drive or a comma reboot.
NEEDS: dict[str, tuple[str, str]] = {
  # Steering: read once when controlsd, card or the panda safety setting start.
  "LateralControllerSelection": (CAR, ALWAYS),
  "TurnAssist": (CAR, ALWAYS),
  "TeslaAOLDisengageOnBrake": (CAR, ALWAYS),
  "TeslaCoopSteering": (CAR, ALWAYS),
  "ForceAutoTuneOff": (CAR, ALWAYS),
  "FordPrefSteerAngleCurvature": (CAR, ALWAYS),
  "torque_prepare_firestar": (CAR, ALWAYS),
  "torque_rebase": (CAR, ALWAYS),
  "torque_gain_rebase": (CAR, ALWAYS),
  "torque_reset": (CAR, ALWAYS),
  "torque_reset_profile": (CAR, ALWAYS),
  "LatSmoothSeconds": (CAR, ALWAYS),          # Subaru smoothing snapshot, frozen by card
  "SafeMode": (CAR, ALWAYS),
  "DeveloperUI": (CAR, ALWAYS),               # Subaru smoothing controls switch, same snapshot
  "AlwaysOnLateral": (CAR, TURNING_ON),
  "tesla_input:screen_three_finger_tap": (CAR, STARTUP_ACTIONS),
  # Alpha requests an onroad cycle itself. Keep the reminder until a new drive or reboot is observed.
  "AlphaLongitudinalEnabled": (CAR, ALWAYS),
  # Speed control: plannerd, radard or card fix these at startup.
  "UseStarPilotLongitudinalPlanner": (CAR, ALWAYS),
  "UseVOACC": (CAR, ALWAYS),
  "DisableOpenpilotLongitudinal": (CAR, ALWAYS),
  "RedneckCruise": (CAR, ALWAYS),
  "AutoResumeStopSigns": (CAR, ALWAYS),
  "AlwaysHoldEnhancedStops": (CAR, ALWAYS),
  **dict.fromkeys(AEB_ICON_KEYS.values(), (CAR, ALWAYS)),
  "SLCCruiseAdjustments": (CAR, ALWAYS),      # Hyundai CAN-FD factory ACC speed-limit marker
  "CurveSpeedController": (CAR, TURNING_ON),
  # Vehicle: CarParams, panda safety or controller setup at card start; hardwared at ignition on.
  "VoltSNG": (CAR, ALWAYS),
  "ToyotaAutoHold": (CAR, ALWAYS),
  "ToyotaDashDistanceSync": (CAR, ALWAYS),
  "ToyotaFarRadarLead": (CAR, ALWAYS),
  "EarlyRadarLead": (CAR, ALWAYS),
  "VolkswagenMuteClusterTakeover": (CAR, ALWAYS),
  "AggressiveCoolingEnabled": (CAR, ALWAYS),
  "RemapCancelToDistance": (CAR, ALWAYS),
  "SNGHack": (CAR, ALWAYS),
  "ToyotaEnhancedBsm": (CAR, ALWAYS),
  "JeepBrakeHold": (CAR, ALWAYS),
  "PacificaHybridEcoEnabled": (CAR, ALWAYS),
  "PacificaHybridEcoMaxFutureSpeed": (CAR, ALWAYS),
  "KonaRadarTesting": (CAR, ALWAYS),
  "SubaruAvhStartup": (CAR, ALWAYS),
  "SubaruStopStartOff": (CAR, ALWAYS),
  "SubaruSNG": (CAR, ALWAYS),
  "SubaruRedneckCruise": (CAR, ALWAYS),
  "preap_radar:mode": (CAR, ALWAYS),
  "preap_radar:offset": (CAR, ALWAYS),
  # Toyota tools page (saved outside the settings gateway; server.py records them).
  "LockDoors": (CAR, ALWAYS),
  "UnlockDoors": (CAR, ALWAYS),
  "SecOCKey": (CAR, ALWAYS),
  # Navigation page: plannerd reads the turn slowdown once at start.
  "navigation:turnSlowdownPercent": (CAR, ALWAYS),
  "GMAutoHold": (CAR, TURNING_ON),
  "VoltOnePedalMode": (CAR, TURNING_ON),
  # Panda ignition firmware is chosen when pandad starts.
  "RemoteStartBootsComma": (COMMA, ALWAYS),
  "HKGRemoteStartBootsComma": (COMMA, ALWAYS),
  "IgnoreIgnitionLine": (COMMA, ALWAYS),
  "TeslaWakeOnCAN": (COMMA, ALWAYS),
}

# Row-key families that share one reader.
PREFIX_NEEDS: tuple[tuple[str, tuple[str, str]], ...] = (
  ("longdev:", (CAR, ALWAYS)),            # read_tuning once in plannerd and controlsd
  ("torque:factor:", (CAR, ALWAYS)),      # TorqueHost exists only if overrides were saved at controlsd start
  ("torque:friction:", (CAR, ALWAYS)),
  ("torque:gain:", (CAR, ALWAYS)),        # gain owner created at startup; only GM refreshes it after that
  ("torque:surface:", (CAR, ALWAYS)),     # manual_coordinates.load at controlsd start
  ("wheel:", (CAR, STARTUP_ACTIONS)),     # pause and AOL axes fixed at card start; other actions are live
  ("model:", (CAR, ALWAYS)),              # Models page: modeld loads the chosen model at start ("for the next drive")
)

MAX_ITEMS = 64
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


def _rule(key) -> tuple[str, str] | None:
  if not isinstance(key, str):
    return None
  if key in NEEDS:
    return NEEDS[key]
  return next((rule for prefix, rule in PREFIX_NEEDS if key.startswith(prefix)), None)


def tracked(key: str) -> bool:
  return _rule(key) is not None


def need(key, before=None, after=None) -> str | None:
  """The restart a change from before to after needs, or None. Without values, whether any change might need one."""
  rule = _rule(key)
  if rule is None:
    return None
  kind, when = rule
  if when == TURNING_ON and after is not None:
    return kind if str(after) == "On" else None
  if when == STARTUP_ACTIONS and after is not None:
    return kind if str(before) in STARTUP_ACTION_LABELS or str(after) in STARTUP_ACTION_LABELS else None
  return kind


def same_value(a, b) -> bool:
  """Rows show numbers formatted ("0.50") while saves send them plain ("0.5"); action rows never match."""
  if str(b) in ACTION_VALUES:
    return False
  if str(a) == str(b):
    return True
  if len(str(a)) > 24 or len(str(b)) > 24:
    return False  # keys and documents, not numbers
  try:
    return float(a) == float(b)
  except (TypeError, ValueError):
    return False


def read_boot_id(path: Path = BOOT_ID) -> str:
  try:
    return path.read_text(encoding="ascii").strip()[:64]
  except (OSError, UnicodeDecodeError):
    return ""


def read_route_count(params) -> int | None:
  try:
    value = params.get("RouteCount", return_default=True)
    return int(value) if value is not None else None
  except (AttributeError, TypeError, ValueError, OSError, UnicodeDecodeError):
    return None


def read_car_on(params) -> bool | None:
  """True only while the driving processes run (manager writes IsOffroad = not started)."""
  from openpilot.starpilot.saved_source import read_saved
  raw, readable = read_saved(params, "IsOffroad", 8)
  return raw == b"0" if readable and raw in (b"0", b"1") else None


def cooling_matches(params) -> bool | None:
  """Compare the preference to the value actually loaded by hardwared."""
  from openpilot.starpilot.saved_source import read_saved
  try:
    active, ok = read_saved(params, "AggressiveCoolingActive", 8)
    saved, readable = read_saved(params, "AggressiveCoolingEnabled", 8)
  except (AttributeError, OSError, TypeError, ValueError):
    return None
  if ok and readable and active in (b"0", b"1") and saved in (None, b"0", b"1"):
    return active == (saved or b"0")
  return None


def with_cloud_restart(status: dict, cloud_status) -> dict:
  """The provider owns the pending choice, including changes outside Galaxy."""
  if host_parked():
    return status
  try:
    waiting = cloud_status().get("restartRequired") is True
  except (OSError, ValueError, RuntimeError, AttributeError, TypeError, KeyError):
    return status
  if waiting:
    item = {"key": "cloud:provider", "label": "Cloud provider", "kind": COMMA}
    return {**status, "items": [*status["items"], item]}
  return status


def default_path() -> Path:
  from openpilot.starpilot.storage import galaxy_storage_root
  return galaxy_storage_root() / "restart_needs.json"


class PendingRestarts:
  def __init__(self, params, path: Path | None = None, *, boot_id=read_boot_id, routes=read_route_count, car_on=read_car_on,
               clock=time.monotonic, cooling=cooling_matches):
    self.params, self._path, self.boot_id, self.routes, self.car_on, self.clock = params, path, boot_id, routes, car_on, clock
    self.cooling = cooling
    self.lock = threading.Lock()

  @property
  def path(self) -> Path:
    if self._path is None:
      self._path = default_path()
    return self._path

  def _load(self) -> list[dict]:
    try:
      raw = json.loads(self.path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
      return []
    items = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(items, list):
      return []
    return [item for item in items[:MAX_ITEMS] if isinstance(item, dict) and item.get("kind") in KINDS and
            isinstance(item.get("key"), str) and isinstance(item.get("label"), str)]

  def _store(self, items: list[dict]) -> None:
    path = self.path
    if not items:
      try:
        path.unlink()
      except FileNotFoundError:
        pass
      return
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp.write_text(json.dumps({"items": items[-MAX_ITEMS:]}, separators=(",", ":")), encoding="utf-8")
    os.replace(temp, path)

  @staticmethod
  def _comparison_value(key, value):
    # A Toyota security key must never be copied to the reminders file.
    if key == "SecOCKey" and value is not None:
      return "sha256:" + hashlib.sha256(str(value).encode()).hexdigest()
    return value

  def _waiting(self, stored: list[dict], boot: str, routes: int | None) -> list[dict]:
    waiting = []
    for item in stored:
      if self._applied(item, boot, routes):
        continue
      # Recover missing evidence without mistaking the first successful read for a restart.
      entry = dict(item)
      if not entry.get("boot") and boot:
        entry["boot"] = boot
      if entry.get("routes") is None and routes is not None:
        entry["routes"] = routes
      if entry["key"] == "SecOCKey" and not str(entry.get("running")).startswith("sha256:"):
        entry["running"] = self._comparison_value(entry["key"], entry.get("running"))
      waiting.append(entry)
    return waiting

  def _applied(self, item: dict, boot: str, routes: int | None) -> bool:
    rebooted = bool(boot and item.get("boot")) and item["boot"] != boot
    if item["key"] == "AggressiveCoolingEnabled":
      # RouteCount also advances on a software cycle without physical ignition.
      matched = self.cooling(self.params)
      return rebooted if matched is None else matched
    if item["kind"] == COMMA:
      return rebooted
    # A reboot restarts the driving processes too; RouteCount can also be reset lower, so any change counts.
    drove = routes is not None and isinstance(item.get("routes"), int) and routes != item["routes"]
    return rebooted or drove

  def record(self, key: str, label: str, before, after) -> str | None:
    """Remember a saved change that needs a restart; saving the running value again clears it."""
    if host_parked():
      return None
    rule = _rule(key)
    if rule is None:
      return None
    with self.lock:
      boot, routes = self.boot_id(), self.routes(self.params)
      stored = self._load()
      items = self._waiting(stored, boot, routes)
      previous = next((item for item in items if item["key"] == key), None)
      items = [item for item in items if item["key"] != key]
      running = previous.get("running") if previous is not None else self._comparison_value(key, before)
      after = self._comparison_value(key, after)
      if previous is not None:
        boot = boot or previous.get("boot", "")
        if routes is None:
          routes = previous.get("routes")
      changed = not same_value(running, after)
      kind = need(key, running, after) if changed else None
      car_on = self._car_on()
      if key == "AggressiveCoolingEnabled":
        # A powered car can be in Offroad mode. Retain the entry while hidden until
        # hardwared reads it at ignition, including changes made while in Park.
        matched = self.cooling(self.params)
        if matched is not None:
          kind = None if matched else CAR
          changed = not matched
      elif kind == CAR and car_on is False and key != "AlphaLongitudinalEnabled":
        kind = None  # Saved with the car off: the next start picks it up, nothing to wait for.
      keep = kind or (QUIET if changed and car_on is not False and rule[0] == CAR and str(after) not in ACTION_VALUES else None)
      if keep is not None:
        items.append({"key": key, "label": str(label)[:80], "kind": keep, "running": None if running is None else str(running)[:128],
                      "boot": boot, "routes": routes, "saved": int(self.clock())})
      if items != stored:
        try:
          self._store(items)
        except OSError:
          pass
    return kind

  def _car_on(self) -> bool | None:
    try:
      return self.car_on(self.params)
    except (AttributeError, TypeError, ValueError, OSError):
      return None

  def status(self) -> dict:
    if host_parked():
      return {"items": [], "carOn": None}
    with self.lock:
      items = self._load()
      boot, routes = self.boot_id(), self.routes(self.params)
      waiting = self._waiting(items, boot, routes)
      if waiting != items:
        try:
          self._store(waiting)
        except OSError:
          pass
    return {"items": [{"key": item["key"], "label": item["label"], "kind": item["kind"]} for item in waiting if item["kind"] != QUIET],
            "carOn": self._car_on()}
