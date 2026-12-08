"""Board layout for the compact menus: two rows of tiles on the existing scrollers."""

from openpilot.starpilot.ui.raylib import rl

PAD = 10
GAP = 8
TOP = 16
ROW = 104
TALL = ROW * 2 + GAP
TILE_WIDTH = 224
HUB_WIDTH = 160
HUB_PITCH = HUB_WIDTH + GAP
RADIUS = 16

BACKGROUND = rl.Color(8, 9, 13, 255)
TILE = rl.Color(24, 26, 35, 255)
TILE_PRESSED = rl.Color(44, 47, 62, 255)
TILE_DISABLED = rl.Color(16, 17, 23, 255)
TILE_INFO = rl.Color(34, 36, 46, 255)
TRACK = rl.Color(52, 55, 66, 255)
KNOB_OFF = rl.Color(130, 134, 148, 255)
TEXT = rl.Color(255, 255, 255, 235)
TEXT_DIM = rl.Color(255, 255, 255, 90)
MUTED = rl.Color(150, 154, 168, 255)
ACCENT = rl.Color(150, 104, 255, 255)
VALUE = rl.Color(255, 180, 60, 255)
RED = rl.Color(214, 62, 62, 255)
RED_PRESSED = rl.Color(240, 96, 96, 255)

_enabled = False


def enabled() -> bool:
  return _enabled


def set_enabled(value: bool) -> None:
  global _enabled
  _enabled = value is True


def rounded(x: float, y: float, width: float, height: float, radius: float, color: rl.Color) -> None:
  rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, height), min(1.0, 2 * radius / max(1.0, min(width, height))), 12, color)


def tile(rect: rl.Rectangle, *, pressed: bool = False, available: bool = True, info: bool = False, red: bool = False) -> None:
  if red:
    color = RED_PRESSED if pressed else RED
  elif not available:
    color = TILE_DISABLED
  elif info:
    color = TILE_INFO
  else:
    color = TILE_PRESSED if pressed else TILE
  rounded(rect.x, rect.y, rect.width, rect.height, RADIUS, color)


def switch(x: float, y: float, on: bool, *, available: bool = True, width: float = 58, height: float = 30) -> None:
  alpha = 255 if available else 110
  track = ACCENT if on else TRACK
  rounded(x, y, width, height, height / 2, rl.Color(track.r, track.g, track.b, alpha))
  knob = rl.WHITE if on else KNOB_OFF
  rl.draw_circle_v(rl.Vector2(x + (width - height / 2 if on else height / 2), y + height / 2), height / 2 - 4,
                   rl.Color(knob.r, knob.g, knob.b, alpha))


def dots(x: float, y: float, count: int, selected: int) -> None:
  for index in range(count):
    rl.draw_circle_v(rl.Vector2(x - (count - 1 - index) * 16, y), 5, ACCENT if index == selected else TRACK)


def columns(sizes: list[tuple[float, float]]) -> tuple[list[tuple[float, float]], float]:
  """Place items left to right, stacking two short ones per column; returns positions and content width."""
  positions: list[tuple[float, float]] = []
  x = float(PAD)
  index = 0
  while index < len(sizes):
    width, height = sizes[index]
    if height <= ROW and index + 1 < len(sizes) and sizes[index + 1][1] <= ROW:
      pair = max(width, sizes[index + 1][0])
      positions += [(x, float(TOP)), (x, float(TOP + ROW + GAP))]
      x += pair + GAP
      index += 2
    else:
      positions.append((x, float(TOP) if height <= ROW else TOP + (TALL - height) / 2))
      x += width + GAP
      index += 1
  return positions, x - GAP + PAD if sizes else 2.0 * PAD


def hub_rect(index: int, scroll_x: float = 0.0, y: float = 0.0) -> tuple[float, float, float, float]:
  column, row = divmod(index, 2)
  return PAD + column * HUB_PITCH + scroll_x, y + TOP + row * (ROW + GAP), HUB_WIDTH, ROW


def hub_content(count: int) -> float:
  return 2 * PAD + (count + 1) // 2 * HUB_PITCH - GAP
