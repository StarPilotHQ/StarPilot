"""Private C4 Vehicle and Developer compositions. The original widgets own each action."""

from functools import lru_cache
from openpilot.starpilot.ui.raylib import rl
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.scroller import Scroller
from .menu_theme import sized_card, page_lines, INK, LOW, MUTED, ICON_PURPLE, SECONDARY
from .menu_icons import draw_label
from .umbra_controls import binary_state, draw_state
from .menu_rows import lines


def card(r, secondary=False, pressed=False):
  # Each scene uses fixed geometry. Blit the cached card at its exact size on RLSW.
  name = 'pressed' if pressed else 'cyan' if secondary else 'violet'
  rl.draw_texture_ex(sized_card(name, round(r.width), round(r.height)), rl.Vector2(round(r.x), round(r.y)), 0, 1, rl.WHITE)


def text(s, x, y, size, color=INK, bold=False):
  rl.draw_text_ex(gui_app.font(FontWeight.BOLD if bold else FontWeight.MEDIUM), str(s), rl.Vector2(x, y), size, 0, color)


def box(r, x, y, w, h):
  return rl.Rectangle(r.x + x, r.y + y, w, h)


@lru_cache(384)
def fit(value, width, size, limit):
  while size > 17:
    rows = lines(value, size, True, width)
    if len(rows) * (size + 2) <= limit:
      break
    size -= 1
  return size, lines(value, size, True, width)


def block(value, r, size, ink=INK):
  size, rows = fit(' '.join(str(value).split()), int(r.width), size, int(r.height))
  for j, line in enumerate(rows):
    text(line, r.x, r.y + j * (size + 2), size, ink, True)


def label(control):
  raw = ' '.join(str(getattr(control, 'trial_title', control.text)).split())
  title = {'ssh keys': 'SSH keys', 'ui debug mode': 'UI debug mode'}.get(raw.lower(), raw[:1].upper() + raw[1:])
  return title.replace('Tesla can ', 'Tesla CAN ').replace(' on tesla ', ' on Tesla ').replace(' aol ', ' AOL ')


def surface(control, r, compact=False):
  ink = INK if control.enabled else MUTED
  card(r, secondary=compact, pressed=control.is_pressed)
  known = binary_state(control)
  title = label(control)
  value = ('On' if known else 'Off') if known is not None else str(control.value)
  draw_label(title, r.x + 12, r.y + 11, 25 if compact else 33, SECONDARY if compact else ICON_PURPLE)
  if known is not None:
    draw_state(known, r.x + r.width - 46, r.y + 4, control.enabled)
  if compact:
    block(title, box(r, 47, 9, r.width - 56, 31), 22, ink)
    if value:
      block(value, box(r, 47, 38, r.width - 58, r.height - 43), 17, MUTED)
  else:
    block(title, box(r, 14, 55, r.width - 25, r.height - 82), 28, ink)
    if value:
      block(value, box(r, 14, r.height - 42, r.width - 25, 36), 17, SECONDARY)


def attach(panel, w):
  panel._child(w)
  if not hasattr(w, "umbra_original_valid"):
    w.umbra_original_valid = w._touch_valid_callback
  owner_valid = w.umbra_original_valid
  # Keep the originating control's validity checks and suppress taps while paging.
  w.set_touch_valid_callback(lambda: panel.enabled and panel._touch_valid() and (owner_valid is None or owner_valid()))
  return w


def render_child(panel, child, r):
  child.set_parent_rect(panel._parent_rect)
  child.render(r)


class Scene(Widget):
  def __init__(self, heading, controls, kind):
    super().__init__()
    self.heading, self.controls, self.kind = heading, controls, kind
    self.set_rect(rl.Rectangle(0, 0, 536, 240))
    if kind == 'identity':
      for c in controls[3:]:
        attach(self, c)
        c._render = self.change_vehicle
    else:
      for c in controls:
        attach(self, c)
    self.details = {}
    if kind == 'tools':
      for c in controls:
        if not hasattr(c, 'text'):
          continue
        if heading == 'Vehicle settings' and len(str(c.value)) > 30:
          from openpilot.selfdrive.ui.mici.widgets.button import BigButton, GreyBigButton
          from .menu_rows import ReadingPage

          detail = attach(self, BigButton('Details', ''))

          def show_detail(source=c):
            view = ReadingPage()
            view._scroller.add_widgets([GreyBigButton(label(source), str(source.value))])
            gui_app.push_widget(view)

          detail.set_click_callback(show_detail)

          def info(rr, b=detail):
            rl.draw_rectangle_rounded(rr, 0.27, 8, LOW if not b.is_pressed else rl.Color(40, 32, 56, 255))
            text('Details', rr.x + 15, rr.y + 13, 20, SECONDARY)
            x, y = rr.x + rr.width - 22, rr.y + rr.height / 2
            for dy in (-5, 5):
              rl.draw_line_ex(rl.Vector2(x, y + dy), rl.Vector2(x + 5, y), 2, SECONDARY)

          detail._render = info
          self.details[c] = detail

          def control(rr, source=c):
            card(rr, pressed=source.is_pressed)
            draw_label(label(source), rr.x + 13, rr.y + 11, 25, ICON_PURPLE)
            value = str(source.value).split('·', 1)[0].strip()
            if len(value) > 18:
              value = value.split()[0]
            state = binary_state(source)
            if state is not None:
              draw_state(state, rr.x + rr.width - 46, rr.y + 4, source.enabled)
            text(value, rr.x + 47, rr.y + 12, 20, SECONDARY)
            block(label(source), box(rr, 13, 44, rr.width - 26, rr.height - 48), 26, INK if source.enabled else MUTED)

          c._render = control
        else:
          c._render = lambda r, c=c: surface(c, r, len(controls) > 2)
    if kind == 'access':
      for c in controls[1:]:
        c._render = lambda r, c=c: surface(c, r, True)

  def change_vehicle(self, r):
    effective, c = self.controls[2:4]
    card(r, True, c.is_pressed)
    draw_label('change vehicle', r.x + 15, r.y + 18, 38, SECONDARY if c.enabled else MUTED)
    block('Change vehicle', box(r, 16, 74, 174, 76), 31, INK if c.enabled else MUTED)
    block('Applies ' + effective.value, box(r, 16, 164, 171, 45), 17, MUTED)

  def _render(self, r):
    if self.kind == 'identity':
      status, saved, effective, *change = self.controls
      hero = box(r, 8, 8, 310, 215)
      card(hero)
      draw_label('reported vehicle', hero.x + 15, hero.y + 17, 36, ICON_PURPLE)
      text('Reported vehicle', hero.x + 61, hero.y + 22, 21, ICON_PURPLE)
      block(status.value, box(hero, 16, 58, 280, 79), 30)
      text('Saved selection', hero.x + 16, hero.y + 144, 16, MUTED)
      block(saved.value, box(hero, 16, 165, 281, 44), 18)
      dest = box(r, 326, 8, 202, 215)
      if change:
        render_child(self, change[0], dest)
      else:
        card(dest, True)
        text('Takes effect', dest.x + 16, dest.y + 24, 20, SECONDARY)
        block(effective.value, box(dest, 16, 66, 166, 88), 26)
    elif self.kind == 'access':
      pair, *actions = self.controls
      render_child(self, pair, box(r, 10, 8, 516, 128))
      for i, c in enumerate(actions):
        render_child(self, c, box(r, 10 + i * 261, 144, 255, 79))
    else:
      text(self.heading, r.x + 12, r.y + 11, 22, ICON_PURPLE, True)
      if len(self.controls) <= 2:
        w = 255 if len(self.controls) == 2 else 516
        for i, c in enumerate(self.controls):
          x = 10 + i * 261
          if c in self.details:
            render_child(self, c, box(r, x, 45, w, 127))
            render_child(self, self.details[c], box(r, x, 177, w, 46))
          else:
            render_child(self, c, box(r, x, 45, w, 178))
      else:
        for i, c in enumerate(self.controls):
          render_child(self, c, box(r, 10 + (i % 2) * 261, 45 + (i // 2) * 91, 255, 85))


def deck(page, r, developer=False):
  items = tuple(c for c in page._scroller.items if c.is_visible)
  if not hasattr(page, 'umbra_deck'):
    page.umbra_deck = page._child(Scroller(horizontal=True, snap_items=True, spacing=0, pad=0, scroll_indicator=False, edge_shadows=False))
    page.umbra_deck.set_enabled(lambda: page.enabled and not page.is_dismissing)
  if getattr(page, 'umbra_items', None) != items:
    page.umbra_items = items
    pages = []
    if developer:
      access = next((c for c in items if type(c).__name__ == 'AccessPair'), None)
      ordered = [c for c in (access, page._ssh_keys_btn, page._cloud_provider_btn) if c in items]
      if access:
        pages.append(Scene('Access', ordered, 'access'))
      else:
        ordered = []
      diagnostics = [c for c in (page._joystick_toggle, page._debug_mode_toggle) if c in items]
      driving = [c for c in (page._alpha_long_toggle, page._always_hold_toggle, page._navigation_toggle) if c in items]
      for title, group in [('Diagnostics', diagnostics), ('Driving', driving), ('System', [c for c in items if c not in (*ordered, *diagnostics, *driving)])]:
        for i in range(0, len(group), 2):
          pages.append(Scene(title, group[i : i + 2], 'tools'))
    else:
      has_change = len(items) > 3 and getattr(items[3], 'text', '') == 'change vehicle'
      n = 4 if has_change else 3
      pages.append(Scene('Vehicle', items[:n], 'identity'))
      rest = items[n:]
      group = []
      for c in rest:
        if hasattr(c, 'text'):
          group.append(c)
          if len(group) == 2:
            pages.append(Scene('Vehicle settings', group, 'tools'))
            group = []
        else:
          if group:
            pages.append(Scene('Vehicle settings', group, 'tools'))
            group = []
          pages.append(Scene('Vehicle settings', [c], 'tools'))
      if group:
        pages.append(Scene('Vehicle settings', group, 'tools'))
    page.umbra_deck._scroller.items.clear()
    page.umbra_deck._scroller.add_widgets(pages)
  page.umbra_deck.render(r)
  sc = page.umbra_deck._scroller
  page_lines(r, len(sc.items), sc.scroll_panel.get_offset())


def directory(page, heading, icon):
  # Fixed contextual rail; scroll just the results. The existing buttons still select/read back.
  items = tuple(page._scroller.items)
  info = items[0] if items and type(items[0]).__name__ == 'GreyBigButton' else None
  results = items[1:] if info else items
  for button in results:
    h = max(65, 12 + len(lines(label(button), 21, True, 304)) * 24 + (24 if button.value else 0))
    button.set_rect(rl.Rectangle(0, 0, 343, h))

    def paint(rr, c=button):
      card(rr, secondary=True, pressed=c.is_pressed)
      block(label(c), box(rr, 11, 6, rr.width - 39, rr.height - (31 if c.value else 12)), 23, INK if c.enabled else MUTED)
      if c.value:
        text(c.value, rr.x + 11, rr.y + rr.height - 26, 17, MUTED)
      if c.enabled:
        x, y = rr.x + rr.width - 20, rr.y + rr.height / 2
        for dy in (-5, 5):
          rl.draw_line_ex(rl.Vector2(x, y + dy), rl.Vector2(x + 5, y), 2, SECONDARY)

    button._render = paint

  def render(r):
    rail = box(r, 8, 8, 161, 215)
    card(rail)
    draw_label(icon, rail.x + 15, rail.y + 20, 45, ICON_PURPLE)
    block(heading, box(rail, 13, 83, 137, 94), 26)
    text('Select a model' if info else 'Select a make', rail.x + 13, rail.y + 179, 18, MUTED)
    page.render_cards(box(r, 176, 0, 353, 240), results)

  page._render = render


def install():
  from openpilot.starpilot.ui.vehicle_compact import VehicleCompact
  from openpilot.selfdrive.ui.mici.layouts.settings.developer import DeveloperLayoutMici

  if getattr(VehicleCompact, 'umbra_layout_installed', False):
    return
  VehicleCompact.umbra_layout_installed = True
  VehicleCompact._render = lambda self, rect: deck(self, rect)
  DeveloperLayoutMici._render = lambda self, rect: deck(self, rect, True)
  for method in ('_open_makes', '_open_models'):
    original = getattr(VehicleCompact, method)

    def open_page(self, *args, _original=original, **kw):
      _original(self, *args, **kw)
      directory(gui_app.get_active_widget(), str(args[0]).title() if args else 'Vehicle makes', 'car model' if args else 'change vehicle')

    setattr(VehicleCompact, method, open_page)
