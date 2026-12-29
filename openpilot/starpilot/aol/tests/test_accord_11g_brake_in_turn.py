"""Accord 11G hybrid with openpilot longitudinal: braking while turning the wheel ends longitudinal, steering stays.

Panda reads the brake up to two frames before card publishes it, so longitudinal can be denied with no pedal in sight.
On the road (22 km/h, wheel at 45 degrees) that was a "TAKE CONTROL IMMEDIATELY" controls mismatch.
"""
import pytest

from opendbc.car.honda.values import CAR
from openpilot.starpilot.aol.tests import test_honda_recovery_lifecycle as lifecycle


@pytest.mark.parametrize('driver_turning', [False, True])
@pytest.mark.parametrize('native_brake_first', [0, 1, 2])  # frames by which panda reads the brake before card
def test_brake_ends_long_and_keeps_steering(native_brake_first, driver_turning):
  case = lifecycle.TestHondaCurrentCaller(methodName='run_current_caller')
  case.setUpClass()
  try:
    case.run_current_caller(candidate=CAR.HONDA_ACCORD_11G, word=114, alpha=True, hybrid=True,
                            native_brake_first=native_brake_first, driver_turning=driver_turning)
  finally:
    case.doCleanups()
    case.doClassCleanups()
