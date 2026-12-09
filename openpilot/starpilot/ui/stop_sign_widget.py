"""Ephemeral STOP display beside the existing speed sign on both profiles."""
import math
import time

from openpilot.starpilot.speed_limits.vision.stop_observation import STOP_MAX_AGE_NS
from openpilot.starpilot.ui.large_speed_geometry import LARGE_SIGN_SCALE, LIMIT_RECTS
from openpilot.starpilot.ui.onroad_customization import compact_cluster, offset, placement
from openpilot.starpilot.ui.onroad_state import AlertSize, horizon_card, slc_action_occludes
from openpilot.starpilot.ui.appearance_preferences import CameraViewChoice
from openpilot.starpilot.ui.presentation import FontRole, Profile
from openpilot.starpilot.ui.raylib import rl
from openpilot.starpilot.ui.speed_limit_widget import draw_line, draw_text, sign_text_scale


def stop_sign_bounds(profile: Profile, state):
  widget = 'speed_limit' if profile == Profile.COMPACT else 'cruise_limits'
  saved = placement(state.customization, profile, widget)
  if not saved['enabled']:
    return None
  if profile == Profile.LARGE:
    # Beside the card's sign, on the side facing the middle of the road.
    card = horizon_card(state)
    x, y, width, height = card.rect
    scale = LARGE_SIGN_SCALE * card.scale
    middle = (card.slot[1] + card.slot[3]) / 2 if card.slot else y + height / 2
    left = x - 24 * card.scale - 100 * scale if x + width / 2 > state.viewport_width / 2 else x + width + 24 * card.scale
    top = middle - 50 * scale
  else:
    x, y, _, _ = LIMIT_RECTS[profile]
    dx, dy = offset(state.customization, profile, widget)
    scale = .7
    left = x + dx - 94
    top = y + dy + 8
    if compact_cluster(state.customization):
      left, top, scale = 392 + dx, 12 + dy, .5
  if slc_action_occludes(profile, state, (left, top, left + 100 * scale, top + 100 * scale)):
    return None
  return left, top, 100 * scale, scale


def render_stop_sign(fonts, state) -> None:
  if (state.alert.size != AlertSize.NONE or state.reverse_driver_camera or state.reversing or
      state.appearance.camera_view == CameraViewChoice.DRIVER):
    return
  now = state.observed_ns or time.monotonic_ns()
  if not state.stop_sign_observed_ns > 0 or not 0 <= now - state.stop_sign_observed_ns < STOP_MAX_AGE_NS:
    return
  bounds = stop_sign_bounds(fonts.profile, state)
  if bounds is None:
    return
  draw_stop_sign(fonts, bounds[0], bounds[1], scale=bounds[3])


def draw_stop_sign(fonts, x: float, y: float, *, scale: float = 1) -> None:
  white = rl.Color(244, 247, 245, 255)
  center = rl.Vector2(x + 50 * scale, y + 50 * scale)
  radius = 50 * scale / math.cos(math.pi / 8)
  if fonts.profile == Profile.LARGE:
    rl.draw_poly(center, 8, radius, 22.5, rl.Color(10, 17, 19, 230))
  vertices = [rl.Vector2(center.x + radius * math.cos(math.radians(22.5 + i * 45)),
                         center.y + radius * math.sin(math.radians(22.5 + i * 45))) for i in range(8)]
  for i, point in enumerate(vertices):
    draw_line(fonts.profile, point, vertices[(i + 1) % 8], 2 * scale, white)
  size = 28 * sign_text_scale(fonts.profile, scale)
  left, right = fonts.horizontal_ink('STOP', FontRole.BOLD, size)
  top, bottom = fonts.vertical_ink('STOP', FontRole.BOLD, size)
  draw_text(fonts, 'STOP', FontRole.BOLD, size, center.x - (left + right) / 2, center.y - (top + bottom) / 2, white)
