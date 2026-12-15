import math
from openpilot.starpilot.ui.raylib import rl
from typing import TYPE_CHECKING, Union
from enum import Enum
from collections.abc import Callable
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets.scroller import DO_ZOOM
from openpilot.system.ui.lib.application import gui_app, FontWeight, MousePos, TextAlignment, TextAlignmentVertical, FONT_SCALE
from openpilot.common.filter_simple import BounceFilter
from openpilot.starpilot.ui import board

if TYPE_CHECKING:
  from openpilot.common.params import Params
else:
  try:
    from openpilot.common.params import Params
  except (ImportError, OSError):
    Params = None

COMPLICATION_SIZE    = 36
LABEL_COLOR          = rl.Color(255, 255, 255, int(255 * 0.9))
COMPLICATION_GREY    = rl.Color(0xAA, 0xAA, 0xAA, 255)
PRESSED_SCALE = 1.15 if DO_ZOOM else 1.07
BOARD_LABEL_SIZE = 36
BOARD_LABEL_MIN = 24
BOARD_VALUE_SIZE = 24
BOARD_ICON_SIZE = 36


class ScrollState(Enum):
  PRE_SCROLL = 0
  SCROLLING = 1
  POST_SCROLL = 2


class BaseButton(Widget):
  BOARD = True

  def __init__(self, description: str, title: str, icon: Union[rl.Texture, None] = None):
    super().__init__()
    self._shake_start: float | None = None
    self._board = False
    self._legacy_size: tuple[float, float] | None = None
    if description:
      # Dialogs also use buttons; import lazily to avoid a circular import.
      from openpilot.selfdrive.ui.mici.widgets.dialog import SettingDescriptionDialog
      self.set_long_press_callback(lambda: gui_app.push_widget(SettingDescriptionDialog(title, description, icon)))
    else:
      self.set_long_press_callback(self.trigger_shake)

  def trigger_shake(self):
    self._shake_start = rl.get_time()

  @property
  def _shake_offset(self) -> float:
    SHAKE_DURATION = 0.5
    SHAKE_AMPLITUDE = 24.0
    SHAKE_FREQUENCY = 32.0
    if self._shake_start is None:
      return 0.0
    t = rl.get_time() - self._shake_start
    if t > SHAKE_DURATION:
      return 0.0
    decay = 1.0 - t / SHAKE_DURATION
    return decay * SHAKE_AMPLITUDE * math.sin(t * SHAKE_FREQUENCY)

  def set_position(self, x: float, y: float) -> None:
    super().set_position(x + self._shake_offset, y)

  def _board_size(self) -> tuple[float, float]:
    return board.TILE_WIDTH, board.ROW

  def _board_changed(self) -> None:
    pass

  def sync_board(self, active: bool) -> None:
    active = active and self.BOARD
    if active != self._board:
      self._board = active
      if active:
        self._legacy_size = (self._rect.width, self._rect.height)
      self._board_changed()
    if active:
      size = self._board_size()
    elif self._legacy_size is not None:
      size, self._legacy_size = self._legacy_size, None
    else:
      return
    if (self._rect.width, self._rect.height) != size:
      self.set_rect(rl.Rectangle(self._rect.x, self._rect.y, size[0], size[1]))

  def _draw_board_icon(self, icon: rl.Texture, cx: float, cy: float, size: float, color: rl.Color, rotation: float = 0) -> None:
    scale = min(1.0, size / max(icon.width, icon.height, 1))
    width, height = icon.width * scale, icon.height * scale
    rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height), rl.Rectangle(cx, cy, width, height),
                        rl.Vector2(width / 2, height / 2), rotation, color)

class BigCircleButton(BaseButton):
  def __init__(self, icon: rl.Texture, red: bool = False, icon_offset: tuple[int, int] = (0, 0),
               *, description: str = "",
               description_icon: Union[rl.Texture, None] = None, title: str = ""):
    super().__init__(description, title, description_icon or icon)
    self._red = red
    self._icon_offset = icon_offset

    # State
    self.set_rect(rl.Rectangle(0, 0, 180, 180))
    self._scale_filter = BounceFilter(1.0, 0.1, 1 / gui_app.target_fps)
    self._click_delay = 0.075

    # Icons
    self._txt_icon = icon
    self._txt_btn_disabled_bg = gui_app.texture("icons_mici/buttons/button_circle_disabled.png", 180, 180)

    self._txt_btn_bg = gui_app.texture("icons_mici/buttons/button_circle.png", 180, 180)
    self._txt_btn_pressed_bg = gui_app.texture("icons_mici/buttons/button_circle_pressed.png", 180, 180)

    self._txt_btn_red_bg = gui_app.texture("icons_mici/buttons/button_circle_red.png", 180, 180)
    self._txt_btn_red_pressed_bg = gui_app.texture("icons_mici/buttons/button_circle_red_pressed.png", 180, 180)

  def _draw_content(self, btn_y: float):
    # draw icon
    icon_color = rl.Color(255, 255, 255, int(255 * 0.9)) if self.enabled else rl.Color(255, 255, 255, int(255 * 0.35))
    rl.draw_texture_ex(self._txt_icon, rl.Vector2(self._rect.x + (self._rect.width - self._txt_icon.width) / 2 + self._icon_offset[0],
                                        btn_y + (self._rect.height - self._txt_icon.height) / 2 + self._icon_offset[1]), 0, 1.0, icon_color)

  def _board_size(self) -> tuple[float, float]:
    return board.ROW, board.ROW

  def _draw_board_content(self) -> None:
    color = board.TEXT if self.enabled else board.TEXT_DIM
    self._draw_board_icon(self._txt_icon, self._rect.x + self._rect.width / 2, self._rect.y + self._rect.height / 2, 62, color)

  def _render(self, _):
    if self._board:
      pressed = self.is_pressed and self.enabled
      center = rl.Vector2(self._rect.x + self._rect.width / 2, self._rect.y + self._rect.height / 2)
      if self._red:
        rl.draw_circle_v(center, self._rect.width / 2, board.RED_PRESSED if pressed else board.RED)
      else:
        board.glow(self._rect.x, self._rect.y, self._rect.width, self._rect.height, self._rect.width / 2,
                   board.EDGE_DISABLED if not self.enabled else board.EDGE_PRESSED if pressed else board.EDGE)
      self._draw_board_content()
      return

    # draw background
    txt_bg = self._txt_btn_bg if not self._red else self._txt_btn_red_bg
    if not self.enabled:
      txt_bg = self._txt_btn_disabled_bg
    elif self.is_pressed:
      txt_bg = self._txt_btn_pressed_bg if not self._red else self._txt_btn_red_pressed_bg

    scale = self._scale_filter.update(PRESSED_SCALE if self.is_pressed else 1.0)
    btn_x = self._rect.x + (self._rect.width * (1 - scale)) / 2
    btn_y = self._rect.y + (self._rect.height * (1 - scale)) / 2
    rl.draw_texture_ex(txt_bg, rl.Vector2(btn_x, btn_y), 0, scale, rl.WHITE)

    self._draw_content(btn_y)


class BigCircleToggle(BigCircleButton):
  def __init__(self, icon: rl.Texture, toggle_callback: Callable | None = None, icon_offset: tuple[int, int] = (0, 0),
               *, description: str = "", description_icon: Union[rl.Texture, None] = None, title: str = ""):
    super().__init__(icon, False, icon_offset=icon_offset, description=description, description_icon=description_icon, title=title)
    self._toggle_callback = toggle_callback

    # State
    self._checked = False

    # Icons
    self._txt_toggle_enabled = gui_app.texture("icons_mici/buttons/toggle_dot_enabled.png", 66, 66)
    self._txt_toggle_disabled = gui_app.texture("icons_mici/buttons/toggle_dot_disabled.png", 66, 66)

  def set_checked(self, checked: bool):
    self._checked = checked

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)

    self._checked = not self._checked
    if self._toggle_callback:
      self._toggle_callback(self._checked)

  def _draw_board_content(self) -> None:
    super()._draw_board_content()
    rl.draw_circle_v(rl.Vector2(self._rect.x + self._rect.width / 2, self._rect.y + 12), 8,
                     board.ON if self._checked else board.TRACK)

  def _draw_content(self, btn_y: float):
    super()._draw_content(btn_y)

    # draw status icon
    rl.draw_texture_ex(self._txt_toggle_enabled if self._checked else self._txt_toggle_disabled,
                       rl.Vector2(self._rect.x + (self._rect.width - self._txt_toggle_enabled.width) / 2, btn_y + 5),
                       0, 1.0, rl.WHITE)


class BigButton(BaseButton):
  deck_valid: Callable[[], bool] | None
  umbra_bt_status: str
  umbra_bt_role: str

  LABEL_HORIZONTAL_PADDING = 40
  LABEL_VERTICAL_PADDING = 23  # visually matches 30 in figma

  """A lightweight stand-in for the Qt BigButton, drawn & updated each frame."""

  def __init__(self, text: str, value: str = "", icon: Union[rl.Texture, None] = None, scroll: bool = False,
               *, description: str = "",
               description_icon: Union[rl.Texture, None] = None):
    super().__init__(description, text, description_icon or icon or None)
    self.set_rect(rl.Rectangle(0, 0, 402, 180))
    self.text = text
    self.value = value
    self._txt_icon = icon
    self._scroll = scroll

    self._scale_filter = BounceFilter(1.0, 0.1, 1 / gui_app.target_fps)
    self._click_delay = 0.075
    self._grow_animation_until: float | None = None

    self._rotate_icon_t: float | None = None

    self._label = UnifiedLabel(text, font_size=self._get_label_font_size(), font_weight=FontWeight.BOLD,
                               text_color=LABEL_COLOR, alignment_vertical=TextAlignmentVertical.BOTTOM, scroll=scroll,
                               line_height=0.9)
    self._sub_label = UnifiedLabel(value, font_size=COMPLICATION_SIZE, font_weight=FontWeight.ROMAN,
                                   text_color=COMPLICATION_GREY, alignment_vertical=TextAlignmentVertical.BOTTOM)
    self._update_label_layout()

    self._load_images()

  def set_icon(self, icon: Union[rl.Texture, None]):
    self._txt_icon = icon

  def set_rotate_icon(self, rotate: bool):
    if rotate and self._rotate_icon_t is not None:
      return
    self._rotate_icon_t = rl.get_time() if rotate else None

  def _load_images(self):
    self._txt_default_bg = gui_app.texture("icons_mici/buttons/button_rectangle.png", 402, 180)
    self._txt_pressed_bg = gui_app.texture("icons_mici/buttons/button_rectangle_pressed.png", 402, 180)
    self._txt_disabled_bg = gui_app.texture("icons_mici/buttons/button_rectangle_disabled.png", 402, 180)

  def set_touch_valid_callback(self, touch_callback: Callable[[], bool]) -> None:
    super().set_touch_valid_callback(lambda: touch_callback() and self._grow_animation_until is None)

  def _title_width_hint(self) -> int:
    # A value moves the title to the top, where it shares space with the icon
    icon_size = self._txt_icon.width if self._txt_icon and self.value else 0
    return int(self._rect.width - self.LABEL_HORIZONTAL_PADDING * 2 - icon_size)

  def _subtitle_width_hint(self) -> int:
    # Bottom aligned, so it sits below the icon
    return int(self._rect.width - self.LABEL_HORIZONTAL_PADDING * 2)

  def _get_label_font_size(self):
    if len(self.text) <= 18:
      return 48
    else:
      return 42

  def _board_changed(self) -> None:
    self._sub_label.set_font_size(BOARD_VALUE_SIZE if self._board else COMPLICATION_SIZE)
    self._update_label_layout()

  def _update_label_layout(self):
    if self._board:
      self._label.set_font_size(BOARD_LABEL_SIZE)
      self._label.set_alignment_vertical(TextAlignmentVertical.TOP)
      return
    self._label.set_font_size(self._get_label_font_size())
    if self.value:
      self._label.set_alignment_vertical(TextAlignmentVertical.TOP)
    else:
      self._label.set_alignment_vertical(TextAlignmentVertical.BOTTOM)

  def set_text(self, text: str):
    self.text = text
    self._label.set_text(text)
    self._update_label_layout()

  def set_value(self, value: str):
    self.value = value
    self._sub_label.set_text(value)
    self._update_label_layout()

  def get_value(self) -> str:
    return self.value

  def get_text(self):
    return self.text

  def trigger_grow_animation(self, duration: float = 0.65):
    self._grow_animation_until = rl.get_time() + duration

  def _handle_background(self) -> tuple[rl.Texture, float, float, float]:
    if self._grow_animation_until is not None:
      if rl.get_time() >= self._grow_animation_until:
        self._grow_animation_until = None

    # draw _txt_default_bg
    txt_bg = self._txt_default_bg
    if not self.enabled:
      txt_bg = self._txt_disabled_bg
    elif self.is_pressed:
      txt_bg = self._txt_pressed_bg

    scale = self._scale_filter.update(PRESSED_SCALE if self.is_pressed or self._grow_animation_until is not None else 1.0)
    btn_x = self._rect.x + (self._rect.width * (1 - scale)) / 2
    btn_y = self._rect.y + (self._rect.height * (1 - scale)) / 2
    return txt_bg, btn_x, btn_y, scale

  def _draw_subtitle(self, rect: rl.Rectangle):
    self._sub_label.render(rect)

  def _draw_content(self, btn_y: float):
    # LABEL ------------------------------------------------------------------
    label_x = self._rect.x + self.LABEL_HORIZONTAL_PADDING

    label_color = LABEL_COLOR if self.enabled else rl.Color(255, 255, 255, int(255 * 0.35))
    self._label.set_color(label_color)
    label_rect = rl.Rectangle(label_x, btn_y + self.LABEL_VERTICAL_PADDING, self._title_width_hint(),
                              self._rect.height - self.LABEL_VERTICAL_PADDING * 2)
    gap = 4 if self.text and self.value else 0
    if self.text and self.value:
      label_rect.height -= self._sub_label.font_size * FONT_SCALE + gap
      while self._label.font_size > 32 and self._label.get_content_height(int(label_rect.width)) > label_rect.height:
        self._label.set_font_size(max(32, self._label.font_size - 6))
    self._label.render(label_rect)

    if self.value:
      label_y = label_rect.y + min(label_rect.height, self._label.get_content_height(int(label_rect.width))) + gap
      sub_label_height = btn_y + self._rect.height - self.LABEL_VERTICAL_PADDING - label_y
      sub_label_rect = rl.Rectangle(label_x, label_y, self._subtitle_width_hint(), sub_label_height)
      self._draw_subtitle(sub_label_rect)

    # ICON -------------------------------------------------------------------
    if self._txt_icon:
      rotation = 0
      if self._rotate_icon_t is not None:
        rotation = (rl.get_time() - self._rotate_icon_t) * 180

      # draw top right with 30px padding
      x = self._rect.x + self._rect.width - 30 - self._txt_icon.width / 2
      y = btn_y + 30 + self._txt_icon.height / 2
      source_rec = rl.Rectangle(0, 0, self._txt_icon.width, self._txt_icon.height)
      dest_rec = rl.Rectangle(x, y, self._txt_icon.width, self._txt_icon.height)
      origin = rl.Vector2(self._txt_icon.width / 2, self._txt_icon.height / 2)
      rl.draw_texture_pro(self._txt_icon, source_rec, dest_rec, origin, rotation, rl.Color(255, 255, 255, int(255 * 0.9)))

  BOARD_PADDING = 14

  def _board_accessory_width(self) -> float:
    return 0

  def _draw_board_accessory(self) -> None:
    pass

  def _draw_board_content(self) -> None:
    rect, pad = self._rect, self.BOARD_PADDING
    icon_width = 0.0
    if self._txt_icon:
      rotation = (rl.get_time() - self._rotate_icon_t) * 180 if self._rotate_icon_t is not None else 0
      scale = min(1.0, BOARD_ICON_SIZE / max(self._txt_icon.width, self._txt_icon.height, 1))
      icon_width = self._txt_icon.width * scale + 8
      self._draw_board_icon(self._txt_icon, rect.x + rect.width - pad - (icon_width - 8) / 2, rect.y + 12 + BOARD_ICON_SIZE / 2,
                            BOARD_ICON_SIZE, board.TEXT if self.enabled else board.TEXT_DIM, rotation)
    self._label.set_color(board.TEXT if self.enabled else board.TEXT_DIM)
    accessory = self._board_accessory_width()
    value_height = self._sub_label.font_size * FONT_SCALE if self.value else 0
    self._label.set_alignment_vertical(TextAlignmentVertical.TOP if self.value else TextAlignmentVertical.MIDDLE)
    label_rect = rl.Rectangle(rect.x + pad, rect.y + 6, rect.width - pad * 2 - max(icon_width, 0 if self.value else accessory),
                              rect.height - 12 - value_height)
    font = gui_app.font(FontWeight.BOLD)
    words = self._label.text.split()
    while self._label.font_size > BOARD_LABEL_MIN and (
      self._label.get_content_height(int(label_rect.width)) > label_rect.height or
      max((measure_text_cached(font, word, self._label.font_size).x for word in words), default=0) > label_rect.width):
      self._label.set_font_size(self._label.font_size - 2)
    self._label.render(label_rect)
    if self.value:
      top = label_rect.y + min(label_rect.height, self._label.get_content_height(int(label_rect.width)))
      self._draw_subtitle(rl.Rectangle(rect.x + pad, top, rect.width - pad * 2 - accessory, rect.y + rect.height - 8 - top))
    self._draw_board_accessory()

  def _board_info(self) -> bool:
    return False

  def _render_board(self) -> None:
    self._handle_background()
    board.tile(self._rect, pressed=self.is_pressed or self._grow_animation_until is not None, available=self.enabled,
               info=self._board_info())
    self._draw_board_content()

  def _render(self, _):
    if self._board:
      self._render_board()
      return

    txt_bg, btn_x, btn_y, scale = self._handle_background()

    if self._scroll:
      # draw black background since images are transparent
      scaled_rect = rl.Rectangle(btn_x, btn_y, self._rect.width * scale, self._rect.height * scale)
      rl.draw_rectangle_rounded(scaled_rect, 0.4, 7, rl.Color(0, 0, 0, int(255 * 0.5)))

      self._draw_content(btn_y)
      rl.draw_texture_ex(txt_bg, rl.Vector2(btn_x, btn_y), 0, scale, rl.WHITE)
    else:
      rl.draw_texture_ex(txt_bg, rl.Vector2(btn_x, btn_y), 0, scale, rl.WHITE)
      self._draw_content(btn_y)


class BigToggle(BigButton):
  def __init__(self, text: str, value: str = "", initial_state: bool = False, toggle_callback: Callable | None = None,
               *, description: str = "",
               description_icon: Union[rl.Texture, None] = None):
    super().__init__(text, value, None, description=description, description_icon=description_icon)
    self._checked = initial_state
    self._toggle_callback = toggle_callback

  def _load_images(self):
    super()._load_images()
    self._txt_enabled_toggle = gui_app.texture("icons_mici/buttons/toggle_pill_enabled.png", 84, 66)
    self._txt_disabled_toggle = gui_app.texture("icons_mici/buttons/toggle_pill_disabled.png", 84, 66)

  def set_checked(self, checked: bool):
    self._checked = checked

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)
    self._checked = not self._checked
    if self._toggle_callback:
      self._toggle_callback(self._checked)

  def _draw_pill(self, x: float, y: float, checked: bool):
    # draw toggle icon top right
    if checked:
      rl.draw_texture_ex(self._txt_enabled_toggle, rl.Vector2(x, y), 0, 1.0, rl.WHITE)
    else:
      rl.draw_texture_ex(self._txt_disabled_toggle, rl.Vector2(x, y), 0, 1.0, rl.WHITE)

  def _draw_content(self, btn_y: float):
    super()._draw_content(btn_y)

    x = self._rect.x + self._rect.width - self._txt_enabled_toggle.width
    y = btn_y
    self._draw_pill(x, y, self._checked)

  def _board_accessory_width(self) -> float:
    return 78

  def _draw_board_accessory(self) -> None:
    y = self._rect.y + (self._rect.height - 46 if self.value else (self._rect.height - 36) / 2)
    board.switch(self._rect.x + self._rect.width - self.BOARD_PADDING - 68, y, self._checked, available=self.enabled)


class BigMultiToggle(BigToggle):
  def __init__(self, text: str, options: list[str], toggle_callback: Callable | None = None,
               select_callback: Callable | None = None, *, description: str = "", description_icon: Union[rl.Texture, None] = None):
    super().__init__(text, "", toggle_callback=toggle_callback, description=description, description_icon=description_icon)
    assert len(options) > 0
    self._options = options
    self._select_callback = select_callback

    self.set_value(self._options[0])

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)
    cur_idx = self._options.index(self.value)
    new_idx = (cur_idx + 1) % len(self._options)
    self.set_value(self._options[new_idx])
    if self._select_callback:
      self._select_callback(self.value)

  def _draw_content(self, btn_y: float):
    # don't draw pill from BigToggle
    BigButton._draw_content(self, btn_y)

    checked_idx = self._options.index(self.value)

    x = self._rect.x + self._rect.width - self._txt_enabled_toggle.width
    y = btn_y

    for i in range(len(self._options)):
      self._draw_pill(x, y, checked_idx == i)
      y += 35

  def _board_accessory_width(self) -> float:
    return len(self._options) * 20 + 4

  def _draw_board_accessory(self) -> None:
    board.dots(self._rect.x + self._rect.width - self.BOARD_PADDING - 7, self._rect.y + self._rect.height - 24,
               len(self._options), self._options.index(self.value))


class GreyBigButton(BigButton):
  """Users should manage newlines with this class themselves"""

  LABEL_HORIZONTAL_PADDING = 30

  def __init__(self, *args, underline: str | None = None, **kwargs):
    super().__init__(*args, **kwargs)
    self.set_touch_valid_callback(lambda: False)
    self._sub_label.set_underline(underline)

    self._rect.width = 476

    self._label.set_font_size(36)
    self._label.set_font_weight(FontWeight.BOLD)
    self._label.set_line_height(1.0)

    self._sub_label.set_font_size(36)
    self._sub_label.set_text_color(rl.Color(255, 255, 255, int(255 * 0.9)))
    self._sub_label.set_font_weight(FontWeight.DISPLAY_REGULAR)
    self._sub_label.set_alignment_vertical(TextAlignmentVertical.MIDDLE if not self._label.text else
                                           TextAlignmentVertical.BOTTOM)
    self._sub_label.set_line_height(0.95)

  @property
  def LABEL_VERTICAL_PADDING(self):
    return BigButton.LABEL_VERTICAL_PADDING if self._label.text else 18

  def _get_label_font_size(self):
    return 36

  def _subtitle_width_hint(self) -> int:
    # without a title, keep the text clear of the corner icon
    if self._txt_icon and not self._label.text:
      return int(super()._subtitle_width_hint() - self._txt_icon.width - 10)
    return super()._subtitle_width_hint()

  def _board_changed(self) -> None:
    self._label.set_font_size(28 if self._board else 36)
    self._sub_label.set_font_size(24 if self._board else 36)
    self._label.set_alignment_vertical(TextAlignmentVertical.TOP if self._board or self.value else TextAlignmentVertical.BOTTOM)
    self._sub_label.set_alignment_vertical(TextAlignmentVertical.TOP if self._board else
                                           TextAlignmentVertical.MIDDLE if not self._label.text else TextAlignmentVertical.BOTTOM)
    self._board_fit = None

  def _update_label_layout(self):
    if not self._board:
      super()._update_label_layout()

  def _board_heights(self, width: float) -> tuple[float, float]:
    inner = int(width - self.BOARD_PADDING * 2)
    return (self._label.get_content_height(inner) if self._label.text else 0.0,
            self._sub_label.get_content_height(inner) if self.value else 0.0)

  def _board_size(self) -> tuple[float, float]:
    key = (self._label.text, self.value, self._txt_icon is not None)
    if getattr(self, "_board_fit", None) is None or self._board_fit[0] != key:
      size = (float(board.TILE_WIDTH), float(board.ROW))
      for size in ((board.TILE_WIDTH, board.ROW), (board.TILE_WIDTH, board.TALL), (340, board.TALL), (430, board.TALL), (516, board.TALL)):
        if sum(self._board_heights(size[0])) + 22 + (BOARD_ICON_SIZE if self._txt_icon else 0) <= size[1]:
          break
      self._board_fit = (key, (float(size[0]), float(size[1])))
    return self._board_fit[1]

  def _board_info(self) -> bool:
    return True

  def _draw_board_content(self) -> None:
    rect, pad = self._rect, self.BOARD_PADDING
    top = rect.y + 8
    if self._txt_icon:
      self._draw_board_icon(self._txt_icon, rect.x + pad + BOARD_ICON_SIZE / 2, top + BOARD_ICON_SIZE / 2, BOARD_ICON_SIZE, board.TEXT)
      top += BOARD_ICON_SIZE + 4
    title, _ = self._board_heights(rect.width)
    self._label.set_color(board.MUTED if self.value else board.TEXT)
    if title:
      self._label.render(rl.Rectangle(rect.x + pad, top, rect.width - pad * 2, title + 4))
      top += title + 2
    if self.value:
      self._draw_subtitle(rl.Rectangle(rect.x + pad, top, rect.width - pad * 2, rect.y + rect.height - 8 - top))

  def _render(self, _):
    if self._board:
      self._render_board()
      return
    rl.draw_rectangle_rounded(self._rect, 0.4, 10, rl.Color(255, 255, 255, int(255 * 0.15)))
    self._draw_content(self._rect.y)


class BigStepper(BigButton):
  """One tile that steps a value down on its left half and up on its right half."""

  def __init__(self, text: str, value: str, step_callback: Callable[[int], None], *, description: str = ""):
    super().__init__(text, value, description=description)
    self._step_callback = step_callback
    self._label._wrap_text = False

  def _board_changed(self) -> None:
    super()._board_changed()
    self._sub_label.set_font_size(32 if self._board else COMPLICATION_SIZE)
    self._sub_label.set_alignment(TextAlignment.CENTER if self._board else TextAlignment.LEFT)
    self._sub_label.set_text_color(board.TEXT if self._board else COMPLICATION_GREY)

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)
    self._step_callback(-1 if mouse_pos.x < self._rect.x + self._rect.width / 2 else 1)

  def _board_size(self) -> tuple[float, float]:
    width = measure_text_cached(gui_app.font(FontWeight.BOLD), self._label.text, 26).x
    return board.TILE_WIDTH, board.ROW if width <= board.TILE_WIDTH - self.BOARD_PADDING * 2 else board.TALL

  def _draw_board_content(self) -> None:
    rect, pad = self._rect, self.BOARD_PADDING
    color = board.TEXT if self.enabled else board.TEXT_DIM
    self._label.set_color(color)
    width = int(rect.width - pad * 2)
    tall = rect.height > board.ROW
    title = rect.height - (88 if tall else 62)
    font = gui_app.font(FontWeight.BOLD)
    self._label._wrap_text = tall
    self._label.set_font_size(34)
    while self._label.font_size > 24 and (
      self._label.get_content_height(width) > title if tall else
      measure_text_cached(font, self._label.text, self._label.font_size).x > width):
      self._label.set_font_size(self._label.font_size - 2)
    self._label.set_alignment_vertical(TextAlignmentVertical.MIDDLE)
    self._label.render(rl.Rectangle(rect.x + pad, rect.y + 6, width, title))
    height = 72 if tall else 48
    top = rect.y + rect.height - height - 8
    self._sub_label.set_font_size(44 if tall else 32)
    while (self._sub_label.font_size > 22 and
           measure_text_cached(gui_app.font(FontWeight.ROMAN), self.value, self._sub_label.font_size).x > rect.width - 160):
      self._sub_label.set_font_size(self._sub_label.font_size - 2)
    self._sub_label.set_alignment_vertical(TextAlignmentVertical.MIDDLE)
    self._sub_label.render(rl.Rectangle(rect.x + 78, top, rect.width - 156, height))
    self._sub_label.set_alignment_vertical(TextAlignmentVertical.BOTTOM)
    for index in range(2):
      x, middle = rect.x + 8 + index * (rect.width - 16 - 66), top + height / 2
      board.rounded(x, top, 66, height, 14, board.TRACK)
      rl.draw_rectangle_rec(rl.Rectangle(x + 33 - 12, middle - 2, 24, 4), color)
      if index:
        rl.draw_rectangle_rec(rl.Rectangle(x + 33 - 2, middle - 12, 4, 24), color)


class BigPillButton(BigButton):
  BOARD = False

  def __init__(self, *args, green: bool = False, disabled_background: bool = False, **kwargs):
    self._green = green
    self._disabled_background = disabled_background
    super().__init__(*args, **kwargs)

    self._label.set_font_size(48)
    self._label.set_alignment(TextAlignment.CENTER)
    self._label.set_alignment_vertical(TextAlignmentVertical.MIDDLE)

  def _load_images(self):
    if self._green:
      self._txt_default_bg = gui_app.texture("icons_mici/setup/start_button.png", 402, 180)
      self._txt_pressed_bg = gui_app.texture("icons_mici/setup/start_button_pressed.png", 402, 180)
    else:
      self._txt_default_bg = gui_app.texture("icons_mici/setup/continue.png", 402, 180)
      self._txt_pressed_bg = gui_app.texture("icons_mici/setup/continue_pressed.png", 402, 180)
    self._txt_disabled_bg = gui_app.texture("icons_mici/setup/continue_disabled.png", 402, 180)

  def set_green(self, green: bool):
    if self._green != green:
      self._green = green
      self._load_images()

  def _update_label_layout(self):
    # Don't change label text size
    pass

  def _handle_background(self) -> tuple[rl.Texture, float, float, float]:
    txt_bg, btn_x, btn_y, scale = super()._handle_background()

    if self._disabled_background:
      txt_bg = self._txt_disabled_bg
    return txt_bg, btn_x, btn_y, scale


class BigMultiParamToggle(BigMultiToggle):
  def __init__(self, text: str, param: str, options: list[str], toggle_callback: Callable | None = None,
               select_callback: Callable | None = None, *, description: str = "", description_icon: Union[rl.Texture, None] = None):
    assert Params is not None
    super().__init__(text, options, toggle_callback, select_callback, description=description, description_icon=description_icon)
    self._param = param

    self._params = Params()
    self._load_value()

  def _load_value(self):
    self.set_value(self._options[self._params.get(self._param) or 0])

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)
    new_idx = self._options.index(self.value)
    self.request_index(new_idx)

  def request_index(self, index: int, *, block: bool = False) -> bool:
    if type(index) is not int or not 0 <= index < len(self._options) or not self.enabled:
      return False
    self.set_value(self._options[index])
    self._params.put(self._param, index, block=block)
    return True


class BigParamControl(BigToggle):
  def __init__(self, text: str, param: str, toggle_callback: Callable | None = None, *, description: str = "",
               description_icon: Union[rl.Texture, None] = None):
    assert Params is not None
    super().__init__(text, "", toggle_callback=toggle_callback, description=description, description_icon=description_icon)
    self.param = param
    self.params = Params()
    self.set_checked(self.params.get_bool(self.param, False))

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)
    self.params.put_bool(self.param, self._checked, block=True)

  def refresh(self):
    self.set_checked(self.params.get_bool(self.param, False))


# TODO: param control base class
class BigCircleParamControl(BigCircleToggle):
  def __init__(self, icon: rl.Texture, param: str, toggle_callback: Callable | None = None,
               icon_offset: tuple[int, int] = (0, 0), *, description: str = "", description_icon: Union[rl.Texture, None] = None, title: str = ""):
    assert Params is not None
    super().__init__(icon, toggle_callback, icon_offset=icon_offset, description=description, description_icon=description_icon, title=title)
    self._param = param
    self.params = Params()
    self.set_checked(self.params.get_bool(self._param, False))

  def _handle_mouse_release(self, mouse_pos: MousePos):
    super()._handle_mouse_release(mouse_pos)
    self.params.put_bool(self._param, self._checked, block=True)

  def refresh(self):
    self.set_checked(self.params.get_bool(self._param, False))
