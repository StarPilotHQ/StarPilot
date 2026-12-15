"""Lane controls share one native horizontal scroller. Down on the top bar goes back."""

from openpilot.starpilot.ui.raylib import rl
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.nav_widget import NavWidget
from openpilot.system.ui.widgets.scroller import Scroller
from openpilot.selfdrive.ui.mici.widgets.button import GreyBigButton
from .umbra_controls import binary_state, draw_state
from .menu_theme import INK, MUTED, ICON_PURPLE, SECONDARY, LOW, PRESSED, card, page_lines
from .menu_icons import draw_label
from .umbra_deep_settings import heading, fit, write


def text_block(s, x, y, width, height, size, ink):
  parts, size = fit(s, int(width), size, int(height))
  for j, line in enumerate(parts):
    write(line, x, y + j * (size + 2), size, ink, True)


class LaneSpread(Widget):
  def __init__(self, parent, rows):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, 536, 240))
    self.rows = rows
    self.page = parent
    details = [str(controls[0].value).partition(' · ')[2] for _, controls in rows if len(controls) == 2]
    self.caption = next((detail for detail in details if detail), '') if len(rows) == 2 else ''
    for title, controls in rows:
      for index, c in enumerate(controls):
        self._child(c)
        valid = c._touch_valid_callback
        c.set_touch_valid_callback(
          lambda valid=valid: self.enabled and not self.page.dragged and self._touch_valid() and (valid is None or valid())
        )
        if len(controls) == 1:
          c._render = lambda rect, control=c, title=title: self.draw_tile(rect, title, control)
        else:

          def step(r, control=c, up=index):
            rl.draw_rectangle_rounded(r, 0.3, 8, PRESSED if control.is_pressed else LOW)
            x, y = int(r.x + r.width / 2), int(r.y + r.height / 2)
            ink = ICON_PURPLE if control.enabled else MUTED
            rl.draw_rectangle(x - 10, y - 2, 20, 4, ink)
            if up:
              rl.draw_rectangle(x - 2, y - 10, 4, 20, ink)

          c._render = step

  def draw_tile(self, r, title, c, step=False):
    card(r, secondary=step, pressed=c.is_pressed)
    editable = c.enabled and not isinstance(c, GreyBigButton)
    ink = (SECONDARY if step else ICON_PURPLE) if editable else MUTED
    draw_label(title, r.x + 12, r.y + 11, 31, ink)
    value, _, reason = str(c.value).partition(' · ')
    state = binary_state(c)
    if state is not None:
      draw_state(state, r.x + 52, r.y + 8, editable, 32)
      value = 'On' if state else 'Off'
    write(value, r.x + (88 if state is not None else 54), r.y + 14, 19, ink, True)
    title_lines, title_size = fit(title, int(r.width - 26), 21 if self.caption else 23, 52)
    for i, line in enumerate(title_lines):
      write(line, r.x + 13, r.y + (38 if self.caption else 49) + i * (title_size + 2), title_size, INK, True)
    if reason and reason != self.caption:
      y = 51 + len(title_lines) * (title_size + 2)
      limit = 115 if step else r.height - 5
      text_block(reason, r.x + 13, r.y + y, r.width - 26, limit - y, 17, MUTED)

  def _render(self, r):
    for i, (title, controls) in enumerate(self.rows):
      w = 255 if len(self.rows) > 1 else 516
      rect = rl.Rectangle(r.x + 10 + i * 261, r.y + 43, w, 140 if self.caption else 179)
      if len(controls) == 2:
        self.draw_tile(rect, title, controls[0], True)
      for j, c in enumerate(controls):
        c.set_parent_rect(self._parent_rect)
        c.render(
          rect if len(controls) == 1 else rl.Rectangle(rect.x + 9 + j * (w / 2 - 4), rect.y + rect.height - 57, w / 2 - 13, 49)
        )
    if self.caption:
      text_block(self.caption, r.x + 13, r.y + 186, r.width - 26, 41, 17, MUTED)


class LaneSection(NavWidget):
  BACK_TOUCH_AREA_PERCENTAGE = 0.17

  def __init__(self):
    super().__init__()
    self._nav_bar.set_rect(rl.Rectangle(0, 0, 70, 5))
    self.list = self._child(
      Scroller(horizontal=True, snap_items=True, spacing=0, pad=0, scroll_indicator=False, edge_shadows=False)
    )
    self.list.set_enabled(lambda: self.enabled and not self.is_dismissing)
    self._scroller = self.list._scroller
    self._scroller.add_widgets = self.populate
    self.controls = []
    self.rows = []
    self.title = ''
    self.start_pos = None
    self.dragged = False

  def track_drag(self, event):
    if event.left_pressed:
      self.start_pos = event.pos
      self.dragged = False
    elif self.start_pos is not None:
      if max(abs(event.pos.x - self.start_pos.x), abs(event.pos.y - self.start_pos.y)) > 14:
        self.dragged = True
      if event.left_released:
        self.start_pos = None

  def populate(self, items):
    cards = items
    self.controls = cards
    self.title = heading(cards[0].text)
    self.rows = []
    i = 1
    while i < len(cards):
      c = cards[i]
      paired = (
        c.text.endswith((' −', ' -'))
        and i + 1 < len(cards)
        and cards[i + 1].text == c.text[:-1] + '+'
        and c.value == cards[i + 1].value
      )
      n = 2 if paired else 1
      self.rows.append((heading(c.text[:-2] if paired else c.text), cards[i : i + n]))
      i += n
    offset = self._scroller.scroll_panel.get_offset()
    self._scroller.items.clear()
    for i in range(0, len(self.rows), 2):
      self._scroller.add_widget(LaneSpread(self, self.rows[i : i + 2]))
    self._scroller.scroll_panel.set_offset(max(-536 * (len(self._scroller.items) - 1), min(0, offset)))

  def _render(self, r):
    for event in gui_app.mouse_events:
      if event.slot == 0:
        self.track_drag(event)
    self.list.render(r)
    count = len(self._scroller.items)
    offset = self._scroller.scroll_panel.get_offset()
    write(self.title, r.x + 11, r.y + 12, 22, INK, True)
    page_lines(r, count, offset)
