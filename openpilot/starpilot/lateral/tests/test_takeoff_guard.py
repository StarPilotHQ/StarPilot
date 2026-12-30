from types import SimpleNamespace

import pytest

from openpilot.starpilot.lateral.takeoff_guard import FLOOR, OFF_SPEED, PLAN_RATIO, TakeoffGuard

LIGHTNING = SimpleNamespace(carFingerprint="FORD_F_150_LIGHTNING_MK1")


def path(curvature=0.0, reach=80):
  xs = [float(x) for x in range(0, reach, 2)]
  return SimpleNamespace(position=SimpleNamespace(x=xs, y=[curvature * x * x / 2 for x in xs]))


def run(guard, model, curvature, speed, **kwargs):
  args = dict(active=True, standstill=speed == 0.0, blinker=False, steering_pressed=False) | kwargs
  return guard.update(model, curvature, speed, **args)


def armed(cp=LIGHTNING):
  guard = TakeoffGuard(cp)
  run(guard, path(), 0.0, 0.0)
  return guard


@pytest.mark.parametrize("request_curvature", [0.0078, -0.0078])
def test_twitch_on_a_straight_path_is_held_to_the_floor(request_curvature):
  assert abs(run(armed(), path(), request_curvature, 2.4)) == pytest.approx(FLOOR)


def test_small_requests_pass():
  assert run(armed(), path(), 0.0004, 2.4) == 0.0004


@pytest.mark.parametrize("sign", [1, -1])
def test_gentle_bend_allows_its_own_direction_only(sign):
  model = path(sign * 0.003)
  assert abs(run(armed(), model, sign * 0.02, 2.4)) == pytest.approx(PLAN_RATIO * 0.003 + FLOOR, rel=0.02)
  assert run(armed(), model, -sign * 0.02, 2.4) == pytest.approx(-sign * FLOOR)


@pytest.mark.parametrize("sign", [1, -1])
def test_real_bend_is_untouched(sign):
  assert run(armed(), path(sign * 0.016), sign * 0.05, 2.4) == sign * 0.05


def test_real_bend_ends_it_until_the_next_stop():
  guard = armed()
  run(guard, path(0.016), 0.05, 2.4)
  assert run(guard, path(), 0.02, 2.4) == 0.02
  run(guard, path(), 0.0, 0.0)
  assert run(guard, path(), 0.02, 2.4) == pytest.approx(FLOOR)


def test_never_armed_while_rolling_and_off_above_speed():
  guard = TakeoffGuard(LIGHTNING)
  assert run(guard, path(), 0.0078, 2.4) == 0.0078
  guard = armed()
  assert run(guard, path(), 0.0078, OFF_SPEED) == 0.0078
  assert run(guard, path(), 0.0078, 2.4) == 0.0078


def test_blinker_ends_it_until_the_next_stop():
  guard = armed()
  assert run(guard, path(), 0.02, 2.4, blinker=True) == 0.02
  assert run(guard, path(), 0.02, 2.4) == 0.02
  run(guard, path(), 0.0, 0.0)
  assert run(guard, path(), 0.02, 2.4) == pytest.approx(FLOOR)


def test_driver_inactive_and_short_or_bad_paths_pass_through():
  assert run(armed(), path(), 0.02, 2.4, steering_pressed=True) == 0.02
  assert run(armed(), path(), 0.02, 2.4, active=False) == 0.02
  assert run(armed(), path(reach=16), 0.02, 2.4) == 0.02
  bad = path()
  bad.position.y[5] = float("nan")
  assert run(armed(), bad, 0.02, 2.4) == 0.02


def test_fade_has_no_step():
  guard = armed()
  last = run(guard, path(), 0.006, 4.9)
  for i in range(1, 220):
    value = run(guard, path(), 0.006, 4.9 + i * 0.01)
    assert abs(value - last) < 0.0001
    last = value
  assert last == 0.006


def test_other_cars_unchanged():
  assert run(armed(SimpleNamespace(carFingerprint="HYUNDAI_IONIQ_6")), path(), 0.02, 2.4) == 0.02
