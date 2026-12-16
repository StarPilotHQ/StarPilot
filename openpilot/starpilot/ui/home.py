"""Offroad Home presentation driven exclusively by supplied immutable state.

The Home remains available before device pairing. Pairing uses the native dialog;
other setup, update, and alert flows remain with their existing owners.
"""

import hashlib
import json
import math
from pathlib import Path

from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.home_colors import mode_atom_color
from openpilot.starpilot.ui.home_state import HomeMode, HomeState
from openpilot.starpilot.ui.moon import draw_moon
from openpilot.starpilot.ui.presentation import BitmapFonts, FontRole, Profile


BLUETOOTH_COLORS = {"off": rl.Color(255, 255, 255, 102), "on": rl.Color(255, 255, 255, 230), "connected": rl.Color(0, 130, 252, 230)}
JETLINK_COLORS = {"plugged": rl.Color(160, 160, 160, 255), "connected": rl.Color(70, 200, 110, 255)}


def draw_jetlink(rect: rl.Rectangle, state: str) -> None:
  """Jetlink's home icon: a tablet outline with a link dot."""
  color = JETLINK_COLORS.get(state)
  if color is None:
    return
  body = rl.Rectangle(rect.x + rect.width * 0.18, rect.y, rect.width * 0.64, rect.height)
  rl.draw_rectangle_rounded_lines_ex(body, 0.3, 8, max(2.0, rect.width * 0.08), color)
  rl.draw_circle_v(rl.Vector2(body.x + body.width / 2, body.y + body.height * 0.8), max(2.0, rect.width * 0.07), color)


def validate_home_asset(directory: Path, filename: str) -> Path:
  manifest = json.loads(Path(__file__).with_name("home-assets.json").read_text())
  entry = next((row for row in manifest["files"] if row["file"] == filename), None)
  if entry is None:
    raise ValueError(f"Unreviewed Home asset: {filename}")
  path = directory / filename
  if not path.is_file() or path.stat().st_size != entry["bytes"] or hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
    raise ValueError(f"Home asset does not match the reviewed manifest: {filename}")
  return path


class HomeView:
  def __init__(self, fonts: BitmapFonts, assets: Path):
    self.fonts = fonts
    self.assets = assets
    self._pixel_scale = (max(1.0, rl.get_render_width() / max(rl.get_screen_width(), 1)),
                         max(1.0, rl.get_render_height() / max(rl.get_screen_height(), 1)))
    self._textures: dict[tuple, rl.Texture] = {}
    self._mode_textures: dict[HomeMode, rl.Texture] = {}

  def _texture(self, filename: str, width: int, height: int) -> rl.Texture:
    key = filename, width, height
    if key not in self._textures:
      path = validate_home_asset(self.assets, filename)
      image = rl.load_image(str(path))
      try:
        if image.data is None or image.width <= 0 or image.height <= 0:
          raise ValueError(f"Invalid Home image: {filename}")
        target_width = min(int(width * self._pixel_scale[0]), image.width)
        target_height = min(int(height * self._pixel_scale[1]), image.height)
        ratio = min(target_width / image.width, target_height / image.height)
        if ratio != 1:
          rl.image_resize(image, int(image.width * ratio), int(image.height * ratio))
        texture = rl.load_texture_from_image(image)
        if texture.id == 0:
          raise RuntimeError(f"Unable to load Home texture: {filename}")
      finally:
        if image.data is not None:
          rl.unload_image(image)
      rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
      rl.set_texture_wrap(texture, rl.TextureWrap.TEXTURE_WRAP_CLAMP)
      texture.width, texture.height = width, height
      self._textures[key] = texture
    return self._textures[key]

  def _icon(self, filename, width, height, x, y, opacity=1.0):
    texture = self._texture(filename, width, height)
    rl.draw_texture_ex(texture, rl.Vector2(x, y), 0.0, 1.0, rl.Color(255, 255, 255, int(opacity * 255)))

  def _bluetooth(self, state, x, y):
    """Like the Wi-Fi icon: dimmed with a slash when off, white when on, blue with a device connected."""
    texture = self._texture("icons_mici/settings/bluetooth.png", 38, 38)
    color = BLUETOOTH_COLORS.get(state, BLUETOOTH_COLORS["off"])
    rl.draw_texture_ex(texture, rl.Vector2(x, y), 0.0, 1.0, color)
    if state == "off":
      pad = 38 * 0.08
      start, end = rl.Vector2(x + pad, y + pad), rl.Vector2(x + 38 - pad, y + 38 - pad)
      rl.draw_line_ex(start, end, 9.0, rl.BLACK)
      rl.draw_line_ex(start, end, 4.0, color)

  def _text(self, text, role, size, x, y, color=rl.WHITE):
    self.fonts.draw(text, role, size, x, y, color)

  def _measure(self, text, role, size):
    return self.fonts.measure(text, role, size)

  def _label(self, text, role, size, rect, color=rl.WHITE):
    measured = self._measure(text, role, size)
    self._text(text, role, size, rect.x, rect.y + (rect.height - measured.height) / 2, color)

  def render(self, state: HomeState) -> None:
    if self.fonts.profile == Profile.LARGE:
      self._large(state)
    else:
      self._compact(state)

  def _large(self, state: HomeState) -> None:
    from openpilot.starpilot.ui.nightfall import render_nightfall

    render_nightfall(self, state)

  def _mode_atom(self, mode: HomeMode, x: float, y: float):
    if mode not in self._mode_textures:
      path = validate_home_asset(self.assets, "icons_mici/experimental_mode.png")
      image = rl.load_image(str(path))
      try:
        if image.data is None or not 0 < image.width <= 4096 or not 0 < image.height <= 4096:
          raise ValueError("Invalid mode atom image")
        rl.image_format(image, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8)
        import numpy as np
        pixels = np.frombuffer(image.data, dtype=np.uint8, count=image.width * image.height * 4).reshape(image.height, image.width, 4)
        colors = [mode_atom_color(mode, x / max(image.width - 1, 1)) for x in range(image.width)]
        gradient = np.array([(c.r, c.g, c.b) for c in colors], dtype=np.float64)
        shade = 0.65 + pixels[:, :, :3].max(axis=2) / 255.0 * 0.35
        shaded = np.rint(shade[:, :, None] * gradient).astype(np.uint8)
        np.copyto(pixels[:, :, :3], shaded, where=pixels[:, :, 3:4] != 0)
        texture = rl.load_texture_from_image(image)
        if texture.id == 0:
          raise RuntimeError("Unable to load mode atom texture")
        rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
        rl.set_texture_wrap(texture, rl.TextureWrap.TEXTURE_WRAP_CLAMP)
        self._mode_textures[mode] = texture
      finally:
        if image.data is not None:
          rl.unload_image(image)
    texture = self._mode_textures[mode]
    rl.draw_texture_pro(texture, rl.Rectangle(0, 0, texture.width, texture.height), rl.Rectangle(x, y, 48, 48), rl.Vector2(0, 0), 0, rl.WHITE)

  def _compact(self, state: HomeState):
    white = rl.Color(255, 255, 255, 229)
    self._text("StarPilot", FontRole.BRAND, 64, 6, 8, white)
    branch_label = "Stable" if state.branch in ("StarPilot", "stable") else state.branch
    version_branch = f"{state.version}  {branch_label}".strip()
    date_width = self._measure(state.commit_date, FontRole.ROMAN, 30).width if state.commit_date else 0
    version_width = 520 - date_width - 16 if state.commit_date else 520
    for text, y, color, width in ((version_branch, 98, rl.GRAY, version_width), (state.model_label, 140, white, 520)):
      size = 30
      while size > 22 and self._measure(text, FontRole.ROMAN, size).width > width:
        size -= 1
      if y == 140 and "/" in text:
        parts = text.split("/", 1)
        budget = (width - self._measure("/", FontRole.ROMAN, size).width) / 2
        for i, part in enumerate(parts):
          while part and self._measure(part, FontRole.ROMAN, size).width > budget:
            part = part[:-2].rstrip('…') + '…'
          parts[i] = part
        text = "/".join(parts)
      while text and self._measure(text, FontRole.ROMAN, size).width > width:
        text = text[:-2].rstrip('…') + '…'
      self._text(text, FontRole.ROMAN, size, 6, y, color)
      if y == 98 and state.commit_date:
        date_x = 6 + self._measure(text, FontRole.ROMAN, size).width + 16
        self._text(state.commit_date, FontRole.ROMAN, 30, date_x, y, rl.GRAY)
    self._icon("icons_mici/settings.png", 48, 48, 8, 192, 0.9)
    self._compact_status_icons(state)

  def _compact_status_icons(self, state):
    if state.network == "wifi":
      suffix = "none" if state.network_strength == 0 else "medium" if state.network_strength == 3 else "full" if state.network_strength >= 4 else "low"
      self._icon(f"icons_mici/settings/network/wifi_strength_{suffix}.png", 50, 37, 76, 197.5, 0.9)
    elif state.network.startswith("cell"):
      suffix = {0: "none", 2: "low", 3: "medium", 4: "high", 5: "full"}.get(state.network_strength, "none")
      self._icon(f"icons_mici/settings/network/cell_strength_{suffix}.png", 54, 36, 74, 198, 0.9)
    else:
      self._icon("icons_mici/settings/network/wifi_strength_slash.png", 50, 44, 76, 190.5, 0.9)
    x = 146
    if state.bluetooth:
      self._bluetooth(state.bluetooth, x, 197)
      x += 56
    if state.mode is not None:
      if state.mode == HomeMode.CHILL:
        draw_moon(rl.Rectangle(x + 5, 197, 38, 38))
      else:
        self._mode_atom(state.mode, x, 192)
      x += 66
    if state.gpu_present or state.gpu_state in ("loading", "active", "failed", "uncompiled"):
      failed = state.gpu_state in ("failed", "uncompiled")
      loading = state.gpu_state == "loading"
      icon = ("egpu_crossed.png" if state.gpu_state == "idle" else "chestnut_orange.png" if failed else
              "chestnut.png" if loading else "chestnut_green.png")
      opacity = 0.35 + 0.65 * (0.5 - 0.5 * math.cos(rl.get_time() * 6)) if loading else 1.0
      self._icon("icons_mici/" + icon, 68 if failed else 54, 40, x, 197, opacity)
      x += 76
    if state.jetlink in JETLINK_COLORS:
      draw_jetlink(rl.Rectangle(x, 195, 40, 42), state.jetlink)
      x += 58
    if state.recording_audio:
      self._icon("icons_mici/microphone.png", 32, 46, x, 193)

  def close(self):
    if rl.is_window_ready():
      for texture in (*self._textures.values(), *self._mode_textures.values()):
        rl.unload_texture(texture)
    self._textures.clear()
    self._mode_textures.clear()
