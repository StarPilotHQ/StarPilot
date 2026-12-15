"""Four-quadrant C4 network pages using the native network list, gesture owner and actions."""

from openpilot.starpilot.ui.raylib import rl
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.selfdrive.ui.mici.layouts.settings.network.wifi_ui import WifiUIMici, WifiButton, ScanningButton
from .menu_rows import lines
from .menu_theme import card, page_lines, INK, MUTED, LOW, SECONDARY, ICON_PURPLE
from functools import lru_cache


def text(label, x, y, size, color, weight):
  rl.draw_text_ex(gui_app.font(weight), label, rl.Vector2(round(x), round(y)), size, 0, color)


@lru_cache(128)
def network_title(ssid):
  for size in (25, 23, 21, 19, 17, 15, 13):
    wrapped = lines(ssid, size, True, 174)
    if len(wrapped) * (size + 1) <= 56:
      return size, wrapped
  return size, wrapped


def paint_network(self, _):
  x, y = self.rect.x, self.rect.y
  w = self.rect.width
  active = self._is_connected or self._is_connecting
  card(self.rect, secondary=active, pressed=self.is_pressed)
  self._wifi_icon.render(rl.Rectangle(x + 10, y + 14, 53, 41))
  size, title = network_title(self.text)
  top = y + 12 + (52 - len(title) * (size + 1)) / 2
  for i, line in enumerate(title):
    text(line, x + 71, top + i * (size + 1), size, INK if self.enabled or active else MUTED, FontWeight.BOLD)
  tint = SECONDARY if active else ICON_PURPLE if self.enabled else MUTED
  text(self.value.capitalize(), x + 71, y + 72, 18, tint, FontWeight.MEDIUM)
  if self._show_forget_btn:
    self._forget_btn.render(rl.Rectangle(x + w - 55, y + 55, 53, 47))


def forget_icon(button, rect):
  r = button.rect
  rl.draw_texture_ex(button._trash_txt, rl.Vector2(r.x + 16, r.y + 13), 0, 0.7, rl.Color(255, 169, 168, 255))


def paint_scan(self, _):
  r = self.rect
  rl.draw_rectangle_rounded(r, 0.2, 8, LOW)
  self._loading_animation.set_position(r.x + 13, r.y + 32)
  self._loading_animation.render()
  text('Searching', r.x + 92, r.y + 21, 25, INK, FontWeight.BOLD)
  text('for networks', r.x + 92, r.y + 57, 18, MUTED, FontWeight.MEDIUM)


def horizontal_touch(page):
  # Swiping down from the top is Back. A vertical drag inside a card never moves
  # the screen or activates the card, even if the finger reverses before release.
  page.BACK_TOUCH_AREA_PERCENTAGE = 0.13
  sc = page._scroller
  valid = sc.scroll_panel.is_touch_valid
  sc.scroll_panel.is_touch_valid = lambda: valid() and not getattr(sc, 'vertical_drag', False)
  state = sc._update_state

  def track():
    for e in gui_app.mouse_events:
      if e.slot != 0:
        continue
      if e.left_pressed:
        sc.touch_origin = (e.pos.x, e.pos.y)
        sc.vertical_drag = False
      elif e.left_down and getattr(sc, 'touch_origin', None):
        dx, dy = e.pos.x - sc.touch_origin[0], e.pos.y - sc.touch_origin[1]
        if abs(dy) > 14 and abs(dy) > abs(dx):
          sc.vertical_drag = True
    state()

  sc._update_state = track


def four_quadrants(page):
  horizontal_touch(page)
  sc = page._scroller
  sc._edge_shadows = sc._show_scroll_indicator = False

  # Preserve the native horizontal gesture, reorder and action owners.
  # Only their content extent, snap destinations and card positions change.
  def grid():
    r = sc.rect
    sc._visible_items = [item for item in sc.items if item.is_visible]
    count = (len(sc._visible_items) + 3) // 4
    sc._content_size = count * r.width
    raw = sc._get_scroll(sc._visible_items, sc._content_size)
    sc._scroll_offset = max(min(0, r.width - sc._content_size), min(0, raw))
    for i, item in enumerate(sc._visible_items):
      x = r.x + (i // 4) * r.width + 10 + (i % 2) * 262 + sc._scroll_offset
      y = r.y + 12 + ((i % 4) // 2) * 109
      item.set_position(*sc._do_move_animation(item, x, y))
      item.set_parent_rect(r)

  sc._layout = grid
  sc._snap_items = True
  scroll = sc.scroll_panel.update

  def page_scroll(rect, length, snap_points=None):
    if snap_points is not None:
      snap_points = [-rect.width * p for p in range((len(sc._visible_items) + 3) // 4)]
    return scroll(rect, length, snap_points=snap_points)

  sc.scroll_panel.update = page_scroll


def esim_pages():
  from openpilot.selfdrive.ui.mici.layouts.settings.network.esim_ui import EsimUI, EsimProfileButton, EsimErrorDialog
  from openpilot.system.ui.lib.scroll_panel2 import GuiScrollPanel2
  from .menu_icons import draw_label

  native = EsimUI.__init__

  def setup(self, cellular_manager, profiles_enabled):
    page = self
    native(page, cellular_manager, profiles_enabled)
    horizontal_touch(page)
    sc = page._scroller
    sc._spacing, sc._pad, sc._snap_items = 20, 10, True
    sc._edge_shadows = sc._show_scroll_indicator = False
    page._nav_bar.set_rect(rl.Rectangle(0, 0, 70, 5))
    page._add_profile_btn.set_rect(rl.Rectangle(0, 0, 516, 214))

  EsimUI.__init__ = setup
  profile_init = EsimProfileButton.__init__

  def create(self, profile, cellular_manager, profiles_enabled):
    profile_init(self, profile, cellular_manager, profiles_enabled)
    self.set_rect(rl.Rectangle(0, 0, 516, 214))

  EsimProfileButton.__init__ = create

  def paint(self, _):
    b, r = self, _
    shade = SECONDARY if b.profile.enabled else ICON_PURPLE
    card(r, secondary=b.profile.enabled, pressed=b.is_pressed)
    draw_label('eSIM', r.x + 18, r.y + 17, 32, shade)
    text('eSIM', r.x + 62, r.y + 20, 22, shade, FontWeight.MEDIUM)
    parts = lines(b.text, 28, True, 476)
    start = 3 * (int(rl.get_time() / 3) % ((len(parts) + 2) // 3)) if len(parts) > 3 else 0
    for i, line in enumerate(parts[start : start + 3]):
      text(line, r.x + 18, r.y + 62 + 30 * i, 28, INK if not b._locked else MUTED, FontWeight.BOLD)
    text(b.value.capitalize(), r.x + 18, r.y + 165, 21, shade, FontWeight.MEDIUM)
    actions = [(b._rename_btn, 'Rename')] if b._rename_btn is not None else []
    if b._show_delete_btn:
      actions.append((b._delete_btn, 'Delete'))
    for i, (action, label) in enumerate(actions):
      target = rl.Rectangle(r.x + r.width - 16 - (len(actions) - i) * 110, r.y + 146, 104, 52)
      action.set_parent_rect(b._parent_rect)

      def button(rr, child=action, name=label):
        rl.draw_rectangle_rounded(rr, 0.45, 8, LOW if not child.is_pressed else rl.Color(47, 37, 68, 255))
        tint = MUTED if not child.enabled else rl.Color(255, 169, 168, 255) if name == 'Delete' else INK
        text(name, rr.x + 13, rr.y + 15, 20, tint, FontWeight.MEDIUM)

      action._render = button
      action.render(target)

  EsimProfileButton._render = paint
  prev = EsimUI._render

  def render(page, r):
    prev(page, r)
    page_lines(r, len(page._scroller.items), page._scroller.scroll_panel.get_offset())

  EsimUI._render = render
  error_init = EsimErrorDialog.__init__

  def prepare(self, error):
    error_init(self, error)
    self.BACK_TOUCH_AREA_PERCENTAGE = 0.13
    self._scroll_panel = GuiScrollPanel2(horizontal=True)
    self._scroll_panel.set_enabled(lambda: self.enabled and not self.is_dismissing)
    self._nav_bar.set_rect(rl.Rectangle(0, 0, 70, 5))
    self.error_lines = lines(error, 21, False, 473)

  def show_error(self, rect):
    count = max(1, (len(self.error_lines) + 4) // 5)
    offset = self._scroll_panel.update(rect, rect.width * count, snap_points=[-rect.width * i for i in range(count)])
    offset = max(-(count - 1) * rect.width, min(0, offset))
    for i in range(count):
      x = rect.x + rect.width * i + offset + 9
      if x + rect.width < 0 or x >= rect.x + rect.width:
        continue
      card(rl.Rectangle(x, rect.y + 8, rect.width - 18, 215))
      draw_label('eSIM', x + 17, rect.y + 26, 30, ICON_PURPLE)
      text('eSIM error', x + 61, rect.y + 24, 27, INK, FontWeight.BOLD)
      for n, line in enumerate(self.error_lines[i * 5 : i * 5 + 5]):
        text(line, x + 18, rect.y + 75 + n * 26, 21, MUTED, FontWeight.MEDIUM)
    page_lines(rect, count, offset)

  EsimErrorDialog.__init__ = prepare
  EsimErrorDialog._render = show_error
  EsimErrorDialog._back_enabled = lambda self: True


def network_settings():
  from openpilot.selfdrive.ui.mici.layouts.settings.network.network_layout import NetworkLayoutMici
  from .menu_icons import draw_label
  from .umbra_controls import binary_state, draw_state

  old = NetworkLayoutMici.__init__

  def setup(self):
    page = self
    old(page)
    page._nav_bar.set_rect(rl.Rectangle(0, 0, 70, 5))
    four_quadrants(page)
    entries = (
      (page._wifi_button, 'Wi-Fi'),
      (page._esim_button, 'eSIM'),
      (page._tethering_toggle_btn, 'Enable tethering'),
      (page._tethering_password_btn, 'Tethering password'),
      (page._network_metered_btn, 'Network usage'),
      (page._roaming_btn, 'Enable roaming'),
      (page._apn_btn, 'APN settings'),
      (page._cellular_metered_btn, 'Cellular metered'),
    )
    page._scroller.items[:] = [item for item, _ in entries]
    for item, meaning in entries:
      item.set_rect(rl.Rectangle(0, 0, 254, 102))

      def render(r, c=item, name=meaning):
        primary = c in (page._wifi_button, page._esim_button)
        shade = SECONDARY if primary else ICON_PURPLE
        card(r, secondary=primary, pressed=c.is_pressed)
        state = binary_state(c)
        draw_label(name, r.x + 11, r.y + 12, 30, shade if c.enabled else MUTED)
        if state is not None:
          draw_state(state, r.x + r.width - 49, r.y + 4, c.enabled)
        heading = name
        if c is page._wifi_button:
          detail = c.text if c._wifi_manager.wifi_state.ssid else c.value
        elif c is page._esim_button:
          detail = c.text if c.text.lower() not in ('esim', 'sim') else c.value
        else:
          detail = ('On' if state else 'Off') if state is not None else c.value
        if not detail and c is page._tethering_password_btn:
          detail = 'Edit password'
        point = 23
        while point > 16 and len(lines(heading, point, True, 150 if state is not None else 193)) > 1:
          point -= 1
        text(heading, r.x + 50, r.y + 14, point, INK if c.enabled else MUTED, FontWeight.BOLD)
        # A full 32-byte SSID or provider nickname can use the second line.
        parts = lines(str(detail), 19, False, 230)
        if len(parts) > 2:
          parts = lines(str(detail), 17, False, 230)
          size = 17
        else:
          size = 19
        has_address = primary and c.value and c.value != detail
        top = 43 if has_address else 52
        for i, line in enumerate(parts[:2]):
          text(line, r.x + 13, r.y + top + i * (size + 1), size, shade if c.enabled else MUTED, FontWeight.MEDIUM)
        if has_address:
          text(c.value, r.x + 13, r.y + 79, 15, MUTED, FontWeight.MEDIUM)

      item._render = render

  NetworkLayoutMici.__init__ = setup
  paint = NetworkLayoutMici._render

  def render(page, r):
    paint(page, r)
    sc = page._scroller
    page_lines(r, (len(sc._visible_items) + 3) // 4, sc.scroll_panel.get_offset())

  NetworkLayoutMici._render = render


def install():
  if getattr(WifiUIMici, '_umbra_grid', False):
    return
  network_settings()
  esim_pages()
  init = WifiUIMici.__init__
  update = WifiUIMici._update_buttons

  def create(self, wifi_manager):
    init(self, wifi_manager)
    self._nav_bar.set_rect(rl.Rectangle(0, 0, 70, 5))
    four_quadrants(self)

  def layout(self, re_sort=False):
    update(self, re_sort)
    for item in self._scroller.items:
      item.set_rect(rl.Rectangle(item.rect.x, item.rect.y, 254, 102))
      if isinstance(item, WifiButton):
        forget = item._forget_btn
        forget._render = lambda rect, b=forget: forget_icon(b, rect)

  previous = WifiUIMici._render

  def render(self, rect):
    previous(self, rect)
    n = (len(self._scroller.items) + 3) // 4
    page_lines(rect, n, self._scroller.scroll_panel.get_offset())

  WifiUIMici.__init__ = create
  WifiUIMici._update_buttons = layout
  WifiUIMici._render = render
  WifiButton._render = paint_network
  ScanningButton._render = paint_scan
  WifiUIMici._umbra_grid = True
