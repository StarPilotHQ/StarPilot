"""Galaxy dark-theme model title treatment, baked once per visible name."""

from functools import lru_cache
from openpilot.system.ui.lib.application import FONT_DIR
from PIL import Image, ImageDraw, ImageFont
from .menu_theme import rl, skin

STOPS = (0, 0.25, 0.45, 0.5, 0.55, 0.75, 1)
POLARIS = ('b77aff', 'a494ff', '38cfff', 'f0eaff', '38cfff', 'a494ff', 'b77aff')
CHRONOS = ('ffc977', 'ff9e52', 'ffce71', 'fff4bc', 'ffce71', 'ff9e52', 'ffc977')
NAV = ('2be3a4', '3fe0d0', '7df0ff', 'eafffb', '7df0ff', '3fe0d0', '2be3a4')
PALETTES = {'polaris': POLARIS, 'chronos': CHRONOS, 'nav': NAV}
BADGES = {
  'polaris': ('StarPilot Custom', 'c4b5fd', 154, (139, 92, 246, 24), (167, 139, 250, 112)),
  'chronos': ('Chubbs Custom', 'ffd28e', 152, (247, 130, 24, 28), (255, 174, 91, 119)),
  'nav': ('Navigation Aware', '8ff0d0', 168, (20, 184, 166, 28), (45, 212, 191, 117)),
}


def family(model):
  series = model.get('series')
  if (isinstance(series, str) and series.strip().lower() in ('polaris', 'polaris series')) or model.get('value') in ('spz_polaris_r3a', 'spz_polaris_r3b'):
    return 'polaris'
  if model.get('value') in ('chronos', 'chronos-1-1'):
    return 'chronos'
  if model.get('navAware') is True:
    return 'nav'


def configure(button, model):
  button.model_card = True
  button.family = family(model)
  if button.family:
    button.family_label = model.get('label') or model['value']


@lru_cache(12)
def title_font(size):
  return ImageFont.truetype(str(FONT_DIR / 'Inter-Bold.ttf'), size)


@lru_cache(3)
def title_palette(kind):
  import numpy as np

  stops = [tuple(bytes.fromhex(x)) for x in PALETTES[kind]]
  palette = []
  for byte in range(256):
    t = byte / 255
    i = next((i for i in range(6) if STOPS[i + 1] >= t), 5)
    f = (t - STOPS[i]) / (STOPS[i + 1] - STOPS[i])
    palette.append(tuple(round(a + (b - a) * f) for a, b in zip(stops[i], stops[i + 1], strict=False)))
  return np.asarray([(*rgb, 255) for rgb in palette], dtype=np.uint8).view(np.uint32).ravel()


@lru_cache(64)
def title(name, kind):
  font = title_font(29)
  while font.getlength(name) > 473 and font.size > 18:
    font = title_font(font.size - 1)
  width = min(480, max(1, round(font.getlength(name)) + 3))
  mask = Image.new('L', (width, 38))
  ImageDraw.Draw(mask).text((0, 1), name, font=font, fill=255, anchor='lt')
  import numpy as np

  y, x = np.ogrid[:38, :width]
  index = (128 * (x + 0.364 * y) / (width + 13)).astype(np.uint8)
  colors = title_palette(kind)
  pixels = np.empty((30, 38, width, 4), dtype=np.uint8)
  offsets = np.rint(np.arange(30) * 256 / 30).astype(np.uint8)
  np.take(colors, index + offsets[:, None, None], out=pixels.view(np.uint32)[..., 0], mode="clip")
  pixels[:, :, :, 3] = np.asarray(mask)
  atlas = Image.fromarray(pixels.reshape(30 * 38, width, 4))
  from .menu_theme import upload_image

  return upload_image(atlas)


def paint(item, x, y):
  from openpilot.system.ui.lib.application import gui_app, FontWeight

  kind = item.family
  if kind == 'polaris' and getattr(item, 'family_detail', False):
    surface = skin('polaris')
    rl.draw_texture_pro(surface, rl.Rectangle(0, 0, 516, 100), item.rect, rl.Vector2(0, 0), 0, rl.WHITE)
  atlas = title(item.family_label, kind)
  phase = int(rl.get_time() * 30 / 1.8) % 30
  rl.draw_texture_pro(atlas, rl.Rectangle(0, phase * 38, atlas.width, 38), rl.Rectangle(x + 16, y + 9, atlas.width, 38), rl.Vector2(0, 0), 0, rl.WHITE)
  text, tint, width, fill, edge = BADGES[kind]
  color = rl.Color(*(tuple(bytes.fromhex(tint)) + (255,)))
  badge = rl.Rectangle(x + 15, y + 66, width, 26)
  rl.draw_rectangle_rounded(badge, 0.65, 8, rl.Color(*fill))
  rl.draw_rectangle_rounded_lines_ex(badge, 0.65, 8, 1, rl.Color(*edge))
  rl.draw_text_ex(gui_app.font(FontWeight.MEDIUM), text, rl.Vector2(x + 23, y + 69), 18, 0, color)
