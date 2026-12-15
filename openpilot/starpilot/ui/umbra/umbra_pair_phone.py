"""Umbra compact presentation for the native phone-pairing window."""

from openpilot.system.ui.lib.application import FontWeight
from .menu_theme import rl, card, INK, MUTED, ICON_PURPLE, SECONDARY
from .menu_icons import draw_label
from .umbra_bluetooth import txt, fit


def paragraph(value, x, y, width, height, size, color):
  point, wrapped = fit(value, size, width, height)
  limit = max(1, int(height // (point + 2)))
  pages = (len(wrapped) + limit - 1) // limit
  start = (int(rl.get_time() / 3) % pages) * limit if pages > 1 else 0
  for i, line in enumerate(wrapped[start : start + limit]):
    txt(line, x, y + i * (point + 2), point, color)


def install():
  from openpilot.starpilot.galaxy_bluetooth import phone_ui
  from openpilot.selfdrive.ui.ui_state import device
  from openpilot.system.ui.widgets.nav_widget import NavWidget

  original = phone_ui.PairPhone

  def create(allowed):
    screen = original(allowed)

    class PhonePage(NavWidget):
      def _render(self, rect):
        paint(rect)

    page = PhonePage()
    page._nav_bar.set_rect(rl.Rectangle(0, 0, 70, 5))
    page.phone_screen = page._child(screen)

    def paint(r):
      with screen.lock:
        v = dict(screen.view)
      state = v['state']
      waiting = state == 'waiting'
      if waiting or state == 'opening':
        device._reset_interactive_timeout()
      x, y = r.x, r.y
      txt('Pair your phone', x + 12, y + 13, 30, INK)
      if waiting:
        txt(f'{v["left"] // 60}:{v["left"] % 60:02} left', x + 435, y + 21, 19, MUTED, FontWeight.MEDIUM)
      if state in ('busy', 'unavailable'):
        card(rl.Rectangle(x + 10, y + 63, 516, 165))
        heading, detail = phone_ui.message_lines(v)
        txt(heading, x + 27, y + 85, 29, INK)
        paragraph(detail, x + 27, y + 134, 474, 75, 23, ICON_PURPLE)
        return
      bridge = phone_ui.cached_setup_status() if state in ('waiting', 'closed') else phone_ui.READY
      for index, (key, label, icon, hue) in enumerate(
        (('app', 'StarPilot app', 'paired handset', ICON_PURPLE), ('music', 'Bluetooth music', 'bluetooth speaker', SECONDARY))
      ):
        left = x + 10 + 262 * index
        card(rl.Rectangle(left, y + 63, 254, 165), secondary=bool(index))
        draw_label(icon, left + 13, y + 77, 30, hue)
        txt(label, left + 52, y + 79, 23, INK)
        code = v['code'] if waiting and key == 'music' else ''
        if code:
          txt(code, left + 15, y + 113, 38, INK)
          txt('Confirm on your phone', left + 15, y + 155, 19, hue, FontWeight.MEDIUM)
        else:
          if key == 'app' and bridge != phone_ui.READY:
            body = str(bridge)
          elif v[key]:
            body = str(v[key])
          elif waiting:
            body = 'Tap Pair in the StarPilot app.' if key == 'app' else 'Select ' + (v['adapter'] or 'this comma') + ' in Bluetooth settings.'
          elif state == 'opening':
            body = 'Opening pairing…'
          else:
            body = 'Pairing window closed.'
          paragraph(body, left + 15, y + 118, 225, 66, 22, INK)
        status = 'Paired' if v[key] else 'Waiting' if waiting else 'Opening' if state == 'opening' else 'Not paired'
        txt(status, left + 15, y + 196, 18, hue if v[key] else MUTED, FontWeight.MEDIUM)

    return page

  phone_ui.PairPhone = create
