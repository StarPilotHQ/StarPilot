"""KiaPilot Parked Trip Recap (smoothness + weekly summary + 10s countdown) & EV6 Yacht Blue Home screen."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
from pathlib import Path
from typing import Literal

from openpilot.starpilot.system.starport.kiapilot import EV6_REAR_ASSET
from openpilot.starpilot.system.starport.kiapilot.hud import HitRect, _font_role_or, _make_vec2, _measure_text
from openpilot.starpilot.system.starport.kiapilot.state import KiaPilotSnapshot, RECAP_COUNTDOWN_S

TimeOfDay = Literal["sunrise", "day", "sunset", "night"]
RGBA = tuple[int, int, int, int]
_METERS_PER_MILE = 1609.344


@dataclass(frozen=True)
class ScenePalette:
  tod: TimeOfDay
  greeting: str
  sky_top: RGBA
  sky_bottom: RGBA
  horizon_glow: RGBA
  road_tint: RGBA
  ambient_light: RGBA
  celestial_color: RGBA
  celestial_norm_xy: tuple[float, float]
  car_tint: RGBA


_PALETTES: dict[TimeOfDay, ScenePalette] = {
  "sunrise": ScenePalette(
    tod="sunrise",
    greeting="Good morning",
    sky_top=(26, 40, 82, 255),
    sky_bottom=(235, 132, 92, 255),
    horizon_glow=(255, 178, 112, 110),
    road_tint=(26, 22, 34, 255),
    ambient_light=(255, 196, 150, 48),
    celestial_color=(255, 220, 158, 255),
    celestial_norm_xy=(0.74, 0.36),
    car_tint=(255, 244, 234, 255),
  ),
  "day": ScenePalette(
    tod="day",
    greeting="Good afternoon",
    sky_top=(38, 116, 206, 255),
    sky_bottom=(154, 206, 245, 255),
    horizon_glow=(212, 236, 255, 92),
    road_tint=(30, 35, 44, 255),
    ambient_light=(224, 242, 255, 42),
    celestial_color=(255, 248, 214, 255),
    celestial_norm_xy=(0.78, 0.22),
    car_tint=(255, 255, 255, 255),
  ),
  "sunset": ScenePalette(
    tod="sunset",
    greeting="Good evening",
    sky_top=(28, 24, 68, 255),
    sky_bottom=(222, 96, 78, 255),
    horizon_glow=(255, 134, 86, 120),
    road_tint=(22, 19, 30, 255),
    ambient_light=(255, 148, 112, 46),
    celestial_color=(255, 168, 102, 255),
    celestial_norm_xy=(0.72, 0.40),
    car_tint=(255, 234, 222, 255),
  ),
  "night": ScenePalette(
    tod="night",
    greeting="Good evening",
    sky_top=(6, 10, 24, 255),
    sky_bottom=(18, 28, 56, 255),
    horizon_glow=(88, 196, 255, 58),
    road_tint=(10, 13, 22, 255),
    ambient_light=(108, 162, 235, 36),
    celestial_color=(226, 236, 255, 240),
    celestial_norm_xy=(0.80, 0.20),
    car_tint=(224, 234, 252, 255),
  ),
}


def select_time_of_day(hour: int) -> TimeOfDay:
  """Select procedural scene time-of-day from local hour (wraps modulo 24)."""
  h = int(hour) % 24
  if 5 <= h <= 7:
    return "sunrise"
  if 8 <= h <= 16:
    return "day"
  if 17 <= h <= 19:
    return "sunset"
  return "night"


def scene_palette(tod: TimeOfDay) -> ScenePalette:
  """Return procedural sky, horizon, road, and ambient light palette for `tod`."""
  if tod not in _PALETTES:
    raise ValueError(f"Unsupported time of day: {tod!r}")
  return _PALETTES[tod]


def countdown_progress(recap_countdown_s: float) -> float:
  """Return normalized [0.0, 1.0] progress fill ratio for the 10s recap countdown."""
  if not math.isfinite(float(recap_countdown_s)):
    return 0.0
  return max(0.0, min(1.0, float(recap_countdown_s) / RECAP_COUNTDOWN_S))


class ParkedScreens:
  """Renderer for KiaPilot Parked Trip Recap and EV6 Yacht Blue Home screens."""

  def __init__(self, width: float, height: float, *, ev6_asset_path: Path | None = None):
    self.width = float(width)
    self.height = float(height)
    self.ev6_asset_path = Path(ev6_asset_path or EV6_REAR_ASSET)
    self._ev6_texture = None
    self._ev6_texture_tried = False
    self.hit_rects: list[HitRect] = []
    self.last_countdown_ratio: float = 0.0
    self.last_tod: TimeOfDay | None = None

  def hit_test(self, x: float, y: float) -> HitRect | None:
    for rect in self.hit_rects:
      if rect.contains(x, y):
        return rect
    return None

  def _load_ev6_texture(self, rl):
    """Lazily load the bundled EV6 Yacht Blue PNG via load_image/load_texture_from_image."""
    if self._ev6_texture_tried:
      return self._ev6_texture
    self._ev6_texture_tried = True
    if not self.ev6_asset_path.exists():
      return None
    load_image = getattr(rl, "load_image", None)
    load_tex_from_img = getattr(rl, "load_texture_from_image", None)
    unload_image = getattr(rl, "unload_image", None)
    if load_image is None or load_tex_from_img is None:
      return None
    image = None
    try:
      image = load_image(str(self.ev6_asset_path))
      if image is None or getattr(image, "data", None) is None or getattr(image, "width", 0) <= 0 or getattr(image, "height", 0) <= 0:
        return None
      tex = load_tex_from_img(image)
      if tex is not None and getattr(tex, "id", 0) != 0:
        set_filter = getattr(rl, "set_texture_filter", None)
        tex_filter = getattr(rl, "TextureFilter", None)
        if set_filter is not None and tex_filter is not None and hasattr(tex_filter, "TEXTURE_FILTER_BILINEAR"):
          set_filter(tex, tex_filter.TEXTURE_FILTER_BILINEAR)
        self._ev6_texture = tex
    except Exception:
      self._ev6_texture = None
    finally:
      if image is not None and getattr(image, "data", None) is not None and unload_image is not None:
        try:
          unload_image(image)
        except Exception:
          pass
    return self._ev6_texture

  def unload(self, rl) -> None:
    if self._ev6_texture is not None:
      unload_tex = getattr(rl, "unload_texture", None)
      if unload_tex is not None:
        try:
          unload_tex(self._ev6_texture)
        except Exception:
          pass
      self._ev6_texture = None

  def render(
    self,
    rl,
    fonts,
    font_role,
    snapshot: KiaPilotSnapshot,
    *,
    local_hour: int | None = None,
    weather_text: str = "",
  ) -> str:
    """Render the active parked screen (`recap` or `home`)."""
    if snapshot.screen == "recap":
      self.render_recap(rl, fonts, font_role, snapshot)
      return "recap"
    self.render_home(rl, fonts, font_role, snapshot, local_hour=local_hour, weather_text=weather_text)
    return "home"

  def render_recap(self, rl, fonts, font_role, snapshot: KiaPilotSnapshot) -> dict[str, HitRect]:
    """Render Parked Trip Recap: smoothness gauge, braking curve, weekly summary, 10s countdown."""
    w, h = self.width, self.height
    self.hit_rects = []
    bold = _font_role_or(font_role, "BOLD", "MEDIUM", "BRAND")
    regular = _font_role_or(font_role, "REGULAR", "MEDIUM", "BOLD")

    recap = snapshot.last_recap
    weekly = snapshot.weekly
    rem = max(0.0, float(snapshot.recap_countdown_s))
    ratio = countdown_progress(rem)
    self.last_countdown_ratio = ratio

    rl.draw_rectangle(0, 0, int(w), int(h), rl.Color(7, 8, 17, 255))

    pad_x, pad_y = w * 0.032, h * 0.045
    fonts.draw("Smooth drive", bold, max(32, int(h * 0.056)), pad_x, pad_y, rl.WHITE)
    if recap is not None:
      miles = recap.distance_m / _METERS_PER_MILE
      mins = max(1, round(recap.duration_s / 60.0))
      sub = f"{miles:.1f} mi · {mins} min · 2022 Kia EV6 GT-Line"
      fonts.draw(sub, regular, max(20, int(h * 0.028)), pad_x + w * 0.17, pad_y + h * 0.022, rl.Color(147, 160, 180, 230))

    # 10s auto-countdown pill ("Home in Xs") with progress bar fill ratio + tap-to-dismiss hit rect
    cd_w, cd_h = w * 0.18, h * 0.064
    cd_x, cd_y = w - pad_x - cd_w, pad_y
    cd_rect = rl.Rectangle(cd_x, cd_y, cd_w, cd_h)
    rl.draw_rectangle_rounded(cd_rect, 0.5, 14, rl.Color(16, 22, 34, 230))
    rl.draw_rectangle_rounded_lines_ex(cd_rect, 0.5, 14, 1.8, rl.Color(88, 196, 255, 130))
    cd_txt = f"Home in {max(1, math.ceil(rem))}s"
    fonts.draw(cd_txt, bold, max(18, int(h * 0.025)), cd_x + h * 0.024, cd_y + cd_h * 0.28, rl.Color(217, 242, 255, 255))
    track_x = cd_x + cd_w * 0.54
    track_y = cd_y + cd_h * 0.44
    track_w = cd_w * 0.38
    track_h = max(6.0, h * 0.010)
    rl.draw_rectangle_rounded(rl.Rectangle(track_x, track_y, track_w, track_h), 0.5, 6, rl.Color(255, 255, 255, 36))
    rl.draw_rectangle_rounded(rl.Rectangle(track_x, track_y, track_w * ratio, track_h), 0.5, 6, rl.Color(88, 196, 255, 255))
    dismiss_hit = HitRect(cd_x, cd_y, cd_w, cd_h, "dismiss_recap")
    self.hit_rects.append(dismiss_hit)

    # Left column: Radial smoothness gauge (0-100) + Personal Best badge + braking curve
    left_x = pad_x
    left_w = w * 0.30
    score = recap.smoothness_score if recap is not None else int(round(weekly.avg_score or 100))
    best = max(weekly.personal_best, recap.personal_best if recap is not None else 0, score)

    cx = int(left_x + left_w * 0.32)
    cy = int(h * 0.39)
    rad = h * 0.16
    if hasattr(rl, "draw_circle_lines"):
      rl.draw_circle_lines(cx, cy, rad, rl.Color(46, 232, 108, 225))
    s_txt = str(score)
    s_sz = max(44, int(h * 0.105))
    sw = _measure_text(fonts, s_txt, bold, s_sz)
    fonts.draw(s_txt, bold, s_sz, cx - sw / 2.0, cy - s_sz * 0.60, rl.WHITE)
    of_sz = max(16, int(h * 0.024))
    ow = _measure_text(fonts, "of 100", regular, of_sz)
    fonts.draw("of 100", regular, of_sz, cx - ow / 2.0, cy + s_sz * 0.34, rl.Color(147, 160, 180, 220))

    # Personal best badge
    pb_x = left_x + left_w * 0.62
    pb_y = h * 0.30
    pb_w = left_w * 0.36
    pb_h = h * 0.11
    rl.draw_rectangle_rounded(rl.Rectangle(pb_x, pb_y, pb_w, pb_h), 0.22, 10, rl.Color(24, 48, 36, 220))
    rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(pb_x, pb_y, pb_w, pb_h), 0.22, 10, 1.5, rl.Color(46, 232, 108, 160))
    fonts.draw("PERSONAL BEST", bold, max(12, int(h * 0.015)), pb_x + 14, pb_y + 14, rl.Color(46, 232, 108, 240))
    fonts.draw(str(best), bold, max(24, int(h * 0.042)), pb_x + 14, pb_y + h * 0.042, rl.WHITE)

    # Smoothness / braking curve card highlighting hard-brake events
    curve_x = left_x
    curve_y = h * 0.60
    curve_w = left_w
    curve_h = h * 0.28
    rl.draw_rectangle_rounded(rl.Rectangle(curve_x, curve_y, curve_w, curve_h), 0.08, 12, rl.Color(14, 17, 26, 215))
    rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(curve_x, curve_y, curve_w, curve_h), 0.08, 12, 1.5, rl.Color(255, 255, 255, 30))
    hard_brakes = recap.hard_brake_count if recap is not None else 0
    hb_label = f"Braking curve · {hard_brakes} hard brake{'s' if hard_brakes != 1 else ''}"
    fonts.draw(hb_label, bold, max(16, int(h * 0.022)), curve_x + 20, curve_y + 16, rl.WHITE)

    curve = recap.braking_curve if recap is not None else ()
    if len(curve) >= 2:
      plot_x = curve_x + 24
      plot_y = curve_y + h * 0.065
      plot_w = curve_w - 48
      plot_h = curve_h - h * 0.095
      step_x = plot_w / max(1, len(curve) - 1)
      draw_line = getattr(rl, "draw_line_ex", None)
      for i in range(len(curve) - 1):
        v1 = max(0.0, min(1.0, float(curve[i])))
        v2 = max(0.0, min(1.0, float(curve[i + 1])))
        x1, y1 = plot_x + i * step_x, plot_y + plot_h * (1.0 - v1)
        x2, y2 = plot_x + (i + 1) * step_x, plot_y + plot_h * (1.0 - v2)
        is_hard = max(v1, v2) >= 0.70
        col = rl.Color(255, 59, 78, 255) if is_hard else rl.Color(88, 196, 255, 235)
        if draw_line is not None:
          draw_line(_make_vec2(rl, x1, y1), _make_vec2(rl, x2, y2), 3.5 if is_hard else 2.5, col)
        if is_hard and hasattr(rl, "draw_circle"):
          rl.draw_circle(int(x2), int(y2), 5.0, rl.Color(255, 159, 46, 255))

    # Right column: 7-day Weekly Driving Summary bar chart
    card_x = left_x + left_w + w * 0.028
    card_y = h * 0.20
    card_w = w - pad_x - card_x
    card_h = h * 0.68
    rl.draw_rectangle_rounded(rl.Rectangle(card_x, card_y, card_w, card_h), 0.05, 16, rl.Color(14, 17, 26, 215))
    rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(card_x, card_y, card_w, card_h), 0.05, 16, 1.5, rl.Color(255, 255, 255, 30))

    fonts.draw("Weekly driving summary", bold, max(24, int(h * 0.032)), card_x + 32, card_y + 26, rl.WHITE)
    wk_sub = f"{weekly.total_miles:.1f} mi · {round(weekly.engaged_pct)}% openpilot · Avg score {round(weekly.avg_score)}"
    fonts.draw(wk_sub, regular, max(18, int(h * 0.025)), card_x + 32, card_y + 72, rl.Color(147, 160, 180, 230))

    days = weekly.days
    max_m = max([1.0, *(d.miles for d in days)])
    bars_x = card_x + 40
    bars_w = card_w - 80
    col_w = bars_w / max(1, len(days))
    bar_bottom = card_y + card_h - 76
    bar_max_h = card_h * 0.50
    for idx, day in enumerate(days):
      bx = bars_x + idx * col_w + col_w * 0.22
      bw = col_w * 0.56
      bh = max(8.0, (day.miles / max_m) * bar_max_h)
      col = rl.Color(46, 232, 108, 240) if day.is_today else rl.Color(88, 196, 255, 210)
      rl.draw_rectangle_rounded(rl.Rectangle(bx, bar_bottom - bh, bw, bh), 0.20, 8, col)
      m_txt = f"{day.miles:.1f}" if day.miles < 10.0 else f"{day.miles:.0f}"
      fonts.draw(m_txt, regular, max(15, int(h * 0.020)), bx + bw * 0.18, bar_bottom - bh - 28, rl.Color(190, 200, 218, 220))
      lbl_col = rl.WHITE if day.is_today else rl.Color(147, 160, 180, 220)
      fonts.draw(day.day_label, bold, max(16, int(h * 0.022)), bx + bw * 0.18, bar_bottom + 14, lbl_col)

    return {"dismiss_recap": dismiss_hit}

  def render_home(
    self,
    rl,
    fonts,
    font_role,
    snapshot: KiaPilotSnapshot,
    *,
    local_hour: int | None = None,
    weather_text: str = "",
  ) -> dict[str, HitRect]:
    """Render EV6 Yacht Blue Home screen with time-of-day sky, weather pill, and nav shortcuts."""
    w, h = self.width, self.height
    self.hit_rects = []
    bold = _font_role_or(font_role, "BOLD", "MEDIUM", "BRAND")
    medium = _font_role_or(font_role, "MEDIUM", "REGULAR", "BOLD")

    hour = datetime.now().hour if local_hour is None else int(local_hour)
    tod = select_time_of_day(hour)
    self.last_tod = tod
    pal = scene_palette(tod)

    # Procedural sky gradient + horizon glow + road surface
    horizon_y = int(h * 0.54)
    grad_fn = getattr(rl, "draw_rectangle_gradient_v", None)
    if grad_fn is not None:
      grad_fn(0, 0, int(w), horizon_y, rl.Color(*pal.sky_top), rl.Color(*pal.sky_bottom))
    else:
      rl.draw_rectangle(0, 0, int(w), horizon_y, rl.Color(*pal.sky_top))
    rl.draw_rectangle(0, horizon_y - int(h * 0.03), int(w), int(h * 0.06), rl.Color(*pal.horizon_glow))
    rl.draw_rectangle(0, horizon_y, int(w), int(h - horizon_y), rl.Color(*pal.road_tint))

    # Celestial body (sun / moon)
    if hasattr(rl, "draw_circle"):
      cx = int(w * pal.celestial_norm_xy[0])
      cy = int(h * pal.celestial_norm_xy[1])
      rl.draw_circle(cx, cy, h * 0.13, rl.Color(*pal.horizon_glow))
      rl.draw_circle(cx, cy, h * 0.042, rl.Color(*pal.celestial_color))

    # Grounded EV6 Yacht Blue rear PNG (or graceful fallback silhouette)
    tex = self._load_ev6_texture(rl)
    target_w = w * 0.28
    if tex is not None and hasattr(rl, "draw_texture_pro"):
      scale = target_w / max(1, int(getattr(tex, "width", 1)))
      target_h = float(getattr(tex, "height", 1)) * scale
      tx = w * 0.93 - target_w
      ty = h * 0.94 - target_h
      if hasattr(rl, "draw_ellipse"):
        rl.draw_ellipse(int(tx + target_w * 0.5), int(ty + target_h * 0.96), target_w * 0.44, h * 0.032, rl.Color(2, 4, 10, 215))
      src_r = rl.Rectangle(0, 0, float(tex.width), float(tex.height))
      dst_r = rl.Rectangle(tx, ty, target_w, target_h)
      rl.draw_texture_pro(tex, src_r, dst_r, _make_vec2(rl, 0.0, 0.0), 0.0, rl.Color(*pal.car_tint))
    else:
      # Headless / missing-asset fallback grounded car card
      fb_h = h * 0.24
      fb_x = w * 0.93 - target_w
      fb_y = h * 0.92 - fb_h
      rl.draw_rectangle_rounded(rl.Rectangle(fb_x, fb_y, target_w, fb_h), 0.28, 12, rl.Color(20, 48, 92, 220))
      rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(fb_x, fb_y, target_w, fb_h), 0.28, 12, 2.0, rl.Color(88, 196, 255, 140))

    # Left greeting & Ready status pill
    px, py = w * 0.034, h * 0.06
    fonts.draw(pal.greeting, bold, max(44, int(h * 0.095)), px, py, rl.WHITE)
    fonts.draw("2022 Kia EV6 GT-Line · Parked", medium, max(24, int(h * 0.038)), px, py + h * 0.115, rl.Color(232, 238, 248, 225))

    pill_y = py + h * 0.185
    pill_w, pill_h = w * 0.24, h * 0.062
    rl.draw_rectangle_rounded(rl.Rectangle(px, pill_y, pill_w, pill_h), 0.5, 16, rl.Color(14, 18, 28, 195))
    if hasattr(rl, "draw_circle"):
      rl.draw_circle(int(px + h * 0.030), int(pill_y + pill_h / 2.0), h * 0.011, rl.Color(46, 232, 108, 255))
    fonts.draw("Ready to drive · StarPort", bold, max(18, int(h * 0.025)), px + h * 0.054, pill_y + pill_h * 0.28, rl.WHITE)

    # Current weather pill (above lower-left shortcuts)
    if weather_text:
      wt_sz = max(18, int(h * 0.025))
      wt_w = _measure_text(fonts, weather_text, medium, wt_sz) + h * 0.048
      wt_h = h * 0.052
      wt_y = h - h * 0.185
      rl.draw_rectangle_rounded(rl.Rectangle(px, wt_y, wt_w, wt_h), 0.5, 12, rl.Color(14, 18, 28, 185))
      rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(px, wt_y, wt_w, wt_h), 0.5, 12, 1.2, rl.Color(255, 255, 255, 36))
      fonts.draw(weather_text, medium, wt_sz, px + h * 0.024, wt_y + (wt_h - wt_sz) / 2.0, rl.Color(232, 238, 248, 235))

    # Lower-left Home / Work / Search nav shortcut buttons
    btn_h = h * 0.074
    btn_y = h - h * 0.045 - btn_h
    nav_w = w * 0.28
    btn_gap = h * 0.012
    bw_small = (nav_w - 2.0 * btn_gap) / 3.15
    bw_search = nav_w - 2.0 * btn_gap - 2.0 * bw_small
    specs = (
      ("nav_home", "Home", (px, btn_y, bw_small, btn_h)),
      ("nav_work", "Work", (px + bw_small + btn_gap, btn_y, bw_small, btn_h)),
      ("nav_search", "Search", (px + 2.0 * (bw_small + btn_gap), btn_y, bw_search, btn_h)),
    )
    fsize = max(16, int(h * 0.022))
    hits: dict[str, HitRect] = {}
    for action, label, (bx, by, bw, bh) in specs:
      rect = rl.Rectangle(bx, by, bw, bh)
      if action == "nav_search":
        fill, border = rl.Color(24, 54, 78, 215), rl.Color(88, 196, 255, 140)
      else:
        fill, border = rl.Color(14, 17, 26, 205), rl.Color(255, 255, 255, 42)
      rl.draw_rectangle_rounded(rect, 0.25, 10, fill)
      rl.draw_rectangle_rounded_lines_ex(rect, 0.25, 10, 1.5, border)
      tw = _measure_text(fonts, label, bold, fsize)
      fonts.draw(label, bold, fsize, bx + (bw - tw) / 2.0, by + (bh - fsize) / 2.0, rl.WHITE)
      hit = HitRect(bx, by, bw, bh, action, label)
      self.hit_rects.append(hit)
      hits[action] = hit

    return hits
