"""Static inactive driver monitoring, cruise, and steering symbols for the parked page."""

from functools import lru_cache
from PIL import Image, ImageDraw
from .menu_theme import rl, upload_image


@lru_cache(maxsize=1)
def rail():
  scale = 4
  image = Image.new('RGBA', (58 * scale, 222 * scale))
  draw = ImageDraw.Draw(image)
  ink = (185, 183, 207, 255)

  def box(coords):
    return tuple(round(v * scale) for v in coords)

  def stroke(points, width=2.6):
    draw.line([box(p) for p in points], fill=ink, width=round(width * scale), joint='curve')
    radius = width / 2
    for x, y in (points[0], points[-1]):
      draw.ellipse(box((x - radius, y - radius, x + radius, y + radius)), fill=ink)

  draw.rounded_rectangle(box((1, 0, 57, 222)), radius=22 * scale, fill=(20, 18, 30), outline=(38, 35, 49), width=1 * scale)
  for y in (75, 147):
    draw.line(box((21, y, 37, y)), fill=(52, 47, 66), width=scale)
  # A face above open shoulders reads as driver monitoring at the native 36px size.
  draw.ellipse(box((23, 25, 35, 38)), outline=ink, width=3 * scale)
  draw.arc(box((16, 40, 42, 59)), 188, 352, fill=ink, width=3 * scale)
  # Cruise speed gauge. Three short marks and one solid needle distinguish it from the wheel.
  draw.arc(box((13, 96, 45, 128)), 154, 386, fill=ink, width=3 * scale)
  for points in (((17, 107), (20, 108)), ((29, 99), (29, 102)), ((41, 107), (38, 108))):
    stroke(points, 1.7)
  stroke(((29, 113), (35, 105)))
  draw.ellipse(box((26.5, 110.5, 31.5, 115.5)), fill=ink)
  # Three-spoke wheel, wider top opening and visible lower spoke.
  draw.ellipse(box((13, 167, 45, 199)), outline=ink, width=3 * scale)
  stroke(((16, 179), (23, 180), (29, 185), (35, 180), (42, 179)), 3)
  stroke(((29, 185), (29, 196)), 3)
  return upload_image(image.resize((58, 222), Image.Resampling.LANCZOS))


def draw_parked_indicators(rect):
  rl.draw_texture(rail(), round(rect.x + rect.width - 59), round(rect.y + 9), rl.WHITE)
