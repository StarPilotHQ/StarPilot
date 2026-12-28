"""Private offroad Umbra skin using native status icons and the existing Home input owner."""

from openpilot.starpilot.ui.home import HomeView
from openpilot.starpilot.ui.presentation import FontRole
from openpilot.starpilot.ui.raylib import rl
from openpilot.system.ui.lib.application import gui_app
from .umbra_motion import layers, END
from . import menu_theme
from .menu_theme import skin, SECONDARY, INK

ICON_PURPLE = rl.Color(201, 174, 255, 255)
BUILD_INK = rl.Color(185, 172, 207, 255)
DIVIDER = rl.Color(76, 61, 94, 255)


def drive_label(started, parked, effective):
  if started or effective == 'onroad':
    return 'Onroad'
  if parked:
    return 'Parked'
  if effective == 'offroad':
    return 'Offroad'
  return 'State unavailable'


def home_gpu_state(session, home, started, now):
  # The parked owner reports UNCOMPILED for both an absent big selection and
  # an unavailable selected artifact. Preserve explicit faults and loading.
  if started or not home.gpu_present or home.gpu_state != 'uncompiled':
    return home.gpu_state
  cached = getattr(session, '_home_gpu_selection', None)
  if cached is None or not 0 <= now - cached[0] < 1:
    from openpilot.starpilot.models.manager import ROOT, preferences
    from openpilot.starpilot.models.laboratory import configuration

    uses_gpu = bool(preferences(ROOT)['big'] or configuration(ROOT)['enabled'])
    session._home_gpu_selection = (now, uses_gpu)
  return 'uncompiled' if session._home_gpu_selection[1] else 'idle'


def install_home():
  def compact(self, state):
    def image(tex, x, y, w, h, tint):
      rl.draw_texture_pro(tex, rl.Rectangle(0, 0, tex.width, tex.height), rl.Rectangle(x, y, w, h), rl.Vector2(0, 0), 0, tint)

    base, icons, logo = layers(getattr(self, 'umbra_elapsed', END))
    themed = menu_theme.panels is not None and menu_theme.home_themed
    glow = menu_theme.panels[1] if themed else (255, 255, 255)
    if logo == 255:
      rl.draw_texture_ex(skin('umbra-rest', themed), rl.Vector2(0, 0), 0, 1, rl.Color(*glow, 255))
    else:
      rl.draw_rectangle(0, 0, 536, 240, rl.BLACK)
      if logo:
        drift = 12 * (1 - logo / 255)
        image(skin('flash-eclipse', themed), 267.5 + drift, -87.5, 455, 227.5, rl.Color(*glow, logo))

    def fit_size(text, size, width, role=FontRole.MEDIUM):
      while size > 15 and self._measure(text, role, size).width > width:
        size -= 1
      if self._measure(text, role, size).width > width:
        while text and self._measure(text + '…', role, size).width > width:
          text = text[:-1]
        text += '…'
      return text, size

    def fit(text, size, width, x, y, role=FontRole.MEDIUM):
      text, size = fit_size(text, size, width, role)
      self._text(text, role, size, x, y, INK)
      return self._measure(text, role, size).width

    accent = rl.Color(*glow, 255) if themed else ICON_PURPLE
    brand_y = 7
    self._text('StarPilot', FontRole.BRAND, 26, 22, brand_y, accent)
    branch = state.branch.lower() if state.branch.lower() in ('testing', 'stable') else state.branch
    version = ' · '.join(value for value in (state.version, branch) if value)
    if version:
      version, size = fit_size(version, 23, 205)
      baseline = brand_y + self.fonts.vertical_ink('SP', FontRole.BRAND, 26)[1]
      version_y = baseline - self.fonts.vertical_ink('17', FontRole.MEDIUM, size)[1]
      self._text(version, FontRole.MEDIUM, size, 180, version_y, INK)

    def chevron(x, y):
      tip = rl.Vector2(x + 5, y)
      rl.draw_line_ex(rl.Vector2(x, y - 5), tip, 2, accent)
      rl.draw_line_ex(tip, rl.Vector2(x, y + 5), 2, accent)

    if state.model_label:
      width = fit(state.model_label, 36, 326, 21, 47, FontRole.BOLD)
      chevron(30 + round(width), 68)
    width = fit(state.drive_label, 23, 172, 23, 94)
    if state.drive_menu_available:
      chevron(32 + round(width), 107)
    short_commit = state.commit[:7] if state.commit else ''
    metadata = ' · '.join(value for value in (state.commit_date, short_commit) if value)
    if metadata:
      metadata, size = fit_size(metadata, 22, 185)
      parked_baseline = 94 + self.fonts.vertical_ink('P', FontRole.MEDIUM, 23)[1]
      y = parked_baseline - self.fonts.vertical_ink('D12', FontRole.MEDIUM, size)[1]
      top, bottom = self.fonts.vertical_ink(metadata, FontRole.MEDIUM, size)
      center = y + (top + bottom) / 2
      rl.draw_line_ex(rl.Vector2(194, center - 9), rl.Vector2(194, center + 9), 1, DIVIDER)
      self._text(metadata, FontRole.MEDIUM, size, 208, y, BUILD_INK)
    for x, title, tint, asset in (
      (8, 'Settings', ICON_PURPLE, 'icons_mici/settings.png'),
      (272, 'Updates', SECONDARY, 'icons_mici/settings/device/update.png'),
    ):
      if themed:
        menu_theme.panel(rl.Rectangle(x, 134, 256, 50), secondary=x > 8, radius=.56)
        tint = accent
      image(gui_app.texture(asset, 30, 30), x + 17, 145, 30, 30, tint)
      self._text(title, FontRole.BOLD, 25, x + 60, 143, INK)
    if base < 255:
      rl.draw_rectangle(0, 0, 536, 240, rl.Color(0, 0, 0, 255 - base))
    if not icons:
      return
    rl.rl_push_matrix()
    rl.rl_translatef(-62, 0, 0)
    try:
      self._compact_status_icons(state)
    finally:
      rl.rl_pop_matrix()
    if icons < 255:
      rl.draw_rectangle(0, 186, 536, 54, rl.Color(0, 0, 0, 255 - icons))

  HomeView._compact = compact
