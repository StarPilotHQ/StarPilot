"""Native large onroad HUD artwork and geometry."""
from pathlib import Path

from openpilot.starpilot.ui.raylib import rl
from openpilot.system.ui.lib.application import gui_app

ASSETS = Path(__file__).with_name('assets') / 'horizon'
# Visible glyph bounds in the supersampled Inter label atlas (x, width, height).
GLYPHS = {
  'MAX': (2, 132, 40), 'MPH': (138, 139, 44), 'KM/H': (281, 139, 44), '–': (424, 25, 18),
  '0': (453, 104, 114), '1': (561, 77, 114), '2': (642, 96, 114), '3': (742, 99, 114), '4': (845, 104, 114),
  '5': (953, 100, 114), '6': (1057, 100, 114), '7': (1161, 92, 114), '8': (1257, 100, 114), '9': (1361, 101, 114),
}
# Blank atlas columns before each glyph's visible ink, so stacked labels can share a left edge.
INK_LEFT = {'MAX': 3, '–': 0, '5': 10, '7': 6}


def ink_left(text, height):
  if not text:
    return 0.
  token = text if text in GLYPHS else text[0]
  return INK_LEFT.get(token, 8) * height / GLYPHS[token][2]


def draw_art(name, rect, *, rotation=0., color=rl.WHITE):
  tex = gui_app.texture(str(ASSETS / name))
  center = rl.Rectangle(rect.x + rect.width / 2, rect.y + rect.height / 2, rect.width, rect.height)
  rl.draw_texture_pro(tex, rl.Rectangle(0, 0, tex.width, tex.height), center,
                      rl.Vector2(rect.width / 2, rect.height / 2), rotation, color)


def label_width(text, height):
  tokens = (text,) if text in GLYPHS else text
  return sum(GLYPHS[token][1] * height / GLYPHS[token][2] + 1 for token in tokens) - 1


def label(text, x, y, height, color):
  tex = gui_app.texture(str(ASSETS / 'labels.png'))
  tokens = (text,) if text in GLYPHS else text
  for token in tokens:
    left, w, h = GLYPHS[token]
    width = w * height / h
    rl.draw_texture_pro(tex, rl.Rectangle(left, 2, w, h), rl.Rectangle(x, y, width, height), rl.Vector2(0, 0), 0., color)
    x += width + 1


def draw_monitor(renderer, bounds):
  face_lost = renderer._is_active and not getattr(renderer, '_face_detected', True)
  warning = face_lost or renderer.attention_warning or (renderer._is_active and renderer._awareness_unfull)
  alpha = 255 if warning else round(255 * renderer._fade_filter.x)
  white, red = rl.Color(255, 255, 255, alpha), rl.Color(255, 61, 67, alpha)
  size = bounds.width * .90
  rect = rl.Rectangle(bounds.x + (bounds.width - size) / 2, bounds.y + (bounds.height - size) / 2, size, size)
  draw_art('person.png', rect, color=red if face_lost else white)
  if renderer.effective_active:
    draw_art('arc.png', rect, rotation=renderer._rotation_filter.x - 90, color=red if warning else white)
