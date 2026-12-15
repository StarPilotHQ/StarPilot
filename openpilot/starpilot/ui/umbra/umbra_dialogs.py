"""Umbra forms, swipe confirmations, and reading sheets in the private C4 preview."""

import math

from openpilot.starpilot.ui.raylib import rl
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.scroller import Scroller
from .menu_icons import texture
from .menu_rows import lines
from .menu_theme import page_lines, card, ICON_PURPLE, INK, LOW, MUTED, SECONDARY, SURFACE


def text(value, x, y, size, color=INK, bold=False):
  font = gui_app.font(FontWeight.BOLD if bold else FontWeight.MEDIUM)
  rl.draw_text_ex(font, value, rl.Vector2(round(x), round(y)), size, 0, color)


def width(value, size, bold=False):
  return measure_text_cached(gui_app.font(FontWeight.BOLD if bold else FontWeight.MEDIUM), value, size, 0).x


def mark(icon, x, y, size, ink):
  scale = size / max(1, icon.width, icon.height)
  rl.draw_texture_ex(icon, rl.Vector2(round(x + (size - scale * icon.width) / 2), round(y + (size - scale * icon.height) / 2)), 0, scale, ink)


def corner(rect, radius, ink):
  rl.draw_rectangle_rounded(rect, min(1, 2 * radius / rect.height), 8, ink)


def masked(self):
  raw = self._keyboard.text()
  candidate = self._keyboard.get_candidate_character() or ''
  return ('•' * len(raw), '•' if candidate else '') if self._password_mode else (raw, candidate)


def render_form(self, _):
  r = self.rect
  top = r.y + 7
  # Native input owns the keyboard from y=70 down, including its expanding key preview.
  header_h = r.height - self._keyboard.get_keyboard_height()
  submit = rl.Rectangle(r.x + 8, top, 67, header_h - 12)
  erase = rl.Rectangle(r.x + r.width - 72, top, 64, header_h - 12)
  field = rl.Rectangle(r.x + 84, top, r.width - 165, header_h - 12)
  active = self._text_valid(self._keyboard.text())
  # Native Enter and Backspace accept taps only at full alpha. Umbra shows them immediately.
  self._enter_img_alpha.x = 255 if active else 0
  self._backspace_img_alpha.x = 255 if self._keyboard.text() else 0
  self._top_left_button_rect = rl.Rectangle(r.x, r.y, 80, header_h)
  self._top_right_button_rect = rl.Rectangle(erase.x - 4, r.y, r.width + r.x - erase.x + 4, header_h)
  corner(submit, 12, SURFACE if not active else rl.Color(37, 77, 77, 255))
  color = SECONDARY if active else MUTED
  ax, ay = submit.x + 34, submit.y + submit.height / 2
  for a, b in (((-12, 0), (11, 0)), ((2, -9), (11, 0)), ((11, 0), (2, 9))):
    rl.draw_line_ex(rl.Vector2(ax + a[0], ay + a[1]), rl.Vector2(ax + b[0], ay + b[1]), 3, color)
  corner(field, 10, LOW)
  hint = self._hint_label.text.rstrip('.…').strip()
  shown, preview = masked(self)
  occupied = bool(shown or preview)
  hint_size = 17 if occupied else 24
  while hint_size > 13 and width(hint, hint_size, True) > field.width - 20:
    hint_size -= 1
  text(hint, field.x + 10, top + 3 if occupied else top + (field.height - hint_size) / 2, hint_size, ICON_PURPLE, True)
  viewport = rl.Rectangle(field.x + 10, top + 22, field.width - 20, field.height - 22)
  size = 27
  total = width(shown + preview, size)
  x = viewport.x + min(0, viewport.width - total - 5)
  rl.begin_scissor_mode(int(viewport.x), int(viewport.y), int(viewport.width), int(viewport.height))
  text(shown, x, viewport.y + 1, size)
  if preview:
    text(preview, x + width(shown, size), viewport.y + 1, size, MUTED)
  a = round(120 + 115 * math.sin(rl.get_time() * 6))
  if occupied:
    rl.draw_rectangle(round(x + total + 2), round(viewport.y + 3), 2, 22, rl.Color(77, 232, 232, a))
  rl.end_scissor_mode()
  corner(erase, 12, LOW)
  mark(self._backspace_img, erase.x + 18, erase.y + (erase.height - 30) / 2, 30, INK if shown else MUTED)
  self._keyboard.render(r)


def title_layout(title, max_width, max_height):
  for size in (35, 32, 29, 26, 23, 20, 18):
    chunks = lines(title, size, True, max_width)
    if all(width(word, size, True) <= max_width for word in title.split()) and len(chunks) * (size + 2) <= max_height:
      return size, chunks
  return size, chunks


def draw_confirmation(self, _):
  r = self.rect
  slider = self._slider
  danger = self._umbra_danger
  title = slider._label.text
  accent = rl.Color(255, 159, 170, 255) if danger else SECONDARY
  box = rl.Rectangle(r.x + 8, r.y + 8, r.width - 16, 116)
  card(box, secondary=not danger)
  mark(slider._icon, box.x + 18, box.y + 33, 50, accent)
  size, chunks = title_layout(title, int(box.width - 108), 98)
  y = box.y + (box.height - len(chunks) * (size + 2)) / 2
  for line in chunks:
    text(line, box.x + 88, y, size, INK, True)
    y += size + 2
  slider.render(rl.Rectangle(r.x, r.y + 131, r.width, r.height - 139))


def draw_slide(slider, rect, danger):
  accent = rl.Color(255, 159, 170, 255) if danger else SECONDARY
  r = slider.rect
  track = rl.Rectangle(r.x + 8, r.y, r.width - 16, r.height)
  corner(track, 16, LOW)
  fraction = slider.slider_percentage
  # Match the stock 180px drag origin and 340px travel from the exact same native slider.
  start_x = track.x + track.width - slider._circle_bg_txt.width
  x = start_x + slider._scroll_x_circle_filter.x
  thumb = rl.Rectangle(x + 4, track.y + 5, slider._circle_bg_txt.width - 8, track.height - 10)
  label = 'Slide left to confirm'
  alpha = max(0, round(255 * (1 - min(1, fraction * 2))))
  if alpha:
    text(label, track.x + 23, track.y + track.height / 2 - 14, 24, rl.Color(MUTED.r, MUTED.g, MUTED.b, alpha))
  corner(thumb, 13, rl.Color(100, 36, 54, 255) if danger else rl.Color(36, 68, 78, 255))
  cx = thumb.x + thumb.width / 2
  cy = thumb.y + thumb.height / 2
  rl.draw_line_ex(rl.Vector2(cx - 19, cy), rl.Vector2(cx + 18, cy), 3, accent)
  for sign in (-1, 1):
    rl.draw_line_ex(rl.Vector2(cx - 20, cy), rl.Vector2(cx - 7, cy + sign * 12), 3, accent)


class Paragraph(Widget):
  def __init__(self, chunks):
    super().__init__()
    self.chunks = chunks
    self.set_rect(rl.Rectangle(0, 0, 334, 240))

  def _render(self, r):
    for i, line in enumerate(self.chunks):
      text(line, r.x + 4, r.y + 12 + i * 29, 24)


def reading_sheet(self, title, body, icon):
  r = self.rect
  signature = (title, body)
  if getattr(self, '_umbra_signature', None) != signature:
    self._umbra_signature = signature
    view = Scroller(horizontal=True, pad=0, spacing=0, snap_items=True, edge_shadows=False, scroll_indicator=False)
    view.set_enabled(lambda: self.enabled and not self.is_dismissing)
    self._umbra_reader = view
    chunks = lines(body, 24, False, 312)
    view._scroller.add_widgets([Paragraph(chunks[i : i + 7]) for i in range(0, len(chunks), 7)])
  side = rl.Rectangle(r.x + 8, r.y + 9, 177, r.height - 18)
  card(side)
  mark(icon or texture(title or 'device info'), side.x + 18, side.y + 20, 42, ICON_PURPLE)
  size, chunks = title_layout(title, 148, 136)
  y = side.y + side.height - 16 - len(chunks) * (size + 2)
  for line in chunks:
    text(line, side.x + 13, y, size, INK, True)
    y += size + 2
  region = rl.Rectangle(r.x + 202, r.y, 334, r.height)
  self._umbra_reader.render(region)
  sc = self._umbra_reader._scroller
  page_lines(region, len(sc.items), sc.scroll_panel.get_offset())


def install():
  from openpilot.selfdrive.ui.mici.widgets.dialog import BigInputDialog, BigConfirmationDialog, BigDialog, SettingDescriptionDialog

  if getattr(BigInputDialog, '_umbra_form', False):
    return
  BigInputDialog._umbra_form = True
  BigInputDialog._render = render_form
  original = BigConfirmationDialog.__init__

  def confirm(self, title, icon, confirm_callback, exit_on_confirm=True, red=False):
    original(self, title, icon, confirm_callback, exit_on_confirm, red)
    self._umbra_danger = red
    self._slider._render = lambda rect: draw_slide(self._slider, rect, red)

  BigConfirmationDialog.__init__ = confirm
  BigConfirmationDialog._render = draw_confirmation
  BigDialog._render = lambda self, rect, /: reading_sheet(self, self._card.text or 'Message', self._card.value, self._card._txt_icon)
  init_description = SettingDescriptionDialog.__init__

  def description(self, title, description, icon=None):
    init_description(self, title, description, icon)
    self._umbra_copy = (title, description, icon)
    self._umbra_description_count = len(self._scroller.items)

  SettingDescriptionDialog.__init__ = description
  render_description = SettingDescriptionDialog._render

  def render(self, rect):
    if len(self._scroller.items) > self._umbra_description_count:
      return render_description(self, rect)
    reading_sheet(self, *self._umbra_copy)

  SettingDescriptionDialog._render = render
