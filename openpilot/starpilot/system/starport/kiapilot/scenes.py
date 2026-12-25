"""Dynamic time-of-day sky & lighting scenes for the KiaPilot EV6 Home screen."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


ColorRGBA = tuple[int, int, int, int]


@dataclass(frozen=True)
class TimeScene:
  name: str
  greeting: str
  sky_top: ColorRGBA
  sky_mid: ColorRGBA
  sky_horizon: ColorRGBA
  hills: ColorRGBA
  ground: ColorRGBA
  road: ColorRGBA
  dashes: ColorRGBA
  celestial_color: ColorRGBA
  celestial_glow: ColorRGBA
  celestial_norm_xy: tuple[float, float]  # normalized (x, y) in viewport
  stars_alpha: float
  taillight_glow_alpha: float
  car_tint: ColorRGBA


SCENES: dict[str, TimeScene] = {
  "night": TimeScene(
    name="Night",
    greeting="Good evening",
    sky_top=(6, 8, 18, 255),
    sky_mid=(17, 22, 43, 255),
    sky_horizon=(27, 34, 58, 255),
    hills=(13, 17, 30, 255),
    ground=(9, 12, 20, 255),
    road=(19, 23, 36, 255),
    dashes=(255, 255, 255, 52),
    celestial_color=(237, 244, 255, 255),
    celestial_glow=(169, 200, 255, 76),
    celestial_norm_xy=(0.805, 0.185),
    stars_alpha=0.68,
    taillight_glow_alpha=0.90,
    car_tint=(242, 244, 255, 255),
  ),
  "sunrise": TimeScene(
    name="Sunrise",
    greeting="Good morning",
    sky_top=(43, 58, 103, 255),
    sky_mid=(123, 107, 148, 255),
    sky_horizon=(242, 166, 121, 255),
    hills=(44, 48, 70, 255),
    ground=(26, 30, 42, 255),
    road=(43, 49, 64, 255),
    dashes=(255, 244, 214, 108),
    celestial_color=(255, 240, 194, 255),
    celestial_glow=(245, 158, 108, 92),
    celestial_norm_xy=(0.750, 0.380),
    stars_alpha=0.08,
    taillight_glow_alpha=0.45,
    car_tint=(255, 250, 244, 255),
  ),
  "day": TimeScene(
    name="Day",
    greeting="Good afternoon",
    sky_top=(30, 95, 168, 255),
    sky_mid=(74, 144, 217, 255),
    sky_horizon=(155, 198, 239, 255),
    hills=(51, 83, 107, 255),
    ground=(36, 48, 62, 255),
    road=(58, 66, 80, 255),
    dashes=(255, 255, 255, 140),
    celestial_color=(255, 248, 214, 255),
    celestial_glow=(159, 211, 255, 84),
    celestial_norm_xy=(0.820, 0.162),
    stars_alpha=0.0,
    taillight_glow_alpha=0.18,
    car_tint=(255, 255, 255, 255),
  ),
  "sunset": TimeScene(
    name="Sunset",
    greeting="Good evening",
    sky_top=(29, 25, 61, 255),
    sky_mid=(110, 52, 88, 255),
    sky_horizon=(232, 111, 66, 255),
    hills=(34, 23, 43, 255),
    ground=(20, 16, 29, 255),
    road=(34, 29, 43, 255),
    dashes=(255, 214, 170, 96),
    celestial_color=(255, 211, 148, 255),
    celestial_glow=(217, 72, 59, 98),
    celestial_norm_xy=(0.736, 0.412),
    stars_alpha=0.22,
    taillight_glow_alpha=0.68,
    car_tint=(255, 244, 238, 255),
  ),
}


def scene_for_hour(hour: int) -> TimeScene:
  """Pick the appropriate time-of-day scene for local hour 0..23."""
  h = int(hour) % 24
  if 5 <= h < 8:
    return SCENES["sunrise"]
  if 8 <= h < 17:
    return SCENES["day"]
  if 17 <= h < 20:
    return SCENES["sunset"]
  return SCENES["night"]


def current_scene(now: datetime | None = None) -> TimeScene:
  dt = datetime.now() if now is None else now
  return scene_for_hour(dt.hour)
