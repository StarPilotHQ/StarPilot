import pytest

from opendbc.car import structs
from opendbc.car.toyota.carcontroller import CarController
from opendbc.car.toyota.tests.test_auto_hold import setup_hold, tick_acc
from opendbc.car.toyota.values import CAR, DBC, ToyotaFlags

LONG_STATE = structs.CarControl.Actuators.LongControlState


def launch(car=CAR.TOYOTA_COROLLA_TSS2, *, standstill=True, accel=0.2, state=LONG_STATE.pid):
  cp, controller, command, cs = setup_hold(car, False)
  cs.out.brakePressed = False
  cs.out.standstill = standstill
  cs.out.vEgo = 0. if standstill else 1.
  cs.out.cruiseState.enabled = True
  cs.out.cruiseState.standstill = standstill
  cs.pcm_acc_status = 8
  cs.gvc = 0.
  command.enabled = command.longActive = True
  command.actuators.accel = accel
  command.actuators.longControlState = state
  controller.prev_accel = -2.0
  controller.long_pid.i = -0.3
  return cp, controller, command, cs


def test_corolla_standstill_launch_skips_brake_unwind():
  cp, controller, command, cs = launch()
  assert tick_acc(cp, controller, command, cs)['ACCEL_CMD'] >= 0.
  assert controller.long_pid.i >= 0.


@pytest.mark.parametrize('case', ('moving', 'stopping', 'braking', 'camry'))
def test_launch_keeps_unwind_elsewhere(case):
  kwargs = {'moving': {'standstill': False}, 'stopping': {'state': LONG_STATE.stopping},
            'braking': {'accel': -0.5}, 'camry': {'car': CAR.TOYOTA_CAMRY_TSS2}}[case]
  cp, controller, command, cs = launch(**kwargs)
  assert tick_acc(cp, controller, command, cs)['ACCEL_CMD'] < -1.


def test_hybrid_corolla_keeps_unwind():
  cp, _, _, _ = launch()
  cp.flags |= int(ToyotaFlags.HYBRID)
  assert not CarController(DBC[cp.carFingerprint], cp).corolla_launch
