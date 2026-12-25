"""KiaPilot 8:3 EV6 StarPort HUD, Parked Trip Recap (Weekly Summary + 10s Timer), and EV6 Yacht Blue Home."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
from pathlib import Path
from typing import Any

from openpilot.starpilot.system.starport.kiapilot import EV6_REAR_ASSET
from openpilot.starpilot.system.starport.kiapilot.destination_search import DestinationSearchOverlay, TouchRect
from openpilot.starpilot.system.starport.kiapilot.drive_tracker import KiaPilotDriveTracker, PARKED_RECAP_SECONDS, PARKED_SPEED_MPS
from openpilot.starpilot.system.starport.kiapilot.scenes import current_scene

MPS_TO_MPH = 2.23693629
CLOSE_GAP_SECONDS = 2.0


@dataclass(frozen=True)
class BottomPillData:
  speed_mph: int
  limit_mph: int | None
  limit_offset_mph: int
  max_mph: int | None
  center_text: str
  center_kind: str  # "road", "curve", "traffic"
  lateral_engaged: bool
  longitudinal_engaged: bool
  lead_gap_s: float | None  # None when not close (>= CLOSE_GAP_SECONDS)


def build_bottom_pill_data(*, speed_mps: float, set_speed_mps: float | None,
                           speed_limit_mps: float | None, speed_limit_offset_mps: float = 0.0,
                           road_name: str = "", slowdown_reason: str = "",
                           traffic_minutes: int = 0,
                           lateral_engaged: bool = False, longitudinal_engaged: bool = False,
                           lead_distance_m: float | None = None,
                           is_metric: bool = False) -> BottomPillData:
  """Pure presentation projection for the top-center speed pill, slim bottom pill, and close-only lead gap."""
  conv = 3.6 if is_metric else MPS_TO_MPH
  speed_val = max(0, round(max(0.0, float(speed_mps)) * conv))
  limit_val = round(speed_limit_mps * conv) if speed_limit_mps is not None and speed_limit_mps > 0 else None
  offset_val = round(speed_limit_offset_mps * conv) if limit_val is not None else 0
  max_val = round(set_speed_mps * conv) if set_speed_mps is not None and set_speed_mps > 0 else None

  # Priority for dynamic center slot: slowdown reason > traffic jam timer > road name
  if slowdown_reason:
    center_text, center_kind = slowdown_reason, "curve"
  elif traffic_minutes >= 2:
    center_text, center_kind = f"Traffic {traffic_minutes} min", "traffic"
  else:
    center_text, center_kind = (road_name.strip() or ""), "road"

  # Close-only lead gap in seconds (shown only when moving and gap < 2.0s)
  gap_s: float | None = None
  if lead_distance_m is not None and lead_distance_m > 0 and speed_mps > 2.5:
    candidate = lead_distance_m / speed_mps
    if 0.2 <= candidate < CLOSE_GAP_SECONDS:
      gap_s = round(candidate, 1)

  return BottomPillData(
    speed_mph=speed_val,
    limit_mph=limit_val,
    limit_offset_mph=offset_val,
    max_mph=max_val,
    center_text=center_text,
    center_kind=center_kind,
    lateral_engaged=lateral_engaged,
    longitudinal_engaged=longitudinal_engaged,
    lead_gap_s=gap_s,
  )


def compute_left_quarter_rects(width: float, height: float, *, nav_active: bool) -> dict[str, tuple[float, float, float, float]]:
  """Exact 8:3 proportions for the left-quarter map zone (matching approved v4 spec)."""
  lx = width * 0.012
  lw = width * 0.245
  top = height * 0.020
  bottom_limit = height * (1.0 - 0.126)  # clears slim 8.6% bottom pill + margin
  gap = height * 0.014
  btn_h = height * 0.072
  btn_y = bottom_limit - btn_h

  turn_h = height * 0.145 if nav_active else 0.0
  map_y = top + (turn_h + gap if nav_active else 0.0)
  map_h = max(height * 0.25, (btn_y - gap) - map_y)

  btn_gap = height * 0.011
  # 3 single-row buttons: Home, Work, Search
  bw_small = (lw - 2 * btn_gap) / 3.15
  bw_search = lw - 2 * btn_gap - 2 * bw_small

  return {
    "turn_card": (lx, top, lw, turn_h),
    "map": (lx, map_y, lw, map_h),
    "nav_home": (lx, btn_y, bw_small, btn_h),
    "nav_work": (lx + bw_small + btn_gap, btn_y, bw_small, btn_h),
    "nav_search": (lx + 2 * (bw_small + btn_gap), btn_y, bw_search, btn_h),
  }


def is_vehicle_parked(*, ui_started: bool, car_state: Any, park_gear_value: Any) -> bool:
  """True when vehicle is offroad OR in Park gear at standstill."""
  if not ui_started:
    return True
  if car_state is None:
    return False
  gear = getattr(car_state, "gearShifter", None)
  v_ego = float(getattr(car_state, "vEgo", 0.0) or 0.0)
  return gear == park_gear_value and abs(v_ego) < PARKED_SPEED_MPS


class KiaPilotStarPortUI:
  """Modular KiaPilot StarPort overlay & parked/home renderer wired into ProjectionOnroad."""

  def __init__(self, width: float, height: float, *,
               favorites_owner_getter=None,
               proximity_getter=None,
               on_exit_car=None,
               on_favorite_tap=None,
               tracker: KiaPilotDriveTracker | None = None,
               ev6_asset_path: Path | None = None):
    self.width = float(width)
    self.height = float(height)
    self._on_exit_car = on_exit_car
    self._on_favorite_tap = on_favorite_tap
    self.tracker = tracker or KiaPilotDriveTracker()
    self.ev6_asset_path = Path(ev6_asset_path or EV6_REAR_ASSET)
    self._ev6_texture = None
    self._ev6_texture_tried = False
    self.search = DestinationSearchOverlay(
      owner_getter=favorites_owner_getter,
      proximity_getter=proximity_getter,
    )
    self._active_mode = "home"  # "onroad", "recap", "home"
    self._touch_targets: list[TouchRect] = []

  def _load_ev6_texture(self, rl):
    if not self._ev6_texture_tried:
      self._ev6_texture_tried = True
      if self.ev6_asset_path.exists():
        try:
          tex = rl.load_texture(str(self.ev6_asset_path))
          if getattr(tex, "id", 0):
            rl.set_texture_filter(tex, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
            self._ev6_texture = tex
        except Exception:
          self._ev6_texture = None
    return self._ev6_texture

  def update_mode(self, *, ui_started: bool, car_state: Any, park_gear_value: Any, engaged: bool) -> str:
    parked = is_vehicle_parked(ui_started=ui_started, car_state=car_state, park_gear_value=park_gear_value)
    v_ego = float(getattr(car_state, "vEgo", 0.0) or 0.0) if car_state is not None else 0.0
    a_ego = float(getattr(car_state, "aEgo", 0.0) or 0.0) if car_state is not None else 0.0
    self._active_mode = self.tracker.update(is_parked=parked, v_ego=v_ego, a_ego=a_ego, engaged=engaged)
    return self._active_mode

  def render_onroad_chrome(self, rl, fonts, font_role, data: BottomPillData, *,
                           nav_active: bool, active_favorite: str = "",
                           clock_text: str = "", alert_active: bool = False) -> None:
    """Draw the KiaPilot top-center speed pill, close-only lead gap, slim bottom pill, and Home/Work/Search row."""
    w, h = self.width, self.height
    self._touch_targets = []

    # 1. Top-center compact current speed pill
    spd_text = str(data.speed_mph)
    spd_size = max(24, int(h * 0.044))
    unit_size = max(14, int(h * 0.018))
    spd_w = fonts.measure(spd_text, font_role.BOLD, spd_size).width
    unit_w = fonts.measure("MPH", font_role.BOLD, unit_size).width
    pill_w = spd_w + unit_w + h * 0.072
    pill_h = h * 0.064
    pill_x = (w - pill_w) / 2.0
    pill_y = h * 0.022
    rl.draw_rectangle_rounded(rl.Rectangle(pill_x, pill_y, pill_w, pill_h), 0.5, 16, rl.Color(10, 12, 18, 165))
    rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(pill_x, pill_y, pill_w, pill_h), 0.5, 16, 1.5, rl.Color(255, 255, 255, 34))
    fonts.draw(spd_text, font_role.BOLD, spd_size, pill_x + h * 0.026, pill_y + (pill_h - spd_size) / 2.0, rl.WHITE)
    fonts.draw("MPH", font_role.BOLD, unit_size, pill_x + h * 0.036 + spd_w, pill_y + pill_h * 0.44, rl.Color(147, 160, 180, 220))

    # 2. Close-only lead gap callout (1.4 s)
    if data.lead_gap_s is not None:
      gx, gy = w * 0.59, h * 0.43
      amber = rl.Color(255, 159, 46, 255)
      rl.draw_rectangle_rounded(rl.Rectangle(gx, gy, h * 0.11, max(4.0, h * 0.0075)), 0.5, 6, amber)
      fonts.draw(f"{data.lead_gap_s:.1f} s", font_role.BOLD, max(24, int(h * 0.040)), gx + h * 0.125, gy - h * 0.018, amber)

    # 3. Left-quarter Home / Work / Search slim row (below map)
    rects = compute_left_quarter_rects(w, h, nav_active=nav_active)
    self._draw_nav_buttons(rl, fonts, font_role, rects, active_favorite=active_favorite)

    # 4. Half-height slim floating bottom HUD pill (~8.6% height)
    bar_x = w * 0.012
    bar_w = w - 2 * bar_x
    bar_h = h * 0.086
    bar_y = h - h * 0.018 - bar_h
    bar_rect = rl.Rectangle(bar_x, bar_y, bar_w, bar_h)
    rl.draw_rectangle_rounded(bar_rect, 0.5, 20, rl.Color(9, 12, 18, 218))
    rl.draw_rectangle_rounded_lines_ex(bar_rect, 0.5, 20, 2.0, rl.Color(88, 196, 255, 118))

    # Exit-to-car circle button
    ex_d = h * 0.056
    ex_x = bar_x + h * 0.018
    ex_y = bar_y + (bar_h - ex_d) / 2.0
    rl.draw_circle(int(ex_x + ex_d / 2), int(ex_y + ex_d / 2), ex_d / 2, rl.Color(255, 255, 255, 22))
    fonts.draw("<", font_role.BOLD, max(18, int(h * 0.028)), ex_x + ex_d * 0.34, ex_y + ex_d * 0.24, rl.Color(180, 195, 215, 230))
    self._touch_targets.append(TouchRect(ex_x, ex_y, ex_d, ex_d, "exit_car"))

    # MUTCD Speed Limit sign + superscript offset attached DIRECTLY to Speed Limit
    cur_x = ex_x + ex_d + h * 0.024
    if data.limit_mph is not None:
      sign_w, sign_h = h * 0.058, h * 0.064
      sign_y = bar_y + (bar_h - sign_h) / 2.0
      sr = rl.Rectangle(cur_x, sign_y, sign_w, sign_h)
      rl.draw_rectangle_rounded(sr, 0.16, 8, rl.Color(248, 250, 252, 255))
      rl.draw_rectangle_rounded_lines_ex(sr, 0.16, 8, 2.0, rl.Color(11, 14, 20, 255))
      lbl_sz = max(10, int(h * 0.0115))
      val_sz = max(18, int(h * 0.031))
      fonts.draw("LIMIT", font_role.BOLD, lbl_sz, cur_x + sign_w * 0.14, sign_y + sign_h * 0.08, rl.Color(11, 14, 20, 255))
      lim_txt = str(data.limit_mph)
      lw = fonts.measure(lim_txt, font_role.BOLD, val_sz).width
      fonts.draw(lim_txt, font_role.BOLD, val_sz, cur_x + (sign_w - lw) / 2.0, sign_y + sign_h * 0.34, rl.Color(11, 14, 20, 255))
      cur_x += sign_w + h * 0.008
      if data.limit_offset_mph != 0:
        off_txt = f"{data.limit_offset_mph:+d}"
        off_sz = max(14, int(h * 0.020))
        ow = fonts.measure(off_txt, font_role.BOLD, off_sz).width + h * 0.018
        oh = h * 0.029
        or_rect = rl.Rectangle(cur_x, sign_y - h * 0.003, ow, oh)
        rl.draw_rectangle_rounded(or_rect, 0.30, 8, rl.Color(88, 196, 255, 45))
        rl.draw_rectangle_rounded_lines_ex(or_rect, 0.30, 8, 1.2, rl.Color(88, 196, 255, 130))
        fonts.draw(off_txt, font_role.BOLD, off_sz, cur_x + h * 0.008, or_rect.y + (oh - off_sz) / 2.0, rl.Color(88, 196, 255, 255))
        cur_x += ow + h * 0.018
      else:
        cur_x += h * 0.016

    # Clean MAX set speed (no offset badge here)
    if data.max_mph is not None:
      max_lbl_sz = max(14, int(h * 0.018))
      max_val_sz = max(22, int(h * 0.041))
      fonts.draw("MAX", font_role.BOLD, max_lbl_sz, cur_x, bar_y + bar_h * 0.42, rl.Color(147, 160, 180, 230))
      cur_x += fonts.measure("MAX", font_role.BOLD, max_lbl_sz).width + h * 0.010
      fonts.draw(str(data.max_mph), font_role.BOLD, max_val_sz, cur_x, bar_y + (bar_h - max_val_sz) / 2.0, rl.Color(238, 243, 250, 255))

    # Dynamic contextual center slot
    if data.center_text:
      c_sz = max(18, int(h * 0.031))
      c_col = (rl.Color(255, 212, 158, 255) if data.center_kind == "curve"
               else rl.Color(255, 179, 186, 255) if data.center_kind == "traffic"
               else rl.WHITE)
      cw = fonts.measure(data.center_text, font_role.BOLD, c_sz).width
      fonts.draw(data.center_text, font_role.BOLD, c_sz, bar_x + (bar_w - cw) / 2.0, bar_y + (bar_h - c_sz) / 2.0, c_col)

    # Right cluster: Lateral dot/ring, Longitudinal icon, KIAPILOT brand
    brand_sz = max(14, int(h * 0.018))
    brand_w = fonts.measure("KIAPILOT", font_role.BOLD, brand_sz).width
    brand_x = bar_x + bar_w - h * 0.026 - brand_w
    fonts.draw("KIAPILOT", font_role.BOLD, brand_sz, brand_x, bar_y + (bar_h - brand_sz) / 2.0, rl.Color(147, 160, 180, 170))
    steer_col = rl.Color(46, 232, 108, 255) if data.lateral_engaged else rl.Color(147, 160, 180, 180)
    long_col = rl.Color(238, 243, 250, 255) if data.longitudinal_engaged else rl.Color(147, 160, 180, 140)
    rl.draw_circle_lines(int(brand_x - h * 0.082), int(bar_y + bar_h / 2), h * 0.019, steer_col)
    rl.draw_circle(int(brand_x - h * 0.082), int(bar_y + bar_h / 2), h * 0.006, steer_col)
    rl.draw_circle_lines(int(brand_x - h * 0.036), int(bar_y + bar_h / 2), h * 0.018, long_col)

    # 5. Destination search overlay (never blocks a real safety alert)
    if not alert_active:
      self.search.render(rl, fonts, font_role, w, h)

  def _draw_nav_buttons(self, rl, fonts, font_role, rects: dict[str, tuple[float, float, float, float]], *, active_favorite: str = "") -> None:
    h = self.height
    fsize = max(16, int(h * 0.021))
    specs = (("nav_home", "Home"), ("nav_work", "Work"), ("nav_search", "Search"))
    for key, label in specs:
      x, y, bw, bh = rects[key]
      r = rl.Rectangle(x, y, bw, bh)
      is_active = (key == "nav_home" and active_favorite == "Home") or (key == "nav_work" and active_favorite == "Work")
      if key == "nav_search":
        fill, border = rl.Color(24, 54, 78, 210), rl.Color(88, 196, 255, 130)
      elif is_active:
        fill, border = rl.Color(28, 66, 98, 225), rl.Color(88, 196, 255, 195)
      else:
        fill, border = rl.Color(14, 17, 26, 200), rl.Color(255, 255, 255, 38)
      rl.draw_rectangle_rounded(r, 0.25, 10, fill)
      rl.draw_rectangle_rounded_lines_ex(r, 0.25, 10, 1.5, border)
      tw = fonts.measure(label, font_role.BOLD, fsize).width
      fonts.draw(label, font_role.BOLD, fsize, x + (bw - tw) / 2.0, y + (bh - fsize) / 2.0, rl.WHITE)
      self._touch_targets.append(TouchRect(x, y, bw, bh, key, label))

  def render_parked_recap(self, rl, fonts, font_role) -> None:
    """Draw Parked Trip Recap: smoothness gauge, drive curve, 7-day weekly bar chart, and 10s countdown."""
    w, h = self.width, self.height
    self._touch_targets = []
    recap = self.tracker.last_recap
    weekly = self.tracker.weekly_summary()
    rem = self.tracker.recap_seconds_remaining()

    rl.draw_rectangle(0, 0, int(w), int(h), rl.Color(7, 8, 17, 255))

    pad_x, pad_y = w * 0.032, h * 0.045
    fonts.draw("Smooth drive", font_role.BOLD, max(32, int(h * 0.058)), pad_x, pad_y, rl.WHITE)
    if recap is not None:
      mins = max(1, round(recap.duration_s / 60.0))
      sub = f"{recap.miles:.1f} mi · {mins} min · 2022 Kia EV6 GT-Line"
      fonts.draw(sub, font_role.REGULAR, max(20, int(h * 0.030)), pad_x + w * 0.16, pad_y + h * 0.022, rl.Color(147, 160, 180, 230))

    # 10s auto-countdown pill (tap to go to Home immediately)
    cd_w, cd_h = w * 0.16, h * 0.062
    cd_x, cd_y = w - pad_x - cd_w, pad_y
    cd_rect = rl.Rectangle(cd_x, cd_y, cd_w, cd_h)
    rl.draw_rectangle_rounded(cd_rect, 0.5, 14, rl.Color(16, 22, 34, 230))
    rl.draw_rectangle_rounded_lines_ex(cd_rect, 0.5, 14, 1.8, rl.Color(88, 196, 255, 130))
    cd_txt = f"Home in {max(1, math.ceil(rem))}s"
    fonts.draw(cd_txt, font_role.BOLD, max(18, int(h * 0.026)), cd_x + h * 0.024, cd_y + cd_h * 0.28, rl.Color(217, 242, 255, 255))
    bar_track = rl.Rectangle(cd_x + cd_w * 0.56, cd_y + cd_h * 0.44, cd_w * 0.36, h * 0.010)
    rl.draw_rectangle_rounded(bar_track, 0.5, 6, rl.Color(255, 255, 255, 36))
    frac = max(0.0, min(1.0, rem / PARKED_RECAP_SECONDS))
    rl.draw_rectangle_rounded(rl.Rectangle(bar_track.x, bar_track.y, bar_track.width * frac, bar_track.height), 0.5, 6, rl.Color(88, 196, 255, 255))
    self._touch_targets.append(TouchRect(cd_x, cd_y, cd_w, cd_h, "dismiss_recap"))

    # Left: Radial smoothness score
    score = recap.score if recap is not None else 94
    cx, cy, rad = int(pad_x + w * 0.09), int(h * 0.56), h * 0.21
    rl.draw_circle_lines(cx, cy, rad, rl.Color(46, 232, 108, 220))
    s_txt = str(score)
    s_sz = max(48, int(h * 0.12))
    sw = fonts.measure(s_txt, font_role.BOLD, s_sz).width
    fonts.draw(s_txt, font_role.BOLD, s_sz, cx - sw / 2.0, cy - s_sz * 0.62, rl.WHITE)
    of_sz = max(18, int(h * 0.027))
    ow = fonts.measure("of 100", font_role.REGULAR, of_sz).width
    fonts.draw("of 100", font_role.REGULAR, of_sz, cx - ow / 2.0, cy + s_sz * 0.36, rl.Color(147, 160, 180, 220))

    # Middle-Right: Weekly Driving Summary Bar Chart (7-day rolling)
    card_x = pad_x + w * 0.205
    card_y = h * 0.24
    card_w = w - pad_x - card_x
    card_h = h * 0.60
    rl.draw_rectangle_rounded(rl.Rectangle(card_x, card_y, card_w, card_h), 0.05, 16, rl.Color(14, 17, 26, 215))
    rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(card_x, card_y, card_w, card_h), 0.05, 16, 1.5, rl.Color(255, 255, 255, 30))

    fonts.draw("Weekly driving summary", font_role.BOLD, max(24, int(h * 0.032)), card_x + 32, card_y + 26, rl.WHITE)
    wk_sub = f"{weekly.total_miles:.1f} mi · {weekly.engaged_pct}% openpilot · Avg score {weekly.avg_score}"
    fonts.draw(wk_sub, font_role.REGULAR, max(18, int(h * 0.025)), card_x + 32, card_y + 70, rl.Color(147, 160, 180, 230))

    max_m = max([1.0, *(d.miles for d in weekly.days)])
    bars_x = card_x + 40
    bars_w = card_w - 80
    col_w = bars_w / 7.0
    bar_bottom = card_y + card_h - 70
    bar_max_h = card_h * 0.48
    for idx, day in enumerate(weekly.days):
      bx = bars_x + idx * col_w + col_w * 0.22
      bw = col_w * 0.56
      bh = max(8.0, (day.miles / max_m) * bar_max_h)
      col = rl.Color(46, 232, 108, 240) if day.is_today else rl.Color(88, 196, 255, 210)
      rl.draw_rectangle_rounded(rl.Rectangle(bx, bar_bottom - bh, bw, bh), 0.20, 8, col)
      m_txt = f"{day.miles:.0f}"
      fonts.draw(m_txt, font_role.REGULAR, max(16, int(h * 0.020)), bx + bw * 0.25, bar_bottom - bh - 28, rl.Color(190, 200, 218, 220))
      lbl_col = rl.WHITE if day.is_today else rl.Color(147, 160, 180, 220)
      fonts.draw(day.label, font_role.BOLD, max(16, int(h * 0.022)), bx + bw * 0.18, bar_bottom + 14, lbl_col)

  def render_home(self, rl, fonts, font_role, *, weather_text: str = "", now: datetime | None = None) -> None:
    """Draw Parked / Offroad EV6 Yacht Blue Home with time-of-day scene + Home/Work/Search nav buttons."""
    w, h = self.width, self.height
    self._touch_targets = []
    scene = current_scene(now)

    # Procedural sky & road
    horizon_y = int(h * 0.54)
    rl.draw_rectangle_gradient_v(0, 0, int(w), horizon_y, rl.Color(*scene.sky_top), rl.Color(*scene.sky_horizon))
    rl.draw_rectangle(0, horizon_y, int(w), int(h - horizon_y), rl.Color(*scene.ground))

    # Celestial body (sun / moon)
    cx = int(w * scene.celestial_norm_xy[0])
    cy = int(h * scene.celestial_norm_xy[1])
    rl.draw_circle(cx, cy, h * 0.13, rl.Color(*scene.celestial_glow))
    rl.draw_circle(cx, cy, h * 0.042, rl.Color(*scene.celestial_color))

    # Grounded Kia Yacht Blue EV6 Rear texture
    tex = self._load_ev6_texture(rl)
    if tex is not None:
      target_w = w * 0.28
      scale = target_w / max(1, tex.width)
      target_h = tex.height * scale
      tx = w * 0.93 - target_w
      ty = h * 0.94 - target_h
      # Soft dark shadow under tires
      rl.draw_ellipse(int(tx + target_w * 0.5), int(ty + target_h * 0.96), target_w * 0.44, h * 0.032, rl.Color(2, 4, 10, 215))
      src_r = rl.Rectangle(0, 0, float(tex.width), float(tex.height))
      dst_r = rl.Rectangle(tx, ty, target_w, target_h)
      rl.draw_texture_pro(tex, src_r, dst_r, rl.Vector2(0, 0), 0.0, rl.Color(*scene.car_tint))

    # Left typography + Ready pill
    px, py = w * 0.034, h * 0.06
    fonts.draw(scene.greeting, font_role.BOLD, max(44, int(h * 0.098)), px, py, rl.WHITE)
    fonts.draw("2022 Kia EV6 GT-Line · Parked", font_role.MEDIUM, max(24, int(h * 0.040)), px, py + h * 0.115, rl.Color(232, 238, 248, 220))

    pill_y = py + h * 0.185
    pill_w, pill_h = w * 0.24, h * 0.062
    rl.draw_rectangle_rounded(rl.Rectangle(px, pill_y, pill_w, pill_h), 0.5, 16, rl.Color(14, 18, 28, 195))
    rl.draw_circle(int(px + h * 0.030), int(pill_y + pill_h / 2), h * 0.011, rl.Color(46, 232, 108, 255))
    fonts.draw("Ready to drive · StarPort", font_role.BOLD, max(18, int(h * 0.026)), px + h * 0.054, pill_y + pill_h * 0.28, rl.WHITE)

    # Bottom-left weather + Home / Work / Search nav buttons
    if weather_text:
      fonts.draw(weather_text, font_role.MEDIUM, max(18, int(h * 0.028)), px, h - h * 0.175, rl.Color(225, 232, 245, 210))
    btn_h = h * 0.074
    btn_y = h - h * 0.045 - btn_h
    nav_w = w * 0.28
    btn_gap = h * 0.012
    bw_small = (nav_w - 2 * btn_gap) / 3.15
    bw_search = nav_w - 2 * btn_gap - 2 * bw_small
    home_rects = {
      "nav_home": (px, btn_y, bw_small, btn_h),
      "nav_work": (px + bw_small + btn_gap, btn_y, bw_small, btn_h),
      "nav_search": (px + 2 * (bw_small + btn_gap), btn_y, bw_search, btn_h),
    }
    self._draw_nav_buttons(rl, fonts, font_role, home_rects)

    # Shared Destination Search overlay if open from Home!
    self.search.render(rl, fonts, font_role, w, h)

  def handle_touch(self, kind: str, x: float, y: float) -> bool:
    """Route touch events for Search overlay, Recap countdown dismiss, Exit-to-car, and Home/Work/Search buttons."""
    if self.search.is_open:
      return self.search.handle_touch(kind, x, y, self.width, self.height)
    if kind != "up":
      return False
    for target in self._touch_targets:
      if target.contains(x, y):
        if target.action == "nav_search":
          self.search.open()
          return True
        if target.action == "dismiss_recap":
          self.tracker.dismiss_recap()
          return True
        if target.action == "exit_car" and self._on_exit_car is not None:
          self._on_exit_car()
          return True
        if target.action in ("nav_home", "nav_work") and self._on_favorite_tap is not None:
          self._on_favorite_tap(target.action)
          return True
    return False

  def close(self) -> None:
    self.search.close_resources()
