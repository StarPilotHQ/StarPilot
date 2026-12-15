"""Private C4 Bluetooth presentation. BlueZ ownership and navigation stay native."""

from functools import lru_cache
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.scroller import Scroller
from openpilot.selfdrive.ui.mici.widgets.button import GreyBigButton
from .menu_theme import page_lines, rl, card, INK, MUTED, ICON_PURPLE, SECONDARY
from .menu_rows import lines
from .menu_icons import draw_label, EXACT
from .extra_glyphs import install as install_glyphs


def txt(s, x, y, size, tint=INK, weight=FontWeight.BOLD):
  rl.draw_text_ex(gui_app.font(weight), s, rl.Vector2(round(x), round(y)), size, 0, tint)


@lru_cache(256)
def fit(s, maxsize, maxwidth, maxheight):
  for size in range(maxsize, 15, -1):
    parts = lines(s, size, True, maxwidth)
    if len(parts) * (size + 2) <= maxheight:
      return size, parts
  return size, parts


@lru_cache(64)
def subtitle(s, width):
  return lines(s, 19, False, width)


def title(s, x, y, width, height, size, tint):
  point, parts = fit(s, size, width, height)
  for line in parts:
    txt(line, x, y, point, tint)
    y += point + 2
  return y


def arrow(x, y, ink):
  for delta in (-1, 1):
    rl.draw_line_ex(rl.Vector2(x - 4, y + 5 * delta), rl.Vector2(x + 1, y), 2, ink)


def device_symbol(name):
  key = name.casefold()
  if any(w in key for w in ('speaker', 'headphone', 'buds', 'headset')):
    return 'bluetooth speaker'
  if any(w in key for w in ('phone', 'pixel', 'iphone', 'galaxy', 'mobile')):
    return 'paired handset'
  return 'wireless accessory'


def symbol(item):
  if getattr(item, 'umbra_bt_device', False):
    return device_symbol(item.text)
  if item.text.casefold() in EXACT:
    return item.text
  return device_symbol(item.text) if item.value in ('connected', 'disconnected', 'app connected', 'tap to pair') else item.text


def casing(text):
  return text[:1].upper() + text[1:]


def fill(item, kind, r):
  interactive = not isinstance(item, GreyBigButton) and item._click_callback is not None
  active = item.enabled
  ink = INK if active or not interactive else MUTED
  x, y, w, h = r.x, r.y, r.width, r.height
  role = getattr(item, 'umbra_bt_role', '')
  hero = kind == 'hero'
  action = kind == 'action'
  name = casing(item.text)
  value = item.value
  hue = SECONDARY if hero or role == 'device' else ICON_PURPLE
  card(r, secondary=hero or role == 'device', pressed=interactive and item.is_pressed)
  if kind == 'scanning':
    phase = int(rl.get_time() * 3) % 3
    for i in range(3):
      rl.draw_circle(round(x + 22 + 13 * i), round(y + 31), 4, ICON_PURPLE if i == phase else MUTED)
    txt('Searching…', x + 71, y + 20, 25, INK)
    txt('Nearby devices', x + 71, y + 72, 18, MUTED, FontWeight.MEDIUM)
  elif kind == 'result':
    draw_label(symbol(item), x + 14, y + 17, 39, hue)
    point, parts = fit(name, 25, int(w) - 83, 55)
    # The owner permits 80-character aliases; keep wrapping bounded by the card.
    if len(parts) * (point + 2) > 54:
      point, parts = fit(name, 17, int(w) - 83, 54)
    # Cycle wrapped chunks only for unusually long aliases, retaining every character.
    limit = max(1, int(55 // (point + 2)))
    start = limit * (int(rl.get_time() / 3) % ((len(parts) + limit - 1) // limit)) if len(parts) > limit else 0
    visible = parts[start : start + limit]
    top = y + 12 + (52 - len(visible) * (point + 2)) / 2
    for i, line in enumerate(visible):
      txt(line, x + 71, top + i * (point + 2), point, ink)
    txt('Tap to pair', x + 71, y + 72, 18, hue if active else MUTED, FontWeight.MEDIUM)
  elif kind == 'hero' and item.text == 'pair a device':
    draw_label(symbol(item), x + 20, y + 18, 46, hue)
    end = title(name, x + 19, y + 81, w - 38, 50, 37, ink)
    for i, line in enumerate(subtitle(casing(value), w - 40)):
      txt(line, x + 20, end + 12 + i * 22, 19, hue, FontWeight.MEDIUM)
  elif kind == 'hero':
    draw_label(symbol(item), x + 20, y + 18, 46, hue)
    status = getattr(item, 'umbra_bt_status', '') or casing(value)
    if status:
      txt(status, x + 20, y + 79, 20, hue, FontWeight.MEDIUM)
    title(name, x + 19, y + 108, w - 39, h - 110, 38, ink)
  elif action:
    draw_label(symbol(item), x + 14, y + 12, 27, hue)
    if role == 'device':
      txt(casing(value), x + 50, y + 15, 17, hue, FontWeight.MEDIUM)
    if role == 'radio':
      if value in ('on', 'off'):
        from .umbra_controls import draw_state

        draw_state(value == 'on', x + 59, y + 8, active, 32)
      txt(casing(value), x + 96, y + 14, 19, hue if value == 'on' and active else MUTED, FontWeight.MEDIUM)
    title(name, x + 14, y + 49, w - 28, h - 50, 25, ink)
  else:
    draw_label(symbol(item), x + 16, y + 14, 34, hue)
    label_end = title(name, x + 16, y + 62, w - 32, 74, 30, ink)
    if value:
      title(value, x + 16, label_end + 6, w - 32, max(34, h - (label_end - y) - 15), 21, MUTED)
  if kind != 'result' and interactive and active:
    arrow(x + w - 18, y + (27 if not action else 24), hue)


class Spread(Widget):
  def __init__(self, tiles, layout='pair'):
    super().__init__()
    self.tiles = tiles
    self.layout = layout
    self.set_rect(rl.Rectangle(0, 0, 536, 240))
    for item, kind in tiles:
      self._child(item)
      item.set_touch_valid_callback(lambda: self.enabled and self._touch_valid())
      item._render = lambda r, b=item, k=kind: fill(b, k, r)

  def _render(self, r):
    if self.layout in ('results', 'search_actions'):
      boxes = [(10 + 262 * (i % 2), 12 + 109 * (i // 2), 254, 102) for i in range(len(self.tiles))]
    elif self.layout == 'landing':
      boxes = [(8, 10, 319, 211), (335, 10, 193, 102), (335, 119, 193, 102)]
    else:
      boxes = [(8, 10, 256, 211), (272, 10, 256, 211)] if len(self.tiles) > 1 else [(8, 10, 520, 211)]
    for (b, _), (x, y, w, h) in zip(self.tiles, boxes, strict=False):
      b.set_parent_rect(self._parent_rect)
      b.render(rl.Rectangle(r.x + x, r.y + y, w, h))


def chunks(items):
  return [Spread([(b, 'device') for b in items[i : i + 2]]) for i in range(0, len(items), 2)]


def root_cards(page, items):
  power = next((b for b in items if b.text == 'bluetooth' and not isinstance(b, GreyBigButton)), None)
  pair = next((b for b in items if b.text == 'pair a device'), None)
  if power is None or pair is None:
    return chunks(items)
  power.umbra_bt_role = 'radio'
  rest = [b for b in items if b not in (power, pair)]
  hero = next((b for b in rest if b.value in ('connected', 'app connected')), None)
  if hero is None:
    hero = next((b for b in rest if b.value == 'not responding'), None)
  if hero is None:
    hero = next((b for b in rest if b.text == 'saved devices'), None)
  if hero is None:
    hero = GreyBigButton('No connected device' if power.value == 'on' else 'Bluetooth', power.value if power.value != 'on' else 'Bluetooth on')
  if hero in rest:
    rest.remove(hero)
  hero.umbra_bt_status = casing(hero.value)
  for b in rest:
    if b.value in ('connected', 'disconnected', 'app connected'):
      b.umbra_bt_role = 'device'
  # The device and app sections remain separate. Carry their subtitles onto the
  # retained read-only headers when they contain explanatory content.
  device_header = next((b for b in rest if b.text == 'your devices' and b.value == 'Bluetooth connections'), None)
  if device_header:
    rest.remove(device_header)
  hero.umbra_bt_role = 'device'
  return [Spread([(pair, 'hero'), (hero, 'action'), (power, 'action')], 'landing'), *chunks(rest)]


def install_page(page, mode):
  old = tuple(page._scroller.items)
  if not old:
    return
  pager = getattr(page, '_umbra_bt_pager', None)
  if pager is None:
    pager = page._child(Scroller(horizontal=True, snap_items=True, spacing=0, pad=0, scroll_indicator=False, edge_shadows=False))
    page._umbra_bt_pager = pager
    pager.set_enabled(lambda: page.enabled and not page.is_dismissing)
    pager._scroller.scroll_panel = page._scroller.scroll_panel

    def draw(rect):
      pager.render(rect)
      count = len(pager._scroller.items)
      page_lines(rect, count, pager._scroller.scroll_panel.get_offset())

    page._render = draw
  inner = pager._scroller
  if mode == 'root':
    spreads = root_cards(page, list(old))
  elif mode == 'detail' and len(old) == 3:
    old[0].umbra_bt_device = True
    # Keep the complete Bluetooth address visible when opening details.
    old[0].umbra_bt_status = old[0].value
    spreads = [Spread([(old[0], 'hero'), (old[1], 'action'), (old[2], 'action')], 'landing')]
  else:
    cards = [b for b in old if b.text != 'stop search']
    # An incoming pairing request takes precedence over browsing and scanning.
    pending = [b for b in cards if b.text in ('waiting', 'match this code', 'pairing request', 'code shown on this device', 'enter PIN', 'enter passkey')]
    prompt = (pending[0].text, pending[0].value) if pending else None
    if prompt and prompt != getattr(page, 'umbra_bt_prompt', None):
      pager._scroller.scroll_panel.set_offset(0)
    page.umbra_bt_prompt = prompt
    if pending:
      first = pending[0]
      accept = next((b for b in cards if b.text in ('confirm match', 'allow pairing')), None)
      if first.text == 'waiting':
        accept = next((b for b in cards if b.text == 'cancel pairing'), None)
      privileged = [first] + ([accept] if accept else [])
      cards = privileged + [b for b in cards if b not in privileged]
    results = [b for b in cards if b.value == 'tap to pair']
    if not any(b.text == 'pairing' for b in cards):
      phone = next(b for b in cards if b.text == 'pair phone')
      tiles = [(phone, 'action')]
      scan = next((b for b in cards if b.text == 'find other devices'), None)
      if page.umbra_scanning and not results:
        tiles.append((GreyBigButton('Searching…', ''), 'scanning'))
      elif scan and not page.umbra_scanning:
        tiles.append((scan, 'action'))
      tiles.extend((b, 'result') for b in results)
      tiles.extend((b, 'action') for b in cards if b is not scan and b is not phone and b not in results)
      spreads = [Spread(tiles[i : i + 4], 'results') for i in range(0, len(tiles), 4)]
    else:
      spreads = chunks(cards)
  inner.items.clear()
  inner.add_widgets(spreads)
  offset = inner.scroll_panel.get_offset()
  if offset < -(len(spreads) - 1) * 536:
    inner.scroll_panel.set_offset(-(len(spreads) - 1) * 536)


def install():
  from openpilot.starpilot.ui import bluetooth_compact as module

  t = module.BluetoothCompact
  if getattr(t, 'umbra_layout_installed', False):
    return
  install_glyphs()
  EXACT.update({'paired handset': ('handset', 'bluetooth'), 'wireless accessory': ('bluetooth', 'radio'), 'no connected device': ('bluetooth', 'slash')})
  t.umbra_layout_installed = True
  from . import umbra_discovery

  umbra_discovery.install(t)
  from .umbra_pair_phone import install as install_phone

  install_phone()
  root, pair, detail = t._rebuild, t._rebuild_pairing, t._open_device

  def build(self):
    root(self)
    install_page(self, 'root')

  def pair_page(self):
    pair(self)
    page = self.pairing_page
    page.umbra_scanning = bool((self.status or {}).get('discovering') or self.operation == 'scan' or (self.queued and self.queued[0] == 'scan'))
    for b in page._scroller.items:
      if b.text == 'find other devices':
        umbra_discovery.bind_scan(self, page, b)
      if b.text == 'pair phone':
        open_phone = b._click_callback

        def open_phone_page(open_phone=open_phone):
          open_phone()
          if gui_app.get_active_widget() is not page:
            umbra_discovery.leave(self, page)

        b.set_click_callback(open_phone_page)
    install_page(page, 'pair')

  def open_device(self, address):
    before = gui_app.get_active_widget()
    detail(self, address)
    page = gui_app.get_active_widget()
    if page is not before and type(page) is module.NavScroller:
      install_page(page, 'detail')

  t._rebuild = build
  t._rebuild_pairing = pair_page
  t._open_device = open_device
