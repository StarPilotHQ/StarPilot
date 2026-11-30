from openpilot.starpilot.ui.raylib import rl

SIDE_PANEL_WIDTH = 60


def confidence_colors(value: float, *, engaged: bool, overriding: bool) -> tuple[rl.Color, rl.Color]:
  if overriding:
    return rl.WHITE, rl.Color(82, 82, 82, 255)
  if not engaged:
    return rl.Color(50, 50, 50, 255), rl.Color(13, 13, 13, 255)
  if value > 0.5:
    return rl.Color(0, 255, 204, 255), rl.Color(0, 255, 38, 255)
  if value > 0.2:
    return rl.Color(255, 200, 0, 255), rl.Color(255, 115, 0, 255)
  return rl.Color(255, 0, 21, 255), rl.Color(255, 0, 89, 255)


def blend_colors(a: rl.Color, b: rl.Color, f: float) -> rl.Color:
  h0, s0, v0 = (hsv0 := rl.color_to_hsv(a)).x, hsv0.y, hsv0.z
  h1, s1, v1 = (hsv1 := rl.color_to_hsv(b)).x, hsv1.y, hsv1.z
  dh = ((h1 - h0 + 180) % 360) - 180  # shortest hue delta
  return rl.color_from_hsv((h0 + f * dh) % 360,
                           s0 + f * (s1 - s0),
                           v0 + f * (v1 - v0))
