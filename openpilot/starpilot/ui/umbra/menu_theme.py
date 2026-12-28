"""Galaxy dark-theme colors, rendered as opaque surfaces on the C4 OLED."""

from openpilot.starpilot.ui.onroad_customization import rgba
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.zerog import ROOT, active

ICON_PURPLE = rl.Color(201, 174, 255, 255)
PRIMARY = rl.Color(157, 114, 255, 255)
SECONDARY = rl.Color(77, 232, 232, 255)
INK = rl.Color(243, 242, 248, 255)
MUTED = rl.Color(157, 155, 184, 255)
SURFACE = rl.Color(26, 21, 46, 255)
LOW = rl.Color(18, 15, 32, 255)
PRESSED = rl.Color(36, 30, 62, 255)

from functools import lru_cache
from collections import OrderedDict
from pathlib import Path


@lru_cache(maxsize=8)
def skin(name, tintable=False):
  path = str(Path(__file__).with_name('skins') / (name + '.png'))
  if tintable:
    import numpy as np
    image = rl.load_image(path)
    try:
      if image.data is None or not 0 < image.width * image.height <= 4194304:
        raise ValueError("Invalid eclipse texture")
      rl.image_format(image, rl.PixelFormat.PIXELFORMAT_UNCOMPRESSED_R8G8B8A8)
      pixels = np.frombuffer(image.data, dtype=np.uint8, count=image.width * image.height * 4).reshape(-1, 4)
      # Cache the glow once. Switching styles only changes the draw tint.
      pixels[:, :3] = pixels[:, :3].max(axis=1, keepdims=True)
      tex = rl.load_texture_from_image(image)
    finally:
      if image.data is not None:
        rl.unload_image(image)
  else:
    tex = rl.load_texture(path)
  rl.set_texture_filter(tex, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
  return tex


_card_textures = OrderedDict()


def sized_card(name, w, h):
  key = (name, w, h)
  if key not in _card_textures:
    if len(_card_textures) >= 32:
      rl.rl_draw_render_batch_active()
      _, old = _card_textures.popitem(last=False)
      rl.unload_texture(old)
    assets = Path(__file__).with_name('skins')
    sized = assets / f'{name}-{w}x{h}.png'
    if sized.is_file():
      _card_textures[key] = rl.load_texture(str(sized))
    else:
      source = rl.load_image(str(assets / (name + '.png')))
      try:
        rl.image_resize(source, w, h)
        _card_textures[key] = rl.load_texture_from_image(source)
      finally:
        rl.unload_image(source)
  _card_textures.move_to_end(key)
  return _card_textures[key]


# Updated with the appearance snapshot. Drawing a frame never reads module state.
panels = None
home_themed = False


def update_panels(document, root=ROOT):
  global panels, home_themed
  panels = None
  home_themed = False
  current = active(root)
  if document is None or not any("palette" in layer for layer in current.get("starboard", [])):
    return
  # Keep the OLED labels legible even when a theme uses light or transparent panels.
  fill = tuple(min(60, v) for v in rgba(document, "cardFill")[:3])
  edge = rgba(document, "cardBorder")[:3]
  accent = tuple(min(255, v + max(0, 170 - max(edge))) for v in edge)
  selected = tuple((3 * v + a) // 4 for v, a in zip(fill, accent, strict=True))
  panels = (fill, accent, selected)
  home_themed = bool(current.get("starboardC4Home", False))


def panel(rect, *, secondary=False, pressed=False, radius=.35, opacity=1.):
  assert panels is not None
  fill, accent, selected = panels
  background = selected if pressed else fill
  rl.draw_rectangle_rounded(rect, radius, 12, rl.Color(*background, int(255 * opacity)))
  rl.draw_rectangle_rounded_lines_ex(rect, radius, 12, 1.5, rl.Color(*accent, int((120 if secondary else 210) * opacity)))


def card(rect, secondary=False, pressed=False, *, resizing=False):
  if panels:
    panel(rect, secondary=secondary, pressed=pressed)
    return
  name = 'pressed' if pressed else 'cyan' if secondary else 'violet'
  shape = (round(rect.width), round(rect.height))
  if not pressed and not resizing and 0 < shape[0] <= 536 and 0 < shape[1] <= 240:
    rl.draw_texture_ex(sized_card(name, *shape), rl.Vector2(round(rect.x), round(rect.y)), 0, 1, rl.WHITE)
    return
  tex = skin(name)
  rl.draw_texture_pro(tex, rl.Rectangle(0, 0, tex.width, tex.height), rect, rl.Vector2(0, 0), 0, rl.WHITE)


PAGE_IDLE = rl.Color(99, 106, 118, 255)
PAGE_ACTIVE = rl.Color(221, 255, 255, 255)


def page_lines(rect, count, offset):
  if count <= 1 or rect.width <= 0:
    return
  pitch = min(23, (rect.width - 20) / count)
  width = max(1, pitch * 0.74)
  x = rect.x + (rect.width - pitch * (count - 1) - width) / 2
  y = rect.y + rect.height - 5
  for i in range(count):
    rl.draw_rectangle_rounded(rl.Rectangle(round(x + i * pitch), y, width, 2), 1, 4, PAGE_IDLE)
  pos = max(0, min(count - 1, -offset / rect.width))
  rl.draw_rectangle_rounded(rl.Rectangle(round(x + pos * pitch), y - 1, width, 4), 1, 4, PAGE_ACTIVE)


def progress_bar(track, percent, phase):
  rl.draw_rectangle_rounded(track, 1, 8, rl.Color(65, 56, 83, 255))
  width = track.width * (0.35 if percent is None else max(0, min(100, percent)) / 100)
  if width < 1:
    return
  x = track.x + ((track.width - width) * phase if percent is None else 0)
  radius = min(track.height, width) / 2
  y = track.y + track.height / 2
  left, right = round(x + radius), round(x + width - radius)
  rl.draw_circle_v(rl.Vector2(left, y), radius, SECONDARY)
  if right > left:
    rl.draw_circle_v(rl.Vector2(right, y), radius, PRIMARY)
    rl.draw_rectangle_gradient_h(left, round(y - radius), right - left, round(2 * radius), SECONDARY, PRIMARY)


def upload_image(im):
  image = rl.gen_image_color(im.width, im.height, rl.BLANK)
  try:
    image.data.cast('B')[:] = im.convert('RGBA').tobytes()
    return rl.load_texture_from_image(image)
  finally:
    rl.unload_image(image)
