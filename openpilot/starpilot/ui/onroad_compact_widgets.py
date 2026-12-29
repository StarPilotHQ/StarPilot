"""Compact onroad HUD and right rail adapted from native StarPilot widgets."""

from functools import lru_cache
import math
import hashlib
import json
import time
from pathlib import Path

import numpy as np

from openpilot.starpilot.ui.raylib import draw_circle_gradient_legacy, rl

from opendbc.car.structs import car
from openpilot.starpilot.conditional_mode.policy import ModeChoice
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.selfdrive.ui.mici.onroad import confidence_colors
from openpilot.starpilot.ui.onroad_customization import placement, rgba, widget_size
from openpilot.starpilot.ui.onroad_state import AlertSize, ObservationKind, OnroadState, is_lane_change_notice, manual_slc_confirmation
from openpilot.starpilot.ui.onroad_curve import controlling as curve_controlling
from openpilot.starpilot.ui.onroad_conditional import reason as conditional_reason, status as conditional_status, stop_active, stop_observed
from openpilot.starpilot.ui.presentation import BitmapFonts, FontRole, Profile
from openpilot.starpilot.ui.onroad_widget_style import draw_widget_frame
from openpilot.starpilot.ui.wheel_feedback import WheelFeedbackFade
from openpilot.starpilot.ui.speed_limit_widget import SpeedLimitWidget
from openpilot.starpilot.ui.moon import draw_moon
from openpilot.starpilot.ui.umbra import menu_theme
from openpilot.starpilot.ui.onroad_conditional import BOOST_COLOR, boost_displayed, draw_boost_arrow
from openpilot.starpilot.ui.onroad_personality import PersonalityWidget


@lru_cache(maxsize=128)
def _line_points(x1: float, y1: float, x2: float, y2: float) -> tuple:
  return rl.Vector2(x1, y1), rl.Vector2(x2, y2)


def _line(x1: float, y1: float, x2: float, y2: float, color: rl.Color, width: float = 3) -> None:
  # The native primitive uses the same active GL transform as the Python API.
  # Keep geometry in logical coordinates and pass the current color every draw.
  rl.draw_line_ex(*_line_points(x1, y1, x2, y2), width, color)


def draw_stop_light_icon(rect: rl.Rectangle) -> None:
  cx, cy = rect.x + rect.width / 2, rect.y + rect.height / 2
  housing = rl.Rectangle(cx - 13, cy - 29, 26, 58)
  rl.draw_rectangle_rounded(housing, 0.32, 8, rl.Color(20, 24, 27, 255))
  rl.draw_rectangle_rounded_lines_ex(housing, 0.32, 8, 2, rl.WHITE)
  for y, fill in ((cy - 18, rl.Color(230, 52, 66, 255)),
                  (cy, rl.Color(69, 54, 30, 255)),
                  (cy + 18, rl.Color(28, 63, 44, 255))):
    rl.draw_circle(int(cx), int(y), 7, rl.Color(7, 12, 16, 255))
    rl.draw_circle(int(cx), int(y), 5, fill)
  rl.draw_circle(int(cx - 2), int(cy - 20), 2, rl.Color(255, 182, 185, 255))


def compact_wheel_warning(state: OnroadState) -> bool:
  alert = state.alert
  if not state.lateral_active or alert.size in (AlertSize.NONE, AlertSize.FULL) or alert.critical:
    return False
  event = alert.alert_type.partition('/')[0]
  if event in ('brakeHold', 'resumeRequired', 'laneChangeBlocked', 'driverDistracted2', 'driverDistracted3',
               'driverUnresponsive1', 'driverUnresponsive2', 'driverUnresponsive3'):
    return False
  return alert.user_prompt or alert.visual_alert == car.CarControl.HUDControl.VisualAlert.steerRequired


class CompactHudRenderer:
  """Transient compact MAX, detached speed-limit sign and native steering wheel."""

  def __init__(self, fonts: BitmapFonts, asset_directory: Path):
    self.fonts = fonts
    self.asset_directory = asset_directory
    self._wheel: rl.Texture | None = None
    self._wheel_highlight: rl.Texture | None = None
    self._feedback = WheelFeedbackFade()
    self._speed_limit_widget = SpeedLimitWidget(fonts, Profile.COMPACT)
    self._set_speed_alpha = FirstOrderFilter(0.0, 0.1, 1 / 60)
    self._wheel_alpha = FirstOrderFilter(0.0, 0.1, 1 / 60)
    self._wheel_y = FirstOrderFilter(0.0, 0.1, 1 / 60)
    self._was_cruise_active = False
    self._last_cruise_display: int | None = None
    self._last_cruise_ns: int | None = None
    self._set_speed_changed_ns: int | None = None
    self._cruise_drive_frame: int | None = None

  def prepare(self) -> None:
    if self._wheel is not None:
      return
    path = self.asset_directory / "icons_mici/wheel.png"
    entry = next(item for item in json.loads(Path(__file__).with_name("onroad-assets.json").read_text())["files"]
                 if item["file"] == "icons_mici/wheel.png")
    data = path.read_bytes()
    if len(data) != entry["bytes"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
      raise ValueError("Unreviewed compact wheel art")
    image = rl.load_image(str(path))
    try:
      if image.data is None:
        raise RuntimeError("Unable to load compact wheel art")
      rl.image_resize(image, 50, 50)
      self._wheel = rl.load_texture_from_image(image)
      if not self._wheel.id:
        raise RuntimeError("Unable to create compact wheel texture")
      rl.image_format(image, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8)
      width, height = image.width, image.height
      mask = np.frombuffer(image.to_bytes(width * height * 4), dtype=np.uint8).reshape(height, width, 4)[:, :, 3]
      y, x = np.ogrid[:height, :width]
      radius = np.hypot(2 * (x + .5) / width - 1, 2 * (y + .5) / height - 1)
      pixels = np.full((height, width, 4), 255, dtype=np.uint8)
      pixels[:, :, 3] = mask * np.clip((1 - radius) * .5, 0, .5)
      overlay = rl.load_texture_from_image(rl.Image(None, width, height, 1, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8))
      if overlay.id:
        rl.update_texture(overlay, pixels)
        rl.set_texture_filter(overlay, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
        self._wheel_highlight = overlay
    finally:
      if image.data is not None:
        rl.unload_image(image)

  def render(self, state: OnroadState) -> None:
    self._speed_limit_sign(state)
    self.render_max_speed(state)
    self.render_steering_wheel(state)

  def render_max_speed(self, state: OnroadState) -> None:
    set_speed_alpha = self._set_speed_opacity(state, (state.observed_ns or time.monotonic_ns()))
    cruise = "–" if state.cruise_kph is None else str(round(state.cruise_kph if state.metric else state.cruise_kph * 0.621371))
    pos = placement(state.customization, "compact", "max_speed")
    mx, my = pos["x"], pos["y"]
    if set_speed_alpha > 0.01 and placement(state.customization, "compact", "max_speed")["enabled"]:
      shadow = rl.Color(0, 0, 0, int(255 / 2 * set_speed_alpha))
      try:
        rl.draw_circle_gradient(rl.Vector2(81 + mx, 81 + my), 81, shadow, rl.BLANK)
      except (RuntimeError, TypeError):
        draw_circle_gradient_legacy(int(81 + mx), int(81 + my), 81, shadow, rl.BLANK)
      if menu_theme.panels:
        menu_theme.panel(rl.Rectangle(mx + 3, my + 3, 140, 154), opacity=.8 * set_speed_alpha)
      red, green, blue, alpha = rgba(state.customization, "text", "compact", "max_speed")
      color = rl.Color(red, green, blue, int(alpha * 0.9 * set_speed_alpha))
      speed_size = 112
      while speed_size > 72 and self.fonts.measure(cruise, FontRole.SET_SPEED, speed_size).width > 128:
        speed_size -= 1
      self.fonts.draw(cruise, FontRole.SET_SPEED, speed_size, 17 + mx, -4 + my, color)
      self.fonts.draw("MAX", FontRole.SEMI_BOLD, 36, 25 + mx, 109 + my, color)

  def render_steering_wheel(self, state: OnroadState) -> None:
    color = self._feedback.wheel_color(state)
    steer_warning = compact_wheel_warning(state)
    if steer_warning:
      color = (255, 115, 0)
    if state.lateral_active:
      wheel_alpha = self._wheel_alpha.update(255 * 0.9)
      wheel_y = self._wheel_y.update(0)
    else:
      self._wheel_alpha.x = 0.0
      self._wheel_y.x = 25.0
      wheel_alpha, wheel_y = 0.0, 25.0
    pos = placement(state.customization, "compact", "steering_wheel")
    if ((state.alert.size == AlertSize.NONE or steer_warning) and wheel_alpha > 1 and
        placement(state.customization, "compact", "steering_wheel")["enabled"]):
      self.prepare()
      assert self._wheel is not None
      size, _ = widget_size(state.customization, "compact", "steering_wheel")
      source = rl.Rectangle(0, 0, 50, 50)
      dest = rl.Rectangle(pos["x"] + size / 2, pos["y"] + size / 2 + wheel_y, size, size)
      origin = rl.Vector2(size / 2, size / 2)
      solid_red = state.appearance.wheel_brake_lights and state.brake_lights and not steer_warning
      rl.draw_texture_pro(self._wheel, source, dest, origin, 0, rl.Color(*color, 255 if solid_red else int(wheel_alpha)))
      highlight = int(wheel_alpha) if steer_warning else 0
      if self._wheel_highlight is not None and highlight:
        rl.draw_texture_pro(self._wheel_highlight, source, dest, origin, 0, rl.Color(255, 255, 255, highlight))

  def close(self) -> None:
    self._speed_limit_widget.close()
    if self._wheel is not None and rl.is_window_ready():
      rl.unload_texture(self._wheel)
    if self._wheel_highlight is not None and rl.is_window_ready():
      rl.unload_texture(self._wheel_highlight)
    self._wheel = self._wheel_highlight = None

  def _set_speed_opacity(self, state: OnroadState, now_ns: int) -> float:
    if state.drive_frame != self._cruise_drive_frame:
      self._set_speed_alpha.x = 0.0
      self._was_cruise_active = False
      self._last_cruise_display = self._last_cruise_ns = self._set_speed_changed_ns = None
      self._cruise_drive_frame = state.drive_frame
    available = state.cruise_active and state.cruise_kph is not None
    if available:
      display = round(state.cruise_kph if state.metric else state.cruise_kph * 0.621371)
      changed = self._last_cruise_display is not None and display != self._last_cruise_display
      just_engaged = not self._was_cruise_active
      if changed or just_engaged:
        self._set_speed_changed_ns = now_ns
      self._was_cruise_active = True
      self._last_cruise_display = display
      self._last_cruise_ns = now_ns
      elapsed = now_ns - self._set_speed_changed_ns if self._set_speed_changed_ns is not None else 0
      persistent = manual_slc_confirmation(Profile.COMPACT, state)
      return self._set_speed_alpha.update(float(persistent or 0 < elapsed < 2_500_000_000))
    if (self._last_cruise_ns is None or now_ns < self._last_cruise_ns or
        now_ns - self._last_cruise_ns > 150_000_000):
      self._set_speed_alpha.x = 0.0
      self._was_cruise_active = False
      self._last_cruise_display = None
      self._last_cruise_ns = None
      self._set_speed_changed_ns = None
    return 0.0

  def _speed_limit_sign(self, state: OnroadState) -> None:
    self._speed_limit_widget.render(state, defer_confirmation=True)


class RailMotion:
  """Operation Redshift. Only the live Small UI moves. Galaxy keeps the expanded editing geometry."""

  def __init__(self):
    self.drive = self.mode = self.personality = self.speed = None
    self.holding = self.open = False
    self.until = self.started = -math.inf
    self.rail = self.pair = self.from_rail = self.from_pair = 64.
    self.floating = False
    self.origin = (467, 15)
    self.last_set = -math.inf

  def update(self, state, mode, cue, now, *, pinned=False):
    pinned = pinned or state.customization.get('autoHideWidgetBar') is False
    self.track(state, mode, cue, now, pinned=pinned)
    self.animate(now, pinned, state.customization.get('reduceMotion'))

  def track(self, state, mode, cue, now, *, pinned=False):
    if self.drive != state.drive_frame:
      floating = self.floating
      self.__init__()
      self.floating = floating
      self.drive = state.drive_frame
    speed = round(state.cruise_kph if state.metric else state.cruise_kph * .621371) if (
      state.cruise_active and state.cruise_kph is not None) else None
    if speed is not None:
      self.last_set = now
    elif now - self.last_set <= .15:
      speed = self.speed  # Same dropout tolerance as the MAX display.
    hold = cue in ('lead', 'stop', 'curve', 'slowdown', 'boost', 'speed', 'turn') or pinned
    if ((speed is not None and speed != self.speed) or (self.mode is not None and mode != self.mode) or
        (self.personality is not None and state.personality != self.personality) or (self.holding and not hold)):
      self.until = now + 5.
    self.mode, self.speed, self.personality, self.holding = mode, speed, state.personality, hold
    show = hold or now < self.until
    if show != self.open:
      self.open, self.started = show, now if show else self.until
      self.from_rail, self.from_pair = self.rail, self.pair

  def animate(self, now, pinned, reduced):
    show = self.open
    elapsed = now - self.started
    if pinned or reduced or elapsed >= (.43 if show else .25):
      self.rail = self.pair = 0. if show else 64.
      self.started = -math.inf
      return
    # The sign and GPU never overshoot. Reverse a partial exit from its last painted position.
    t = min(1., elapsed / .25)
    ease = t*t*(3 - 2*t)
    if show:
      self.pair = self.from_pair * (1 - ease)
      if self.from_rail < 64:
        self.rail = self.from_rail * (1 - ease)
      elif elapsed <= .25:
        self.rail = 64 - 70 * ease
      else:
        t = (elapsed - .25) / .18
        self.rail = -6 * (1 - t*t*(3 - 2*t))
    else:
      self.pair = self.from_pair + (64 - self.from_pair) * ease
      self.rail = self.from_rail + (64 - self.from_rail) * ease

  def personality_target(self, bounds):
    if not self.floating or bounds is None:
      return bounds
    if self.rail >= 54:
      return None
    x, y = self.origin
    x += self.translation()
    return max(0, x), y + 136, min(536, x + 60), min(240, y + 216)

  def translation(self):
    # Tuck behind the nearer edge. Preserve the six-pixel overshoot at any placement.
    x = self.origin[0]
    distance = max(64, x + 60 if x < 238 else 531 - x)
    travel = round(self.rail * distance / 64) if self.rail > 0 else round(self.rail)
    return -travel if x < 238 else travel


def stack_origin(layout):
  top, middle, bottom = layout["model_confidence"], layout["conditional_mode"], layout["following_distance"]
  x, y = top["x"], top["y"]
  if x == middle["x"] == bottom["x"]:
    if x == 476 and (y, middle["y"], bottom["y"]) == (0, 80, 160):
      return 467, 15
    if 0 <= y <= 30 and middle["y"] == y + 65 and bottom["y"] == y + 130:
      return x, y
  return None  # Older individually positioned widgets remain independent until grouped in Galaxy.


class MiciSidebarWidgets:
  """Compact confidence, slowdown and personality rail."""

  slide_x = 0
  stack = None
  tucked = False
  frame_cue: str | None = None

  def __init__(self, fonts: BitmapFonts | None = None):
    self.fonts = fonts
    self.personality = PersonalityWidget(fonts)
    from openpilot.system.ui.lib.application import gui_app
    self._confidence_filter = FirstOrderFilter(-0.5, 0.5, 1 / gui_app.target_fps)
    self._cue = self._cue_start = self._moon = self._curve_texture = self._lead_texture = None
    self._ball_key = self._ball_start = self._ball_bottom = None
    self._ball_texture = self._ball_colors = None
    self._confidence_drive_frame: int | None = None
    self._confidence_stamp_ns: int | None = None

  # Operation Redshift places art independently of the original 60 × 80 touch cells.
  def background(self, state):
    if self.tucked:
      return
    if state.alert.critical or state.alert.size == AlertSize.FULL:
      return
    if not any(placement(state.customization, "compact", k)["enabled"] and (self.stack or placement(state.customization, "compact", k)["x"] == 476)
               for k in ("model_confidence", "conditional_mode", "following_distance")):
      return
    x, top = self.stack or (467, 15)
    x += self.slide_x
    rail = rl.Rectangle(x + 7, top, 46, 210)
    if menu_theme.panels:
      fill = rl.Color(*menu_theme.panels[0], 214)
      divider = rl.Color(*menu_theme.panels[1], 144)
    else:
      fill = rl.Color(6, 10, 18, 186)
      divider = rl.Color(244, 248, 255, 73)
    rl.draw_rectangle_rounded(rail, .92, 14, fill)
    for y in (top + 67, top + 138):
      rl.draw_line(x + 17, y, x + 43, y, divider)

  def render(self, rect: rl.Rectangle, state: OnroadState, *, widget=None, sprite=False) -> None:
    if state.alert.critical or state.alert.size == AlertSize.FULL:
      return
    if self.tucked and not sprite:
      return
    for key, render in (("model_confidence", self._confidence_ball), ("conditional_mode", self._conditional),
                        ("following_distance", self._personality)):
      if widget is not None and key != widget:
        continue
      position = placement(state.customization, "compact", key)
      if not position["enabled"] or (not self.stack and position["x"] < 476 and state.alert.size != AlertSize.NONE and not is_lane_change_notice(state.alert)):
        continue
      bounds = rl.Rectangle(position["x"], position["y"], 60, 80)
      floated = not sprite and rl.is_window_ready() and (self.stack or (position["x"] == 476 and position["y"] in (0, 80, 160)))
      if floated:
        if self.stack:
          x, top = self.stack
          y = top + {"model_confidence": 36, "conditional_mode": 102, "following_distance": 176}[key]
        else:
          x, y = 467, {0: 51, 80: 117, 160: 191}[position["y"]]
        scale = .78 if key == "conditional_mode" and (self.frame_cue or self._cue_name(state)) == "lead" else .89
        rl.rl_push_matrix()
        rl.rl_translatef(x + 30 + self.slide_x, y, 0)
        rl.rl_scalef(scale, scale, 1)
        rl.rl_translatef(-position["x"] - 30, -position["y"] - 40, 0)
      try:
        if key != "following_distance":
          draw_widget_frame(bounds, state.customization, "compact", key)
        render(bounds, state)
      finally:
        if floated:
          rl.rl_pop_matrix()

  def render_personality(self, rect: rl.Rectangle, state: OnroadState) -> None:
    position = placement(state.customization, "compact", "following_distance")
    if not position["enabled"] or (position["x"] < rect.x + rect.width - 60 and state.alert.size != AlertSize.NONE and not is_lane_change_notice(state.alert)):
      return
    bounds = rl.Rectangle(position["x"], position["y"], 60, 80)
    self._personality(bounds, state)

  def _cue_name(self, state: OnroadState) -> str:
    conditional = conditional_status(state)
    experimental = state.experimental_enabled if state.e2e_selected is None else state.e2e_selected
    full_e2e = experimental and state.conditional_configured in (None, ModeChoice.STOCK)
    resting = 'gibbous' if full_e2e else 'chill'
    preview = state.visual_preview
    if state.e2e_slowdown == 'Stopping' or stop_active(state) or stop_observed(state):
      return 'stop'
    elif (preview is not None and preview.curve_curvature is not None and state.alert.size != AlertSize.FULL) or curve_controlling(state):
      return 'curve'
    elif state.e2e_preview_slowdown is not None and state.alert.size != AlertSize.FULL:
      match state.e2e_preview_slowdown:
        case 'Stopping':
          return 'stop'
        case 'Lead vehicle':
          return 'lead'
        case 'Curve':
          return 'curve'
        case _:
          return 'slowdown'
    elif boost_displayed(state):
      return 'boost'
    elif conditional is not None and self.fonts is not None:
      family, _, _ = conditional
      reason = conditional_reason(state)
      icon = {'cem_stop': 'stop', 'cem_lead': 'lead', 'ccm_lead': 'lead',
              'cem_curve': 'curve', 'cem_signal': 'turn',
              'cem_speed': 'speed', 'cem_open_road': 'speed', 'cem_speed_limit': 'speed', 'ccm_speed': 'speed'}.get(reason)
      if family == 'E2E':
        icon = {'Lead vehicle': 'lead', 'Curve': 'curve', 'Slowing': 'slowdown'}.get(state.e2e_slowdown)
      if icon:
        return icon
      elif family in ('CEM', 'E2E'):
        return resting
      else:
        return 'active'
    return resting

  def _conditional(self, center: rl.Rectangle, state: OnroadState) -> None:
    name = self.frame_cue or self._cue_name(state)
    key = name
    if name == 'turn':
      signals = state.border_signals
      key = (name, bool(signals and signals.left_blinker and not signals.right_blinker))
    elif name == 'speed':
      key = (name, state.speed_limit.speed_limit_mps, state.metric)
    if state.alert.size != AlertSize.NONE:
      self._cue_start = None
    elif key != self._cue and self._cue is not None:
      self._cue_start = rl.get_time()
    self._cue = key
    moving = False
    if state.customization.get('reduceMotion'):
      self._cue_start = None
    if self._cue_start is not None:
      t = min(1., (rl.get_time() - self._cue_start) / .36)
      if t >= 1:
        self._cue_start = None
      elif rl.is_window_ready():
        scale = .92 + .08*t*t*(3-2*t)
        x, y = center.x + center.width/2, center.y + center.height/2
        rl.rl_push_matrix()
        rl.rl_translatef(x*(1-scale), y*(1-scale), 0)
        rl.rl_scalef(scale, scale, 1)
        moving = True
    try:
      draw = getattr(self, f'_{name}_icon')
      if name in ('turn', 'speed'):
        draw(center, state)
      elif name == 'active':
        conditional = conditional_status(state)
        if conditional is not None:
          draw(center, conditional[2])
      else:
        draw(center)
    finally:
      if moving:
        rl.rl_pop_matrix()

  def _boost_icon(self, rect: rl.Rectangle) -> None:
    cx, cy = rect.x + rect.width / 2, rect.y + rect.height / 2
    draw_boost_arrow(rl.Rectangle(cx - 13, cy - 21, 26, 26))
    if self.fonts is not None:
      text = self.fonts.measure("BOOST", FontRole.BOLD, 11)
      self.fonts.draw("BOOST", FontRole.BOLD, 11, cx - text.width / 2, cy + 10, BOOST_COLOR)

  def _gibbous_icon(self, rect: rl.Rectangle) -> None:
    if self._moon is None:
      self._moon = rl.load_texture(str(Path(__file__).with_name('assets') / 'waxing_gibbous.png'))
    rl.draw_texture_ex(self._moon, rl.Vector2(int(rect.x + rect.width/2 - 20), int(rect.y + rect.height/2 - 20)), 0., 1., rl.WHITE)

  def close(self):
    if self._ball_texture is not None and rl.is_window_ready():
      rl.unload_texture(self._ball_texture)
    self._ball_texture = self._ball_colors = None
    if self._moon is not None and rl.is_window_ready():
      rl.unload_texture(self._moon)
    self._moon = None
    if self._curve_texture is not None and rl.is_window_ready():
      rl.unload_texture(self._curve_texture)
    self._curve_texture = None
    if self._lead_texture is not None and rl.is_window_ready():
      rl.unload_texture(self._lead_texture)
    self._lead_texture = None

  def _confidence_ball(self, rect: rl.Rectangle, state: OnroadState, *, radius=18, tint=rl.WHITE, seed=False) -> None:
    center_x, center_y = rect.x + rect.width / 2, rect.y + rect.height / 2
    stamp = state.stock_confidence_source_stamp_ns if state.stock_confidence_source_fresh else None
    value = state.model_confidence if stamp is not None else None
    if (value is None or (seed and self._confidence_stamp_ns is None) or state.stock_confidence_drive_frame != self._confidence_drive_frame or
        self._confidence_stamp_ns is not None and stamp is not None and
        (stamp < self._confidence_stamp_ns or stamp - self._confidence_stamp_ns > 200_000_000)):
      if seed:
        self._ball_start = self._ball_key = None
      self._confidence_filter.x = value if seed and value is not None else -0.5
    self._confidence_drive_frame = state.stock_confidence_drive_frame
    self._confidence_stamp_ns = stamp
    engaged = state.model_confidence_engaged or state.lateral_active
    overriding = state.model_confidence_overriding
    target = value if value is not None and (engaged or overriding) else -0.5
    confidence = self._confidence_filter.update(target)
    top, bottom = confidence_colors(confidence, engaged=value is not None and engaged, overriding=value is not None and overriding)
    key = top.r, top.g, top.b
    if value is None or overriding or not engaged or state.alert.size != AlertSize.NONE:
      self._ball_start = None
    elif self._ball_key is not None and key != self._ball_key:
      self._ball_origin = self._ball_bottom
      self._ball_start = rl.get_time()
    self._ball_key = key
    if self._ball_start is not None:
      t = min(1., (rl.get_time() - self._ball_start) / .36)
      if t == 1:
        self._ball_start = None
      else:
        t = t*t*(3-2*t)
        bottom = rl.color_lerp(self._ball_origin, bottom, t)
    self._ball_bottom = bottom
    colors = (top.r, top.g, top.b), (bottom.r, bottom.g, bottom.b)
    if self._ball_texture is None:
      size = 2 * radius
      self._ball_texture = rl.load_texture_from_image(rl.Image(None, size, size, 1, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8))
      if not seed:
        rl.set_texture_filter(self._ball_texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
      self._ball_pixels = np.empty((size, size, 4), dtype=np.uint8)
      axis = np.arange(size) + .5 - radius
      self._ball_pixels[:, :, 3] = np.rint(255 * np.clip(radius + .5 - np.hypot(axis, axis[:, None]), 0, 1))
    if colors != self._ball_colors:
      self._ball_pixels[:, :, :3] = np.linspace(*colors, 2 * radius)[:, None, :]
      rl.update_texture(self._ball_texture, self._ball_pixels)
      self._ball_colors = colors
    rl.draw_texture_ex(self._ball_texture, rl.Vector2(center_x - radius, center_y - radius), 0., 1., tint)

  def _chill_icon(self, rect: rl.Rectangle) -> None:
    draw_moon(rl.Rectangle(rect.x + rect.width / 2 - 21, rect.y + rect.height / 2 - 21, 42, 42))

  def _curve_icon(self, rect: rl.Rectangle) -> None:
    if self._curve_texture is None:
      self._curve_texture = rl.load_texture(str(Path(__file__).with_name('assets') / 'curve_road.png'))
    origin = rl.Vector2(int(rect.x + (rect.width - self._curve_texture.width) / 2),
                        int(rect.y + (rect.height - self._curve_texture.height) / 2))
    rl.draw_texture_ex(self._curve_texture, origin, 0., 1., rl.WHITE)

  def _lead_icon(self, rect: rl.Rectangle) -> None:
    if self._lead_texture is None:
      self._lead_texture = rl.load_texture(str(Path(__file__).with_name('assets') / 'slower_lead.png'))
      rl.set_texture_filter(self._lead_texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
    origin = rl.Vector2(int(rect.x + (rect.width - 60) / 2), int(rect.y + (rect.height - 80) / 2))
    rl.draw_texture_ex(self._lead_texture, origin, 0., 1., rl.WHITE)

  def _slowdown_icon(self, rect: rl.Rectangle) -> None:
    cx, cy = rect.x + rect.width / 2, rect.y + rect.height / 2
    amber = rl.Color(255, 155, 63, 255)
    _line(cx, cy - 13, cx, cy + 13, amber, 4)
    _line(cx - 11, cy + 2, cx, cy + 13, amber, 4)
    _line(cx, cy + 13, cx + 11, cy + 2, amber, 4)
    # Join the square stroke caps at the outer point.
    rl.draw_triangle(rl.Vector2(cx - 3.53, cy + 12.3), rl.Vector2(cx, cy + 15.83),
                     rl.Vector2(cx + 3.53, cy + 12.3), amber)

  def _stop_icon(self, rect: rl.Rectangle) -> None:
    draw_stop_light_icon(rect)

  def _turn_icon(self, rect: rl.Rectangle, state: OnroadState) -> None:
    cx, cy = rect.x + rect.width / 2, rect.y + rect.height / 2
    signals = state.border_signals
    direction = -1 if signals is not None and signals.left_blinker and not signals.right_blinker else 1
    blue = rl.Color(112, 192, 216, 255)
    points = ((cx - direction * 10, cy + 25), (cx - direction * 13, cy + 6),
              (cx - direction * 4, cy - 8), (cx + direction * 18, cy - 20))
    for start, end in zip(points, points[1:], strict=False):
      _line(*start, *end, blue, 4)
    tip = (cx + direction * 24, cy - 26)
    base1 = rl.Vector2(cx + direction * 4, cy - 24)
    base2 = rl.Vector2(cx + direction * 19, cy - 7)
    rl.draw_triangle(rl.Vector2(*tip), base2 if direction > 0 else base1,
                     base1 if direction > 0 else base2, blue)

  def _speed_icon(self, rect: rl.Rectangle, state: OnroadState) -> None:
    fonts = self.fonts
    if fonts is None:
      return
    cx, cy = rect.x + rect.width / 2, rect.y + rect.height / 2
    blue = rl.Color(112, 192, 216, 255)
    radius = rect.width / 3
    rl.draw_circle(int(cx), int(cy), radius, rl.WHITE)
    rl.draw_ring(rl.Vector2(cx, cy), radius * .85, radius, 0, 360, 48, blue)
    observation = state.speed_limit
    value = str(round(observation.speed_limit_mps * (3.6 if state.metric else 2.2369362921))) if \
      observation.kind == ObservationKind.VALID and observation.speed_limit_mps is not None else 'S'
    size = round((19 if len(value) <= 2 else 16) * radius / 20)
    measured = fonts.measure(value, FontRole.BOLD, size)
    fonts.draw(value, FontRole.BOLD, size, cx - measured.width / 2, cy - measured.height / 2, rl.BLACK)

  def _active_icon(self, rect: rl.Rectangle, color: rl.Color) -> None:
    fonts = self.fonts
    if fonts is None:
      return
    cx, cy = rect.x + rect.width / 2, rect.y + rect.height / 2
    radius = rect.width / 3
    size = round(radius * 1.1)
    rl.draw_ring(rl.Vector2(cx, cy), radius * .85, radius, 0, 360, 48, color)
    measured = fonts.measure('E', FontRole.BOLD, size)
    fonts.draw('E', FontRole.BOLD, size, cx - measured.width / 2, cy - measured.height / 2, color)

  def _personality(self, _rect: rl.Rectangle, state: OnroadState) -> None:
    self.personality.render(state)
