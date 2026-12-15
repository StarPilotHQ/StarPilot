"""Parked Galaxy access: complete scan target and connection details in one screen."""

from .menu_theme import rl, card, ICON_PURPLE, SECONDARY, INK, MUTED
from .menu_icons import draw_label
from .menu_rows import lines
from openpilot.system.ui.lib.application import gui_app, FontWeight


def paint(page, rect, local):
  x, y = round(rect.x), round(rect.y)
  info = page._address if local else page._remote_address
  qr = page._qr if local else page._remote_qr
  label = 'Local Galaxy' if local else 'Remote Galaxy'
  connected = qr.is_visible and bool(qr._url)
  wide = 282 if connected else 300
  card(rl.Rectangle(x + 8, y + 8, wide, 216), secondary=local)
  draw_label(label, x + 22, y + 24, 40, SECONDARY if local else ICON_PURPLE)

  def text(value, left, top, size, bold=False, ink=INK):
    rl.draw_text_ex(gui_app.font(FontWeight.BOLD if bold else FontWeight.MEDIUM), value, rl.Vector2(left, top), size, 0, ink)

  text(label, x + 23, y + 75, 29, True)
  contents = [str(info.value)]
  if not local and page._remote_state.is_visible:
    contents.append(page._remote_state.value)
  if local and page._name.is_visible:
    contents.append(page._name.value)
  line_y = y + 118
  for value in contents:
    for line in lines(value, 20, False, wide - 32):
      text(line, x + 23, line_y, 20)
      line_y += 25
  if connected:
    from .umbra_connection_details import draw_native_qr

    draw_native_qr(qr, x + wide + 12, y + 2, 536 - wide - 18, 232 if local else 185)
    if local:
      return
  if local:
    draw_label('Wi-Fi', x + 373, y + 73, 74, MUTED)
    return
  button = page._unpair if connected else page._pair
  if not button.is_visible:
    return

  def action(r):
    card(r, secondary=True, pressed=button.is_pressed)
    if r.height > 80:
      draw_label(button.text, r.x + 16, r.y + 22, 39, SECONDARY if button.enabled else MUTED)
    label = button.text[:1].upper() + button.text[1:]
    point = 22
    while r.height <= 80 and point > 16 and len(lines(label, point, True, r.width - 24)) > 1:
      point -= 1
    parts = lines(label, point, True, r.width - 24)
    for i, part in enumerate(parts):
      text(part, r.x + 12, r.y + (78 if r.height > 80 else (r.height - point) / 2) + i * (point + 2), point, True, INK if button.enabled else MUTED)
    if r.height > 80 and button.value:
      text(button.value, r.x + 12, r.y + 148, 17, ink=MUTED)

  button._render = action
  button.set_parent_rect(rect)
  button.render(rl.Rectangle(x + wide + 16, y + (189 if connected else 8), 512 - wide, 44 if connected else 216))
