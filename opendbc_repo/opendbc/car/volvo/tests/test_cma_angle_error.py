"""The commanded-vs-actual angle error cap sets how fast openpilot can turn the wheel, since the rack
moves at roughly 5-10 deg/s per degree of error. A fixed 3 deg cap held a slow speed turn to about
20-25 deg/s while openpilot asked for over 100 deg/s, so the cap grows at low speed. It stays tight
while the driver overrides, so a stale command can't snap the wheel back on release."""
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest
from opendbc.car.volvo.carcontroller import CarController
from opendbc.car.volvo.interface import CarInterface
from opendbc.car.volvo.tests.test_cma import CMA, _state
from opendbc.car.volvo.tests.test_cma_lca_5_resync import Drive
from opendbc.car.volvo.values import DBC, CarControllerParams as P

RAMP_FRAMES = 60  # 0.6 s, longer than the ramp from the override error to the largest table value
RACK_GAIN = 7.  # deg/s per degree of error, the S60's rack in slow speed turns


class Controller:
  def __init__(self):
    cp = CarInterface.get_non_essential_params('VOLVO_S60_RECHARGE')
    self.controller = CarController(DBC[cp.carFingerprint], cp)
    self.cs = _state()

  def step(self, *, target=0., wheel=0., speed=5., torque=0., lat_active=True):
    self.cs.out.steeringAngleDeg, self.cs.out.vEgoRaw, self.cs.out.steeringTorque = wheel, speed, torque
    cc = SimpleNamespace(latActive=lat_active, actuators=SimpleNamespace(
      steeringAngleDeg=target, as_builder=lambda: SimpleNamespace(steeringAngleDeg=target)))
    self.controller.update(cc, self.cs, 0)
    return self.controller.angle_error

  def run(self, frames, **kwargs):
    return [self.step(**kwargs) for _ in range(frames)]


@pytest.mark.parametrize('speed', [0., 5., 7.5, 10., 15., 20., 25., 35.])
def test_error_cap_follows_the_speed_table(speed):
  c = Controller()
  assert c.run(RAMP_FRAMES, speed=speed)[-1] == pytest.approx(np.interp(speed, P.ANGLE_ERROR_BP, P.ANGLE_ERROR_V))


def test_highway_cap_is_unchanged():
  assert P.ANGLE_ERROR_V[-1] == P.ANGLE_ERROR_OVERRIDE == 3.


def test_engaging_starts_at_the_override_error_and_ramps_up():
  c = Controller()
  errors = c.run(RAMP_FRAMES, speed=5.)
  assert errors[0] == pytest.approx(P.ANGLE_ERROR_OVERRIDE + P.ANGLE_ERROR_RAMP * 0.01)
  assert all(b >= a for a, b in zip(errors, errors[1:], strict=False))
  assert errors[-1] == P.ANGLE_ERROR_V[0]

  c.step(lat_active=False)
  assert c.step(speed=5.) == errors[0]  # every engagement starts tight again


def test_override_holds_the_command_near_the_wheel_then_ramps_up_after_release():
  c = Controller()
  c.run(RAMP_FRAMES, speed=5.)
  assert c.step(speed=5., torque=8.) == P.ANGLE_ERROR_OVERRIDE
  c.run(100, speed=5., torque=8., target=160., wheel=40.)
  assert c.controller.apply_angle_last == pytest.approx(40. + P.ANGLE_ERROR_OVERRIDE)

  errors = c.run(RAMP_FRAMES, speed=5.)
  assert errors[0] < P.ANGLE_ERROR_OVERRIDE + 1.
  assert errors[-1] == P.ANGLE_ERROR_V[0]


def test_light_contact_also_holds_the_override_error():
  c = Controller()
  c.run(RAMP_FRAMES, speed=5.)
  c.step(speed=5., torque=2.)
  assert c.step(speed=5., torque=4.) == P.ANGLE_ERROR_OVERRIDE  # fresh contact, below the override threshold


def test_speeding_up_tightens_the_cap_at_once():
  c = Controller()
  c.run(RAMP_FRAMES, speed=5.)
  assert c.step(speed=25.) == P.ANGLE_ERROR_V[-1]


def _unwind(identity, speed):
  drive = Drive(identity, speed=speed, rack_gain=RACK_GAIN)
  drive.wheel = 160.  # in a slow speed turn
  drive.run(20, False, 160.)
  accepted = drive.run(100, True, 160.)
  accepted += drive.run(150, True, 0.)   # openpilot wants straight within 1.5 s
  return drive.wheel, accepted


@pytest.mark.parametrize('identity', CMA)
def test_slow_speed_turn_unwinds_quickly_and_panda_accepts_every_frame(identity):
  """A logged turn from 2026-11-29: 161 deg to straight at 15 km/h. With 3 deg the wheel came
  back at about 25 deg/s."""
  wheel, accepted = _unwind(identity, 4.2)
  assert all(accepted)
  assert abs(wheel) < 10.

  with mock.patch.object(P, 'ANGLE_ERROR_V', [3.] * len(P.ANGLE_ERROR_BP)):
    wheel_fixed_cap, _ = _unwind(identity, 4.2)
  assert wheel_fixed_cap > 100.


@pytest.mark.parametrize('identity', CMA)
@pytest.mark.parametrize('speed', P.ANGLE_ERROR_BP)
def test_panda_accepts_every_frame_at_each_table_speed(identity, speed):
  _, accepted = _unwind(identity, speed)
  assert all(accepted)
