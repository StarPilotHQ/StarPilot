"""Rounded rectangles drawn with a corner radius in pixels.

Raylib's `roundness` is a fraction of the rectangle's shorter side (corner = roundness * min(w, h) / 2), so one fixed
fraction gives every differently sized widget a different corner. These helpers take the radius in pixels instead:
RADIUS for cards, panels and frames, PILL for fully round shapes (chips, pills, dots).
"""

import math

from openpilot.starpilot.ui.raylib import rl

RADIUS = 16.0
PILL = math.inf   # fully round ends: the corner is half the shorter side


def roundness(rect, r: float = RADIUS) -> float:
  """Raylib roundness that draws a corner of r pixels (PILL: 1.0)."""
  if r == PILL:
    return 1.0
  return max(0.0, min(1.0, 2.0 * r / max(1.0, min(rect.width, rect.height))))


def segments(rect, r: float = RADIUS) -> int:
  effective = min(r, min(rect.width, rect.height) / 2)
  return max(12, min(28, int(round(max(2.0, effective) * 1.25))))


def draw_round_fill(rect, color, r: float = RADIUS) -> None:
  rl.draw_rectangle_rounded(rect, roundness(rect, r), segments(rect, r), color)


def draw_round_stroke(rect, color, thick: float = 1, r: float = RADIUS) -> None:
  """Outline on the rectangle's edge with the same corner as draw_round_fill. Raylib 6 offsets outline vertices by half a
  pixel; the rectangle is grown by that half pixel on each side and the roundness kept at r pixels."""
  expanded = rl.Rectangle(rect.x - 0.5, rect.y - 0.5, rect.width + 1, rect.height + 1)
  rl.draw_rectangle_rounded_lines_ex(expanded, roundness(expanded, r if r == PILL else r + 0.5), segments(expanded, r), thick,
                                     color)
