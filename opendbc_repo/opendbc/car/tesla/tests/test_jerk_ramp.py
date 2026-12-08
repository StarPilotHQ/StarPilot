"""Jerk limits around the accelerator (Pedal only).

Both jerk limits are 0 while the pedal is down or the Tesla reports OVERRIDE and full at all other times: no ramp.
"""
import pytest

from opendbc.car import DT_CTRL
from opendbc.car.tesla.teslacan import TeslaCAN
from opendbc.car.tesla.values import CarControllerParams

STEP = DT_CTRL * 4  # the long command goes out every 4th control frame
FULL = CarControllerParams.JERK_LIMIT_MAX


class Capture:
  def make_can_msg(self, name, bus, values):
    return dict(values)


def command(codec, *, gas=False, override=False, accel=0.5):
  return codec.create_longitudinal_command(4, accel, 0, 20., True, gas_pressed=gas, cruise_override=override)


def test_full_jerk_until_the_first_press():
  codec = TeslaCAN(None, Capture())
  for _ in range(50):
    values = command(codec)
    assert values['DAS_jerkMax'] == FULL and values['DAS_jerkMin'] == -FULL


@pytest.mark.parametrize('held', [dict(gas=True), dict(override=True), dict(gas=True, override=True)])
def test_both_limits_zero_while_held_then_full_at_once(held):
  codec = TeslaCAN(None, Capture())
  for _ in range(10):
    values = command(codec, **held)
    assert values['DAS_jerkMax'] == 0. and values['DAS_jerkMin'] == 0.
  for values in [command(codec) for _ in range(round(2 / STEP))]:
    assert values['DAS_jerkMax'] == FULL and values['DAS_jerkMin'] == -FULL, 'no ramp: braking is never held back'


def test_the_rest_of_the_command_is_unchanged():
  codec = TeslaCAN(None, Capture())
  plain = command(codec, accel=-0.4)
  held = command(codec, gas=True, accel=-0.4)
  keep = lambda v: {k: x for k, x in v.items() if k not in ('DAS_jerkMax', 'DAS_jerkMin')}  # noqa: E731
  assert keep(plain) == keep(held)
