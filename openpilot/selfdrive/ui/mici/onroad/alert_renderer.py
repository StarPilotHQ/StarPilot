import time
from enum import StrEnum
from typing import NamedTuple
from openpilot.starpilot.ui.raylib import rl
import random
import string
from openpilot.cereal import messaging, log
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.common.filter_simple import BounceFilter, FirstOrderFilter
from openpilot.selfdrive.ui.onroad.alert_renderer import Alert, get_alert
from openpilot.system.ui.lib.application import gui_app, FontWeight, TextAlignment
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel

AlertSize = log.SelfdriveState.AlertSize
AlertStatus = log.SelfdriveState.AlertStatus

ALERT_MARGIN = 24

ALERT_FONT_SMALL = 66 - 50
ALERT_FONT_BIG = 88 - 40

# Constants
ALERT_COLORS = {
  AlertStatus.normal: rl.Color(0, 0, 0, 255),
  AlertStatus.userPrompt: rl.Color(255, 115, 0, 255),
  AlertStatus.critical: rl.Color(255, 0, 21, 255),
}

GUIDANCE_EVENTS = ('preLaneChangeLeft', 'preLaneChangeRight', 'laneChange', 'turnLeft', 'turnRight')

TURN_SIGNAL_BLINK_PERIOD = 1 / (80 / 60)  # Mazda heartbeat turn signal BPM

DEBUG = False


class IconSide(StrEnum):
  left = 'left'
  right = 'right'


class IconLayout(NamedTuple):
  texture: rl.Texture
  side: IconSide
  margin_x: int
  margin_y: int


class AlertLayout(NamedTuple):
  text_rect: rl.Rectangle
  icon: IconLayout | None


# Pre-defined alert instances
ALERT_STARTUP_PENDING = Alert(
  text1="openpilot Unavailable",
  text2="Waiting to start",
  size=AlertSize.mid,
  status=AlertStatus.normal,
)

ALERT_CRITICAL_TIMEOUT = Alert(
  text1="TAKE CONTROL IMMEDIATELY",
  text2="System Unresponsive",
  size=AlertSize.full,
  status=AlertStatus.critical,
)

ALERT_CRITICAL_REBOOT = Alert(
  text1="System Unresponsive",
  text2="Reboot Device",
  size=AlertSize.full,
  status=AlertStatus.critical,
)


class AlertRenderer(Widget):
  background_width: int | None = None
  content_inset = 0

  def __init__(self):
    super().__init__()

    self._alert_text1_label = UnifiedLabel(text="", font_size=ALERT_FONT_BIG, font_weight=FontWeight.DISPLAY, line_height=0.86,
                                           letter_spacing=-0.02)
    self._alert_text2_label = UnifiedLabel(text="", font_size=ALERT_FONT_SMALL, font_weight=FontWeight.ROMAN, line_height=0.86,
                                           letter_spacing=0.025)

    self._prev_alert: Alert | None = None
    self._alert_drive_frame = None
    self._text_gen_time = 0
    self._alert_text2_gen = ''

    # animation filters
    # TODO: use 0.1 but with proper alert height calculation
    self._alert_y_filter = BounceFilter(0, 0.1, 1 / gui_app.target_fps)
    self._alpha_filter = FirstOrderFilter(0, 0.05, 1 / gui_app.target_fps)
    self._fade_time: float | None = None

    self._turn_signal_timer = 0.0
    self._turn_signal_alpha_filter = FirstOrderFilter(0.0, 0.3, 1 / gui_app.target_fps)
    self._last_icon_side: IconSide | None = None

    self._load_icons()

  def _load_icons(self):
    self._txt_turn_signal_left = gui_app.texture('icons_mici/onroad/turn_signal_left.png', 104, 96)
    self._txt_turn_signal_right = gui_app.texture('icons_mici/onroad/turn_signal_left.png', 104, 96, flip_x=True)
    self._txt_blind_spot_left = gui_app.texture('icons_mici/onroad/blind_spot_left.png', 134, 150)
    self._txt_blind_spot_right = gui_app.texture('icons_mici/onroad/blind_spot_left.png', 134, 150, flip_x=True)

  def get_alert(self, sm: messaging.SubMaster) -> Alert | None:
    """Generate the current alert based on selfdrive state."""
    if self._alert_drive_frame != ui_state.started_frame:
      self._alert_drive_frame = ui_state.started_frame
      self._prev_alert = None
      self._fade_time = None
      self._alpha_filter.x = 0

    return get_alert(sm, startup_alert=ALERT_STARTUP_PENDING, timeout_alert=ALERT_CRITICAL_TIMEOUT,
                     reboot_alert=ALERT_CRITICAL_REBOOT)

  def will_render(self) -> tuple[Alert | None, bool]:
    alert = self.get_alert(ui_state.sm)
    return alert or self._prev_alert, alert is None

  def _icon_helper(self, alert: Alert, signal_direction: int | None = None) -> AlertLayout:
    icon_side = None
    txt_icon = None
    icon_margin_x = 20
    icon_margin_y = 18

    # alert_type format is "EventName/eventType" (e.g., "preLaneChangeLeft/warning")
    event_name = alert.alert_type.split('/')[0] if alert.alert_type else ''

    if event_name in ('preLaneChangeLeft', 'turnLeft'):
      icon_side = IconSide.left
      txt_icon = self._txt_turn_signal_left
      icon_margin_x = 2
      icon_margin_y = 5

    elif event_name in ('preLaneChangeRight', 'turnRight'):
      icon_side = IconSide.right
      txt_icon = self._txt_turn_signal_right
      icon_margin_x = 2
      icon_margin_y = 5

    elif event_name == 'laneChange':
      icon_side = (IconSide.left if signal_direction < 0 else IconSide.right) if signal_direction else self._last_icon_side
      txt_icon = self._txt_turn_signal_left if icon_side == 'left' else self._txt_turn_signal_right
      icon_margin_x = 2
      icon_margin_y = 5

    elif event_name == 'laneChangeBlocked':
      if signal_direction is None:
        CS = ui_state.sm['carState']
        signal_direction = -1 if CS.leftBlinker else 1 if CS.rightBlinker else 0
      icon_side = (IconSide.left if signal_direction < 0 else IconSide.right) if signal_direction else self._last_icon_side
      txt_icon = self._txt_blind_spot_left if icon_side == 'left' else self._txt_blind_spot_right
      icon_margin_x = 8
      icon_margin_y = 0

    else:
      self._turn_signal_timer = 0.0

    self._last_icon_side = icon_side

    # create text rect based on icon presence
    text_x = self._rect.x + ALERT_MARGIN
    text_width = self._rect.width - ALERT_MARGIN
    if icon_side == 'left':
      text_x = self._rect.x + self._txt_turn_signal_right.width
      text_width = self._rect.width - ALERT_MARGIN - self._txt_turn_signal_right.width
    elif icon_side == 'right':
      text_x = self._rect.x + ALERT_MARGIN
      text_width = self._rect.width - ALERT_MARGIN - self._txt_turn_signal_right.width

    if self.background_width is not None and event_name in GUIDANCE_EVENTS:
      # Keep the whole message between the driver monitor and the floating rail.
      left_gutter, right_gutter = 104, 32
      icon_margin_x = (left_gutter if icon_side == 'left' else right_gutter) - 20
      icon_margin_y += 20
      arrow_space = self._txt_turn_signal_right.width - 20
      text_width = self._rect.width - left_gutter - right_gutter - arrow_space
      text_x = self._rect.x + left_gutter + (arrow_space if icon_side == 'left' else 0)
    text_rect = rl.Rectangle(
      text_x,
      self._alert_y_filter.x + 6 + self.content_inset,
      text_width,
      self._rect.height - 6 - self.content_inset,
    )
    icon_layout = IconLayout(txt_icon, icon_side, icon_margin_x, icon_margin_y + self.content_inset) if txt_icon is not None and icon_side is not None else None
    return AlertLayout(text_rect, icon_layout)

  def _render(self, rect: rl.Rectangle) -> bool:
    return self.render_alert(rect, self.get_alert(ui_state.sm))

  def render_alert(self, rect: rl.Rectangle, alert: Alert | None, *, signal_direction: int | None = None) -> bool:
    """Render an already selected alert through the normal text/icon lifecycle."""
    self.set_rect(rect)
    if alert is not None:
      self._prev_alert = alert

    # Animate fade and slide in/out
    self._alert_y_filter.update(self._rect.y - 50 if alert is None else self._rect.y)
    now = time.monotonic()
    fade = self._alpha_filter
    elapsed = fade.dt if self._fade_time is None or now < self._fade_time else now - self._fade_time
    self._fade_time = now
    target = 0 if alert is None else 1
    fade.x = target + (fade.x - target) * (1 - fade.alpha) ** (elapsed / fade.dt)

    if alert is None:
      # If still animating out, keep the previous alert
      if self._alpha_filter.x > 0.01 and self._prev_alert is not None:
        alert = self._prev_alert
      else:
        self._prev_alert = None
        self._fade_time = None
        return False

    self._draw_background(alert)

    alert_layout = self._icon_helper(alert, signal_direction)
    self._draw_text(alert, alert_layout)
    self._draw_icons(alert_layout)

    return True

  def _draw_icons(self, alert_layout: AlertLayout) -> None:
    if alert_layout.icon is None:
      return

    now = time.monotonic()
    if now < self._turn_signal_timer or now - self._turn_signal_timer > TURN_SIGNAL_BLINK_PERIOD:
      self._turn_signal_timer = now
    # Preserve the original pulse at the target rate, including when frames drop.
    pulse = self._turn_signal_alpha_filter
    elapsed_frames = (now - self._turn_signal_timer) / pulse.dt
    pulse.x = 255 * 0.2 + (255 * 2 - 255 * 0.2) * (1 - pulse.alpha) ** elapsed_frames

    if alert_layout.icon.side == 'left':
      pos_x = int(self._rect.x + alert_layout.icon.margin_x)
    else:
      pos_x = int(self._rect.x + self._rect.width - alert_layout.icon.margin_x - alert_layout.icon.texture.width)

    if alert_layout.icon.texture not in (self._txt_turn_signal_left, self._txt_turn_signal_right):
      icon_alpha = 255
    else:
      icon_alpha = int(min(self._turn_signal_alpha_filter.x, 255))

    rl.draw_texture_ex(alert_layout.icon.texture, rl.Vector2(pos_x, self._rect.y + alert_layout.icon.margin_y), 0.0, 1.0,
                       rl.Color(255, 255, 255, int(icon_alpha * self._alpha_filter.x)))

  def _draw_background(self, alert: Alert) -> None:
    # draw top gradient for alert text at top
    color = ALERT_COLORS.get(alert.status, ALERT_COLORS[AlertStatus.normal])
    color = rl.Color(color.r, color.g, color.b, int(255 * 0.90 * self._alpha_filter.x))
    translucent_color = rl.Color(color.r, color.g, color.b, int(0 * self._alpha_filter.x))

    small_alert_height = round(self._rect.height * 0.583) # 140px at mici height
    medium_alert_height = round(self._rect.height * 0.833) # 200px at mici height

    # alert_type format is "EventName/eventType" (e.g., "preLaneChangeLeft/warning")
    event_name = alert.alert_type.split('/')[0] if alert.alert_type else ''

    if self.background_width is not None and event_name in GUIDANCE_EVENTS:
      bg_height = medium_alert_height
    elif event_name == 'preLaneChangeLeft':
      bg_height = small_alert_height
    elif event_name == 'preLaneChangeRight':
      bg_height = small_alert_height
    elif event_name == 'laneChange':
      bg_height = small_alert_height
    elif event_name == 'laneChangeBlocked':
      bg_height = medium_alert_height
    else:
      bg_height = int(self._rect.height)

    solid_height = round(bg_height * 0.2)
    width = self.background_width or int(self._rect.width)
    rl.draw_rectangle(int(self._rect.x), int(self._rect.y), width, solid_height, color)
    rl.draw_rectangle_gradient_v(int(self._rect.x), int(self._rect.y + solid_height), width,
                                 int(bg_height - solid_height),
                                 color, translucent_color)

  def _draw_text(self, alert: Alert, alert_layout: AlertLayout) -> None:
    icon_side = alert_layout.icon.side if alert_layout.icon is not None else None

    # TODO: hack
    alert_text1 = alert.text1.lower().replace('calibrating: ', 'calibrating:\n')
    # TODO: there should be a common way to determine font size based on text length to maximize rect
    event = alert.alert_type.partition('/')[0]
    guidance = self.background_width is not None and event in GUIDANCE_EVENTS
    two_lines = guidance and len(alert_text1.split()) == 2
    if two_lines:
      alert_text1 = alert_text1.replace(' ', '\n', 1)
      font_size = 66 if event == "laneChange" else 76
    elif len(alert_text1) <= 12:
      font_size = 92 - 10
    elif len(alert_text1) <= 16:
      font_size = 70
    else:
      font_size = 64 - 10

    if icon_side is not None:
      font_size -= 10

    color = rl.Color(255, 255, 255, int(255 * 0.9 * self._alpha_filter.x))

    text1_y_offset = 11 if font_size >= 70 else 4
    if two_lines:
      text1_y_offset -= round((66 - font_size) * 0.8)
    text_rect1 = rl.Rectangle(
      alert_layout.text_rect.x,
      alert_layout.text_rect.y - text1_y_offset,
      alert_layout.text_rect.width,
      alert_layout.text_rect.height,
    )
    self._alert_text1_label.set_line_height(1.12 * 66 / font_size if two_lines else 0.86)
    self._alert_text1_label.set_text(alert_text1)
    self._alert_text1_label.set_text_color(color)
    self._alert_text1_label.set_font_size(font_size)
    self._alert_text1_label.set_alignment(TextAlignment.LEFT if icon_side != 'left' else TextAlignment.RIGHT)
    self._alert_text1_label.render(text_rect1)

    alert_text2 = alert.text2.lower()

    # randomize chars and length for testing
    if DEBUG:
      if time.monotonic() - self._text_gen_time > 0.5:
        self._alert_text2_gen = ''.join(random.choices(string.ascii_lowercase + ' ', k=random.randint(0, 40)))
        self._text_gen_time = time.monotonic()
      alert_text2 = self._alert_text2_gen or alert_text2

    if alert_text2:
      last_line_h = self._alert_text1_label.rect.y + self._alert_text1_label.get_content_height(int(alert_layout.text_rect.width))
      last_line_h -= 4
      if len(alert_text2) > 24:
        small_font_size = 32
      elif len(alert_text2) > 18:
        small_font_size = 36
      else:
        small_font_size = 40
      # Below the arrow the confirmation can use the rest of the HUD.
      x, width = alert_layout.text_rect.x, alert_layout.text_rect.width
      if guidance and last_line_h >= self._rect.y + 130:
        if icon_side == 'left':
          width += x - self._rect.x - ALERT_MARGIN
          x = self._rect.x + ALERT_MARGIN
        else:
          width = self._rect.x + self._rect.width - ALERT_MARGIN - x
      text_rect2 = rl.Rectangle(x, last_line_h, width, self._rect.y + self._rect.height - last_line_h)
      color = rl.Color(255, 255, 255, int(255 * 0.65 * self._alpha_filter.x))

      self._alert_text2_label.set_text(alert_text2)
      self._alert_text2_label.set_text_color(color)
      self._alert_text2_label.set_font_size(small_font_size)
      self._alert_text2_label.set_alignment(TextAlignment.LEFT if icon_side != 'left' else TextAlignment.RIGHT)
      self._alert_text2_label.render(text_rect2)
