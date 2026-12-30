from types import SimpleNamespace as NS
from unittest.mock import MagicMock, Mock

import pytest

from openpilot.starpilot.ui import drive_recap as recap
from openpilot.starpilot.ui.presentation import Profile


@pytest.fixture(params=list(Profile))
def drive(request, monkeypatch):
  layout = Mock()
  layout.star.profile = request.param
  layout._alerts_layout.sorted_alerts = []
  layout._home_layout.current_state = 0
  app = Mock()
  stack = [layout]
  app.get_active_widget.side_effect = lambda: stack[-1]
  app.push_widget.side_effect = stack.append
  app.pop_widget.side_effect = stack.pop
  monkeypatch.setattr(recap, "gui_app", app)
  monkeypatch.setattr(recap, "read_customization", lambda params: params)
  sm = MagicMock()
  sm.valid = sm.updated = sm.alive = {"deviceState": True, "carState": True}
  car = NS(vEgo=0., aEgo=0.)
  sm.__getitem__.return_value = car
  state = NS(started=False, ignition=False, is_body=False, sm=sm, CP=None, params={}, is_metric=True)
  page = recap.DriveRecap(layout)
  clock = NS(monotonic=lambda: clock.now)
  monkeypatch.setattr(recap, "time", clock)

  def tick(t, started=False, ignition=False, speed=0.):
    clock.now = t
    state.started, state.ignition = started, ignition
    car.vEgo = speed
    page.poll(state, True)

  tick(0)
  assert stack == [layout]
  tick(1, True, True)
  tick(2, True, True, 8.)
  tick(3, True, True, 8.)
  tick(4, True, True)
  return page, tick, state, stack


def test_offroad_once_and_timeout(drive):
  page, tick, _, stack = drive
  tick(5, ignition=True)
  assert len(stack) == 1
  tick(5.1)
  assert stack[-1] is page
  assert page.trip.distance == 16 and page.trip.score == 100
  tick(20)
  assert stack[-1] is page
  tick(20.1)
  tick(21)
  assert len(stack) == 1


def test_opt_out(drive):
  _, tick, state, stack = drive
  state.params["disablePostDriveStats"] = True
  tick(5)
  assert len(stack) == 1


@pytest.mark.parametrize("reason", ["ignition", "onroad", "alert"])
def test_priority(drive, reason):
  page, tick, _, stack = drive
  tick(5)
  assert stack[-1] is page
  if reason == "alert":
    page.layout._alerts_layout.sorted_alerts = [NS(visible=True, severity=1)]
    page.layout._home_layout.current_state = 1
  tick(6, reason == "onroad", reason == "ignition")
  assert len(stack) == 1


@pytest.mark.parametrize("direction", [-1, 1])
def test_swipe_and_tap(drive, direction):
  page, tick, _, stack = drive
  tick(5)
  page.set_rect(recap.rl.Rectangle(0, 0, *page.layout.star.profile.size))
  page._handle_mouse_press(NS(x=100, y=50))
  page._handle_mouse_event(NS(pos=NS(x=100, y=50), left_released=True))
  assert page.detail
  tick(6)
  page._handle_mouse_press(NS(x=100, y=50))
  page._handle_mouse_event(NS(pos=NS(x=100 + page.rect.width * direction * .25, y=50), left_released=True))
  tick(6.3)
  if page.small and direction == 1:
    assert stack[-1] is page and not page.detail
  else:
    assert len(stack) == 1


def test_swipe_between_pages_then_beyond_edge(drive):
  page, tick, _, stack = drive
  tick(5)
  page.set_rect(recap.rl.Rectangle(0, 0, *page.layout.star.profile.size))

  def swipe(direction):
    page._handle_mouse_press(NS(x=page.rect.width / 2, y=50))
    page._handle_mouse_event(NS(pos=NS(x=page.rect.width * (.5 + direction * .3), y=50), left_released=True))

  swipe(-1)
  tick(6)
  if page.small:
    assert stack[-1] is page and page.detail
    swipe(1)
    tick(7)
    assert stack[-1] is page and not page.detail
    swipe(1)
    tick(8)
  assert len(stack) == 1


def test_no_stationary_or_rolling_recap():
  for speed in (0, 8):
    trip = recap.Trip(0)
    for second in range(1, 10):
      trip.sample(second, speed, 0)
    assert not trip.finish(10)
