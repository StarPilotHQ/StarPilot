"""Gentle slowing reaches the car: while slowing is asked, the set speed stays clear of the car's hold band."""
import pytest

from opendbc.car.common.conversions import Conversions as CV
from opendbc.car.tesla.teslacan import SLOWING_SET_SPEED_GAP, TeslaCAN, slowing_gap, slowing_set_speed_offset


class Capture:
  def make_can_msg(self, name, bus, values):
    return values


def command(accel, speed=20., *, active=True):
  return TeslaCAN(None, Capture()).create_longitudinal_command(4, accel, 0, speed, active)


@pytest.mark.parametrize('accel', [0., .01, .04, .11, .5, 2.])
def test_holding_and_speeding_up_are_unchanged(accel):
  assert slowing_set_speed_offset(accel, 20.) == accel
  assert command(accel)['DAS_setSpeed'] == pytest.approx((20 + accel) * 3.6)


@pytest.mark.parametrize('accel', [-.05, -.08, -.11, -.18, -.25, -.3, -.35, -.45, -.6, -.75])
def test_gentle_slowing_sets_the_speed_clear_of_the_hold_band(accel):
  # The car ignored requests down to about -0.35 m/s^2 while the set speed was only that far under its speed.
  assert slowing_set_speed_offset(accel, 20.) == pytest.approx(-SLOWING_SET_SPEED_GAP)
  value = command(accel)
  assert value['DAS_setSpeed'] == pytest.approx((20 - .75) * 3.6)
  # How hard it slows is still exactly the request.
  assert value['DAS_accelMin'] == accel and value['DAS_accelMax'] == 0


@pytest.mark.parametrize('accel', [-.8, -1., -2., -3.48])
def test_firm_braking_is_unchanged(accel):
  assert slowing_set_speed_offset(accel, 20.) == accel
  value = command(accel)
  assert value['DAS_setSpeed'] == pytest.approx((20 + accel) * 3.6)
  assert value['DAS_accelMin'] == accel and value['DAS_accelMax'] == 0


def test_the_gap_builds_from_zero_without_a_step():
  previous = 0.
  for step in range(1, 400):
    accel = -step * .01
    offset = slowing_set_speed_offset(accel, 20.)
    assert offset <= accel            # never a higher set speed than before
    assert offset <= previous         # a firmer request never raises the set speed
    assert previous - offset <= .151  # 0.01 m/s^2 moves the set speed 0.15 m/s at most
    previous = offset
  assert slowing_set_speed_offset(-1e-6, 20.) == pytest.approx(0., abs=1e-4)
  assert slowing_set_speed_offset(-.025, 20.) == pytest.approx(-.375)


def test_inactive_control_keeps_the_old_set_speed():
  assert command(-.2, active=False)['DAS_setSpeed'] == pytest.approx((20 - .2) * 3.6)


@pytest.mark.parametrize('mph', [0., .5, 1., 3., 5., 8., 9.])
@pytest.mark.parametrize('accel', [-3.48, -.75, -.5, -.2, -.1, -.05, -.01, 0., .5])
def test_at_and_below_9_mph_the_commands_are_as_before(mph, accel):
  # Stop-start traffic: the car already slows gently as asked there, so nothing changes.
  speed = mph * CV.MPH_TO_MS
  assert slowing_set_speed_offset(accel, speed) == accel
  value = command(accel, speed=speed)
  assert value['DAS_setSpeed'] == pytest.approx(max(speed + accel, 0) * 3.6)
  assert value['DAS_accelMin'] == accel and value['DAS_accelMax'] == max(accel, 0)


# The gap grows with speed: at least 2.5 % of it from 13 mph, built from nothing at 9 mph.
@pytest.mark.parametrize('mph,before,after', [(10, 0., .028), (15, 0., .168), (20, .25, .25), (30, .75, .75), (50, .75, .75),
                                              (70, .75, .782), (85, .75, .950)])
def test_the_gap_at_each_speed(mph, before, after):
  assert slowing_gap(mph * CV.MPH_TO_MS) == pytest.approx(after, abs=5e-4)
  assert slowing_gap(mph * CV.MPH_TO_MS) >= before, 'never less gap than the fixed 0.75 m/s ramp'


@pytest.mark.parametrize('mph,band', [(14, .10), (16.8, .13), (21.3, .18), (30, .25), (50, .43), (67, .58), (88, .019 * 88 * CV.MPH_TO_MS),
                                      (100, .019 * 100 * CV.MPH_TO_MS)])
def test_the_gap_clears_the_measured_hold_band_with_room(mph, band):
  # The hold band measured at 13-67 mph on a Model 3, about 1.9 % of the speed beyond: the gap stays at least a quarter
  # wider (0.75 m/s against 0.58 m/s at 67 mph tracked with the gap: -0.15 asked, -0.17 delivered).
  assert slowing_gap(mph * CV.MPH_TO_MS) >= 1.25 * band


def test_the_low_speed_requests_that_were_ignored_now_get_a_gap():
  # 13-17 mph: requests of -0.05 to -0.10 came out as -0.03 with the set speed only that far under.
  for mph in (13, 15, 17):
    speed = mph * CV.MPH_TO_MS
    for accel in (-.05, -.07, -.1):
      assert slowing_set_speed_offset(accel, speed) == pytest.approx(-.025 * speed)
      value = command(accel, speed=speed)
      assert value['DAS_setSpeed'] == pytest.approx((speed - .025 * speed) * 3.6)
      assert value['DAS_accelMin'] == accel, 'how hard it slows is still exactly the request'


def test_the_gap_builds_smoothly_with_speed():
  assert slowing_set_speed_offset(-.2, 22.5 * CV.MPH_TO_MS) == pytest.approx(-.375)  # half way up the 0.75 m/s ramp: half of it
  assert slowing_set_speed_offset(-.2, 18 * CV.MPH_TO_MS) == pytest.approx(-.025 * 18 * CV.MPH_TO_MS)  # 2.5 % is the larger
  assert slowing_set_speed_offset(-.2, 30 * CV.MPH_TO_MS) == pytest.approx(-.75)
  assert slowing_set_speed_offset(-.2, 80 * CV.MPH_TO_MS) == pytest.approx(-.025 * 80 * CV.MPH_TO_MS)
  previous = -.1
  for step in range(0, 500):
    speed = step * .1
    offset = slowing_set_speed_offset(-.1, speed)
    assert offset <= -.1 and offset <= previous + 1e-9  # never a higher set speed than before, never less gap when faster
    assert previous - offset <= .0113                   # 0.1 m/s of speed moves the gap 0.011 m/s at most: no step
    previous = offset


@pytest.mark.parametrize('mph', [5, 11, 13, 30, 70, 85, 100])
def test_at_every_speed_the_gap_builds_from_zero_and_only_moves_the_set_speed(mph):
  speed = mph * CV.MPH_TO_MS
  gap = slowing_gap(speed)
  previous = 0.
  for step in range(1, 100):
    accel = -step * .01
    offset = slowing_set_speed_offset(accel, speed)
    assert offset <= accel and offset <= previous
    assert previous - offset <= max(gap * .01 / .05, .01) + 1e-9  # continuous through zero: no step when a request starts
    previous = offset
    value = command(accel, speed=speed)
    assert value['DAS_accelMin'] == accel and value['DAS_accelMax'] == 0, 'never firmer than the request'
  assert slowing_set_speed_offset(-1e-6, speed) == pytest.approx(0., abs=1e-4)
  for accel in (0., .04, .5, 2.):
    assert slowing_set_speed_offset(accel, speed) == accel, 'holding and speeding up are unchanged'


def test_the_set_speed_never_goes_below_zero():
  assert command(-.2, speed=.1)['DAS_setSpeed'] == 0
  assert command(-2., speed=1.)['DAS_setSpeed'] == 0
