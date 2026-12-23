"""Umbra recorded-drive browser. Transport and replay ownership remain native."""

from functools import lru_cache
from openpilot.starpilot.ui.replay_settings import ReplayPage, route_date, FeatureUiAction
from openpilot.starpilot.ui.presentation import Profile
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, GreyBigButton
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached
from .menu_theme import rl, card, LOW, SURFACE, MUTED, INK, SECONDARY, ICON_PURPLE
from .menu_rows import lines


def text(s, x, y, size, ink, bold=False):
  rl.draw_text_ex(gui_app.font(FontWeight.BOLD if bold else FontWeight.MEDIUM), s, rl.Vector2(round(x), round(y)), size, 0, ink)


@lru_cache(512)
def fit(s, size, width, bold=False):
  font = gui_app.font(FontWeight.BOLD if bold else FontWeight.MEDIUM)
  if measure_text_cached(font, s, size, 0).x <= width:
    return s
  for i in range(len(s) - 1, -1, -1):
    clipped = s[:i].rstrip() + '…'
    if measure_text_cached(font, clipped, size, 0).x <= width:
      return clipped
  return ''


def sign(kind, x, y, size, ink):
  def p(a, b):
    return rl.Vector2(x + a * size / 24, y + b * size / 24)

  if kind == 'route':
    for a, b in (((4, 18), (10, 12)), ((10, 12), (16, 13)), ((16, 13), (20, 6))):
      rl.draw_line_ex(p(*a), p(*b), size * 0.075, ink)
    for a, b in ((4, 18), (20, 6)):
      rl.draw_circle_v(p(a, b), size * 0.115, ink)
  elif kind == 'segment':
    for i, h in enumerate((10, 17, 13)):
      rl.draw_rectangle_rounded(rl.Rectangle(x + (2 + 8 * i) * size / 24, y + (24 - h) * size / 48, size / 5, h * size / 24), 0.35, 5, ink)
  else:
    rl.draw_line_ex(p(4, 4), p(4, 20), size * 0.08, ink)
    rl.draw_triangle(p(8, 4), p(8, 20), p(22, 12), ink)


class RouteSpread(Widget):
  def __init__(self, rows):
    super().__init__()
    self.rows = rows
    self.set_rect(rl.Rectangle(0, 0, 536, 184))
    for row in rows:
      self._child(row)
      row.set_touch_valid_callback(lambda: self.enabled and self._touch_valid())

  def _render(self, r):
    for i, row in enumerate(self.rows):
      row.set_parent_rect(self._parent_rect)
      row.render(rl.Rectangle(r.x + 8, r.y + i * 90, 520, 84))


def compact_cards(self):
  rows = self._rows()
  stamp = (rows, self.controller.busy, self.controller.error)
  if stamp == self.card_signature or any(e.left_down for e in gui_app.mouse_events):
    return
  self.card_signature = stamp
  controls = []

  def add(label, detail, reason, row):
    action = row is not None and bool(row.actions)
    b = BigButton(label, detail) if action else GreyBigButton(label, detail)
    if action:
      b.disabled_reason = "Wait for replay to finish loading." if self.controller.busy else row.reason
      b.set_enabled(row.available and not self.controller.busy)
      b.set_click_callback(lambda: self._action(FeatureUiAction('action', row=row)))

    def paint(_):
      rect = _
      x, y = rect.x, rect.y
      card(rect, secondary=False, pressed=b.is_pressed)
      sign('route', x + 13, y + 24, 34, ICON_PURPLE if action else MUTED)
      text(fit(label, 26, 422, True), x + 61, y + 8, 26, INK, True)
      parts = [detail.replace('\n', ' · ').replace(' - ', ' · '), reason]
      sub = ' · '.join(v for v in parts if v)
      text(fit(sub, 19, 422), x + 61, y + 48, 19, MUTED)
      if action:
        cx, cy = x + rect.width - 25, y + rect.height / 2
        color = ICON_PURPLE if b.enabled else MUTED
        rl.draw_line_ex(rl.Vector2(cx - 3, cy - 6), rl.Vector2(cx + 3, cy), 2.5, color)
        rl.draw_line_ex(rl.Vector2(cx + 3, cy), rl.Vector2(cx - 3, cy + 6), 2.5, color)

    b._render = paint
    controls.append(b)

  for row in rows:
    add(row.label, row.value, row.reason, row)
  if self.controller.error:
    add('Replay unavailable', self.controller.error, '', None)
  sc = self.cards._scroller
  sc._spacing = sc._pad = 0
  sc._show_scroll_indicator = sc._edge_shadows = False
  sc.items.clear()
  sc.add_widgets([RouteSpread(controls[i : i + 2]) for i in range(0, len(controls), 2)])
  last = -536 * max(0, len(sc.items) - 1)
  if sc.scroll_panel.get_offset() < last:
    sc.scroll_panel.set_offset(last)
    sc._item_pos_filter.x = last


def route_list(self, rect):
  compact_cards(self)
  x, y = rect.x, rect.y
  text('Recorded routes', x + 13, y + 10, 27, INK, True)
  if self.controller.routes:
    sub = f'{len(self.controller.routes)} · Newest first'
    width = measure_text_cached(gui_app.font(FontWeight.MEDIUM), sub, 18, 0).x
    text(sub, x + 522 - width, y + 17, 18, MUTED)
  self.cards.render(rl.Rectangle(x, y + 48, 536, 184))
  sc = self.cards._scroller
  n = len(sc.items)
  if n > 1:
    extent = min(68, n * 12)
    x = round(x + (536 - extent) / 2)
    rl.draw_rectangle_rounded(rl.Rectangle(x, y + 233, extent, 3), 1, 4, LOW)
    t = min(1, max(0, -sc.scroll_panel.get_offset() / (536 * (n - 1))))
    thumb = max(8, extent / n)
    rl.draw_rectangle_rounded(rl.Rectangle(x + (extent - thumb) * t, y + 233, thumb, 3), 1, 4, ICON_PURPLE)


BOUNDS = {'More': (446, 8, 82, 48), 'Choose segment': (8, 163, 223, 69), 'Play from beginning': (239, 163, 289, 69)}


def detail(self):
  c = self.controller
  route = c.detail or {}
  calendar, clock, zone, source = route_date(route, self.profile, self.clock24_hour)
  identifier = route.get('routeId') or c.selected_route or ''
  name = route.get('displayName') or identifier
  named = bool(name and name != identifier)
  heading = name if named else calendar if clock else 'Recorded route'
  date = ' · '.join(x for x in (source, calendar if named or not clock else '', f'{clock} {zone}'.strip()) if x)
  count = route.get('segmentCount', 0)
  count_label = f"{count} segment" + ('' if count == 1 else 's')
  reason = c.error or ('Loading route details...' if c.busy else route.get('reason'))
  if reason and not c.error and not c.busy and not route.get('playable') and 'Choose another route' not in reason:
    reason = reason.rstrip('. ') + '. Choose another route.'
  if not reason and not self._play_available():
    reason = 'Replay is available while offroad and no other player is active'
  if not reason and route.get('segments') is not None and len(self._segments()) != count:
    reason = f'{len(self._segments())} of {count} available to play'
  self.detail_message = '\n\n'.join(
    p for p in (heading, date, identifier, count_label, reason, 'Replay timeline: green Chill; cyan AOL; orange End to End; red alerts; yellow bookmarks.') if p
  )
  rl.draw_rectangle(0, 0, 536, 240, rl.BLACK)
  text(fit(heading, 26, 422, True), 12, 14, 26, INK, True)
  rl.draw_rectangle_rounded(rl.Rectangle(8, 65, 520, 88), 0.2, 8, LOW)
  if reason:
    text(fit(date + ' · ' + count_label, 18, 484), 22, 72, 18, MUTED)
    wrapped = lines(reason, 21, False, 490)
    for i, line in enumerate(wrapped[:2]):
      text(fit(line + ('…' if i == 1 and len(wrapped) > 2 else ''), 21, 490), 22, 98 + i * 22, 21, INK)
  else:
    text(fit(date + ' · ' + count_label, 22, 488), 22, 76, 22, INK)
    text(fit(identifier, 18, 488), 22, 113, 18, MUTED)
  for label, bounds, enabled, _ in self._detail_buttons():
    bx, by, bw, bh = bounds
    pressed = self.press and self.press[2] == label
    if by < 60:
      rl.draw_rectangle_rounded(rl.Rectangle(bx, by, bw, bh), 0.35, 8, SURFACE)
      text(label, bx + 9, by + 12, 20, ICON_PURPLE, True)
    else:
      if enabled:
        card(rl.Rectangle(*bounds), secondary=label.startswith('Play'), pressed=bool(pressed))
      else:
        rl.draw_rectangle_rounded(rl.Rectangle(*bounds), 0.3, 8, LOW)
      sign(
        'play' if label.startswith('Play') else 'segment',
        bx + 10,
        by + 20,
        28,
        SECONDARY if enabled and label.startswith('Play') else ICON_PURPLE if enabled else MUTED,
      )
      text(label, bx + 46, by + 20, 20, INK if enabled else MUTED, True)


def install():
  if getattr(ReplayPage, '_umbra_browser', False):
    return
  original_render = ReplayPage._render
  original_detail = ReplayPage._render_detail
  original_buttons = ReplayPage._detail_buttons

  def render(self, rect):
    if self.profile == Profile.COMPACT and self.page == 'routes' and self.cards is not None:
      return route_list(self, rect)
    return original_render(self, rect)

  def render_detail(self):
    if self.profile == Profile.COMPACT:
      return detail(self)
    return original_detail(self)

  def buttons(self):
    options = original_buttons(self)
    if self.profile != Profile.COMPACT:
      return options
    return tuple((label, BOUNDS[label], enabled, action) for label, _, enabled, action in options if label in BOUNDS)

  ReplayPage._render = render
  ReplayPage._render_detail = render_detail
  ReplayPage._detail_buttons = buttons
  ReplayPage._umbra_browser = True
