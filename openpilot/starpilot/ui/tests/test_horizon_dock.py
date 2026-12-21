from dataclasses import replace
from types import SimpleNamespace

import pytest

from openpilot.starpilot.ui.onroad_horizon_dock import HorizonDock
from openpilot.starpilot.ui.onroad_state import AlertSize, OnroadAlert, OnroadInput, OnroadState, SpeedLimitObservation
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.raylib import rl


@pytest.fixture
def road():
  return OnroadState(True, True, 20., 90., SpeedLimitObservation(), drive_frame=1, longitudinal_active=True,
                     horizon_layout=True, viewport_width=2160, e2e_selected=True)


def dock():
  return HorizonDock(SimpleNamespace(profile=Profile.LARGE))


def step(d, *args):
  d.update(*args)
  return d.extension


def test_open_hold_and_reverse(road):
  d = dock()
  assert step(d, road, rl.GREEN, 0) == 0
  assert step(d, road, rl.GREEN, .34) > 1 and 1 < d.extension < 1.05
  assert step(d, road, rl.GREEN, .48) == 1 and d.extension == 1
  assert step(d, road, rl.GREEN, 5.125) < 1
  width = d.extension
  lead = replace(road, e2e_slowdown='Lead vehicle')
  step(d, lead, rl.ORANGE, 5.125)
  assert d.extension == width and d.frame_cue == 'lead'
  assert step(d, lead, rl.ORANGE, 20) == 1
  assert step(d, road, rl.GREEN, 21) == step(d, road, rl.GREEN, 25.99) == 1
  assert step(d, road, rl.GREEN, 26.25) == 0 and d.extension == 0


@pytest.mark.parametrize('field', ['following_distance', 'driver_monitor'])
def test_leave_custom_widgets_in_place(road, field):
  d = dock()
  road.customization['layouts']['large'][field]['x'] += 1
  step(d, road, rl.GREEN, 0)
  assert step(d, road, rl.GREEN, 1) == d.extension == 0


def test_priority_and_reduced_motion(road):
  d = dock()
  road.customization['reduceMotion'] = True
  assert step(d, road, rl.GREEN, 0) == d.extension == 1
  for state in (replace(road, quick_select_open=True), replace(road, horizon_layout=False),
                replace(road, alert=OnroadAlert(AlertSize.FULL, 'Take control', '', True))):
    assert step(d, state, rl.GREEN, 1) == d.extension == 0
  assert step(d, road, rl.GREEN, 5) == d.extension == 0


@pytest.mark.parametrize('factory', [True, False])
def test_original_target_during_animation(road, factory):
  events = []
  d = dock()
  inputs = OnroadInput(events.append)
  state = replace(road, stock_cruise_configured=factory)
  step(d, state, rl.GREEN, 0)
  inputs.press(148, 920, state)
  step(d, state, rl.GREEN, .22)
  inputs.release(148, 920, state)
  assert len(events) == int(not factory)
  inputs.press(148, 765, state)
  inputs.release(148, 765, state)
  assert len(events) == int(not factory)
