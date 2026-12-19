"""Two full-size actions per horizontal page, using the original controls."""

from time import monotonic
from openpilot.starpilot.ui.raylib import rl
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.nav_widget import NavWidget
from openpilot.system.ui.widgets.scroller import Scroller
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.selfdrive.ui.mici.widgets.info import InfoLayoutMici
from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from .menu_theme import page_lines, INK, MUTED, ICON_PURPLE, SECONDARY, card
from .menu_rows import lines


def label(text, size, bold, cx, y, ink):
  font = gui_app.font(FontWeight.BOLD if bold else FontWeight.MEDIUM)
  w = measure_text_cached(font, text, size, 0).x
  rl.draw_text_ex(font, text, rl.Vector2(round(cx - w / 2), round(y)), size, 0, ink)


def paint(rect, title, value='', icon=None, enabled=True, pressed=False, secondary=False):
  card(rect, secondary, pressed)
  cx = rect.x + rect.width / 2
  if not icon and title:
    from .menu_icons import texture

    icon = texture(title)
  size = 28
  while size > 20 and len(lines(title, size, True, rect.width - 20)) > 2:
    size -= 1
  titles = lines(title, size, True, rect.width - 20)
  details = lines(value, 22, False, rect.width - 18) if value else ()
  block = len(titles) * (size + 3) + len(details) * 25 + (59 if icon else 0)
  y = rect.y + (rect.height - block) / 2
  if icon:
    y = min(rect.y + 50, rect.y + rect.height - 12 - block)
    scale = 45 / max(icon.width, icon.height)
    rl.draw_texture_ex(
      icon, rl.Vector2(round(cx - icon.width * scale / 2), round(y)), 0, scale, (SECONDARY if secondary else ICON_PURPLE) if enabled else MUTED
    )
    y += 59
  for line in titles:
    label(line, size, True, cx, y, INK if enabled else MUTED)
    y += size + 3
  for line in details:
    label(line, 22, False, cx, y, SECONDARY if enabled else MUTED)
    y += 25


class Details(NavWidget):
  def __init__(self, info):
    super().__init__()
    self.info = info
    self._nav_bar.set_rect(rl.Rectangle(0, 0, 70, 5))

  def _render(self, rect):
    self.info._update_state()
    for i, (t, v) in enumerate(((self.info.title1, self.info.subtext1), (self.info.title2, self.info.subtext2))):
      name = {'device ID': 'Device ID'}.get(t.text, t.text.capitalize())
      tile = rl.Rectangle(rect.x + 8 + i * 264, rect.y + 8, 256, 216)
      card(tile, secondary=bool(i))
      available = bool(v.text and v.text != 'N/A')
      value = v.text if available else 'Unavailable'
      size = 32 if available else 25
      parts = lines(value, size, True, 232)
      while size > 20 and len(parts) > 4:
        size -= 1
        parts = lines(value, size, True, 232)
      cx = tile.x + 128
      y = tile.y + (216 - 30 - len(parts) * (size + 3)) / 2
      from .menu_icons import draw_label

      draw_label(name, cx - 12, max(tile.y + 10, y - 32), 24, SECONDARY if i else ICON_PURPLE)
      label(name, 20, False, cx, y, SECONDARY if i else ICON_PURPLE)
      for j, part in enumerate(parts):
        label(part, size, True, cx, y + 30 + j * (size + 3), INK if available else MUTED)


class Spread(Widget):
  def __init__(self, buttons):
    super().__init__()
    self.buttons = buttons
    self.set_rect(rl.Rectangle(0, 0, 536, 240))
    for b in buttons:
      self._child(b)
      b.set_touch_valid_callback(lambda b=b: self.enabled and self._touch_valid() and (b.deck_valid is None or b.deck_valid()))

  def _render(self, r):
    for i, b in enumerate(self.buttons):
      b.set_parent_rect(self._parent_rect)
      b.render(rl.Rectangle(r.x + 8 + i * 264, r.y + 8, 256 if len(self.buttons) == 2 else 520, 216))


class PagedActions(NavWidget):
  def __init__(self):
    super().__init__()
    self._nav_bar.set_rect(rl.Rectangle(0, 0, 70, 5))
    self.list = self._child(Scroller(horizontal=True, snap_items=True, spacing=0, pad=0, scroll_indicator=False, edge_shadows=False))
    self.list.set_enabled(lambda: self.enabled and not self.is_dismissing)
    self._scroller = self.list._scroller
    self.add_spread = self._scroller.add_widget
    self._scroller.add_widgets = self.add_controls
    self.controls = []
    self.signature = None
    self.dynamic = []
    self.next_refresh = 0

  def add_controls(self, items):
    controls = items
    if self.controls and not self._scroller.items:
      self.controls.clear()
      self.dynamic.clear()
      self.signature = None
    for item in controls:
      if isinstance(item, InfoLayoutMici):
        info = item
        title = 'Software info' if type(info).__name__ == 'SoftwareInfoLayoutMici' else 'Device info'
        item = BigButton(title, '')
        item.set_click_callback(lambda source=info: gui_app.push_widget(Details(source)))
        item.deck_info = info
      item.deck_valid = item._touch_valid_callback

      def draw(_, b=item):
        rect = _
        title = ' '.join(str(getattr(b, 'trial_title', getattr(b, 'text', ''))).split())
        if not title:
          title = getattr(b, 'deck_title', '')
        title = title[:1].upper() + title[1:]
        value = getattr(b, 'value', '')
        if hasattr(b, '_checked') and not value:
          value = 'On' if b._checked else 'Off'
        icon = getattr(b, '_txt_icon', None)
        from .menu_icons import EXACT, texture

        if title.lower() in EXACT or hasattr(b, 'deck_info'):
          icon = texture(title)
        status_label = getattr(b, 'status_label', None)
        if callable(status_label) and getattr(b, 'percent', None) is not None:
          value = status_label()
        if getattr(b, '_show_commacare', False):
          value = (value + ' · commaCare').strip()
        paint(rect, title, value, icon, b.enabled, b.is_pressed, getattr(b, 'deck_secondary', False))

      item._render = draw
      self.controls.append(item)
      if type(item).__name__ == "DirectUpdateButton":
        self.dynamic.append(item)
    if any(type(b).__name__ in ('CheckUpdateButton', 'UpdateTile') for b in controls):
      self.controls.sort(key=lambda b: 0 if type(b).__name__ in ('CheckUpdateButton', 'UpdateTile') else 1)
    self.rebuild()

  def rebuild(self):
    visible = tuple(b for b in self.controls if b.is_visible)
    if visible == self.signature:
      return
    self.signature = visible
    self._scroller.items.clear()
    for i in range(0, len(visible), 2):
      pair = visible[i : i + 2]
      for j, b in enumerate(pair):
        b.deck_secondary = bool(j)
      self.add_spread(Spread(pair))

  def show_item(self, item):
    self.rebuild()
    signature = self.signature
    if signature is None or item not in signature:
      return
    target = signature.index(item) // 2 * 536
    self._scroller.scroll_to(target + self._scroller.scroll_panel.get_offset(), smooth=False)

  def _render(self, rect):
    if self.dynamic and self.enabled and monotonic() >= self.next_refresh:
      self.next_refresh = monotonic() + 0.5
      for action in self.dynamic:
        action._update_state()
    self.rebuild()
    self.list.render(rect)
    count = len(self._scroller.items)
    page_lines(rect, count, self._scroller.scroll_panel.get_offset())
