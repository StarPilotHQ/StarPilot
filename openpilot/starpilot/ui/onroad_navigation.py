from collections import OrderedDict
from datetime import datetime, timedelta
import hashlib
import math
import time

from openpilot.starpilot.ui.raylib import draw_circle_gradient_legacy, rl

from openpilot.starpilot.navigation.wire import PHONE_SOURCE_PREFIX
from openpilot.starpilot.ui.appearance_preferences import CameraViewChoice
from openpilot.starpilot.ui.navigation_icons import ASSETS, MANIFEST, icon_name
from openpilot.starpilot.ui.navigation_state import AUTO_TURNS, distance_text, maneuver_text
from openpilot.starpilot.ui.onroad_customization import NAV_CARD_SIZE
from openpilot.starpilot.ui.presentation import FontRole, Profile


FAR_TURN_M = 1500.
THEN_MAX_GAP_M = 400.
LANES_SHOW_M = 800.
CUES = {'assist': ('Turn assist', (96, 214, 146)), 'ready': ('Turn ready', (178, 150, 255)), 'blindspot': ('Blind spot', (255, 112, 112)),
        'signalLeft': ('Signal left', (255, 194, 84)), 'signalRight': ('Signal right', (255, 194, 84)),
        'signal': ('Signal to turn', (255, 194, 84)), 'slowing': ('Slowing for turn', (178, 150, 255))}
NEEDED_SECONDS = 20.
NEEDED_RANGE_M = (300., 1000.)
PILL_SIZE = (236, 72)
CHIP_SIZE = 72
OPEN_S, CLOSE_S = .32, .45
REMINDER_S = 20.
GLASS = rl.Color(12, 10, 22, 236)
CHIP = rl.Color(12, 10, 22, 200)
SHADOW = rl.Color(0, 0, 0, 80)
GLASS_EDGE = rl.Color(196, 170, 255, 110)
GLASS_SHINE = rl.Color(170, 140, 240, 46)
SIGNAL_ARROW = rl.Color(178, 150, 255, 255)
SIGNAL_DISTANCE = rl.Color(199, 174, 247, 255)


def _overlaps_slc_actions(rect, profile, state) -> bool:
  from openpilot.starpilot.ui.onroad_state import slc_action_occludes
  return slc_action_occludes(profile, state, (rect.x, rect.y, rect.x + rect.width, rect.y + rect.height))


def arrival_time(remaining_seconds: float, now: datetime) -> str:
  arrival = now + timedelta(seconds=max(0, remaining_seconds))
  return arrival.strftime('%I:%M %p').lstrip('0')


SOURCE_MARK = rl.Color(160, 126, 220, 230)


def _source_mark(phone, x, y, size):
  """A quiet glyph for where guidance comes from: a phone for phone navigation, a folded map otherwise."""
  thick = max(1.5, size * .09)
  if phone:
    width = size * .58
    left = x + (size - width) / 2
    rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(left, y, width, size), .35, 8, thick, SOURCE_MARK)
    rl.draw_line_ex(rl.Vector2(x + size * .42, y + size * .82), rl.Vector2(x + size * .58, y + size * .82), thick, SOURCE_MARK)
    return
  outline = ((0, .14), (.33, 0), (.67, .14), (1, 0), (1, .86), (.67, 1), (.33, .86), (0, 1))
  points = [(x + px * size, y + py * size) for px, py in outline]
  segments = list(zip(points, points[1:] + points[:1], strict=True)) + [(points[1], points[6]), (points[2], points[5])]
  for (ax, ay), (bx, by) in segments:
    # Overlap each stroke slightly so the corners close.
    length = max(1e-6, ((bx - ax) ** 2 + (by - ay) ** 2) ** .5)
    dx, dy = (bx - ax) / length * thick / 2, (by - ay) / length * thick / 2
    rl.draw_line_ex(rl.Vector2(ax - dx, ay - dy), rl.Vector2(bx + dx, by + dy), thick, SOURCE_MARK)


def maneuver_needed(nav, speed_mps) -> bool:
  """The next maneuver is close enough for turn slowdown, turn intents or lane guidance to matter."""
  if nav.arrived:
    return True
  speed = speed_mps if speed_mps is not None and math.isfinite(speed_mps) and speed_mps > 0 else 0.
  window = min(NEEDED_RANGE_M[1], max(NEEDED_RANGE_M[0], speed * NEEDED_SECONDS))
  return nav.distance_m <= window or (bool(nav.lanes) and nav.distance_m <= LANES_SHOW_M)


def _glass_glow(center, radius, shine):
  try:
    rl.draw_circle_gradient(center, radius, shine, rl.BLANK)
  except (RuntimeError, TypeError):
    draw_circle_gradient_legacy(int(center.x), int(center.y), radius, shine, rl.BLANK)


def render_signal_prompt(fonts, nav, metric, width, height, *, card=False):
  turn = nav.cue in AUTO_TURNS
  right = nav.signal_side == 'right'
  scale = min(height / 240, width / 480)
  cx, top = width / 2, (height - 240 * scale) / 2
  if card:
    rl.draw_rectangle_rounded(rl.Rectangle(0, 0, width, height), .2, 16, rl.Color(28, 19, 52, 235))
  else:
    rl.draw_rectangle_gradient_v(0, 0, int(width), int(height), rl.Color(28, 19, 52, 222), GLASS)
  _glass_glow(rl.Vector2(cx, top + 64 * scale), (64 if card else 148) * scale, GLASS_SHINE)
  inset = 4 * scale
  frame = rl.Rectangle(inset, inset, width - 2 * inset, height - 2 * inset)
  rl.draw_rectangle_rounded_lines_ex(frame, .2, 16, 2 * scale, GLASS_EDGE)

  def point(x, y):
    return rl.Vector2(cx + (x if right else -x) * scale, top + y * scale)

  # Mirror the entire path and keep the arrowhead counterclockwise on both sides.
  if turn:
    tip, a, b = point(104, 58), point(36, 12), point(36, 104)
    rl.draw_line_ex(point(-83, 128), point(-83, 101), 36 * scale, SIGNAL_ARROW)
    start = 180 if right else 270
    rl.draw_ring(point(-40, 101), 25 * scale, 61 * scale, start, start + 90, 24, SIGNAL_ARROW)
    rl.draw_line_ex(point(-40, 58), point(42, 58), 36 * scale, SIGNAL_ARROW)
  else:
    for y in (12, 57, 102):
      rl.draw_line_ex(point(-6, y), point(-6, y + 26), 6 * scale, rl.Color(255, 255, 255, 175))
    tip, a, b = point(84, 13), point(2, 13), point(84, 89)
    bend = point(-68, 109)
    rl.draw_line_ex(point(-68, 128), bend, 32 * scale, SIGNAL_ARROW)
    rl.draw_circle_v(bend, 16 * scale, SIGNAL_ARROW)
    rl.draw_line_ex(bend, point(56, 39), 32 * scale, SIGNAL_ARROW)
  rl.draw_triangle(tip, a if right else b, b if right else a, SIGNAL_ARROW)

  title = f"{'TURN' if turn else 'MOVE'} {'RIGHT' if right else 'LEFT'} - SIGNAL"
  if nav.distance_m < (1000 if metric else 30):
    distance = f'{max(1, round(nav.distance_m))} m' if metric else f'{max(1, round(nav.distance_m * 3.28084))} ft'
  else:
    distance = distance_text(nav.distance_m, metric)
  for text, size, y, color in ((title, 42, 160, rl.WHITE), (f'in {distance}' + (' - check blind spot' if nav.check_blind_spot else ''), 34, 206, SIGNAL_DISTANCE)):
    size *= scale
    measured = fonts.measure(text, FontRole.BOLD, size).width
    size *= min(1., (width - 32 * scale) / measured)
    x = cx - fonts.measure(text, FontRole.BOLD, size).width / 2
    ink = fonts.vertical_ink(text, FontRole.BOLD, size)
    fonts.draw(text, FontRole.BOLD, size, x, top + y * scale - sum(ink) / 2, color)


class NavigationCard:
  def __init__(self, fonts, *, clock=None, monotonic=None):
    self.fonts = fonts
    self.clock = clock or (lambda: datetime.now().astimezone())
    self.monotonic = monotonic or time.monotonic
    self.collapsed = False
    self._shown = None
    self._override = None
    self._progress = 1.
    self._tick = None
    self._alpha = 1.
    self._eased = 1.
    self._glass = False
    self._key = None
    self._press = None
    self._textures = OrderedDict()
    self._text_layout = None
    self._total = 0.
    self._reminded = (None, 0.)  # the drive's reminder and when this screen first drew it
    self._wall = None  # (monotonic second, wall clock minus monotonic), for content_key

  def bounds(self, state):
    if (state.navigation is None or state.alert.size != 'none' or state.reverse_driver_camera or
        state.appearance.camera_view in (CameraViewChoice.DRIVER, CameraViewChoice.NONE)):
      return None
    if state.navigation.reminder and state.navigation.key == self._reminded[0] and self.monotonic() >= self._reminded[1] + REMINDER_S:
      return None
    if state.navigation.key != self._key:
      self._key, self.collapsed, self._total = state.navigation.key, False, 0.
      self._shown = self._override = self._tick = None
      self._progress = 1.
    if self._auto_hide(state):
      self.collapsed = self._auto_collapsed(state)
    rect = self._placed(state)
    # A live SLC decision keeps its touch priority only where its buttons actually sit on the card.
    if rect is not None and _overlaps_slc_actions(rect, self.fonts.profile, state):
      return None
    return rect

  def _placed(self, state):
    if self.fonts.profile == Profile.COMPACT:
      placed = state.customization["layouts"]["compact"].get("nav_card")
      if placed is not None and not placed["enabled"]:
        return None
      x, y = (placed["x"], placed["y"]) if placed is not None else (96, 16)
      if state.navigation.waiting:
        return rl.Rectangle(x, y, 368, 66) if state.navigation.reminder else rl.Rectangle(x, y, 290, 42)
      if self._auto_hide(state):
        card = rl.Rectangle(x, y, 368, 142)
        if self.collapsed:
          return self._chip_rect(state) or rl.Rectangle(-1000, -1000, 0, 0)
        return self._pill_rect(state, card) if self._pill(state) else card
      return rl.Rectangle(x + 148, y + 2, 72, 72) if self.collapsed else rl.Rectangle(x, y, 368, 142)
    # The card follows the right edge; legacy callers without a placement keep its fixed spot.
    placed = state.customization["layouts"]["large"].get("nav_card")
    if placed is not None and not placed["enabled"]:
      return None
    x, y = (placed["x"], placed["y"]) if placed is not None else (1230, 355)
    x += state.viewport_width - 1860
    width, height = (placed.get('width', NAV_CARD_SIZE[0]), placed.get('height', NAV_CARD_SIZE[1])) if placed else NAV_CARD_SIZE
    if state.navigation.waiting:
      return rl.Rectangle(x, y, min(480, width), 88) if state.navigation.reminder else rl.Rectangle(x, y, min(350, width), 54)
    icon_size = 112 * width / NAV_CARD_SIZE[0]
    return rl.Rectangle(x + width - icon_size, y, icon_size, icon_size) if self.collapsed else rl.Rectangle(x, y, width, height)

  def press(self, x, y, state):
    self.cancel()
    rect = self.bounds(state)
    if rect is not None and not state.navigation.waiting and rect.x <= x <= rect.x + rect.width and rect.y <= y <= rect.y + rect.height:
      self._press = (x, y, state.navigation.key)
      return True
    return False

  def move(self, x, y, state):
    if self._press is not None:
      px, py, key = self._press
      if abs(x - px) > 5 or abs(y - py) > 5 or self.bounds(state) is None or state.navigation.key != key:
        self.cancel()

  def release(self, x, y, state):
    self.move(x, y, state)
    if self._press is not None:
      if self._auto_hide(state) and state.navigation is not None:
        self._override = (self._maneuver(state.navigation), not self.collapsed)
      self.collapsed = not self.collapsed
    self.cancel()

  def _auto_hide(self, state):
    return state.customization.get('navAutoHide') is True

  def _glass_style(self, state):
    return self.fonts.profile == Profile.COMPACT and self._auto_hide(state)

  @staticmethod
  def _maneuver(nav):
    return nav.key, nav.maneuver_type, nav.modifier, nav.text

  def _auto_collapsed(self, state):
    nav = state.navigation
    maneuver = self._maneuver(nav)
    if self._override is not None:
      if self._override[0] == maneuver:
        return self._override[1]
      self._override = None
    if maneuver_needed(nav, state.speed_mps):
      self._shown = maneuver
    return self._shown != maneuver

  @staticmethod
  def _pill(state):
    return state.customization.get('navPopout') == 'pill'

  @staticmethod
  def _chip_rect(state):
    placed = state.customization["layouts"]["compact"].get("nav_chip")
    if placed is None or not placed["enabled"]:
      return None
    return rl.Rectangle(placed["x"], placed["y"], CHIP_SIZE, CHIP_SIZE)

  def _pill_rect(self, state, card):
    anchor = self._chip_rect(state) or rl.Rectangle(card.x, card.y, CHIP_SIZE, CHIP_SIZE)
    width, height = PILL_SIZE
    x = anchor.x if anchor.x + width <= 536 else max(0., anchor.x + CHIP_SIZE - width)
    return rl.Rectangle(x, anchor.y, width, height)

  def cancel(self):
    self._press = None

  def _icon(self, name):
    if name not in self._textures:
      data = (ASSETS / name).read_bytes()
      expected = MANIFEST[name]
      if len(data) != expected['bytes'] or hashlib.sha256(data).hexdigest() != expected['sha256']:
        raise ValueError('Navigation artwork differs from its manifest')
      texture = rl.load_texture(str(ASSETS / name))
      if not texture.id:
        raise RuntimeError('Unable to load navigation artwork')
      rl.set_texture_filter(texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
      self._textures[name] = texture
      if len(self._textures) > 16:
        rl.unload_texture(self._textures.popitem(last=False)[1])
    self._textures.move_to_end(name)
    return self._textures[name]

  def _lines(self, text, width, size, max_lines=2):
    key = (text, width, size, max_lines)
    if self._text_layout is not None and self._text_layout[0] == key:
      return self._text_layout[1]
    words, lines, line = text.split(), [], ''
    for word in words:
      candidate = f'{line} {word}'.strip()
      if line and self.fonts.measure(candidate, FontRole.SEMI_BOLD, size).width > width:
        lines.append(line)
        line = word
      else:
        line = candidate
    lines.append(line)
    if len(lines) > max_lines:
      lines = lines[:max_lines]
      lines[-1] += '...'
    for i, line in enumerate(lines):
      while len(line) > 3 and self.fonts.measure(line, FontRole.SEMI_BOLD, size).width > width:
        line = line[:-4] + '...' if line.endswith('...') else line[:-1] + '...'
      lines[i] = line
    self._text_layout = key, tuple(lines)
    return self._text_layout[1]

  def _fade(self, color):
    return color if self._alpha >= 1 else rl.Color(color.r, color.g, color.b, int(color.a * self._alpha))

  def _animate(self, state):
    now = self.monotonic()
    if self._tick is not None and 0 <= now - self._tick < .005:
      return self._eased
    dt = 0. if self._tick is None else min(max(now - self._tick, 0.), .1)
    self._tick = now
    if state.customization.get('reduceMotion') is True:
      self._progress = 0. if self.collapsed else 1.
    elif self.collapsed:
      self._progress = max(0., self._progress - dt / CLOSE_S)
    else:
      self._progress = min(1., self._progress + dt / OPEN_S)
    p = self._progress
    self._eased = p * p * (3 - 2 * p)
    return self._eased

  def _glass_layer(self, state, chip_layer):
    """Auto-hide look: a frosted chip at its own spot that blooms into a pill or a translucent card."""
    if self.bounds(state) is None:
      self.cancel()
      return
    placed = state.customization["layouts"]["compact"].get("nav_card")
    card = rl.Rectangle(*((placed["x"], placed["y"]) if placed is not None else (96, 16)), 368, 142)
    chip = self._chip_rect(state)
    eased = self._animate(state)
    self._glass = True
    try:
      if chip_layer and self._pill(state):
        self._render_pill(state, self._pill_rect(state, card), chip, eased)
      elif chip_layer:
        if chip is not None and eased < 1:
          self._alpha = 1 - eased
          self._render_chip(state, rl.Rectangle(chip.x, chip.y - 10 * eased, CHIP_SIZE, CHIP_SIZE))
      elif not self._pill(state) and eased > 0:
        self._alpha = eased
        scale = .82 + .18 * eased
        rl.rl_push_matrix()
        try:
          rl.rl_translatef(card.x + card.width / 2, card.y + 38, 0)
          rl.rl_scalef(scale, scale, 1)
          rl.rl_translatef(-card.width / 2, -38 + 8 * (1 - eased), 0)
          self._render_card(state, rl.Rectangle(0, 0, card.width, card.height))
        finally:
          rl.rl_pop_matrix()
    finally:
      self._alpha, self._glass = 1., False

  def _maneuver_icon(self, nav):
    kind = 'arrive' if nav.arrived else nav.maneuver_type
    if nav.key[0].startswith(PHONE_SOURCE_PREFIX) and (not kind or not nav.modifier and kind in ('turn', 'fork', 'off ramp')):
      kind = 'invalid'
    name = icon_name(kind, nav.modifier)
    return self._icon(name) if name else None

  def render_chip(self, state):
    if self._glass_style(state) and state.navigation is not None and not state.navigation.waiting:
      self._glass_layer(state, True)

  def _render_pill(self, state, rect, chip, eased):
    if chip is None and eased <= 0:
      return
    nav = state.navigation
    self._alpha = 1. if chip is not None else eased
    width = CHIP_SIZE + (rect.width - CHIP_SIZE) * eased
    left = rect.x if chip is None or rect.x == chip.x else rect.x + rect.width - width
    pill = rl.Rectangle(left, rect.y, width, rect.height)
    if eased <= 0:
      self._render_chip(state, pill)
      return
    roundness = 1.
    rl.draw_rectangle_rounded(rl.Rectangle(pill.x - 1, pill.y + 3, pill.width + 2, pill.height), roundness, 16, self._fade(SHADOW))
    rl.draw_rectangle_rounded(pill, roundness, 16, self._fade(GLASS))
    rl.draw_rectangle_gradient_v(int(pill.x + 24), int(pill.y + 2), max(1, int(pill.width - 48)), int(pill.height * .45),
                                 self._fade(GLASS_SHINE), self._fade(rl.Color(0, 0, 0, 0)))
    rl.draw_rectangle_rounded_lines_ex(pill, roundness, 16, 1.5, self._fade(GLASS_EDGE))
    icon = self._maneuver_icon(nav)
    size = 42
    if icon is not None:
      rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                          rl.Rectangle(pill.x + 15, pill.y + (pill.height - size) / 2, size, size), rl.Vector2(0, 0), 0, self._fade(rl.WHITE))
    if eased < .7:
      return
    alpha, self._alpha = self._alpha, self._alpha * (eased - .7) / .3
    x, room = pill.x + 68, pill.x + pill.width - 22 - (pill.x + 68)
    distance = ('Arrived' if nav.arrived else distance_text(nav.distance_m, state.metric) if nav.distance_known else
                maneuver_text(nav.maneuver_type, nav.modifier))
    self.fonts.draw(distance, FontRole.BOLD, 28, x, pill.y + 9, self._fade(rl.WHITE))
    side = nav.signal_side
    line = f'Signal {side}' if side else self._lines(nav.text, room, 16, max_lines=1)[0]
    self.fonts.draw(line, FontRole.SEMI_BOLD, 16, x, pill.y + 42, self._fade(rl.Color(222, 214, 244, 255)))
    self._alpha = alpha

  def _render_chip(self, state, rect):
    nav = state.navigation
    center = rl.Vector2(rect.x + rect.width / 2, rect.y + rect.height / 2)
    rl.draw_circle_v(rl.Vector2(center.x, center.y + 3), rect.width / 2 + 1, self._fade(SHADOW))
    rl.draw_circle_v(center, rect.width / 2, self._fade(CHIP))
    _glass_glow(rl.Vector2(center.x, center.y - 8), rect.width / 2 - 4, self._fade(GLASS_SHINE))
    rl.draw_ring(center, rect.width / 2 - 1.5, rect.width / 2, 0, 360, 48, self._fade(GLASS_EDGE))
    icon = self._maneuver_icon(nav)
    size = 42
    if icon is not None:
      rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                          rl.Rectangle(center.x - size / 2, center.y - size / 2, size, size), rl.Vector2(0, 0), 0, self._fade(rl.WHITE))

  def render(self, state):
    rect = self.bounds(state)
    if rect is None:
      self.cancel()
      return
    if state.navigation.waiting:
      if state.navigation.reminder and state.navigation.key != self._reminded[0]:
        self._reminded = (state.navigation.key, self.monotonic())
      rl.draw_rectangle_rounded(rect, .4, 8, rl.Color(15, 13, 23, 235))
      lines = state.navigation.text.split('\n')
      size = min(rect.height * .5, rect.width / (15 if len(lines) == 1 else 20.5))
      step = size * 1.35
      top = rect.y + (rect.height - size - step * (len(lines) - 1)) / 2
      _source_mark(True, rect.x + 10, rect.y + (rect.height - size) / 2, size)
      for index, line in enumerate(lines):
        self.fonts.draw(line, FontRole.MEDIUM, size, rect.x + size + 16, top + index * step, rl.WHITE)
      return
    if self._glass_style(state):
      self._glass_layer(state, False)
      return
    scale = rect.width / (112 if self.collapsed else NAV_CARD_SIZE[0]) if self.fonts.profile != Profile.COMPACT else 1
    if scale != 1:
      rl.rl_push_matrix()
      try:
        rl.rl_translatef(rect.x, rect.y, 0)
        rl.rl_scalef(scale, scale, 1)
        self._render_card(state, rl.Rectangle(0, 0, rect.width / scale, rect.height / scale))
      finally:
        rl.rl_pop_matrix()
    else:
      self._render_card(state, rect)

  def content_key(self, state):
    """What the large card shows, as a cache key; None while auto-hide animates."""
    nav = state.navigation
    if nav is None or self._auto_hide(state):
      return None
    phone = nav.key[0].startswith(PHONE_SOURCE_PREFIX)
    if nav.waiting:
      return 'waiting', nav.text, phone
    if self.collapsed:
      return 'collapsed', nav.arrived, nav.maneuver_type, nav.modifier, phone
    distance = ('Arrived' if nav.arrived else distance_text(nav.distance_m, state.metric) if nav.distance_known else
                maneuver_text(nav.maneuver_type, nav.modifier))
    lanes = () if nav.arrived or nav.distance_m > LANES_SHOW_M else nav.lanes
    then = None
    if nav.then_type and nav.then_distance_m is not None and 1 < nav.then_distance_m - nav.distance_m <= THEN_MAX_GAP_M:
      then = nav.then_type, nav.then_modifier
    eta = trip = done = None
    if nav.totals_known and not nav.arrived:
      now = self.monotonic()
      if self._wall is None or int(now) != self._wall[0]:  # self.clock() (a zone lookup) once a second
        self._wall = int(now), self.clock().timestamp() - now
      eta = int((now + self._wall[1] + max(0, nav.remaining_seconds)) // 60)  # the arrival minute shown
      trip = distance_text(nav.remaining_distance_m, state.metric), max(1, round(nav.remaining_seconds / 60))
      total = max(self._total, nav.remaining_distance_m)
      if total > 0:
        done = round(min(1., max(0., 1 - nav.remaining_distance_m / total)), 3)  # under half a pixel of the bar
    return (nav.cue, nav.arrived, nav.maneuver_type, nav.modifier, phone, distance, nav.distance_m > FAR_TURN_M, repr(lanes),
            nav.text, nav.check_blind_spot, then, eta, trip, done)

  def _render_card(self, state, rect):
    nav = state.navigation
    compact = self.fonts.profile == Profile.COMPACT
    cue = CUES.get(nav.cue)
    if self._glass:
      rl.draw_rectangle_rounded(rl.Rectangle(rect.x - 1, rect.y + 3, rect.width + 2, rect.height + 2), .2, 8, self._fade(SHADOW))
      rl.draw_rectangle_rounded(rect, .2, 8, self._fade(GLASS))
      shine = rl.Rectangle(rect.x + 2, rect.y + 2, rect.width - 4, rect.height * .45)
      rl.draw_rectangle_gradient_v(int(shine.x + 14), int(shine.y), int(shine.width - 28), int(shine.height),
                                   self._fade(GLASS_SHINE), self._fade(rl.Color(0, 0, 0, 0)))
      rl.draw_rectangle_rounded_lines_ex(rect, .2, 8, 1.5, self._fade(GLASS_EDGE))
    else:
      rl.draw_rectangle_rounded(rect, .2, 8, self._fade(rl.Color(15, 13, 23, 255 if compact else 245)))
      rl.draw_rectangle_rounded_lines_ex(rect, .2, 8, 4 if cue else 2,
                                         self._fade(rl.Color(*cue[1], 255) if cue else rl.Color(160, 126, 220, 190)))
    icon = self._maneuver_icon(nav)
    if self.collapsed:
      if icon is None:
        return
      size = 64 if compact else 100
      rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                          rl.Rectangle(rect.x + (rect.width - size) / 2, rect.y + (rect.height - size) / 2, size, size),
                          rl.Vector2(0, 0), 0, self._fade(rl.WHITE))
      return
    self._total = max(self._total, nav.remaining_distance_m)
    padding = 18 if compact else 24
    lanes = () if nav.arrived or nav.distance_m > LANES_SHOW_M else nav.lanes
    header = rect.height * ((.52 if lanes else .64) if compact else (.55 if lanes else .66))
    size = min(84 if compact else 122, header - 6)
    if not lanes and icon is not None:
      rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                          rl.Rectangle(rect.x + padding, rect.y + (header - size) / 2, size, size), rl.Vector2(0, 0), 0, self._fade(rl.WHITE))
    beside = not lanes and icon is not None
    x = rect.x + padding * (2 if beside else 1) + (size if beside else 0)
    width = rect.x + rect.width - padding - x
    distance_size, text_size = (32, 20) if compact else (66, 38)
    distance = ('Arrived' if nav.arrived else distance_text(nav.distance_m, state.metric) if nav.distance_known else
                maneuver_text(nav.maneuver_type, nav.modifier))
    far = not nav.arrived and nav.distance_m > FAR_TURN_M
    y = rect.y + (8 if compact else 12)
    self.fonts.draw(distance, FontRole.BOLD, distance_size, x, y, self._fade(rl.WHITE))
    mark = 18 if compact else 30
    mark_x, mark_y = rect.x + rect.width - padding - mark, y + (distance_size - mark) / 2
    if x + self.fonts.measure(distance, FontRole.BOLD, distance_size).width + mark / 2 < mark_x:
      _source_mark(nav.key[0].startswith(PHONE_SOURCE_PREFIX), mark_x, mark_y, mark)
    y += distance_size + (2 if compact else 4)
    lines = self._lines(nav.text, width, text_size, max_lines=1 if far or lanes else 2)
    for i, text in enumerate(lines):
      self.fonts.draw(text, FontRole.SEMI_BOLD, text_size, x, y + i * (text_size + 2), self._fade(rl.Color(222, 214, 244, 255)))
    if nav.arrived:
      return
    top = rect.y + header
    now = self.clock() if nav.totals_known else None
    eta = f'ETA {arrival_time(nav.remaining_seconds, now)}' if now is not None else ''
    right = rect.x + rect.width - padding
    bar_center = rect.y + rect.height - (11 if compact else 21)
    eta_size = 19 if compact else 32
    bar_right = right
    side = nav.signal_side
    if side:
      prompt = f'Turning {side} on route - signal' if nav.cue in AUTO_TURNS else f'Move {side} for route - ' + ('check blind spot, then signal' if nav.check_blind_spot else 'signal to change lanes')
      self.fonts.draw(prompt, FontRole.SEMI_BOLD, eta_size, rect.x + padding, bar_center - eta_size * .6, self._fade(rl.WHITE))
    elif eta:
      eta_width = self.fonts.measure(eta, FontRole.SEMI_BOLD, eta_size).width
      self.fonts.draw(eta, FontRole.SEMI_BOLD, eta_size, right - eta_width, bar_center - eta_size * (.55 if compact else .6),
                      self._fade(rl.Color(235, 225, 255, 255)))
      bar_right -= eta_width + (12 if compact else 18)
    if lanes:
      lane_top = top + (6 if compact else 9)
      lane_height = bar_center - (8 if compact else 12) - 6 - lane_top
      lane_left = rect.x + padding
      if cue:
        # The cue keeps its words beside a shorter lane strip, never just a tinted border.
        chip = 20 if compact else 28
        lane_left += self._cue(cue, lane_left, lane_top + (lane_height - chip) / 2, chip) + (8 if compact else 12)
      self._lane_strip(lanes, lane_left, lane_top, right, lane_height)
    else:
      chip = 20 if compact else 28
      if cue:
        self._cue(cue, rect.x + padding, top + 7, chip)
      else:
        self._then(nav, rect.x + padding, top + 7, chip)
      if not compact and nav.totals_known:
        trip = f'{distance_text(nav.remaining_distance_m, state.metric)} | {max(1, round(nav.remaining_seconds / 60))} min'
        trip_size = 32
        trip_width = self.fonts.measure(trip, FontRole.MEDIUM, trip_size).width
        self.fonts.draw(trip, FontRole.MEDIUM, trip_size, right - trip_width, top, self._fade(rl.Color(214, 210, 226, 255)))
    if nav.totals_known and self._total > 0 and not side:
      thick = 5 if compact else 6
      bar = rl.Rectangle(rect.x + padding, bar_center - thick / 2, bar_right - (rect.x + padding), thick)
      rl.draw_rectangle_rounded(bar, 1., 4, self._fade(rl.Color(160, 126, 220, 60)))
      done = min(1., max(0., 1 - nav.remaining_distance_m / self._total))
      if done > 0:
        rl.draw_rectangle_rounded(rl.Rectangle(bar.x, bar.y, max(thick, bar.width * done), thick), 1., 4, self._fade(rl.Color(178, 150, 255, 255)))

  def _lane_strip(self, lanes, x, y, right, height):
    """One cell per lane with the maneuver artwork for its arrow: usable lanes lit, the rest dim."""
    gap = max(4., height * .12)
    cell = min(height * 1.2, (right - x + gap) / len(lanes) - gap)
    x += (right - x - (cell + gap) * len(lanes) + gap) / 2
    size = min(height * .8, cell * .9)
    for i, (active, directions, chosen) in enumerate(lanes):
      box = rl.Rectangle(x + i * (cell + gap), y, cell, height)
      rl.draw_rectangle_rounded(box, .3, 6, self._fade(rl.Color(78, 62, 128, 255)) if active else self._fade(rl.Color(34, 30, 46, 255)))
      direction = chosen if active and chosen else (directions[0] if directions else 'straight')
      icon = self._icon(icon_name('turn', direction))
      rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                          rl.Rectangle(box.x + (box.width - size) / 2, box.y + (box.height - size) / 2, size, size),
                          rl.Vector2(0, 0), 0, self._fade(rl.WHITE) if active else self._fade(rl.Color(112, 104, 134, 255)))

  def _cue(self, cue, x, y, size):
    label, color = cue
    width = self.fonts.measure(label, FontRole.SEMI_BOLD, size - 4).width
    rl.draw_rectangle_rounded(rl.Rectangle(x, y - 4, width + 24, size + 8), .5, 8, self._fade(rl.Color(*color, 48)))
    self.fonts.draw(label, FontRole.SEMI_BOLD, size - 4, x + 12, y + 1, self._fade(rl.Color(*color, 255)))
    return width + 24

  def _then(self, nav, x, y, size):
    """A "Then <arrow>" chip when the turn after this one comes soon after it."""
    if not nav.then_type or nav.then_distance_m is None:
      return
    gap = nav.then_distance_m - nav.distance_m
    if not 1 < gap <= THEN_MAX_GAP_M:
      return
    label = 'Then'
    label_width = self.fonts.measure(label, FontRole.SEMI_BOLD, size - 4).width
    chip = rl.Rectangle(x, y - 4, label_width + size + 28, size + 8)
    rl.draw_rectangle_rounded(chip, .5, 8, self._fade(rl.Color(44, 37, 70, 255)))
    self.fonts.draw(label, FontRole.SEMI_BOLD, size - 4, x + 12, y + 1, self._fade(rl.Color(199, 174, 247, 255)))
    name = icon_name(nav.then_type, nav.then_modifier)
    if not name:
      return
    icon = self._icon(name)
    rl.draw_texture_pro(icon, rl.Rectangle(0, 0, icon.width, icon.height),
                        rl.Rectangle(x + label_width + 18, y - 1, size, size), rl.Vector2(0, 0), 0, self._fade(rl.WHITE))

  def close(self):
    for texture in self._textures.values():
      rl.unload_texture(texture)
    self._textures.clear()
