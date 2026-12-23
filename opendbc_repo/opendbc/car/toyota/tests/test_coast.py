import pytest

from opendbc.car import structs
from opendbc.car.toyota.tests.test_auto_hold import setup_cruise_hold, tick_acc
from opendbc.car.toyota.values import CAR


@pytest.mark.parametrize("car, hybrid", [
  (CAR.TOYOTA_HIGHLANDER_TSS2, False),
  (CAR.TOYOTA_HIGHLANDER_TSS2, True),
  (CAR.TOYOTA_RAV4_TSS2, False),
  (CAR.TOYOTA_PRIUS_TSS2, True),
  (CAR.LEXUS_ES_TSS2, True),
  (CAR.LEXUS_RX_TSS2, False),
])
def test_coast_threshold_on_acc_control(car, hybrid):
  fw = [structs.CarParams.CarFw(ecu=structs.CarParams.Ecu.hybrid)] if hybrid else []
  cp, controller, command, state = setup_cruise_hold(car, enabled=False, car_fw=fw)
  command.actuators.longControlState = structs.CarControl.Actuators.LongControlState.pid
  state.out.standstill = state.out.cruiseState.standstill = False
  state.out.vEgo = 18.
  state.out.cruiseState.speed = 20.
  command.orientationNED = [0., -.025, 0.]
  values = []
  for target in [-.021] * 15 + [-.019, -.010, 0.]:
    command.actuators.accel = target
    msg = tick_acc(cp, controller, command, state)
    assert not msg['PERMIT_BRAKING']
    values.append(msg['ACCEL_CMD'])
  assert values[-4] < -.1
  assert values[-1] == 0.
  assert abs(values[-3] - values[-4]) < .02
  assert values[-3] < values[-2] < 0.


@pytest.mark.parametrize("stopping, lead, speed, gap, target, expected", [
  (True, False, 18., 2., -.01, -.12),
  (False, True, 18., 2., -.01, -.12),
  (False, False, 14., 2., -.01, -.12),
  (False, False, 18., .2, -.01, -.12),
  (False, False, 18., 2., -.03, -.12),
  (False, False, 18., 2., -.02, -.12),
  (False, False, 18., 2., -.01, -.06),
  (False, False, 18., 2., .01, 0.),
])
def test_coast_taper_limits(stopping, lead, speed, gap, target, expected):
  from opendbc.car.toyota.prius_longitudinal import limit_no_lead_cruise_sign_flip
  assert limit_no_lead_cruise_sign_flip(-.12, target, stopping, speed, speed + gap, lead, taper=True) == pytest.approx(expected)


@pytest.mark.parametrize("active, pitch", [(False, -.025), (True, -.08)])
def test_coast_taper_requires_active_nonbraking_control(active, pitch):
  cp, controller, command, state = setup_cruise_hold(CAR.LEXUS_RX_TSS2, enabled=False)
  command.longActive = active
  command.actuators.longControlState = structs.CarControl.Actuators.LongControlState.pid
  command.actuators.accel = -.01
  state.out.standstill = state.out.cruiseState.standstill = False
  state.out.vEgo = 18.
  state.out.cruiseState.speed = 20.
  command.orientationNED = [0., pitch, 0.]
  for _ in range(20):
    msg = tick_acc(cp, controller, command, state)
  assert msg['PERMIT_BRAKING']
  assert msg['ACCEL_CMD'] == 0.
