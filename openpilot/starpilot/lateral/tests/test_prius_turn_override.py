from types import SimpleNamespace

import pytest

from opendbc.car import structs
from opendbc.car.car_helpers import interfaces
from opendbc.car.toyota.values import CAR
from opendbc.car.vehicle_model import VehicleModel
from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.starpilot.lateral.prius_policy import PriusTorquePolicy
from openpilot.starpilot.lateral.tests.test_prius_policy import factory


def turning(sign=1):
  return structs.CarState.new_message(vEgo=2.7, aEgo=1., canValid=True, gearShifter='drive',
                                      steeringAngleDeg=110. * sign, steeringRateDeg=30. * sign,
                                      steeringPressed=True, steeringTorque=250. * sign,
                                      leftBlinker=sign > 0, rightBlinker=sign < 0)


@pytest.mark.parametrize('sign', [-1, 1])
@pytest.mark.parametrize('car', [CAR.TOYOTA_PRIUS, CAR.TOYOTA_PRIUS_RETROFIT])
def test_driver_turn_opposition(car, sign):
  cp = factory(car)
  vm, params = VehicleModel(cp), log.VehicleParameters.new_message()
  cs = turning(sign)
  results = []
  for enabled in (False, True):
    controller = LatControlTorque(cp.as_reader(), interfaces[car](cp), .01, turn_assist=enabled)
    for _ in range(60):
      output, _, state = controller.update(True, cs, vm, params, False, -.01 * sign, False, .14)
    assert state.output == pytest.approx(output)
    results.append(output * sign)
    assert controller.update(False, cs, vm, params, False, -.01 * sign, False, .14)[0] == 0.
  assert results[0] < -.9
  if car == CAR.TOYOTA_PRIUS:
    assert results[0] < results[1] < 0.
  else:
    assert results[0] == results[1]


@pytest.mark.parametrize('field,value', [
  ('vEgo', 0.), ('vEgo', 1.5), ('vEgo', 4.5), ('aEgo', 0.), ('aEgo', -1.), ('brakePressed', True),
  ('steeringTorque', -250.), ('steeringTorque', 100.), ('steeringTorque', float('inf')), ('steeringPressed', False),
  ('steeringAngleDeg', -110.), ('steeringRateDeg', -1.), ('leftBlinker', False), ('rightBlinker', True),
  ('steeringDisengage', True), ('standstill', True), ('gearShifter', 'reverse'), ('canValid', False),
  ('canTimeout', True), ('steerFaultTemporary', True), ('steerFaultPermanent', True), ('leftBlindspot', True),
])
def test_override_exclusions(field, value):
  cs = turning()
  setattr(cs, field, value)
  assert PriusTorquePolicy.driver_limit(cs, SimpleNamespace(angleOffsetDeg=0.), -.01, -1.) == -1.


@pytest.mark.parametrize('sign', [-1, 1])
def test_only_reduce_opposition(sign):
  cs, params = turning(sign), SimpleNamespace(angleOffsetDeg=0.)
  for curvature in (-.01, -.002, 0., .01):
    for torque in (-1., -.1, 0., .1, 1.):
      result = sign * PriusTorquePolicy.driver_limit(cs, params, curvature * sign, torque * sign)
      if curvature == -.01 and torque == -1.:
        assert result == pytest.approx(-.16)
      else:
        assert result == torque
