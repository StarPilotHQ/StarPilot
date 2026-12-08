"""Settings entry presentation with supplied state and no service construction."""

from pathlib import Path

from openpilot.starpilot.ui.raylib import rl

from openpilot.starpilot.ui import board, clip

from openpilot.starpilot.ui.home_geometry import outside_rounded_border
from openpilot.starpilot.ui.presentation import BitmapFonts, FontRole, Profile
from openpilot.starpilot.ui.settings_assets import SettingsAssets
from openpilot.starpilot.ui.settings_geometry import ACCENT, constellation, draw_constellation_nodes, draw_hud_background, draw_settings_header
from openpilot.starpilot.ui.settings_state import compact_menu, Destination, RAIL, TILES, SettingsState, tile_rects

ICON_COLOR = rl.Color(246, 242, 254, 255)
ICON_SIZE = 128
ICON_SCALE = ICON_SIZE / 60  # the tile icons are 60-unit vector art
BOARD_ACCENTS = {
  Destination.TOGGLES: rl.Color(150, 104, 255, 255), Destination.NETWORK: rl.Color(64, 148, 255, 255),
  Destination.BLUETOOTH: rl.Color(64, 148, 255, 255), Destination.FORCE_DRIVE: rl.Color(255, 180, 60, 255),
  Destination.VEHICLE: rl.Color(40, 208, 200, 255), Destination.DEVICE: rl.Color(40, 208, 200, 255),
  Destination.SOFTWARE: rl.Color(70, 214, 120, 255), Destination.DRIVING_MODEL: rl.Color(255, 96, 150, 255),
  Destination.DRIVING_CONTROLS: rl.Color(255, 96, 150, 255), Destination.APPEARANCE: rl.Color(255, 180, 60, 255),
  Destination.GALAXY: rl.Color(150, 104, 255, 255), Destination.PAIR: rl.Color(64, 148, 255, 255),
  Destination.DEVELOPER: rl.Color(255, 86, 86, 255),
}


class SettingsView:
  def __init__(self, fonts: BitmapFonts, asset_directory: Path):
    self.fonts = fonts
    self.assets = SettingsAssets(asset_directory)
    self._cached_tiles = False

  def prepare(self) -> None:
    """Prepare owned vector targets outside any active render-texture mode."""
    if self.fonts.profile == Profile.LARGE:
      if getattr(getattr(rl, "cpu", None), "software", False):
        for expanded in (False, True):
          _, _, width, height = tile_rects(SettingsState(sidebar_expanded=expanded))[0]
          self.assets.prepare_tile(width, height)
        self._cached_tiles = True
      for _, _, icon in TILES:
        self.assets.prepare_icon(icon, ICON_SCALE, ICON_COLOR)

  def render(self, state: SettingsState) -> None:
    if self.fonts.profile == Profile.LARGE:
      self._large(state)
    elif state.board:
      self._compact_board(state)
    else:
      self._compact(state)

  def _large(self, state: SettingsState):
    draw_settings_header(self.fonts, state.sidebar_expanded, "StarPilot", back=True)
    icons = []
    tiles = tile_rects(state)
    if self._cached_tiles:
      self.assets.tiles(tiles)
    for (_, title, icon), bounds in zip(TILES, tiles, strict=True):
      rect = rl.Rectangle(*bounds)
      if not self._cached_tiles:
        draw_hud_background(rect, ACCENT)
      nodes, edges = constellation(title, rect)
      draw_constellation_nodes(nodes, edges, rect, ACCENT, 1)
      text_scale = max(0.82, min(1.12, min(rect.width / 360, rect.height / 205)))
      size = max(44, round(50 * text_scale))
      top = rect.y + max(0, (rect.height - ICON_SIZE - 8 - size) / 2)
      icons.append((icon, rect.x + (rect.width - ICON_SIZE) / 2, top))
      self._fit_title(title, rect.x + 16, top + ICON_SIZE + 8, rect.width - 32, size)
    # Drawing icons after the titles is safe because the title sits below the icon's box.
    self.assets.icons(icons, ICON_SCALE, ICON_COLOR)
    self.render_rail(state)

  def _fit_title(self, text, x, y, width, size):
    original_size = size
    measured = self.fonts.measure(text, FontRole.MEDIUM, size)
    if measured.width > width:
      high, low = max(16, round(size * width / measured.width)), 16
      size = high
      while low < high:
        middle = (low + high + 1) // 2
        if self.fonts.measure(text, FontRole.MEDIUM, middle).width <= width:
          low = size = middle
        else:
          high = middle - 1
      measured = self.fonts.measure(text, FontRole.MEDIUM, size)
    self.fonts.draw(text, FontRole.MEDIUM, size, round(x + (width - measured.width) / 2), round(y + (original_size - size) / 2))

  def render_rail(self, state: SettingsState, selected: Destination = Destination.STAR) -> None:
    """Draw the shared large navigation rail for a supplied selected panel."""
    width = 500 if state.sidebar_expanded else 0
    rl.draw_rectangle_rec(rl.Rectangle(0, 0, width, 1080), rl.BLACK)
    rl.draw_rectangle_rec(rl.Rectangle(0, 0, 2, 1080), rl.Color(139, 92, 246, 55))
    rl.draw_rectangle_rounded(rl.Rectangle(-40, 501, 90, 160), 0.5, 30, rl.Color(139, 92, 246, 30))
    tab = rl.Rectangle(-30, 511, 70, 140)
    rl.draw_rectangle_rounded(tab, 0.5, 30, rl.Color(139, 92, 246, 60))
    outside_rounded_border(tab, 0.5, 30, 2, rl.Color(139, 92, 246, 160))
    sign = 1 if state.sidebar_expanded else -1
    points = (rl.Vector2(20 + sign * 12, 557), rl.Vector2(20 - sign * 12, 581), rl.Vector2(20 + sign * 12, 605))
    for color, thickness in ((rl.Color(255, 255, 255, 35), 7), (rl.WHITE, 2.8)):
      rl.draw_line_ex(points[0], points[1], thickness, color)
      rl.draw_line_ex(points[1], points[2], thickness, color)
    if not state.sidebar_expanded:
      return
    rl.draw_rectangle_rounded(rl.Rectangle(150, 60, 200, 200), 1, 20, rl.Color(41, 41, 41, 255))
    texture = self.assets.image("icons/backspace.png", 70, 70)
    rl.draw_texture_pro(texture, rl.Rectangle(0, 0, 70, 70), rl.Rectangle(215, 125, 70, 70), rl.Vector2(0, 0), 0, rl.WHITE)
    for index, (destination, text) in enumerate(RAIL):
      size = self.fonts.measure(text, FontRole.MEDIUM, 65)
      self.fonts.draw(text, FontRole.MEDIUM, 65, round(400 - size.width), round(300 + index * 110 + (110 - size.height) / 2),
                      rl.WHITE if destination == selected else rl.Color(128, 128, 128, 255))

  def _compact_board(self, state: SettingsState):
    y = state.compact_y
    rl.draw_rectangle_rec(rl.Rectangle(0, 0, 536, 240), rl.Color(0, 0, 0, int(200 * max(0, min(1, 1 - y / 240)))))
    rl.draw_rectangle_rec(rl.Rectangle(0, y, 536, 260), board.BACKGROUND)
    menu = compact_menu(state)
    clip.begin_scissor_mode(0, int(y), 536, 240)
    try:
      for index, (destination, text, filename, width, height) in enumerate(menu):
        x, top, tile_width, tile_height = board.hub_rect(index, state.compact_scroll_x, y)
        if x >= 536 or x + tile_width <= 0:
          continue
        accent = BOARD_ACCENTS.get(destination, board.ACCENT)
        available = state.destination(destination).available
        board.tile(rl.Rectangle(x, top, tile_width, tile_height), available=available)
        rl.draw_rectangle_rec(rl.Rectangle(x + 16, top, tile_width - 32, 3), rl.Color(accent.r, accent.g, accent.b, 220 if available else 70))
        center = rl.Vector2(x + 46, top + tile_height / 2)
        rl.draw_circle_v(center, 32, rl.Color(accent.r, accent.g, accent.b, 50))
        if filename is not None:
          icon = self.assets.image(filename, width, height)
          scale = 40 / max(icon.width, icon.height)
          tint = rl.Color((accent.r + 255) // 2, (accent.g + 255) // 2, (accent.b + 255) // 2, 255 if available else 90)
          rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                              rl.Rectangle(center.x, center.y, icon.width * scale, icon.height * scale),
                              rl.Vector2(icon.width * scale / 2, icon.height * scale / 2), 0, tint)
        else:
          rl.draw_ring(center, 11, 16, 0, 360, 32, rl.Color(accent.r, accent.g, accent.b, 255 if available else 90))
        room = tile_width - 92 - 12
        lines, size = [text], 32
        if self.fonts.measure(text, FontRole.SEMI_BOLD, size).width > room and " " in text:
          words = text.split(" ")
          lines = min(([" ".join(words[:cut]), " ".join(words[cut:])] for cut in range(1, len(words))),
                      key=lambda pair: max(self.fonts.measure(part, FontRole.SEMI_BOLD, size).width for part in pair))
        while size > 20 and max(self.fonts.measure(line, FontRole.SEMI_BOLD, size).width for line in lines) > room:
          size -= 1
        pitch = size + 2
        start = top + (tile_height - pitch * len(lines)) / 2
        for row, line in enumerate(lines):
          self.fonts.draw(line, FontRole.SEMI_BOLD, size, round(x + 92), round(start + row * pitch),
                          board.TEXT if available else board.TEXT_DIM)
    finally:
      clip.end_scissor_mode()
    overflow = board.hub_content(len(menu)) - 536
    if overflow > 0:
      width = max(40.0, 536 * 536 / (overflow + 536))
      ratio = min(1.0, max(0.0, -state.compact_scroll_x / overflow))
      board.rounded(ratio * (536 - width), max(y, 0) + 235, width, 3, 1.5, rl.Color(255, 255, 255, 110))
    bar = rl.Rectangle(165.5, state.nav_bar_y, 205, 8)
    rl.draw_rectangle_rounded(bar, 1, 6, rl.Color(255, 255, 255, int(255 * 0.9 * state.nav_bar_alpha)))
    outside_rounded_border(bar, 1, 6, 2, rl.Color(0, 0, 0, int(255 * 0.3 * state.nav_bar_alpha)))

  def _compact(self, state: SettingsState):
    y = state.compact_y
    viewport = rl.Rectangle(0, y, 536, 240)
    rl.draw_rectangle_rec(rl.Rectangle(0, 0, 536, 240), rl.Color(0, 0, 0, int(200 * max(0, min(1, 1 - y / 240)))))
    rl.draw_rectangle_rec(rl.Rectangle(0, y, 536, 260), rl.BLACK)
    background = self.assets.image("icons_mici/buttons/button_rectangle.png", 402, 180)
    clip.begin_scissor_mode(0, int(y), 536, 240)
    try:
      menu = compact_menu(state)
      for index in reversed(range(len(menu))):
        destination, text, filename, width, height = menu[index]
        x, top = 20 + index * 422 + state.compact_scroll_x, y + 30
        if x >= 536 or x + 402 <= 0:
          continue
        rl.draw_texture_ex(background, rl.Vector2(x, top), 0, 1, rl.WHITE)
        font_size = 40 if destination == Destination.FORCE_DRIVE else 42 if destination == Destination.DRIVING_MODEL else (
          48 if destination in (Destination.GALAXY, Destination.PAIR) else 64)
        if destination == Destination.DRIVING_CONTROLS:
          font_size = 56
          text = text.replace(" ", "\n", 1)
        measured = self.fonts.measure(text, FontRole.BOLD, font_size)
        self.fonts.draw(text, FontRole.BOLD, font_size, x + 40, top + 180 - 23 - measured.height,
                        rl.Color(255, 255, 255, 229))
        if filename is not None:
          icon = self.assets.image(filename, width, height)
          width, height = icon.width, icon.height
          rl.draw_texture_pro(icon, rl.Rectangle(0, 0, width, height),
                              rl.Rectangle(x + 402 - 30 - width / 2, top + 30 + height / 2, width, height),
                              rl.Vector2(width / 2, height / 2), 0, rl.Color(255, 255, 255, 229))
    finally:
      clip.end_scissor_mode()
    rl.draw_rectangle_gradient_h(0, int(y), 20, 240, rl.Color(0, 0, 0, 204), rl.BLANK)
    rl.draw_rectangle_gradient_h(516, int(y), 20, 240, rl.BLANK, rl.Color(0, 0, 0, 204))
    indicator = self.assets.image("icons_mici/settings/horizontal_scroll_indicator.png", 96, 48)
    rl.draw_texture_pro(indicator, rl.Rectangle(0, 0, 96, 48), rl.Rectangle(0, max(viewport.y, 0) + 216, 100, 48),
                        rl.Vector2(0, 0), 0, rl.Color(255, 255, 255, 114))
    bar = rl.Rectangle(165.5, state.nav_bar_y, 205, 8)
    rl.draw_rectangle_rounded(bar, 1, 6, rl.Color(255, 255, 255, int(255 * 0.9 * state.nav_bar_alpha)))
    outside_rounded_border(bar, 1, 6, 2, rl.Color(0, 0, 0, int(255 * 0.3 * state.nav_bar_alpha)))

  def close(self) -> None:
    self.assets.close()
