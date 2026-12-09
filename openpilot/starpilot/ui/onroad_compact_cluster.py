"""Full-width Small UI: corner speed, road-sign limit and a steering cluster drawn over the camera."""

import time

from openpilot.starpilot.ui.raylib import rl

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.starpilot.ui import horizon
from openpilot.starpilot.ui.onroad_customization import cluster_box, placement, rgba, widget_size
from openpilot.starpilot.ui.onroad_state import AlertSize, OnroadState, is_lane_change_notice, manual_slc_confirmation, personality_bounds, speed_limit_bounds
from openpilot.starpilot.ui.onroad_widget_style import draw_widget_frame
from openpilot.starpilot.ui.presentation import BitmapFonts, FontRole, Profile
from openpilot.starpilot.ui.speed_limit_widget import SOURCE_LABELS
from openpilot.starpilot.ui.unified_speed_presentation import resolve_unified_speed

SOFT = rl.Color(255, 255, 255, 180)
SET = rl.Color(64, 214, 138, 255)
PLATE = rl.Color(250, 250, 248, 255)
INK = rl.Color(16, 20, 24, 255)
VIENNA_RED = rl.Color(201, 34, 49, 255)
TORQUE_CALM, TORQUE_WARM, TORQUE_LIMIT = (255, 255, 255), (255, 176, 64), (255, 84, 72)
WING = 110
SIDE = (22, 118)
NOTICE = (150, 0, 480, 165)


def torque_color(level: float, alpha: float) -> rl.Color:
  if level < 0.6:
    mix, start, end = 0., TORQUE_CALM, TORQUE_CALM
  elif level < 0.85:
    mix, start, end = (level - 0.6) / 0.25, TORQUE_CALM, TORQUE_WARM
  else:
    mix, start, end = min(1., (level - 0.85) / 0.15), TORQUE_WARM, TORQUE_LIMIT
  return rl.Color(*(round(a + (b - a) * mix) for a, b in zip(start, end, strict=True)), round(235 * alpha))


def cluster_radius(document) -> float:
  return 30 * widget_size(document, "compact", "steering_wheel")[0] / 50


def routine(state: OnroadState) -> bool:
  return state.alert.size == AlertSize.NONE or is_lane_change_notice(state.alert)


class CompactCluster:
  def __init__(self, fonts: BitmapFonts, hud, sidebar):
    self.fonts = fonts
    self.hud = hud
    self.sidebar = sidebar
    self._torque = FirstOrderFilter(0.0, 0.1, 1 / 60)
    self._torque_alpha = FirstOrderFilter(0.0, 0.1, 1 / 60)
    self._torque_frame = None
    self._torque_demand = False
    self._confidence = (rl.BLANK, rl.BLANK)
    self._confidence_fresh = False
    self.pinned = False
    self.overlay = lambda state: None

  def _shadowed(self, text: str, x: float, y: float, height: float, color: rl.Color) -> None:
    horizon.label(text, x + 1, y + 2, height, rl.Color(0, 0, 0, min(150, color.a)))
    horizon.label(text, x, y, height, color)

  def settle(self, state: OnroadState, pinned: bool = False) -> None:
    self.pinned = pinned
    self._torque_frame, self._torque_demand = getattr(state, "torque_drive_frame", None), state.torque_is_demand
    self._torque.x = state.torque_utilization if state.lateral_active else 0.0
    self._torque_alpha.x = 1.0 if state.lateral_active else 0.0

  def backdrop(self, state: OnroadState) -> None:
    self._confidence = self.sidebar.confidence_colors(state)
    self._confidence_fresh = True
    rl.draw_rectangle_gradient_v(0, 0, 536, 90, rl.Color(0, 0, 0, 110), rl.BLANK)
    rl.draw_rectangle_gradient_v(0, 150, 536, 90, rl.BLANK, rl.Color(0, 0, 0, 170))
    if placement(state.customization, "compact", "model_confidence")["enabled"] and state.alert.size == AlertSize.NONE:
      rl.draw_circle_v(rl.Vector2(*self._center(state, "model_confidence")), cluster_radius(state.customization) + 5, rl.Color(0, 0, 0, 150))

  def speed(self, state: OnroadState) -> None:
    if not placement(state.customization, "compact", "max_speed")["enabled"]:
      return
    x, y, _, _ = cluster_box(state.customization, "max_speed")
    value = state.display_speed_mps
    text = "–" if value is None else str(max(0, round(value * (3.6 if state.metric else 2.2369362921))))
    color = rl.Color(*rgba(state.customization, "text", "compact", "max_speed"))
    cruise = str(round(state.cruise_kph if state.metric else state.cruise_kph * 0.621371)) if state.cruise_active and state.cruise_kph is not None else None
    if self._covered(state):
      x, y = SIDE
      height = 28 if text != "–" else 6
      self._shadowed(text, x, y + (28 - height) / 2, height, color)
      if cruise is not None:
        self._shadowed(cruise, x, y + 33, 14, SET)
      return
    height = 46 if text != "–" else 8
    self._shadowed(text, x + 2, y + 2 + (46 - height) / 2, height, color)
    right = x + 2 + horizon.label_width(text, height) + 10
    self._shadowed("KM/H" if state.metric else "MPH", right, y + 2, 9, rl.Color(color.r, color.g, color.b, round(color.a * 180 / 255)))
    if cruise is not None:
      self._shadowed(cruise, right, y + 28, 20, SET)

  def _covered(self, state: OnroadState) -> bool:
    left, top, right, bottom = self._speed_box(state)
    areas = []
    if (card := self.overlay(state)) is not None:
      areas.append((card.x, card.y, card.x + card.width, card.y + card.height))
    if manual_slc_confirmation(Profile.COMPACT, state):
      areas.append(NOTICE)
    return any(a < right and left < c and b < bottom and top < d for a, b, c, d in areas)

  def limit(self, state: OnroadState) -> None:
    from openpilot.starpilot.ui.stop_sign_widget import render_stop_sign
    render_stop_sign(self.fonts, state)
    pulse = self.hud._speed_limit_widget.pulse
    visible = speed_limit_bounds(Profile.COMPACT, state) is not None
    now = state.observed_ns / 1e9 if state.observed_ns else time.monotonic()
    pulse.update(state, now, visible=visible)
    if not visible:
      return
    shown = resolve_unified_speed(state)
    x, y, width, height = cluster_box(state.customization, "speed_limit")
    edge = SET if shown.limit_in_use else pulse.color(INK, now)
    offset_text = shown.offset_text if state.appearance.use_vienna_sign or shown.offset_configured else None
    if state.appearance.use_vienna_sign:
      radius = width / 2
      center = rl.Vector2(x + radius, y + height - radius - 1)
      rl.draw_circle_v(rl.Vector2(center.x + 1, center.y + 2), radius, rl.Color(0, 0, 0, 110))
      rl.draw_circle_v(center, radius, PLATE)
      rl.draw_ring(center, radius - 5, radius, 0, 360, 48, SET if shown.limit_in_use else pulse.color(VIENNA_RED, now))
      self._number(shown.posted_text, center.x, center.y, 2 * radius - 16, 17)
      tag_y = y - 6
    else:
      plate = rl.Rectangle(x, y, width, height)
      rl.draw_rectangle_rounded(rl.Rectangle(x + 1, y + 2, width, height), 0.24, 8, rl.Color(0, 0, 0, 110))
      rl.draw_rectangle_rounded(plate, 0.24, 8, PLATE)
      rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(x + 3, y + 3, width - 6, height - 6), 0.2, 8, 2, edge)
      heading = SOURCE_LABELS.get(shown.source, "SPEED")
      size = 10
      while size > 6 and self.fonts.measure(heading, FontRole.BOLD, size).width > width - 12:
        size -= 1
      left, right = self.fonts.horizontal_ink(heading, FontRole.BOLD, size)
      top, bottom = self.fonts.vertical_ink(heading, FontRole.BOLD, size)
      self.fonts.draw(heading, FontRole.BOLD, size, x + width / 2 - (left + right) / 2, y + 13 - (top + bottom) / 2, INK)
      self._number(shown.posted_text, x + width / 2, y + 34, width - 12, 22)
      tag_y = y - 19
    if offset_text:
      measured = self.fonts.measure(offset_text, FontRole.SEMI_BOLD, 13)
      pill = rl.Rectangle(x + (width - measured.width) / 2 - 6, tag_y, measured.width + 12, 16)
      rl.draw_rectangle_rounded(pill, 1, 8, rl.Color(0, 0, 0, 150))
      self.fonts.draw(offset_text, FontRole.SEMI_BOLD, 13, pill.x + 6, pill.y + (16 - measured.height) / 2, rl.WHITE)

  def _number(self, text: str, cx: float, cy: float, fit: float, height: float) -> None:
    if not text.isdigit():
      size = 20
      measured = self.fonts.measure(text, FontRole.BOLD, size)
      self.fonts.draw(text, FontRole.BOLD, size, cx - measured.width / 2, cy - measured.height / 2, INK)
      return
    height = min(height, height * fit / max(1, horizon.label_width(text, height)))
    horizon.label(text, cx - horizon.label_width(text, height) / 2, cy - height / 2, height, INK)

  def _center(self, state: OnroadState, widget: str) -> tuple[float, float]:
    x, y, width, height = cluster_box(state.customization, widget)
    return x + width / 2, y + height / 2

  def ring(self, state: OnroadState) -> None:
    if not self._confidence_fresh:
      self._confidence = self.sidebar.confidence_colors(state)
    self._confidence_fresh = False
    if not placement(state.customization, "compact", "model_confidence")["enabled"] or state.alert.size != AlertSize.NONE:
      return
    top, bottom = self._confidence
    cx, cy = self._center(state, "model_confidence")
    radius = cluster_radius(state.customization)
    center = rl.Vector2(cx, cy)
    rl.draw_ring(center, radius, radius + 4, 180, 360, 36, top)
    rl.draw_ring(center, radius, radius + 4, 0, 180, 36, bottom)

  def wheel(self, state: OnroadState) -> None:
    x, y, size, _ = cluster_box(state.customization, "steering_wheel")
    inset = size * 0.16
    self.hud.render_steering_wheel(state, bounds=(x + inset, y + inset, size - 2 * inset))

  def torque(self, state: OnroadState) -> None:
    frame = getattr(state, "torque_drive_frame", None)
    if frame != self._torque_frame or state.torque_is_demand != self._torque_demand:
      self._torque.x = self._torque_alpha.x = 0.0
      self._torque_frame, self._torque_demand = frame, state.torque_is_demand
    if not state.lateral_active or not getattr(state, "torque_source_available", True):
      self._torque.x = self._torque_alpha.x = 0.0
      return
    torque = self._torque.update(max(-1.0, min(1.0, state.torque_utilization)))
    alpha = self._torque_alpha.update(1.0)
    if not placement(state.customization, "compact", "torque_bar")["enabled"]:
      return
    cx, cy = self._center(state, "torque_bar")
    gap = cluster_radius(state.customization) + 8
    wing = self._wing(state)
    for side in (-1, 1):
      edge = cx + side * gap
      rl.draw_rectangle_rounded(rl.Rectangle(min(edge, edge + side * wing), cy - 3, wing, 6), 1, 6, rl.Color(255, 255, 255, round(85 * alpha)))
      if torque * side > 0.02:
        reach = abs(torque) * wing
        rl.draw_rectangle_rounded(rl.Rectangle(min(edge, edge + side * reach), cy - 3, reach, 6), 1, 6, torque_color(abs(torque), alpha))

  def _wing(self, state: OnroadState) -> float:
    document = state.customization
    x, y, width, height = cluster_box(document, "torque_bar")
    cx, cy, gap = x + width / 2, y + height / 2, cluster_radius(document) + 8
    if self.pinned:
      return min(WING, width / 2 - gap)
    boxes = []
    if placement(document, "compact", "max_speed")["enabled"]:
      boxes.append(self._speed_box(state))
    if speed_limit_bounds(Profile.COMPACT, state) is not None:
      left, top, wide, tall = cluster_box(document, "speed_limit")
      boxes.append((left, top, left + wide, top + tall))
    if (distance := personality_bounds(Profile.COMPACT, state)) is not None:
      boxes.append(distance)
    low, high = 8., 528.
    for left, top, right, bottom in boxes:
      if top < cy + 6 and bottom > cy - 6:
        if left > cx:
          high = min(high, left - 8)
        elif right < cx:
          low = max(low, right + 8)
    return max(24., min(WING, cx - low - gap, high - cx - gap))

  def _speed_box(self, state: OnroadState) -> tuple[float, float, float, float]:
    x, y, _, _ = cluster_box(state.customization, "max_speed")
    value = state.display_speed_mps
    digits = 2 if value is None else len(str(max(0, round(value * (3.6 if state.metric else 2.2369362921)))))
    right = x + 12 + horizon.label_width("0" * digits, 46)
    cruise = 3 if state.metric else 2
    return x, y, right + max(horizon.label_width("0" * cruise, 20), 26), y + 56

  def mode(self, state: OnroadState) -> None:
    if not placement(state.customization, "compact", "conditional_mode")["enabled"] or not routine(state):
      return
    bounds = rl.Rectangle(*cluster_box(state.customization, "conditional_mode"))
    draw_widget_frame(bounds, state.customization, "compact", "conditional_mode")
    self.sidebar._conditional(bounds, state)
