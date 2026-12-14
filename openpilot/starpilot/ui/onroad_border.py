"""Source-bound C4 turn and blindspot half-border presentation."""

from __future__ import annotations

import math

from openpilot.starpilot.ui.raylib import rl

from openpilot.starpilot.ui.pip_shaders import COMPACT_CORNER_FRACTION
from openpilot.system.ui.lib.application import gui_app
from openpilot.starpilot.ui.onroad_state import AlertSize, OnroadState


BLINDSPOT_RED = rl.Color(201, 34, 49, 255)
SIGNAL_YELLOW = rl.Color(255, 214, 0, 255)


def half_colors(state: OnroadState, time_s: float) -> tuple[rl.Color | None, rl.Color | None]:
  signals = state.border_signals
  if (not state.camera_available or state.alert.size == AlertSize.FULL or state.alert.critical or
      signals is None or not math.isfinite(time_s)):
    return None, None
  appearance = state.appearance
  blindspot_present = appearance.show_blindspot_border and (signals.left_blindspot or signals.right_blindspot)
  interval_ms = 250 if blindspot_present else 500
  blinker_on = (int(time_s * 1000) % (interval_ms * 2)) < interval_ms

  def color(blindspot: bool, blinker: bool) -> rl.Color | None:
    if appearance.show_blindspot_border and blindspot:
      return BLINDSPOT_RED
    if appearance.show_signal_border and blinker and blinker_on:
      return SIGNAL_YELLOW
    return None

  return color(signals.left_blindspot, signals.left_blinker), color(signals.right_blindspot, signals.right_blinker)


def compact_border(document) -> tuple[rl.Rectangle, int]:
  width = round(7 * document.get("borderWidth", 80) / 100)
  # Raylib extends the outline outward from this rectangle. Keep the entire arc inside the road viewport.
  # Operation Redshift wraps the entire panel, including the floating rail.
  return rl.Rectangle(width, width, 536 - 2 * width, 240 - 2 * width), width


def compact_roundness(stroke: int) -> float:
  # The outline grows outward. Subtract the stroke to keep the outside corner fixed.
  return 2 * (240 * COMPACT_CORNER_FRACTION - stroke) / (240 - 2 * stroke)


def draw_turn_signal(x: float, y: float, direction: int, alpha: int = 255, *, blocked: bool = False) -> None:
  name, width, height = ('blind_spot_left.png', 134, 150) if blocked else ('turn_signal_left.png', 104, 96)
  texture = gui_app.texture('icons_mici/onroad/' + name, width, height, flip_x=direction > 0)
  rl.draw_texture_ex(texture, rl.Vector2(x, y), 0, 1, rl.Color(255, 255, 255, alpha))


def render_compact_turn_signals(state: OnroadState, time_s: float) -> None:
  signals = state.border_signals
  if (not state.camera_available or state.alert.size != AlertSize.NONE or
      signals is None or not math.isfinite(time_s) or int(time_s / .375) % 2):
    return
  for active, x, direction in ((signals.left_blinker, 122, -1), (signals.right_blinker, 250, 1)):
    if active:
      draw_turn_signal(x, 5, direction)
