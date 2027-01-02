"""Two-profile native onroad composition over a caller-owned camera layer.

The host supplies state and, when a frame is available, the current camera/model
renderer as a callback. Offline previews create no camera or IPC resources.
The visual widgets retain the frozen StarPilot geometry under the adjacent
LICENSE, while the application owns all state and action transport.
"""

from collections.abc import Callable
from dataclasses import replace
from functools import cached_property
from datetime import datetime
from pathlib import Path
import time
import hashlib
import json
from typing import Protocol

from openpilot.starpilot.ui.raylib import rl

from openpilot.starpilot.ui.onroad_rear_fog import render_rear_fog
from openpilot.starpilot.ui import clip
from openpilot.system.ui.lib.application import gui_app
from openpilot.starpilot.ui.onroad_customization import (CLOCK_WIDGET, MODE_WIDGET, NAV_CHIP_WIDGET, RAIL_WIDGETS, ROAD_BASE_WIDTH,
                                                         SIGNAL_PROMPT_WIDGET, STOPPED_TIMER_WIDGET, placement, rgba, widget_anchor_shift,
                                                         widget_order, widget_size)
from openpilot.starpilot.ui.appearance_preferences import CameraViewChoice

from openpilot.starpilot.ui.status_edge import CRUISE, EXPERIMENTAL, StatusEdge
from openpilot.starpilot.ui.onroad_alerts import AlertRenderer
from openpilot.starpilot.ui.onroad_border import compact_border, compact_roundness, half_colors
from openpilot.starpilot.ui.onroad_compact_widgets import CompactHudRenderer, MiciSidebarWidgets, RailMotion, compact_wheel_warning, stack_origin
from openpilot.starpilot.ui.onroad_personality import PersonalityWidget
from openpilot.starpilot.ui.onroad_curve import (GlowPhase, active_curve_curvature, controlling as curve_controlling,
                                                glow_color, intensity, render_glow, status_label)
from openpilot.starpilot.ui.onroad_conditional import BoostDisplay, boost_display_allowed, boost_displayed, stop_active
from openpilot.starpilot.ui import horizon
from openpilot.starpilot.ui.onroad_corner import CornerHintCache, render_corner_hint
from openpilot.starpilot.ui.onroad_large_widgets import CurrentSpeedHud, UnifiedSpeedWidget, SteeringWheelWidget
from openpilot.starpilot.ui.onroad_widget_style import draw_top_scrim
from openpilot.starpilot.ui.onroad_cem_gauge import AetherGauge
from openpilot.starpilot.ui.live_developer_sidebar import render_sidebar as render_live_sidebar
from openpilot.starpilot.ui.layout_preview_sidebar import SIDEBAR_WIDTH
from openpilot.starpilot.ui.onroad_state import AlertSize, OnroadAlert, OnroadState, is_personality_notice, manual_slc_confirmation, slc_action_occludes
from openpilot.starpilot.ui.onroad_stopped_timer import duration_color, duration_text, timer_size
from openpilot.starpilot.ui.onroad_torque import TorqueBarWidget
from openpilot.starpilot.ui.onroad_navigation import NavigationCard, render_signal_prompt
from openpilot.starpilot.ui.onroad_navigation_favorites import NavigationFavorites
from openpilot.starpilot.ui.presentation import BitmapFonts, FontRole, Profile


CameraLayer = Callable[..., None]
OverlayLayer = Callable[[rl.Rectangle, OnroadState], None]
PipLayer = Callable[..., bool | None]
ProjectionControlLayer = Callable[[OnroadState], None]

def _load_fade(path: Path) -> rl.Texture:
  entry = next(item for item in json.loads(Path(__file__).with_name('onroad-assets.json').read_text())['files']
               if Path(item['file']).name == path.name)
  with path.open('rb') as stream:
    data = stream.read(entry['bytes'] + 1)
  if len(data) != entry['bytes'] or hashlib.sha256(data).hexdigest() != entry['sha256']:
    raise ValueError(f'Unreviewed onroad fade art: {path.name}')
  texture = rl.load_texture(str(path))
  if not texture.id:
    raise RuntimeError(f'Unable to load onroad fade art: {path.name}')
  return texture


def driving_mode_description(state: OnroadState) -> str:
  lateral = state.lateral_active and state.aol_latched is not False
  if state.longitudinal_overridden:
    return "ACC - Override"
  if lateral and state.switchback_mode:
    return "Switchback Mode"
  if state.longitudinal_active:
    if state.e2e_slowdown is not None or stop_active(state) or active_curve_curvature(state) is not None:
      return "Slowing Down"
    if state.traffic_mode:
      return "Traffic Mode"
    if boost_displayed(state):
      return "Boosting"
    if state.conditional_effective is not None and state.conditional_effective.effective_experimental:
      return "Slowing Down"
    return "Cruising" if lateral else "Speed Control Only"
  if lateral:
    return "Always On Lateral"
  if state.aol_latched and state.aol_armed_at_stop:
    return "AOL Armed"
  return "Stock ACC" if state.stock_cruise_active else "Disengaged"


def clock_text(now: datetime | None = None, use_24_hour: bool = False) -> str:
  value = now or datetime.now().astimezone()
  return value.strftime('%H:%M') if use_24_hour else value.strftime('%I:%M %p').lstrip('0')


def axis_status_color(state: OnroadState, *, initial_gas: bool = False, initial_steering: bool = False) -> rl.Color:
  """Retain StarPilot's existing off, AOL, long-only, and combined edge colors."""
  lateral = state.lateral_active and state.aol_latched is not False
  longitudinal = state.longitudinal_active or (initial_gas and state.longitudinal_overridden)
  if not (initial_gas or initial_steering) and (state.driver_override_active or state.longitudinal_overridden):
    return rl.Color(145, 155, 149, 255)
  if lateral and state.switchback_mode:
    return rl.Color(139, 108, 197, 255)
  if stop_active(state) or (longitudinal and state.e2e_slowdown is not None):
    return rl.Color(218, 111, 37, 255)
  if longitudinal and state.traffic_mode:
    return rl.Color(201, 34, 49, 255)
  mode = state.conditional_effective if longitudinal else None
  if mode is not None and mode.reason == 'manual_chill':
    return rl.Color(255, 214, 0, 255)
  if mode is not None and mode.effective_experimental:
    return rl.Color(218, 111, 37, 255)
  if lateral and longitudinal:
    return rl.Color(22, 127, 64, 255)
  if lateral:
    return rl.Color(22, 127, 64, 255) if state.stock_cruise_active else rl.Color(10, 186, 181, 255)
  if longitudinal:
    return rl.Color(255, 105, 180, 255)
  if state.aol_latched and state.aol_armed_at_stop:
    return rl.Color(10, 100, 98, 255)
  return rl.Color(18, 40, 57, 255)


def displayed_edge_color(state: OnroadState) -> rl.Color:
  if state.alert.size != AlertSize.NONE and (
      not (state.driver_override_active or state.aol_latched) or state.alert.critical or state.alert.size == AlertSize.FULL):
    return rl.Color(18, 40, 57, 255)
  handoff_visible = state.alert.size == AlertSize.NONE and not state.alert.critical
  return axis_status_color(state, initial_gas=state.initial_gas_handoff and handoff_visible,
                           initial_steering=state.initial_aol_handoff and handoff_visible)


def compact_edge_state(state: OnroadState) -> OnroadState:
  """Keep transient profile notices from resetting the native C4 border."""
  alert = state.alert
  info_notice = (alert.alert_type in ("driveModeChanged/warning", "userBookmark/permanent", "turnLeft/info", "turnRight/info") and
                 alert.size in (AlertSize.SMALL, AlertSize.MID) and not alert.critical and
                 not alert.user_prompt and alert.visual_alert == 0)
  if is_personality_notice(alert) or info_notice:
    return replace(state, alert=OnroadAlert())
  return state


class JetlinkRenderLayer(Protocol):


  def render(self, state: OnroadState) -> None: ...


class OnroadView:
  boost_display: BoostDisplay | None = None
  rail_motion: RailMotion | None = None

  preview_pip_layer: PipLayer | None
  jetlink_status: JetlinkRenderLayer

  def __init__(self, fonts: BitmapFonts, asset_directory: Path, *, camera_layer: CameraLayer | None = None,
               extra_overlays: OverlayLayer | None = None, pip_layer: PipLayer | None = None,
               background_layer: OverlayLayer | None = None, projection_viewport: tuple[float, float] | None = None,
               wall_clock: Callable[[], datetime | None] | None = None):
    self.projection_viewport = projection_viewport
    self.boost_display = BoostDisplay()
    self.wall_clock = wall_clock or (lambda: datetime.now().astimezone())
    self._corner_cache = CornerHintCache()
    self.quick_select_layer = None
    self._curve_glow_phase = GlowPhase()
    gui_app.add_render_prepare(self._corner_cache.prepare, self._corner_cache.close)
    self.fonts = fonts
    self.camera_layer = camera_layer
    self.background_layer = background_layer
    self.extra_overlays = extra_overlays
    self.driver_monitor_layer: OverlayLayer | None = None
    self.map_layer: OverlayLayer | None = None  # Android Auto map overlay, under the HUD widgets
    self.projection_exit_layer: ProjectionControlLayer | None = None
    self.pip_layer = pip_layer
    self.stock_confidence_layer: OverlayLayer | None = None
    self.stock_confidence_reset: Callable[[], None] | None = None
    self._stock_confidence_last_source_ns: int | None = None
    self._stock_confidence_last_drive_frame: int | None = None
    self.alert = AlertRenderer(fonts)
    self.navigation = NavigationCard(fonts, clock=self.wall_clock)
    self.navigation_favorites = NavigationFavorites(fonts)
    if projection_viewport is not None:
      from openpilot.starpilot.ui.onroad_now_playing import NowPlayingWidget
      self.now_playing = NowPlayingWidget(fonts)
    self.torque_bar = TorqueBarWidget()
    gui_app.add_render_prepare(self.torque_bar.prepare, self.torque_bar.close)
    if fonts.profile == Profile.LARGE:
      from openpilot.starpilot.ui.onroad_horizon_dock import HorizonDock
      self.dock = HorizonDock(fonts) if projection_viewport is None else None
      if self.dock:
        gui_app.add_render_prepare(self.dock.prepare, self.dock.close)
      self.personality = self.dock.personality if self.dock else PersonalityWidget(fonts)
      self.unified_speed = UnifiedSpeedWidget(fonts)
      self.current_speed = CurrentSpeedHud(fonts)
      self.cem_gauge = AetherGauge(fonts)
      self.steering_wheel = SteeringWheelWidget(asset_directory)
      from openpilot.starpilot.ui.onroad_jetlink import JetlinkStatusWidget
      self.jetlink_status = JetlinkStatusWidget(fonts)
      from openpilot.starpilot.ui.onroad_signal import SignalWidget
      self.network_signal = SignalWidget(fonts)
      from openpilot.starpilot.ui.onroad_uniden import UnidenWidget
      self.uniden = UnidenWidget(fonts)
    else:
      self.compact_hud = CompactHudRenderer(fonts, asset_directory)
      # The live software framebuffer can skip the transparent interior on each sign pass.
      if camera_layer is not None and getattr(getattr(rl, "cpu", None), "software", False):
        self.compact_hud._speed_limit_widget.shapes.split_outline = True
      # Operation Redshift: shade the full camera, keeping text and arrows inside the HUD.
      self.alert.background_width = 536
      self.compact_sidebar = MiciSidebarWidgets(fonts)
      self.personality = self.compact_sidebar.personality
      self._fade_path = asset_directory / "icons_mici/onroad/onroad_fade.png"
      self._fade: rl.Texture | None = None

  def _prepare_compact_fade(self) -> rl.Texture:
    if self._fade is None:
      self._fade = _load_fade(self._fade_path)
    return self._fade


  def render(self, state: OnroadState) -> None:
    if uniden := getattr(self, "uniden", None):
      uniden.feed.set_enabled(uniden.runtime_active)
    if state.camera_available and self.camera_layer is None:
      raise ValueError("Camera observation requires a camera renderer")
    if self.fonts.profile == Profile.LARGE:
      self._large(self._traffic_presentation(state))
      if uniden := getattr(self, "uniden", None):
        uniden.render_border(state, *(self.projection_viewport or (state.viewport_width, 1080)))
    else:
      self._compact(state)
    profile = self.fonts.profile
    if prompt := state.shown_signal_prompt(profile):
      if state.signal_prompt_covers(profile):
        size = profile.size if profile == Profile.COMPACT else self.projection_viewport or (state.viewport_width, 1080)
        render_signal_prompt(self.fonts, prompt, state.metric, *size)
      elif not state.customization.get("widgetOrder", {}).get(str(profile)):
        self._signal_prompt(state)

  def _signal_prompt(self, state):
    profile = self.fonts.profile
    prompt = state.shown_signal_prompt(profile)
    if prompt is None or state.signal_prompt_covers(profile):
      return
    placed = placement(state.customization, profile, SIGNAL_PROMPT_WIDGET)
    x = placed["x"]
    if profile == Profile.LARGE:
      x += widget_anchor_shift(state.customization, SIGNAL_PROMPT_WIDGET) * (state.viewport_width - ROAD_BASE_WIDTH)
    rl.rl_push_matrix()
    try:
      rl.rl_translatef(x, placed["y"], 0)
      render_signal_prompt(self.fonts, prompt, state.metric, *widget_size(state.customization, profile, SIGNAL_PROMPT_WIDGET), card=True)
    finally:
      rl.rl_pop_matrix()

  def _sticker(self, state, width, height):
    path = state.customization.get("zeroGSticker")
    if path != getattr(self, "_sticker_path", None):
      self._clear_sticker()
      self._sticker_path = path
      if path:
        try:
          texture = rl.load_texture(path)
          if texture.id:
            self._sticker_texture = texture
        except (OSError, RuntimeError, ValueError):
          pass
    texture = getattr(self, "_sticker_texture", None)
    if texture is not None and state.alert.size == AlertSize.NONE and not state.alert.critical:
      size = int(height * .10)
      target = rl.Rectangle((width - size * 3) // 2, int(height * .04), size * 3, size)
      rl.draw_texture_pro(texture, rl.Rectangle(0, 0, texture.width, texture.height), target, rl.Vector2(0, 0), 0, rl.WHITE)

  def _clear_sticker(self):
    if texture := getattr(self, "_sticker_texture", None):
      rl.unload_texture(texture)
    self._sticker_texture = self._sticker_path = None

  def _slc_actions(self, state: OnroadState) -> None:
    sign = self.unified_speed.sign if self.fonts.profile == Profile.LARGE else self.compact_hud._speed_limit_widget
    sign.render_confirmation(state, getattr(self, 'pressed_action', lambda: None)())

  def _preview_badge(self, state: OnroadState) -> None:
    """Keep synthetic replay visibly identified even over a full alert."""
    preview = state.visual_preview
    if preview is None or preview.layout_sample:
      return
    flags = []
    if preview.cem_reason is not None:
      flags.append('CEM')
    if preview.curve_curvature is not None:
      flags.append('CSC')
    if not flags:
      return
    large = self.fonts.profile == Profile.LARGE
    panel = rl.Rectangle(65, 966, 570, 74) if large else rl.Rectangle(8, 194, 310, 40)
    rl.draw_rectangle_rounded(panel, 0.18, 6, rl.Color(12, 24, 32, 245))
    rl.draw_rectangle_rounded_lines_ex(panel, 0.18, 6, 2, rl.Color(112, 192, 216, 255))
    self.fonts.draw('SYNTHETIC REPLAY PREVIEW', FontRole.SEMI_BOLD,
                    22 if large else 14, panel.x + 12, panel.y + (8 if large else 4))
    self.fonts.draw(' + '.join(flags), FontRole.SEMI_BOLD,
                    18 if large else 11, panel.x + 12, panel.y + (39 if large else 23))

  _traffic_loss = None

  def _traffic_presentation(self, state: OnroadState) -> OnroadState:
    # Show profile loss immediately. Keep the badge, mode text and edge together
    # while waiting for a second of recovery. Never hold an active indication.
    display = state.traffic_display
    if display is not None and display.state == 'unavailable_profile':
      self._traffic_loss = (state.drive_frame, state.observed_ns, display)
    elif display is not None and display.state == 'active' and self._traffic_loss is not None:
      drive, lost_at, warning = self._traffic_loss
      if drive == state.drive_frame and 0 <= state.observed_ns - lost_at < 1_000_000_000:
        return replace(state, traffic_display=warning, traffic_mode=False)
      self._traffic_loss = None
    else:
      self._traffic_loss = None
    return state

  def _traffic_badge(self, state: OnroadState, y: int) -> None:
    if state.traffic_display is None or state.alert.size == AlertSize.FULL:
      return
    traffic_color = (rl.Color(200, 32, 48, 255) if state.traffic_display.state == 'active' else
                     rl.Color(255, 155, 63, 255) if state.traffic_display.state in ('paused', 'unavailable_profile', 'unavailable_source') else
                     rl.Color(165, 175, 180, 255))
    x = 1390 + (self.projection_viewport[0] if self.projection_viewport else state.viewport_width) - 1860
    self.fonts.draw(state.traffic_display.label, FontRole.SEMI_BOLD, 25, x, y, traffic_color)

  def _driving_mode(self, state: OnroadState, center_shift: float = 0) -> None:
    profile = self.fonts.profile
    position = placement(state.customization, profile, MODE_WIDGET)
    if (not position["enabled"] or state.alert.size != AlertSize.NONE or
        state.appearance.camera_view == CameraViewChoice.DRIVER or state.reverse_driver_camera):
      return
    width, height = widget_size(state.customization, profile, MODE_WIDGET)
    x, y = position["x"] + center_shift, position["y"]
    if profile == Profile.LARGE and (position["x"], y) == (640, 74):
      if state.customization.get("centerSpeedDisplay") or not state.horizon_layout:
        y = 344
    elif (profile == Profile.COMPACT and (x, y) == (154, 6) and self.rail_motion and self.rail_motion.floating and
          self.rail_motion.origin[0] >= 450):
      # Follow the sign's eased motion without the sidebar overshoot.
      x += 30 * self.rail_motion.pair / 64
    left = x
    if slc_action_occludes(profile, state, (x, y, x + width, y + height)):
      return
    size = 64 if profile == Profile.LARGE else 18
    role = FontRole.SEMI_BOLD
    lines = [""]
    for word in driving_mode_description(state).split():
      candidate = f"{lines[-1]} {word}".strip()
      if lines[-1] and self.fonts.measure(candidate, role, size).width > width - 4:
        lines.append(word)
      else:
        lines[-1] = candidate
    line_height = self.fonts.measure(lines[0], role, size).height * 1.2
    top = y + (height - len(lines) * line_height) / 2
    color = rl.Color(*rgba(state.customization, "text", profile, MODE_WIDGET))
    shadow = rl.Color(0, 0, 0, min(color.a, 170))
    shadow_offset = 2 if profile == Profile.LARGE else 1
    for index, text in enumerate(lines):
      x = left + (width - self.fonts.measure(text, role, size).width) / 2
      ink_top, ink_bottom = self.fonts.vertical_ink(text, role, size)
      y = top + index * line_height + (line_height - ink_bottom + ink_top) / 2 - ink_top
      self.fonts.draw(text, role, size, x + shadow_offset, y + shadow_offset, shadow)
      self.fonts.draw(text, role, size, x, y, color)

  def _clock(self, state: OnroadState, center_shift: float = 0) -> None:
    profile = self.fonts.profile
    position = placement(state.customization, profile, CLOCK_WIDGET)
    if (not position["enabled"] or state.alert.size != AlertSize.NONE or
        state.appearance.camera_view == CameraViewChoice.DRIVER or state.reverse_driver_camera):
      return
    width, height = widget_size(state.customization, profile, CLOCK_WIDGET)
    size = 42 if profile == Profile.LARGE else 20
    role = FontRole.SEMI_BOLD
    now = self.wall_clock()
    if now is None:
      return
    text = clock_text(now, use_24_hour=state.customization.get("clock24Hour", False))
    measured = self.fonts.measure(text, role, size)
    x = position["x"] + center_shift + (width - measured.width) / 2
    y = position["y"] + (height - measured.height) / 2
    left, right = self.fonts.horizontal_ink(text, role, size)
    top, bottom = self.fonts.vertical_ink(text, role, size)
    if slc_action_occludes(profile, state, (x + left, y + top, x + right, y + bottom)):
      return
    color = rl.Color(*rgba(state.customization, "text", profile, CLOCK_WIDGET))
    offset_px = 2 if profile == Profile.LARGE else 1
    self.fonts.draw(text, role, size, x + offset_px, y + offset_px, rl.Color(0, 0, 0, min(color.a, 170)))
    self.fonts.draw(text, role, size, x, y, color)

  def _weather(self, state: OnroadState, center_shift: float = 0) -> None:
    if (not placement(state.customization, self.fonts.profile, 'weather')['enabled'] or
        state.alert.size != AlertSize.NONE or state.appearance.camera_view == CameraViewChoice.DRIVER or state.reverse_driver_camera):
      return
    position = placement(state.customization, self.fonts.profile, 'weather')
    width, height = widget_size(state.customization, self.fonts.profile, 'weather')
    x, y = position['x'] + center_shift, position['y']
    if slc_action_occludes(self.fonts.profile, state, (x, y, x + width, y + height)):
      return
    from openpilot.starpilot.ui.weather import WeatherClient
    from openpilot.starpilot.ui.onroad_weather import render_weather
    if not hasattr(self, '_weather_client'):
      self._weather_client = WeatherClient()
    render_weather(self.fonts, state, self._weather_client, center_shift)

  def _ordered_widgets(self, content, state, *, driver_camera=False, stock_layer=None, stock_rect=None, only_widget=None, late_rail=None,
                       prepared_pip=None, sign_covered=False):
    profile = str(self.fonts.profile)
    large = profile == "large"
    width = self.projection_viewport[0] if self.projection_viewport else state.viewport_width
    callbacks = {}
    def submit(key, draw):
      callbacks[key] = draw
    pip = getattr(self, "pip_layer", None) if state.camera_available else getattr(self, "preview_pip_layer", None)
    if prepared_pip is not None:
      callbacks.update(prepared_pip)
    elif pip is not None and (large or not driver_camera and state.appearance.camera_view != CameraViewChoice.NONE):
      pip(content, state, submit=submit)
    if large:
      submit('following_distance', lambda: dock.render_dock(state) if (dock := getattr(self, 'dock', None)) else self.personality.render(state))
      if "nav_map" in state.customization["layouts"]["large"] and state.alert.size != AlertSize.FULL:
        if map_layer := getattr(self, "map_layer", None):
          submit("nav_map", lambda: map_layer(content, state))
      if "nav_card" in state.customization["layouts"]["large"]:
        submit("nav_card", lambda: self.navigation.render(state))
      for key in ("nav_home", "nav_work", "bookmark"):
        if key in state.customization["layouts"]["large"]:
          submit(key, lambda key=key: self.navigation_favorites.render(key, state))
      if "now_playing" in state.customization["layouts"]["large"]:
        if now_playing := getattr(self, "now_playing", None):
          submit("now_playing", lambda: now_playing.render(state))
      if "uniden_alerts" in state.customization["layouts"]["large"]:
        if uniden := getattr(self, "uniden", None):
          submit("uniden_alerts", lambda: uniden.render(state))
      if "jetlink_status" in state.customization["layouts"]["large"]:
        if jetlink := getattr(self, "jetlink_status", None):
          submit("jetlink_status", lambda: jetlink.render(state))
      if "network_signal" in state.customization["layouts"]["large"]:
        if signal := getattr(self, "network_signal", None):
          submit("network_signal", lambda: signal.render(state))
      if "car_exit" in state.customization["layouts"]["large"]:
        if exit_layer := getattr(self, "projection_exit_layer", None):
          submit("car_exit", lambda: exit_layer(state))
      if state.alert.size != AlertSize.FULL:
        if placement(state.customization, profile, "cruise_limits")["enabled"]:
          submit("cruise_limits", lambda: self.unified_speed.render(content, state))
        if (gauge := getattr(self, "cem_gauge", None)) and not getattr(getattr(self, "dock", None), "enabled", False):
          submit("cem_gauge", lambda: gauge.render(state))
      if placement(state.customization, profile, "current_speed")["enabled"]:
        speed_content = rl.Rectangle(content.x + (width - 1860) / 2, content.y, content.width, content.height)
        submit("current_speed", lambda: self.current_speed.render(speed_content, state))
      if state.alert.size == AlertSize.NONE:
        if placement(state.customization, profile, "steering_wheel")["enabled"]:
          submit("steering_wheel", lambda: self.steering_wheel.render(content, state))
        if placement(state.customization, profile, "torque_bar")["enabled"]:
          submit("torque_bar", lambda: self.torque_bar.render(content, state, width if self.projection_viewport else 2160))
        if state.stopped_duration_s is not None:
          submit(STOPPED_TIMER_WIDGET, lambda: self._stopped_timer(state, state.stopped_duration_s))
    else:
      submit("nav_card", lambda: self.navigation.render(state))
      submit(NAV_CHIP_WIDGET, lambda: self.navigation.render_chip(state))
      if state.alert.size == AlertSize.NONE and not driver_camera:
        if sign_covered:
          self.compact_hud._speed_limit_widget.render(state, paint=False)
        else:
          submit("speed_limit", lambda: self.compact_hud._speed_limit_sign(state))
        submit("max_speed", lambda: self.compact_hud.render_max_speed(state))
        submit("steering_wheel", lambda: self.compact_hud.render_steering_wheel(state))
        if placement(state.customization, profile, "torque_bar")["enabled"]:
          submit("torque_bar", lambda: self.torque_bar.render(content, state, 536))
        if state.stopped_duration_s is not None:
          submit(STOPPED_TIMER_WIDGET, lambda: self._stopped_timer(state, state.stopped_duration_s))
      if not driver_camera and compact_wheel_warning(state):
        submit("steering_wheel", lambda: self.compact_hud.render_steering_wheel(state))
      if not driver_camera:
        if stock_layer is not None:
          submit("model_confidence", lambda: stock_layer(stock_rect or rl.Rectangle(0, 0, 536, 240), state))
          submit("following_distance", lambda: self.compact_sidebar.render_personality(rl.Rectangle(0, 0, 536, 240), state))
        elif only_widget is None and getattr(self, "rail_motion", None) and self.rail_motion.floating:
          submit("following_distance", lambda: self.compact_sidebar.render(rl.Rectangle(0, 0, 536, 240), state))
        else:
          for key in RAIL_WIDGETS:
            submit(key, lambda key=key: self.compact_sidebar.render(rl.Rectangle(0, 0, 536, 240), state, widget=key, sprite=only_widget is not None))
    if monitor := getattr(self, "driver_monitor_layer", None):
      submit("driver_monitor", lambda: monitor(content, state))
    submit(MODE_WIDGET, lambda: self._driving_mode(state, (width - 1860) / 2 if large else 0))
    submit(CLOCK_WIDGET, lambda: self._clock(state, (width - 1860) / 2 if large else 0))
    submit("weather", lambda: self._weather(state, (width - 1860) / 2 if large else 0))
    submit(SIGNAL_PROMPT_WIDGET, lambda: self._signal_prompt(state))
    if state.alert.size != AlertSize.FULL:
      submit("rear_fog", lambda: render_rear_fog(state, profile))
    pending = manual_slc_confirmation(self.fonts.profile, state)
    layers = getattr(self, 'projection_layers', None)
    for key in widget_order(state.customization, profile):
      if only_widget is not None and key != only_widget:
        continue
      if draw := callbacks.get(key):
        if late_rail is not None and key in RAIL_WIDGETS:
          late_rail.append(draw)
        elif layers is None:
          draw()
        else:
          layers.draw(key, state, draw, pending)
    if pending and (only_widget is None or only_widget == ('cruise_limits' if large else 'speed_limit')) and not driver_camera:
      self._slc_actions(state)

  def _legacy_pip_layer(self, state):
    return getattr(self, "pip_layer", None) if state.camera_available else getattr(self, "preview_pip_layer", None)

  def _large(self, state: OnroadState) -> None:
    state = self._boost_state(state, state)
    width, height = self.projection_viewport or (state.viewport_width, 1080)
    right_shift = width - 1860
    frame = rl.Rectangle(0, 0, width, height)
    content = rl.Rectangle(30, 30, width - 60, height - 60)
    stroke = (30 * state.customization.get("borderWidth", 100) + 50) // 100
    road = content if stroke == 30 else rl.Rectangle(stroke, stroke, width - 2 * stroke, height - 2 * stroke)
    # Current CameraView's no-frame placeholder stays at the disengaged blue.
    color = rl.Color(18, 40, 57, 255)
    edge = displayed_edge_color(state)
    if dock := getattr(self, 'dock', None):
      dock.update(state, edge, time.monotonic())
    rl.draw_rectangle_rec(road, color)
    clip.begin_scissor_mode(stroke, stroke, int(road.width), int(road.height))
    try:
      if self.camera_layer is not None and state.camera_available:
        self.camera_layer(road, state)
      elif self.background_layer is not None:
        self.background_layer(road, state)
      draw_top_scrim(road)
      if not self.projection_viewport:
        self._sticker(state, width, height)
      if state.horizon_layout:
        feather_height = road.height * .46
        horizon.draw_art('bottom-feather.png', rl.Rectangle(road.x, road.y + road.height - feather_height, road.width, feather_height))
      ordered = bool(state.customization.get("widgetOrder", {}).get("large"))
      if ordered:
        self._ordered_widgets(content, state)
        if self.extra_overlays is not None:
          self.extra_overlays(content, state)
      else:
        map_layer = getattr(self, "map_layer", None)
        if map_layer is not None and state.alert.size != AlertSize.FULL:
          map_layer(content, state)
        if state.alert.size != AlertSize.FULL:
          if placement(state.customization, "large", "cruise_limits")["enabled"]:
            self.unified_speed.render(content, state)
          if (gauge := getattr(self, "cem_gauge", None)) and not getattr(getattr(self, "dock", None), "enabled", False):
            gauge.render(state)
        if placement(state.customization, "large", "current_speed")["enabled"]:
          speed_content = rl.Rectangle(content.x + right_shift / 2, content.y, content.width, content.height)
          self.current_speed.render(speed_content, state)
        if state.alert.size == AlertSize.NONE:
          if placement(state.customization, "large", "steering_wheel")["enabled"]:
            self.steering_wheel.render(content, state)
          if placement(state.customization, "large", "torque_bar")["enabled"]:
            self.torque_bar.render(content, state, width if self.projection_viewport else 2160)
          if state.stopped_duration_s is not None:
            self._stopped_timer(state, state.stopped_duration_s)
        if self.extra_overlays is not None:
          self.extra_overlays(content, state)
        if dock := getattr(self, 'dock', None):
          dock.render_dock(state)
        else:
          self.personality.render(state)
        if monitor_layer := getattr(self, "driver_monitor_layer", None):
          monitor_layer(content, state)
      if self.projection_viewport and "nav_card" not in state.customization["layouts"]["large"]:
        rl.rl_push_matrix()
        try:
          rl.rl_translatef(right_shift, 0, 0)
          self.navigation.render(state)
        finally:
          rl.rl_pop_matrix()
      elif not ordered or "nav_card" not in state.customization["layouts"]["large"]:
        self.navigation.render(state)
      if not ordered:
        for key in ("nav_home", "nav_work", "bookmark"):
          self.navigation_favorites.render(key, state)
        if now_playing := getattr(self, "now_playing", None):
          now_playing.render(state)
        if uniden := getattr(self, "uniden", None):
          uniden.render(state)
        if jetlink := getattr(self, "jetlink_status", None):
          jetlink.render(state)
        if signal := getattr(self, "network_signal", None):
          signal.render(state)
        self._driving_mode(state, right_shift / 2)
        self._clock(state, right_shift / 2)
        self._weather(state, right_shift / 2)
        if exit_layer := getattr(self, "projection_exit_layer", None):
          exit_layer(state)
      if not ordered and manual_slc_confirmation(self.fonts.profile, state):
        self._slc_actions(state)
      if not self.projection_viewport and (quick_select := getattr(self, 'quick_select_layer', None)) is not None:
        quick_select(content, state)
      if not ordered and state.alert.size != AlertSize.FULL:
        render_rear_fog(state, "large")
      if not ordered and (pip_layer := self._legacy_pip_layer(state)) is not None:
        pip_layer(content, state)
      self.alert.render(content, state.alert)
    finally:
      clip.end_scissor_mode()
    if not self.projection_viewport and state.appearance.show_developer_sidebar:
      render_live_sidebar(self.fonts, rl.Rectangle(width, 0, SIDEBAR_WIDTH, height), state.developer_metrics)
    # Projection has its own permanent escape control in this corner; the native
    # favorite-menu hint would overlap it and does not control projected input.
    if not self.projection_viewport and not state.quick_select_open and state.alert.size == AlertSize.NONE:
      render_corner_hint(content, cache=self._corner_cache, horizon_layout=state.horizon_layout)
    label = status_label(state)
    if label is not None:
      preview = state.visual_preview
      curve_color = glow_color(intensity(preview.curve_curvature)) if preview is not None and preview.curve_curvature is not None else \
        glow_color(intensity(state.curve.road_curvature)) if curve_controlling(state) and state.curve is not None else \
        rl.Color(112, 192, 216, 255)
      self.fonts.draw(label, FontRole.SEMI_BOLD, 29, 1390 + right_shift, 56,
                      curve_color)
    self._traffic_badge(state, 56 + 45 * int(label is not None))
    curvature = active_curve_curvature(state)
    if curvature is None and not state.alert.critical and state.alert.size == AlertSize.NONE and not state.customization.get("disableBorderAnimations"):
      render_glow(road, state, border_width=stroke, time_s=state.observed_ns / 1e9 if state.observed_ns else rl.get_time(),
                  phase=getattr(self, "_curve_glow_phase", None))
    rl.draw_rectangle_lines_ex(frame, stroke, rl.BLACK)
    self.status_edge.draw(road, 10, stroke, edge, state.alert.size != AlertSize.NONE or state.alert.critical,
                          customization=state.customization, curvature=curvature, longitudinal_active=state.longitudinal_active, boost=state.extra_boost_active,
                          boost_allowed=boost_display_allowed(state),
                          halves=half_colors(state, state.observed_ns / 1e9 if state.observed_ns else rl.get_time()))
    self._preview_badge(state)

  def _boost_state(self, state, edge_state):
    if self.boost_display is None:
      return state
    sample = state.extra_boost_mps2
    allowed = boost_display_allowed(edge_state) and active_curve_curvature(edge_state) is None
    now = state.observed_ns or int(rl.get_time() * 1e9)
    visible = self.boost_display.update(now, sample if sample is not None and allowed else 0.)
    return replace(state, extra_boost_active=visible) if sample is not None and visible != state.extra_boost_active else state

  @staticmethod
  def _stock_rail_rect(state):
    origin = stack_origin(state.customization["layouts"]["compact"])
    if origin is None or origin == (467, 15):
      return rl.Rectangle(0, 0, 536, 240)
    return rl.Rectangle(origin[0], origin[1], 54, 210)

  def _compact_model_source(self, rect, state):
    if self.extra_overlays is not None and not state.alert.critical and state.alert.size != AlertSize.FULL:
      self.extra_overlays(rect, state)

  def _compact(self, state: OnroadState) -> None:
    state = self._boost_state(state, compact_edge_state(state))
    edge_state = compact_edge_state(state) if self.boost_display is not None else state
    # Operation Redshift keeps the camera and path together while preserving saved HUD positions.
    frame = rl.Rectangle(0, 0, 536, 240)
    hud = rl.Rectangle(0, 0, 476, 240)
    driver_camera = state.appearance.camera_view == CameraViewChoice.DRIVER or state.reverse_driver_camera
    stock_layer = getattr(self, "stock_confidence_layer", None)
    source_ns = state.stock_confidence_source_stamp_ns if state.stock_confidence_source_fresh else None
    layout = state.customization["layouts"]["compact"]
    use_stock = (layout["model_confidence"]["enabled"] and not driver_camera and state.appearance.camera_view != CameraViewChoice.NONE and
                 state.e2e_preview_slowdown != 'Curve' and state.appearance.show_stock_confidence_ball and
                 source_ns is not None and stock_layer is not None)
    if use_stock:
      last_source_ns = getattr(self, "_stock_confidence_last_source_ns", None)
      last_drive_frame = getattr(self, "_stock_confidence_last_drive_frame", None)
      if (last_source_ns is None or last_drive_frame != state.stock_confidence_drive_frame or
          source_ns < last_source_ns or source_ns - last_source_ns > 200_000_000):
        reset = getattr(self, "stock_confidence_reset", None)
        if reset is not None:
          reset()
      self._stock_confidence_last_source_ns = source_ns
      self._stock_confidence_last_drive_frame = state.stock_confidence_drive_frame
    else:
      self._stock_confidence_last_source_ns = None
    color = displayed_edge_color(edge_state)
    source_rect = hud
    origin = stack_origin(layout) if not driver_camera else None
    self.compact_sidebar.stack = None if use_stock else origin
    if motion := self.rail_motion:
      motion.floating = origin is not None and not use_stock and any(layout[k]["enabled"] for k in RAIL_WIDGETS)
      sign = layout["speed_limit"]
      move_pair = motion.floating and origin is not None and origin[0] >= 450 and (sign["x"], sign["y"]) == (314, 10)
      self.compact_sidebar.frame_cue = None
      confirming = manual_slc_confirmation(Profile.COMPACT, state)
      if motion.floating and origin is not None:
        mode = (color.r, color.g, color.b) if edge_state.alert.size == AlertSize.NONE else motion.mode
        if mode == CRUISE and self.status_edge.cruise_mode == EXPERIMENTAL:
          mode = EXPERIMENTAL  # Respect the existing orange-to-green dwell.
        cue = self.compact_sidebar._cue_name(state)
        self.compact_sidebar.frame_cue = cue
        motion.update(state, mode, cue, time.monotonic(), pinned=confirming)
        motion.origin = origin
      self.compact_sidebar.tucked = motion.floating and motion.rail >= 62
      self.compact_sidebar.slide_x = motion.translation() if motion.floating else 0
      travel = round(motion.pair * .875)
      shift = 22 + travel if move_pair and not confirming else 0
      self.compact_hud._speed_limit_widget.compact_shift = shift
      if move_pair:
        # HUDRenderer insets the source icon 10 px. Align its right edge with the US sign.
        source_rect = rl.Rectangle(0, 0, 470 + travel, 240)
    ordered = state.customization.get("widgetOrder", {}).get("compact")
    prepared_pip = None
    covered = False
    clip.begin_scissor_mode(0, 0, 536, 240)
    try:
      live = self.camera_layer is not None and state.camera_available
      if live and not driver_camera and state.appearance.camera_view != CameraViewChoice.NONE and self.pip_layer is not None:
        prepared_pip = {}
        ready = self.pip_layer(frame, state, submit=prepared_pip.__setitem__)
        covered = ready and "pip_left" in prepared_pip and (not ordered or "pip_left" in ordered)

      # Only the software panel resolves its rounded corners to opaque black.
      opaque = covered and getattr(getattr(rl, "cpu", None), "software", False)
      sign_covered = opaque and (not ordered or "speed_limit" in ordered[:ordered.index("pip_left")])
      if not opaque:
        rl.draw_rectangle(0, 0, 536, 240, rl.BLACK)
      if live:
        # Continue polling the road stream so the first frame back is current.
        if covered:
          self.camera_layer(frame, state, covered=True)
        else:
          self.camera_layer(frame, state)
      elif self.background_layer is not None:
        self.background_layer(frame, state)
      if not opaque:
        fade = self._prepare_compact_fade()
        rl.draw_texture_pro(fade, rl.Rectangle(0, 0, fade.width, fade.height), frame, rl.Vector2(0, 0), 0, rl.WHITE)
      if not driver_camera:
        self._sticker(state, 536, 240)
      # Keep the floating rail above ordinary notices throughout their fade.
      late_rail = [] if (ordered and motion and motion.floating and not state.alert.critical and state.alert.size != AlertSize.FULL
                         and (state.alert.size != AlertSize.NONE or self.alert.fading)) else None
      if not opaque and late_rail is None and not driver_camera and not use_stock and ordered != ["backdrop"]:
        self.compact_sidebar.background(state)
      if ordered:
        self._ordered_widgets(hud, state, driver_camera=driver_camera, stock_layer=stock_layer if use_stock else None,
                              stock_rect=self._stock_rail_rect(state) if use_stock else None, late_rail=late_rail,
                              prepared_pip=prepared_pip, sign_covered=sign_covered)
        self._compact_model_source(source_rect, state)
      else:
        if state.alert.size == AlertSize.NONE and not driver_camera:
          if sign_covered:
            self.compact_hud._speed_limit_widget.render(state, paint=False)
            self.compact_hud.render_max_speed(state)
            self.compact_hud.render_steering_wheel(state)
          else:
            self.compact_hud.render(state)
          if placement(state.customization, "compact", "torque_bar")["enabled"]:
            self.torque_bar.render(hud, state, 536)
          if state.stopped_duration_s is not None:
            self._stopped_timer(state, state.stopped_duration_s)
        elif not driver_camera and compact_wheel_warning(state):
          self.compact_hud.render_steering_wheel(state)
        self._compact_model_source(source_rect, state)
        if monitor_layer := getattr(self, "driver_monitor_layer", None):
          monitor_layer(hud, state)
      if not ordered:
        self.navigation.render(state)
        self.navigation.render_chip(state)
        self._driving_mode(state)
        self._clock(state)
        self._weather(state)
      if not ordered and not driver_camera and manual_slc_confirmation(self.fonts.profile, state):
        self._slc_actions(state)
      signals = state.border_signals
      direction = (-1 if signals.left_blinker else 1 if signals.right_blinker else 0) if signals else 0
      if not ordered and state.alert.size != AlertSize.FULL:
        render_rear_fog(state, "compact")
      if not ordered and not driver_camera and state.appearance.camera_view != CameraViewChoice.NONE:
        if prepared_pip is not None:
          if draw := prepared_pip.get("pip_left"):
            draw()
        elif (pip_layer := self._legacy_pip_layer(state)) is not None:
          pip_layer(frame, state)
      self.alert.render(frame if state.alert.critical or state.alert.size == AlertSize.FULL else hud, state.alert, signal_direction=direction)
      if late_rail:
        self.compact_sidebar.background(state)
        for draw in late_rail:
          draw()
    finally:
      clip.end_scissor_mode()
    self._preview_badge(state)
    if not driver_camera and not ordered and not state.alert.critical and state.alert.size != AlertSize.FULL:
      rail = rl.Rectangle(0, 0, 536, 240)
      if use_stock:
        stock_layer(self._stock_rail_rect(state), state)
        self.compact_sidebar.render_personality(rail, state)
      else:
        self.compact_sidebar.render(rail, state)
    clip.begin_scissor_mode(0, 0, 536, 240)
    try:
      border, stroke = compact_border(state.customization)
      rl.draw_rectangle_lines_ex(frame, stroke, rl.BLACK)
      self.status_edge.draw(border, 16, stroke, color, edge_state.alert.size != AlertSize.NONE or edge_state.alert.critical,
                            customization=state.customization, curvature=active_curve_curvature(edge_state), longitudinal_active=state.longitudinal_active,
                            boost=edge_state.extra_boost_active, boost_allowed=boost_display_allowed(edge_state),
                            roundness=compact_roundness(stroke),
                            halves=half_colors(state, state.observed_ns / 1e9 if state.observed_ns else rl.get_time()))
    finally:
      clip.end_scissor_mode()

  def _stopped_timer(self, state: OnroadState, seconds: int) -> None:
    profile = str(self.fonts.profile)
    position = state.customization["layouts"][profile].get(STOPPED_TIMER_WIDGET)
    if position is None or not position["enabled"]:
      return
    width, height = timer_size(profile)
    if slc_action_occludes(self.fonts.profile, state, (position['x'], position['y'], position['x'] + width, position['y'] + height)):
      return
    scale = height / 112
    minutes, remainder = duration_text(seconds)
    color = rl.Color(*duration_color(seconds), 255)
    # Line centers sit 53 and 101 px into the widget box.
    for text, role, initial_size, minimum_size, center_y, tint in (
      (minutes, FontRole.BOLD, 78, 28, 53, color),
      (remainder, FontRole.MEDIUM, 35, 16, 101, rl.Color(255, 255, 255, 242)),
    ):
      size = round(initial_size * scale)
      while size > round(minimum_size * scale) and self.fonts.measure(text, role, size).width > width:
        size -= 2
      measured = self.fonts.measure(text, role, size)
      x = position["x"] + (width - measured.width) / 2
      y = position["y"] + center_y * scale - measured.height / 2
      self.fonts.draw(text, role, size, x + 2, y + 2, rl.Color(0, 0, 0, 170))
      self.fonts.draw(text, role, size, x, y, tint)

  @cached_property
  def status_edge(self) -> StatusEdge:
    return StatusEdge(compact_boost=self.fonts.profile == Profile.COMPACT and self.projection_viewport is None,
                      headless_context=getattr(self.fonts, '_headless_context', False))

  def close(self) -> None:
    self._clear_sticker()
    self.status_edge.close()
    self.quick_select_layer = None
    gui_app.remove_render_prepare(self._corner_cache.prepare)
    self._corner_cache.close()
    gui_app.remove_render_prepare(self.torque_bar.prepare)
    self.torque_bar.close()
    self.navigation.close()
    if now_playing := getattr(self, "now_playing", None):
      now_playing.close()
    if signal := getattr(self, "network_signal", None):
      signal.close()
    if self.fonts.profile == Profile.LARGE:
      if dock := getattr(self, 'dock', None):
        gui_app.remove_render_prepare(dock.prepare)
        dock.close()
      self.unified_speed.close()
      self.steering_wheel.close()
    else:
      self.compact_sidebar.close()
      self.compact_hud.close()
      if self._fade is not None and rl.is_window_ready():
        rl.unload_texture(self._fade)
      self._fade = None
