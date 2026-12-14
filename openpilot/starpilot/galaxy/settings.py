"""Authenticated local projection of the shared saved-feature owner."""

from openpilot.starpilot.ui.lane_change_feature import confirm_question as lane_change_question

from collections.abc import Callable
from dataclasses import dataclass, replace
import hashlib
from contextlib import contextmanager
import json
import math
import os
import secrets
import threading
import time
from typing import Protocol, cast

from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner, AGGRESSIVE_COOLING_KEY
from openpilot.starpilot.galaxy.setting_descriptions import description
from openpilot.starpilot.galaxy.settings_mode import read_mode, save_mode
from openpilot.starpilot.galaxy.restart_needs import PendingRestarts, tracked as restart_tracked
from openpilot.starpilot.galaxy.localization_settings import LocalizationSettingsOwner
from openpilot.starpilot.conditional_mode.policy import ModeChoice
from openpilot.starpilot.conditional_mode.preferences import PreferenceError, decode_preferences
from openpilot.starpilot.conditional_mode.runtime_settings import read_mode_sources
from openpilot.starpilot.ui.controller_feature import SETUP_ACTION, SETUP_QUESTION
from openpilot.starpilot.ui.vehicle_bool import VEHICLE_BOOL_KEYS, confirmation_question as vehicle_question
from openpilot.starpilot.ui.conditional_feature import confirmation_question as conditional_question
from openpilot.starpilot.ui.appearance_owner import AppearanceOwner, LABELS as APPEARANCE_LABELS
from openpilot.starpilot.ui.display_owner import AUTO_PREFIX as DISPLAY_AUTO_PREFIX, DisplayOwner, LABELS as DISPLAY_LABELS
from openpilot.starpilot.ui.sounds_owner import SoundsOwner
from openpilot.starpilot.ui.power_owner import PowerOwner, HOURS, VOLTS, POWER_KEYS, confirm_question as power_question
from openpilot.starpilot.audio.alert_volume import SPECS as SOUND_SPECS
from openpilot.starpilot.ui.presentation import Profile
from openpilot.common.hardware import HARDWARE
from openpilot.starpilot.ui.feature_settings_state import (
  FeatureRow, FeatureSettingsRequest, SettingLevel, setting_levels, FEATURE_CONFIRM_ACTIONS, is_heading, is_long_confirm_action, row_change, row_default,
)
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.galaxy.device_settings import CALIBRATION_RESET, DRIVER_MONITORING_RESET, KEY as VOACC_KEY, HOLD_KEY, DeviceSettingsOwner
from openpilot.starpilot.speed_limits.vision_gate import diagnostic_choice_enabled
from openpilot.starpilot.parked_evidence import ParkedEvidence, RESUME_SKEW_NS, fresh_offroad, host_parked
from openpilot.starpilot.ui.pip_owner import EDITOR as PIP_EDITOR, FORMAT_PREFIX as PIP_FORMAT_PREFIX, RESET as PIP_RESET, PiPOwner, validated_editor_draft
from openpilot.starpilot.ui.pip_preferences import read_pip
from openpilot.starpilot.ui.sentry_owner import RESET as SENTRY_RESET, SentryOwner
from openpilot.starpilot.ui.vasm_owner import ANNOTATION as VASM_ANNOTATION, RESET as VASM_RESET, VASMOwner, validated_annotation


PAGES = frozenset(("hub", "developer", "localization", "starport_options", "vehicle",
                   "slc", "lane", "lane_change", "profiles", "profiles/developer", "personalities",
                   "traffic", "aggressive", "standard", "relaxed",
                   "curve", "torque", "torque/developer", "tuning", "torque/bluepilot", "aol", "wheel", "appearance", "display",
                   "data", "power", "sounds", "pip", "sentry", "vasm",
                   "conditional", "conditional/cem",
                   *(f"{name}/{category}" for name in ("traffic", "aggressive", "standard", "relaxed")
                     for category in ("acceleration", "braking", "following"))))
CONFIRM_ACTIONS = (FEATURE_CONFIRM_ACTIONS - {SETUP_ACTION}) | {DRIVER_MONITORING_RESET, CALIBRATION_RESET}
MAX_VIEWS = 64
MAX_INTENTS = 64
TTL = 60.0

# Android Auto lists binary controls only.
CAR_CONTROL_SECTIONS = (
  ("lateral", "Lateral (Steering)", ("aol", "lane_change", "lane", "torque", "torque/developer")),
  ("longitudinal", "Longitudinal (Speed & Following)",
   ("profiles", "conditional", "curve", "slc", "aggressive", "standard", "relaxed", "traffic")),
  ("wheel", "Wheel Controls", ("wheel",)),
  ("visual", "Visual (Display & UI)", ("display", "appearance", "pip")),
  ("sounds", "Sounds & Alerts", ("sounds",)),
  ("device", "Device & System", ("data", "starport_options", "localization")),
)


def _power_request(request: FeatureSettingsRequest) -> FeatureSettingsRequest:
  if request.key == HOURS:
    return replace(request, value=f"{float(request.value):.0f} h")
  if request.key == VOLTS:
    return replace(request, value=f"{float(request.value):.1f} V")
  return request


class SettingsUnavailable(Exception):
  pass


class SettingsChanged(Exception):
  pass


def boot_time_ns() -> int:
  return time.clock_gettime_ns(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))


@dataclass(frozen=True)
class AuthorityContext:
  parked: bool
  cp: object | None
  cp_raw: bytes | None
  metric: bool = False
  editing_saved_vehicle: bool = False
  configuration_longitudinal: bool = False
  configuration_vehicle: bool = False


class ContextSource(Protocol):
  def sample(self) -> AuthorityContext: ...


def _qualified(ctx: AuthorityContext, group: str, *, params=None) -> bool:
  cp = ctx.cp
  if group == "preferences":
    return True
  if group == "parked_preferences":
    return ctx.parked
  if group == "lane_live":
    from openpilot.starpilot.lateral.lane_runtime import runtime_supported
    return bool(cp is not None and not getattr(cp, "notCar", True) and not getattr(cp, "dashcamOnly", True) and
                not getattr(cp, "passive", True) and runtime_supported(cp))
  if cp is None:
    return False
  try:
    if not cp.carFingerprint:
      return False
    if group == "toyota_cruise":
      from openpilot.starpilot.controllers.toyota_cruise import capability
      return capability(cp) is not None
    if group == "vehicle":
      from opendbc.car.toyota.interface import toyota_auto_hold_supported
      return toyota_auto_hold_supported(cp)
    if group == "switchback_wheel":
      from openpilot.starpilot.feature_capabilities import lateral_supported
      return lateral_supported(cp)
    if group in ("conditional", "conditional_wheel", "long_output"):
      return bool((cp.openpilotLongitudinalControl or ctx.configuration_longitudinal) and not cp.notCar and not cp.dashcamOnly and not cp.passive)
    if group == "slc":
      from openpilot.starpilot.car.hyundai.software_cruise_settings import slc_configurable
      return bool((cp.openpilotLongitudinalControl or ctx.configuration_longitudinal or slc_configurable(cp, params)) and
                  not cp.notCar and not cp.dashcamOnly and not cp.passive)
    if group == "long":
      return bool((cp.openpilotLongitudinalControl or ctx.configuration_longitudinal) and
                  not cp.notCar and not cp.dashcamOnly and not cp.passive)
    if group in ("aol", "aol_wheel") and ctx.configuration_vehicle and ctx.parked:
      from openpilot.starpilot.aol.vehicle import configuration_settings_policy
      policy = configuration_settings_policy(cp)
      if policy is not None:
        return bool(policy.settings_supported and not cp.notCar and not cp.passive)
    if group in ("torque", "aol", "aol_wheel"):
      return bool(not cp.notCar and not cp.dashcamOnly and not cp.passive)
    return group in ("lane", "lane_change") and not cp.notCar and not cp.dashcamOnly and not cp.passive
  except (AttributeError, TypeError, ValueError):
    return False


def _onroad_preference(page: str, key: str) -> bool:
  # Regular saved choices are consumed by their runtime owners. Only explicit
  # multi-key reset/repair operations need the offroad transaction boundary;
  # their owners independently recheck that requirement at commit time.
  return bool(page not in ("starport_options", "power") and key and key != SETUP_ACTION and key not in (
    VOACC_KEY, HOLD_KEY, DRIVER_MONITORING_RESET, CALIBRATION_RESET, "IsRhdDetected", "AlphaLongitudinalEnabled",
    "ToyotaDashDistanceSync", "reset_profiles", "curve_reset", "slc_reset",
    "conditional:reset", "conditional:manual_reset",
  ) and not is_long_confirm_action(key) and not key.startswith("torque_repair:"))


class LiveContextSource:
  """Samples registered Params and the two actual publisher clock domains."""

  MAX_CP_BYTES = 1_048_576
  MAX_LIVE_CP_AGE_NS = 100_000_000_000  # Card republishes finalized parameters every 50 seconds.

  def __init__(self, params, messages=None, *, mono_clock=time.monotonic_ns, boot_clock=boot_time_ns,
               evidence_wait_ms=750, wait_clock=time.monotonic, borrowed_messages=False):
    if borrowed_messages and messages is None:
      raise ValueError("Borrowed authority requires a message source")
    self.borrowed_messages = borrowed_messages
    self.params = params
    self.messages = messages
    self.mono_clock = mono_clock
    self.boot_clock = boot_clock
    self.evidence_wait_ms = evidence_wait_ms
    self.wait_clock = wait_clock
    self.lock = threading.Lock()
    self.closed = False
    self.physical = None
    self.device_offset_ns: int | None = None
    # A pre-start cached Python message can look mono-fresh after suspend.
    # Require a publisher stamp strictly after this collector starts.
    self.device_after_mono_ns = getattr(messages, "after_mono_ns", mono_clock())
    self.last_pair_offset_ns: int | None = None

  def _messages(self):
    if self.closed:
      return None
    if self.messages is None:
      from openpilot.cereal import messaging
      self.messages = messaging.SubMaster(["deviceState", "pandaStates", "carState", "selfdriveState", "carParams",
                                          "lateralDelay", "lateralTorqueParameters", "vehicleParameters"])
    return cast(Callable[[], object], self.messages.snapshot)() if hasattr(self.messages, "snapshot") else self.messages

  def close(self) -> None:
    with self.lock:
      self.closed = True
      if self.physical is not None:
        self.physical.close()
        self.physical = None
      if self.messages is not None and not self.borrowed_messages:
        for sock in getattr(self.messages, "sock", {}).values():
          close = getattr(sock, "close", None)
          if close is not None:
            close()
      self.messages = None

  def observe_borrowed_device_clock(self) -> None:
    """Capture device publisher clock evidence at the collector's update frame.

    A borrowed collector's updated flag lasts only one UI frame. This observes
    clock metadata without advancing sockets or reading saved settings.
    """
    if not self.borrowed_messages:
      return
    with self.lock:
      if self.closed or self.messages is None:
        return
      before = self.mono_clock()
      boot = self.boot_clock()
      now = self.mono_clock()
      if now < before or now - before > RESUME_SKEW_NS:
        self.device_after_mono_ns = max(self.device_after_mono_ns, now)
        self.device_offset_ns = None
        return
      offset = boot - ((before + now) // 2)
      if self.last_pair_offset_ns is not None and abs(offset - self.last_pair_offset_ns) > RESUME_SKEW_NS:
        self.device_after_mono_ns = max(self.device_after_mono_ns, now)
        self.device_offset_ns = None
      self.last_pair_offset_ns = offset
      sm = self.messages
      if sm.updated['deviceState'] and int(sm.logMonoTime['deviceState']) > self.device_after_mono_ns:
        self.device_offset_ns = offset

  def parked(self) -> bool:
    """Settings and offroad operations follow the effective drive state."""
    return self.offroad()

  def offroad(self) -> bool:
    """Effective offroad mode also permits setup with the car powered on."""
    if host_parked():
      return not self.closed
    offroad, readable = read_saved(self.params, "IsOffroad", 8)
    if not readable or offroad != b"1":
      return False
    with self.lock:
      if self.closed:
        return False
      try:
        deadline = self.wait_clock() + self.evidence_wait_ms / 1000
        sm = self._messages()
        timeout = 0
        while True:
          if sm is None:
            sm = self._refreshed_snapshot(deadline)
            if sm is None:
              return False
          if hasattr(sm, "after_mono_ns"):
            self.device_after_mono_ns = max(self.device_after_mono_ns, sm.after_mono_ns)
            self.device_offset_ns = sm.device_offset_ns
          elif not self.borrowed_messages:
            sm.update(timeout)
          mono_before = self.mono_clock()
          boot_now = self.boot_clock()
          mono_now = self.mono_clock()
          if mono_now < mono_before or mono_now - mono_before > RESUME_SKEW_NS:
            return False
          pair_offset = boot_now - ((mono_before + mono_now) // 2)
          if self.last_pair_offset_ns is not None and abs(pair_offset - self.last_pair_offset_ns) > RESUME_SKEW_NS:
            self.device_after_mono_ns = max(self.device_after_mono_ns, mono_now)
            self.device_offset_ns = None
          self.last_pair_offset_ns = pair_offset
          if sm.updated["deviceState"] and int(sm.logMonoTime["deviceState"]) > self.device_after_mono_ns:
            self.device_offset_ns = pair_offset
          pandas = sm["pandaStates"]
          if sm.seen["deviceState"] and sm["deviceState"].started:
            return False
          evidence = ParkedEvidence(
            True, bool(sm.seen["deviceState"]), bool(sm.alive["deviceState"]), bool(sm.valid["deviceState"]),
            bool(sm["deviceState"].started), int(sm.logMonoTime["deviceState"]),
            int(sm.recv_time["deviceState"] * 1e9), self.device_offset_ns, self.device_after_mono_ns,
            bool(sm.seen["pandaStates"]), bool(sm.alive["pandaStates"]), bool(sm.valid["pandaStates"]),
            int(sm.logMonoTime["pandaStates"]), int(sm.recv_time["pandaStates"] * 1e9),
            tuple(bool(p.ignitionLine or p.ignitionCan) for p in pandas),
          )
          if fresh_offroad(evidence, now_mono_ns=mono_now, now_boot_ns=boot_now):
            offroad, readable = read_saved(self.params, "IsOffroad", 8)
            return bool(readable and offroad == b"1")
          remaining_ms = int((deadline - self.wait_clock()) * 1000)
          if remaining_ms <= 0:
            return False
          if hasattr(sm, "after_mono_ns"):
            # A snapshot never advances by itself; one stale or skewed sample must not read as onroad.
            sm = self._refreshed_snapshot(deadline)
            if sm is None:
              return False
            continue
          timeout = min(50, remaining_ms)
      except (OSError, RuntimeError, AttributeError, TypeError, ValueError, OverflowError):
        return False

  def _refreshed_snapshot(self, deadline):
    """Wait for the next deviceState and pandaStates, then sample again; call with self.lock held."""
    refresh = getattr(self.messages, "refresh", None)
    remaining_ms = int((deadline - self.wait_clock()) * 1000)
    if refresh is None or remaining_ms <= 0:
      return None
    self.lock.release()
    try:
      refreshed = refresh(remaining_ms) is True
    finally:
      self.lock.acquire()
    return self._messages() if refreshed and not self.closed else None

  def configuration_allowed(self) -> bool:
    """Allow configuration in effective offroad mode or a fresh stationary Park."""
    if self.offroad():
      return True
    with self.lock:
      if self.closed:
        return False
      try:
        self._messages()
        messages = self.messages
        if messages is None:
          return False
        if not self.borrowed_messages and not hasattr(messages, 'snapshot'):
          messages.update(0)
        if self.physical is None:
          from openpilot.starpilot.drive_state.evidence import PhysicalSource
          self.physical = PhysicalSource(messages, mono=self.mono_clock, boot=self.boot_clock)
        return self.physical.allowed()
      except (OSError, RuntimeError, AttributeError, KeyError, TypeError, ValueError):
        return False

  def runtime_vehicle(self):
    try:
      with self.lock:
        if self.closed:
          return None, None
        sm = self._messages() if self.messages is not None else None
        if sm is not None:
          if not self.borrowed_messages and not hasattr(self.messages, 'snapshot'):
            sm.update(0)
          now = self.mono_clock()
          stamp = int(sm.logMonoTime.get('carParams', 0))
          floor = max(self.device_after_mono_ns, getattr(sm, 'after_mono_ns', 0))
          if (sm.seen.get('carParams', False) and sm.valid.get('carParams', False) and sm.alive.get('carParams', False) and
              floor < stamp <= now and now - stamp <= self.MAX_LIVE_CP_AGE_NS):
            from opendbc.car.values import PLATFORMS
            from opendbc.car.mock.values import CAR as MOCK
            from opendbc.car.structs import car
            cp = sm['carParams']
            if (cp.schema.node.id == car.CarParams.schema.node.id and not cp.notCar and
                cp.carFingerprint in PLATFORMS and cp.carFingerprint != MOCK.MOCK):
              raw = cp.as_builder().to_bytes()
              if len(raw) <= self.MAX_CP_BYTES:
                return cp, b'live-vehicle:' + raw
    except (OSError, RuntimeError, AttributeError, KeyError, TypeError, ValueError, OverflowError):
      pass
    cp_raw, readable = read_saved(self.params, "CarParamsPersistent", self.MAX_CP_BYTES)
    cp = None
    if readable and cp_raw is not None:
      try:
        from openpilot.cereal import messaging
        from opendbc.car.structs import car
        from openpilot.starpilot.schema_cache import inspect_cache
        inspected = inspect_cache("CarParamsPersistent", cp_raw)
        if inspected.status == "valid" and inspected.payload is not None:
          cp = messaging.log_from_bytes(inspected.payload, car.CarParams)
      except (OSError, RuntimeError, TypeError, ValueError, OverflowError):
        cp = None
    return cp, cp_raw if readable else None

  def sample(self) -> AuthorityContext:
    parked = self.configuration_allowed()
    cp, cp_raw = self.runtime_vehicle()
    readable = True
    editing_saved = configurable_long = configuration_vehicle = False
    if parked and self.offroad():
      from openpilot.starpilot.galaxy.vehicle_configuration import settings_configuration
      cp, cp_raw, editing_saved, configurable_long = settings_configuration(self.params, cp, cp_raw if readable else None)
      configuration_vehicle = cp is not None
      readable = True
    units, unit_readable = read_saved(self.params, "IsMetric", 8)
    return AuthorityContext(parked, cp, cp_raw if readable else None, bool(unit_readable and units == b"1"),
                            editing_saved, configurable_long, configuration_vehicle)


@dataclass(frozen=True)
class _View:
  session: bytes
  generation: bytes
  page: str
  rows: tuple[FeatureRow, ...]
  cp_raw: bytes | None
  expires: float


@dataclass(frozen=True)
class _Intent:
  session: bytes
  generation: bytes
  page: str
  request: FeatureSettingsRequest
  cp_raw: bytes | None
  expires: float
  reset_row: FeatureRow | None = None
  recovery_default: bool = False
  label: str = ""
  before: str | None = None
  row_key: str = ""  # reset-to-default saves under the row's default_key; the reminder tracks the row


def _session_key(token: str) -> bytes:
  return hashlib.sha256(token.encode("ascii")).digest()


ALPHA_LONG_NOTICE = "Alpha Long Required"


def _compare_longitudinal(page: str) -> bool:
  # A synthetic speed-control flag is meaningful only for speed-related settings. Using it on
  # steering or vehicle pages conflicts with the actual startup configuration on a Tesla.
  return page.split("/", 1)[0] in ("slc", "curve", "profiles", "personalities", "traffic", "aggressive",
                                    "standard", "relaxed", "conditional", "lane_change", "developer")


def _cable_missing(cp) -> bool:
  """Use the same startup cable detection as Vehicle Settings."""
  try:
    from openpilot.starpilot.ui.tesla_set_speed_feature import addon_cable
    return addon_cable(cp) is False and not cp.notCar and not cp.passive and not cp.dashcamOnly
  except (AttributeError, TypeError, ImportError):
    return False


def _cable_marks(page: str, rows: tuple[FeatureRow, ...]) -> tuple[tuple[FeatureRow, ...], frozenset[str]]:
  """Mark controls that depend on the cable, preserving the vehicle's status row and installation links."""
  from openpilot.starpilot.ui.tesla_controls_feature import PREFIX
  if page == "wheel":
    return rows, frozenset(row.key for row in rows if row.key.startswith(PREFIX))
  if page == "vehicle":
    from openpilot.starpilot.ui.tesla_set_speed_feature import CABLE_MISSING, SYNC
    # The lock says what the row's first line said, so that line goes.
    rows = tuple(replace(row, reason=row.reason.removeprefix(CABLE_MISSING + ".").lstrip("\n ")) if row.key == SYNC else row for row in rows)
    return rows, frozenset(row.key for row in rows if row.key == SYNC and not row.available)
  return rows, frozenset()


def _alpha_long_wheel_labels() -> frozenset[str]:
  """Tesla wheel actions that only work with StarPilot speed control (that page does not check speed control)."""
  from openpilot.starpilot.ui import tesla_controls_feature as wheel
  values = {wheel.SPEED_SET, wheel.SPEED_RESUME, wheel.CYCLE_PERSONALITY, wheel.EXPERIMENTAL, wheel.FORCE_COAST,
            wheel.PULSE_GLIDE, wheel.TRAFFIC, "SpeedLimitController", "SLCConfirmation",
            "CurveSpeedController", "CurveSpeedControllerNoLead", "ShowCSCStatus", "CustomPersonalities"}
  return frozenset(label for label, value in wheel.OPTIONS.items() if value in values)


def _alpha_long_only(key: str) -> bool:
  """Settings whose own rules do not check for speed control although they only act through it: the End to End
  driving mode and its conditions (End to End needs StarPilot speed control on every car), VOACC, Always Hold
  Enhanced Stops, and the Long Planner settings (planner choice, stop distance, approach buffer, takeoffs,
  boost, low-speed cruise start). Disengage on Accelerator acts on steering, so it stays usable."""
  from openpilot.selfdrive.car.cruise import LOW_SPEED_CRUISE_ON_SET
  from openpilot.starpilot.longitudinal.encouragement import KEY as BOOST_KEY
  from openpilot.starpilot.longitudinal.enhanced_stop_hold import KEY as HOLD_KEY
  from openpilot.starpilot.longitudinal.lead_approach_runtime import KEY as APPROACH_KEY
  from openpilot.starpilot.longitudinal.lead_takeoff_preferences import KEY as TAKEOFF_KEY
  from openpilot.starpilot.longitudinal.planner_selection import KEY as PLANNER_KEY
  from openpilot.starpilot.longitudinal.voacc import KEY as VOACC_KEY
  return key in ("conditional:mode", VOACC_KEY, HOLD_KEY, PLANNER_KEY, "ForceStops", "ForceStopDistanceOffset", APPROACH_KEY, TAKEOFF_KEY,
                 BOOST_KEY, LOW_SPEED_CRUISE_ON_SET) or key.startswith("conditional:cem:")


def _alpha_long_compare(page: str, cp, off_rows: tuple[FeatureRow, ...], on_rows: tuple[FeatureRow, ...]):
  """Rows as they are with the switch Off, greyed where the switch blocks them; with the rows to lock and the choices
  to list greyed. A greyed row keeps the description it has with the switch on; a setting the switch would hide is
  shown greyed in its place."""
  from openpilot.starpilot.ui.tesla_set_speed_feature import LONG_MISSING, RESTART_NEEDED, SYNC, SYNC_HELP
  on_by_key = {row.key: row for row in on_rows if row.key}
  rows, locked, choices = [], set(), {}
  for row in off_rows:
    on = on_by_key.get(row.key) if row.key and not is_heading(row.key) and not row.status else None
    if row.key == SYNC and (row.available or row.reason == SYNC_HELP or (row.reason or "").startswith((LONG_MISSING, RESTART_NEEDED))):
      rows.append(replace(row, available=False, reason=LONG_MISSING + ". " + SYNC_HELP))
      locked.add(row.key)
      continue
    if on is not None and row.available and not row.page and _alpha_long_only(row.key):
      rows.append(replace(row, available=False))
      locked.add(row.key)
      continue
    if on is not None and on.available and not row.available:
      rows.append(replace(row, reason=on.reason))
      locked.add(row.key)
      continue
    if on is not None and row.available and on.choices and row.choices:
      extra = [choice for choice in on.choices if choice not in row.choices]
      if extra:
        choices[row.key] = extra
        if row.value not in row.choices and row.value in extra:
          locked.add(row.key)
    rows.append(row)
  present = {row.key for row in rows if row.key}
  previous = None
  for on in on_rows:
    if on.key and on.key not in present and not is_heading(on.key) and not on.status and on.available:
      at = next((i + 1 for i, row in enumerate(rows) if row.key == previous), 0) if previous else 0
      rows.insert(at, replace(on, available=False))
      locked.add(on.key)
      present.add(on.key)
    if on.key in present:
      previous = on.key
  if page == "wheel" and str(getattr(cp, "brand", "")) == "tesla":
    from openpilot.starpilot.ui.tesla_controls_feature import PREFIX
    labels = _alpha_long_wheel_labels()
    for i, row in enumerate(rows):
      if not row.key.startswith(PREFIX):
        continue
      if row.key.endswith(":speed"):
        if row.available:
          rows[i] = replace(row, available=False)
        locked.add(row.key)
        continue
      if row.value in labels:
        locked.add(row.key)
      extra = [choice for choice in row.choices if choice in labels and choice != row.value]
      if extra:
        choices[row.key] = extra
  return tuple(rows), frozenset(locked), choices


def _projection(row: FeatureRow, default_level: SettingLevel = SettingLevel.SIMPLE) -> dict:
  # This read-only row has no setting key. Give the cable shortcut a stable target without making the row editable.
  anchor = row.key
  if row.status and row.links:
    from openpilot.starpilot.ui.tesla_set_speed_feature import CABLE_LINKS
    if row.links == CABLE_LINKS:
      anchor = "tesla-cable-status"
  return {"id": anchor, "level": row.level if row.level is not None else default_level, "label": row.label,
          "value": row.value, "choices": list(row.choices), "step": row.step,
          "minimum": row.minimum, "maximum": row.maximum, "unit": row.unit,
          "available": row.available, "reason": description(row), "learnedValue": row.learned_value,
          "page": row.page if row.page in PAGES else "", "action": bool(row.key and row.available and not row.page),
          "confirm": bool(row.key in CONFIRM_ACTIONS or is_long_confirm_action(row.key) or
                          row.key in (PIP_RESET, PIP_EDITOR, VASM_RESET, VASM_ANNOTATION) or row.key.startswith(PIP_FORMAT_PREFIX)),
          "repairValue": row.repair_value, "defaultValue": row.default_value, "resetAvailable": row_default(row) is not None,
          "displayScale": ("lane-strength" if row.key == "LaneCenteringStrength" else
                           "selected-profile" if row.key in ("profile:global_acceleration", "profile:global_braking") else None),
          **({"coordinate": row.key.removeprefix("torque:surface:")} if row.key.startswith("torque:surface:") and row.key != "torque:surface:reset" else {}),
          **({"acceptedFindingValue": row.accepted_finding_value} if row.accepted_finding_value is not None else {}),
          **({"coordinateLocked": row.coordinate_locked} if row.coordinate_locked is not None else {}),
          **({"learningEligible": row.learning_eligible} if row.learning_eligible is not None else {}),
          "heading": is_heading(row.key), "collapsed": bool(row.collapsed),
          **({"status": True} if row.status else {}),
          **({"links": [{"label": label, "url": url} for label, url in row.links if url.startswith("https://")]} if row.links else {}),
          **({"previewSound": row.key} if row.key in SOUND_SPECS else {})}


def _question(row: FeatureRow, request: FeatureSettingsRequest) -> str:
  key = request.key
  if key in POWER_KEYS:
    return power_question(_power_request(request))
  if key == "LaneCenteringStrength":
    raw = float(request.value)
    level = (1 + (raw - row.minimum) * 4 / (100 - row.minimum) if raw <= 100 else
             5 + (raw - 100) * 5 / (row.maximum - 100))
    return f"Set lane centering strength to {level:.2f}? 5 is normal."
  if key == "UseStarPilotLongitudinalPlanner":
    return f"Select {request.value} for {row.label.lower()}? The selected planner starts with the next driving process."
  if key in ("CustomCruise", "CustomCruiseLong"):
    if row.capability and row.capability[0] == "toyota":
      return f"Save {row.label.lower()} as {request.value}? Toyota cruise preferences refresh while this compatible drive is active."
    value = f"{request.value} {row.unit}" if row.unit else request.value
    return f"Set {row.label.lower()} to {value}? Cruise-button increments refresh during the drive."
  if key in SOUND_SPECS:
    value = request.value + ("%" if request.value != "Auto" and not request.value.endswith("%") else "")
    return f"Save {row.label.lower()} as {value}? The normal alert sound still decides when it plays."
  if key in DISPLAY_LABELS or key.startswith(DISPLAY_AUTO_PREFIX):
    value = request.value + (" " + row.unit if row.unit and request.value != "Auto" and not request.value.endswith(row.unit) else "")
    return f"Save {row.label.lower()} as {value}? This changes only the display."
  if key in APPEARANCE_LABELS:
    return f"Save {row.label} as {request.value}? This changes only the display."
  if key == VASM_RESET:
    return "Replace saved spot-monitor settings with Off and unconfigured defaults? Saved regions will be lost."
  if key == VASM_ANNOTATION:
    annotation = validated_annotation(request.value)
    if annotation is None:
      return "Invalid camera regions"
    return "Save these camera window regions?"
  if key.startswith("vasm:"):
    value = f"{request.value} {row.unit}".rstrip()
    return f"Save {row.label.lower()} as {value}?"
  if key == SENTRY_RESET:
    return "Replace invalid saved motion settings with Off and the default sensitivity and warning time?"
  if key == CALIBRATION_RESET:
    return "Reset camera and steering calibration? Automatic steering learning will be invalidated and the device will recalibrate on the next drive."
  if key == DRIVER_MONITORING_RESET:
    return "Clear saved driver monitoring wheel-side detection? Automatic detection will run again on the next drive."
  if key.startswith("sentry:"):
    value = f"{request.value} {row.unit}".rstrip()
    return (f"Save {row.label.lower()} as {value}? This is a saved choice; " +
            "development opt-in and fresh parked sensor evidence remain separate.")
  if key == PIP_RESET:
    return "Replace the saved side-camera crop with the default? Prior crop alignment will be lost."
  if key == PIP_EDITOR:
    return "Save these source-image crop positions? Confirm alignment on the device before using the preview."
  if key.startswith(PIP_FORMAT_PREFIX):
    return f"{row.label}? This replaces the saved crop; check alignment on the device."
  if key == "slc_reset":
    return f"Reset speed-limit offsets to zero? {row.value}. Saved control may resume if its switch is on."
  if key == "curve_reset":
    return "Erase learned curve data? Curve Speed Controller keeps its current On or Off choice."
  if key.startswith("conditional:"):
    return conditional_question(request, row.label, row.unit)
  if key == "reset_profiles":
    return "Reset invalid saved profiles and turn their saved switch off?"
  if key in ("profile:global_acceleration", "profile:global_braking"):
    return (f"Save {row.label.lower()} as {request.value}? Personalities set to Use global preset follow this choice; " +
            "explicit personality overrides stay unchanged.")
  if key == "torque:surface:reset":
    return "Remove the thirty manual overrides for this vehicle? Saved Auto Learn history is kept."
  if key == "torque_gain_rebase":
    return "Apply the saved steering response to the selected controller and current vehicle tune? Friction and other models stay unchanged."
  if key == "torque_rebase":
    return f"Reapply saved torque values ({row.value}) with the current vehicle tune?"
  if key == "LateralControllerSelection":
    return f"Select {request.value}? The controller and its feedback state are created when the driving process starts."
  if key == SETUP_ACTION:
    return SETUP_QUESTION
  if key.startswith("torque_"):
    return f"{row.label}? Prior saved values remain but may become inactive."
  if key.startswith("long_"):
    from openpilot.starpilot.ui.long_profile_feature import long_confirm_question
    return long_confirm_question(row)
  if key.startswith("lane_change:"):
    return lane_change_question(request)
  if key in VEHICLE_BOOL_KEYS:
    return vehicle_question(request)
  if key == "ToyotaAutoHold":
    return f"Set automatic brake hold to {request.value}? The next startup configures the required brake-hold safety permissions."
  value = f"{request.value} {row.unit}".rstrip()
  return f"Set {row.label.lower()} to {value}?"


class SettingsGateway:
  def __init__(self, params, context: ContextSource | None = None, *, clock=time.monotonic, starport=None):
    self.params = params
    self.context = context if context is not None else LiveContextSource(params)
    self.clock = clock
    self.starport = starport
    self.lock = threading.Lock()
    self.views: dict[str, _View] = {}
    # Pages built as if Alpha Longitudinal were on, kept until a saved setting or the car changes (see _alpha_on_state).
    self.alpha_lock = threading.Lock()
    self._plain = threading.local()  # see plain_settings
    self.alpha_on: dict[tuple, tuple[float, object]] = {}
    self.intents: dict[str, _Intent] = {}
    self.restarts = PendingRestarts(params)

  def restart_needs(self) -> dict:
    return self.restarts.status()

  def close(self) -> None:
    close = getattr(self.context, "close", None)
    if close is not None:
      close()

  def settings_mode(self, mode=None, *, authorized=lambda: True) -> dict:
    return read_mode(self.params) if mode is None else save_mode(self.params, mode, authorized=authorized)

  def diagnostics(self) -> dict:
    """Read the same bounded, non-secret presentation used by driving settings."""
    with self.lock:
      ctx = self.context.sample()
      sections = []
      for page in ("torque", "torque/developer", "lane", "lane_change", "aol", "conditional", "profiles", "slc", "curve"):
        state = self._state(page, ctx)
        sections.append({"title": state.title,
                         "rows": [{"label": row.label, "value": row.value} for row in state.rows[:64]]})
      cp = ctx.cp
      vehicle = {"available": cp is not None, "fingerprint": str(getattr(cp, "carFingerprint", "")),
                 "brand": str(getattr(cp, "brand", "")),
                 "longitudinal": bool(getattr(cp, "openpilotLongitudinalControl", False)),
                 "steering": str(getattr(cp, "steerControlType", ""))}
      return {"schemaVersion": 1, "vehicle": vehicle, "sections": sections,
              "snapshot": [{"label": "Units", "value": "Metric" if ctx.metric else "Imperial"}],
              "note": "Saved configuration is shown here. It does not confirm that a feature is active while driving. Change settings in Toggles."}

  def _context(self, page: str) -> AuthorityContext:
    return self.context.sample()

  def _owner(self, ctx: AuthorityContext, *, live: bool = False, page: str = "",
             session_valid: Callable[[], bool] = lambda: True) -> FeatureSettingsOwner:
    # Which setup the page was shown with is decided once, before a save: saving the Alpha Longitudinal switch
    # changes it, and the checks after that save (the restart request) must still see the setup it was shown with.
    shown_off = live and _compare_longitudinal(page) and self._shown_off(ctx)
    def current() -> AuthorityContext:
      if not session_valid():
        return AuthorityContext(False, None, None)
      fresh = self._as_shown(self.context.sample(), shown_off) if live else ctx
      return fresh if fresh.cp_raw == ctx.cp_raw else AuthorityContext(False, None, fresh.cp_raw)
    def authorized(group: str) -> bool:
      if not session_valid():
        return False
      fresh = self._as_shown(self.context.sample(), shown_off) if live else ctx
      return fresh.cp_raw == ctx.cp_raw and _qualified(fresh, group, params=self.params)
    return FeatureSettingsOwner(self.params, authorized,
                                learning_messages=lambda: self.context._messages() if isinstance(self.context, LiveContextSource) else None,
                                vehicle_fingerprint=lambda: getattr(current().cp, "carFingerprint", None),
                                vehicle_params=lambda: current().cp,
                                vision_development=lambda: diagnostic_choice_enabled(os.environ, current().cp),
                                show_cruise_intervals=True,
                                configuration_longitudinal=lambda: current().configuration_longitudinal,
                                configuration_vehicle=lambda: current().configuration_vehicle,
                                galaxy=lambda: not current().editing_saved_vehicle)

  def _pip_owner(self, ctx: AuthorityContext, *, live: bool = False,
                 session_valid: Callable[[], bool] = lambda: True) -> PiPOwner:
    def parked() -> bool:
      if not session_valid():
        return False
      fresh = self.context.sample() if live else ctx
      return fresh.cp_raw == ctx.cp_raw
    return PiPOwner(self.params, parked, lambda: False)

  def _appearance_owner(self, ctx: AuthorityContext, *, live: bool = False,
                        session_valid: Callable[[], bool] = lambda: True) -> AppearanceOwner:
    def authorized() -> bool:
      if not session_valid():
        return False
      fresh = self.context.sample() if live else ctx
      return fresh.cp_raw == ctx.cp_raw
    return AppearanceOwner(self.params, authorized)

  def _sounds_owner(self, ctx: AuthorityContext, *, live: bool = False,
                    session_valid: Callable[[], bool] = lambda: True) -> SoundsOwner:
    def authorized() -> bool:
      if not session_valid():
        return False
      fresh = self.context.sample() if live else ctx
      return fresh.cp_raw == ctx.cp_raw
    return SoundsOwner(self.params, authorized)

  def _power_owner(self, ctx: AuthorityContext, *, live: bool = False,
                   session_valid: Callable[[], bool] = lambda: True) -> PowerOwner:
    def parked() -> bool:
      if not session_valid():
        return False
      fresh = self.context.sample() if live else ctx
      return fresh.parked and fresh.cp_raw == ctx.cp_raw
    return PowerOwner(self.params, parked)

  def _display_owner(self, ctx: AuthorityContext, *, live: bool = False,
                     session_valid: Callable[[], bool] = lambda: True) -> DisplayOwner:
    def parked() -> bool:
      if not session_valid():
        return False
      fresh = self.context.sample() if live else ctx
      return fresh.cp_raw == ctx.cp_raw
    return DisplayOwner(self.params, parked)

  def _sentry_owner(self, ctx: AuthorityContext, *, live: bool = False,
                    session_valid: Callable[[], bool] = lambda: True) -> SentryOwner:
    def parked() -> bool:
      if not session_valid():
        return False
      fresh = self.context.sample() if live else ctx
      return fresh.cp_raw == ctx.cp_raw
    return SentryOwner(self.params, parked)

  def _vasm_owner(self, ctx: AuthorityContext, *, live: bool = False,
                  session_valid: Callable[[], bool] = lambda: True) -> VASMOwner:
    def parked() -> bool:
      if not session_valid():
        return False
      fresh = self.context.sample() if live else ctx
      return fresh.cp_raw == ctx.cp_raw
    return VASMOwner(self.params, parked)

  def _device_settings_owner(self, ctx: AuthorityContext, *, live: bool = False,
                             session_valid: Callable[[], bool] = lambda: True) -> DeviceSettingsOwner:
    def authorized() -> bool:
      if not session_valid():
        return False
      fresh = self.context.sample() if live else ctx
      return bool(fresh.parked and not fresh.editing_saved_vehicle and fresh.cp_raw == ctx.cp_raw)
    return DeviceSettingsOwner(self.params, authorized, starport=self.starport)

  def _localization_owner(self, ctx: AuthorityContext, *, live: bool = False,
                          session_valid: Callable[[], bool] = lambda: True) -> LocalizationSettingsOwner:
    def authorized() -> bool:
      return session_valid()
    def parked() -> bool:
      return session_valid() and (self.context.sample() if live else ctx).parked
    return LocalizationSettingsOwner(self.params, authorized, parked)

  def _state(self, page: str, ctx: AuthorityContext):
    return self._state_marks(page, ctx)[0]

  def _state_marks(self, page: str, ctx: AuthorityContext):
    """The page, the rows Alpha Longitudinal blocks, the choices it removes, whether it is saved Off, and the rows
    that need the Tesla CAN add-on cable. A row the cable blocks shows only the cable lock: fitting the cable comes
    first."""
    if getattr(self._plain, "on", False):
      return self._page_state(page, ctx), frozenset(), {}, False, frozenset()
    state, locked, choices, alpha_off = self._alpha_marks(page, ctx)
    cable = frozenset()
    if not ctx.editing_saved_vehicle and _cable_missing(ctx.cp):
      rows, cable = _cable_marks(page, state.rows)
      state = replace(state, rows=rows)
      locked = frozenset(key for key in locked if key not in cable)
      choices = {key: value for key, value in choices.items() if key not in cable}
    return state, locked, choices, alpha_off, cable

  ALPHA_ON_TTL = 60.
  ALPHA_ON_MAX = 64

  def _params_stamp(self):
    """Changes whenever a setting is saved or removed: params land in their folder by rename, which updates the
    folder's modification time. None when it cannot be read (then nothing is cached)."""
    try:
      info = os.stat(self.params.get_param_path())
      return info.st_ino, info.st_mtime_ns
    except (AttributeError, OSError, TypeError, ValueError):
      return None

  def _alpha_on_state(self, page: str, ctx: AuthorityContext, on_cp):
    """The page as if Alpha Longitudinal were on. Only its availability, descriptions and choices are used, so it is
    kept for the same page, car and parked state until a saved setting changes, and for at most ALPHA_ON_TTL seconds
    in case something outside the saved settings changes."""
    stamp = self._params_stamp()
    key = (page, ctx.parked, ctx.cp_raw, ctx.metric, ctx.configuration_vehicle, stamp)
    cacheable = stamp is not None and ctx.cp_raw is not None
    now = self.clock()
    if cacheable:
      with self.alpha_lock:
        hit = self.alpha_on.get(key)
        if hit is not None and hit[0] > now:
          return hit[1]
    state = self._page_state(page, replace(ctx, cp=on_cp, configuration_longitudinal=True))
    if cacheable and self._params_stamp() == stamp:  # nothing was saved while it was built
      with self.alpha_lock:
        self.alpha_on = {k: v for k, v in self.alpha_on.items() if v[0] > now and k[-1] == stamp}
        if len(self.alpha_on) >= self.ALPHA_ON_MAX:
          self.alpha_on.pop(next(iter(self.alpha_on)))
        self.alpha_on[key] = (now + self.ALPHA_ON_TTL, state)
    return state

  @contextmanager
  def plain_settings(self):
    """Within this thread, show and save every setting as the live car setup has it, with no Alpha Longitudinal or
    CAN cable locks. A toggle backup restore uses it: a greyed setting still keeps a value, which acts once the
    switch is on or the cable is fitted."""
    previous = getattr(self._plain, "on", False)
    self._plain.on = True
    try:
      yield
    finally:
      self._plain.on = previous

  def _shown_off(self, ctx: AuthorityContext) -> bool:
    """True when pages are shown as the car will start with StarPilot speed control off: Alpha Longitudinal saved Off
    on a car that needs it."""
    from openpilot.starpilot.longitudinal.alpha_switch import alpha_long_switch_off
    if getattr(self._plain, "on", False):
      return False
    if ctx.editing_saved_vehicle or ctx.cp is None:
      return False
    # Reuse the switch owner's capability, including build and platform exclusions. Creating
    # a snapshot owner does not sample live state or call this method recursively.
    return (alpha_long_switch_off(self.params, ctx.cp, switch_offered=True) and
            self._owner(ctx)._alpha_long_capability() is not None)

  def alpha_long_off(self) -> bool:
    """Shared lock for Galaxy controls outside the normal settings pages."""
    if read_saved(self.params, "AlphaLongitudinalEnabled", 8) == (b"1", True):
      return False
    return self._shown_off(self.context.sample())

  def _as_shown(self, ctx: AuthorityContext, off: bool) -> AuthorityContext:
    from openpilot.starpilot.longitudinal.alpha_switch import with_longitudinal
    off_cp = with_longitudinal(ctx.cp, False) if off else None
    return replace(ctx, cp=off_cp, configuration_longitudinal=False) if off_cp is not None else ctx

  def _shown_context(self, ctx: AuthorityContext, page: str) -> AuthorityContext:
    """The car setup pages are shown with (see _shown_off). Saves are checked against the same setup, so a row shown
    from it (the switch itself included) matches."""
    return self._as_shown(ctx, _compare_longitudinal(page) and self._shown_off(ctx))

  def _alpha_marks(self, page: str, ctx: AuthorityContext):
    """The page, and with Alpha Longitudinal saved Off on a car that needs it, the rows it blocks and the choices it
    removes. Both builds see the same car with StarPilot speed control set off and on, so every setting answers for
    itself."""
    from openpilot.starpilot.longitudinal.alpha_switch import with_longitudinal
    if self._shown_off(ctx):
      if not _compare_longitudinal(page):
        state = self._page_state(page, ctx)
        if page in ("vehicle", "wheel") and ctx.cp.brand == "tesla":
          # Keep real steering, brake, tap and cable capabilities on both reads and saves.
          rows, locked, choices = _alpha_long_compare(page, ctx.cp, state.rows, state.rows)
          return replace(state, rows=rows), locked, choices, True
        return state, frozenset(), {}, True
      off_cp, on_cp = with_longitudinal(ctx.cp, False), with_longitudinal(ctx.cp, True)
      if off_cp is not None and on_cp is not None:
        state = self._page_state(page, replace(ctx, cp=off_cp, configuration_longitudinal=False))
        on = self._alpha_on_state(page, ctx, on_cp)
        rows, locked, choices = _alpha_long_compare(page, ctx.cp, state.rows, on.rows)
        return replace(state, rows=rows), locked, choices, True
    return self._page_state(page, ctx), frozenset(), {}, False

  def _page_state(self, page: str, ctx: AuthorityContext):
    if page == "localization":
      return self._localization_owner(ctx).snapshot(include_temperature=True)
    if page == "starport_options":
      return self._device_settings_owner(ctx).snapshot(page)
    if page == "developer":
      state = self._appearance_owner(ctx).developer_snapshot()
      driving = self._device_settings_owner(ctx).snapshot("developer")
      return replace(state, subtitle="Advanced driving and display settings.", rows=driving.rows + state.rows)
    if page == "appearance":
      return self._appearance_owner(ctx).snapshot(Profile.COMPACT, include_large=True)
    if page == "sounds":
      return self._sounds_owner(ctx).snapshot()
    if page == "power":
      state = self._power_owner(ctx).snapshot()
      rows = tuple(replace(row, value=row.value.removesuffix(" h").removesuffix(" V"), choices=(),
                           default_value=None if row.default_value is None else row.default_value.removesuffix(" h").removesuffix(" V"),
                           minimum=1 if row.key == HOURS else 11.8, maximum=30 if row.key == HOURS else 12.5,
                           step=1 if row.key == HOURS else 0.1, unit="h" if row.key == HOURS else "V")
                   if row.key in (HOURS, VOLTS) else row for row in state.rows)
      cooling = self._owner(ctx).snapshot("power", parked=ctx.parked, system_long=False, lateral_context=False,
                                          metric=ctx.metric, configure_while_driving=True)
      return replace(state, title="Power & Cooling", rows=rows + tuple(cooling.rows))
    if page == "display":
      return self._display_owner(ctx).snapshot(Profile.COMPACT if HARDWARE.get_device_type() == "mici" else Profile.LARGE)
    if page == "pip":
      return self._pip_owner(ctx).snapshot(include_editor=True)
    if page == "sentry":
      return self._sentry_owner(ctx).snapshot()
    if page == "vasm":
      return self._vasm_owner(ctx).snapshot()
    state = self._owner(ctx).snapshot(page, parked=ctx.parked,
                                      system_long=_qualified(ctx, "long", params=self.params),
                                      lateral_context=_qualified(ctx, "lane") or (page == "lane" and _qualified(ctx, "lane_live")),
                                      metric=ctx.metric, configure_while_driving=True)
    if page == "conditional/cem":
      (document, readable), (experimental, experimental_readable), _ = read_mode_sources(self.params)
      if readable and experimental_readable and experimental == b"1":
        try:
          mode = ModeChoice.STOCK if document is None else decode_preferences(document).mode
        except PreferenceError:
          mode = None
        if mode is ModeChoice.STOCK:
          # Enhanced Stops also uses these two settings outside Automatic.
          state = replace(state, rows=tuple(row for row in state.rows if not row.key.startswith("conditional:cem:") or
                                            row.key in ("conditional:cem:stop_lights", "conditional:cem:model_stop_s")))
    if page == "data":
      state = replace(state, title="Data & Connections")
    if page == "hub":
      state = replace(state, rows=state.rows + (
        FeatureRow("", "Developer", "Advanced driving and display settings", page="developer", available=True),
      ))
    if page in ("torque", "torque/developer"):
      state = replace(state, rows=tuple(row for row in state.rows if row.key not in ("torque:factor:reset", "torque:friction:reset")))
    if ctx.editing_saved_vehicle:
      from opendbc.car.values import PLATFORMS
      platform = PLATFORMS[ctx.cp.carFingerprint]
      label = platform.config.car_docs[0].name if platform.config.car_docs else str(ctx.cp.carFingerprint).replace("_", " ").title()
      return replace(state, subtitle=f"{label} · Saved vehicle settings. {state.subtitle}")
    return state

  def _clean(self) -> None:
    now = self.clock()
    self.views = {key: value for key, value in self.views.items() if value.expires > now}
    self.intents = {key: value for key, value in self.intents.items() if value.expires > now}

  def page(self, page: str, token: str, generation: bytes) -> dict:
    if page not in PAGES:
      raise SettingsUnavailable("Unknown page")
    ctx = self._context(page)
    state, alpha_locked, alpha_choices, _, cable_locked = self._state_marks(page, ctx)
    editor = None
    if page == "vasm":
      editor, editor_source = self._vasm_owner(ctx).editor_with_source()
      row_source = next((row.source for row in state.rows if row.key), None)
      if any(row.key for row in state.rows) and editor_source != row_source:
        raise SettingsChanged("Saved camera regions changed")
    elif page == "pip":
      editor, editor_dependencies = self._pip_owner(ctx).editor_with_source()
      row_dependencies = state.rows[0].dependencies if state.rows else None
      if row_dependencies is not None and editor_dependencies != row_dependencies:
        raise SettingsChanged("Saved camera crop changed")
    with self.lock:
      self._clean()
      if len(self.views) >= MAX_VIEWS:
        self.views.pop(next(iter(self.views)))
      view_id = secrets.token_urlsafe(24)
      self.views[view_id] = _View(_session_key(token), generation, page, state.rows, ctx.cp_raw, self.clock() + TTL)
    scope = hashlib.sha256(_session_key(token) + generation + (ctx.cp_raw or b"")).digest()
    result = {"page": page, "title": state.title, "subtitle": state.subtitle, "parked": state.parked, "level": state.level,
              "levels": sorted({state.row_level(row) for row in state.rows if not is_heading(row.key)}),
              "settingsMode": read_mode(self.params)["mode"],
              "vehicleIdentified": bool(ctx.cp is not None and getattr(ctx.cp, "carFingerprint", None)),
              "rows": [{**_projection(row, state.level), "revision": hashlib.sha256(scope + repr(row).encode()).hexdigest(),
                        **({"alphaLong": True} if row.key in alpha_locked else {}),
                        **({"cableRequired": True} if row.key in cable_locked else {}),
                        **({"alphaLongChoices": alpha_choices[row.key]} if row.key in alpha_choices else {})}
                       for row in state.rows], "view": view_id}
    if page == "hub" or any(row.page for row in state.rows):
      rows_by_page = {page: state}
      visible: dict[str, bool] = {}

      def page_state(name: str):
        if name not in rows_by_page:
          rows_by_page[name] = self._state(name, ctx)
        return rows_by_page[name]

      def presentation_page(name: str):
        if name not in PAGES:
          return None
        try:
          return page_state(name)
        except SettingsUnavailable:
          return None

      for source, projected in zip(state.rows, result["rows"], strict=True):
        child = presentation_page(source.page) if source.page else None
        if child is not None:
          projected["levels"] = sorted(setting_levels(child, presentation_page))

      def has_car_control(name: str, visited: frozenset[str] = frozenset()) -> bool:
        if name in visited or name not in PAGES:
          return False
        if name in visible:
          return visible[name]
        try:
          rows = page_state(name).rows
        except SettingsUnavailable:
          visible[name] = False
          return False
        found = any((len(row.choices) == 2 and set(row.choices) == {"On", "Off"}) or
                    has_car_control(row.page, visited | {name}) for row in rows)
        visible[name] = found
        return found
      if page == "hub":
        sections = []
        for section_id, title, names in CAR_CONTROL_SECTIONS:
          pages = [{"id": name, "title": page_state(name).title} for name in names if has_car_control(name)]
          if pages:
            sections.append({"id": section_id, "title": title, "pages": pages})
        result["sections"] = sections
      else:
        for source, projected in zip(state.rows, result["rows"], strict=False):
          if source.page:
            projected["carVisible"] = has_car_control(source.page)
      result["levels"] = sorted(setting_levels(state, presentation_page))
      result["pageLevels"] = {name: sorted(setting_levels(snapshot, presentation_page))
                             for name, snapshot in list(rows_by_page.items()) if name != "hub"}
    if page == "vasm":
      result["editor"] = editor
      result["editorRow"] = next((index for index, row in enumerate(state.rows) if row.key == VASM_ANNOTATION), -1)
    elif page == "pip":
      result["editor"] = editor
      result["editorRow"] = next((index for index, row in enumerate(state.rows)
                                  if row.key == PIP_EDITOR and row.available), -1)
    return result

  def preview(self, view_id: str, index: int, direction: int, token: str, generation: bytes,
              *, draft: dict | None = None, value: str | int | float | None = None, reset_default: bool = False, recovery_default: bool = False) -> dict:
    with self.lock:
      self._clean()
      view = self.views.get(view_id)
    if view is None or view.session != _session_key(token) or view.generation != generation or \
       type(index) is not int or not 0 <= index < len(view.rows) or type(direction) is not int or direction not in (-1, 0, 1):
      raise SettingsChanged("Refresh settings")
    ctx = self._context(view.page)
    if ctx.cp_raw != view.cp_raw:
      raise SettingsChanged("Vehicle context changed")
    state = self._state(view.page, ctx)
    if state.rows != view.rows:
      raise SettingsChanged("Saved settings changed")
    row = state.rows[index]
    if ((not row.available and not (reset_default and recovery_default and ctx.parked and
                                    row_default(row, allow_inactive=True) is not None)) or
        not (ctx.parked or _onroad_preference(view.page, row.key))):
      raise SettingsChanged("Settings are unavailable")
    if draft is not None and not ((view.page == "vasm" and row.key == VASM_ANNOTATION) or
                                 (view.page == "pip" and row.key == PIP_EDITOR)):
      raise SettingsChanged("Unexpected camera region draft")
    special = (row.key in CONFIRM_ACTIONS or is_long_confirm_action(row.key) or
               row.key in (PIP_RESET, PIP_EDITOR, SENTRY_RESET, VASM_RESET, VASM_ANNOTATION) or row.key.startswith(PIP_FORMAT_PREFIX))
    if reset_default:
      if direction != 0 or value is not None or draft is not None:
        raise SettingsChanged("Invalid default reset")
      request = row_default(row, allow_inactive=recovery_default)
      if request is None:
        raise SettingsChanged("Default is unavailable")
    elif value is not None:
      if direction != 0 or draft is not None or special or row.repair_value or type(value) not in (str, int, float):
        raise SettingsChanged("Invalid value selection")
      if isinstance(value, str) and len(value) > 128:
        raise SettingsChanged("Invalid value selection")
      if row.choices and isinstance(value, str) and value in row.choices:
        selected = value
      elif row.step > 0 and (not row.choices or "Auto" in row.choices):
        try:
          number = float(value)
        except (ValueError, OverflowError) as error:
          raise SettingsChanged("Invalid numeric value") from error
        if not math.isfinite(number) or not row.minimum <= number <= row.maximum:
          raise SettingsChanged("Value outside setting range")
        steps = (number - row.minimum) / row.step
        if not math.isclose(steps, round(steps), rel_tol=0, abs_tol=1e-7):
          raise SettingsChanged("Value does not match setting step")
        selected = str(number)
      elif row.choices:
        raise SettingsChanged("Unavailable choice")
      else:
        raise SettingsChanged("Unavailable value selection")
      request = FeatureSettingsRequest(row.key, row.source, selected, confirmation=True,
                                       related_source=row.related_source, vehicle_fingerprint=row.vehicle_fingerprint,
                                       capability=row.capability, dependencies=row.dependencies, display_unit=row.display_unit)
    elif special:
      if direction != 0:
        raise SettingsChanged("Invalid action")
      value = ("Off" if row.value == "On" else "On") if row.key == SETUP_ACTION else "confirm"
      if row.key == "torque:surface:reset":
        value = "Reset"
      if row.key == VASM_ANNOTATION:
        if draft is None:
          raise SettingsChanged("Camera regions are required")
        try:
          value = json.dumps(draft, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (ValueError, TypeError, OverflowError, RecursionError) as error:
          raise SettingsChanged("Invalid camera regions") from error
        if validated_annotation(value) is None:
          raise SettingsChanged("Invalid camera regions")
      elif row.key == PIP_EDITOR:
        if draft is None:
          raise SettingsChanged("Camera crop is required")
        try:
          value = json.dumps(draft, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (ValueError, TypeError, OverflowError, RecursionError) as error:
          raise SettingsChanged("Invalid camera crop") from error
        if validated_editor_draft(value, read_pip(self.params).mask) is None:
          raise SettingsChanged("Invalid camera crop")
      request = FeatureSettingsRequest(row.key, row.source, value, confirmation=True,
                                       related_source=row.related_source, vehicle_fingerprint=row.vehicle_fingerprint,
                                       capability=row.capability, dependencies=row.dependencies, display_unit=row.display_unit)
    else:
      if direction == 0:
        raise SettingsChanged("Invalid action")
      request = row_change(row, direction)
      if request is None:
        raise SettingsChanged("Unavailable choice")
      request = replace(request, confirmation=True)
    # Resetting to a default stays allowed: it only puts back the saved default, which acts once the switch is on.
    if (view.page == "wheel" and not reset_default and str(getattr(ctx.cp, "brand", "")) == "tesla" and
        request.value != row.value and request.value in _alpha_long_wheel_labels() and not ctx.editing_saved_vehicle):
      if self._shown_off(ctx):
        raise SettingsChanged(ALPHA_LONG_NOTICE)
    with self.lock:
      self._clean()
      if len(self.intents) >= MAX_INTENTS:
        self.intents.pop(next(iter(self.intents)))
      intent_id = secrets.token_urlsafe(24)
      self.intents[intent_id] = _Intent(_session_key(token), generation, view.page, request, ctx.cp_raw, self.clock() + TTL,
                                         row if reset_default else None, recovery_default, row.label, row.value, row.key)
    question = _question(row, request)
    if reset_default:
      question = f"Reset {row.label} to its default? " + question
    return {"intent": intent_id, "question": question, "proposed": request.value}

  def confirm(self, intent_id: str, token: str, generation: bytes,
              *, session_valid: Callable[[], bool] = lambda: True) -> bool:
    with self.lock:
      intent = self.intents.get(intent_id)
    saved = self._confirm(intent_id, token, generation, session_valid=session_valid)
    if saved is True and intent is not None:
      try:
        key = intent.row_key if restart_tracked(intent.row_key) else intent.request.key
        self.restarts.record(key, intent.label, intent.before, intent.request.value)
      except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        pass  # A reminder must never turn a completed save into an error.
    return saved

  def _confirm(self, intent_id: str, token: str, generation: bytes,
               *, session_valid: Callable[[], bool] = lambda: True) -> bool:
    with self.lock:
      self._clean()
      intent = self.intents.get(intent_id)
      if intent is None or intent.session != _session_key(token) or intent.generation != generation:
        raise SettingsChanged("Confirmation expired")
      del self.intents[intent_id]
    ctx = self._context(intent.page)
    if not session_valid() or not (ctx.parked or _onroad_preference(intent.page, intent.request.key)) or ctx.cp_raw != intent.cp_raw:
      raise SettingsChanged("Vehicle changed or this operation requires offroad mode")
    # Check and save against the car setup the page was shown with (see _shown_context).
    shown = self._shown_context(ctx, intent.page)
    # A lock can appear after preview while the same vehicle is still running.
    if intent.reset_row is None and self._shown_off(ctx):
      _, locked, choices, _, _ = self._state_marks(intent.page, ctx)
      key = intent.row_key
      if ((key in locked and key not in choices) or intent.request.value in choices.get(key, ()) or
          (intent.page == "wheel" and ctx.cp.brand == "tesla" and intent.request.value in _alpha_long_wheel_labels())):
        raise SettingsChanged(ALPHA_LONG_NOTICE)
    if intent.reset_row is not None:
      fresh_rows = self._state(intent.page, ctx).rows
      if intent.reset_row not in fresh_rows or row_default(intent.reset_row, allow_inactive=intent.recovery_default) != intent.request:
        raise SettingsChanged("Default or saved settings changed")
    if intent.page == "pip":
      return self._pip_owner(shown, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page == "developer" and intent.request.key in (VOACC_KEY, HOLD_KEY, DRIVER_MONITORING_RESET, CALIBRATION_RESET):
      return self._device_settings_owner(shown, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page in ("appearance", "developer"):
      return self._appearance_owner(shown, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page == "sounds":
      return self._sounds_owner(shown, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page == "power" and intent.request.key != AGGRESSIVE_COOLING_KEY:
      return self._power_owner(shown, live=True, session_valid=session_valid).apply(_power_request(intent.request))
    if intent.page == "display":
      return self._display_owner(shown, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page == "sentry":
      return self._sentry_owner(shown, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page == "vasm":
      return self._vasm_owner(shown, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page == "localization":
      return self._localization_owner(shown, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page == "starport_options":
      return self._device_settings_owner(shown, live=True, session_valid=session_valid).apply(intent.request)
    owner = self._owner(shown, live=True, page=intent.page, session_valid=session_valid)
    return owner.apply(intent.request, reset_default=True) if intent.recovery_default else owner.apply(intent.request)
