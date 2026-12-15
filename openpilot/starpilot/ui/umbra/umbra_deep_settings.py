"""Compact Driving, Display, Sound and Power sections in the Umbra preview."""

from functools import lru_cache
import re
from openpilot.starpilot.ui.raylib import rl
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.nav_widget import NavWidget
from openpilot.system.ui.widgets.scroller import Scroller
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, GreyBigButton
from .menu_icons import draw_label
from .menu_rows import ReadingPage, lines
from .menu_theme import page_lines, sized_card, INK, MUTED, ICON_PURPLE, SECONDARY, LOW, SURFACE, PRESSED


def heading(s):
  s = ' '.join(s.split())
  return s[:1].upper() + s[1:]


def write(s, x, y, size, ink=INK, bold=False):
  rl.draw_text_ex(gui_app.font(FontWeight.BOLD if bold else FontWeight.MEDIUM), s, rl.Vector2(round(x), round(y)), size, 0, ink)


@lru_cache(512)
def fit(text, width, size, height):
  while size > 15:
    wrapped = lines(text, size, True, width)
    if len(wrapped) * (size + 2) <= height:
      return wrapped, size
    size -= 1
  return lines(text, size, True, width), size


def short_value(value):
  # All source wording stays available in the index.
  return re.split(r'\s+[·•]\s+|(?<=[a-zA-Z0-9])\. (?=\D)', value, maxsplit=1)[0]


class SectionSpread(Widget):
  def __init__(self, page, rows, index, count):
    super().__init__()
    self.page, self.rows, self.index, self.count = page, rows, index, count
    self.set_rect(rl.Rectangle(0, 0, 536, 240))
    self.guide = BigButton(page.title)
    self.guide.set_click_callback(page.open_index)
    self.guide._render = self.paint_guide
    self.own(self.guide)
    for label, controls in rows:
      stepped = len(controls) == 2
      for i, control in enumerate(controls):

        def paint(r, c=control, title=label, step=i if stepped else None):
          if step is None:
            self.paint_entry(r, title, c)
          else:
            rl.draw_rectangle_rounded(r, 0.45, 8, PRESSED if c.is_pressed else (rl.Color(52, 43, 77, 255) if c.enabled else LOW))
            cx, cy = int(r.x + r.width / 2), int(r.y + r.height / 2)
            ink = ICON_PURPLE if c.enabled else MUTED
            rl.draw_rectangle(cx - 8, cy - 2, 16, 4, ink)
            if step:
              rl.draw_rectangle(cx - 2, cy - 8, 4, 16, ink)

        control._render = paint
        self.own(control)

  def own(self, button):
    self._child(button)
    guard = button._touch_valid_callback
    button.set_touch_valid_callback(lambda: self.enabled and self._touch_valid() and (guard is None or guard()))

  def paint_guide(self, _):
    r = _
    name = 'pressed' if self.guide.is_pressed else 'cyan' if self.page.cool else 'violet'
    rl.draw_texture_ex(sized_card(name, 160, 216), rl.Vector2(round(r.x), round(r.y)), 0, 1, rl.WHITE)
    color = SECONDARY if self.page.cool else ICON_PURPLE
    draw_label(self.page.title, r.x + 15, r.y + 15, 37, color)
    words, size = fit(self.page.title, 132, 28, 115)
    top = r.y + 66
    for j, s in enumerate(words):
      write(s, r.x + 15, top + j * (size + 2), size, bold=True)
    write('Index', r.x + 15, r.y + r.height - 41, 20, color)
    rl.draw_line_ex(rl.Vector2(r.x + 78, r.y + r.height - 34), rl.Vector2(r.x + 84, r.y + r.height - 29), 2, color)
    rl.draw_line_ex(rl.Vector2(r.x + 84, r.y + r.height - 29), rl.Vector2(r.x + 78, r.y + r.height - 24), 2, color)

  def paint_entry(self, r, title, button, step=False):
    available = button.enabled
    passive = isinstance(button, GreyBigButton)
    color = ICON_PURPLE if available else MUTED
    rl.draw_rectangle_rounded(r, 0.24, 8, PRESSED if button.is_pressed else LOW if passive else SURFACE)
    draw_label(title, r.x + 12, r.y + 12, 24, color)
    value = short_value(str(button.value))
    title_width = int(r.width) - (112 if step else 0) - 60
    words, size = fit(title, title_width, 23, 56 if value else 82)
    for j, s in enumerate(words):
      write(s, r.x + 44, r.y + 11 + j * (size + 2), size, INK, bold=True)
    if value:
      from .umbra_controls import binary_state, draw_state

      state = binary_state(button)
      onoff = state is not None and not step
      if onoff:
        draw_state(state, r.x + 10, r.y + r.height - 41, available and not passive, 32)
        value = value.capitalize()
      if len(value) > 54:
        value = value[:51].rsplit(' ', 1)[0] + '…'
      value_height = max(21, int(r.height) - 26 - len(words) * (size + 2))
      vlines, vsize = fit(value, int(r.width) - (112 if step else 0) - 30, 20, value_height)
      limit = max(1, min(2, value_height // (vsize + 2)))
      if len(vlines) > limit:
        vlines = (*vlines[: limit - 1], vlines[limit - 1].rstrip() + '…')
      for j, s in enumerate(vlines):
        write(
          s,
          r.x + (43 if onoff else 13),
          r.y + r.height - 11 - len(vlines) * (vsize + 2) + j * (vsize + 2),
          vsize,
          SECONDARY if available and not passive else MUTED,
        )
    if not passive and not step:
      cx, cy = r.x + r.width - 16, r.y + r.height / 2
      rl.draw_line_ex(rl.Vector2(cx - 3, cy - 5), rl.Vector2(cx + 2, cy), 2, color)
      rl.draw_line_ex(rl.Vector2(cx + 2, cy), rl.Vector2(cx - 3, cy + 5), 2, color)

  def _render(self, r):
    if self._parent_rect is None:
      self.guide._parent_rect = None
    else:
      self.guide.set_parent_rect(self._parent_rect)
    self.guide.render(rl.Rectangle(r.x + 8, r.y + 8, 160, 216))
    for i, (title, buttons) in enumerate(self.rows):
      box = rl.Rectangle(r.x + 176, r.y + 8 + i * 112, 352, 104)
      if len(buttons) == 2:
        self.paint_entry(box, title, buttons[0], True)
      for j, b in enumerate(buttons):
        b.set_parent_rect(self._parent_rect)
        b.render(box if len(buttons) == 1 else rl.Rectangle(box.x + 240 + j * 53, box.y + 18, 49, 68))
    if not self.rows:
      words, size = fit(self.page.description or self.page.title, 332, 25, 178)
      for j, s in enumerate(words):
        write(s, r.x + 185, r.y + 33 + j * (size + 2), size, MUTED)


class DeepSection(NavWidget):
  def __init__(self):
    super().__init__()
    self._nav_bar.set_rect(rl.Rectangle(0, 0, 70, 5))
    self.list = self._child(Scroller(horizontal=True, snap_items=True, spacing=0, pad=0, scroll_indicator=False, edge_shadows=False))
    self.list.set_enabled(lambda: self.enabled and not self.is_dismissing)
    self._scroller = self.list._scroller
    self._scroller.add_widgets = self.set_controls
    self.controls = []
    self.rows = []

  def set_controls(self, items):
    cards = items
    self.controls = cards
    self.title = heading(cards[0].text)
    self.description = cards[0].value
    self.cool = self.title.lower() in ('display', 'parked power', 'sounds & alerts')
    self.rows = []
    i = 1
    while i < len(cards):
      button = cards[i]
      paired = button.text.endswith((' −', ' -')) and i + 1 < len(cards) and cards[i + 1].text == button.text[:-1] + '+' and cards[i + 1].value == button.value
      self.rows.append((heading(button.text[:-2] if paired else button.text), cards[i : i + (2 if paired else 1)]))
      i += 2 if paired else 1
    spreads = max(1, (len(self.rows) + 1) // 2)
    old_offset = self._scroller.scroll_panel.get_offset()
    self._scroller.items.clear()
    for n in range(spreads):
      self._scroller.add_widget(SectionSpread(self, self.rows[2 * n : 2 * n + 2], n, spreads))
    self._scroller.scroll_panel.set_offset(max(-536 * (spreads - 1), min(0, old_offset)))

  def open_index(self):
    if gui_app.get_active_widget() is not self:
      return
    signature = (self.title, self.description, tuple((name, str(buttons[0].value)) for name, buttons in self.rows))
    if getattr(self, '_index_signature', None) == signature:
      self._index._scroller.scroll_panel.set_offset(0)
      gui_app.push_widget(self._index)
      return
    index = ReadingPage()
    cards = [GreyBigButton(self.title, self.description)]
    for i, (name, controls) in enumerate(self.rows):
      item = BigButton(name, str(controls[0].value))

      def jump(target=i // 2):
        if gui_app.get_active_widget() is index:
          gui_app.pop_widget()
          self._scroller.scroll_panel.set_offset(-536 * target)

      item.set_click_callback(jump)
      cards.append(item)
    index._scroller.add_widgets(cards)
    self._index_signature, self._index = signature, index
    gui_app.push_widget(index)

  def _render(self, r):
    self.list.render(r)
    count = len(self._scroller.items)
    page_lines(r, count, self._scroller.scroll_panel.get_offset())


def install():
  from openpilot.starpilot.ui import feature_settings_compact, display_compact, sounds_compact, power_compact

  for module in (feature_settings_compact, display_compact, sounds_compact, power_compact):
    module.NavScroller = DeepSection
