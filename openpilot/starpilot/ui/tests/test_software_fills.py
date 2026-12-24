"""The software car view's CPU fills: big fills skip Raylib's rasterizer, everything else stays on it."""

from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.starpilot.ui import software_fills


class Color(SimpleNamespace):
  def __init__(self, r, g, b, a):
    super().__init__(r=r, g=g, b=b, a=a)


def fake_rl():
  calls = []
  rl = SimpleNamespace(calls=calls)
  for name in software_fills.PATCHED:
    setattr(rl, name, lambda *args, _name=name: calls.append(("raylib", _name, args)))
  rl.cpu = SimpleNamespace(target_raylib=lambda: None,
                           rect=lambda *args: calls.append(("cpu", "rect", args)),
                           polygon=lambda points, colors: calls.append(("cpu", "polygon", (np.array(points), colors))))
  software_fills.install(rl)
  return rl


RED, BLUE = Color(255, 0, 0, 128), Color(0, 0, 255, 255)


def test_big_fills_take_the_cpu_path_with_their_corner_colors():
  rl = fake_rl()
  rl.draw_rectangle(10, 20, 100, 50, RED)
  rl.draw_rectangle_gradient_v(0, 0, 100, 50, RED, BLUE)
  rl.draw_rectangle_gradient_h(0, 0, 100, 50, RED, BLUE)
  rl.draw_rectangle_rec(SimpleNamespace(x=1, y=2, width=100, height=50), BLUE)
  assert rl.calls == [
    ("cpu", "rect", (10, 20, 110, 70, RED, RED, RED, RED)),
    ("cpu", "rect", (0, 0, 100, 50, RED, RED, BLUE, BLUE)),
    ("cpu", "rect", (0, 0, 100, 50, RED, BLUE, RED, BLUE)),
    ("cpu", "rect", (1, 2, 101, 52, BLUE, BLUE, BLUE, BLUE)),
  ]


def test_small_fills_and_custom_blends_stay_on_raylib():
  rl = fake_rl()
  rl.draw_rectangle(0, 0, 10, 10, RED)
  rl.begin_blend_mode(3)
  rl.draw_rectangle(0, 0, 100, 100, RED)
  rl.end_blend_mode()
  rl.draw_rectangle(0, 0, 100, 100, RED)
  assert [call[:2] for call in rl.calls] == [("raylib", "draw_rectangle"), ("raylib", "begin_blend_mode"),
                                             ("raylib", "draw_rectangle"), ("raylib", "end_blend_mode"), ("cpu", "rect")]


def test_rectangle_outline_is_four_strips_inside_the_rectangle():
  rl = fake_rl()
  rl.draw_rectangle_lines_ex(SimpleNamespace(x=0, y=0, width=200, height=100), 30, BLUE)
  assert [call[2][:4] for call in rl.calls] == [(0, 0, 200, 30), (0, 70, 200, 100), (0, 30, 30, 70), (170, 30, 200, 70)]


def test_rounded_rectangle_is_one_polygon_in_its_color():
  rl = fake_rl()
  rl.draw_rectangle_rounded(SimpleNamespace(x=10, y=10, width=100, height=60), 0.5, 8, RED)
  [(_, name, (points, colors))] = rl.calls
  assert name == "polygon" and len(points) == len(colors) == 4 * 9
  assert set(colors.tolist()) == {software_fills.packed(RED)}
  assert points[:, 0].min() == pytest.approx(10) and points[:, 0].max() == pytest.approx(110)
  assert points[:, 1].min() == pytest.approx(10) and points[:, 1].max() == pytest.approx(70)


def test_square_corners_are_the_rectangle_itself():
  np.testing.assert_array_equal(software_fills.rounded_outline(0, 0, 4, 2, 0, 0), [[0, 0], [4, 0], [4, 2], [0, 2]])


def test_circles_are_cached_polygons_around_their_center():
  rl = fake_rl()
  rl.draw_circle(300, 200, 60, RED)
  rl.draw_circle_v(SimpleNamespace(x=50, y=40), 60, BLUE)
  rl.draw_circle(0, 0, 10, RED)  # small: Raylib's own
  (_, _, (points, colors)), (_, _, (moved, _)), small = rl.calls
  assert np.allclose(points.min(0), (240, 140), atol=0.5) and np.allclose(points.max(0), (360, 260), atol=0.5)
  assert np.allclose(moved - (50, 40), points - (300, 200))
  assert (colors == software_fills.packed(RED)).all() and not colors.flags.writeable
  assert small[:2] == ("raylib", "draw_circle")


def test_rounded_rectangles_reuse_their_outline():
  rl = fake_rl()
  rec = SimpleNamespace(x=10, y=10, width=200, height=80)
  rl.draw_rectangle_rounded(rec, 0.5, 8, RED)
  rl.draw_rectangle_rounded(rec, 0.5, 8, RED)
  first, second = (call[2][0] for call in rl.calls)
  assert np.array_equal(first, second)
  assert software_fills._outline.cache_info().hits >= 1


def test_regular_polygons_always_take_the_cpu_path():
  rl = fake_rl()
  rl.draw_poly(SimpleNamespace(x=20, y=30), 8, 5, 22.5, RED)  # small, still CPU: Raylib's own draws nothing in software
  [(path, name, (points, colors))] = rl.calls
  assert (path, name) == ("cpu", "polygon") and len(points) == 8 and set(colors.tolist()) == {software_fills.packed(RED)}
  np.testing.assert_allclose(np.hypot(points[:, 0] - 20, points[:, 1] - 30), 5, rtol=1e-5)
  angle = np.degrees(np.arctan2(points[:, 1] - 30, points[:, 0] - 20))
  assert angle[0] == pytest.approx(22.5, abs=1e-3) and angle[1] == pytest.approx(67.5, abs=1e-3)  # clockwise on screen
