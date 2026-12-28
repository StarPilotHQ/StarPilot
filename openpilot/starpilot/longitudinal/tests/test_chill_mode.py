"""Chill keeps the set speed and lead targets, and drops only the End to End target."""

from types import SimpleNamespace as NS
from pathlib import Path

import pytest

from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR
from openpilot.common.params import Params
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.starpilot.controllers.wheel_actions import CHILL_ACTION
from openpilot.starpilot.longitudinal.chill_mode import KEY, MIN_SWITCH_SPEED
from openpilot.starpilot.ui.tests.test_screen_off_wheel import (
  native_session as native_session,
  personality_session as personality_session,
  sleeping_wheel as sleeping_wheel,
)
from openpilot.starpilot.ui.wheel_feature import WheelFeature


@pytest.fixture
def drive(tmp_path):
  params = Params(str(tmp_path))
  cp = CarInterface.get_non_essential_params(CAR.HONDA_CIVIC)
  assert cp.openpilotLongitudinalControl
  owner = SelfdriveD.__new__(SelfdriveD)
  owner.params, owner.CP = params, cp
  owner.requested_experimental_mode = owner.enabled = False
  owner.CS_prev = NS(vEgo=0.)
  return owner


def end_to_end(owner):
  owner.refresh_saved_driving_mode(1)
  return owner.requested_experimental_mode


def test_default_and_invalid_values_keep_end_to_end(drive):
  assert end_to_end(drive)
  for raw in (b'0', b'', b'invalid'):
    Path(drive.params.get_param_path(KEY)).write_bytes(raw)
    assert end_to_end(drive)


def test_chill_applies_from_the_start_of_a_drive_and_can_be_left_at_any_speed(drive):
  drive.params.put_bool(KEY, True, block=True)
  assert not end_to_end(drive)
  drive.enabled = True
  assert not end_to_end(drive)
  drive.params.put_bool(KEY, False, block=True)
  assert end_to_end(drive)


def test_engaged_low_speed_switch_waits_for_speed_or_disengagement(drive):
  assert end_to_end(drive)
  drive.enabled = True
  drive.params.put_bool(KEY, True, block=True)
  for speed in (0., MIN_SWITCH_SPEED - .1):
    drive.CS_prev.vEgo = speed
    assert end_to_end(drive)
  drive.CS_prev.vEgo = MIN_SWITCH_SPEED
  assert not end_to_end(drive)
  drive.CS_prev.vEgo = 0.
  assert not end_to_end(drive)  # Slowing down does not bring End to End back.

  drive.params.put_bool(KEY, False, block=True)
  assert end_to_end(drive)
  drive.params.put_bool(KEY, True, block=True)
  assert end_to_end(drive)
  drive.enabled = False
  assert not end_to_end(drive)


def test_safe_mode_still_wins(drive):
  drive.params.put_bool('SafeMode', True, block=True)
  for chill in (False, True):
    drive.params.put_bool(KEY, chill, block=True)
    assert not end_to_end(drive)


@pytest.mark.parametrize('longitudinal', (False, True))
def test_button_choice_requires_longitudinal_control(drive, longitudinal):
  owner = NS(params=drive.params, vehicle_params=lambda: drive.CP, configuration_vehicle=lambda: False,
             configuration_longitudinal=lambda: False, longitudinal_available=lambda: longitudinal, authority=lambda _: True)
  assert ('Chill / End to End' in WheelFeature(owner).choices('DistanceButtonControl')) == longitudinal


def test_each_button_press_switches_once(sleeping_wheel):
  test = sleeping_wheel
  test.panel('c4')
  test.ui.params.put('DistanceButtonControl', CHILL_ACTION, block=True)
  for expected in (True, False, True):
    event = test.emit(action=CHILL_ACTION)
    test.poll()
    assert test.ui.params.get_bool(KEY) == expected
    test.queue.append(event)  # A replayed message is not a second press.
    test.poll()
    assert test.ui.params.get_bool(KEY) == expected
    test.clock[0] += 100_000_000


def test_button_does_nothing_without_longitudinal_control(sleeping_wheel):
  test = sleeping_wheel
  test.panel('c4')
  test.ui.params.put('DistanceButtonControl', CHILL_ACTION, block=True)
  test.ui.CP.openpilotLongitudinalControl = False
  test.emit(action=CHILL_ACTION)
  test.poll()
  assert not test.ui.params.get_bool(KEY)
