import pytest

from opendbc.car import structs
from opendbc.car.toyota import corolla_launch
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


def test_gas_corolla_with_openpilot_long_gets_launch():
  cp = launch()[0]
  assert corolla_launch.enabled(cp)
  assert CarController(DBC[cp.carFingerprint], cp).corolla_launch


@pytest.mark.parametrize('case', ('hybrid', 'interceptor', 'dashcam', 'passive', 'stock_long', 'camry'))
def test_launch_gate_is_exact(case):
  cp = launch(CAR.TOYOTA_CAMRY_TSS2 if case == 'camry' else CAR.TOYOTA_COROLLA_TSS2)[0]
  if case == 'hybrid':
    cp.flags |= int(ToyotaFlags.HYBRID)
  elif case == 'interceptor':
    cp.flags |= int(ToyotaFlags.GAS_INTERCEPTOR)
  elif case == 'dashcam':
    cp.dashcamOnly = True
  elif case == 'passive':
    cp.passive = True
  elif case == 'stock_long':
    cp.openpilotLongitudinalControl = False
  assert not corolla_launch.enabled(cp)
  assert not corolla_launch.enabled(None)


def hold(pitch=0., ticks=40, **kwargs):
  cp, controller, command, cs = launch(accel=-2.0, state=LONG_STATE.stopping, **kwargs)
  if pitch is not None:
    command.orientationNED = [0., pitch, 0.]
  values = None
  for _ in range(ticks):
    values = tick_acc(cp, controller, command, cs)
  return cp, controller, command, cs, values


def test_corolla_flat_stop_eases_hold_after_settling():
  assert hold(ticks=20)[4]['ACCEL_CMD'] < -1.5
  assert hold()[4]['ACCEL_CMD'] == pytest.approx(-0.8)


@pytest.mark.parametrize('pitch', (0.04, -0.04, None, float('nan')))
def test_corolla_slope_or_unknown_pitch_keeps_full_hold(pitch):
  assert hold(pitch=pitch)[4]['ACCEL_CMD'] < -1.5


def test_corolla_roll_restores_full_hold_until_next_stop():
  cp, controller, command, cs, _ = hold()
  cs.out.standstill = False
  assert tick_acc(cp, controller, command, cs)['ACCEL_CMD'] < -0.8
  cs.out.standstill = True
  for _ in range(60):
    values = tick_acc(cp, controller, command, cs)
  assert values['ACCEL_CMD'] < -1.5


def test_camry_keeps_full_hold_on_flat():
  assert hold(car=CAR.TOYOTA_CAMRY_TSS2)[4]['ACCEL_CMD'] < -1.5


def test_corolla_standstill_launch_steps_to_the_request_up_to_the_cap():
  cp, controller, command, cs = launch(accel=1.0)
  assert tick_acc(cp, controller, command, cs)['ACCEL_CMD'] == pytest.approx(1.0, abs=0.05)
  cp, controller, command, cs = launch(accel=3.5)
  first = tick_acc(cp, controller, command, cs)['ACCEL_CMD']
  assert 2.0 <= first < 2.6
  cp, controller, command, cs = launch(accel=3.5, car=CAR.TOYOTA_CAMRY_TSS2)
  assert tick_acc(cp, controller, command, cs)['ACCEL_CMD'] < -1.


def test_corolla_early_release_follows_request_only_on_a_settled_flat_stop():
  cp, controller, command, cs, values = hold()
  command.actuators.accel = 0.0
  for _ in range(15):
    values = tick_acc(cp, controller, command, cs)
  assert -0.25 <= values['ACCEL_CMD'] <= 0.0 and values['PERMIT_BRAKING'] == 1
  command.actuators.accel = -2.0
  for _ in range(40):
    values = tick_acc(cp, controller, command, cs)
  assert values['ACCEL_CMD'] == pytest.approx(-0.8)
  for pitch in (0.04, None):
    cp, controller, command, cs, before = hold(pitch=pitch)
    command.actuators.accel = 0.0
    for _ in range(15):
      values = tick_acc(cp, controller, command, cs)
    assert values['ACCEL_CMD'] < -1.5 and before['ACCEL_CMD'] < -1.5
