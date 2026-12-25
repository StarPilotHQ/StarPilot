# Routes 9c/9d (handoff 0.51/0.52), closed loop: the real CarController with volvo_c1.h validating every frame (test_c1_long's
# takeover bench).
import pytest

from opendbc.car import DT_CTRL
from opendbc.car.volvo.values import CarControllerParams
from opendbc.car.volvo.tests.test_c1_long import ECM3_ENG, ECM3_ENG_HOLD, Tko, lib, logs_of, tko_to_hold

CCP = CarControllerParams


@pytest.fixture
def takeover_flags(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  flags = (CCP.C1_OP_STOP_BRAKE_FLAG, CCP.C1_OP_FULLSTOP_FLAG, CCP.C1_OP_BRAKE_FLAG, CCP.C1_OP_TAKEOVER_FLAG)
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in flags)


def tko_settled_hold(tko):
  """OP's own takeover hold, the ECM in its b9 hold long enough for OP's Resume (route 99 L2 gate), no stop signal."""
  tko_to_hold(tko)
  for _ in range(CCP.C1_TKO_ECM_HOLD_MIN_FRAMES + 20):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)


def pressed(tko, bus):
  return sum(1 for _, d, b in tko.drive.cancels if b == bus and d[7] & 0x20)


def test_takeover_op_resume_is_a_full_burst(takeover_flags, op_resume_is_green):
  # route 9c at 487.717: the green light's Resume in OP's takeover hold went out as 1 frame per bus (the burst's first frame
  # set c1_tko_go_frame, which _c1_tko_resume_ready then refused), and the ECM kept its hold. The driver's 10-frame press
  # and 9d's 30-frame stock-hold burst were both accepted
  tko = Tko()
  tko_settled_hold(tko)
  car, cam = 0, 0
  for _ in range(60):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, cruise_resume=True)
    car += pressed(tko, 0)
    cam += pressed(tko, 2)
  assert car == CCP.C1_RESUME_HOLD_FRAMES and cam >= CCP.C1_RESUME_HOLD_FRAMES, (car, cam)  # every frame passed the panda
  assert tko.drive.cc.c1_tko_go_frame is not None and lib.get_controls_allowed()


def test_takeover_op_resume_burst_stops_when_the_ecm_lets_go(takeover_flags, op_resume_is_green):
  # the ECM taking the press (b9 -> a1, 9d: +0.20 s) ends the burst: the panda allows OP's Resume only in the ECM's hold
  tko = Tko()
  tko_settled_hold(tko)
  car = 0
  for i in range(40):
    ecm3 = ECM3_ENG_HOLD if i < 10 else ECM3_ENG
    tko.step(cam="standby", v=0., ecm3=ecm3, hold=True, accel=-0.4, cruise_resume=True)
    car += pressed(tko, 0)
  assert 0 < car <= 11, car


def test_takeover_op_resume_burst_stops_on_the_brake(takeover_flags, op_resume_is_green):
  tko = Tko()
  tko_settled_hold(tko)
  car = 0
  for i in range(40):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, cruise_resume=True, brake=i >= 10,
             strict=False)
    car += pressed(tko, 0)
  assert 0 < car <= 10, car


def test_takeover_op_resume_one_burst_per_press_window(takeover_flags, op_resume_is_green):
  # still one burst: the ECM keeping its hold (C1_TKO_RELEASE_MAX_FRAMES) doesn't start a second one inside the rearm time
  tko = Tko()
  tko_settled_hold(tko)
  car = 0
  for _ in range(CCP.C1_RESUME_REARM_FRAMES - 10):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, cruise_resume=True)
    car += pressed(tko, 0)
  assert car == CCP.C1_RESUME_HOLD_FRAMES, car


def test_stop_latch_never_arms_at_a_standstill(takeover_flags, monkeypatch):
  # route 9c at 487.47: the green cleared the stop signal in OP's hold and the "dropped mid-stop" latch armed at -0.0 km/h,
  # keeping OP's stop on (up to C1_OP_STOP_LATCH_FRAMES) into the green. The latch is for a dropout while still rolling
  logs = logs_of(monkeypatch)
  tko = Tko()
  cc = tko.drive.cc
  tko_to_hold(tko)  # stopped and held with the stop signal on
  for _ in range(100):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, stop_braking=False)
  assert cc.c1_ob_latch_frame is None and not cc.c1_ob_stop
  assert not any("stop latched" in m for m in logs), [m for m in logs if "latch" in m]


def test_stop_latch_still_arms_while_rolling(takeover_flags, monkeypatch):
  # route 83 at 515.3 s (the latch's reason): the signal dropping at 21 km/h mid-stop still latches
  logs = logs_of(monkeypatch)
  tko = Tko()
  cc = tko.drive.cc
  for _ in range(100):
    tko.step(v=30.)
  for _ in range(40):
    tko.step(v=6., accel=-1.5, stop_braking=True, stop_decel=1.5)
  assert cc.c1_ob_active and cc.c1_ob_stop
  tko.step(v=5.9, accel=-1.5, stop_braking=False)
  assert cc.c1_ob_latch_frame is not None and cc.c1_ob_stop
  assert sum("stop latched at 21.2 km/h" in m for m in logs) == 1, [m for m in logs if "latch" in m]
  assert CCP.C1_OP_STOP_LATCH_MIN_SPEED * 3.6 <= 1.0 and CCP.C1_OP_STOP_LATCH_FRAMES * DT_CTRL == 6.
