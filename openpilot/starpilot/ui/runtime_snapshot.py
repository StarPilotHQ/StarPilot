"""Read-only bridge from current UIState messages to immutable StarPilot views.

No message default, missing drive history, or old onroad message is presented as
an observed value. This module has no transport construction or write path.
"""

from openpilot.starpilot.zerog import themed
from openpilot.starpilot.ui.onroad_customization import STOPPED_TIMER_WIDGET, default_document, placement, read_customization
# Temporary old-route replay compatibility; remove with the marked hook below.
from openpilot.starpilot.ui.old_starpilot_route_shim import speed_limit_fallback

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
import math
import time
from typing import Any
from capnp.lib.capnp import _DynamicStructReader
from openpilot.starpilot.galaxy.access import AccessStatus, GalaxyAccessOwner
from openpilot.starpilot.car.brake_lights import detected_vehicle
from openpilot.starpilot.ui.appearance_preferences import CameraViewChoice, OnroadAppearance, onroad_appearance
from openpilot.starpilot.ui.brand import DISPLAY_VERSION, home_description
from openpilot.starpilot.conditional_mode.curve import CRUISING_SPEED_MPS
from openpilot.starpilot.model_geometry import road_curvature
from openpilot.starpilot.curve_speed.status import CurvatureDisplay, observation as curve_observation
from openpilot.starpilot.conditional_mode.policy import ModeChoice
from openpilot.starpilot.conditional_mode.manual import TRAFFIC_MODE_ACTION, read_button_map
from openpilot.starpilot.feature_capabilities import lateral_supported, longitudinal_supported
from openpilot.starpilot.aol.wire import INTENT_SERVICE, decode_intent
from openpilot.starpilot.conditional_mode.projection import paired_clocks_ns
from openpilot.starpilot.conditional_mode.runtime_settings import ConditionalSettingsOwner, experimental_available
from openpilot.starpilot.conditional_mode.status import settings_fingerprint
from openpilot.starpilot.longitudinal.profile_runtime import read_traffic_settings
from openpilot.starpilot.parked_evidence import ParkedEvidence, RESUME_SKEW_NS, fresh_offroad, host_parked
from openpilot.starpilot.ui.conditional_status import ConditionalDisplayProjector, ConditionalPerceptionProjector, configured_mode
from openpilot.starpilot.ui.traffic_status import TrafficDisplayProjector
from openpilot.starpilot.ui.drive_mode_notice import DriveModeNotice
from openpilot.starpilot.controllers.mode_actions import SwitchbackStatusOwner
from openpilot.starpilot.ui.wheel_feedback import observe_wheel_acceleration
from openpilot.starpilot.ui.wheel_rotation import observe_wheel_rotation, read_rotation
from openpilot.starpilot.ui.torque_feedback import observe_torque_feedback
from openpilot.starpilot.ui.live_developer_sidebar import DeveloperMetrics

from openpilot.cereal import log
from openpilot.cereal.services import SERVICE_LIST
from openpilot.tools.replay.display_clock import BOOT_TIME_SERVICES
from opendbc.car.gm.values import bolt_pedal_in_drive_requires_low
from opendbc.car.subaru.values import CAR as SUBARU_CAR, FROGGER_ANGLE_SIBLINGS
from opendbc.car.structs import car as car_schema
from openpilot.starpilot.ui.device_state import DeviceRequest, DeviceState
from openpilot.starpilot.ui.home_state import DriveStatsData, HomeMode, HomeState
from openpilot.starpilot.models.jetlink_status import JetlinkStatusFeed
from openpilot.starpilot.ui.onroad_state import conditional_lead_from_message
from openpilot.starpilot.ui.onroad_state import (AlertSize, BorderSignals, ObservationKind, OnroadAlert,
                                                OnroadState, SpeedLimitObservation, is_personality_notice, speed_limit_from_message)
from openpilot.starpilot.ui.unified_speed_presentation import (displayed_adjusted_limit_mps, displayed_limit_mps,
                                                              positive, retaining_limit)
from openpilot.starpilot.ui.onroad_stopped_timer import StoppedTimer
from openpilot.starpilot.speed_limits.vision.stop_observation import StopConfirmation
from openpilot.starpilot.ui.onroad_lane_alerts import lateral_lane_alert, turn_notice
from openpilot.starpilot.ui.onroad_camera import ReverseDriverCamera
from openpilot.starpilot.navigation.wire import SteadyDistance
from openpilot.starpilot.ui.navigation_state import AUTO_TURNS, LANE_CUES, navigation_display, official_navigation_display
from openpilot.starpilot.ui.settings_state import Destination, DestinationAvailability, SettingsState
from openpilot.starpilot.ui.shell import ShellMode, ShellSnapshot
from openpilot.starpilot.ui.software_state import SoftwareRequest, SoftwareState
from openpilot.starpilot.ui.toggles_state import Personality, ToggleKey, TogglesState
from openpilot.starpilot.saved_source import read_saved
from openpilot.starpilot.speed_limits import offset_document


SLC_SIGN_HOLD_NS = 150_000_000
SLC_PENDING_HOLD_NS = 3_000_000_000  # map limits drop out for a second or two while a new limit waits for the driver
EVENTS_DISPLAY_MAX_AGE_NS = 1_500_000_000  # selfdrived sends onroadEvents on every change and at least once a second


def _boot_time_ns() -> int:
  return time.clock_gettime_ns(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))


def _clock_pair(mono_clock: Callable[[], int], boot_clock: Callable[[], int]) -> tuple[int, int, int] | None:
  try:
    before = mono_clock()
    boot = boot_clock()
    after = mono_clock()
  except (OSError, RuntimeError, TypeError, ValueError, OverflowError):
    return None
  if (type(before) is not int or type(boot) is not int or type(after) is not int or
      min(before, boot, after) <= 0 or after < before or after - before > RESUME_SKEW_NS):
    return None
  return after, boot, boot - ((before + after) // 2)


def _message_at_age(sm: Any, service: str, now_ns: int, after_frame: int, max_age_ns: int,
                    *, recv_now_ns: int | None = None) -> Any | None:
  try:
    replay = getattr(sm, "replay_sample", None)
    if replay is not None:
      if not replay.valid:
        return None
      if service in BOOT_TIME_SERVICES:
        if type(replay.boot_ns) is not int or replay.boot_ns <= 0:
          return None
        now_ns = replay.boot_ns
    stamp = int(sm.logMonoTime[service])
    if (not sm.valid[service] or not sm.alive[service] or stamp <= 0 or stamp > now_ns or
        now_ns - stamp > max_age_ns or int(sm.recv_frame[service]) <= after_frame):
      return None
    if recv_now_ns is not None and not (replay is not None and replay.paused):
      receipt_age = (replay.host_ns if replay is not None else recv_now_ns) - int(sm.recv_time[service] * 1e9)
      if not 0 <= receipt_age <= max_age_ns:
        return None
    return sm[service]
  except (AttributeError, KeyError, TypeError, ValueError, OverflowError, ZeroDivisionError):
    return None


def current_message(sm: Any, service: str, now_ns: int, *, after_frame: int = 0,
                    boot_now_ns: int | None = None) -> Any | None:
  """Require native transport validity, age and a post-transition receive."""
  frequency = SERVICE_LIST[service].frequency
  max_age_ns = int(2e9 / frequency) if frequency else 1_000_000_000
  if service == "pandaStates":
    if boot_now_ns is None:
      replay = getattr(sm, "replay_sample", None)
      if replay is not None:
        if not replay.valid or replay.boot_ns is None:
          return None
        return _message_at_age(sm, service, replay.boot_ns, after_frame, max_age_ns, recv_now_ns=replay.host_ns)
      pair = _clock_pair(time.monotonic_ns, _boot_time_ns)
      if pair is None:
        return None
      boot_now_ns = now_ns + pair[2]
    return _message_at_age(sm, service, boot_now_ns, after_frame, max_age_ns, recv_now_ns=now_ns)
  return _message_at_age(sm, service, now_ns, after_frame, max_age_ns)


# Car buttons (wheel, stalk) are handled part-way through a screen frame, after the frame's other work. The same age the
# scroll wheel's comma-speed actions allow (conditional_mode.ui_action.SOURCE_MAX_AGE_NS).
INPUT_MAX_AGE_NS = 250_000_000


def input_message(sm: Any, service: str, now_ns: int, *, after_frame: int = 0) -> Any | None:
  """current_message for a car button: the same checks, with the age stretched to INPUT_MAX_AGE_NS for fast services
  (two periods of a 100 Hz message is 20 ms, less than the work done in the frame before the button is handled)."""
  frequency = SERVICE_LIST[service].frequency
  max_age_ns = max(int(2e9 / frequency) if frequency else 1_000_000_000, INPUT_MAX_AGE_NS)
  return _message_at_age(sm, service, now_ns, after_frame, max_age_ns)


def display_message(sm: Any, service: str, now_ns: int, *, after_frame: int = 0) -> Any | None:
  """Allow a bounded UI frame gap without extending control-action freshness."""
  max_age_ns = 200_000_000
  if getattr(sm, 'replay_sample', None) is not None:
    spec = SERVICE_LIST[service]
    if spec.frequency and spec.decimation:
      # Account for qlog decimation during replay.
      max_age_ns = max(max_age_ns, min(1_000_000_000, int(2e9 * spec.decimation / spec.frequency)))
  return _message_at_age(sm, service, now_ns, after_frame, max_age_ns)


def display_aol_latch(sm: Any, now_ns: int, *, after_frame: int) -> bool:
  raw = display_message(sm, INTENT_SERVICE, now_ns, after_frame=after_frame)
  intent = decode_intent(raw) if raw is not None else None
  return bool(intent is not None and intent.settingsQualified and intent.producerSessionId and intent.sequence > 0 and
              int(sm.logMonoTime[INTENT_SERVICE]) == intent.carStateLogMonoTime == intent.observedMonoTime and
              0 < intent.observedMonoTime <= now_ns <= intent.validUntilMonoTime and intent.lateralArmed)


def current_curve_message(sm: Any, now_ns: int, *, after_frame: int = 0) -> Any | None:
  """Read the nested Curve payload without treating SLC's Event.valid as its validity."""
  try:
    replay = getattr(sm, "replay_sample", None)
    if replay is not None and not replay.valid:
      return None
    stamp = int(sm.logMonoTime["slcState"])
    frequency = SERVICE_LIST["slcState"].frequency
    max_age_ns = int(2e9 / frequency) if frequency else 1_000_000_000
    if (not sm.alive["slcState"] or stamp <= 0 or stamp > now_ns or now_ns - stamp > max_age_ns or
        int(sm.recv_frame["slcState"]) <= after_frame):
      return None
    return sm["slcState"]
  except (AttributeError, KeyError, TypeError, ValueError, ZeroDivisionError):
    return None


def _finite(value: Any, *, positive: bool = False) -> float | None:
  try:
    number = float(value)
  except (TypeError, ValueError, OverflowError):
    return None
  if not math.isfinite(number) or (positive and number <= 0) or (not positive and number < 0):
    return None
  return number


def _display_speed(value: Any) -> float | None:
  try:
    speed = float(value)
  except (TypeError, ValueError, OverflowError):
    return None
  return max(0.0, speed) if math.isfinite(speed) else None


def _model_confidence(model: Any | None) -> float | None:
  if model is None:
    return None
  try:
    predictions = model.meta.disengagePredictions
    brake = [float(value) for value in predictions.brakeDisengageProbs]
    steer = [float(value) for value in predictions.steerOverrideProbs]
    if not brake or not steer or any(not math.isfinite(value) or not 0 <= value <= 1 for value in (*brake, *steer)):
      return None
    return (1 - max(brake)) * (1 - max(steer))
  except (AttributeError, TypeError, ValueError, OverflowError):
    return None


def _text(params: Any, key: str, fallback: str = "") -> str:
  try:
    value = params.get(key)
  except (KeyError, OSError, ValueError):
    return fallback
  if isinstance(value, bytes):
    value = value.decode("utf-8", "replace")
  return str(value) if value is not None else fallback


def _flag(params: Any, key: str) -> bool:
  try:
    return bool(params.get_bool(key))
  except (KeyError, OSError, ValueError):
    return False


def _commit_date(raw: str) -> str:
  try:
    return datetime.fromtimestamp(int(raw.strip("'").split()[0]), UTC).strftime("%b %-d")
  except (ValueError, IndexError, OverflowError, OSError):
    return ""


def _alert(message: Any | None) -> OnroadAlert:
  if message is None:
    return OnroadAlert()
  try:
    size = (AlertSize.NONE, AlertSize.SMALL, AlertSize.MID, AlertSize.FULL)[int(message.alertSize.raw)]
    status = int(message.alertStatus.raw)
    visual = getattr(message, 'alertHudVisual', 0)
    return OnroadAlert(size, str(message.alertText1), str(message.alertText2), status == 2,
                       str(getattr(message, 'alertType', '')), status == 1,
                       int(getattr(visual, 'raw', visual)))
  except (AttributeError, TypeError, ValueError, IndexError):
    return OnroadAlert()


_ALERT_TRANSPORT_TIMEOUT_NS = 5_000_000_000  # Upstream selfdriveState display timeout.
_ALERT_CRITICAL_TIMEOUT_NS = 10_000_000_000


def current_alert(sm: Any, now_ns: int, *, after_frame: int) -> OnroadAlert:
  """Keep an admitted alert until an explicit clear or upstream transport timeout."""
  try:
    service = 'selfdriveState'
    stamp = int(sm.logMonoTime[service])
    receipt = int(sm.recv_time[service] * 1e9)
    replay = getattr(sm, "replay_sample", None)
    if replay is not None and not replay.valid:
      return OnroadAlert()
    receipt_now = replay.host_ns if replay is not None else now_ns
    if (not sm.valid[service] or int(sm.recv_frame[service]) <= after_frame or
        stamp <= 0 or stamp > now_ns or receipt <= 0 or receipt > receipt_now):
      return OnroadAlert()
    missing_ns = 0 if replay is not None and replay.paused else receipt_now - receipt
    if missing_ns > _ALERT_TRANSPORT_TIMEOUT_NS:
      previous = sm[service]
      if bool(previous.enabled) and missing_ns < _ALERT_TRANSPORT_TIMEOUT_NS + _ALERT_CRITICAL_TIMEOUT_NS:
        return OnroadAlert(AlertSize.FULL, 'TAKE CONTROL IMMEDIATELY', 'System Unresponsive', True)
      return OnroadAlert(AlertSize.FULL, 'System Unresponsive', 'Reboot Device', True)
    return _alert(sm[service])
  except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
    return OnroadAlert()


def _personality(raw: Any) -> Personality:
  try:
    return (Personality.AGGRESSIVE, Personality.STANDARD, Personality.RELAXED)[int(raw)]
  except (TypeError, ValueError, IndexError):
    return Personality.STANDARD


class PersonalityNotice:
  """Show one short notice for an observed onroad personality transition."""

  def __init__(self) -> None:
    self._drive_frame: int | None = None
    self._last: int | None = None
    self._until_ns = 0
    self._label = ""

  def update(self, source: Any | None, *, drive_frame: int, event_ns: int, now_ns: int,
             native_alert: OnroadAlert, hide: bool = False) -> OnroadAlert:
    if hide and is_personality_notice(native_alert):
      native_alert = OnroadAlert()
    try:
      value = getattr(source, "personality", None)
      if value is None:
        raise ValueError("Missing personality observation")
      personality = int(getattr(value, "raw", value))
      if personality not in (0, 1, 2) or event_ns <= 0 or event_ns > now_ns:
        raise ValueError("Invalid personality observation")
    except (AttributeError, TypeError, ValueError):
      self._drive_frame = None
      self._last = None
      self._until_ns = 0
      return native_alert
    if self._drive_frame != drive_frame or self._last is None or now_ns < event_ns:
      self._drive_frame = drive_frame
      self._last = personality
      self._until_ns = 0
    elif personality != self._last:
      self._last = personality
      self._label = ("Aggressive", "Standard", "Relaxed")[personality]
      self._until_ns = event_ns + 1_500_000_000
    if hide:
      self._until_ns = 0
      return native_alert
    if native_alert.size != AlertSize.NONE:
      return native_alert
    if now_ns < self._until_ns:
      return OnroadAlert(AlertSize.MID, self._label, "Driving Personality", alert_type="personalityChanged/warning")
    return native_alert


class RuntimeSnapshotAdapter:
  """Build one coherent display snapshot after each UIState.update()."""

  def __init__(self, ui_state: Any, galaxy_access: GalaxyAccessOwner | None = None,
               bluetooth_powered: Callable[[], str | bool] | None = None,
               *, home_stats: Callable[[bool], DriveStatsData | None] | None = None,
               mono_clock: Callable[[], int] = time.monotonic_ns,
               boot_clock: Callable[[], int] = _boot_time_ns):
    self.ui_state = ui_state
    self.software_update = None
    self.galaxy_access = galaxy_access
    self.bluetooth_powered = bluetooth_powered
    self.home_stats = home_stats
    self._customization_value = default_document()
    self._appearance_value = OnroadAppearance()
    self._appearance_read_ns: int | None = None
    self._slc_offset_schedule = None
    # A second screen (Android Auto) swaps in its own display choices before anything uses them.
    self.appearance_override: Callable[[OnroadAppearance], OnroadAppearance] | None = None
    self._last_mode: ShellMode | None = None
    self._jetlink = JetlinkStatusFeed()
    self._onroad_ancillary: tuple[int, tuple[bool, int, bool], ShellSnapshot] | None = None
    self._onroad_view_ancillary: tuple[int, tuple[bool, int, bool], ShellSnapshot] | None = None
    self._conditional = ConditionalDisplayProjector()
    self._conditional_perception = ConditionalPerceptionProjector()
    self._last_aol = None
    self._initial_steering = False
    self._last_cruise = None
    self._stock_resume_drive: tuple[int, int] | None = None
    self._stock_resume_kph: float | None = None
    self._initial_gas = False
    self._conditional_choice: ModeChoice | None = None
    self._saved_e2e: bool | None = None
    self._conditional_read_ns: int | None = None
    self._saved_safe_mode = False
    self._display_cp = None
    self._lateral_display_supported = False
    self._longitudinal_display_supported = False
    self._traffic = TrafficDisplayProjector()
    self._switchback = SwitchbackStatusOwner()
    self._curve_curvature = CurvatureDisplay()
    self._steady_distance = SteadyDistance()
    self._manual_curve_stamp: tuple[int, int] | None = None
    self._manual_curve_ahead = False
    self._preview_lead = None
    self._lead_candidate = None
    self._traffic_settings = ConditionalSettingsOwner(ui_state.params)
    self._traffic_context_ns: int | None = None
    self._traffic_map_fingerprint: str | None = None
    self._traffic_map_assigned = False
    self._traffic_profile_valid = False
    self._personality_notice = PersonalityNotice()
    self._slowdown_since = None
    self._slowdown_last = None
    self._drive_mode_notice = DriveModeNotice(ui_state.params)
    self._turn_notice = None
    self._stopped_timer = StoppedTimer()
    self._replay_stopped_history = False
    self._developer_metrics = DeveloperMetrics()
    self._developer_delay = None
    self._developer_delay_key = None
    self._developer_delay_read_ns = None
    self._reverse_driver_camera = ReverseDriverCamera()
    self._vision_stop = StopConfirmation(display_only=True)
    self._slc_sign_cache: tuple[int, tuple[int, int], str, SpeedLimitObservation] | None = None
    self._slc_pending_live: tuple[int, tuple, SpeedLimitObservation] | None = None
    self._mono_clock, self._boot_clock = mono_clock, boot_clock
    self._device_after_mono_ns = mono_clock()
    self._device_offset_ns: int | None = None
    self._last_pair_offset_ns: int | None = None
    self._pair_failed = False
    self._replay_epoch: int | None = None

  def _parked(self, ui: Any, pair: tuple[int, int, int] | None, *, model_download: bool = False) -> bool:
    if host_parked():
      return not ui.started
    if pair is None:
      self._device_offset_ns = None
      self._pair_failed = True
      return False
    mono_now, boot_now, offset = pair
    if self._pair_failed:
      self._device_after_mono_ns = max(self._device_after_mono_ns, mono_now)
      self._device_offset_ns = None
      self._pair_failed = False
    if self._last_pair_offset_ns is not None and abs(offset - self._last_pair_offset_ns) > RESUME_SKEW_NS:
      self._device_after_mono_ns = max(self._device_after_mono_ns, mono_now)
      self._device_offset_ns = None
    self._last_pair_offset_ns = offset
    sm = ui.sm
    try:
      if sm.updated["deviceState"] and int(sm.logMonoTime["deviceState"]) > self._device_after_mono_ns:
        self._device_offset_ns = offset
      if ui.started:
        return False
      pandas = sm["pandaStates"]
      evidence = ParkedEvidence(
        not ui.started, bool(sm.seen["deviceState"]), bool(sm.alive["deviceState"]), bool(sm.valid["deviceState"]),
        bool(sm["deviceState"].started), int(sm.logMonoTime["deviceState"]),
        int(sm.recv_time["deviceState"] * 1e9), self._device_offset_ns, self._device_after_mono_ns,
        bool(sm.seen["pandaStates"]), bool(sm.alive["pandaStates"]), bool(sm.valid["pandaStates"]),
        int(sm.logMonoTime["pandaStates"]), int(sm.recv_time["pandaStates"] * 1e9),
        tuple(bool(p.ignitionLine or p.ignitionCan) for p in pandas),
      )
      allow_bench = model_download and not pandas and ui.params.get_bool("IsOffroad") is True
      return fresh_offroad(evidence, now_mono_ns=mono_now, now_boot_ns=boot_now, allow_bench=allow_bench)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError, RuntimeError):
      return False

  def invalidate_appearance(self) -> None:
    self._appearance_read_ns = None

  def confirmed_offroad(self) -> bool:
    """Recheck transport evidence without changing presentation state."""
    if getattr(self.ui_state, "replay_clock", None) is not None:
      return False
    return self._parked(self.ui_state, _clock_pair(self._mono_clock, self._boot_clock))

  def model_download_allowed(self) -> bool:
    if getattr(self.ui_state, "replay_clock", None) is not None:
      return False
    return self._parked(self.ui_state, _clock_pair(self._mono_clock, self._boot_clock), model_download=True)

  def connectivity_allowed(self) -> bool:
    """Fresh effective offroad admission for connectivity setup, regardless of ignition."""
    return self.confirmed_offroad()

  def _show_generic_slowdown(self, target: float | None, now_ns: int) -> bool:
    if target is None or target > -.30:
      self._slowdown_since = self._slowdown_last = None
      return False
    if self._slowdown_since is None or self._slowdown_last is None or not 0 <= now_ns - self._slowdown_last <= 250_000_000:
      self._slowdown_since = now_ns
    self._slowdown_last = now_ns
    return target <= -.45 or now_ns - self._slowdown_since >= 750_000_000

  def build(self, mode: ShellMode, selected: Destination = Destination.STAR, *, compact_y: float = 0,
            compact_scroll_x: float = 0, sidebar_expanded: bool = True, now_ns: int | None = None,
            menu_only: bool = False, stopped_timer_enabled: bool | None = None,
            onroad_view_only: bool = False, stopped_timer_profile: str = "compact",
            weather_enabled: bool | None = None) -> ShellSnapshot:
    replay = getattr(self.ui_state, "replay_sample", None)
    if getattr(self.ui_state, "replay_clock", None) is not None:
      if replay is not None and replay.epoch != self._replay_epoch:
        self.__init__(self.ui_state, self.galaxy_access, self.bluetooth_powered,
                      mono_clock=self._mono_clock, boot_clock=self._boot_clock)
        self._replay_epoch = replay.epoch
      now_ns = replay.now_ns if replay is not None and replay.valid else 0
      traffic_clock = (replay.now_ns, replay.boot_ns) if replay is not None and replay.valid and replay.boot_ns is not None else None
    else:
      now_ns = time.monotonic_ns() if now_ns is None else now_ns
      # Pair the Traffic clocks before settings reads and snapshot work can delay them.
      traffic_clock = paired_clocks_ns()
    if mode != ShellMode.ONROAD or self._last_mode != ShellMode.ONROAD:
      self._onroad_ancillary = None
      self._onroad_view_ancillary = None
    if mode == ShellMode.ONROAD and self._last_mode == ShellMode.SETTINGS:
      self.invalidate_appearance()
      self._conditional_read_ns = None
    self._last_mode = mode
    if (self._appearance_read_ns is None or now_ns < self._appearance_read_ns or
        now_ns - self._appearance_read_ns >= 1_000_000_000):
      original = read_customization(self.ui_state.params)
      self._customization_value = themed(original)
      if stopped_timer_profile == "compact":
        from openpilot.starpilot.ui.umbra import menu_theme
        menu_theme.update_panels(self._customization_value if self._customization_value is not original else None)
      rotation_raw, rotation_readable = read_rotation(self.ui_state.params)
      self._customization_value['layouts']['large']['steering_wheel'].pop('rotate', None)
      if rotation_readable and rotation_raw == b'1':
        self._customization_value['layouts']['large']['steering_wheel']['rotate'] = True
      self._appearance_value = onroad_appearance(self.ui_state.params)
      if self._appearance_value.wheel_brake_lights and detected_vehicle(self.ui_state.params, self.ui_state.CP) is None:
        self._appearance_value = replace(self._appearance_value, wheel_brake_lights=False)
      self._navigation_enabled = _flag(self.ui_state.params, "NavigationEnabled")
      self._turn_initiation = _flag(self.ui_state.params, "AutomaticTurnInitiation")
      self._show_curve_status = _flag(self.ui_state.params, "ShowCSCStatus")
      self._saved_safe_mode = _flag(self.ui_state.params, "SafeMode")
      try:
        raw, readable = read_saved(self.ui_state.params, "SLCOffsetSchedule", offset_document.MAX_DOCUMENT_BYTES)
        offsets = offset_document.decode(raw) if readable and raw is not None else None
        self._slc_offset_schedule = offsets.schedule() if isinstance(offsets, offset_document.OffsetDocument) else None
      except (AttributeError, OSError, TypeError, ValueError, OverflowError):
        self._slc_offset_schedule = None
      if self.appearance_override is not None:
        self._appearance_value = self.appearance_override(self._appearance_value)
      self._appearance_read_ns = now_ns
    ui, params = self.ui_state, self.ui_state.params
    if getattr(ui, "replay_clock", None) is None:
      self._conditional_choice = ModeChoice.STOCK
      self._saved_e2e = experimental_available(ui.CP) and not self._saved_safe_mode
    elif (self._conditional_read_ns is None or now_ns < self._conditional_read_ns or
        now_ns - self._conditional_read_ns >= 1_000_000_000):
      # A route with no recorded preference must not acquire the live Automatic default.
      try:
        self._conditional_choice, self._saved_e2e = configured_mode(params, default=None if replay is not None else ModeChoice.STOCK)
        self._conditional_read_ns = now_ns
      except BlockingIOError:
        pass  # Keep the last selection while a mode change is being committed.
    sm = ui.sm
    device = current_message(sm, "deviceState", now_ns)
    if getattr(ui, "replay_clock", None) is not None:
      pair = ((replay.now_ns, replay.boot_ns, replay.boot_ns - replay.now_ns)
              if replay is not None and replay.valid and replay.boot_ns is not None else None)
    else:
      pair = _clock_pair(self._mono_clock, self._boot_clock)
    pandas = current_message(sm, "pandaStates", now_ns, boot_now_ns=now_ns + pair[2]) if pair is not None else None
    panda_connected = bool(pandas and any(p.pandaType != log.PandaState.PandaType.unknown for p in pandas))
    # UIState owns drive transitions. Health-message freshness governs actions,
    # not the lifetime of the camera, widget filters, and engagement animations.
    started = bool(ui.started)
    confirmed_offroad = self._parked(ui, pair) if getattr(ui, "replay_clock", None) is None else False
    after = ui.started_frame if ui.started else 0
    drive_id = int(getattr(sm["deviceState"], "startedMonoTime", 0)) if started else 0
    car = current_message(sm, "carState", now_ns, after_frame=after) if started else None
    control = current_message(sm, "carControl", now_ns, after_frame=after) if started else None
    controls = current_message(sm, "controlsState", now_ns, after_frame=after) if started else None
    selfdrive = current_message(sm, "selfdriveState", now_ns, after_frame=after) if started else None
    display_car = car if car is not None else display_message(sm, "carState", now_ns, after_frame=after) if started else None
    display_control = control if control is not None else display_message(sm, "carControl", now_ns, after_frame=after) if started else None
    display_controls = controls if controls is not None else display_message(sm, "controlsState", now_ns, after_frame=after) if started else None
    display_selfdrive = selfdrive if selfdrive is not None else display_message(sm, "selfdriveState", now_ns, after_frame=after) if started else None
    display_model = display_message(sm, "modelV2", now_ns, after_frame=after) if started else None
    display_radar = display_message(sm, "radarState", now_ns, after_frame=after) if started else None
    display_plan = display_message(sm, 'longitudinalPlan', now_ns, after_frame=after) if started else None
    display_lead = bool(display_plan is not None and
                        (display_plan.hasLead or getattr(display_plan, 'longitudinalPlanSource', None) == 'lead1'))
    display_force_stop = display_message(sm, 'starpilotLongitudinalPlan', now_ns, after_frame=after) if started else None
    display_events = _message_at_age(sm, 'onroadEvents', now_ns, after, EVENTS_DISPLAY_MAX_AGE_NS) if started else None
    display_monitor = display_message(sm, 'driverMonitoringState', now_ns, after_frame=after) if started else None
    if display_monitor is not None:
      self._display_rhd = bool(display_monitor.isRHD)
    native_alert = current_alert(sm, now_ns, after_frame=after) if started else OnroadAlert()
    native_alert = lateral_lane_alert(native_alert, car=display_car, control=display_control,
                                      model=display_model, selfdrive=display_selfdrive)
    alert = self._personality_notice.update(
      display_selfdrive, drive_frame=after, event_ns=int(sm.logMonoTime['selfdriveState']) if display_selfdrive is not None else 0,
      now_ns=now_ns, native_alert=native_alert, hide=self._appearance_value.hide_personality_alerts)
    slc = display_message(sm, "slcState", now_ns, after_frame=after) if started else None
    curve_envelope = current_curve_message(sm, now_ns, after_frame=after) if started else None
    curve = self._curve_curvature.update(curve_observation(curve_envelope, now_ns) if curve_envelope is not None else None, now_ns)
    conditional_envelope = (display_message(sm, 'starpilotSelfdriveState', now_ns, after_frame=after)
                            if started and replay is not None else None)

    from openpilot.starpilot.navigation.wire import is_phone_navigation, navigation_state
    navigation = navigation_state(_message_at_age(sm, "starpilotNavigation", now_ns, after, 3_000_000_000)) if started else None
    displayed_navigation = navigation_display(navigation, now_ns=now_ns, drive_id=drive_id,
                                              v_ego=display_car.vEgo if display_car is not None else None)
    shown = displayed_navigation
    if shown is not None and is_phone_navigation(navigation) and shown.distance_known and not shown.arrived and not shown.waiting:
      steady = self._steady_distance.update((shown.key, shown.text, shown.maneuver_type, shown.modifier), shown.distance_m,
                                            display_car.vEgo if display_car is not None else 0., now_ns)
      displayed_navigation = replace(shown, distance_m=steady)
    if (displayed_navigation is None or is_phone_navigation(navigation)) and started and self._navigation_enabled and drive_id > 0:
      instruction = _message_at_age(sm, "navInstruction", now_ns, after, 3_000_000_000)
      route = _message_at_age(sm, "navRoute", now_ns, after, 30_000_000_000) if instruction is not None else None
      # A destination set on the comma replaces phone guidance even before its route is ready.
      if route is not None or displayed_navigation is not None:
        destination = params.get("NavDestination")
        if destination:
          displayed_navigation = official_navigation_display(instruction, route, destination=destination, drive_id=drive_id)
    if displayed_navigation is not None and not displayed_navigation.key[0].startswith('comma:'):
      from openpilot.starpilot.navigation.intent import instruction_distance, maneuver_key, turn_cue
      try:
        auto_drive = bool(params.get_bool('NavAutoDrive'))
      except Exception:
        auto_drive = False
      cue = (turn_cue(sm, ui.CP, now_ns, turn_initiation=self._turn_initiation, auto_drive=auto_drive, model=display_model)
             if ui.CP is not None else '')
      displayed_navigation = replace(displayed_navigation, cue=cue) if cue else displayed_navigation
      if cue in LANE_CUES:
        from openpilot.starpilot.navigation.blind_spot import blind_spot_sensors
        displayed_navigation = replace(displayed_navigation, check_blind_spot=not blind_spot_sensors(ui.CP))
      if displayed_navigation.signal_side:
        # Use the same fix and speed as turn_cue, including between route updates.
        speed = sm['carState'].vEgo
        distance = instruction_distance(navigation, navigation.instruction, speed, now_ns, advance=True)
        displayed_navigation = replace(displayed_navigation, distance_m=displayed_navigation.distance_m if is_phone_navigation(navigation) else distance,
                                       maneuver_key=maneuver_key(navigation),
                                       turn_imminent=cue in AUTO_TURNS and 0 < distance <= 2 * speed)

    long_active = bool(control.longActive) if control is not None else False
    system_long = bool(long_active and controls is not None and str(controls.longControlState) != "off" and
                       selfdrive is not None and selfdrive.enabled and car is not None and
                       bool(getattr(car, "canValid", False)) and not getattr(car, "canTimeout", True) and ui.CP is not None and
                       ui.CP.openpilotLongitudinalControl)
    raw_speed = None if display_car is None else _display_speed(display_car.vEgoCluster)
    if raw_speed is None or raw_speed == 0:
      raw_speed = None if display_car is None else _display_speed(display_car.vEgo)
    display_car_valid = bool(display_car is not None and getattr(display_car, "canValid", False) and
                             not getattr(display_car, "canTimeout", True))
    timer_car_fresh = False
    timer_standstill = False
    timer_reverse = False
    reverse_source_fresh = False
    if display_car_valid:
      try:
        gear = display_car.gearShifter
        timer_reverse = gear == car_schema.CarState.GearShifter.reverse or str(gear).split(".")[-1].lower() == "reverse"
        reverse_source_fresh = True
      except (AttributeError, TypeError, ValueError):
        pass
      try:
        timer_standstill = display_car.standstill
        timer_car_fresh = type(timer_standstill) is bool and reverse_source_fresh
      except (AttributeError, TypeError, ValueError):
        pass
    drive_key = (int(after), drive_id) if started else None
    reverse_driver_camera = self._reverse_driver_camera.step(
      now_ns=now_ns, drive_key=drive_key,
      enabled=self._appearance_value.driver_camera_on_reverse and self._appearance_value.camera_view != CameraViewChoice.NONE,
      car_fresh=reverse_source_fresh, reverse=timer_reverse,
    )
    if getattr(ui, "replay_clock", None) is not None:
      if not timer_car_fresh:
        self._replay_stopped_history = False
      elif not timer_standstill or timer_reverse:
        self._replay_stopped_history = True
    timer_enabled = (placement(self._customization_value, stopped_timer_profile, STOPPED_TIMER_WIDGET)["enabled"]
                     if stopped_timer_enabled is None else stopped_timer_enabled)
    stopped_duration = self._stopped_timer.step(
      now_ns=now_ns,
      drive_key=drive_key,
      car_fresh=timer_car_fresh, standstill=timer_standstill, reverse=timer_reverse,
      enabled=timer_enabled and (getattr(ui, "replay_clock", None) is None or self._replay_stopped_history),
    )
    border_signals = (BorderSignals(bool(getattr(display_car, 'leftBlinker', False)),
                                    bool(getattr(display_car, 'rightBlinker', False)),
                                    bool(getattr(display_car, 'leftBlindspot', False)),
                                    bool(getattr(display_car, 'rightBlindspot', False))) if display_car_valid else None)
    cp = ui.CP
    traffic = None
    traffic_envelope = curve_envelope
    # The live UI replaces its read-only CarParams when configuration changes.
    cache_cp = type(cp) is _DynamicStructReader and getattr(ui, "replay_clock", None) is None
    if cache_cp and cp is not self._display_cp:
      self._lateral_display_supported = lateral_supported(cp)
      try:
        self._longitudinal_display_supported = longitudinal_supported(cp)
      except (AttributeError, TypeError, ValueError):
        self._longitudinal_display_supported = False
      self._display_cp = cp
    traffic_wire = getattr(traffic_envelope, 'trafficMode', None)
    traffic_eligible = False
    if getattr(traffic_wire, 'version', 0) == 1 and cp is not None:
      try:
        traffic_eligible = self._longitudinal_display_supported if cache_cp else longitudinal_supported(cp)
      except (AttributeError, TypeError, ValueError):
        pass  # A partial or unreadable CP never qualifies a display receipt.
    if traffic_eligible:
      if (self._traffic_context_ns is None or now_ns < self._traffic_context_ns or
          now_ns - self._traffic_context_ns >= 1_000_000_000):
        buttons = read_button_map(params, include_ioniq_media=True, cp=cp)
        self._traffic_map_fingerprint = buttons.fingerprint() if buttons is not None else None
        self._traffic_map_assigned = bool(buttons is not None and TRAFFIC_MODE_ACTION in
                                          (buttons.lkas, buttons.distance, buttons.distance_long, buttons.distance_very_long,
                                           buttons.mode, buttons.mode_long, buttons.mode_very_long,
                                           buttons.custom, buttons.custom_long, buttons.custom_very_long))
        try:
          self._traffic_profile_valid = read_traffic_settings(params).valid
        except (AttributeError, OSError, TypeError, ValueError):
          self._traffic_profile_valid = False
        self._traffic_context_ns = now_ns
      if traffic_clock is not None and abs(traffic_clock[0] - now_ns) <= 10_000_000:
        fingerprint = settings_fingerprint(self._traffic_settings.refresh(now_ns))
        traffic = self._traffic.project(
          traffic_envelope, now_mono_ns=now_ns, now_boot_ns=traffic_clock[1],
          drive_id=drive_id,
          settings_fingerprint=fingerprint, map_fingerprint=self._traffic_map_fingerprint,
          map_assigned=self._traffic_map_assigned,
          profile_valid=self._traffic_profile_valid, long_active=bool(display_control is not None and display_control.longActive),
          selfdrive_enabled=bool(display_selfdrive is not None and getattr(display_selfdrive, 'enabled', False)),
          car_valid=display_car_valid, system_long=bool(cp.openpilotLongitudinalControl and not cp.passive),
        )
    elif not started or traffic_wire is not None and getattr(traffic_wire, 'version', 0) == 1:
      self._traffic.reset()
    conditional = self._conditional.project(
      conditional_envelope, now_ns=now_ns,
      event_ns=int(sm.logMonoTime['starpilotSelfdriveState']) if conditional_envelope is not None else 0,
      selfdrive_ns=int(sm.logMonoTime['selfdriveState']) if display_selfdrive is not None else 0,
      drive_id=drive_id,
      selfdrive_experimental=bool(display_selfdrive.experimentalMode) if display_selfdrive is not None else False,
      selfdrive_enabled=bool(getattr(display_selfdrive, 'enabled', False)) if display_selfdrive is not None else False,
      long_active=bool(display_control is not None and display_control.longActive), car_valid=display_car_valid,
      system_long=bool(cp is not None and getattr(cp, 'openpilotLongitudinalControl', False) and
                       not getattr(cp, 'passive', False)),
    )
    if not display_car_valid:
      curve = None
    cluster_cruise = _finite(display_car.vCruiseCluster) if display_car_valid else None
    cruise = cluster_cruise if cluster_cruise is not None and cluster_cruise > 0 else None
    if cluster_cruise == 0 and display_controls is not None:
      cruise = _finite(getattr(display_controls, "vCruiseDEPRECATED", None), positive=True)
    if cruise is not None and cruise >= 255:
      cruise = None
    display_cruise = getattr(display_car, 'cruiseState', None)
    stock_cruise = bool(display_car_valid and getattr(display_cruise, 'enabled', False) and
                        cp is not None and not cp.openpilotLongitudinalControl)
    # Some factory cruise systems publish 255 on CANCEL, then restore the same SET on RES.
    factory_ready = (display_car_valid and cp is not None and cp.pcmCruise and not cp.openpilotLongitudinalControl
                     and getattr(display_cruise, 'available', False)
                     and str(getattr(display_car, 'gearShifter', '')) not in ('park', 'reverse'))
    if drive_key != self._stock_resume_drive or not factory_ready:
      self._stock_resume_kph = None
    self._stock_resume_drive = drive_key
    if factory_ready and stock_cruise and cruise is not None:
      self._stock_resume_kph = cruise
    resume_kph = self._stock_resume_kph if factory_ready and not stock_cruise and cluster_cruise == 255 else None
    show_slc = slc is not None and (slc.enabled or slc.displayOnly)
    observation = speed_limit_from_message(slc) if show_slc else SpeedLimitObservation()
    if slc is None and started:
      observation = SpeedLimitObservation(kind=ObservationKind.STALE)
    # A source gap during the same pending decision keeps its live reading, so the prompt does not flash.
    pending_key = ((drive_key, str(slc.sessionId), int(slc.decisionId))
                   if show_slc and drive_key is not None and slc.hasPending and getattr(slc, 'decisionId', 0) > 0 else None)
    if pending_key is None:
      self._slc_pending_live = None
    elif observation.kind == ObservationKind.VALID:
      self._slc_pending_live = (int(sm.logMonoTime['slcState']), pending_key, observation)
    elif self._slc_pending_live is not None:
      stamp, key, live = self._slc_pending_live
      if key == pending_key and 0 <= now_ns - stamp <= SLC_PENDING_HOLD_NS:
        observation = replace(observation, kind=ObservationKind.VALID, source=live.source,
                              speed_limit_mps=live.speed_limit_mps, status=live.status)
      else:
        self._slc_pending_live = None
    if mode != ShellMode.ONROAD or drive_key is None or not show_slc:
      self._slc_sign_cache = None
    elif retaining_limit(observation):
      self._slc_sign_cache = None
    elif observation.kind == ObservationKind.VALID:
      shown_mps = displayed_limit_mps(observation)
      if positive(shown_mps):
        # Keep only what the sign shows: a proposal or action identity is never retained.
        sign = replace(observation, speed_limit_mps=shown_mps, pending_speed_limit_mps=None, pending_source='none',
                       decision_id=None, pending_adjusted_limit_mps=None, action_enabled=False,
                       automatic_adoption_pending=False, pending_since_ns=0)
        self._slc_sign_cache = (int(sm.logMonoTime['slcState']), drive_key, observation.session_id or '', sign)
      else:
        self._slc_sign_cache = None
    elif self._slc_sign_cache is not None:
      stamp, previous_drive, session, previous = self._slc_sign_cache
      if (previous_drive == drive_key and session and session == str(getattr(slc, 'sessionId', '')) and
          0 <= now_ns - stamp <= SLC_SIGN_HOLD_NS and not bool(getattr(slc, 'hasPending', False)) and
          not getattr(slc, 'decisionId', 0)):
        # Bridge a brief source gap without retaining a control target, acceptance,
        # action identity, or an obsolete limit for the rest of the drive.
        source = previous.source
        observation = SpeedLimitObservation(kind=ObservationKind.VALID, source=source,
                                            speed_limit_mps=displayed_limit_mps(previous),
                                            offset_mps=previous.offset_mps, status='display_hold',
                                            presentation_adjusted_limit_mps=displayed_adjusted_limit_mps(previous),
                                            source_readings=observation.source_readings)
      else:
        self._slc_sign_cache = None
    else:
      self._slc_sign_cache = None
    if show_slc and observation.kind != ObservationKind.VALID and not retaining_limit(observation):
      # SLC is on but has no limit right now: keep the limit half of the card (as "–")
      # instead of letting it come and go with the source.
      observation = SpeedLimitObservation(kind=ObservationKind.STALE, source=observation.source, status=observation.status,
                                          source_readings=observation.source_readings)
    # Temporary old StarPilot route replay shim. Retire by deleting this call
    # and its import; remaining cleanup is documented in
    # openpilot/starpilot/ui/old_starpilot_route_shim.py.
    observation = speed_limit_fallback(ui, observation, now_ns, cruise_kph=cruise,
                                      car=display_car if display_car_valid else None, read_message=display_message)
    experimental = bool(display_selfdrive.experimentalMode) if display_selfdrive is not None else bool(self._saved_e2e)
    observed_experimental = bool(display_selfdrive.experimentalMode) if display_selfdrive is not None else False
    try:
      persona = _personality(log.LongitudinalPersonality.schema.enumerants[str(getattr(display_selfdrive, "personality", None))])
    except (AttributeError, KeyError, TypeError, ValueError):
      persona = _personality(_text(params, "LongitudinalPersonality", "1"))
    torque = observe_torque_feedback(
      display_car, display_control, display_controls,
      display_message(sm, "carOutput", now_ns, after_frame=after) if started else None,
      display_message(sm, "vehicleParameters", now_ns, after_frame=after) if started else None, cp,
    )
    legacy_2025_lateral_off = bool(
      cp is not None and getattr(cp, 'carFingerprint', '') in FROGGER_ANGLE_SIBLINGS | {SUBARU_CAR.SUBARU_LEGACY_2025} and
      display_control is not None and not getattr(getattr(display_control, 'hudControl', None), 'lanesVisible', True)
    )
    display_lat_active = bool(display_control.latActive) if (display_control is not None and not legacy_2025_lateral_off) else False
    bolt_needs_low = display_car_valid and bolt_pedal_in_drive_requires_low(cp, getattr(display_car, 'gearShifter', None))
    display_long_active = bool(display_control is not None and display_control.longActive and not bolt_needs_low)
    long_engaged = bool(display_selfdrive is not None and getattr(display_selfdrive, 'enabled', False) and not bolt_needs_low)
    if getattr(ui, 'aol_runtime', False):
      # Display only: the control-side 30 ms proof window would blink the override edge whenever a frame runs late.
      axis = display_message(sm, 'aolAxisState', now_ns, after_frame=after) if started else None
      long_engaged = long_engaged and bool(axis is not None and axis.qualified and axis.sessionId and
                                           axis.nativeAcknowledged and axis.desiredLongitudinal)
    longitudinal_overridden = bool(
      display_car_valid and getattr(display_car, 'gasPressed', False) and long_engaged and
      str(getattr(display_selfdrive, 'state', '')) == 'overriding' and
      cp is not None and cp.openpilotLongitudinalControl)
    rivian_factory_cruise = cp is not None and getattr(cp, 'brand', '') == 'rivian' and not cp.openpilotLongitudinalControl
    cruise_active = display_long_active or longitudinal_overridden or stock_cruise
    gas_down = display_car_valid and getattr(display_car, 'gasPressed', False)
    if not cruise_active or not gas_down or self._last_cruise is None or self._last_cruise[0] != drive_id:
      self._initial_gas = False
    elif not self._last_cruise[1]:
      self._initial_gas = True
    self._last_cruise = drive_id, cruise_active
    # Display hint only: 100 Hz messages miss the 20 ms action gate on ~10% of frames, which blinked the cue.
    display_system_long = bool(display_long_active and display_controls is not None and
                               str(display_controls.longControlState) != "off" and
                               display_selfdrive is not None and display_selfdrive.enabled and display_car_valid and
                               ui.CP is not None and ui.CP.openpilotLongitudinalControl)
    cruise_state = getattr(display_car, 'cruiseState', None)
    wheel_confirmation = bool(
      display_system_long and display_control is not None and getattr(display_control, 'enabled', False) and
      cruise_state is not None and getattr(cruise_state, 'available', False) and
      not (cp is not None and getattr(cp, 'brand', '') == 'toyota' and
           (getattr(display_car, "standstill", False) or cruise_state.standstill or not cruise_state.enabled)))
    developer_metrics = ()
    if not (onroad_view_only and stopped_timer_profile == "compact"):
      delay_key = ((after, str(cp.carFingerprint), str(cp.steerControlType), str(cp.lateralTuning.which()), float(cp.steerActuatorDelay))
                   if cp is not None else None)
      if (delay_key != self._developer_delay_key or self._developer_delay_read_ns is None or
          not 0 <= now_ns - self._developer_delay_read_ns < 1_000_000_000):
        from openpilot.starpilot.lateral.delay_preferences import read_delay
        self._developer_delay = read_delay(params, cp) if cp is not None else None
        self._developer_delay_key, self._developer_delay_read_ns = delay_key, now_ns
      lateral = current_message(sm, 'starpilotLateralState', now_ns, after_frame=after) if started else None
      developer_metrics = self._developer_metrics.observe(
        drive=after if started else None, car=display_car if display_car_valid else None,
        delay=current_message(sm, 'lateralDelay', now_ns, after_frame=after) if started else None,
        torque=current_message(sm, 'lateralTorqueParameters', now_ns, after_frame=after) if started else None,
        parameters=display_message(sm, 'vehicleParameters', now_ns, after_frame=after) if started else None,
        metric=bool(ui.is_metric), cp=cp, applied=getattr(lateral, 'torqueTuning', None), delay_selection=self._developer_delay)
    stop_observed_ns = (self._vision_stop.observe_message(
      sm, now_ns=now_ns, now_boot_ns=now_ns + pair[2], drive_id=drive_id, after_frame=after)
      if started and pair is not None else self._vision_stop.observe(None, now_ns=now_ns))
    weather_location = None
    if weather_enabled is None:
      weather_enabled = any(layout.get('weather', {}).get('enabled', False) for layout in self._customization_value['layouts'].values())
    if started and weather_enabled and getattr(ui, 'replay_clock', None) is None:
      from openpilot.starpilot.gps.source import GPS_SOURCES, SOURCE_SERVICES, observation as gps_observation
      # Weather needs a recent location, not the high-frequency driving-message age gate.
      # Include car/phone fixes when this device has no native GNSS receiver.
      for service in GPS_SOURCES:
        carrier = SOURCE_SERVICES.get(service, service)
        fix = gps_observation(sm, service, now_ns)
        if fix is not None and int(sm.recv_frame.get(carrier, 0)) > after:
          weather_location = (fix[1].latitude, fix[1].longitude)
          break
    aol_latched = (display_aol_latch(sm, now_ns, after_frame=after)
                   if started and getattr(ui, "aol_runtime", False) and not legacy_2025_lateral_off else None)
    # Keep the AOL entry sweep visible while the driver finishes handing over steering.
    aol_active = display_lat_active and aol_latched is not False and not cruise_active
    known_axes = started and display_car_valid and display_control is not None and display_selfdrive is not None
    if not known_axes or not aol_active or not getattr(display_car, 'steeringPressed', False):
      self._initial_steering = False
    elif self._last_aol != (drive_id, True):
      self._initial_steering = self._last_aol == (drive_id, False)
    self._last_aol = (drive_id, aol_active) if known_axes else None
    perception = self._conditional_perception.project(
      curve_envelope, now_ns=now_ns, event_ns=int(sm.logMonoTime['slcState']) if curve_envelope is not None else 0,
      drive_id=drive_id, choice=self._conditional_choice,
      lateral_active=bool(display_control is not None and display_control.latActive),
      aol_armed_at_standstill=bool(aol_latched and display_car_valid and display_car.standstill and
        str(display_car.gearShifter) in ('drive', 'sport', 'low', 'brake', 'eco', 'manumatic') and
        not display_car.steerFaultTemporary and not display_car.steerFaultPermanent),
      selfdrive_enabled=bool(display_selfdrive is not None and getattr(display_selfdrive, 'enabled', False)),
      car_valid=display_car_valid,
      system_long=bool(cp is not None and getattr(cp, "openpilotLongitudinalControl", False) and not getattr(cp, "passive", False)),
    )
    if cp is not None and getattr(cp, 'carFingerprint', '') in FROGGER_ANGLE_SIBLINGS | {SUBARU_CAR.SUBARU_LEGACY_2025}:
      armed_at_stop = False
      if (aol_latched and display_car_valid and
          str(getattr(display_car, 'gearShifter', '')) in ('drive', 'manumatic') and
          not getattr(display_car, 'steerFaultTemporary', False) and
          not getattr(display_car, 'steerFaultPermanent', False) and
          not getattr(display_car, 'accFaulted', False)):
        min_steer_speed = max(float(getattr(cp, 'minSteerSpeed', 0.0) or 0.0), 0.3)
        raw_v = getattr(display_car, 'vEgo', None)
        car_speed = _finite(abs(float(raw_v))) if raw_v is not None else None
        armed_at_stop = bool(
          getattr(display_car, 'standstill', False) or
          (car_speed is not None and car_speed <= min_steer_speed)
        )
    else:
      armed_at_stop = bool(aol_latched and cp is not None and getattr(cp, 'brand', '') == 'subaru' and display_car_valid and
                           display_car.standstill and str(display_car.gearShifter) == 'drive' and
                           not display_car.steerFaultTemporary and not display_car.steerFaultPermanent and not display_car.accFaulted)
    drive_mode_source = display_message(sm, 'starpilotCarState', now_ns, after_frame=after) if started else None
    alert = self._drive_mode_notice.update(
      drive_mode_source, display_car, cp=cp, drive_frame=after,
      event_ns=int(sm.logMonoTime['starpilotCarState']) if drive_mode_source is not None else 0, now_ns=now_ns,
      native_alert=alert, traffic_active=bool(traffic is not None and traffic.state == 'active'))
    previous_turn, self._turn_notice = self._turn_notice, None
    if (stopped_timer_profile == "compact" and known_axes and aol_active and not display_long_active
        and not getattr(display_selfdrive, 'enabled', True) and alert.size == AlertSize.NONE
        and (getattr(display_car, 'leftBlinker', False) or getattr(display_car, 'rightBlinker', False))):
      previous = previous_turn[1] if previous_turn and previous_turn[0] == drive_key else ''
      alert = turn_notice(display_car, display_model, previous)
      if alert.size != AlertSize.NONE:
        self._turn_notice = drive_key, alert.alert_type
    display_choice = conditional.choice if replay is not None and self._conditional_choice is None and conditional else self._conditional_choice
    e2e_mode = observed_experimental and display_choice in (None, ModeChoice.STOCK)
    e2e_preview_slowdown = None
    candidate, self._lead_candidate = self._lead_candidate, None
    waiting_for_plan = False
    if e2e_mode and not display_long_active and ui.has_longitudinal_control and display_car_valid:
      model_action = getattr(display_model, 'action', None)
      if getattr(model_action, 'shouldStop', False):
        e2e_preview_slowdown = "Stopping"
      else:
        paired_plan = (display_plan is not None and display_model is not None and
                       getattr(display_plan, 'modelMonoTime', None) == sm.logMonoTime['modelV2'])
        plan_target = getattr(display_plan, 'aTarget', 0.0) if paired_plan else 0.0
        source = getattr(display_plan, 'longitudinalPlanSource', None) if paired_plan else None
        model_target = getattr(model_action, 'desiredAcceleration', 0.0)
        lead_target = getattr(display_plan, 'aTarget', 0.0)
        braking_for_lead = (display_lead and math.isfinite(lead_target) and lead_target < -0.15 and
                            getattr(display_plan, 'longitudinalPlanSource', None) in ('lead0', 'lead1'))
        # A new model sample can arrive one frame ahead of the matching plan.
        waiting_for_plan = (braking_for_lead and display_model is not None and
                            0 < sm.logMonoTime['modelV2'] - getattr(display_plan, 'modelMonoTime', 0) <= 100_000_000)
        # While fully disengaged, reject isolated one-plan lead spikes. Rendering
        # the same plan twice is not confirmation. AOL and override stay immediate.
        confirmed = True
        if (braking_for_lead and known_axes and not display_lat_active and not getattr(display_selfdrive, 'enabled', True)
            and (paired_plan or waiting_for_plan) and alert.size != AlertSize.FULL):
          stamp = sm.logMonoTime['longitudinalPlan']
          confirmed = (candidate is not None and candidate[0] == drive_key and 0 < stamp - candidate[1] <= 100_000_000
                       or self._preview_lead is not None and self._preview_lead[0] == drive_key
                       and 0 <= now_ns - self._preview_lead[1] < 100_000_000)
          if current_message(sm, 'longitudinalPlan', now_ns, after_frame=after) is not None:
            self._lead_candidate = drive_key, stamp
          else:
            confirmed = False
        override_plan = (longitudinal_overridden and display_model is not None and display_lead
                         and current_message(sm, 'longitudinalPlan', now_ns, after_frame=after) is not None)
        if braking_for_lead and confirmed and (paired_plan or override_plan):
          e2e_preview_slowdown = "Lead vehicle"
        elif curve is not None and (
            (math.isfinite(plan_target) and plan_target < -0.15 and source == 'cruise' and curve.applied and curve.controlling)
            or (curve.configured and curve.candidate_mps is not None and raw_speed is not None
                and curve.candidate_mps + 0.5 < min(raw_speed, cruise / 3.6 if cruise is not None else math.inf))
        ):
          e2e_preview_slowdown = "Curve"
        elif math.isfinite(model_target) and model_target < -0.15:
          e2e_preview_slowdown = "Slowing"
    # SET speed and controller selection can both be absent before first engagement.
    if (known_axes and not display_lat_active and not display_long_active and not display_selfdrive.enabled
        and not timer_reverse and display_model is not None and raw_speed is not None and raw_speed > CRUISING_SPEED_MPS
        and not getattr(display_car, 'leftBlinker', False) and not getattr(display_car, 'rightBlinker', False)
        and not getattr(getattr(display_model, 'action', None), 'shouldStop', False)
        and e2e_preview_slowdown in (None, 'Slowing')):
      stamp = (after, int(sm.logMonoTime['modelV2']))
      if stamp != self._manual_curve_stamp:
        geometry = road_curvature(display_model, raw_speed)
        self._manual_curve_ahead = geometry is not None and abs(geometry[0]) * raw_speed**2 > 1.0
        self._manual_curve_stamp = stamp
      if self._manual_curve_ahead:
        e2e_preview_slowdown = 'Curve'
    # Only confirmed preview leads start or renew the hold. A fresh, still-braking
    # plan can bridge the gap to the next model/plan pair even with cruise and AOL off.
    previous_lead, self._preview_lead = self._preview_lead, None
    if (known_axes and not getattr(display_selfdrive, 'enabled', True) and alert.size != AlertSize.FULL
        and (e2e_preview_slowdown in ("Lead vehicle", "Slowing") or (waiting_for_plan and e2e_preview_slowdown is None))
        and current_message(sm, 'longitudinalPlan', now_ns, after_frame=after) is not None):
      if e2e_preview_slowdown == "Lead vehicle":
        self._preview_lead = drive_key, now_ns
      elif (previous_lead is not None and previous_lead[0] == drive_key
            and 0 <= now_ns - previous_lead[1] < 250_000_000
            and (e2e_preview_slowdown == "Slowing" or now_ns > previous_lead[1])):
        e2e_preview_slowdown = "Lead vehicle"
        self._preview_lead = previous_lead
    e2e_slowdown = None
    if (e2e_mode and
        display_long_active and not longitudinal_overridden and display_plan is not None):
      target = getattr(display_plan, 'aTarget', None)
      if bool(getattr(display_plan, 'shouldStop', False)):
        e2e_slowdown = "Stopping"
      elif target is not None and math.isfinite(target) and target < -0.15:
        source = getattr(display_plan, 'longitudinalPlanSource', None)
        if source in ('lead0', 'lead1'):
          e2e_slowdown = "Lead vehicle"
        elif (display_force_stop is not None and display_force_stop.version == 1 and
              0 < drive_id == display_force_stop.driveStartMonoTime < display_force_stop.forceStopEpisodeMonoTime <=
              display_force_stop.modelMonoTime == display_plan.modelMonoTime <= display_force_stop.sourcePlanMonoTime ==
              sm.logMonoTime['longitudinalPlan'] == sm.logMonoTime['starpilotLongitudinalPlan']):
          e2e_slowdown = "Stopping"
        elif source == 'cruise' and curve is not None and curve.applied and curve.controlling:
          e2e_slowdown = "Curve"
        else:
          set_kph = _finite(getattr(display_car, 'vCruise', None), positive=True) if display_car_valid else None
          road_speed = _finite(display_car.vEgo) if display_car_valid else None
          speed_limit_braking = (slc is not None and slc.hasCeiling and set_kph is not None and
                                 slc.effectiveCap < set_kph / 3.6)
          if (source != 'cruise' or set_kph is None or road_speed is None or
              road_speed <= set_kph / 3.6 or speed_limit_braking):
            e2e_slowdown = "Slowing"
    generic_target = target if e2e_slowdown == "Slowing" and not speed_limit_braking else None
    if not self._show_generic_slowdown(generic_target, now_ns) and generic_target is not None:
      e2e_slowdown = None
    extra_boost = getattr(display_force_stop, 'extraBoostMps2', 0.)
    extra_boost_valid = bool(
      observed_experimental and display_long_active and not longitudinal_overridden and e2e_slowdown is None and
      math.isfinite(extra_boost) and extra_boost > 0. and
      display_plan is not None and not getattr(display_plan, 'shouldStop', False) and getattr(display_plan, 'aTarget', 0.) > 0. and
      display_force_stop is not None and display_force_stop.version == 1 and
      0 < drive_id == display_force_stop.driveStartMonoTime < display_force_stop.modelMonoTime ==
      getattr(display_plan, 'modelMonoTime', None) <= display_force_stop.sourcePlanMonoTime ==
      sm.logMonoTime['longitudinalPlan'] == sm.logMonoTime['starpilotLongitudinalPlan'])
    onroad = OnroadState(weather_location=weather_location, developer_metrics=developer_metrics, stop_sign_observed_ns=stop_observed_ns,
                         engaged=display_lat_active or display_long_active or longitudinal_overridden, camera_available=started,
                         speed_mps=raw_speed, cruise_kph=cruise, resume_kph=resume_kph, speed_limit=observation,
                         speed_display_offset_percent=self._customization_value.get("speedDisplayOffset", 0.),
                         appearance=self._appearance_value, customization=self._customization_value,
                         alert=alert, metric=bool(ui.is_metric), slc_offset_schedule=self._slc_offset_schedule,
                         experimental_available=False,
                         experimental_enabled=observed_experimental, e2e_selected=self._saved_e2e,
                         e2e_slowdown=e2e_slowdown, e2e_preview_slowdown=e2e_preview_slowdown,
                         extra_boost_active=extra_boost_valid and extra_boost >= .08,
                         extra_boost_mps2=extra_boost if (extra_boost_valid and display_car_valid and
                                                             not display_car.brakePressed) else 0.,
                         personality=list(Personality).index(persona),
                         lead_detected=display_lead,
                         gas_pressed_override=bool(display_events is not None and any(
                           e.name == log.OnroadEvent.EventName.gasPressedOverride for e in display_events)),
                         right_hand_drive=getattr(self, '_display_rhd', False),
                         switchback_mode=bool(display_control is not None and display_control.latActive and
                           (self._lateral_display_supported if cache_cp else lateral_supported(cp)) and
                           self._switchback.sample_state(slc, drive_id=drive_id, now_ns=now_ns,
                             event_ns=int(sm.logMonoTime['slcState']))),
                         traffic_mode=bool(traffic is not None and traffic.state == 'active'),
                         traffic_selected=bool(started and self._traffic.drive_id == drive_id and self._traffic.requested),
                         traffic_display=traffic,
                         torque_utilization=torque.utilization if torque.utilization is not None else 0.0,
                         torque_source_available=torque.utilization is not None,
                         torque_is_demand=torque.source == "lateral_acceleration_demand",
                         torque_drive_frame=after if started else None, drive_frame=after if started else None, observed_ns=now_ns,
                         wheel_acceleration=observe_wheel_acceleration(display_car),
                         brake_lights=display_car_valid and getattr(drive_mode_source, 'brakeLights', False) is True,
                         wheel_rotation=observe_wheel_rotation(display_car),
                         aol_latched=aol_latched, aol_armed_at_stop=armed_at_stop,
                         lateral_active=display_lat_active, longitudinal_active=display_long_active,
                         longitudinal_overridden=longitudinal_overridden,
                         initial_aol_handoff=self._initial_steering,
                         initial_gas_handoff=self._initial_gas and not getattr(display_car, 'steeringPressed', False),
                         driver_override_active=bool(display_car_valid and (
                           display_lat_active and getattr(display_car, 'steeringPressed', False) or
                           (display_long_active or longitudinal_overridden or stock_cruise) and getattr(display_car, 'gasPressed', False))),
                         stock_cruise_active=stock_cruise,
                         stock_cruise_configured=bool(cp is not None and not cp.openpilotLongitudinalControl),
                         slc_system_long_available=system_long,
                         slc_wheel_confirmation_available=wheel_confirmation,
                         curve=curve, show_curve_status=self._show_curve_status,
                         conditional_configured=display_choice, conditional_effective=conditional,
                         conditional_perception=perception,
                         conditional_lead=conditional_lead_from_message(display_radar) if display_car_valid else None,
                         navigation=displayed_navigation,
                         border_signals=border_signals, stopped_duration_s=stopped_duration,
                         reverse_driver_camera=reverse_driver_camera,
                         reversing=bool(reverse_source_fresh and timer_reverse),
                         stock_confidence_source_fresh=display_model is not None,
                         stock_confidence_source_stamp_ns=int(sm.logMonoTime["modelV2"]) if display_model is not None else None,
                         stock_confidence_drive_frame=after if started else None,
                         model_confidence=_model_confidence(display_model),
                         model_confidence_engaged=(display_lat_active if rivian_factory_cruise else bool(getattr(display_selfdrive, 'enabled', False))),
                         model_confidence_overriding=(not rivian_factory_cruise or display_lat_active) and
                           str(getattr(display_selfdrive, 'state', '')) in ('preEnabled', 'overriding'),
                         lead_indicator_source_fresh=display_model is not None and display_radar is not None,
                         force_stop=bool(display_force_stop is not None and
                                         (display_force_stop.forceStopBraking or display_force_stop.forceStopHolding)))

    ancillary_key = (bool(ui.started), int(ui.started_frame), confirmed_offroad)
    ancillary = self._onroad_view_ancillary if onroad_view_only else self._onroad_ancillary
    if mode == ShellMode.ONROAD and ancillary is not None:
      stamp, key, previous = ancillary
      if key == ancillary_key and 0 <= now_ns - stamp < 1_000_000_000:
        return replace(previous, onroad=onroad)

    network = "none"
    strength = 0
    connection = "UNKNOWN"
    if device is not None:
      network = {1: "wifi", 2: "cell2G", 3: "cell3G", 4: "cell4G", 5: "cell5G", 6: "ethernet"}.get(
        int(device.networkType.raw), "none")
      raw_strength = int(device.networkStrength.raw)
      strength = max(0, min(5, raw_strength + 1)) if raw_strength > 0 else 0
      ping = int(device.lastAthenaPingTime)
      connection = "ONLINE" if 0 < ping <= now_ns and now_ns - ping < 80_000_000_000 else "OFFLINE"
    try:
      value = self.bluetooth_powered() if mode == ShellMode.HOME and self.bluetooth_powered is not None else ""
      bluetooth = value if value in ("off", "on", "connected") else "on" if value is True else "off" if value is False else ""
    except (OSError, RuntimeError, ValueError):
      bluetooth = ""
    feed = getattr(ui, "jetlink_status_feed", None)
    self._jetlink.set_enabled(feed is None and mode == ShellMode.HOME)
    jetlink_status = (feed if feed is not None else self._jetlink).snapshot()
    jetlink_port = jetlink_status.port
    jetlink = "connected" if jetlink_port == "connected" else "plugged" if jetlink_port == "device" else "off"
    gpu_present = bool((device is not None and getattr(device, "chestnutPresent", False) and
                        not getattr(ui, "usb_unknown", False)) or
                       (jetlink_status.state in ("connected", "connecting", "ready", "active")))
    gpu_active = bool(gpu_present and getattr(getattr(ui, "chestnut_state", None), "value", None) == "active")
    home = HomeState(version=DISPLAY_VERSION, commit=_text(params, "GitCommit"),
                     commit_date=_commit_date(_text(params, "GitCommitDate")),
                     model_label="Jetlink Model" if jetlink_status.state in ("ready", "active") else "",
                     description=home_description(_text(params, "UpdaterCurrentDescription")),
                     mode=(HomeMode.CONDITIONAL_EXPERIMENTAL if self._conditional_choice is ModeChoice.CEM else
                           HomeMode.CONDITIONAL_CHILL if self._conditional_choice is ModeChoice.CCM else
                           HomeMode.EXPERIMENTAL if experimental else HomeMode.CHILL if replay is not None else None),
                     experimental_enabled=experimental, experimental_available=False,
                     stats=self.home_stats(bool(ui.is_metric)) if mode == ShellMode.HOME and self.home_stats is not None else None,
                     paired=bool(ui.prime_state.is_paired()), network=network, network_strength=strength,
                     temperature_c=device.maxTempC if device is not None else None,
                     temperature_metric=bool(getattr(ui, "temperature_metric", ui.is_metric)),
                     temperature_high=device is not None and device.thermalStatus != log.DeviceState.ThermalStatus.ok,
                     vehicle_online=panda_connected, connection=connection,
                     recording_audio=bool(ui.recording_audio), bluetooth=bluetooth,
                     gpu_present=gpu_present, gpu_active=gpu_active, branch=_text(params, "GitBranch"),
                     gpu_state=getattr(getattr(ui, "chestnut_state", None), "value", "disconnected"),
                     jetlink=jetlink)

    settings_pages = (Destination.STAR, Destination.DEVICE, Destination.NETWORK, Destination.SOFTWARE, Destination.TOGGLES,
                      Destination.DRIVING_CONTROLS, Destination.SOUNDS, Destination.APPEARANCE,
                      Destination.SYSTEM, Destination.DRIVING_MODEL, Destination.BLUETOOTH, Destination.DEVELOPER, Destination.VEHICLE)
    availability = tuple(DestinationAvailability(item, item in settings_pages,
                          "Manage network connections" if item == Destination.NETWORK else
                          "Manage Bluetooth devices" if item == Destination.BLUETOOTH else
                          ("Available With the Vehicle Off" if confirmed_offroad else "Offroad state is unavailable")) for item in Destination)
    settings = SettingsState(sidebar_expanded=sidebar_expanded, compact_y=compact_y,
                             compact_scroll_x=compact_scroll_x, paired=bool(ui.prime_state.is_paired()),
                             availability=availability)
    if mode != ShellMode.SETTINGS:
      selected = Destination.STAR
    if selected not in settings_pages:
      selected = Destination.STAR
    # Home and the compact menu consume no leaf-panel state. Keep temporal,
    # pairing and parked evidence current without reading unused preferences.
    if mode == ShellMode.HOME or menu_only and mode == ShellMode.SETTINGS:
      return ShellSnapshot(mode, home, settings, onroad, DeviceState(offroad=confirmed_offroad), selected=selected)

    # The shell's onroad view/input consume onroad state, not settings leaf panels.
    # Keep current home/settings presentation and offroad evidence without querying
    # Galaxy credentials or constructing unconsumed device/software/toggle panels.
    if mode == ShellMode.ONROAD and onroad_view_only:
      snapshot = ShellSnapshot(mode, home, settings, onroad,
                               DeviceState(offroad=confirmed_offroad, available_actions=frozenset()), selected=selected)
      self._onroad_view_ancillary = (now_ns, ancillary_key, snapshot)
      return snapshot

    device_actions = {DeviceRequest.PREVIEW_DRIVER_CAMERA, DeviceRequest.RESET_CALIBRATION} if confirmed_offroad else set()
    galaxy_status = self.galaxy_access.status().status if self.galaxy_access is not None else AccessStatus.UNAVAILABLE
    if self.galaxy_access is not None:
      device_actions.add(DeviceRequest.OPEN_GALAXY)
    device_state = DeviceState(dongle_id=_text(params, "DongleId", "N/A"),
                               serial=_text(params, "HardwareSerial", "N/A"),
                               galaxy_paired=None,
                               galaxy_configured=(galaxy_status == AccessStatus.CONFIGURED_LOCAL if galaxy_status != AccessStatus.UNAVAILABLE else None),
                               galaxy_status=galaxy_status, galaxy_local_only=self.galaxy_access is not None,
                               offroad=confirmed_offroad,
                               available_actions=frozenset(device_actions))
    software = SoftwareState(current_version=home_description(_text(params, 'UpdaterCurrentDescription')),
                             automatic_updates=None, offroad=confirmed_offroad, download_status='Updater status unavailable',
                             available_actions=frozenset((SoftwareRequest.OPEN_UNINSTALL_CONFIRMATION, SoftwareRequest.OPEN_ERROR_LOG))
                             if confirmed_offroad else frozenset())
    if mode == ShellMode.SETTINGS and selected == Destination.SOFTWARE and self.software_update is not None:
      self.software_update.refresh()
      software = self.software_update.view_state(software.current_version, offroad=confirmed_offroad,
                                                 branch_locked=_flag(params, 'IsTestedBranch'))
    toggles = TogglesState(enabled=_flag(params, "OpenpilotEnabledToggle"),
                           experimental=experimental, disengage_accelerator=_flag(params, "DisengageOnAccelerator"),
                           lane_departure=_flag(params, "IsLdwEnabled"),
                           always_on_dm=_flag(params, "AlwaysOnDM"), right_hand_driving=_flag(params, "IsRhdDetected"),
                           record_front=_flag(params, "RecordFront"),
                           record_audio=_flag(params, "RecordAudio"), metric=bool(ui.is_metric), personality=persona,
                           unavailable=frozenset((ToggleKey.SAFE_MODE,)) | (
                             frozenset((ToggleKey.ALWAYS_ON_DM,)) if _flag(params, "AlwaysOnDMLock") else frozenset()) | (
                             frozenset() if confirmed_offroad and not _flag(params, "IsDriverViewEnabled") else
                             frozenset((ToggleKey.RIGHT_HAND_DRIVING,))))
    snapshot = ShellSnapshot(mode, home, settings, onroad, device_state, software, toggles, selected)
    if mode == ShellMode.ONROAD:
      self._onroad_ancillary = (now_ns, ancillary_key, snapshot)
    return snapshot
