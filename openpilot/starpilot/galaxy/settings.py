"""Authenticated local projection of the shared saved-feature owner."""

from openpilot.starpilot.car.hyundai.settings import AEB_ICON_KEYS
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

from openpilot.starpilot.galaxy import tesla_vehicle_text
from openpilot.starpilot.galaxy.tesla_controls import GalaxyTeslaControls
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner, AGGRESSIVE_COOLING_KEY
from openpilot.starpilot.ui.torque_feature import valid_torque_step
from openpilot.starpilot.galaxy.setting_descriptions import description
from openpilot.starpilot.galaxy.settings_mode import read_mode, save_mode
from openpilot.starpilot.galaxy.restart_needs import PendingRestarts, tracked as restart_tracked
from openpilot.starpilot.galaxy.localization_settings import LocalizationSettingsOwner
from openpilot.starpilot.system.starport.settings import UPLOADS_PARAM
from openpilot.starpilot.ui.controller_feature import SETUP_ACTION, SETUP_QUESTION
from openpilot.starpilot.ui.vehicle_bool import VEHICLE_BOOL_KEYS, confirmation_question as vehicle_question
from openpilot.starpilot.ui.conditional_feature import confirmation_question as conditional_question
from openpilot.starpilot.ui.appearance_owner import AppearanceOwner, VISUAL_SWITCHES, LABELS as APPEARANCE_LABELS
from openpilot.starpilot.ui.display_owner import AUTO_PREFIX as DISPLAY_AUTO_PREFIX, DisplayOwner, LABELS as DISPLAY_LABELS
from openpilot.starpilot.ui.sounds_owner import SoundsOwner
from openpilot.starpilot.ui.power_owner import PowerOwner, HOURS, VOLTS, POWER_KEYS, confirm_question as power_question
from openpilot.starpilot.audio.alert_volume import SPECS as SOUND_SPECS
from openpilot.starpilot.ui.presentation import Profile
from openpilot.common.hardware import HARDWARE
from openpilot.starpilot.speed_limits.runtime_settings import ADVANCE_KEYS
from openpilot.starpilot.ui.feature_settings_state import (
  FeatureRow, FeatureSettingsRequest, SettingLevel, setting_levels, FEATURE_CONFIRM_ACTIONS, is_heading, is_long_confirm_action, row_change, row_default,
)
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.galaxy.device_settings import CALIBRATION_RESET, DRIVER_MONITORING_RESET, KEY as VOACC_KEY, HOLD_KEY, DeviceSettingsOwner
from openpilot.starpilot.speed_limits.vision_gate import diagnostic_choice_enabled
from openpilot.starpilot.parked_evidence import ParkedEvidence, RESUME_SKEW_NS, fresh_offroad, host_parked
from openpilot.starpilot.ui.pip_owner import EDITOR as PIP_EDITOR, FORMAT_PREFIX as PIP_FORMAT_PREFIX, RESET as PIP_RESET, PiPOwner, validated_editor_draft
from openpilot.starpilot.ui.pip_preferences import read_pip
from openpilot.starpilot.sentry_mode.wifi import SavedNetworks
from openpilot.starpilot.ui.sentry_owner import RESET as SENTRY_RESET, WIFI as SENTRY_WIFI, SentryOwner
from openpilot.starpilot.ui.vasm_owner import ANNOTATION as VASM_ANNOTATION, RESET as VASM_RESET, VASMOwner, validated_annotation


PAGES = frozenset(("hub", "developer", "localization", "starport_options", "vehicle", "vehicle/pedal", "vehicle/radar",
                   "slc", "lane", "lane_change", "profiles", "profiles/developer", "personalities",
                   "traffic", "aggressive", "standard", "relaxed",
                   "curve", "torque", "torque/developer", "tuning", "torque/bluepilot", "aol", "wheel", "appearance", "display",
                   "data", "recording", "power", "sounds", "pip", "sentry", "vasm",
                   *(f"{name}/{category}" for name in ("traffic", "aggressive", "standard", "relaxed")
                     for category in ("acceleration", "braking", "following"))))
CONFIRM_ACTIONS = (FEATURE_CONFIRM_ACTIONS - {SETUP_ACTION}) | {*AEB_ICON_KEYS.values(), DRIVER_MONITORING_RESET, CALIBRATION_RESET}
MAX_VIEWS = 64
MAX_INTENTS = 64
TTL = 60.0
ALPHA_STATUS_TTL = 5.0
READ_CONTEXT_TTL = 0.5
CHILD_PAGES_TTL = 5.0

# Android Auto lists binary controls only.
CAR_CONTROL_SECTIONS = (
  ("lateral", "Lateral (Steering)", ("aol", "lane_change", "lane", "torque", "torque/developer")),
  ("longitudinal", "Longitudinal (Speed & Following)",
   ("profiles", "curve", "slc", "aggressive", "standard", "relaxed", "traffic")),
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
  configuration_only: bool = False  # No active or cached vehicle matching the Offroad editor.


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
      from openpilot.starpilot.car.hyundai.stock_slc_settings import slc_configurable as stock_slc_configurable
      return bool((cp.openpilotLongitudinalControl or ctx.configuration_longitudinal or slc_configurable(cp, params) or
                   (cp.carFingerprint == "HYUNDAI_I30_2026" and stock_slc_configurable(cp, params))) and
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
  return bool(page not in ("starport_options", "power", "recording") and key not in AEB_ICON_KEYS.values() and key and key != SETUP_ACTION and key not in (
    VOACC_KEY, HOLD_KEY, DRIVER_MONITORING_RESET, CALIBRATION_RESET, "IsRhdDetected", "AlphaLongitudinalEnabled",
    "ToyotaDashDistanceSync", "ToyotaFarRadarLead", "EarlyRadarLead", "AutoResumeStopSigns", "reset_profiles", "curve_reset", "slc_reset",
    "conditional:reset",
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

  def configuration_allowed(self, *, offroad: bool | None = None) -> bool:
    """Allow configuration in effective offroad mode or a fresh stationary Park."""
    if self.offroad() if offroad is None else offroad:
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
    offroad = self.offroad()
    parked = self.configuration_allowed(offroad=offroad)
    cp, cp_raw = self.runtime_vehicle()
    editing_saved = configurable_long = configuration_vehicle = configuration_only = False
    if parked and offroad:
      from openpilot.starpilot.galaxy.vehicle_configuration import settings_configuration
      physical = cp
      cp, cp_raw, editing_saved, configurable_long = settings_configuration(self.params, physical, cp_raw)
      configuration_vehicle = cp is not None
      configuration_only = cp is not None and (physical is None or physical.passive or physical.carFingerprint != cp.carFingerprint)
    units, unit_readable = read_saved(self.params, "IsMetric", 8)
    return AuthorityContext(parked, cp, cp_raw, bool(unit_readable and units == b"1"),
                            editing_saved, configurable_long, configuration_vehicle, configuration_only)


@dataclass(frozen=True)
class _View:
  session: bytes
  generation: bytes
  page: str
  rows: tuple[FeatureRow, ...]
  cp_raw: bytes | None
  expires: float
  digest: bytes = b""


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


def _alpha_long_rows(page: str, cp, source: tuple[FeatureRow, ...], *, slc_available: bool):
  """Mark only rows supplied by the vehicle's actual settings page."""
  from openpilot.starpilot.speed_limits.runtime_settings import SOURCE_PRIORITY_KEYS
  from openpilot.starpilot.ui.lane_change_feature import CLOSE, GAP
  from openpilot.starpilot.ui.tesla_set_speed_feature import LONG_MISSING, SYNC

  group = page.split("/", 1)[0]

  def needs_speed(row):
    key = row.key
    if not key or row.page or row.status or is_heading(key) or row.repair_value or key.startswith("long_repair:"):
      return False
    if key == SYNC:
      return (row.reason or "").startswith(LONG_MISSING)
    if (key in (CLOSE, GAP, VOACC_KEY, HOLD_KEY, "CustomCruise", "CustomCruiseLong") or
        key.startswith(("conditional:cem:", "long_reset:"))):
      return True
    if group == "slc":
      return not slc_available and key not in ("ShowSpeedLimits", "slc_reset") and key not in SOURCE_PRIORITY_KEYS
    if group in ("curve", "profiles", "traffic", "aggressive", "standard", "relaxed"):
      return key not in ("DisengageOnAccelerator", "reset_profiles", "curve_reset") and bool(row.choices or row.step)
    return False

  locked = {row.key for row in source if needs_speed(row)}
  rows = [replace(row, available=False) if row.key in locked and row.available else row for row in source]
  choices = {}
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


# Occasional settings Galaxy keeps out of Simple mode. The device pages are unchanged.
GALAXY_ADVANCED = {
  "display": frozenset(("KeepScreenOnGpuLoading", "RetainCameraSaturation", "DeveloperSidebar", "StockConfidenceBallWidget",
                        "HidePersonalityAlerts")),
  "slc": frozenset(ADVANCE_KEYS),
}


def _projection(row: FeatureRow, default_level: SettingLevel = SettingLevel.SIMPLE) -> dict:
  # This read-only row has no setting key. Give the cable shortcut a stable target without making the row editable.
  anchor = row.key
  if row.status and row.label == "Tesla CAN add-on cable":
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
          **({"tuningReview": row.tuning_review} if row.tuning_review else {}),
          **({"learningEligible": row.learning_eligible} if row.learning_eligible is not None else {}),
          "heading": is_heading(row.key), "collapsed": bool(row.collapsed),
          **({"status": True} if row.status else {}),
          **({"confirmOn": True} if row.key == UPLOADS_PARAM else {}),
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
  if key == "sentry:cabin" and request.value == "On":
    return "Record inside the car? While Enhanced Sentry is armed, cabin footage will be buffered and saved with events."
  if key == "sentry:live" and request.value == "On":
    return ("Enable Enhanced Sentry? The wide camera will record continuously while armed and check for people. " +
            "This uses more battery. When storage fills, the oldest unprotected Sentry motion events are removed.")
  if key.startswith(SENTRY_WIFI):
    name = row.label.removeprefix("Pause on ")
    return (f"Turn Sentry off while connected to {name}? Nothing is recorded and no motion or people alerts are sent there."
            if request.value == "On" else f"Let Sentry run while connected to {name}?")
  if key.startswith("sentry:"):
    value = f"{request.value} {row.unit}".rstrip()
    if row.step:
      return f"Set {row.label.lower()} to {value}? Changing this restarts the 90-second arming delay."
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
    return "Clear accepted findings, manual overrides and restored tuning values for this vehicle? Auto Learn history and calibration stay unchanged."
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
    return tesla_vehicle_text.question(request) or vehicle_question(request)
  if key == UPLOADS_PARAM and request.value == "On":
    return ("Turn on qlog uploads while StarPort is showing? Only qlogs upload; videos and other files still wait. " +
            "Uploading shares the processor with StarPort, so the car screen may stutter or be unavailable.")
  if key == "ToyotaAutoHold":
    return f"Set automatic brake hold to {request.value}? The next startup configures the required brake-hold safety permissions."
  value = f"{request.value} {row.unit}".rstrip()
  return f"Set {row.label.lower()} to {value}?"


class SettingsGateway:
  def __init__(self, params, context: ContextSource | None = None, *, clock=time.monotonic, starport=None, share_reads=False):
    self.params = params
    self.share_reads = share_reads
    self.context = context if context is not None else LiveContextSource(params)
    self.clock = clock
    self.starport = starport
    self.lock = threading.Lock()
    self.views: dict[str, _View] = {}
    self._plain = threading.local()  # see plain_settings
    self.intents: dict[str, _Intent] = {}
    self.restarts = PendingRestarts(params)
    self.sentry_networks = SavedNetworks()
    self._alpha_off_recent, self._alpha_off_until = False, float("-inf")
    self._cache_lock = threading.RLock()
    self._read = (None, float("-inf"))
    self._children = (None, float("-inf"), {})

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
    from openpilot.starpilot.galaxy.zerog import support_rows
    modules = support_rows()
    with self.lock:
      ctx = self.context.sample()
      sections = [{"title": "ZeroG", "rows": modules}] if modules else []
      for page in ("torque", "torque/developer", "lane", "lane_change", "aol", "profiles", "slc", "curve"):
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

  def _read_context(self) -> AuthorityContext:
    """Page reads in one burst share a sample. A save always takes its own."""
    if not self.share_reads:
      return self.context.sample()
    with self._cache_lock:
      ctx, until = self._read
      if ctx is None or self.clock() >= until:
        ctx = self.context.sample()
        self._read = (ctx, self.clock() + READ_CONTEXT_TTL)
      return ctx

  def navigation_setup(self) -> dict:
    from openpilot.starpilot.lateral.auto_lane_change import steering_capable
    from openpilot.starpilot.navigation.nav_model_feed import enabled
    from openpilot.starpilot.navigation.blind_spot import blind_spot_sensors
    ctx = self._read_context()
    return {"enabled": enabled(self.params), "parked": bool(ctx.parked), "supported": steering_capable(ctx.cp) if ctx.cp is not None else None,
            "blindSpot": blind_spot_sensors(ctx.cp) if ctx.cp is not None else None}

  def _child_pages(self, ctx: AuthorityContext) -> dict:
    """Sub-menu pages built for badges and visibility, kept briefly for the same vehicle state."""
    if not self.share_reads:
      return {}
    scope = (ctx.parked, ctx.cp_raw, ctx.metric, ctx.editing_saved_vehicle, ctx.configuration_longitudinal,
             ctx.configuration_vehicle, ctx.configuration_only, getattr(self._plain, "on", False))
    known, until, pages = self._children
    if known != scope or self.clock() >= until:
      pages = {}
      self._children = (scope, self.clock() + CHILD_PAGES_TTL, pages)
    return pages

  def warm(self) -> None:
    ctx = self._read_context()
    for page in PAGES:
      try:
        self._state(page, ctx)
      except (SettingsUnavailable, OSError, ValueError, RuntimeError, AttributeError, KeyError, TypeError):
        pass

  def forget_reads(self) -> None:
    with self._cache_lock:
      self._read = (None, float("-inf"))
      self._children = (None, float("-inf"), {})

  def _owner(self, ctx: AuthorityContext, *, live: bool = False,
             session_valid: Callable[[], bool] = lambda: True) -> FeatureSettingsOwner:
    def current() -> AuthorityContext:
      if not session_valid():
        return AuthorityContext(False, None, None)
      fresh = self.context.sample() if live else ctx
      return fresh if fresh.cp_raw == ctx.cp_raw else AuthorityContext(False, None, fresh.cp_raw)
    def authorized(group: str) -> bool:
      if not session_valid():
        return False
      fresh = self.context.sample() if live else ctx
      return fresh.cp_raw == ctx.cp_raw and _qualified(fresh, group, params=self.params)
    owner = FeatureSettingsOwner(self.params, authorized,
                                learning_messages=lambda: self.context._messages() if isinstance(self.context, LiveContextSource) else None,
                                vehicle_fingerprint=lambda: getattr(current().cp, "carFingerprint", None),
                                vehicle_params=lambda: current().cp,
                                vision_development=lambda: diagnostic_choice_enabled(os.environ, current().cp),
                                show_cruise_intervals=True,
                                configuration_longitudinal=lambda: current().configuration_longitudinal,
                                configuration_vehicle=lambda: current().configuration_vehicle,
                                galaxy=lambda: not current().editing_saved_vehicle)
    if tesla_vehicle_text.is_tesla(getattr(ctx.cp, 'carFingerprint', None)):
      owner.wheel.tesla = owner.tesla_screen.controls = GalaxyTeslaControls(owner)
    return owner

  def _same_vehicle_authority(self, ctx: AuthorityContext, *, live: bool,
                              session_valid: Callable[[], bool], parked_only: bool = False) -> Callable[[], bool]:
    def authorized() -> bool:
      if not session_valid():
        return False
      fresh = self.context.sample() if live else ctx
      return (not parked_only or fresh.parked) and fresh.cp_raw == ctx.cp_raw
    return authorized

  def _pip_owner(self, ctx: AuthorityContext, *, live: bool = False,
                 session_valid: Callable[[], bool] = lambda: True) -> PiPOwner:
    parked = self._same_vehicle_authority(ctx, live=live, session_valid=session_valid)
    return PiPOwner(self.params, parked, lambda: False)

  def _appearance_owner(self, ctx: AuthorityContext, *, live: bool = False,
                        session_valid: Callable[[], bool] = lambda: True) -> AppearanceOwner:
    authorized = self._same_vehicle_authority(ctx, live=live, session_valid=session_valid)
    return AppearanceOwner(self.params, authorized, vehicle_params=lambda: ctx.cp)

  def _sounds_owner(self, ctx: AuthorityContext, *, live: bool = False,
                    session_valid: Callable[[], bool] = lambda: True) -> SoundsOwner:
    authorized = self._same_vehicle_authority(ctx, live=live, session_valid=session_valid)
    return SoundsOwner(self.params, authorized)

  def _power_owner(self, ctx: AuthorityContext, *, live: bool = False,
                   session_valid: Callable[[], bool] = lambda: True) -> PowerOwner:
    parked = self._same_vehicle_authority(ctx, live=live, session_valid=session_valid, parked_only=True)
    return PowerOwner(self.params, parked, vehicle_params=lambda: ctx.cp)

  def _display_owner(self, ctx: AuthorityContext, *, live: bool = False,
                     session_valid: Callable[[], bool] = lambda: True) -> DisplayOwner:
    parked = self._same_vehicle_authority(ctx, live=live, session_valid=session_valid)
    return DisplayOwner(self.params, parked)

  def _sentry_owner(self, ctx: AuthorityContext, *, live: bool = False,
                    session_valid: Callable[[], bool] = lambda: True) -> SentryOwner:
    parked = self._same_vehicle_authority(ctx, live=live, session_valid=session_valid)
    return SentryOwner(self.params, parked, networks=self.sentry_networks)

  def _vasm_owner(self, ctx: AuthorityContext, *, live: bool = False,
                  session_valid: Callable[[], bool] = lambda: True) -> VASMOwner:
    parked = self._same_vehicle_authority(ctx, live=live, session_valid=session_valid)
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
    """The page, the rows Alpha Longitudinal blocks, the choices it removes, whether it is inactive, and the rows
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

  @contextmanager
  def plain_settings(self):
    """Within this thread, show and save every setting as the live car setup has it, with no Alpha Longitudinal or
    CAN cable locks. A toggle backup restore uses it: a locked setting still keeps a value, which acts once the
    switch is on or the cable is fitted."""
    previous = getattr(self._plain, "on", False)
    self._plain.on = True
    try:
      yield
    finally:
      self._plain.on = previous

  def alpha_long_off(self, ctx: AuthorityContext | None = None) -> bool:
    """Follow the loaded speed-control capability until the next car start, even after a switch edit."""
    if getattr(self._plain, "on", False):
      return False
    if ctx is None:
      ctx = self.context.sample()
    cp = ctx.cp
    # Offroad editing permission does not mean the car started with longitudinal control.
    if (ctx.editing_saved_vehicle or ctx.configuration_only or cp is None or
        getattr(cp, "openpilotLongitudinalControl", None) is not False):
      return False
    # The switch owner decides which vehicles and builds offer Alpha Longitudinal, and checks the saved value.
    switch = self._owner(ctx)._alpha_long_rows(ctx.parked)
    return bool(switch and switch[0].choices)

  def alpha_long_off_recent(self) -> bool:
    """alpha_long_off for status polls: it only changes at a car start, and a fresh sample can wait for messages.
    Saves must call alpha_long_off."""
    now = self.clock()
    if now >= self._alpha_off_until:
      self._alpha_off_recent = self.alpha_long_off()
      self._alpha_off_until = self.clock() + ALPHA_STATUS_TTL
    return self._alpha_off_recent

  def _alpha_marks(self, page: str, ctx: AuthorityContext):
    from openpilot.starpilot.car.hyundai import software_cruise_settings, stock_slc_settings
    state = self._page_state(page, ctx)
    if not self.alpha_long_off(ctx):
      return state, frozenset(), {}, False
    # Only an independent cruise path can provide speed-limit control while Alpha is inactive.
    slc = page == "slc" and (software_cruise_settings.slc_configurable(ctx.cp, self.params) or
                             stock_slc_settings.slc_configurable(ctx.cp, self.params))
    rows, locked, choices = _alpha_long_rows(page, ctx.cp, state.rows, slc_available=slc)
    return replace(state, rows=rows), locked, choices, True

  def _page_state(self, page: str, ctx: AuthorityContext):
    state = self._owner_state(page, ctx)
    advanced = GALAXY_ADVANCED.get(page, ())
    return replace(state, rows=tuple(replace(row, level=SettingLevel.ADVANCED) if row.key in advanced else row
                                     for row in state.rows)) if advanced else state

  def _owner_state(self, page: str, ctx: AuthorityContext):
    if page == "localization":
      return self._localization_owner(ctx).snapshot(include_temperature=True)
    if page in ("starport_options", "recording"):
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
      state = self._display_owner(ctx).snapshot(Profile.COMPACT if HARDWARE.get_device_type() == "mici" else Profile.LARGE)
      appearance = self._appearance_owner(ctx).snapshot(Profile.COMPACT, include_large=True)
      motion = self._appearance_owner(ctx).snapshot(Profile.COMPACT)
      return replace(state, rows=state.rows + appearance.rows + tuple(row for row in motion.rows if row.key in VISUAL_SWITCHES))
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
    if page == "vehicle":
      state = replace(state, rows=tuple(tesla_vehicle_text.vehicle_rows(state.rows, self.params)))
    if page == "data":
      state = replace(state, title="Data & Connections")
    if page == "hub":
      state = replace(state, rows=state.rows + (
        FeatureRow("", "Developer", "Advanced driving and display settings", page="developer", available=True),
      ))
    if page in ("torque", "torque/developer"):
      state = replace(state, rows=tuple(row for row in state.rows if row.key not in ("torque:factor:reset", "torque:friction:reset")))
    if page in ("vehicle", "vehicle/pedal", "vehicle/radar"):
      from openpilot.starpilot.ui.preap_radar_feature import DEVICE_ONLY, DEVICE_ONLY_REASON
      state = replace(state, rows=tuple(replace(row, available=False, reason=DEVICE_ONLY_REASON) if row.key in DEVICE_ONLY else row
                                        for row in state.rows))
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

  def page(self, page: str, token: str, generation: bytes, known: str | None = None) -> dict:
    with self._cache_lock:
      return self._render_page(page, token, generation, known)

  def _render_page(self, page: str, token: str, generation: bytes, known: str | None = None) -> dict:
    if page not in PAGES:
      raise SettingsUnavailable("Unknown page")
    ctx = self._read_context()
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
    scope = hashlib.sha256(_session_key(token) + generation + (ctx.cp_raw or b"")).digest()
    result = {"page": page, "title": state.title, "subtitle": state.subtitle, "parked": state.parked, "level": state.level,
              "levels": sorted({state.row_level(row) for row in state.rows if not is_heading(row.key)}),
              "settingsMode": read_mode(self.params)["mode"],
              "vehicleIdentified": bool(ctx.cp is not None and getattr(ctx.cp, "carFingerprint", None)),
              "rows": [{**_projection(row, state.level), "revision": hashlib.sha256(scope + repr(row).encode()).hexdigest(),
                        **({"alphaLong": True} if row.key in alpha_locked else {}),
                        **({"cableRequired": True} if row.key in cable_locked else {}),
                        **({"alphaLongChoices": alpha_choices[row.key]} if row.key in alpha_choices else {})}
                       for row in state.rows]}
    if page == "hub" or any(row.page for row in state.rows):
      rows_by_page = {page: state}
      visible: dict[str, bool] = {}
      children = self._child_pages(ctx)

      def page_state(name: str):
        if name not in rows_by_page:
          if name not in children:
            children[name] = self._state(name, ctx)
          rows_by_page[name] = children[name]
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
    digest = hashlib.sha256(repr(result).encode()).digest()
    session = _session_key(token)
    with self.lock:
      self._clean()
      held = self.views.get(known) if known else None
      if (known is not None and held is not None and held.digest == digest and held.session == session and held.generation == generation and
          held.page == page and held.cp_raw == ctx.cp_raw and held.rows == state.rows):
        del self.views[known]
        self.views[known] = replace(held, expires=self.clock() + TTL)
        return {"page": page, "unchanged": True, "view": known}
      if len(self.views) >= MAX_VIEWS:
        self.views.pop(next(iter(self.views)))
      view_id = secrets.token_urlsafe(24)
      self.views[view_id] = _View(session, generation, page, state.rows, ctx.cp_raw, self.clock() + TTL, digest)
    result["view"] = view_id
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
        if not math.isclose(steps, round(steps), rel_tol=0, abs_tol=1e-7) and not valid_torque_step(row, number):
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
      value = ("Off" if row.value == "On" else "On") if row.key in (SETUP_ACTION, *AEB_ICON_KEYS.values()) else "confirm"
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
      if self.alpha_long_off(ctx):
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
    try:
      saved = self._confirm(intent_id, token, generation, session_valid=session_valid)
    finally:
      self.forget_reads()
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
    if intent.reset_row is None and self.alpha_long_off(ctx):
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
      return self._pip_owner(ctx, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page == "developer" and intent.request.key in (VOACC_KEY, HOLD_KEY, DRIVER_MONITORING_RESET, CALIBRATION_RESET):
      return self._device_settings_owner(ctx, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page in ("appearance", "developer"):
      return self._appearance_owner(ctx, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page == "sounds":
      return self._sounds_owner(ctx, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page == "power" and intent.request.key != AGGRESSIVE_COOLING_KEY:
      return self._power_owner(ctx, live=True, session_valid=session_valid).apply(_power_request(intent.request))
    if intent.page == "display":
      if intent.request.key in APPEARANCE_LABELS or intent.request.key in VISUAL_SWITCHES or intent.request.key == "CameraView":
        return self._appearance_owner(ctx, live=True, session_valid=session_valid).apply(intent.request)
      return self._display_owner(ctx, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page == "sentry":
      return self._sentry_owner(ctx, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page == "vasm":
      return self._vasm_owner(ctx, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page == "localization":
      return self._localization_owner(ctx, live=True, session_valid=session_valid).apply(intent.request)
    if intent.page in ("starport_options", "recording"):
      return self._device_settings_owner(ctx, live=True, session_valid=session_valid).apply(intent.request)
    from openpilot.starpilot.ui.preap_radar_feature import DEVICE_ONLY
    if intent.request.key in DEVICE_ONLY:
      raise SettingsChanged("Change this on the device")
    owner = self._owner(ctx, live=True, session_valid=session_valid)
    return owner.apply(intent.request, reset_default=True) if intent.recovery_default else owner.apply(intent.request)
