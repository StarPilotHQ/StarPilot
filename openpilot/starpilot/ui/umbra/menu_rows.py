"""Native styles for the private panel trial. Owners create the interactive controls."""

from functools import lru_cache
from openpilot.selfdrive.ui.mici.widgets.info import InfoLayoutMici
from openpilot.starpilot.ui.raylib import rl
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, GreyBigButton, BigToggle, BigMultiToggle
from openpilot.system.ui.widgets.scroller import Scroller
from openpilot.system.ui.widgets.nav_widget import NavWidget
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.application import gui_app, FontWeight

from openpilot.system.ui.widgets import Widget
from .menu_theme import card, page_lines, SURFACE as BASE, LOW as HEADER, MUTED as SECONDARY, ICON_PURPLE, PRESSED, INK

DISABLED = SECONDARY


@lru_cache(1024)
def lines(text, size, bold, width):
  font = gui_app.font(FontWeight.BOLD if bold else FontWeight.MEDIUM)
  result = []
  for paragraph in str(text).splitlines():
    line = ''
    for word in paragraph.split():
      if line and measure_text_cached(font, line + ' ' + word, size, 0).x > width:
        result.append(line)
        line = ''
      if measure_text_cached(font, word, size, 0).x > width:
        if line:
          result.append(line)
        line = ''
        for char in word:
          if line and measure_text_cached(font, line + char, size, 0).x > width:
            result.append(line)
            line = ''
          line += char
      else:
        line = (line + ' ' + word).strip()
    result.append(line)
  return tuple(result)


def row(item):
  if getattr(item, 'trial_row', False) or not isinstance(item, BigButton):
    return
  # Preserve specialized paint, including download progress and confirmation graphics.
  if type(item)._render not in (BigButton._render, GreyBigButton._render):
    return
  if type(item)._draw_content not in (BigButton._draw_content, BigToggle._draw_content, BigMultiToggle._draw_content):
    return
  if type(item)._draw_subtitle is not BigButton._draw_subtitle:
    return
  is_action = not isinstance(item, GreyBigButton)
  from .umbra_controls import binary_state, draw_state

  switch = binary_state(item) is not None
  item.trial_row = True
  key = None
  body_size = 22

  def layout():
    nonlocal key, title, value, h, body_size
    if key == (item.text, item.value):
      return
    key = (item.text, item.value)
    text = " ".join(str(getattr(item, "trial_title", item.text)).split())
    decorated = not getattr(item, 'model_card', False) and bool(text)
    title = lines(text[:1].upper() + text[1:], 29, True, (410 if switch else 455) - (45 if decorated else 0))
    for body_size in range(22, 15, -1):
      value = lines(str(item.value), body_size, False, 465)
      h = max(100, 22 + len(title) * 31 + len(value) * (body_size + 2))
      if h <= 224:
        break
    item.set_rect(rl.Rectangle(item.rect.x, item.rect.y, 516, h))

  def render(_):
    layout()
    x, y = round(item.rect.x), round(item.rect.y)
    card(rl.Rectangle(x, y, 516, h), secondary=not is_action, pressed=item.is_pressed)
    pos = y + 10 if value else y + (h - len(title) * 31) / 2
    if getattr(item, 'family', None):
      from .model_family import paint

      paint(item, x, y)
      pos = y + 39
    else:
      lead = 0
      if not getattr(item, 'model_card', False) and item.text:
        from .menu_icons import draw_label

        if hasattr(item, 'vehicle_mark'):
          rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(x + 12, y + 11, 36, 26), 0.25, 6, 1, ICON_PURPLE)
          rl.draw_text_ex(gui_app.font(FontWeight.BOLD), item.vehicle_mark, rl.Vector2(x + 15, y + 16), 15, 0, ICON_PURPLE)
        else:
          draw_label(item.text, x + 14, y + 10, 32, ICON_PURPLE if item.enabled else DISABLED)
        lead = 44
      for s in title:
        rl.draw_text_ex(gui_app.font(FontWeight.BOLD), s, rl.Vector2(x + 16 + lead, pos), 29, 0, INK if item.enabled else DISABLED)
        pos += 31
    for s in value:
      rl.draw_text_ex(gui_app.font(FontWeight.MEDIUM), s, rl.Vector2(x + 16, pos), body_size, 0, SECONDARY)
      pos += body_size + 2
    if switch:
      draw_state(binary_state(item), x + 451, y + h / 2 - 20, item.enabled and is_action)
    elif is_action and item.enabled:
      for ya, yb, xa, xb in ((-5, 0, 0, 5), (0, 5, 5, 0)):
        rl.draw_line_ex(rl.Vector2(x + 487 + xa, y + h / 2 + ya), rl.Vector2(x + 487 + xb, y + h / 2 + yb), 2, ICON_PURPLE)

  title = value = ()
  h = 0
  layout()
  item._render = render


def style(scroller):
  add = scroller.add_widget

  def add_row(item):
    if isinstance(item, InfoLayoutMici):

      def metadata(rect):
        left, top = round(rect.x), round(rect.y)
        values = (item.subtext1.text, item.subtext2.text)
        wrapped = [lines(v, 22, False, 232) for v in values]
        height = max(80, 40 + max(map(len, wrapped)) * 26)
        if item.rect.height != height:
          item.set_rect(rl.Rectangle(left, top, 516, height))
        for index, (title, parts) in enumerate(zip((item.title1.text, item.title2.text), wrapped, strict=True)):
          x = left + 16 + index * 256
          from .menu_icons import draw_label

          draw_label(title, x, top + 7, 21, ICON_PURPLE)
          rl.draw_text_ex(gui_app.font(FontWeight.BOLD), title.capitalize(), rl.Vector2(x + 29, top + 7), 21, 0, SECONDARY)
          for j, part in enumerate(parts):
            rl.draw_text_ex(gui_app.font(FontWeight.MEDIUM), part, rl.Vector2(x, top + 34 + j * 26), 22, 0, rl.WHITE)

      item.set_rect(rl.Rectangle(0, 0, 516, 80))
      item._render = metadata
    row(item)
    add(item)

  scroller.add_widget = add_row

  def add_many(items):
    if len(items) >= 2 and type(items[0]).__name__ == "SoftwareInfoLayoutMici" and type(items[1]).__name__ == "CheckUpdateButton":
      items = [items[1], items[0], *items[2:]]
    i = 0
    while i < len(items):
      first = items[i]
      if i + 1 < len(items) and all(type(c).__name__ == 'BigCircleParamControl' for c in items[i : i + 2]):
        add(AccessPair(items[i : i + 2]))
        i += 2
        continue
      if i + 1 < len(items) and type(first) is BigButton and first.text.endswith((' −', ' -')):
        second = items[i + 1]
        if type(second) is BigButton and second.text == first.text[:-1] + '+' and first.value == second.value:
          add(StepRow(first, second))
          i += 2
          continue
      add_row(first)
      i += 1

  scroller.add_widgets = add_many


class CardPage(Widget):
  def __init__(self, items, width):
    super().__init__()
    self.set_rect(rl.Rectangle(0, 0, width, 240))
    self.items = items

  def _render(self, r):
    total = sum(item.rect.height for item in self.items) + 8 * (len(self.items) - 1)
    y = r.y + max(6, (232 - total) / 2)
    for item in self.items:
      item.set_parent_rect(self._parent_rect)
      item.render(rl.Rectangle(round(r.x + (r.width - item.rect.width) / 2), round(y), item.rect.width, item.rect.height))
      y += item.rect.height + 8


class ReadingPage(NavWidget):
  BACK_TOUCH_AREA_PERCENTAGE = 0.16

  def __init__(self, **kwargs):
    super().__init__()
    self._nav_bar.set_rect(rl.Rectangle(0, 0, 70, 5))
    # The owners update a flat collection of original controls. Only the deck scrolls.
    self.list = self._child(Scroller(horizontal=True, spacing=0, pad=0, snap_items=True, scroll_indicator=False, edge_shadows=False))
    self.list.set_enabled(lambda: self.enabled and not self.is_dismissing)
    self._scroller = Scroller(**kwargs)._scroller
    self._scroller.scroll_panel = self.list._scroller.scroll_panel
    self._scroller.set_enabled(lambda: self.enabled and not self.is_dismissing)
    style(self._scroller)
    self._spread_key = None

  def render_cards(self, rect, items):
    deck = self.list._scroller
    key = (rect.width, tuple((item, item.rect.height) for item in items if item.is_visible))
    if key != self._spread_key:
      self._spread_key = key
      deck.items.clear()
      group = []
      used = 0
      for item, height in key[1]:
        if group and used + height > 224:
          deck.add_widget(CardPage(group, rect.width))
          group = []
          used = 0
        group.append(item)
        used += height + 8
      if group:
        deck.add_widget(CardPage(group, rect.width))
      lower = -max(0, len(deck.items) - 1) * rect.width
      deck.scroll_panel.set_offset(max(lower, min(0, deck.scroll_panel.get_offset())))
    self.list.render(rect)
    page_lines(rect, len(deck.items), deck.scroll_panel.get_offset())

  def _render(self, rect):
    self.render_cards(rect, self._scroller.items)


def model_progress_card(model, data):
  from math import cos, tau
  from time import monotonic
  import re
  from .menu_theme import progress_bar

  detail = data.get('downloadProgress') or {}
  phase = detail.get('phase', 'downloading')
  total = detail.get('total') or 0
  percent = None
  if phase == 'downloading':
    if total > 0:
      percent = min(100, max(0, int(100 * (detail.get('received') or 0) / total)))
    elif not detail:
      match = re.search(r'(\d{1,3})%', data.get('progress', ''))
      if match:
        percent = min(100, int(match[1]))
  model_id = detail.get('model') or data.get('modelToDownload')
  name = next((m['label'] for m in data['models'] if m['value'] == model_id), 'Model')
  title = 'Downloading' if phase == 'downloading' else phase.capitalize()
  item = model._grey_card(title + (f' · {percent}%' if percent is not None else ''), name)
  item.model_card = True
  row(item)
  original = item._render

  def render(rect):
    original(rect)
    progress_bar(
      rl.Rectangle(item.rect.x + 16, item.rect.y + item.rect.height - 15, 484, 8), percent, (1 - cos(tau * monotonic() / 2.2)) / 2 if percent is None else 0
    )

  item._render = render
  return item


def install_rows():
  # Replace the presentation factory in owned panels only. Action callbacks, validators,
  # confirmations, translations and widget state all stay with their existing owners.
  from openpilot.starpilot.ui import models_compact as model

  overview = model.ModelsCompact._overview

  def overview_cards(self, page, state, data):
    cards = overview(self, page, state, data)
    by_title = {c.text: c for c in cards if type(c) is BigButton}
    first = [by_title[k] for k in ('active small', 'active big', 'all models') if k in by_title]
    if len(first) != 3:
      return cards
    small, big, browse = first
    if not data.get('activeBigModel') and not data.get('jetlinkBig'):
      big.set_value('Use small model')
    randomizer = by_title.get('model randomizer')
    if randomizer:
      randomizer.umbra_binary = bool(data.get('randomizer'))
    summary = data['summary']
    for button, field in ((small, 'activeSmallModel'), (big, 'activeBigModel')):
      selected = next((m['label'] for m in data['models'] if m['value'] == data.get(field)), None)
      if selected:
        button.set_value(selected)
    browse.trial_title = 'Model library'
    browse.set_text('Model library')
    browse.set_value(f"{summary['installed']} installed · {summary['total']} in catalog")
    header = model._grey_card('Model settings', 'Selection applies at next start')
    progress = [model_progress_card(model, data)] if data.get('downloading') else []
    return progress + [ModelPair((small, big)), browse, header] + [c for c in cards if c not in first and c.text not in ('model selection', 'model manager')]

  model.ModelsCompact._overview = overview_cards
  from openpilot.selfdrive.ui.mici.widgets.dialog import BigInputDialog

  details = model.ModelsCompact._details

  def detail_cards(self, page, data):
    cards = details(self, page, data)
    current = (data.get('downloadProgress') or {}).get('model') or data.get('modelToDownload')
    selected = next((m for m in data['models'] if m['value'] == page.model_id), None)
    primary = next((c for c in cards if c.text in ('download model', 'set active small', 'set active big')), None)
    if selected:
      from .model_family import configure

      configure(cards[0], selected)
      cards[0].family_detail = True
    if primary is not None:
      cards.remove(primary)
      cards.insert(1, primary)
    if data.get('downloading') and current == page.model_id:
      cards.insert(0, model_progress_card(model, data))
    elif selected and selected.get('installed'):
      cards[0].set_value('Installed · ' + cards[0].value)
    if selected and selected.get('navAware') is True:
      cards.insert(2, model._grey_card('navigation aware', (selected.get('navInfo') or 'takes your route map as an input') + ' Needs navigation model inputs on and a route.'))
    return cards

  model.ModelsCompact._details = detail_cards
  catalog = model.ModelsCompact._catalog

  def library(self, page, data):
    from .model_family import configure

    def decorate(cards):
      by_name = {}
      for entry in data['models']:
        by_name.setdefault(model._display_text(entry.get('label', entry['value'])), entry)
      for button in cards:
        selected = by_name.get(getattr(button, 'trial_title', None))
        if selected:
          configure(button, selected)
      return cards

    if page.profile:
      return decorate(catalog(self, page, data))
    query = getattr(page, 'search', '')
    filtered = data
    if query:
      filtered = data | {'models': [m for m in data['models'] if query.casefold() in m['label'].casefold() or query.casefold() in m['value'].casefold()]}
    header, sort, *choices = decorate(catalog(self, page, filtered))
    search = BigButton('Find model', query or 'All models')

    def apply(text):
      if gui_app.get_active_widget() is not page:
        return
      page.search = text.strip()
      self._populate(page, self.session.model_snapshot(), self._snapshot())
      page._scroller.scroll_panel.set_offset(0)

    search.set_click_callback(lambda: gui_app.push_widget(BigInputDialog('Find a model', query, minimum_length=0, confirm_callback=apply)))
    return [ModelPair((search, sort), ('Find model', 'Sort & filter')), *choices]

  model.ModelsCompact._catalog = library


class ModelPair(Widget):
  """Inline original buttons in a shared row. Each button keeps its own guards and callback."""

  def __init__(self, buttons, labels=('Small model', 'Big model')):
    super().__init__()
    self.buttons = buttons
    for button in buttons:
      self._child(button)
    self.names = [lines(str(b.value), 26, True, 219) for b in buttons]
    self.height = max(115, 60 + 32 * max(map(len, self.names)))
    self.set_rect(rl.Rectangle(0, 0, 516, self.height))
    for index, button in enumerate(buttons):

      def paint(rect, i=index, b=button):
        x, y = round(rect.x), round(rect.y)
        card(rect, secondary=i == 0, pressed=b.is_pressed)
        from .menu_icons import draw_label

        draw_label(labels[i], x + 14, y + 10, 23, ICON_PURPLE)
        rl.draw_text_ex(gui_app.font(FontWeight.MEDIUM), labels[i], rl.Vector2(x + 46, y + 11), 21, 0, ICON_PURPLE)
        for j, s in enumerate(self.names[i]):
          rl.draw_text_ex(gui_app.font(FontWeight.BOLD), s, rl.Vector2(x + 15, y + 44 + 32 * j), 26, 0, rl.WHITE if b.enabled else DISABLED)

      button._render = paint
      button.set_touch_valid_callback(lambda: self.enabled and self._touch_valid())

  def _render(self, rect):
    for i, b in enumerate(self.buttons):
      b.set_parent_rect(self._parent_rect)
      b.render(rl.Rectangle(rect.x + i * 261, rect.y, 255, self.height))


class StepRow(Widget):
  def __init__(self, minus, plus):
    super().__init__()
    self.buttons = (self._child(minus), self._child(plus))
    self.name = minus.text[:-2]
    self.title = lines(self.name[:1].upper() + self.name[1:], 27, True, 238)
    self.value = lines(minus.value, 21, False, 284)
    self.height = max(100, 22 + 32 * len(self.title) + 25 * len(self.value))
    self.set_rect(rl.Rectangle(0, 0, 516, self.height))
    for i, b in enumerate(self.buttons):
      b.set_touch_valid_callback(lambda: self.enabled and self._touch_valid())

      def paint(rect, index=i, button=b):
        x, y = round(rect.x + rect.width / 2), round(rect.y + rect.height / 2)
        rl.draw_rectangle_rounded(rl.Rectangle(rect.x + 2, rect.y + 3, rect.width - 4, rect.height - 6), 0.22, 6, PRESSED if button.is_pressed else BASE)
        ink = INK_STEP if button.enabled else DISABLED
        rl.draw_rectangle(x - 11, y - 2, 22, 4, ink)
        if index:
          rl.draw_rectangle(x - 2, y - 11, 4, 22, ink)

      b._render = paint

  def _render(self, rect):
    rl.draw_rectangle_rounded(rect, 0.16, 6, HEADER)
    x, y = round(rect.x + 15), round(rect.y + 10)
    from .menu_icons import draw_label

    draw_label(self.name, x, y, 30, ICON_PURPLE)
    for s in self.title:
      rl.draw_text_ex(gui_app.font(FontWeight.BOLD), s, rl.Vector2(x + 41, y), 27, 0, rl.WHITE)
      y += 32
    for s in self.value:
      rl.draw_text_ex(gui_app.font(FontWeight.MEDIUM), s, rl.Vector2(x, y), 21, 0, SECONDARY)
      y += 25
    for i, b in enumerate(self.buttons):
      b.set_parent_rect(self._parent_rect)
      b.render(rl.Rectangle(rect.x + 316 + i * 100, rect.y, 100, self.height))


INK_STEP = ICON_PURPLE


class AccessPair(Widget):
  def __init__(self, controls):
    super().__init__()
    self.controls = [self._child(c) for c in controls]
    self.set_rect(rl.Rectangle(0, 0, 516, 152))
    for c in self.controls:
      c.set_touch_valid_callback(lambda: self.enabled and self._touch_valid())

  def _render(self, rect):
    for i, c in enumerate(self.controls):
      c.set_parent_rect(self._parent_rect)
      c.render(rl.Rectangle(rect.x + i * 261, rect.y, 255, rect.height))
