"""Explicit, immutable observations for the offline onroad presentation.

The producer owns freshness and units. A missing observation is never inferred
from a zero-valued speed or a default-initialized message.
"""

from openpilot.starpilot.ui.onroad_customization import PROFILES, cluster_box, compact_cluster, default_document, offset, placement, widget_size

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
import math
from typing import Protocol

from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.weather import WeatherReading
from openpilot.starpilot.ui.large_speed_geometry import (GAP, HORIZON_ACTIVE_HEIGHT, HORIZON_CARD_HEIGHT, HORIZON_CARD_PAD_Y,
                                                         HORIZON_CARD_WIDTH, HORIZON_SIGN_SCALE, LIMIT_RECTS,
                                                         SOURCE_ROW_HEIGHT, confirmation_bounds, confirmation_buttons,
                                                         cruise_scale, horizon_confirmation_buttons)
from openpilot.starpilot.ui.appearance_preferences import CameraViewChoice, OnroadAppearance
from openpilot.starpilot.curve_speed.status import CurveObservation
from openpilot.starpilot.conditional_mode.policy import ModeChoice
from openpilot.starpilot.ui.conditional_status import ConditionalDisplay
from openpilot.starpilot.ui.traffic_status import TrafficDisplay
from openpilot.starpilot.ui.developer_preview import OnroadVisualPreview
from openpilot.starpilot.ui.navigation_state import NavigationDisplay
from openpilot.starpilot.ui.live_developer_sidebar import DeveloperMetric
from openpilot.starpilot.speed_limits.speed_domain import OffsetSchedule




class ObservationKind(StrEnum):
  VALID = "valid"
  ABSENT = "absent"
  UNKNOWN = "unknown"
  STALE = "stale"


class AlertSize(StrEnum):
  NONE = "none"
  SMALL = "small"
  MID = "mid"
  FULL = "full"


class SlcActionKind(StrEnum):
  ACCEPT = "accept"
  REJECT = "reject"
  ADOPT = "adopt"


@dataclass(frozen=True)
class SlcUiRequest:
  kind: SlcActionKind
  session_id: str
  decision_id: int
  presentation_id: int
  candidate_speed_mps: float


@dataclass(frozen=True)
class SlcControl:
  request: SlcUiRequest
  label: str
  bounds: tuple[float, float, float, float]
  enabled: bool = True


@dataclass(frozen=True)
class SourceReading:
  source: str
  enabled: bool
  kind: str
  speed_mps: float | None = None


@dataclass(frozen=True)
class SpeedLimitObservation:
  kind: ObservationKind = ObservationKind.UNKNOWN
  source: str = "none"
  speed_limit_mps: float | None = None
  offset_mps: float | None = None
  pending_speed_limit_mps: float | None = None
  effective_cap_mps: float | None = None
  accepted_speed_limit_mps: float | None = None
  accepted_source: str = "none"
  pending_source: str = "none"
  effective_cluster_target_mps: float | None = None
  limiting_max_set: bool = False
  driver_override_active: bool = False
  session_id: str | None = None
  decision_id: int | None = None
  presentation_id: int | None = None
  status: str = ""
  action_enabled: bool = False
  source_readings: tuple[SourceReading, ...] = ()
  accepted_adjusted_limit_mps: float | None = None
  pending_adjusted_limit_mps: float | None = None
  presentation_adjusted_limit_mps: float | None = None
  override_basis: str = 'none'
  retained_override: bool = False
  automatic_adoption_pending: bool = False
  pending_since_ns: int = 0
  last_received_speed_limit_mps: float | None = None
  last_received_source: str = 'none'
  last_received_adjusted_limit_mps: float | None = None

  def __post_init__(self) -> None:
    for value in (self.speed_limit_mps, self.offset_mps, self.pending_speed_limit_mps,
                  self.effective_cap_mps, self.accepted_speed_limit_mps, self.effective_cluster_target_mps,
                  self.accepted_adjusted_limit_mps, self.pending_adjusted_limit_mps, self.presentation_adjusted_limit_mps,
                  self.last_received_speed_limit_mps, self.last_received_adjusted_limit_mps):
      if value is not None and not math.isfinite(value):
        raise ValueError("Speed-limit values must be finite")
    for value in (self.accepted_adjusted_limit_mps, self.pending_adjusted_limit_mps, self.presentation_adjusted_limit_mps):
      if value is not None and value <= 0:
        raise ValueError('Adjusted limits must be positive')
    if self.kind != ObservationKind.VALID and self.speed_limit_mps is not None:
      raise ValueError("Only a valid observation can carry a speed limit")
    if self.kind == ObservationKind.VALID and (self.speed_limit_mps is None or self.speed_limit_mps <= 0):
      raise ValueError("A valid observation needs a positive speed limit")


@dataclass(frozen=True)
class OnroadAlert:
  size: AlertSize = AlertSize.NONE
  text1: str = ""
  text2: str = ""
  critical: bool = False
  alert_type: str = ""
  user_prompt: bool = False
  visual_alert: int = 0


def is_lane_change_notice(alert: OnroadAlert) -> bool:
  return (alert.alert_type in ("preLaneChangeLeft/warning", "preLaneChangeRight/warning", "laneChange/warning",
                               "turnLeft/info", "turnRight/info") and
          alert.size in (AlertSize.SMALL, AlertSize.MID) and not alert.critical and not alert.user_prompt and alert.visual_alert == 0)


def is_personality_notice(alert: OnroadAlert) -> bool:
  return (alert.alert_type == "personalityChanged/warning" and alert.size in (AlertSize.SMALL, AlertSize.MID) and
          not alert.critical and not alert.user_prompt and alert.visual_alert == 0)


@dataclass(frozen=True)
class BorderSignals:
  left_blinker: bool
  right_blinker: bool
  left_blindspot: bool
  right_blindspot: bool


@dataclass(frozen=True)
class ConditionalLead:
  distance_m: float
  speed_mps: float

  def __post_init__(self) -> None:
    if (not math.isfinite(self.distance_m) or not 0 < self.distance_m <= 500 or
        not math.isfinite(self.speed_mps) or not 0 <= self.speed_mps <= 100):
      raise ValueError('Conditional lead metrics must be finite and physically bounded')


def conditional_lead_from_message(radar) -> ConditionalLead | None:
  """The caller supplies only a current display radar observation."""
  try:
    lead = radar.leadOne
    present = getattr(lead, 'present', None)
    if (lead.status if present is None else present) is not True:
      return None
    return ConditionalLead(float(lead.dRel), float(lead.vLead))
  except (AttributeError, TypeError, ValueError, OverflowError):
    return None


@dataclass(frozen=True)
class OnroadState:
  engaged: bool
  camera_available: bool
  speed_mps: float | None
  cruise_kph: float | None
  speed_limit: SpeedLimitObservation
  appearance: OnroadAppearance = field(default_factory=OnroadAppearance)
  alert: OnroadAlert = OnroadAlert()
  metric: bool = False
  show_slc_offset: bool = True
  experimental_available: bool = False
  experimental_enabled: bool = False
  e2e_selected: bool | None = None
  e2e_slowdown: str | None = None
  extra_boost_active: bool = False
  extra_boost_mps2: float | None = None
  e2e_preview_slowdown: str | None = None
  torque_utilization: float = 0.0
  personality: int = 1
  follow_dial: int = 0  # Tesla pre-AP cruise-stalk distance dial 1..7, 0 = not reported
  lead_detected: bool = False
  gas_pressed_override: bool = False
  right_hand_drive: bool = False
  switchback_mode: bool = False
  traffic_mode: bool = False
  traffic_selected: bool = False
  traffic_display: TrafficDisplay | None = None
  aol_latched: bool | None = None
  aol_armed_at_stop: bool = False
  lateral_active: bool = False
  longitudinal_active: bool = False
  initial_gas_handoff: bool = False
  initial_aol_handoff: bool = False
  longitudinal_overridden: bool = False
  driver_override_active: bool = False
  stock_cruise_active: bool = False
  stock_cruise_configured: bool = False
  slc_system_long_available: bool = False
  curve: CurveObservation | None = None
  show_curve_status: bool = False
  conditional_configured: ModeChoice | None = None
  navigation: NavigationDisplay | None = None
  conditional_perception: ConditionalDisplay | None = None
  conditional_effective: ConditionalDisplay | None = None
  conditional_lead: ConditionalLead | None = None
  visual_preview: OnroadVisualPreview | None = None
  border_signals: BorderSignals | None = None
  stopped_duration_s: int | None = None
  reverse_driver_camera: bool = False
  reversing: bool = False
  stock_confidence_source_fresh: bool = False
  stock_confidence_source_stamp_ns: int | None = None
  stock_confidence_drive_frame: int | None = None
  model_confidence: float | None = None
  model_confidence_engaged: bool = False
  model_confidence_overriding: bool = False
  lead_indicator_source_fresh: bool = False
  force_stop: bool = False  # Enhanced Stop is braking for, or holding at, a stop
  customization: dict = field(default_factory=default_document)
  wheel_acceleration: float | None = None
  wheel_rotation: float = 0.0
  torque_source_available: bool = True
  torque_drive_frame: int | None = None
  experimental_action_token: str = ""
  drive_frame: int | None = None
  observed_ns: int = 0
  viewport_width: float = 2160.0
  developer_metrics: tuple[DeveloperMetric, ...] = ()
  slc_prompt_open: bool = False
  quick_select_open: bool = False
  slc_wheel_confirmation_available: bool = False

  torque_is_demand: bool = False

  @property
  def cruise_active(self) -> bool:
    return self.longitudinal_active or self.longitudinal_overridden or self.stock_cruise_active

  stop_sign_observed_ns: int = 0
  weather_location: tuple[float, float] | None = None
  weather: WeatherReading | None = None
  ford_rear_fog_on: bool = False
  ford_rear_fog_source_ns: int = 0
  slc_offset_schedule: OffsetSchedule | None = None
  speed_display_offset_percent: float = 0.0
  horizon_layout: bool = False
  resume_kph: float | None = None

  @property
  def signal_prompt(self) -> NavigationDisplay | None:
    nav = self.navigation
    if (nav is None or not nav.signal_side or nav.arrived or nav.distance_m <= 0 or self.reversing or self.reverse_driver_camera or
        self.alert.size != AlertSize.NONE or self.alert.critical or self.alert.user_prompt or self.alert.visual_alert):
      return None
    return nav

  @property
  def display_speed_mps(self) -> float | None:
    return None if self.speed_mps is None else self.speed_mps * (1 + self.speed_display_offset_percent / 100)

  def __post_init__(self) -> None:
    if (type(self.speed_display_offset_percent) not in (int, float) or
        not math.isfinite(self.speed_display_offset_percent) or not -5 <= self.speed_display_offset_percent <= 5):
      raise ValueError("Invalid speed display adjustment")
    if self.speed_mps is not None and (not math.isfinite(self.speed_mps) or self.speed_mps < 0):
      raise ValueError("Speed must be finite and nonnegative")
    if self.cruise_kph is not None and (not math.isfinite(self.cruise_kph) or self.cruise_kph < 0):
      raise ValueError("Cruise speed must be finite and nonnegative")
    if not math.isfinite(self.torque_utilization) or not -1.0 <= self.torque_utilization <= 1.0:
      raise ValueError("Torque utilization must be normalized")
    if type(self.torque_is_demand) is not bool:
      raise ValueError("Steering demand kind must be Boolean")
    if type(self.follow_dial) is not int or not 0 <= self.follow_dial <= 7:
      raise ValueError("Follow dial must be a position 1..7 or 0")
    if not 0 <= self.personality <= 2:
      raise ValueError("Personality must be aggressive, standard, or relaxed")
    if self.stopped_duration_s is not None and (type(self.stopped_duration_s) is not int or self.stopped_duration_s <= 0):
      raise ValueError("Stopped duration must be a positive whole second")
    if self.model_confidence is not None and (not math.isfinite(self.model_confidence) or
                                               not 0 <= self.model_confidence <= 1):
      raise ValueError("Model confidence must be normalized")



@dataclass(frozen=True)
class OnroadRequest:
  kind: str
  value: bool | None = None
  action_token: str = ""


def manual_slc_confirmation(profile: Profile, state: OnroadState) -> bool:
  obs = state.speed_limit
  widget = 'speed_limit' if profile == Profile.COMPACT else 'cruise_limits'
  return bool((state.longitudinal_active or state.longitudinal_overridden) and
              state.alert.size == AlertSize.NONE and
              (profile != Profile.COMPACT or not state.reverse_driver_camera and state.appearance.camera_view != CameraViewChoice.DRIVER) and
              obs.action_enabled and not obs.automatic_adoption_pending and
              obs.pending_speed_limit_mps is not None and obs.pending_speed_limit_mps > 0 and
              obs.session_id and obs.decision_id and obs.decision_id > 0 and
              obs.presentation_id is not None and obs.presentation_id > 0 and
              placement(state.customization, profile, widget)['enabled'])


def slc_accept_available(state: OnroadState) -> bool:
  obs = state.speed_limit
  return bool(obs.action_enabled and obs.presentation_id and obs.presentation_id > 0 and
              (obs.kind == ObservationKind.VALID or obs.pending_speed_limit_mps is not None and
               not obs.automatic_adoption_pending))


def slc_controls(profile: Profile, state: OnroadState) -> tuple[SlcControl, ...]:
  if manual_slc_confirmation(profile, state) and state.slc_prompt_open:
    obs = state.speed_limit
    bounds = speed_limit_bounds(profile, state)
    if bounds is None:
      return ()
    if profile == Profile.LARGE:
      areas = horizon_confirmation_buttons(bounds, scale=horizon_card(state).scale)
    else:
      areas = confirmation_buttons(profile, bounds)
    return tuple(SlcControl(SlcUiRequest(kind, obs.session_id or '', obs.decision_id or 0,
                                        obs.presentation_id or 0, obs.pending_speed_limit_mps or 0), label, area,
                            kind == SlcActionKind.REJECT or slc_accept_available(state))
                 for kind, label, area in zip((SlcActionKind.ACCEPT, SlcActionKind.REJECT), ('Accept', 'Reject'),
                                             areas, strict=True))
  return ()


def slc_action_occludes(profile: Profile, state: OnroadState, bounds) -> bool:
  if manual_slc_confirmation(profile, state):
    area = speed_limit_bounds(profile, state)
    return area is not None and area[0] < bounds[2] and bounds[0] < area[2] and area[1] < bounds[3] and bounds[1] < area[3]
  return False


def horizon_wheel_center(state):
  dx, dy = offset(state.customization, Profile.LARGE, 'steering_wheel')
  if dx or dy:
    saved = placement(state.customization, Profile.LARGE, 'steering_wheel')
    size, _ = widget_size(state.customization, Profile.LARGE, 'steering_wheel')
    return saved['x'] + state.viewport_width - 1860 + size / 2, saved['y'] + size / 2
  return (145 if state.right_hand_drive else state.viewport_width - 145), 920


def _inside_widget(x, y, state, widget, bounds):
  if not placement(state.customization, Profile.LARGE, widget)["enabled"]:
    return False
  dx, dy = offset(state.customization, Profile.LARGE, widget)
  left, top, right, bottom = bounds
  if widget == "steering_wheel":
    if state.horizon_layout:
      cx, cy = horizon_wheel_center(state)
      radius = widget_size(state.customization, Profile.LARGE, widget)[0] / 2
      return abs(x - cx) <= radius and abs(y - cy) <= radius
    left += state.viewport_width - 1860
    size, _ = widget_size(state.customization, Profile.LARGE, widget)
    right, bottom = left + size, top + size
  return left + dx <= x <= right + dx and top + dy <= y <= bottom + dy


# Tap area above and below the sign, grown with the large sign so its tallest outline stays inside.
SIGN_PADDING = {Profile.LARGE: (19, 26), Profile.COMPACT: (12, 8)}


@dataclass(frozen=True)
class HorizonCard:
  rect: tuple[float, float, float, float]  # x, y, width, height of the background
  visible: bool  # False when the card holds nothing; rect still anchors the stop sign
  slot: tuple[float, float, float, float] | None  # left, top, right, bottom of the sign or its notice
  sign_scale: float
  sources: tuple[float, float, float, float] | None
  separate_sources: bool
  scale: float
  opacity: int


def horizon_card(state) -> HorizonCard:
  """Tight standalone 240x252 SLC card (MAX remains paired with current speed)."""
  from openpilot.starpilot.ui.large_speed_geometry import cruise_opacity
  from openpilot.starpilot.ui.unified_speed_presentation import displayed_limit_mps
  saved = placement(state.customization, Profile.LARGE, 'cruise_limits')
  s = cruise_scale(saved)
  confirming = manual_slc_confirmation(Profile.LARGE, state)
  sign = bool(saved['enabled'] and (displayed_limit_mps(state.speed_limit) is not None or confirming) and
              (state.appearance.show_speed_limit_sign or state.speed_limit.action_enabled))
  sources = state.customization.get('speedSources') is True
  separate = sources and state.customization.get('speedSourcesCard') is True
  visible = sign or sources
  card_w = HORIZON_CARD_WIDTH * s
  src_h = SOURCE_ROW_HEIGHT * s if sources else 0.
  base_h = HORIZON_CARD_HEIGHT * s if sign or not sources else 0.
  card_h = base_h + (src_h if sources and not separate else 0.)
  total_h = card_h + (GAP * s + src_h if separate else 0.)
  x = max(30., min(float(saved['x']), state.viewport_width - 30 - card_w))
  y = max(30., min(float(saved['y']), 1080. - 30 - total_h)) if state.horizon_layout else max(30., float(saved['y']))
  slot = (x, y + HORIZON_CARD_PAD_Y * s, x + card_w, y + (HORIZON_CARD_PAD_Y + HORIZON_ACTIVE_HEIGHT) * s) if sign else None
  row = ((x, y + card_h + GAP * s, card_w, src_h) if separate else (x + 12 * s, y + base_h, card_w - 24 * s, src_h)) if sources else None
  return HorizonCard((x, y, card_w, card_h), visible, slot, HORIZON_SIGN_SCALE * s, row, separate, s, cruise_opacity(saved))


def large_set_speed_shown(state: OnroadState) -> bool:
  return state.customization.get('showMaxSpeed', True) is not False


def speed_limit_bounds(profile: Profile, state: OnroadState) -> tuple[float, float, float, float] | None:
  from openpilot.starpilot.ui.unified_speed_presentation import displayed_limit_mps
  confirming = manual_slc_confirmation(profile, state)
  if (displayed_limit_mps(state.speed_limit) is None and not confirming or
      not state.appearance.show_speed_limit_sign and not state.speed_limit.action_enabled):
    return None
  widget = 'speed_limit' if profile == Profile.COMPACT else 'cruise_limits'
  saved = placement(state.customization, profile, widget)
  if not saved['enabled']:
    return None
  if profile == Profile.LARGE:
    return horizon_card(state).slot
  if confirming:
    bounds = confirmation_bounds(profile, saved['x'], saved['y'], opened=state.slc_prompt_open)
  else:
    x, y, width, height = LIMIT_RECTS[profile]
    dx, dy = offset(state.customization, profile, widget)
    top, bottom = SIGN_PADDING[profile]
    bounds = x + dx - 12, y + dy - top, x + dx + width + 12, y + dy + height + bottom
    if bounds[1] < 12:
      shift = 12 - bounds[1]
      bounds = bounds[0], bounds[1] + shift, bounds[2], bounds[3] + shift
  return bounds


def personality_bounds(profile: Profile, state: OnroadState) -> tuple[float, float, float, float] | None:
  position = placement(state.customization, profile, 'following_distance')
  if not position['enabled'] or state.appearance.camera_view == CameraViewChoice.DRIVER or state.reverse_driver_camera:
    return None
  width, height = widget_size(state.customization, profile, 'following_distance')
  x, y = position['x'], position['y']
  if profile == Profile.COMPACT and compact_cluster(state.customization):
    x, y, width, height = cluster_box(state.customization, 'following_distance')
    return x, y, x + width, y + height
  if profile == Profile.LARGE and state.horizon_layout and offset(state.customization, profile, 'following_distance') == (0, 0):
    cx = state.viewport_width - 148 if state.right_hand_drive else 148
    return cx - width / 2, 920 - height / 2, cx + width / 2, 920 + height / 2
  if profile == Profile.LARGE and state.right_hand_drive:
    widgets = PROFILES['large']['widgets']
    monitor = placement(state.customization, profile, 'driver_monitor')
    if all(position[axis] == widgets['following_distance']['default'][axis] and
           monitor[axis] == widgets['driver_monitor']['default'][axis] for axis in ('x', 'y')):
      bounds = PROFILES['large']['bounds']
      monitor_width, _ = widget_size(state.customization, profile, 'driver_monitor')
      x = 2 * bounds['x'] + bounds['width'] - monitor['x'] - monitor_width - 32 - width
  return x, y, x + width, y + height


class OnroadInput:
  """The onroad wheel emits intent only; the supplied state must be refreshed."""

  def __init__(self, emit: Callable[[OnroadRequest | SlcUiRequest], None], profile: Profile = Profile.LARGE, slop: float = 5):
    self.emit = emit
    self.profile = profile
    self.slop = slop
    self._press: tuple[float, float, bool, str] | None = None
    self._slc_press: SlcControl | None = None
    self._sign_press: tuple[tuple, tuple] | None = None
    self._personality_press: tuple[float, float, int | None, tuple] | None = None
    self._prompt: tuple | None = None
    # Set by the screen that can draw the 3D drive render: True for a state whose layout widgets are not drawn,
    # so their places take no taps.
    self.widgets_hidden: Callable[[OnroadState], bool] | None = None
    self.rail_target: Callable | None = None

  def _widgets_hidden(self, state: OnroadState) -> bool:
    return self.widgets_hidden is not None and self.widgets_hidden(state) is True

  def _pending_context(self, state: OnroadState) -> tuple | None:
    obs = state.speed_limit
    if manual_slc_confirmation(self.profile, state):
      return obs.session_id, obs.decision_id, obs.pending_speed_limit_mps
    return None

  def _personality_target(self, state: OnroadState) -> tuple | None:
    if (self._widgets_hidden(state) or not state.camera_available or state.quick_select_open or
        state.alert.size != AlertSize.NONE and not is_personality_notice(state.alert) or
        self.profile == Profile.COMPACT and (state.stock_cruise_active or state.stock_cruise_configured or
                                            state.reversing and state.appearance.camera_view != CameraViewChoice.NONE)):
      return None
    bounds = personality_bounds(self.profile, state)
    return self.rail_target(bounds) if self.rail_target else bounds

  def present(self, state: OnroadState) -> OnroadState:
    if self._prompt is not None and self._prompt != self._pending_context(state):
      self._prompt = None
    opened = self._prompt is not None
    return state if state.slc_prompt_open == opened else replace(state, slc_prompt_open=opened)

  @property
  def pressed_action(self):
    return self._slc_press.request if self._slc_press and self._slc_press.enabled else None

  @property
  def claimed(self) -> bool:
    return self._press is not None or self._slc_press is not None or self._sign_press is not None or self._personality_press is not None

  def press(self, x: float, y: float, state: OnroadState) -> None:
    self.cancel()
    state = self.present(state)
    controls = slc_controls(self.profile, state)
    for control in controls:
      left, top, right, bottom = control.bounds
      if left <= x <= right and top <= y <= bottom:
        self._slc_press = control
        return
    bounds, context = speed_limit_bounds(self.profile, state), self._pending_context(state)
    if bounds is not None and context is not None and bounds[0] <= x <= bounds[2] and bounds[1] <= y <= bounds[3]:
      self._sign_press = context, bounds
      return
    bounds = self._personality_target(state)
    if bounds is not None and bounds[0] <= x <= bounds[2] and bounds[1] <= y <= bounds[3]:
      self._personality_press = x, y, state.drive_frame, bounds
      return
    # Only the large-profile wheel is an experimental-mode touch target.
    if self.profile != Profile.LARGE or self._widgets_hidden(state):
      self.cancel()
      return
    inside = _inside_widget(x, y, state, "steering_wheel", (1588, 75, 1780, 267))
    self._press = (x, y, state.experimental_enabled, state.experimental_action_token) if inside and state.experimental_available else None

  def move(self, x: float, y: float, state: OnroadState) -> None:
    state = self.present(state)
    if self._personality_press:
      px, py, drive_frame, original_bounds = self._personality_press
      bounds = self._personality_target(state)
      if (abs(x - px) > self.slop or abs(y - py) > self.slop or drive_frame != state.drive_frame or bounds != original_bounds or
          bounds is None or not (bounds[0] <= x <= bounds[2] and bounds[1] <= y <= bounds[3])):
        self.cancel()
      return
    if self._sign_press:
      context, original_bounds = self._sign_press
      bounds = speed_limit_bounds(self.profile, state)
      if (context != self._pending_context(state) or bounds is None or bounds != original_bounds or
          not (bounds[0] <= x <= bounds[2] and bounds[1] <= y <= bounds[3])):
        self.cancel()
      return
    if self._slc_press:
      current = next((item for item in slc_controls(self.profile, state) if item == self._slc_press), None)
      in_control = current is not None and current.bounds[0] <= x <= current.bounds[2] and current.bounds[1] <= y <= current.bounds[3]
      if not in_control:
        self.cancel()
      return
    if self._press and self._widgets_hidden(state):
      self._press = None  # the wheel went out of sight under the finger
    if self._press:
      px, py, previous, token = self._press
      if (abs(x - px) > self.slop or abs(y - py) > self.slop or not (_inside_widget(x, y, state, "steering_wheel", (1588, 75, 1780, 267)))
          or previous != state.experimental_enabled or token != state.experimental_action_token or not state.experimental_available):
        self.cancel()

  def release(self, x: float, y: float, state: OnroadState) -> None:
    self.move(x, y, state)
    if self._slc_press and self._slc_press.enabled:
      self.emit(self._slc_press.request)
      self._prompt = None
    if self._sign_press:
      self._prompt = self._sign_press[0]
    if self._personality_press:
      self.emit(OnroadRequest('cycle_personality'))
    if self._press:
      self.emit(OnroadRequest("set_experimental", not self._press[2], self._press[3]))
    self.cancel()

  def cancel(self, *, close_prompt: bool = False) -> None:
    self._press = None
    self._slc_press = None
    self._sign_press = None
    self._personality_press = None
    if close_prompt:
      self._prompt = None


class SlcStateMessage(Protocol):
  """The small UI-facing subset of the planned SLC schema message."""

  observationKind: str
  source: str
  speedLimit: float
  offset: float
  pendingSpeedLimit: float
  effectiveCap: float
  acceptedSpeedLimit: float
  hasPending: bool
  hasCeiling: bool
  hasAccepted: bool
  sessionId: str
  decisionId: int
  presentationId: int
  status: str
  enabled: bool
  actionSequenceId: int
  actionStatus: str


def source_readings_from_message(message):
  rows = []
  for row in getattr(message, 'sourceReadings', ()):
    source, kind = str(row.source), str(row.observationKind)
    if source not in ('dashboard', 'map', 'vision', 'online') or source in {item.source for item in rows}:
      continue
    value = float(row.speedLimit) if kind == 'valid' else None
    if value is not None and (not math.isfinite(value) or value <= 0):
      kind, value = 'unknown', None
    rows.append(SourceReading(source, bool(row.enabled), kind, value))
  return tuple(rows)


def speed_limit_from_message(message: SlcStateMessage | None) -> SpeedLimitObservation:
  """Map explicit SLC observation semantics without assuming a live service.

  The caller checks message freshness and passes ``None`` for missing or stale
  transport. Native numeric defaults cannot become a valid speed limit here.
  """
  if message is None:
    return SpeedLimitObservation(kind=ObservationKind.UNKNOWN)
  try:
    kind = ObservationKind(message.observationKind)
  except (ValueError, AttributeError):
    return SpeedLimitObservation(kind=ObservationKind.UNKNOWN, status="Invalid SLC observation kind")
  if kind != ObservationKind.VALID and not (message.hasPending or getattr(message, 'lastReceivedSpeedLimit', 0) > 0 or
      getattr(message, 'hasAccepted', False) and getattr(message, 'hasEffectiveClusterTarget', False)):
    return SpeedLimitObservation(kind=kind, source=message.source, status=message.status,
                                 source_readings=source_readings_from_message(message))
  try:
    live = kind == ObservationKind.VALID
    return SpeedLimitObservation(kind=kind, source=message.source, speed_limit_mps=message.speedLimit if live else None,
                                 source_readings=source_readings_from_message(message),
                                 offset_mps=message.offset,
                                 pending_speed_limit_mps=message.pendingSpeedLimit if message.hasPending else None,
                                 effective_cap_mps=message.effectiveCap if message.hasCeiling else None,
                                 accepted_speed_limit_mps=message.acceptedSpeedLimit if message.hasAccepted else None,
                                 accepted_source=str(getattr(message, "acceptedSource", "none")) or "none",
                                 pending_source=str(getattr(message, "pendingSource", "none")) or "none",
                                 effective_cluster_target_mps=(getattr(message, "effectiveClusterTarget", None)
                                   if getattr(message, "hasEffectiveClusterTarget", False) else None),
                                 limiting_max_set=bool(getattr(message, "isLimitingMaxSet", False)),
                                 driver_override_active=bool(getattr(message, "driverOverrideActive", False)),
                                 session_id=message.sessionId, decision_id=message.decisionId if live or message.hasPending else None,
                                 presentation_id=message.presentationId if live or message.hasPending else None, status=message.status,
                                 action_enabled=bool(getattr(message, "enabled", False)),
                                 automatic_adoption_pending=bool(getattr(message, 'automaticAdoptionPending', False)),
                                 pending_since_ns=int(getattr(message, 'pendingSinceMonoTime', 0)),
                                 last_received_speed_limit_mps=getattr(message, 'lastReceivedSpeedLimit', 0) or None,
                                 last_received_source=str(getattr(message, 'lastReceivedSource', 'none')) or 'none',
                                 last_received_adjusted_limit_mps=getattr(message, 'lastReceivedAdjustedLimit', 0) or None,
                                 accepted_adjusted_limit_mps=(getattr(message, 'acceptedAdjustedLimit', None)
                                   if getattr(message, 'hasAcceptedAdjustedLimit', False) else None),
                                 pending_adjusted_limit_mps=(getattr(message, 'pendingAdjustedLimit', None)
                                   if getattr(message, 'hasPendingAdjustedLimit', False) else None),
                                 presentation_adjusted_limit_mps=(getattr(message, 'presentationAdjustedLimit', None)
                                   if getattr(message, 'hasPresentationAdjustedLimit', False) else None),
                                 override_basis=str(getattr(message, 'overrideBasis', 'none')),
                                 retained_override=bool(getattr(message, 'retainedOverride', False)))
  except (ValueError, TypeError, AttributeError, OverflowError):
    return SpeedLimitObservation(kind=ObservationKind.UNKNOWN, source=message.source,
                                 status="Invalid SLC numeric observation")
