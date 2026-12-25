"""KiaPilot 8:3 EV6 StarPort HUD layout, formatting, and renderer.

Pure-Python renderer with injected raylib (`rl`) and `fonts` handles so all
tests run cleanly on Windows and Linux without native `raylib_nb` or `fcntl`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math
from typing import Any

from openpilot.starpilot.system.starport.kiapilot.traffic_route import (
  TrafficInterval,
  TrafficSegment,
  build_traffic_segments,
  should_show_offroute_traffic_layer,
)

MPS_TO_MPH = 2.23693629
CLOSE_LEAD_GAP_MAX_S = 2.0
MAX_MAP_OVERLAY_OPACITY = 0.50


@dataclass(frozen=True)
class HitRect:
  x: float
  y: float
  width: float
  height: float
  action: str
  payload: Any = None

  def contains(self, px: float, py: float) -> bool:
    return self.x <= px <= self.x + self.width and self.y <= py <= self.y + self.height


@dataclass(frozen=True)
class HudLayout:
  width: float
  height: float
  top_speed_rect: tuple[float, float, float, float]
  bottom_pill_rect: tuple[float, float, float, float]
  exit_button_rect: tuple[float, float, float, float]
  limit_sign_rect: tuple[float, float, float, float]
  max_speed_rect: tuple[float, float, float, float]
  center_slot_rect: tuple[float, float, float, float]
  status_cluster_rect: tuple[float, float, float, float]
  turn_card_rect: tuple[float, float, float, float]
  end_nav_rect: tuple[float, float, float, float] | None
  map_rect: tuple[float, float, float, float]
  nav_home_rect: tuple[float, float, float, float]
  nav_work_rect: tuple[float, float, float, float]
  nav_search_rect: tuple[float, float, float, float]
  map_opacity: float


@dataclass(frozen=True)
class HudData:
  speed_mph: int = 0
  speed_unit: str = "MPH"
  speed_limit_mph: int | None = None
  speed_limit_override_mph: int | None = None
  max_speed_mph: int | None = None
  road_name: str = ""
  slowdown_reason: str = ""
  traffic_delay_min: int | None = None
  lateral_engaged: bool = False
  longitudinal_engaged: bool = False
  lead_gap_s: float | None = None
  lead_anchor_xy: tuple[float, float] | None = None
  nav_active: bool = False
  turn_distance: str = ""
  turn_street: str = ""
  eta_text: str = ""
  active_favorite: str = ""
  map_opacity: float = 0.45
  route_points: tuple[tuple[float, float], ...] = ()
  traffic_intervals: tuple[TrafficInterval, ...] = ()


def clamp_map_opacity(opacity: float) -> float:
  """Clamp map overlay opacity to [0.0, 0.50] so the road remains clearly visible."""
  try:
    val = float(opacity)
  except (TypeError, ValueError):
    return MAX_MAP_OVERLAY_OPACITY
  if not math.isfinite(val):
    return MAX_MAP_OVERLAY_OPACITY
  return max(0.0, min(MAX_MAP_OVERLAY_OPACITY, val))


def format_speed_limit_override(offset_mph: int | float | None) -> str | None:
  """Format speed-limit override superscript ('+5', '-5'); None when 0 or absent."""
  if offset_mph is None or isinstance(offset_mph, bool):
    return None
  try:
    val = float(offset_mph)
  except (TypeError, ValueError):
    return None
  if not math.isfinite(val):
    return None
  rounded = int(round(val))
  if rounded == 0:
    return None
  return f"{rounded:+d}"


def format_center_slot(
  road_name: str | None,
  slowdown_reason: str | None,
  traffic_delay_min: int | float | None,
) -> tuple[str, str]:
  """Dynamic bottom-pill center slot: slowdown reason > traffic delay > road name.

  Returns `(text, tone)` where `tone` is `"amber"`, `"traffic"`, or `"normal"`.
  """
  if isinstance(slowdown_reason, str) and slowdown_reason.strip():
    return slowdown_reason.strip(), "amber"
  if (
    traffic_delay_min is not None
    and not isinstance(traffic_delay_min, bool)
    and math.isfinite(float(traffic_delay_min))
    and float(traffic_delay_min) > 0.0
  ):
    mins = max(1, int(round(float(traffic_delay_min))))
    return f"Traffic {mins} min", "traffic"
  road = road_name.strip() if isinstance(road_name, str) else ""
  return road, "normal"


def format_lead_gap(lead_gap_s: float | None) -> str | None:
  """Close-only lead gap callout: shown ONLY when 0 < lead_gap_s < 2.0 s."""
  if lead_gap_s is None or isinstance(lead_gap_s, bool):
    return None
  try:
    val = float(lead_gap_s)
  except (TypeError, ValueError):
    return None
  if not math.isfinite(val) or not (0.0 < val < CLOSE_LEAD_GAP_MAX_S):
    return None
  return f"{val:.1f} s"


def compute_hud_layout(
  width: float,
  height: float,
  *,
  nav_active: bool = False,
  map_opacity: float = 0.45,
) -> HudLayout:
  """Compute proportional 8:3 EV6 HUD geometry for any viewport size."""
  w = max(1.0, float(width))
  h = max(1.0, float(height))

  # Top-center small current speed pill (~2.2% top margin, centered)
  top_h = h * 0.064
  top_w = max(h * 0.165, w * 0.072)
  top_x = (w - top_w) / 2.0
  top_y = h * 0.022
  top_speed_rect = (top_x, top_y, top_w, top_h)

  # Slim half-height floating bottom HUD pill (~8.6% height, ~1.8% bottom margin, ~1.2% side margin)
  bar_x = w * 0.012
  bar_w = w - 2.0 * bar_x
  bar_h = h * 0.086
  bar_y = h - h * 0.018 - bar_h
  bottom_pill_rect = (bar_x, bar_y, bar_w, bar_h)

  # Bottom pill internal zones
  ex_d = h * 0.056
  ex_x = bar_x + h * 0.018
  ex_y = bar_y + (bar_h - ex_d) / 2.0
  exit_button_rect = (ex_x, ex_y, ex_d, ex_d)

  sign_w = h * 0.058
  sign_h = h * 0.064
  sign_x = ex_x + ex_d + h * 0.024
  sign_y = bar_y + (bar_h - sign_h) / 2.0
  limit_sign_rect = (sign_x, sign_y, sign_w, sign_h)

  max_x = sign_x + sign_w + h * 0.065
  max_w = h * 0.14
  max_speed_rect = (max_x, bar_y, max_w, bar_h)

  center_w = bar_w * 0.34
  center_x = bar_x + (bar_w - center_w) / 2.0
  center_slot_rect = (center_x, bar_y, center_w, bar_h)

  status_w = h * 0.28
  status_x = bar_x + bar_w - h * 0.022 - status_w
  status_cluster_rect = (status_x, bar_y, status_w, bar_h)

  # Left-quarter map overlay zone (~24.5% width, clears bottom pill)
  lx = w * 0.012
  lw = w * 0.245
  top = h * 0.020
  bottom_limit = bar_y - h * 0.018
  gap = h * 0.014
  btn_h = h * 0.068
  btn_y = bottom_limit - btn_h

  turn_h = h * 0.145 if nav_active else 0.0
  turn_card_rect = (lx, top, lw, turn_h)
  end_nav_rect: tuple[float, float, float, float] | None = None
  if nav_active:
    end_w = lw * 0.22
    end_h = turn_h * 0.36
    end_x = lx + lw - end_w - h * 0.016
    end_y = top + turn_h - end_h - h * 0.012
    end_nav_rect = (end_x, end_y, end_w, end_h)

  map_y = top + (turn_h + gap if nav_active else 0.0)
  map_h = max(h * 0.25, (btn_y - gap) - map_y)
  map_rect = (lx, map_y, lw, map_h)

  # Single-row Home / Work / Search buttons directly below map
  btn_gap = h * 0.011
  bw_small = (lw - 2.0 * btn_gap) / 3.15
  bw_search = lw - 2.0 * btn_gap - 2.0 * bw_small
  nav_home_rect = (lx, btn_y, bw_small, btn_h)
  nav_work_rect = (lx + bw_small + btn_gap, btn_y, bw_small, btn_h)
  nav_search_rect = (lx + 2.0 * (bw_small + btn_gap), btn_y, bw_search, btn_h)

  return HudLayout(
    width=w,
    height=h,
    top_speed_rect=top_speed_rect,
    bottom_pill_rect=bottom_pill_rect,
    exit_button_rect=exit_button_rect,
    limit_sign_rect=limit_sign_rect,
    max_speed_rect=max_speed_rect,
    center_slot_rect=center_slot_rect,
    status_cluster_rect=status_cluster_rect,
    turn_card_rect=turn_card_rect,
    end_nav_rect=end_nav_rect,
    map_rect=map_rect,
    nav_home_rect=nav_home_rect,
    nav_work_rect=nav_work_rect,
    nav_search_rect=nav_search_rect,
    map_opacity=clamp_map_opacity(map_opacity),
  )


def _measure_text(fonts, text: str, role, size: int) -> float:
  measure = getattr(fonts, "measure", None)
  if measure is not None:
    try:
      result = measure(text, role, size)
      w = getattr(result, "width", None)
      if w is not None:
        return float(w)
      if isinstance(result, (int, float)):
        return float(result)
    except Exception:
      pass
  return len(text) * size * 0.56


def _font_role_or(font_role, *names: str):
  for name in names:
    val = getattr(font_role, name, None)
    if val is not None:
      return val
  return names[0]


def _make_vec2(rl, x: float, y: float):
  vec2 = getattr(rl, "Vector2", None)
  return vec2(float(x), float(y)) if vec2 is not None else (float(x), float(y))


def render_traffic_route(
  rl,
  route_points: Sequence[tuple[float, float]],
  intervals: Sequence[TrafficInterval] = (),
  *,
  has_active_route: bool = True,
  line_width: float = 6.0,
) -> dict[str, Any]:
  """Render traffic-colored route segments along the active route polyline.

  Uses `build_traffic_segments` (green/amber/red + blue fallback when empty)
  and reports `show_offroute_traffic` via `should_show_offroute_traffic_layer`.
  """
  show_offroute = should_show_offroute_traffic_layer(has_active_route)
  segments: tuple[TrafficSegment, ...] = build_traffic_segments(len(route_points), intervals)
  drawn_polylines = 0
  draw_line = getattr(rl, "draw_line_ex", None)
  if draw_line is not None and len(route_points) >= 2:
    for seg in segments:
      color = rl.Color(*seg.color)
      start = max(0, seg.start_idx)
      end = min(len(route_points) - 1, seg.end_idx)
      for idx in range(start, end):
        x1, y1 = route_points[idx]
        x2, y2 = route_points[idx + 1]
        draw_line(_make_vec2(rl, x1, y1), _make_vec2(rl, x2, y2), float(line_width), color)
        drawn_polylines += 1
  return {
    "segments": segments,
    "show_offroute_traffic": show_offroute,
    "drawn_polylines": drawn_polylines,
  }


class KiaPilotHud:
  """Proportional 8:3 EV6 StarPort onroad HUD renderer."""

  def __init__(self, width: float, height: float):
    self.width = float(width)
    self.height = float(height)
    self.hit_rects: list[HitRect] = []
    self.last_layout: HudLayout | None = None
    self.last_traffic_render: dict[str, Any] | None = None

  def layout(self, *, nav_active: bool = False, map_opacity: float = 0.45) -> HudLayout:
    return compute_hud_layout(self.width, self.height, nav_active=nav_active, map_opacity=map_opacity)

  def hit_test(self, x: float, y: float) -> HitRect | None:
    for rect in self.hit_rects:
      if rect.contains(x, y):
        return rect
    return None

  def render(self, rl, fonts, font_role, data: HudData) -> HudLayout:
    layout = self.layout(nav_active=data.nav_active, map_opacity=data.map_opacity)
    self.last_layout = layout
    self.hit_rects = []
    h = layout.height
    bold = _font_role_or(font_role, "BOLD", "MEDIUM", "BRAND")
    regular = _font_role_or(font_role, "REGULAR", "MEDIUM", "BOLD")

    # 1. Top-center compact current speed pill ("XX MPH")
    tx, ty, tw, th = layout.top_speed_rect
    spd_text = str(max(0, int(data.speed_mph)))
    unit_text = data.speed_unit or "MPH"
    spd_sz = max(24, int(h * 0.044))
    unit_sz = max(14, int(h * 0.018))
    spd_w = _measure_text(fonts, spd_text, bold, spd_sz)
    unit_w = _measure_text(fonts, unit_text, bold, unit_sz)
    pill_w = max(tw, spd_w + unit_w + h * 0.072)
    pill_x = (layout.width - pill_w) / 2.0
    pill_rect = rl.Rectangle(pill_x, ty, pill_w, th)
    rl.draw_rectangle_rounded(pill_rect, 0.5, 16, rl.Color(10, 12, 18, 168))
    rl.draw_rectangle_rounded_lines_ex(pill_rect, 0.5, 16, 1.5, rl.Color(255, 255, 255, 34))
    fonts.draw(spd_text, bold, spd_sz, pill_x + h * 0.026, ty + (th - spd_sz) / 2.0, rl.WHITE)
    fonts.draw(unit_text, bold, unit_sz, pill_x + h * 0.036 + spd_w, ty + th * 0.44, rl.Color(147, 160, 180, 225))

    # 2. Close-only lead gap callout (< 2.0 s) anchored near lead vehicle
    gap_text = format_lead_gap(data.lead_gap_s)
    if gap_text is not None:
      if data.lead_anchor_xy is not None:
        gx, gy = float(data.lead_anchor_xy[0]), float(data.lead_anchor_xy[1])
      else:
        gx, gy = layout.width * 0.59, h * 0.43
      amber = rl.Color(255, 159, 46, 255)
      rl.draw_rectangle_rounded(rl.Rectangle(gx, gy, h * 0.11, max(4.0, h * 0.0075)), 0.5, 6, amber)
      fonts.draw(gap_text, bold, max(22, int(h * 0.038)), gx + h * 0.125, gy - h * 0.018, amber)

    # 3. Left-quarter map overlay zone (<= 50% opacity, NO traffic color legend)
    if data.nav_active:
      cx, cy, cw, ch = layout.turn_card_rect
      trect = rl.Rectangle(cx, cy, cw, ch)
      rl.draw_rectangle_rounded(trect, 0.16, 12, rl.Color(11, 14, 22, 214))
      rl.draw_rectangle_rounded_lines_ex(trect, 0.16, 12, 1.5, rl.Color(255, 255, 255, 32))
      dist_txt = data.turn_distance or "0.4 mi"
      street_txt = data.turn_street or "Continue on route"
      fonts.draw(dist_txt, bold, max(20, int(h * 0.031)), cx + h * 0.022, cy + h * 0.018, rl.WHITE)
      fonts.draw(street_txt, regular, max(16, int(h * 0.021)), cx + h * 0.022, cy + h * 0.056, rl.Color(147, 160, 180, 230))
      if data.eta_text:
        fonts.draw(data.eta_text, regular, max(15, int(h * 0.019)), cx + h * 0.022, cy + ch - h * 0.034, rl.Color(147, 160, 180, 220))
      if layout.end_nav_rect is not None:
        ex, ey, ew, eh = layout.end_nav_rect
        erect = rl.Rectangle(ex, ey, ew, eh)
        rl.draw_rectangle_rounded(erect, 0.25, 8, rl.Color(255, 59, 78, 46))
        rl.draw_rectangle_rounded_lines_ex(erect, 0.25, 8, 1.5, rl.Color(255, 59, 78, 130))
        end_sz = max(14, int(h * 0.019))
        end_w = _measure_text(fonts, "End", bold, end_sz)
        fonts.draw("End", bold, end_sz, ex + (ew - end_w) / 2.0, ey + (eh - end_sz) / 2.0, rl.Color(255, 140, 150, 255))
        self.hit_rects.append(HitRect(ex, ey, ew, eh, "end_nav"))

    mx, my, mw, mh = layout.map_rect
    map_alpha = int(round(layout.map_opacity * 255))
    mrect = rl.Rectangle(mx, my, mw, mh)
    rl.draw_rectangle_rounded(mrect, 0.06, 12, rl.Color(10, 14, 22, map_alpha))
    rl.draw_rectangle_rounded_lines_ex(mrect, 0.06, 12, 1.5, rl.Color(255, 255, 255, min(64, map_alpha)))
    if len(data.route_points) >= 2:
      self.last_traffic_render = render_traffic_route(
        rl,
        data.route_points,
        data.traffic_intervals,
        has_active_route=data.nav_active,
        line_width=max(4.0, h * 0.006),
      )
    else:
      self.last_traffic_render = {
        "segments": (),
        "show_offroute_traffic": should_show_offroute_traffic_layer(data.nav_active),
        "drawn_polylines": 0,
      }

    # Slim single-row Home / Work / Search buttons directly below map
    self._draw_nav_buttons(
      rl,
      fonts,
      bold,
      (
        ("nav_home", "Home", layout.nav_home_rect),
        ("nav_work", "Work", layout.nav_work_rect),
        ("nav_search", "Search", layout.nav_search_rect),
      ),
      active_favorite=data.active_favorite,
    )

    # 4. Slim half-height floating bottom HUD pill (~8.6% height)
    bx, by, bw, bh = layout.bottom_pill_rect
    bar_rect = rl.Rectangle(bx, by, bw, bh)
    rl.draw_rectangle_rounded(bar_rect, 0.5, 20, rl.Color(9, 12, 18, 220))
    rl.draw_rectangle_rounded_lines_ex(bar_rect, 0.5, 20, 2.0, rl.Color(88, 196, 255, 118))

    # Left: Exit-to-car button
    ex, ey, ew, eh = layout.exit_button_rect
    if hasattr(rl, "draw_circle"):
      rl.draw_circle(int(ex + ew / 2.0), int(ey + eh / 2.0), ew / 2.0, rl.Color(255, 255, 255, 22))
    fonts.draw("<", bold, max(18, int(h * 0.028)), ex + ew * 0.34, ey + eh * 0.24, rl.Color(180, 195, 215, 230))
    self.hit_rects.append(HitRect(ex, ey, ew, eh, "exit_car"))

    # Left: MUTCD LIMIT sign + attached superscript override
    sx, sy, sw, sh = layout.limit_sign_rect
    cur_x = sx
    if data.speed_limit_mph is not None:
      srect = rl.Rectangle(sx, sy, sw, sh)
      rl.draw_rectangle_rounded(srect, 0.16, 8, rl.Color(248, 250, 252, 255))
      rl.draw_rectangle_rounded_lines_ex(srect, 0.16, 8, 2.0, rl.Color(11, 14, 20, 255))
      lbl_sz = max(10, int(h * 0.0115))
      val_sz = max(18, int(h * 0.031))
      fonts.draw("LIMIT", bold, lbl_sz, sx + sw * 0.14, sy + sh * 0.08, rl.Color(11, 14, 20, 255))
      lim_txt = str(int(data.speed_limit_mph))
      lim_w = _measure_text(fonts, lim_txt, bold, val_sz)
      fonts.draw(lim_txt, bold, val_sz, sx + (sw - lim_w) / 2.0, sy + sh * 0.34, rl.Color(11, 14, 20, 255))
      cur_x = sx + sw + h * 0.008

      sup_txt = format_speed_limit_override(data.speed_limit_override_mph)
      if sup_txt is not None:
        sup_sz = max(14, int(h * 0.020))
        sup_w = _measure_text(fonts, sup_txt, bold, sup_sz) + h * 0.018
        sup_h = h * 0.029
        sup_rect = rl.Rectangle(cur_x, sy - h * 0.003, sup_w, sup_h)
        rl.draw_rectangle_rounded(sup_rect, 0.30, 8, rl.Color(88, 196, 255, 48))
        rl.draw_rectangle_rounded_lines_ex(sup_rect, 0.30, 8, 1.2, rl.Color(88, 196, 255, 136))
        fonts.draw(sup_txt, bold, sup_sz, cur_x + h * 0.008, sy - h * 0.003 + (sup_h - sup_sz) / 2.0, rl.Color(88, 196, 255, 255))
        cur_x += sup_w + h * 0.018
      else:
        cur_x += h * 0.016

    # Left: Clean "MAX XX" set speed
    if data.max_speed_mph is not None:
      max_x = max(cur_x, layout.max_speed_rect[0])
      max_lbl_sz = max(14, int(h * 0.018))
      max_val_sz = max(22, int(h * 0.041))
      fonts.draw("MAX", bold, max_lbl_sz, max_x, by + bh * 0.42, rl.Color(147, 160, 180, 230))
      max_lbl_w = _measure_text(fonts, "MAX", bold, max_lbl_sz)
      fonts.draw(str(int(data.max_speed_mph)), bold, max_val_sz, max_x + max_lbl_w + h * 0.010, by + (bh - max_val_sz) / 2.0, rl.Color(238, 243, 250, 255))

    # Center: Dynamic contextual slot
    center_text, center_tone = format_center_slot(data.road_name, data.slowdown_reason, data.traffic_delay_min)
    if center_text:
      c_sz = max(18, int(h * 0.031))
      if center_tone == "amber":
        c_col = rl.Color(255, 190, 92, 255)
      elif center_tone == "traffic":
        c_col = rl.Color(255, 165, 175, 255)
      else:
        c_col = rl.WHITE
      cw = _measure_text(fonts, center_text, bold, c_sz)
      fonts.draw(center_text, bold, c_sz, bx + (bw - cw) / 2.0, by + (bh - c_sz) / 2.0, c_col)

    # Right: Lateral steering wheel indicator (green when engaged), longitudinal cruise icon, KIAPILOT mark
    brand_sz = max(14, int(h * 0.018))
    brand_w = _measure_text(fonts, "KIAPILOT", bold, brand_sz)
    brand_x = bx + bw - h * 0.026 - brand_w
    fonts.draw("KIAPILOT", bold, brand_sz, brand_x, by + (bh - brand_sz) / 2.0, rl.Color(147, 160, 180, 170))
    steer_col = rl.Color(46, 232, 108, 255) if data.lateral_engaged else rl.Color(147, 160, 180, 180)
    long_col = rl.Color(238, 243, 250, 255) if data.longitudinal_engaged else rl.Color(147, 160, 180, 140)
    cy_mid = int(by + bh / 2.0)
    if hasattr(rl, "draw_circle_lines"):
      rl.draw_circle_lines(int(brand_x - h * 0.082), cy_mid, h * 0.019, steer_col)
      rl.draw_circle_lines(int(brand_x - h * 0.036), cy_mid, h * 0.018, long_col)
    if hasattr(rl, "draw_circle"):
      rl.draw_circle(int(brand_x - h * 0.082), cy_mid, h * 0.006, steer_col)

    return layout

  def _draw_nav_buttons(
    self,
    rl,
    fonts,
    role,
    specs: Sequence[tuple[str, str, tuple[float, float, float, float]]],
    *,
    active_favorite: str = "",
  ) -> None:
    fsize = max(16, int(self.height * 0.021))
    for action, label, (x, y, bw, bh) in specs:
      rect = rl.Rectangle(x, y, bw, bh)
      is_active = (action == "nav_home" and active_favorite.lower() == "home") or (
        action == "nav_work" and active_favorite.lower() == "work"
      )
      if action == "nav_search":
        fill, border = rl.Color(24, 54, 78, 210), rl.Color(88, 196, 255, 130)
      elif is_active:
        fill, border = rl.Color(28, 66, 98, 225), rl.Color(88, 196, 255, 195)
      else:
        fill, border = rl.Color(14, 17, 26, 200), rl.Color(255, 255, 255, 38)
      rl.draw_rectangle_rounded(rect, 0.25, 10, fill)
      rl.draw_rectangle_rounded_lines_ex(rect, 0.25, 10, 1.5, border)
      tw = _measure_text(fonts, label, role, fsize)
      fonts.draw(label, role, fsize, x + (bw - tw) / 2.0, y + (bh - fsize) / 2.0, rl.WHITE)
      self.hit_rects.append(HitRect(x, y, bw, bh, action, label))
