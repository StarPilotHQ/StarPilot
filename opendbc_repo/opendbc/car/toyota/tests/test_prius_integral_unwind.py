from types import SimpleNamespace

import pytest

from opendbc.car import structs
from opendbc.car.toyota.carcontroller import CarController
from opendbc.car.toyota.carstate import CarState
from opendbc.car.toyota.interface import CarInterface
from opendbc.car.toyota.tests.test_auto_hold import setup_hold, tick_acc
from opendbc.car.toyota.values import CAR, DBC


@pytest.mark.parametrize('prius,target,integral,expected', (
  (True, 1., .2, .1997),
  (True, -1., -.2, -.1991),
  (True, -1., .2, .1928),
  (True, 1., -.2, -.1928),
  (True, 0., .2, .1991),
  (False, 1., .2, .1991),
  (False, -1., -.2, -.1991),
))
def test_acceleration_retains_correction_without_changing_other_unwind(prius, target, integral, expected):
  if prius:
    rack = structs.CarParams.CarFw(ecu=structs.CarParams.Ecu.eps, fwVersion=b'8965B47070' + bytes(6),
                                  brand='toyota', address=0x7A1)
    cp = CarInterface.get_params(CAR.TOYOTA_PRIUS_RETROFIT, {0: {0x2FF: 4}, 1: {}, 2: {}}, [rack], False, False, False)
    controller = CarController(DBC[cp.carFingerprint], cp)
    assert controller.prius_longitudinal
    command, state = structs.CarControl(), CarState(cp)
    state.out = structs.CarState(canValid=True, gearShifter=structs.CarState.GearShifter.drive)
  else:
    cp, controller, command, state = setup_hold(CAR.TOYOTA_COROLLA_TSS2, False)
  controller.prius_filter_input = SimpleNamespace(update=lambda now: True)
  state.out.gasPressed = state.out.brakePressed = state.out.standstill = False
  state.out.vEgo = state.out.vEgoRaw = 20.
  state.out.aEgo = state.gvc = target
  state.out.cruiseState.enabled = state.out.cruiseState.available = True
  state.out.cruiseState.standstill = False
  state.pcm_acc_status = 8
  controller.aego.x = controller.prev_accel = target
  controller.long_pid.i = integral
  command.enabled = command.longActive = True
  command.actuators.accel = target
  command.actuators.longControlState = structs.CarControl.Actuators.LongControlState.pid

  tick_acc(cp, controller, command, state)

  assert controller.long_pid.i == pytest.approx(expected)
