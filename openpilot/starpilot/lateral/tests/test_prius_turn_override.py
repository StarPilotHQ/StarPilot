from types import SimpleNamespace

import pytest

from opendbc.car import structs
from opendbc.car.car_helpers import interfaces
from opendbc.car.gm.values import CAR as GM
from opendbc.car.hyundai.values import CAR as HYUNDAI
from opendbc.car.toyota.values import CAR
from opendbc.car.vehicle_model import VehicleModel
from openpilot.cereal import log
from openpilot.selfdrive.controls.lib.latcontrol_torque import LatControlTorque
from openpilot.starpilot.lateral.torque_turn_assist import TorqueTurnAssist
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
  assert results[0] < results[1] < 0.


@pytest.mark.parametrize('field,value', [
  ('vEgo', 0.), ('vEgo', 1.5), ('vEgo', 4.5), ('aEgo', 0.), ('aEgo', -1.), ('brakePressed', True),
  ('steeringTorque', -250.), ('steeringTorque', 100.), ('steeringTorque', float('inf')), ('steeringPressed', False),
  ('steeringAngleDeg', -110.), ('steeringRateDeg', -1.), ('leftBlinker', False), ('rightBlinker', True),
  ('steeringDisengage', True), ('standstill', True), ('gearShifter', 'reverse'), ('canValid', False),
  ('canTimeout', True), ('steerFaultTemporary', True), ('steerFaultPermanent', True), ('leftBlindspot', True),
])
def test_override_exclusions(field, value):
  assist = TorqueTurnAssist(factory(CAR.TOYOTA_PRIUS))
  cs = turning()
  setattr(cs, field, value)
  assert assist.driver_limit(True, cs, None, SimpleNamespace(angleOffsetDeg=0.), -.01, -1.) == -1.


@pytest.mark.parametrize('sign', [-1, 1])
def test_only_reduce_opposition(sign):
  assist = TorqueTurnAssist(factory(CAR.TOYOTA_PRIUS))
  cs, params = turning(sign), SimpleNamespace(angleOffsetDeg=0.)
  for curvature in (-.01, -.002, 0., .01):
    for torque in (-1., -.1, 0., .1, 1.):
      result = sign * assist.driver_limit(True, cs, None, params, curvature * sign, torque * sign)
      if curvature == -.01 and torque == -1.:
        assert result == pytest.approx(-.16)
      else:
        assert result == torque


@pytest.mark.parametrize('sign', [-1, 1])
@pytest.mark.parametrize('car,effort', [(HYUNDAI.HYUNDAI_IONIQ_6, 280.), (GM.CHEVROLET_BOLT_ACC_2022_2023, 2.)])
def test_driver_winding_and_unwind(sign, car, effort):
  cp = interfaces[car].get_non_essential_params(car)
  vm, params = VehicleModel(cp), log.VehicleParameters.new_message()
  cs = turning(sign)
  cs.vEgo = 3.
  cs.steeringRateDeg = 100.
  cs.steeringTorque = effort * sign
  results = []
  for enabled in (False, True):
    controller = LatControlTorque(cp.as_reader(), interfaces[car](cp), .01, turn_assist=enabled)
    row = []
    for angle in (100., 110., 110., 108., 108.):
      cs.steeringAngleDeg = angle * sign
      output, _, state = controller.update(True, cs, vm, params, False, -.01 * sign, False, .14)
      assert state.output == pytest.approx(output)
      row.append(output * sign)
    results.append(row)
  off, on = results
  assert off[0] == on[0]
  assert off[1] < on[1] < 0.
  assert off[2] < on[2] < 0.
  assert off[3:] == on[3:]


def test_driver_release_resets_winding():
  car = HYUNDAI.HYUNDAI_IONIQ_6
  cp = interfaces[car].get_non_essential_params(car)
  vm, params = VehicleModel(cp), log.VehicleParameters.new_message()
  assist, cs = TorqueTurnAssist(cp), turning()
  cs.steeringTorque = 280.
  for angle, pressed, limited in ((90., True, False), (100., True, True), (110., False, False), (120., True, False)):
    cs.steeringAngleDeg, cs.steeringPressed = angle, pressed
    assert (assist.driver_limit(True, cs, vm, params, -.01, -1.) > -1.) == limited
    assert assist.driver_limit(True, cs, vm, params, -.01, .8) == .8
