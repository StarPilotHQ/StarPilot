"""The latest limit, its attention animation and override speed on both screens."""

import math
import time
from typing import cast

from openpilot.starpilot.ui.raylib import rl

from openpilot.starpilot.ui.large_speed_geometry import (CONFIRMATION_SCALE, HORIZON_SIGN_SCALE, HORIZON_US_OUTLINE,
                                                         HORIZON_VIENNA_RING_SCALE, LARGE_SIGN_SCALE, PHYSICAL_SCALE, PROMPT_SCALE,
                                                         SIGN_HEIGHT, SIGN_WIDTH, US_SIGN_ASPECT, US_VISION_LABEL_FRACTION)
from openpilot.starpilot.ui.onroad_customization import placement
from openpilot.starpilot.ui.onroad_state import (SIGN_PADDING, OnroadState, large_set_speed_shown, manual_slc_confirmation,
                                                 speed_limit_bounds, slc_controls, slc_accept_available)
from openpilot.starpilot.ui.presentation import BitmapFonts, FontRole, Profile
from openpilot.starpilot.ui.speed_limit_pulse import SpeedLimitPulse
from openpilot.starpilot.ui.speed_limit_shapes import SpeedLimitShapes
from openpilot.starpilot.ui.unified_speed_presentation import displayed_adjusted_limit_mps, positive, resolve_unified_speed


INK = rl.Color(241, 246, 243, 255)
MUTED = rl.Color(190, 208, 202, 255)
IN_USE = rl.Color(128, 216, 166, 255)
OVERRIDE = rl.Color(214, 188, 240, 255)
REJECT = rl.Color(242, 139, 139, 255)
SOURCE_LABELS = {'dashboard': 'DASH', 'map': 'OSM', 'vision': 'VISION', 'mapbox': 'NAV'}
NUMBER_SIZE, HEADING_SIZE = 70, 26
# Large UI labels (SET, source, offset, status) are read from further away than their numbers need.
LABEL_SCALE = {Profile.LARGE: 36 / 26, Profile.COMPACT: 1.}
# The large Vienna ring fills more of its tap area; text inside keeps its proportions to the ring.
VIENNA_SCALE = 1.15
# Ink-centered rows, shared by the portrait sign and the confirmation notice.
HEADING_ROW, NUMBER_ROW = 16.75, 61
# SET, the sign and the large new-limit notice put their number on this row below the card top,
# so the numbers line up in every state and SET never moves.
SHARED_NUMBER_ROW = 85
SET_HEADING_ROW, SET_NUMBER_ROW = SHARED_NUMBER_ROW - (NUMBER_ROW - HEADING_ROW), SHARED_NUMBER_ROW
SET_STATUS_ROW = SHARED_NUMBER_ROW + 40


# A soft shade around large text keeps it readable over bright or busy camera views.
HALO = tuple((4 * math.cos(k * math.pi / 4), 4 * math.sin(k * math.pi / 4)) for k in range(8))


def draw_text(fonts, text, role, size, x, y, color=INK):
  if isinstance(color, (tuple, list)):
    color = rl.Color(*color)
  large = fonts.profile == Profile.LARGE
  if large:
    halo = rl.Color(6, 14, 10, round(color.a * .25))
    for dx, dy in HALO:
      fonts.draw(text, role, size, x + dx, y + dy, halo)
  radius = 1.15 if large else 1.
  contour = rl.Color(6, 14, 10, round(color.a * .95))
  for dx, dy in ((-radius, 0), (radius, 0), (0, -radius), (0, radius)):
    fonts.draw(text, role, size, x + dx, y + dy, contour)
  fonts.draw(text, role, size, x, y, color)


def draw_line(profile, start, end, stroke, color):
  radius = 1.4 if profile == Profile.LARGE else 1.
  rl.draw_line_ex(start, end, stroke + 2 * radius, rl.Color(6, 14, 10, round(color.a * .87)))
  rl.draw_line_ex(start, end, stroke, color)


def draw_ink(fonts, text, role, size, x, top, color=INK):
  ink_top, ink_bottom = fonts.vertical_ink(text, role, size)
  draw_text(fonts, text, role, size, x, top - ink_top, color)
  return fonts.measure(text, role, size).width, ink_bottom - ink_top


def draw_speed_row(fonts, text, role, size, center, row, color, reference, *, snap=False, halo=True):
  # Shared glyph references keep SET and SLC on the same baseline as values change.
  left, right = fonts.horizontal_ink(text, role, size)
  top, bottom = fonts.vertical_ink(reference, role, size)
  x, y = center - (left + right) / 2, row - (top + bottom) / 2
  if snap:
    x, y = round(x), round(y)
  if halo:
    draw_text(fonts, text, role, size, x, y, color)
  else:
    fonts.draw(text, role, size, x, y, color)


def sign_text_scale(profile, scale):
  """Sign text is sized for the compact screen and grows with the sign, so it keeps the compact font scale."""
  return scale * Profile.COMPACT.font_scale / profile.font_scale


def draw_set_status(fonts, label, center, top, color, *, scale=1.0, row=None,
                    max_width=None, max_height=None, halo=True):
  text_s = sign_text_scale(Profile.LARGE, LARGE_SIGN_SCALE * scale)
  size = 22 * LABEL_SCALE[Profile.LARGE] * text_s
  left, right = fonts.horizontal_ink(label, FontRole.MEDIUM, size)
  max_w = max_width or 196 * scale
  fit = min(1, max_w / max(1, right - left))
  if max_height is not None:
    v_top, v_bot = fonts.vertical_ink(label, FontRole.MEDIUM, size)
    fit = min(fit, max_height / max(1, v_bot - v_top))
  size *= fit
  draw_speed_row(fonts, label, FontRole.MEDIUM, size, center,
                 top + SET_STATUS_ROW * LARGE_SIGN_SCALE * scale if row is None else row, color, label, halo=halo)


def limit_source_label(shown):
  return 'HELD' if shown.held_after_rejection else SOURCE_LABELS.get(shown.source, 'SPEED')


def speed_status(shown):
  """The only status SET shows: the driver's chosen speed winning over the limit."""
  if shown.override_text is None:
    return None
  # SET shows the held speed right above; only a different one, such as a pedal override's, needs repeating.
  return 'OVERRIDE' if shown.override_text == shown.max_text else f'OVERRIDE {shown.override_text}'


def slc_prompt_active(state, profile):
  return state.slc_prompt_open and speed_limit_bounds(profile, state) is not None and manual_slc_confirmation(profile, state)

def set_speed_status(state, profile, shown):
  # An open prompt shows the status as its own context line instead.
  if slc_prompt_active(state, profile):
    return None
  return speed_status(shown)


def set_speed_visible(state, profile):
  return (large_set_speed_shown(state) if profile == Profile.LARGE else
          placement(state.customization, profile, 'max_speed')['enabled'])


class SpeedLimitWidget:
  compact_shift = 0

  def __init__(self, fonts: BitmapFonts, profile: Profile):
    self.fonts = fonts
    self.profile = profile
    self.scale = LARGE_SIGN_SCALE if profile == Profile.LARGE else 1
    self.text_scale = sign_text_scale(profile, self.scale)
    self.pulse = SpeedLimitPulse()
    self.shapes = SpeedLimitShapes(self.scale, headless_context=getattr(fonts, '_headless_context', False))

  def close(self):
    self.shapes.close()

  def render(self, state: OnroadState, *, defer_confirmation=False, paint=True) -> None:
    from openpilot.starpilot.ui.stop_sign_widget import render_stop_sign

    if paint:
      render_stop_sign(self.fonts, state)
    bounds = speed_limit_bounds(self.profile, state)
    now = state.observed_ns / 1e9 if state.observed_ns else time.monotonic()
    self.pulse.update(state, now, visible=bounds is not None)
    if not paint or bounds is None:
      return
    if manual_slc_confirmation(self.profile, state):
      if not defer_confirmation:
        self.render_confirmation(state)
      return
    if self.profile == Profile.LARGE:
      self._render_horizon_sign(state, bounds, now)
    else:
      self._sign(state, bounds, now)

  def render_confirmation(self, state: OnroadState, pressed=None):
    bounds = speed_limit_bounds(self.profile, state)
    if bounds is None or not manual_slc_confirmation(self.profile, state):
      return
    now = state.observed_ns / 1e9 if state.observed_ns else time.monotonic()
    self.pulse.update(state, now)
    if self.profile == Profile.LARGE:
      self._render_horizon_confirmation(state, bounds, now, pressed)
      return
    scale = (PROMPT_SCALE if state.slc_prompt_open else CONFIRMATION_SCALE)[self.profile]
    x, y, right, _ = bounds
    width = (right - x) / scale
    shown = resolve_unified_speed(state, confirmation=True)
    source = limit_source_label(shown)
    current_status = (speed_status(resolve_unified_speed(state))
                      if state.slc_prompt_open or not set_speed_visible(state, self.profile) else None)
    white = rl.Color(242, 246, 244, 255)
    secondary = rl.Color(209, 222, 218, 255)

    def text_size(size):
      return size * sign_text_scale(self.profile, scale)

    def ink_width(text, size, role=FontRole.MEDIUM):
      left, right = self.fonts.horizontal_ink(text, role, text_size(size))
      return (right - left) / scale

    def ink_height(label, size, role=FontRole.MEDIUM):
      top, bottom = self.fonts.vertical_ink(label, role, text_size(size))
      return (bottom - top) / scale

    def text(label, size, cx, cy, color=white, role=FontRole.MEDIUM):
      size = text_size(size)
      left, right = self.fonts.horizontal_ink(label, role, size)
      top, bottom = self.fonts.vertical_ink(label, role, size)
      draw_text(self.fonts, label, role, size, x + cx * scale - (left + right) / 2,
                y + cy * scale - (top + bottom) / 2, color)

    if state.slc_prompt_open:
      context = f'Now: {current_status}' if current_status else 'NEW LIMIT'
      context_size = 26 if self.profile == Profile.LARGE else 24
      context_size *= min(1, (width - 24) / max(1, ink_width(context, context_size)))
      text(context, context_size, width / 2, 24, secondary)
      label_size, number_size, detail_size, gap = (30, 58, 26, 8) if self.profile == Profile.LARGE else (26, 50, 24, 6)
      # Reserve the full label height so capitalization does not shift either row.
      heading_height = max(ink_height(label, label_size, FontRole.SEMI_BOLD) for label in ('Accept', 'Reject'))
      number_height = ink_height(shown.proposal_text, number_size, FontRole.SET_SPEED)
      for control in slc_controls(self.profile, state):
        accent = (IN_USE if control.label == 'Accept' else REJECT) if control.enabled else MUTED
        selected = control.enabled and pressed == control.request
        ink = accent if selected or not control.enabled else white
        left = (control.bounds[0] - x) / scale
        top = (control.bounds[1] - y) / scale
        w, h = (control.bounds[2] - control.bounds[0]) / scale, (control.bounds[3] - control.bounds[1]) / scale
        self.shapes.button(x + (left + w / 2) * scale, y + (top + h / 2) * scale, accent,
                           profile=self.profile, scale=scale, pressed=selected)
        start = top + (h - heading_height - gap - number_height) / 2
        text(control.label.upper(), label_size, left + w / 2, start + heading_height / 2, ink, FontRole.SEMI_BOLD)
        detail_y = start + heading_height + gap + number_height / 2
        if control.label == 'Accept':
          # Bind the adjusted proposal to its action, not to the current override or source reading.
          text(shown.proposal_text, number_size, left + w / 2, detail_y, ink, FontRole.SET_SPEED)
        else:
          text('NEW LIMIT', detail_size, left + w / 2, detail_y, ink)
      return

    content_top = y + (12 if self.profile == Profile.LARGE else 8)
    row_origin = (content_top - y) / scale
    large = self.profile == Profile.LARGE
    heading_row, number_row = (SET_HEADING_ROW, SHARED_NUMBER_ROW) if large else (HEADING_ROW, NUMBER_ROW)
    caption_row, hint_row = (131, 161) if large else (110, 136.75)
    source_color = rl.Color(197, 212, 208, 255)
    if current_status:
      source += f' / {current_status}'
    heading = HEADING_SIZE * LABEL_SCALE[self.profile]
    label_size = heading * min(1, (width - 40) / max(1, ink_width(source, heading, FontRole.SEMI_BOLD)))
    label_width = ink_width(source, label_size, FontRole.SEMI_BOLD)
    target = state.speed_limit.pending_adjusted_limit_mps
    if not positive(target):
      target = displayed_adjusted_limit_mps(state.speed_limit)
    direction = (-1 if target > state.speed_mps else 1) if target is not None and state.speed_mps is not None and target != state.speed_mps else 0
    start = (width - label_width - (19.2 if direction else 0)) / 2
    draw_speed_row(self.fonts, source, FontRole.SEMI_BOLD, text_size(label_size),
                   x + (start + label_width / 2) * scale, content_top + heading_row * scale, source_color, source)
    if direction:
      self.shapes.arrow('compact', x + (start + label_width + 12.6) * scale, content_top + (heading_row + .5) * scale,
                        direction, source_color, scale=1.1 * scale)
    nw = ink_width(shown.posted_text, NUMBER_SIZE, FontRole.SET_SPEED)
    offset_size = 32 * LABEL_SCALE[self.profile]
    ow = ink_width(shown.offset_text, offset_size) if shown.offset_text else 0
    start = (width - nw - (10 + ow if ow else 0)) / 2
    draw_speed_row(self.fonts, shown.posted_text, FontRole.SET_SPEED, text_size(NUMBER_SIZE),
                   x + (start + nw / 2) * scale, content_top + number_row * scale, white, '0123456789')
    if ow:
      offset_text = cast(str, shown.offset_text)
      ref_top, ref_bottom = self.fonts.vertical_ink('0123456789', FontRole.SET_SPEED, text_size(NUMBER_SIZE))
      _, ink_bottom = self.fonts.vertical_ink(shown.posted_text, FontRole.SET_SPEED, text_size(NUMBER_SIZE))
      number_bottom = row_origin + number_row + (ink_bottom - (ref_top + ref_bottom) / 2) / scale
      top, bottom = self.fonts.vertical_ink(offset_text, FontRole.MEDIUM, text_size(offset_size))
      text(offset_text, offset_size, start + nw + 10 + ow / 2, number_bottom - (bottom - top) / scale / 2, secondary)
    label = 'NEW LIMIT' if slc_accept_available(state) else 'Unavailable'
    caption = ink_width(label, 30, FontRole.SEMI_BOLD)
    cx = (width - caption - 10) / 2
    strength = self.pulse.confirmation_strength(now)
    accent = rl.Color(214, round(188 + 35 * strength), 240, 255)
    text(label, 30, cx + caption / 2, row_origin + caption_row, accent, FontRole.SEMI_BOLD)
    ax, ay = x + (cx + caption + 8) * scale, content_top + caption_row * scale
    draw_line(self.profile, rl.Vector2(ax - 2 * scale, ay - 4 * scale), rl.Vector2(ax + 2 * scale, ay), 1.5 * scale, accent)
    draw_line(self.profile, rl.Vector2(ax + 2 * scale, ay), rl.Vector2(ax - 2 * scale, ay + 4 * scale), 1.5 * scale, accent)
    if state.slc_wheel_confirmation_available:
      hint_size = 23
      accept, reject = ink_width('ACCEPT', hint_size), ink_width('REJECT', hint_size)
      start = (width - 18 - 4 - accept - 10 - 18 - 4 - reject) / 2
      for left, plus in ((start, True), (start + 18 + 4 + accept + 10, False)):
        self.shapes.wheel_key(plus, x + (left + 9) * scale, content_top + hint_row * scale, scale=scale)
      hint_ink = rl.Color(210, 216, 216, 255)
      text('ACCEPT', hint_size, start + 22 + accept / 2, row_origin + hint_row, hint_ink if slc_accept_available(state) else MUTED)
      text('REJECT', hint_size, start + 18 + 4 + accept + 10 + 22 + reject / 2, row_origin + hint_row, hint_ink)
    else:
      text('Tap to review', 22, width / 2, row_origin + hint_row, secondary)

  def _ink_box(self, label, role, size):
    l, r = self.fonts.horizontal_ink(label, role, size)
    t, b = self.fonts.vertical_ink(label, role, size)
    return l, r, t, b

  def _draw_glyphs(self, label, role, size, x, y, color, *, halo=True, shadow=False):
    if halo:
      draw_text(self.fonts, label, role, size, x, y, color)
      return
    if shadow:
      self.fonts.draw(label, role, size, x + 1, y + 2, rl.Color(0, 0, 0, min(95, color.a)))
    self.fonts.draw(label, role, size, x, y, color)

  def _center_text(self, label, role, size, tx, ty, color, *, halo=True, shadow=False):
    l, r, t, b = self._ink_box(label, role, size)
    self._draw_glyphs(label, role, size, tx - (l + r) / 2, ty - (t + b) / 2, color, halo=halo, shadow=shadow)

  def _draw_heading_arrow(self, heading, role, h_size, cx, y_head, arrow_scale, arrow_direction, max_head_w, color,
                          arrow_y, *, snap=False, center_heading=False, halo=True, shadow=False):
    hl, hr, _, _ = self._ink_box(heading, role, h_size)
    arrow_gap, arrow_w = ((4 if center_heading else 6) * arrow_scale, 12 * arrow_scale) if arrow_direction else (0., 0.)
    if hr - hl + arrow_gap + arrow_w > max_head_w:
      fit = max_head_w / max(1e-3, hr - hl + arrow_gap + arrow_w)
      h_size *= fit
      arrow_scale *= fit
      arrow_gap *= fit
      arrow_w *= fit
      hl, hr, _, _ = self._ink_box(heading, role, h_size)
    head_w = hr - hl
    if center_heading and arrow_direction:
      head_start = cx - head_w / 2
      if (overflow := head_start + head_w + arrow_gap + arrow_w - (cx + max_head_w / 2)) > 0:
        head_start = max(cx - max_head_w / 2, head_start - overflow)
    else:
      head_start = cx - (head_w + arrow_gap + arrow_w) / 2
    ref_t, ref_b = self.fonts.vertical_ink(heading, role, h_size)
    hx, hy = head_start - hl, y_head - (ref_t + ref_b) / 2
    if snap:
      hx, hy = round(hx), round(hy)
    self._draw_glyphs(heading, role, h_size, hx, hy, color, halo=halo, shadow=shadow)
    if arrow_direction:
      ax, ay = head_start + head_w + arrow_gap + arrow_w / 2, arrow_y
      if snap:
        ax, ay = round(ax), round(ay)
      self.shapes.arrow('compact', ax, ay, arrow_direction, color, scale=arrow_scale)

  def _draw_closed_notice_rows(self, state, bx, by, br, rows, s, text_s, now, *, heading_role=FontRole.SEMI_BOLD,
                               head_margin=28., hint_margin=24., hint_base=21., key_d_base=18 * 1.05,
                               key_gap_base=6., pair_gap_base=14., head_scale=1.0, num_scale=1.0,
                               cap_scale=1.0, arrow_scale_factor=1.0, center_heading=False,
                               halo=True, shadow=False):
    bw, cx = br - bx, (bx + br) / 2
    shown = resolve_unified_speed(state, confirmation=True)
    source = limit_source_label(shown)
    show_max = set_speed_visible(state, Profile.LARGE)
    if not show_max and (current_status := speed_status(resolve_unified_speed(state))):
      source += f' / {current_status}'
    white = rl.Color(242, 246, 244, 255)
    secondary = rl.Color(209, 222, 218, 255)
    source_color = rl.Color(197, 212, 208, 255)
    y_head, y_num, y_sub, y_hint = (by + r * s for r in rows)

    target = state.speed_limit.pending_adjusted_limit_mps
    if not positive(target):
      target = displayed_adjusted_limit_mps(state.speed_limit)
    direction = (-1 if target > state.speed_mps else 1) if target is not None and state.speed_mps is not None and target != state.speed_mps else 0
    arrow_scale = LARGE_SIGN_SCALE * arrow_scale_factor * s
    h_size = HEADING_SIZE * LABEL_SCALE[Profile.LARGE] * text_s * head_scale
    self._draw_heading_arrow(source, heading_role, h_size, cx, y_head, arrow_scale, direction, bw - head_margin * s,
                             source_color, y_head + .5 * s, center_heading=center_heading, halo=halo, shadow=shadow)

    num_size = NUMBER_SIZE * text_s * num_scale
    pl, pr, _, p_bot = self._ink_box(shown.posted_text, FontRole.SET_SPEED, num_size)
    if pr - pl > bw - head_margin * s:
      num_size *= (bw - head_margin * s) / max(1e-3, pr - pl)
      pl, pr, _, p_bot = self._ink_box(shown.posted_text, FontRole.SET_SPEED, num_size)
    ref_top, ref_bot = self.fonts.vertical_ink('0123456789', FontRole.SET_SPEED, num_size)
    p_draw_x = cx - (pl + pr) / 2
    p_draw_y = y_num - (ref_top + ref_bot) / 2
    if shown.offset_text:
      offset_text = shown.offset_text
      offset_size = 22 * text_s
      gap_px = 5 * s
      max_right = br - 12 * s
      ol, or_, _, o_bot = self._ink_box(offset_text, FontRole.MEDIUM, offset_size)
      ow = or_ - ol
      avail = max_right - (p_draw_x + pr + gap_px)
      if ow > avail:
        min_scale = min(1.0, (11 * text_s) / max(1e-3, offset_size))
        if avail >= ow * min_scale and avail > 10 * s:
          offset_size *= avail / max(1e-3, ow)
        else:
          offset_size *= min_scale
        ol, or_, _, o_bot = self._ink_box(offset_text, FontRole.MEDIUM, offset_size)
        if (overflow := p_draw_x + pr + gap_px + (or_ - ol) - max_right) > 0:
          p_draw_x = max(bx + 12 * s - pl, p_draw_x - overflow)
      self._draw_glyphs(shown.posted_text, FontRole.SET_SPEED, num_size, p_draw_x, p_draw_y, white, halo=halo, shadow=shadow)
      self._draw_glyphs(offset_text, FontRole.MEDIUM, offset_size,
                        p_draw_x + pr + gap_px - ol, (p_draw_y + p_bot) - o_bot, secondary, halo=halo, shadow=shadow)
    else:
      self._draw_glyphs(shown.posted_text, FontRole.SET_SPEED, num_size, p_draw_x, p_draw_y, white, halo=halo, shadow=shadow)

    label = 'NEW LIMIT' if slc_accept_available(state) else 'Unavailable'
    cap_size = 22 * LABEL_SCALE[Profile.LARGE] * text_s * cap_scale
    cl, cr, _, _ = self._ink_box(label, FontRole.SEMI_BOLD, cap_size)
    cap_w = cr - cl
    chev_gap = (6 if cap_scale < .8 else 8) * s
    chev_w = (4.5 if cap_scale < .8 else 5) * s
    chev_h = (3.8 if cap_scale < .8 else 4.5) * s
    if cap_w + chev_gap + chev_w > bw - head_margin * s:
      cap_size *= (bw - head_margin * s - chev_gap - chev_w) / max(1e-3, cap_w)
      cl, cr, _, _ = self._ink_box(label, FontRole.SEMI_BOLD, cap_size)
      cap_w = cr - cl
    accent = rl.Color(214, round(188 + 35 * self.pulse.confirmation_strength(now)), 240, 255)
    cap_start = cx - (cap_w + chev_gap + chev_w) / 2
    self._center_text(label, FontRole.SEMI_BOLD, cap_size, cap_start + cap_w / 2, y_sub, accent, halo=halo, shadow=shadow)
    ax = cap_start + cap_w + chev_gap + 2 * s
    chev_draw = (lambda st, en: draw_line(Profile.LARGE, st, en, 1.6 * s, accent)) if halo else (
      lambda st, en: rl.draw_line_ex(st, en, 1.8 * s, accent))
    chev_draw(rl.Vector2(ax - 2 * s, y_sub - chev_h), rl.Vector2(ax + 2.5 * s, y_sub))
    chev_draw(rl.Vector2(ax + 2.5 * s, y_sub), rl.Vector2(ax - 2 * s, y_sub + chev_h))

    if state.slc_wheel_confirmation_available:
      hint_size = hint_base * text_s
      key_d = key_d_base * s
      key_scale = key_d / 18.
      key_gap, pair_gap = key_gap_base * s, pair_gap_base * s
      al, ar, _, _ = self._ink_box('ACCEPT', FontRole.MEDIUM, hint_size)
      rl_, rr, _, _ = self._ink_box('REJECT', FontRole.MEDIUM, hint_size)
      acc_w, rej_w = ar - al, rr - rl_
      total = 2 * (key_d + key_gap) + acc_w + pair_gap + rej_w
      max_hint_w = bw - hint_margin * s
      if total > max_hint_w:
        fit = max_hint_w / max(1e-3, total)
        hint_size *= fit
        key_scale *= fit
        key_d *= fit
        key_gap *= fit
        pair_gap *= fit
        al, ar, _, _ = self._ink_box('ACCEPT', FontRole.MEDIUM, hint_size)
        rl_, rr, _, _ = self._ink_box('REJECT', FontRole.MEDIUM, hint_size)
        acc_w, rej_w = ar - al, rr - rl_
        total = 2 * (key_d + key_gap) + acc_w + pair_gap + rej_w
      start = cx - total / 2
      acc_key_x = start + key_d / 2
      acc_txt_x = start + key_d + key_gap + acc_w / 2
      rej_key_x = start + key_d + key_gap + acc_w + pair_gap + key_d / 2
      rej_txt_x = rej_key_x + key_d / 2 + key_gap + rej_w / 2
      self.shapes.wheel_key(True, acc_key_x, y_hint, scale=key_scale)
      self.shapes.wheel_key(False, rej_key_x, y_hint, scale=key_scale)
      hint_ink = rl.Color(210, 216, 216, 255)
      self._center_text('ACCEPT', FontRole.MEDIUM, hint_size, acc_txt_x, y_hint,
                        hint_ink if slc_accept_available(state) else MUTED, halo=halo, shadow=shadow)
      self._center_text('REJECT', FontRole.MEDIUM, hint_size, rej_txt_x, y_hint, hint_ink, halo=halo, shadow=shadow)
    else:
      tap_size = hint_base * text_s
      tl, tr, _, _ = self._ink_box('Tap to review', FontRole.MEDIUM, tap_size)
      tap_size *= min(1, (bw - hint_margin * s) / max(1e-3, tr - tl))
      self._center_text('Tap to review', FontRole.MEDIUM, tap_size, cx, y_hint, secondary, halo=halo, shadow=shadow)

  def _render_horizon_confirmation(self, state: OnroadState, bounds, now: float, pressed=None) -> None:
    from openpilot.starpilot.ui.onroad_state import horizon_card
    card = horizon_card(state)
    s, opacity = card.scale, card.opacity
    bx, by, br, _ = bounds
    phys_ts = sign_text_scale(Profile.LARGE, PHYSICAL_SCALE * s)
    text_s = sign_text_scale(Profile.LARGE, LARGE_SIGN_SCALE * HORIZON_SIGN_SCALE * s)
    shadow = opacity == 0
    if state.slc_prompt_open:
      current_status = speed_status(resolve_unified_speed(state))
      context = f'Now: {current_status}' if current_status else 'NEW LIMIT'
      self._draw_prompt_buttons(state, bounds, context, by + 12 * s, s, phys_ts, (16.5, 20, 40, 17, 6 * s),
                                pressed=pressed, label_role=FontRole.BOLD, contour=False, opacity=opacity,
                                halo=False, shadow=shadow)
      return
    self._draw_closed_notice_rows(state, bx, by, br, (20, 88, 158, 201), s, text_s, now,
                                  heading_role=FontRole.BOLD, head_margin=24., hint_margin=28.,
                                  hint_base=16.5, key_d_base=16., key_gap_base=6., pair_gap_base=14.,
                                  head_scale=.80, num_scale=.94, cap_scale=.58,
                                  arrow_scale_factor=HORIZON_SIGN_SCALE * .82, center_heading=True,
                                  halo=False, shadow=shadow)

  def _draw_prompt_buttons(self, state, bounds, context, header_y, s, phys_ts, bases, *, pressed=None,
                           label_role=FontRole.SEMI_BOLD, contour=True, opacity=0, halo=True, shadow=False):
    bx, _, br, _ = bounds
    bw, cx = br - bx, (bx + br) / 2
    white = rl.Color(242, 246, 244, 255)
    secondary = rl.Color(209, 222, 218, 255)
    shown = resolve_unified_speed(state, confirmation=True)
    ctx_base, label_base, num_base, detail_base, gap = bases
    ctx_size = ctx_base * phys_ts
    cl, cr, _, _ = self._ink_box(context, FontRole.MEDIUM, ctx_size)
    ctx_size *= min(1, (bw - 24 * s) / max(1e-3, cr - cl))
    self._center_text(context, FontRole.MEDIUM, ctx_size, cx, header_y, secondary, halo=halo, shadow=shadow)

    label_size, num_size, detail_size = label_base * phys_ts, num_base * phys_ts, detail_base * phys_ts
    controls = slc_controls(Profile.LARGE, state)
    min_w = min(c.bounds[2] - c.bounds[0] for c in controls) - 24 * s
    min_h = min(c.bounds[3] - c.bounds[1] for c in controls) - (18 if not contour else 22) * s
    for text_candidate, role, base in (('ACCEPT', label_role, 'label'), ('REJECT', label_role, 'label'),
                                       (shown.proposal_text, FontRole.SET_SPEED, 'num'), ('NEW LIMIT', FontRole.MEDIUM, 'detail')):
      sz = label_size if base == 'label' else num_size if base == 'num' else detail_size
      l, r, _, _ = self._ink_box(text_candidate, role, sz)
      fit = min(1, min_w / max(1e-3, r - l))
      if base == 'label':
        label_size *= fit
      elif base == 'num':
        num_size *= fit
      else:
        detail_size *= fit
    h_top = max(tb[1] - tb[0] for lbl in ('ACCEPT', 'REJECT') for tb in [self._ink_box(lbl, label_role, label_size)[2:]])
    nt, nb = self._ink_box(shown.proposal_text, FontRole.SET_SPEED, num_size)[2:]
    n_h = nb - nt
    if h_top + gap + n_h > min_h:
      shrink = min_h / max(1e-3, h_top + gap + n_h)
      label_size *= shrink
      num_size *= shrink
      detail_size *= shrink
      gap *= shrink
      h_top *= shrink
      n_h *= shrink
    for control in controls:
      accent = (IN_USE if control.label == 'Accept' else REJECT) if control.enabled else MUTED
      selected = control.enabled and pressed == control.request
      ink = accent if selected or not control.enabled else white
      left, top, right, bottom = control.bounds
      w, h = right - left, bottom - top
      bcx, bcy = (left + right) / 2, (top + bottom) / 2
      self.shapes.button(bcx, bcy, accent, profile=Profile.LARGE, scale=s, pressed=selected,
                         width=w, height=h, filled=opacity > 0, contour=contour)
      start = bcy - (h_top + gap + n_h) / 2
      self._center_text(control.label.upper(), label_role, label_size, bcx, start + h_top / 2, ink, halo=halo, shadow=shadow)
      detail_y = start + h_top + gap + n_h / 2
      if control.label == 'Accept':
        self._center_text(shown.proposal_text, FontRole.SET_SPEED, num_size, bcx, detail_y, ink, halo=halo, shadow=shadow)
      else:
        self._center_text('NEW LIMIT', FontRole.MEDIUM, detail_size, bcx, detail_y, ink, halo=halo, shadow=shadow)

  def _sign(self, state: OnroadState, bounds, now: float) -> None:
    if self.profile == Profile.LARGE:
      self._render_horizon_sign(state, bounds, now)
      return
    shown, obs = resolve_unified_speed(state), state.speed_limit
    heading = limit_source_label(shown)
    x, top = bounds[0] + 12 + self.compact_shift, bounds[1] + SIGN_PADDING[self.profile][0]
    scale, text_scale = self.scale, self.text_scale
    center_x = SIGN_WIDTH / 2
    pending = shown.pending and not obs.automatic_adoption_pending
    target = displayed_adjusted_limit_mps(obs) if pending and not shown.posted_retained else None
    arrow_direction = 0
    if target is not None and state.speed_mps is not None and target != state.speed_mps:
      arrow_direction = -1 if target > state.speed_mps else 1
    white = self.pulse.color(rl.Color(244, 247, 245, 255), now)
    secondary = self.pulse.color(rl.Color(223, 232, 227, 255), now)

    def ink(text, role, size):
      return tuple(value / scale for value in (*self.fonts.horizontal_ink(text, role, size * text_scale),
                                               *self.fonts.vertical_ink(text, role, size * text_scale)))

    def centered(text, role, size, ink_top, color, cx=None):
      left, right, a, b = ink(text, role, size)
      # Snap only the final draw, after fitting the visible glyphs inside the sign.
      origin = round(x + ((center_x if cx is None else cx) - (left + right) / 2) * scale)
      y = round(top + (ink_top - a) * scale)
      draw_text(self.fonts, text, role, size * text_scale, origin, y, color)
      return origin + left * scale, y + a * scale, origin + right * scale, y + b * scale

    vienna_center_y = 67

    def circle_fits(left, right, a, b):
      return all((px - 59) ** 2 + (py - vienna_center_y) ** 2 <= 46 ** 2
                 for px in (left, right) for py in (a, b))

    vienna = state.appearance.use_vienna_sign
    color = white
    # Clamping the controller target does not configure an offset for this sign.
    offset_text = shown.offset_text if vienna or shown.offset_configured else None
    # Lift the Vienna stack to keep the offset clear of the bottom rim.
    lift = (7 if offset_text else 2) if vienna else 0
    header_y = 47 - lift if vienna else 21 if offset_text else 26
    number_center = (73 if offset_text else 80) - lift if vienna else 76 if offset_text else 90
    outline_height = 160 if offset_text else 150
    # The outline alone marks the limit being followed; it is drawn thicker so it reads at a glance.
    if vienna:
      x, top = x + 5 * scale, top + 5 * scale
      center_x = 59
      if shown.limit_in_use:
        self.shapes.in_use_ring(x + 59 * scale, top + vienna_center_y * scale, IN_USE, scale=scale)
      self.shapes.circle(x + 59 * scale, top + vienna_center_y * scale, self.pulse.color(rl.Color(201, 34, 49, 255), now), scale=scale)
    else:
      # Keep 4:5 proportions and the original text sizes inside the existing tap area.
      sign_scale = outline_height / SIGN_HEIGHT
      outline_row = SIGN_HEIGHT * sign_scale / 2 - 9
      draw = self.shapes.thick_outline if shown.limit_in_use else self.shapes.outline
      draw(x + center_x * scale, top + outline_row * scale, IN_USE if shown.limit_in_use else white,
           scale=scale * sign_scale, width_scale=SIGN_HEIGHT * US_SIGN_ASPECT / SIGN_WIDTH)

    heading_size = HEADING_SIZE * LABEL_SCALE[self.profile] if not vienna else 18.
    left, right, a, b = ink(heading, FontRole.SEMI_BOLD, heading_size)
    # Leave room for a pending limit's arrow (12 wide plus a 6 gap) beside the heading.
    fit = outline_height * US_SIGN_ASPECT * US_VISION_LABEL_FRACTION if not vienna and heading == "VISION" else 108
    fit -= 18 if arrow_direction else 0
    if not vienna and right - left > fit:
      heading_size *= fit / (right - left)
      left, right, a, b = ink(heading, FontRole.SEMI_BOLD, heading_size)
    arrow_scale = 1.
    if vienna:
      # Fit the heading and arrow inside the circle at the top of their ink.
      half_height = max((b - a) / 2, 8 if arrow_direction else 0)
      width = 2 * math.sqrt(46 ** 2 - (vienna_center_y - header_y + half_height) ** 2)
      gap = 6 if arrow_direction else 0
      row_width = right - left + (12 if arrow_direction else 0)
      if row_width + gap > width:
        arrow_scale = (width - gap) / row_width
        heading_size *= arrow_scale
        left, right, a, b = ink(heading, FontRole.SEMI_BOLD, heading_size)
    heading_width = right - left
    # The small arrow's visible ink is 12 x 16, with a six-pixel label gap.
    arrow_width = 12 * arrow_scale
    header_left = center_x - (heading_width + (6 + arrow_width if arrow_direction else 0)) / 2
    centered(heading, FontRole.SEMI_BOLD, heading_size, header_y - (b - a) / 2, color, header_left + heading_width / 2)
    if arrow_direction:
      self.shapes.arrow('compact', round(x + (header_left + heading_width + 6 + arrow_width / 2) * scale),
                        round(top + header_y * scale), arrow_direction, color, scale=scale * arrow_scale)

    role = FontRole.BOLD if vienna else FontRole.SET_SPEED
    size: float = 58 if vienna else NUMBER_SIZE
    # The Vienna ring is fixed, so larger labels there would shrink the number; only US labels grow.
    offset_size = 30 if vienna else 27 * LABEL_SCALE[self.profile]
    while True:
      left, right, a, b = ink(shown.posted_text, role, size)
      width, height = right - left, b - a
      number_top = number_center - height / 2
      if vienna:
        fits = number_top >= 57 - lift and circle_fits(59 - width / 2, 59 + width / 2, number_top, number_top + height)
        if offset_text:
          left, right, a, b = ink(offset_text, FontRole.MEDIUM, offset_size)
          offset_top = number_top + height + 4
          fits = fits and circle_fits(59 - (right - left) / 2, 59 + (right - left) / 2, offset_top, offset_top + b - a)
      else:
        fits = width <= 108 and height <= 54
      if fits:
        break
      size *= .95
      if vienna:
        offset_size *= .95
    if vienna:
      centered(shown.posted_text, role, size, number_top, color)
    else:
      draw_speed_row(self.fonts, shown.posted_text, role, size * text_scale, x + center_x * scale,
                     top + number_center * scale, color, '0123456789')
    if offset_text:
      if not vienna:
        left, right, a, b = ink(offset_text, FontRole.MEDIUM, offset_size)
        offset_size *= min(1, 108 / (right - left), 24 / (b - a))
        offset_top = 112
      centered(offset_text, FontRole.MEDIUM, offset_size, offset_top, color if vienna else secondary)

  def _draw_vienna_sign(self, shown, cx, cy, ring_scale, heading, arrow_direction, offset_text, white, now, *,
                        heading_role=FontRole.SEMI_BOLD, halo=True):
    text_s = sign_text_scale(Profile.LARGE, ring_scale)
    lift = 7 if offset_text else 2
    header_y = 47 - lift - 67
    number_center = (73 if offset_text else 80) - lift - 67

    def ink_ring(text, role, size):
      return tuple(v / ring_scale for v in (*self.fonts.horizontal_ink(text, role, size * text_s),
                                           *self.fonts.vertical_ink(text, role, size * text_s)))

    def circle_fits(left, right, top, bottom):
      return all(px * px + py * py <= 46 * 46 for px in (left, right) for py in (top, bottom))

    def draw_ring_centered(text, role, size, top_offset, text_color, center_offset=0.):
      l, r, a, _ = ink_ring(text, role, size)
      origin_x = round(cx + (center_offset - (l + r) / 2) * ring_scale)
      origin_y = round(cy + (top_offset - a) * ring_scale)
      self._draw_glyphs(text, role, size * text_s, origin_x, origin_y, text_color, halo=halo)

    if shown.limit_in_use:
      self.shapes.in_use_ring(cx, cy, IN_USE, scale=ring_scale)
    self.shapes.circle(cx, cy, self.pulse.color(rl.Color(201, 34, 49, 255), now), scale=ring_scale)

    heading_size = 18. if shown.pending else 21.
    l, r, a, b = ink_ring(heading, heading_role, heading_size)
    arrow_scale = 1.
    half_h = max((b - a) / 2, 8 if arrow_direction else 0)
    chord_w = 2 * math.sqrt(max(1., 46 ** 2 - (-header_y + half_h) ** 2))
    gap = 6 if arrow_direction else 0
    row_w = r - l + (12 if arrow_direction else 0)
    if row_w + gap > chord_w:
      arrow_scale = (chord_w - gap) / row_w
      heading_size *= arrow_scale
      l, r, a, b = ink_ring(heading, heading_role, heading_size)
    heading_w = r - l
    arrow_w = 12 * arrow_scale
    header_left = -(heading_w + (6 + arrow_w if arrow_direction else 0)) / 2
    draw_ring_centered(heading, heading_role, heading_size, header_y - (b - a) / 2, white, header_left + heading_w / 2)
    if arrow_direction:
      self.shapes.arrow('compact', round(cx + (header_left + heading_w + 6 + arrow_w / 2) * ring_scale),
                        round(cy + header_y * ring_scale), arrow_direction, white, scale=ring_scale * arrow_scale)

    size, off_size = 58., 30.
    while size > 10.:
      l, r, a, b = ink_ring(shown.posted_text, FontRole.BOLD, size)
      w, h = r - l, b - a
      number_top = number_center - h / 2
      fits = number_top >= -10 - lift and circle_fits(-w / 2, w / 2, number_top, number_top + h)
      if offset_text:
        ol, or_, oa, ob = ink_ring(offset_text, FontRole.MEDIUM, off_size)
        offset_top = number_top + h + 4
        fits = fits and circle_fits(-(or_ - ol) / 2, (or_ - ol) / 2, offset_top, offset_top + ob - oa)
      if fits:
        break
      size *= .95
      off_size *= .95
    draw_ring_centered(shown.posted_text, FontRole.BOLD, size, number_top, white)
    if offset_text:
      draw_ring_centered(offset_text, FontRole.MEDIUM, off_size, offset_top, white)

  def _render_horizon_sign(self, state: OnroadState, bounds, now: float) -> None:
    from openpilot.starpilot.ui.onroad_state import horizon_card
    s = horizon_card(state).scale
    shown, obs = resolve_unified_speed(state), state.speed_limit
    heading = limit_source_label(shown)
    bx, by, br, bb = bounds
    cx, cy = (bx + br) / 2, (by + bb) / 2
    pending = shown.pending and not obs.automatic_adoption_pending
    target = displayed_adjusted_limit_mps(obs) if pending and not shown.posted_retained else None
    arrow_direction = (-1 if target > state.speed_mps else 1) if target is not None and state.speed_mps is not None and target != state.speed_mps else 0
    white = self.pulse.color(rl.Color(244, 247, 245, 255), now)
    secondary = self.pulse.color(rl.Color(223, 232, 227, 255), now)
    vienna = state.appearance.use_vienna_sign
    offset_text = shown.offset_text if vienna or shown.offset_configured else None
    if vienna:
      self._draw_vienna_sign(shown, cx, cy, HORIZON_VIENNA_RING_SCALE * s, heading, arrow_direction,
                             offset_text, white, now, heading_role=FontRole.BOLD, halo=False)
      return

    out_h = (HORIZON_US_OUTLINE[1] if offset_text else 176) * s
    out_w = out_h * US_SIGN_ASPECT
    rect = rl.Rectangle(cx - out_w / 2, by, out_w, out_h)
    rl.draw_rectangle_rounded_lines_ex(rect, .17, 16, (4.8 if shown.limit_in_use else 3.0) * s,
                                       IN_USE if shown.limit_in_use else white)
    sign_s = HORIZON_SIGN_SCALE * s
    text_s = sign_text_scale(Profile.LARGE, LARGE_SIGN_SCALE * sign_s)
    y_head, y_num, y_sub = by + 33 * s, by + 106 * s, by + 178 * s
    max_head_w = out_w * US_VISION_LABEL_FRACTION if heading == 'VISION' else out_w - 26 * s
    h_size = HEADING_SIZE * LABEL_SCALE[Profile.LARGE] * text_s
    self._draw_heading_arrow(heading, FontRole.BOLD, h_size, cx, y_head, LARGE_SIGN_SCALE * sign_s,
                             arrow_direction, max_head_w, white, y_head, snap=True, halo=False)
    n_size = NUMBER_SIZE * text_s
    nl, nr = self.fonts.horizontal_ink(shown.posted_text, FontRole.SET_SPEED, n_size)
    if nr - nl > out_w - 22 * s:
      n_size *= (out_w - 22 * s) / max(1e-3, nr - nl)
    draw_speed_row(self.fonts, shown.posted_text, FontRole.SET_SPEED, n_size, cx, y_num, white, '0123456789', halo=False)
    if offset_text:
      o_size = 26 * LABEL_SCALE[Profile.LARGE] * text_s
      ol, or_ = self.fonts.horizontal_ink(offset_text, FontRole.MEDIUM, o_size)
      oa, ob = self.fonts.vertical_ink(offset_text, FontRole.MEDIUM, o_size)
      o_size *= min(1, (out_w - 24 * s) / max(1e-3, or_ - ol), (28 * s) / max(1e-3, ob - oa))
      draw_speed_row(self.fonts, offset_text, FontRole.MEDIUM, o_size, cx, y_sub, secondary, offset_text, snap=True, halo=False)
