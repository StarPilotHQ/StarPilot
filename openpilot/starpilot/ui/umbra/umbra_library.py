"""Permanent search and sort controls alongside a paginated C4 model catalog."""

from .menu_theme import rl, card, ICON_PURPLE, SECONDARY, MUTED, INK
from .menu_icons import draw_label
from .menu_rows import lines, CardPage
from .menu_theme import page_lines
from .model_family import configure
from openpilot.system.ui.lib.application import gui_app, FontWeight


def write(text, x, y, size, weight, ink):
  rl.draw_text_ex(gui_app.font(weight), text, rl.Vector2(x, y), size, 0, ink)


def install():
  from openpilot.starpilot.ui.models_compact import ModelsCompact, _ModelsPage

  populate = ModelsCompact._populate
  render = _ModelsPage._render

  def setup(self, page, state, data=None):
    page.catalog_rows = ()
    page.live_cards = {}
    page.make_card = None
    page.library_tools = None
    populate(self, page, state, data)
    if getattr(page, 'catalog_rows', ()) and page.profile:
      build_pages(page)
      return
    if page.kind != 'catalog' or page.profile or data is None:
      return
    scroller = page._scroller
    if not scroller.items or not hasattr(scroller.items[0], 'buttons'):
      return
    toolbar = scroller.items.pop(0)
    page.library_tools = toolbar.buttons
    page.library_count = len(page.catalog_rows)
    page.library_matches = len(page.catalog_rows)
    for title, key, button in zip(('Find', 'Sort'), ('Find model', 'Sort & filter'), page.library_tools, strict=False):

      def tool(rect, b=button, label=title, icon=key):
        card(rect, secondary=label == 'Find', pressed=b.is_pressed)
        draw_label(icon, rect.x + 9, rect.y + 8, 23, SECONDARY if label == 'Find' else ICON_PURPLE)
        write(label, rect.x + 42, rect.y + 9, 22, FontWeight.BOLD, INK)
        desc = (page.search if getattr(page, 'search', '') else 'All models') if label == 'Find' else self.SORTS[page.sort_mode].capitalize()
        parts = lines(desc, 16, False, 114)
        write(parts[0], rect.x + 10, rect.y + 41, 16, FontWeight.MEDIUM, INK)

      button._render = tool
      button.set_touch_valid_callback(lambda: page.enabled and not page.is_dismissing)
    for item in scroller.items:
      prepare_choice(item)
    if getattr(page, 'catalog_rows', ()):
      build_pages(page)

  def prepare_choice(item):
    name = getattr(item, 'trial_title', item.text)
    family = getattr(item, 'family', None)
    # Keep full catalog names, tags and family badges, including long custom names.
    for size in (26, 24, 22, 20, 18):
      name_lines = lines(name, size, True, 336)
      detail_lines = lines(item.value, max(16, size - 6), False, 335)
      title_step = 31 if family else size + 4
      detail_step = max(16, size - 6) + 3
      h = 16 + title_step * len(name_lines) + detail_step * len(detail_lines) + (22 if family else 0)
      if h <= 108:
        break
    item.set_rect(rl.Rectangle(0, 0, 360, max(84, h if not family else max(97, h))))

    def choice(rect, b=item, title_lines=name_lines, summary=detail_lines):
      card(rect, pressed=b.is_pressed)
      x, y = round(rect.x + 12), round(rect.y + 9)
      if getattr(b, 'family', None) and len(title_lines) == 1:
        from .model_family import title

        atlas = title(b.family_label, b.family)
        frame = int(rl.get_time() * 30 / 1.8) % 30
        width = min(334, atlas.width * 0.91)
        rl.draw_texture_pro(atlas, rl.Rectangle(0, frame * 38, atlas.width, 38), rl.Rectangle(x, y, width, 34), rl.Vector2(0, 0), 0, rl.WHITE)
        y += 31
      else:
        for part in title_lines:
          write(part, x, y, size, FontWeight.BOLD, INK)
          y += title_step
      for part in summary:
        write(part, x, y, max(16, size - 6), FontWeight.MEDIUM, MUTED)
        y += detail_step
      if getattr(b, 'family', None):
        polaris = b.family == 'polaris'
        write(
          'StarPilot Custom' if polaris else 'Chubbs Custom',
          x,
          y,
          17,
          FontWeight.MEDIUM,
          rl.Color(196, 181, 253, 255) if polaris else rl.Color(255, 210, 142, 255),
        )

    item._render = choice

  def prepare_catalog(page, rows, make_card):
    page.catalog_rows = rows
    page.make_card = make_card
    page.library_matches = len(rows)

  def build_pages(page):
    deck = page.list._scroller
    deck.items.clear()
    page._spread_key = None
    width = 536 if page.profile else 389
    for start in range(0, len(page._scroller.items), 2):
      deck.add_widget(CardPage(page._scroller.items[start : start + 2], width))
    page.first_result = len(deck.items)
    page.static_count = len(page._scroller.items)
    page.live_cards = {}
    page.window = None
    for _ in range(0, len(page.catalog_rows), 2):
      deck.add_widget(CardPage([], width))
    key = (page.sort_mode, getattr(page, 'search', ''))
    if getattr(page, 'order', None) != key:
      deck.scroll_panel.set_offset(0)
    page.order = key
    deck.scroll_panel.set_offset(max(-(len(deck.items) - 1) * width, deck.scroll_panel.get_offset()))

  def fill_window(page, width):
    deck = page.list._scroller
    total = len(page.catalog_rows)
    middle = round(-deck.scroll_panel.get_offset() / width) - page.first_result
    start = max(0, min(2 * (middle - 2), 2 * ((total - 1) // 2 - 4)))
    if start == page.window:
      return
    page.window = start
    keep = range(start, min(total, start + 10))
    for i in tuple(page.live_cards):
      if i not in keep:
        deck.items[page.first_result + i // 2].items = []
        del page.live_cards[i]
    del page._scroller.items[page.static_count :]
    for i in keep:
      if i not in page.live_cards:
        model = page.catalog_rows[i]
        item = page.make_card(model)
        configure(item, model)
        page._scroller.add_widget(item)
        if not page.profile:
          prepare_choice(item)
        page.live_cards[i] = item
      else:
        page._scroller.items.append(page.live_cards[i])
    for i in keep[::2]:
      deck.items[page.first_result + i // 2].items = [page.live_cards[j] for j in range(i, min(i + 2, total))]

  def results(page, rect):
    if not page.catalog_rows:
      page.render_cards(rect, page._scroller.items)
      return
    fill_window(page, rect.width)
    page.list.render(rect)
    deck = page.list._scroller
    page_lines(rect, len(deck.items), deck.scroll_panel.get_offset())

  def draw(self, rect):
    if getattr(self, "catalog_rows", ()) and self.profile:
      return results(self, rect)
    if not getattr(self, 'library_tools', None):
      return render(self, rect)
    x, y = round(rect.x), round(rect.y)
    write('Library', x + 12, y + 13, 28, FontWeight.BOLD, INK)
    write((f'{self.library_matches} found' if getattr(self, 'search', '') else f'{self.library_count} models'), x + 13, y + 47, 18, FontWeight.MEDIUM, MUTED)
    for i, b in enumerate(self.library_tools):
      b.set_parent_rect(rect)
      b.render(rl.Rectangle(x + 10, y + 77 + i * 78, 132, 72))
    results(self, rl.Rectangle(x + 147, y, 389, 240))

  _ModelsPage.prepare_catalog = prepare_catalog
  ModelsCompact._populate = setup
  _ModelsPage._render = draw
