"""Adapted large StarPilot onroad widgets with supplied observations.

The speed group, current speed and wheel use the reviewed device geometry. See the adjacent UI LICENSE for retained source.
"""

from pathlib import Path
import hashlib
import json
import math

from openpilot.starpilot.ui.raylib import rl

from openpilot.starpilot.ui.large_speed_geometry import (HORIZON_SPEED_X, HORIZON_SPEED_Y, LARGE_SIGN_SCALE, PADDING, cruise_opacity,
                                                         cruise_scale, speed_origin)
from openpilot.starpilot.ui.onroad_customization import offset, placement, rgba, widget_anchor_shift, widget_size
from openpilot.starpilot.ui import horizon
from openpilot.starpilot.ui.onroad_state import (AlertSize, OnroadState, horizon_card, horizon_wheel_center, manual_slc_confirmation,
                                                 slc_action_occludes)
from openpilot.starpilot.ui.onroad_widget_style import draw_control_card, roundness_for
from openpilot.starpilot.ui.presentation import BitmapFonts, FontRole, Profile
from openpilot.starpilot.ui.wheel_feedback import WheelFeedbackFade
from openpilot.starpilot.ui.unified_speed_presentation import resolve_unified_speed
from openpilot.starpilot.ui.speed_limit_widget import (OVERRIDE, SET_STATUS_ROW, SpeedLimitWidget, draw_set_status, draw_text,
                                                       set_speed_status)


ENGAGED = rl.Color(128, 216, 166, 255)
DISENGAGED = rl.Color(145, 155, 149, 255)


def _horizon_speed_geometry(state: OnroadState) -> tuple[bool, float, float]:
  """Return (centered_in_box, box_cx, base_y) for Horizon current speed and paired MAX."""
  x, y = _speed_origin(state)
  if state.horizon_layout:
    dy = y - HORIZON_SPEED_Y
    if state.customization.get('centerSpeedDisplay', False):
      return True, x + (state.viewport_width - 1860) / 2 + 290., dy
    return False, x - HORIZON_SPEED_X, dy
  box_x = x + (state.viewport_width - 1860) / 2
  return True, box_x + 290., y - 30.


def _speed_origin(state: OnroadState) -> tuple[float, float]:
  saved = placement(state.customization, 'large', 'current_speed')
  return speed_origin(state.customization, saved, projection=not state.horizon_layout)


class _SpeedFrame:
  """Scales the speed group's drawing about its widget's top-left corner."""

  def __init__(self, state: OnroadState):
    saved = placement(state.customization, 'large', 'current_speed')
    self.centered, self.box_cx, self.base_y = _horizon_speed_geometry(state)
    origin_x, self.y0 = _speed_origin(state)
    self.x0 = self.box_cx - 290. if self.centered else origin_x
    self.s = cruise_scale(saved)
    self.opacity = cruise_opacity(saved)
    self.ink: list[tuple[float, float, float, float]] = []

  def x(self, value):
    return self.x0 + (value - self.x0) * self.s

  def y(self, value):
    return self.y0 + (value - self.y0) * self.s

  def rect(self, x, y, width, height):
    return self.x(x), self.y(y), width * self.s, height * self.s


def _max_layout(state, shown, frame, *, show_divider=True):
  """Screen rectangles for MAX, its number and divider, scaled by the speed widget."""
  digits = len(str(round((state.display_speed_mps or 0) * (3.6 if state.metric else 2.2369362921)))) if show_divider else 2
  divider = round(frame.box_cx) - 3 if frame.centered else round(frame.box_cx) + 356 + max(0, digits - 2) * 104
  dy = frame.base_y + (23 if frame.centered else 0)
  dash = shown.max_text == '–'
  number_h = 10 if dash else 64
  parts = {
    'divider': frame.rect(divider, 102 + dy, 6, 119) if show_divider else None,
    'label': frame.rect(divider + 32 + horizon.ink_left(shown.max_text, number_h) - horizon.ink_left('MAX', 23), 112 + dy,
                        horizon.label_width('MAX', 23), 23),
    'number': frame.rect(divider + 32, dy + (177 if dash else 150), horizon.label_width(shown.max_text, number_h), number_h),
    'status': (frame.x(divider + 80), frame.y(30 + dy), frame.y(30 + dy + SET_STATUS_ROW * LARGE_SIGN_SCALE)),
  }
  frame.ink.extend(rect for key in ('divider', 'label', 'number') if (rect := parts[key]) is not None)
  return parts


def _draw_horizon_max(fonts, state, shown, text, parts, scale):
  if parts['divider'] is not None:
    x, y, width, height = parts['divider']
    rl.draw_rectangle(round(x), round(y), max(1, round(width)), round(height), rl.Color(255, 255, 255, 167))
  for key, label in (('label', 'MAX'), ('number', shown.max_text)):
    x, y, _, height = parts[key]
    horizon.label(label, x, y, height, text)
  if label := set_speed_status(state, Profile.LARGE, shown):
    center, top, row = parts['status']
    draw_set_status(fonts, label, center, top, OVERRIDE, scale=scale, row=row,
                    max_width=min(108 * LARGE_SIGN_SCALE, 176) * scale, halo=False)


class UnifiedSpeedWidget:
  """The standalone sign and speed-limit sources."""

  def __init__(self, fonts: BitmapFonts):
    self.fonts = fonts
    self.sign = SpeedLimitWidget(fonts, Profile.LARGE)

  def close(self):
    self.sign.close()

  def _draw_sources(self, rect, state, *, scale=1.0):
    """Each enabled source as a small label over its reading; the selected source is highlighted."""
    rows = [row for row in state.speed_limit.source_readings if row.enabled]
    if not rows:
      text = 'No sources enabled' if state.speed_limit.source_readings else 'No speed limit'
      font_size = max(12, round(24 * scale))
      while font_size > 10 and self.fonts.measure(text, FontRole.NORMAL, font_size).width > rect.width - 16 * scale:
        font_size -= 1
      width = self.fonts.measure(text, FontRole.NORMAL, font_size).width
      draw_text(self.fonts, text, FontRole.NORMAL, font_size, rect.x + (rect.width - width) / 2, rect.y + 22 * scale, rl.WHITE)
      return
    observation = state.speed_limit
    active = observation.source if str(observation.kind) == 'valid' and observation.status != 'display_hold' else observation.accepted_source
    labels = {'dashboard': 'Dash', 'map': 'Map', 'vision': 'Vision', 'online': 'Online'}
    pad = (10 if rect.width < 270 * scale else PADDING) * scale
    cell = (rect.width - 2 * pad) / len(rows)
    for index, row in enumerate(rows):
      color = rl.WHITE if row.source == active else rl.Color(170, 179, 174, 255)
      value = str(round(row.speed_mps * (3.6 if state.metric else 2.2369362921))) if row.kind == 'valid' and row.speed_mps is not None else '–'
      box = rl.Rectangle(rect.x + pad + index * cell, rect.y, cell, rect.height)
      label_size = max(10, round(22 * scale))
      while label_size > 9 and self.fonts.measure(labels[row.source], FontRole.NORMAL, label_size).width > cell - 4 * scale:
        label_size -= 1
      val_role = FontRole.MEDIUM if row.source == active else FontRole.NORMAL
      val_size = max(12, round(30 * scale))
      while val_size > 10 and self.fonts.measure(value, val_role, val_size).width > cell - 4 * scale:
        val_size -= 1
      for text, role, font_size, y in ((labels[row.source], FontRole.NORMAL, label_size, rect.y + 10 * scale),
                                       (value, val_role, val_size, rect.y + 36 * scale)):
        width = self.fonts.measure(text, role, font_size).width
        draw_text(self.fonts, text, role, font_size, box.x + (box.width - width) / 2, y, color)

  def _horizon_card(self, state, shown, text):
    """Unified Horizon speed and standalone SLC card (background, sign, and sources)."""
    card = horizon_card(state)
    s = card.scale
    bg_fill = rl.Color(0, 0, 0, round(255 * card.opacity / 100))
    bg_border = rl.Color(255, 255, 255, round(255 * 0.14 * min(1.0, card.opacity / 60.0)))
    bg_divider = rl.Color(255, 255, 255, round(255 * 0.12 * min(1.0, card.opacity / 60.0)))
    if card.visible and card.opacity > 0 and card.rect[3] > 0:
      rect = rl.Rectangle(*card.rect)
      roundness = roundness_for(rect, 22 * s)
      rl.draw_rectangle_rounded(rect, roundness, 16, bg_fill)
      rl.draw_rectangle_rounded_lines_ex(rect, roundness, 16, max(1.0, 1.25 * s), bg_border)
    self.sign.render(state, defer_confirmation=True)
    if card.sources is not None:
      row = rl.Rectangle(*card.sources)
      if card.separate_sources:
        if card.opacity > 0:
          draw_control_card(row, fill=bg_fill, border=bg_border, border_width=max(1.0, 1.25 * s), roundness=roundness_for(row, 18 * s))
        else:
          fill = rl.Color(*rgba(state.customization, 'cardFill', 'large', 'cruise_limits'))
          border = rl.Color(*rgba(state.customization, 'cardBorder', 'large', 'cruise_limits'))
          draw_control_card(row, fill=fill, border=border, border_width=1, roundness=.2)
      elif card.opacity > 0 and card.rect[3] > row.height:
        rl.draw_line_ex(rl.Vector2(row.x, row.y), rl.Vector2(row.x + row.width, row.y), max(1.0, 1.0 * s), bg_divider)
      self._draw_sources(row, state, scale=s)

  def render(self, content: rl.Rectangle, state: OnroadState) -> None:
    shown = resolve_unified_speed(state, confirmation=manual_slc_confirmation(Profile.LARGE, state))
    text = rl.Color(*rgba(state.customization, 'text', 'large', 'cruise_limits'))
    self._horizon_card(state, shown, text)


class CurrentSpeedHud:
  def __init__(self, fonts: BitmapFonts):
    self.fonts = fonts

  def render(self, content: rl.Rectangle, state: OnroadState) -> None:
    pending = manual_slc_confirmation(Profile.LARGE, state)
    shown = resolve_unified_speed(state, confirmation=pending)
    color = rl.Color(*rgba(state.customization, 'text', 'large', 'current_speed'))
    hide_speed = state.customization.get('hideCurrentSpeed') is True
    show_max = (hide_speed or state.customization.get('showMaxSpeed', True)) and state.alert.size != AlertSize.FULL
    if state.horizon_layout and pending:
      speed_position = placement(state.customization, 'large', 'current_speed')
      left = speed_position['x'] + widget_anchor_shift(state.customization, 'current_speed') * (state.viewport_width - 1860)
      top = speed_position['y']
      width, height = widget_size(state.customization, 'large', 'current_speed')
      if slc_action_occludes(Profile.LARGE, state, (left, top, left + width, top + height)):
        return
    frame = _SpeedFrame(state)
    s = frame.s
    max_parts = _max_layout(state, shown, frame, show_divider=not hide_speed) if show_max else None
    speed_mps = state.display_speed_mps
    speed = None if hide_speed or speed_mps is None else str(round(speed_mps * (3.6 if state.metric else 2.2369362921)))
    if speed is not None:
      centered, box_cx, base_y = frame.centered, frame.box_cx, frame.base_y
      top, bottom = self.fonts.vertical_ink('0123456789', FontRole.BOLD, 100)
      size = (13400 if centered else 14500) / max(1, bottom - top)
      left, right = self.fonts.horizontal_ink(speed, FontRole.BOLD, size)
      top, _ = self.fonts.vertical_ink('0123456789', FontRole.BOLD, size)
      if centered and not show_max:
        x = round(box_cx) - (left + right) / 2
        unit_x = round(box_cx) - 139 / 4
      elif centered:
        x = round(box_cx) - 37 - right
        unit_x = x + (left + right) / 2 - 139 / 4
      else:
        x = HORIZON_SPEED_X + box_cx - left
        unit_x = HORIZON_SPEED_X + box_cx + 4
      y = base_y + (113 if centered else 85) - top
      unit_y = base_y + (266 if centered else 252)
      unit = 'KM/H' if state.metric else 'MPH'
      unit_w = horizon.GLYPHS[unit][1] * 22 / horizon.GLYPHS[unit][2]
      x, y, unit_x, unit_y, size = frame.x(x), frame.y(y), frame.x(unit_x), frame.y(unit_y), size * s
      num_t, num_b = self.fonts.vertical_ink(speed, FontRole.BOLD, size)
      left, right = self.fonts.horizontal_ink(speed, FontRole.BOLD, size)
      number_box = (x + left, y + num_t, x + right, y + num_b)
      unit_box = (unit_x, unit_y, unit_x + unit_w * s, unit_y + 22 * s)
      if pending and (slc_action_occludes(Profile.LARGE, state, number_box) or slc_action_occludes(Profile.LARGE, state, unit_box)):
        speed = None
      else:
        frame.ink.extend((left_, top_, right_ - left_, bottom_ - top_) for left_, top_, right_, bottom_ in (number_box, unit_box))
    if frame.opacity > 0 and frame.ink:
      pad = 20 * s
      left = min(r[0] for r in frame.ink) - pad
      top = min(r[1] for r in frame.ink) - pad
      right = max(r[0] + r[2] for r in frame.ink) + pad
      bottom = max(r[1] + r[3] for r in frame.ink) + pad
      rect = rl.Rectangle(left, top, right - left, bottom - top)
      roundness = roundness_for(rect, 22 * s)
      rl.draw_rectangle_rounded(rect, roundness, 16, rl.Color(0, 0, 0, round(255 * frame.opacity / 100)))
      rl.draw_rectangle_rounded_lines_ex(rect, roundness, 16, max(1.0, 1.25 * s),
                                         rl.Color(255, 255, 255, round(255 * 0.14 * min(1.0, frame.opacity / 60.0))))
    if max_parts is not None:
      _draw_horizon_max(self.fonts, state, shown, color, max_parts, s)
    if speed is not None:
      self.fonts.draw(speed, FontRole.BOLD, size, x + 1, y + 2, rl.Color(0, 0, 0, 95))
      self.fonts.draw(speed, FontRole.BOLD, size, x, y, color)
      horizon.label(unit, unit_x, unit_y, 22 * s, color)




class SteeringWheelWidget:
  """Frozen ExpButton shape; clicks are handled by the separate request input."""

  def __init__(self, asset_directory: Path):
    self.asset_directory = asset_directory
    self._texture: rl.Texture | None = None
    self._feedback = WheelFeedbackFade()

  def prepare(self) -> None:
    if self._texture is not None:
      return
    path = self.asset_directory / "icons/chffr_wheel.png"
    entry = json.loads(Path(__file__).with_name("onroad-assets.json").read_text())["files"][0]
    data = path.read_bytes()
    if len(data) != entry["bytes"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
      raise ValueError("Unreviewed steering wheel art")
    image = rl.load_image(str(path))
    try:
      if image.data is None:
        raise RuntimeError("Unable to load steering wheel art")
      rl.image_resize(image, 144, 144)
      texture = rl.load_texture_from_image(image)
      if not texture.id:
        raise RuntimeError("Unable to create steering wheel texture")
      self._texture = texture
    finally:
      if image.data is not None:
        rl.unload_image(image)

  def render(self, content: rl.Rectangle, state: OnroadState) -> None:
    if state.horizon_layout:
      from openpilot.system.ui.lib.application import gui_app
      cx, cy = horizon_wheel_center(state)
      size = widget_size(state.customization, 'large', 'steering_wheel')[0] * 104 / 192
      texture = gui_app.texture('icons_mici/wheel.png')
      color = self._feedback.update(state.wheel_acceleration, state.appearance.wheel_pedal_feedback, state.observed_ns, state.drive_frame)
      rotate = placement(state.customization, 'large', 'steering_wheel').get('rotate', False)
      angle = state.wheel_rotation if rotate and math.isfinite(state.wheel_rotation) else 0.
      rl.draw_texture_pro(texture, rl.Rectangle(0, 0, texture.width, texture.height), rl.Rectangle(cx, cy, size, size),
                          rl.Vector2(size / 2, size / 2), angle, rl.Color(*color, 245))
      return
    if self._texture is None:
      self.prepare()
    dx, dy = offset(state.customization, "large", "steering_wheel")
    x = content.x + content.width - 146 - 96 + dx
    y = content.y + 45 + dy
    size, _ = widget_size(state.customization, "large", "steering_wheel")
    radius = size / 2
    rl.draw_circle(int(x + radius), int(y + radius), radius, rl.Color(*rgba(state.customization, "cardFill", "large", "steering_wheel")))
    border = rl.Color(*rgba(state.customization, "cardBorder", "large", "steering_wheel"))
    if border.a:
      rl.draw_ring(rl.Vector2(x + radius, y + radius), radius - 3, radius, 0, 360, 64, border)
    feedback = self._feedback.update(state.wheel_acceleration, state.appearance.wheel_pedal_feedback, state.observed_ns, state.drive_frame)
    color = rl.Color(*feedback, 255)
    rotation = state.wheel_rotation if placement(state.customization, 'large', 'steering_wheel').get('rotate', False) else 0.0
    rotation = rotation if math.isfinite(rotation) else 0.0
    # Keep the upright draw path identical; rotate only the art around its center.
    destination = rl.Rectangle(x + size / 8, y + size / 8, size * .75, size * .75)
    origin = rl.Vector2(0, 0)
    if rotation:
      destination.x, destination.y = x + radius, y + radius
      origin = rl.Vector2(size * .375, size * .375)
    assert self._texture is not None
    rl.draw_texture_pro(self._texture, rl.Rectangle(0, 0, 144, 144), destination, origin, rotation, color)

  def close(self) -> None:
    if self._texture is not None and rl.is_window_ready():
      rl.unload_texture(self._texture)
    self._texture = None
