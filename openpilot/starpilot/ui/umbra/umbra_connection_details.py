"""Parked private C4 Connect QR and eSIM provisioning presentation."""

from .menu_theme import rl, card, ICON_PURPLE, SECONDARY, INK, MUTED
from .umbra_bluetooth import txt, title
from .menu_icons import draw_label, EXACT
from openpilot.system.ui.lib.application import FontWeight
from openpilot.system.ui.widgets import Widget
from openpilot.selfdrive.ui.mici.widgets.qr import QR
from openpilot.selfdrive.ui.mici.widgets.button import GreyBigButton


def draw_native_qr(code, x, y, width, height):
  # Native inverted QR textures have 10 texels per module and no quiet zone.
  modules = round(code._texture.width / 10) if code._texture else 21
  pitch = max(1, int(min(width, height)) // (modules + 8))
  side = modules * pitch
  left, top = round(x + (width - side) / 2), round(y + (height - side) / 2)
  margin = 4 * pitch
  rl.draw_rectangle(left - margin, top - margin, side + 2 * margin, side + 2 * margin, rl.BLACK)
  code.render(rl.Rectangle(left, top, side, side))


class PairCode(Widget):
  """Keep the native QR owner and exact payload alongside its instructions."""

  def __init__(self, code, help_card):
    super().__init__()
    self.code = code
    self.help_card = help_card
    self.set_rect(rl.Rectangle(0, 0, 516, 214))

  def _render(self, r):
    card(rl.Rectangle(r.x, r.y, 285, 214))
    draw_label('pair to connect', r.x + 17, r.y + 18, 35, ICON_PURPLE)
    y = title(self.help_card.text.replace('\n', ' ').capitalize(), r.x + 17, r.y + 64, 250, 74, 32, INK)
    value = self.help_card.value.replace('\n', ' ')
    if ' or visit https://' in value:
      instruction, url = value.split(' or visit https://', 1)
      txt(instruction.capitalize() + ' or visit', r.x + 17, y + 13, 22, MUTED, FontWeight.MEDIUM)
      title(url, r.x + 17, y + 43, 250, 48, 23, INK)
    else:
      title(value, r.x + 17, y + 10, 250, max(50, 197 - (y - r.y)), 22, MUTED)
    draw_native_qr(self.code, r.x + 295, r.y, 214, 214)


def combine_qr(page):
  cards = list(page._scroller.items)
  qr = next((c for c in cards if isinstance(c, QR)), None)
  heading = next((c for c in cards if isinstance(c, GreyBigButton) and c.text), None)
  if not qr or not heading:
    return
  page._scroller.items.clear()
  page._scroller.scroll_indicator_start_after = None
  page._scroller._edge_shadows = False
  page._scroller._pad = 8
  page._scroller.add_widgets([PairCode(qr, heading), *(c for c in cards if c not in (qr, heading))])


def install():
  from openpilot.selfdrive.ui.mici.layouts.settings.device import prime
  from openpilot.selfdrive.ui.mici.layouts.settings.network import esim_ui

  if getattr(esim_ui.EsimUI, 'umbra_setup', False):
    return
  esim_ui.EsimUI.umbra_setup = True
  EXACT.update({'activate esim': ('simcard', 'plus'), 'read activation code': ('simcard', 'eye'), 'installing profile': ('simcard', 'download')})
  for cls in (prime.PrimeScroller, prime.PrimeManagementScroller):
    old = cls.__init__

    def init(self, *args, original=old, **kw):
      original(self, *args, **kw)
      self._scroller._edge_shadows = False
      self._scroller._pad = 8
      combine_qr(self)

    cls.__init__ = init
  old_init = esim_ui.EsimUI.__init__
  original_info = prime.PairingInfoLayout.__init__

  def account_info(self):
    original_info(self)
    self.set_rect(rl.Rectangle(0, 0, 516, 214))

  def account_paint(self, rect):
    card(rl.Rectangle(rect.x, rect.y, 253, 214))
    card(rl.Rectangle(rect.x + 261, rect.y, 255, 214), secondary=True)
    for i, (label, value, mark) in enumerate(
      (
        (self.title1.text, self.subtext1.text, self._provider_icon),
        (self.title2.text, self.subtext2.text, self._commacare_badge if self._show_commacare else None),
      )
    ):
      x = rect.x + 261 * i + 16
      if mark:
        scale = min(1, 40 / max(mark.width, mark.height))
        rl.draw_texture_ex(mark, rl.Vector2(x, rect.y + 17), 0, scale, rl.WHITE)
      else:
        draw_label('account' if i == 0 else 'subscription status', x, rect.y + 17, 35, ICON_PURPLE if not i else SECONDARY)
      txt(label.capitalize(), x, rect.y + 72, 21, SECONDARY if i else ICON_PURPLE, FontWeight.MEDIUM)
      if i == 0 and '@' in value:
        local, domain = value.rsplit('@', 1)
        value = local + '@\n' + domain
      title(value, x, rect.y + 108, 221, 90, 28, INK)

  EXACT.update({'account': ('person', 'key'), 'subscription status': ('cloud', 'check')})
  prime.PairingInfoLayout.__init__ = account_info
  prime.PairingInfoLayout._render = account_paint

  def init_sim(self, *args, **kw):
    old_init(self, *args, **kw)
    btn = self._add_profile_btn
    btn.set_rect(rl.Rectangle(0, 0, 516, 214))

    def start(r):
      card(r, secondary=True, pressed=btn.is_pressed)
      draw_label('activate esim', r.x + 18, r.y + 16, 51, SECONDARY if btn.enabled else MUTED)
      txt('eSIM', r.x + 19, r.y + 84, 21, SECONDARY, FontWeight.MEDIUM)
      txt(btn.text.capitalize(), r.x + 18, r.y + 114, 39, INK if btn.enabled else MUTED)
      txt(btn.value, r.x + 20, r.y + 169, 23, MUTED, FontWeight.MEDIUM)
      if btn.enabled:
        for d in (-1, 1):
          rl.draw_line_ex(rl.Vector2(r.x + r.width - 39, r.y + r.height / 2 + d * 9), rl.Vector2(r.x + r.width - 30, r.y + r.height / 2), 3, SECONDARY)

    btn._render = start

  esim_ui.EsimUI.__init__ = init_sim

  def scan(self, rect):
    from openpilot.system.ui.lib.multilang import tr

    rl.begin_scissor_mode(round(rect.x), round(rect.y), round(rect.width), round(rect.height))
    try:
      self._camera_view._render(rect)
      if not self._camera_view.frame:
        card(rl.Rectangle(rect.x + 8, rect.y + 9, rect.width - 16, rect.height - 20))
        draw_label('read activation code', rect.x + 22, rect.y + 28, 42, ICON_PURPLE)
        txt(tr('camera starting'), rect.x + 24, rect.y + 110, 35, INK)
      else:
        extent = min(145, rect.height - 72)
        left = rect.x + (rect.width - extent) / 2
        top = rect.y + 12
        for dx in (0, 1):
          for dy in (0, 1):
            x = left + extent * dx
            y = top + extent * dy
            rl.draw_line_ex(rl.Vector2(x, y), rl.Vector2(x + (1 - 2 * dx) * 19, y), 3, SECONDARY)
            rl.draw_line_ex(rl.Vector2(x, y), rl.Vector2(x, y + (1 - 2 * dy) * 19), 3, SECONDARY)
        text = 'not an LPA code' if rl.get_time() < self._invalid_code_until else 'hold QR code to camera'
        rl.draw_rectangle_rounded(rl.Rectangle(rect.x + 63, rect.y + rect.height - 61, rect.width - 126, 45), 0.55, 8, rl.Color(15, 13, 26, 235))
        title(tr(text), rect.x + 80, rect.y + rect.height - 51, rect.width - 160, 33, 23, INK)
    finally:
      rl.end_scissor_mode()

  esim_ui.QRScannerDialog._render = scan

  def installing(self, _):
    rect = _
    from .menu_theme import progress_bar
    from math import cos, tau

    rect = self.rect
    card(rl.Rectangle(rect.x + 8, rect.y + 10, rect.width - 16, rect.height - 20))
    draw_label('installing profile', rect.x + 26, rect.y + 26, 40, ICON_PURPLE)
    txt(self._card.text.capitalize(), rect.x + 26, rect.y + 90, 34, INK)
    txt('Please wait…', rect.x + 26, rect.y + 137, 23, MUTED, FontWeight.MEDIUM)
    progress_bar(rl.Rectangle(rect.x + 26, rect.y + 187, rect.width - 52, 8), None, (1 - cos(tau * (rl.get_time() - self._show_time) / 2.2)) / 2)

  esim_ui.InstallingProfileDialog._render = installing
