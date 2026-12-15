"""Presentation-only controls for the parked C4 preview."""

from collections.abc import Callable

from .menu_theme import rl, card, ICON_PURPLE, SECONDARY, MUTED, LOW


status_indicator: Callable[[bool, int], rl.Texture]


def binary_state(button):
  from openpilot.selfdrive.ui.mici.widgets.button import BigToggle, BigCircleToggle, BigMultiToggle

  if isinstance(button, (BigCircleToggle, BigToggle)) and not isinstance(button, BigMultiToggle):
    return button._checked
  if getattr(button, 'trial_toggle', False) and button.value.casefold() in ('on', 'off'):
    return button.value.casefold() == 'on'
  return getattr(button, 'umbra_binary', None)


def draw_state(on, x, y, enabled=True, size=40):
  texture = status_indicator(on, size)
  rl.draw_texture_ex(texture, rl.Vector2(round(x), round(y)), 0, 1, rl.WHITE if enabled else MUTED)


def install():
  from openpilot.selfdrive.ui.mici.widgets.button import BigButton, GreyBigButton, BigPillButton
  from openpilot.system.ui.widgets.mici_keyboard import Key, IconKey
  from openpilot.system.ui.widgets.slider import BigSlider, RedBigSlider
  from openpilot.system.ui.lib.application import gui_app
  from functools import lru_cache
  from pathlib import Path

  @lru_cache(2)
  def track(red):
    return rl.load_texture(str(Path(__file__).with_name('skins') / ('slide-red.png' if red else 'slide.png')))

  @lru_cache(2)
  def thumb(pressed):
    name = 'thumb-pressed.png' if pressed else 'thumb.png'
    return rl.load_texture(str(Path(__file__).with_name('skins') / name))

  for cls in (BigSlider, RedBigSlider):
    original = cls._load_assets

    def assets(self, load=original):
      load(self)
      self._bg_txt = track(isinstance(self, RedBigSlider))
      if not isinstance(self, RedBigSlider):
        self._circle_bg_txt = thumb(False)
        self._circle_bg_pressed_txt = thumb(True)

    cls._load_assets = assets
  from .extra_glyphs import install as install_extra_glyphs, sync_icon, draw_radio_details

  install_extra_glyphs()
  native_button = BigButton._render

  def button(self, _):
    rect = _
    if isinstance(self, BigPillButton):
      return native_button(self, rect)
    if self.text and type(self)._draw_content is BigButton._draw_content:
      sync_icon(self)
    _, x, y, scale = self._handle_background()
    surface = rl.Rectangle(x, y, self.rect.width * scale, self.rect.height * scale)
    if self.enabled or getattr(self, '_is_connected', False):
      card(surface, secondary=hasattr(self, '_wifi_manager'), pressed=self.is_pressed, resizing=abs(scale - 1) > 0.001)
    else:
      rl.draw_rectangle_rounded(surface, 0.22, 8, LOW)
    if not draw_radio_details(self, y):
      self._draw_content(y)

  BigButton._render = button

  def grey(self, _):
    if self.text:
      sync_icon(self)
    rl.draw_rectangle_rounded(self.rect, 0.22, 8, LOW)
    if not draw_radio_details(self, self.rect.y):
      self._draw_content(self.rect.y)

  GreyBigButton._render = grey
  from .menu_theme import upload_image

  @lru_cache(13)
  def keycap(size):
    from PIL import Image, ImageDraw

    im = Image.new('RGBA', (size, size))
    ImageDraw.Draw(im).rounded_rectangle((0, 0, size - 1, size - 1), radius=6, fill=(33, 26, 53))
    return upload_image(im)

  for cls in (Key, IconKey):
    original = cls._render

    def key(self, _, paint=original):
      rect = _
      r = self.rect
      cx, cy = r.x + r.width / 2, r.y + r.height / 2
      size = min(40, max(28, self._get_font_size() + 4))
      color = SECONDARY if isinstance(self, IconKey) else ICON_PURPLE
      alpha = max(0, min(255, round(255 * self._alpha_filter.x)))
      rl.draw_texture(keycap(round(size)), round(cx - size / 2), round(cy - size / 2), rl.WHITE if alpha == 255 else rl.Color(255, 255, 255, alpha))
      self._color = rl.Color(color.r, color.g, color.b, alpha) if isinstance(self, IconKey) else rl.Color(246, 243, 251, alpha)
      paint(self, rect)

    cls._render = key
  from openpilot.system.ui.widgets.mici_keyboard import MiciKeyboard

  @lru_cache(1)
  def keyboard_back():
    return rl.load_texture(str(Path(__file__).with_name('skins') / 'keyboard.png'))

  MiciKeyboard._load_images = lambda self: setattr(self, '_txt_bg', keyboard_back())
  from openpilot.selfdrive.ui.mici.layouts.settings.network.wifi_ui import WifiButton

  original_wifi = WifiButton._draw_content

  def wifi(self, btn_y):
    from openpilot.system.ui.lib.text_measure import measure_text_cached
    from openpilot.system.ui.lib.application import FontWeight

    if getattr(self, '_fit_ssid', None) != self.text:
      size = 42
      while size > 27 and measure_text_cached(gui_app.font(FontWeight.BOLD), self.text, size, 0).x > self.LABEL_WIDTH:
        size -= 1
      self._label.set_font_size(size)
      self._fit_ssid = self.text
    original_wifi(self, btn_y)

  WifiButton._draw_content = wifi
  from openpilot.selfdrive.ui.mici.widgets.button import BigCircleButton

  circle = BigCircleButton._render

  def circle_tile(self, _):
    rect = _
    if self._red:
      return circle(self, rect)
    scale = self._scale_filter.update(0.96 if self.is_pressed else 1)
    r = self.rect
    box = rl.Rectangle(r.x + r.width * (1 - scale) / 2, r.y + r.height * (1 - scale) / 2, r.width * scale, r.height * scale)
    if self.enabled:
      card(box, pressed=self.is_pressed, resizing=abs(scale - 1) > 0.001)
    else:
      rl.draw_rectangle_rounded(box, 0.22, 8, LOW)
    self._draw_content(box.y)

  BigCircleButton._render = circle_tile
  wifi_init = WifiButton.__init__

  def init_wifi(self, network, wifi_manager):
    wifi_init(self, network, wifi_manager)
    from openpilot.system.ui.lib.application import FontWeight
    from .menu_rows import lines

    def ssid(rect):
      size = 36
      while size > 28 and len(lines(self.text, size, True, self.LABEL_WIDTH)) > 1:
        size -= 1
      chunks = lines(self.text, size, True, self.LABEL_WIDTH)
      for i, line in enumerate(chunks[:2]):
        rl.draw_text_ex(gui_app.font(FontWeight.BOLD), line, rl.Vector2(rect.x, rect.y + 5 + i * size), size, 0, rl.WHITE)

    self._label.render = ssid

  WifiButton.__init__ = init_wifi
  from openpilot.selfdrive.ui.mici.widgets.dialog import BigInputDialog

  initialize = BigInputDialog.__init__

  def fields(self, *args, **kwargs):
    initialize(self, *args, **kwargs)
    self._hint_label.set_text_color(MUTED)

  BigInputDialog.__init__ = fields
  from openpilot.starpilot.ui import power_compact
  from .menu_decisions import Decision, Choices

  power_compact.ConfirmDialog = Decision
  power_compact.MultiOptionDialog = Choices
  from openpilot.selfdrive.ui.mici.widgets.button import BigCircleToggle

  @lru_cache(4)
  def indicator(on, size=40):
    return rl.load_texture(str(Path(__file__).with_name('skins') / f'toggle-{int(on)}-{size}.png'))

  global status_indicator
  status_indicator = indicator

  def toggle_content(self, btn_y):
    BigCircleButton._draw_content(self, btn_y)
    r = self.rect
    # The glow is bounded by its 40px texture. Keep it in its own upper-right corner.
    rl.draw_texture_ex(indicator(self._checked), rl.Vector2(round(r.x + r.width - 50), round(btn_y + 6)), 0, 1, rl.WHITE if self.enabled else MUTED)

  BigCircleToggle._draw_content = toggle_content
  from openpilot.selfdrive.ui.mici.widgets.button import BigToggle

  def binary_content(self, btn_y):
    BigButton._draw_content(self, btn_y)
    draw_state(self._checked, self.rect.x + self.rect.width - 54, btn_y + 10, self.enabled)

  BigToggle._draw_content = binary_content
