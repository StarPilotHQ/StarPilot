import time
from types import SimpleNamespace

import pytest

from openpilot.selfdrive.selfdrived.selfdrived import EventName, SelfdriveD
from openpilot.starpilot.car.tesla.follow_dial import dial_personality

AGGRESSIVE, STANDARD, RELAXED = 0, 1, 2


class Source(dict):
  def __init__(self):
    super().__init__(starpilotCarState=SimpleNamespace(preapFollowDial=0))
    self.valid = {'starpilotCarState': True}
    self.alive = {'starpilotCarState': True}
    self.logMonoTime = {'starpilotCarState': time.monotonic_ns()}


def host(personality=AGGRESSIVE):
  saved, events = [], []
  return SimpleNamespace(sm=Source(), aol_car_state_log_ns=time.monotonic_ns(), personality=personality, _personality_param=personality, tesla_dial_position=0,
                         params=SimpleNamespace(put=lambda key, value: saved.append((key, value))),
                         events=SimpleNamespace(add=events.append)), saved, events


def turn(h, position):
  h.sm['starpilotCarState'].preapFollowDial = position
  SelfdriveD.update_tesla_dial_personality(h)


@pytest.mark.parametrize('position,expected', ((0, None), (1, 0), (2, 0), (3, 1), (4, 1), (5, 1), (6, 2), (7, 2), (8, None)))
def test_positions(position, expected):
  assert dial_personality(position) == expected


def test_dial_selects_and_saves_personality():
  h, saved, events = host()
  turn(h, 1)
  assert h.personality == AGGRESSIVE and not saved and not events
  turn(h, 4)
  turn(h, 5)  # same personality
  turn(h, 7)
  assert h.personality == h._personality_param == RELAXED
  assert saved == [('LongitudinalPersonality', STANDARD), ('LongitudinalPersonality', RELAXED)]
  assert events == [EventName.personalityChanged] * 2


def test_first_reading_applies_without_an_alert():
  h, saved, events = host()
  turn(h, 7)
  assert h.personality == RELAXED and saved and not events


def test_other_selection_holds_until_the_dial_moves():
  h, _, _ = host()
  turn(h, 1)
  h.personality = h._personality_param = RELAXED  # settings page
  turn(h, 1)
  assert h.personality == RELAXED
  turn(h, 3)
  assert h.personality == STANDARD


def test_unreported_or_invalid_dial_changes_nothing():
  h, saved, events = host()
  turn(h, 0)
  h.sm.valid['starpilotCarState'] = False
  turn(h, 7)
  assert h.personality == AGGRESSIVE and not saved and not events


def test_stale_dial_cannot_change_saved_personality():
  h, saved, events = host()
  h.sm.logMonoTime['starpilotCarState'] -= 600_000_000
  turn(h, 7)
  assert h.personality == AGGRESSIVE and not saved and not events
