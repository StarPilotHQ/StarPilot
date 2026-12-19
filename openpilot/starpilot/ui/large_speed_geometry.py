"""Speed group geometry shared by rendering, input and layout metadata."""

import math

LEGACY_WIDTH = 488
HORIZON_SPEED_X, HORIZON_SPEED_Y = 88, 85
HORIZON_CENTER_SPEED_X = 640
HORIZON_SIGN_X, HORIZON_SIGN_Y = 1868, 60
HORIZON_CARD_WIDTH = 240
HORIZON_ACTIVE_HEIGHT = 220
HORIZON_CARD_PAD_Y = 16
HORIZON_CARD_HEIGHT = HORIZON_ACTIVE_HEIGHT + 2 * HORIZON_CARD_PAD_Y
US_SIGN_ASPECT = 4 / 5
US_VISION_LABEL_FRACTION = .8
HORIZON_US_OUTLINE = (184, HORIZON_ACTIVE_HEIGHT)
HORIZON_SIGN_SCALE = .88
HORIZON_VIENNA_RING_SCALE = 1.58
WIDTH = HORIZON_CARD_WIDTH
CARD_HEIGHT = HORIZON_CARD_HEIGHT
CRUISE_SCALE_RANGE = (50, 150, 100)
SPEED_CARD_WIDGETS = ('cruise_limits', 'current_speed')
CRUISE_OPACITY_RANGE = (0, 100, 0)
# The compact display's physical size at 402.5 PPI, enlarged 1.3x: the windshield-mounted screen is
# read at arm's length, and this puts the numbers near 27 arcmin at 70 cm (ISO 15008 recommends 20).
PHYSICAL_SCALE = math.hypot(2160, 1080) / 6 / 300
LARGE_SIGN_SCALE = PHYSICAL_SCALE * 1.3
SIGN_WIDTH, SIGN_HEIGHT = 128, 144
GAP = 8
SOURCE_ROW_HEIGHT = 76
PADDING = 24

LIMIT_RECTS = {'large': (88, 75, WIDTH, CARD_HEIGHT), 'compact': (314, 10, SIGN_WIDTH, SIGN_HEIGHT)}

CONFIRMATION_SCALE = {'large': LARGE_SIGN_SCALE, 'compact': 1.0}
# Open-prompt buttons are sized for fingers, which do not change with viewing distance.
PROMPT_SCALE = {'large': PHYSICAL_SCALE, 'compact': 1.0}
CONFIRMATION_HEIGHT = {'large': 168, 'compact': 152}
CONFIRMATION_HEADER = 40
CONFIRMATION_BUTTON = {'large': 180, 'compact': 150}
CONFIRMATION_GAP = 12
CONFIRMATION_PADDING = 8
COMPACT_PADDING = 3


def scaled_dim(value: float, scale: float) -> int:
  """Round half up so Python bounds match Galaxy's Math.round."""
  return math.floor(value * scale + .5)


def valid_cruise_scale(placement: dict) -> bool:
  return type(placement.get('scale')) is int and CRUISE_SCALE_RANGE[0] <= placement['scale'] <= CRUISE_SCALE_RANGE[1]


def horizon_confirmation_buttons(bounds, *, scale=1.0):
  """Stacked Accept/Reject button hitboxes inside the Horizon active slot."""
  left, top, right, _ = bounds
  return ((left + 14 * scale, top + 34 * scale, right - 14 * scale, top + 120 * scale),
          (left + 14 * scale, top + 130 * scale, right - 14 * scale, top + 216 * scale))


def cruise_scale(placement: dict | None) -> float:
  return placement['scale'] / 100 if placement and valid_cruise_scale(placement) else 1.


def cruise_opacity(placement: dict | None) -> int:
  opacity = (placement or {}).get('opacity')
  return opacity if type(opacity) is int and 0 <= opacity <= 100 else CRUISE_OPACITY_RANGE[2]


def sources_extent(document: dict) -> int:
  """Unscaled extra height the cruise widget takes for speed-limit sources."""
  if document.get('speedSources') is not True:
    return 0
  return SOURCE_ROW_HEIGHT + (GAP if document.get('speedSourcesCard') is True else 0)


def migrate_legacy_cruise(placement: dict) -> None:
  """Strip legacy horizontal/vertical style and fill scale and opacity defaults."""
  if placement.get('size') in ('horizontal', 'vertical'):
    placement.pop('size')
  placement.setdefault('scale', CRUISE_SCALE_RANGE[2])
  placement.setdefault('opacity', CRUISE_OPACITY_RANGE[2])


def scaled_card_size(width: float, height: float, placement: dict | None) -> tuple[int, int]:
  s = cruise_scale(placement)
  return scaled_dim(width, s), scaled_dim(height, s)


# Box (x, y, width, height) of each speed widget Show choice, within the layout drawn for Both.
SPEED_DISPLAY_RECTS = {
  'left': {'both': (0, 0, 580, 220), 'speed': (0, 0, 360, 220), 'max': (296, 23, 180, 110)},
  'centered': {'both': (0, 0, 580, 220), 'speed': (110, 0, 360, 220), 'max': (315, 46, 180, 110)},
  'projection': {'both': (0, 0, 580, 300), 'speed': (110, 0, 360, 300), 'max': (315, 101, 180, 110)},
}


def speed_display(document: dict) -> str:
  if document.get('hideCurrentSpeed') is True:
    return 'max'
  return 'both' if document.get('showMaxSpeed', True) is not False else 'speed'


def speed_display_rect(document: dict, *, projection: bool = False) -> tuple[int, int, int, int]:
  layout = 'projection' if projection else 'centered' if document.get('centerSpeedDisplay') is True else 'left'
  return SPEED_DISPLAY_RECTS[layout][speed_display(document)]


def speed_size(document: dict, placement: dict | None, *, projection: bool = False) -> tuple[int, int]:
  _, _, width, height = speed_display_rect(document, projection=projection)
  return scaled_card_size(width, height, placement)


def speed_origin(document: dict, placement: dict, *, projection: bool = False) -> tuple[float, float]:
  """Top-left of the Both layout for a speed widget saved at its shown box."""
  left, top, _, _ = speed_display_rect(document, projection=projection)
  s = cruise_scale(placement)
  return float(placement['x'] - scaled_dim(left, s)), float(placement['y'] - scaled_dim(top, s))


def moved_speed_box(before: dict, after: dict, placement: dict, *, projection: bool = False) -> tuple[float, float]:
  """Speed widget x and y after a Show change, keeping what is drawn in place."""
  old, new = speed_display_rect(before, projection=projection), speed_display_rect(after, projection=projection)
  s = cruise_scale(placement)
  return (placement['x'] - scaled_dim(old[0], s) + scaled_dim(new[0], s),
          placement['y'] - scaled_dim(old[1], s) + scaled_dim(new[1], s))


def cruise_size(placement: dict | None = None, document: dict | None = None) -> tuple[int, int]:
  """Scaled (width, height) of the standalone SLC widget, including sources if shown."""
  extra = sources_extent(document) if document is not None else 0
  return scaled_card_size(WIDTH, CARD_HEIGHT + extra, placement)


def confirmation_bounds(profile, x, y, *, opened=False, placement=None):
  if str(profile) == 'compact':
    # Compact anchors the notice and open prompt to its sign.
    scale = CONFIRMATION_SCALE[profile]
    width = 2 * COMPACT_PADDING + 2 * CONFIRMATION_BUTTON[profile] + CONFIRMATION_GAP if opened else 240
    left = x - 162 if opened else x - 100
    top = y - 8
    height = CONFIRMATION_HEIGHT[profile] if opened else 159
    return left, top, left + width * (PROMPT_SCALE if opened else CONFIRMATION_SCALE)[profile], top + height * scale
  s = cruise_scale(placement)
  return x, y + HORIZON_CARD_PAD_Y * s, x + WIDTH * s, y + (HORIZON_CARD_PAD_Y + HORIZON_ACTIVE_HEIGHT) * s


def confirmation_buttons(profile, bounds, *, placement=None):
  left, top, _, bottom = bounds
  if str(profile) == 'compact':
    scale = PROMPT_SCALE[profile]
    return tuple((left + (COMPACT_PADDING + x) * scale, top + CONFIRMATION_HEADER * CONFIRMATION_SCALE[profile],
                  left + (COMPACT_PADDING + x + CONFIRMATION_BUTTON[profile]) * scale, bottom)
                 for x in (0, CONFIRMATION_BUTTON[profile] + CONFIRMATION_GAP))
  return horizon_confirmation_buttons(bounds, scale=cruise_scale(placement))


def confirmation_footprint(profile, placement=None):
  if str(profile) == 'compact':
    left, top, right, bottom = confirmation_bounds(profile, 0, 0, opened=True)
    # The notice is taller than the open buttons on Compact.
    bottom = max(bottom, confirmation_bounds(profile, 0, 0)[3])
    return {'x': left, 'y': top, 'width': right - left, 'height': bottom - top}
  width, height = cruise_size(placement)
  return {'x': 0, 'y': 0, 'width': width, 'height': height}
