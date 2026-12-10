from types import SimpleNamespace

import pytest

from opendbc.car import gen_empty_fingerprint
from opendbc.car.toyota import legacy_advert_filter
from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.values import CAR
from opendbc.car.vehicle_model import VehicleModel
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.starpilot.car.toyota.tests.test_rav4h_caller_native import firmware
from openpilot.starpilot.lateral.controller_selection import ControllerMode
from openpilot.starpilot.lateral.torque_extension import selected_policy


@pytest.mark.parametrize('car,stock,mode,expected', (
  (CAR.TOYOTA_SIENNA, False, ControllerMode.STARPILOT, True),
  (CAR.TOYOTA_SIENNA, True, ControllerMode.STARPILOT, False),
  (CAR.TOYOTA_SIENNA, False, ControllerMode.STANDARD, False),
  (CAR.TOYOTA_HIGHLANDER, False, ControllerMode.STARPILOT, False),
))
def test_sienna_ramp_matches_only_the_reported_controller_and_hardware(car, stock, mode, expected):
  fingerprint = gen_empty_fingerprint()
  fingerprint[0][0x2FF] = 4
  cp = CarInterface.get_params(car, fingerprint, firmware(car), False, False, False)
  assert legacy_advert_filter.enabled(cp)
  if stock:
    assert legacy_advert_filter.prepare_stock(cp)
  controller = LatControlTorque(cp.as_reader(), CarInterface(cp), .01, controller_mode=mode)
  policy = selected_policy(controller)
  assert (policy is not None and policy.sienna_ramp is not None) == expected
  if not expected:
    return

  speed = 55. * .44704
  policy.sienna_demand = .1
  assert policy.output_context(.10, .1, 0., 0., speed) == .10
  assert policy.output_context(.23, .1, 0., 0., speed) == pytest.approx(.17)
  assert policy.output_context(.08, .1, 0., 0., speed) == .08
  assert policy.output_context(-.24, .1, 0., 0., speed) == -.24
  assert policy.output_context(-.40, .7, 0., 0., speed) == -.40
  assert policy.output_context(-.50, .1, 0., 0., 10.) == -.50

  cs = SimpleNamespace(vEgo=speed, steeringPressed=True, steeringAngleDeg=0., leftBlinker=False, rightBlinker=False)
  params = SimpleNamespace(angleOffsetDeg=0., roll=0.)
  policy.update(False, cs, VehicleModel(cp), params, False, 0., False, .39)
  assert policy.sienna_ramp.x == 0.
  assert policy.output_context(.50, .1, 0., 0., speed) == .50
