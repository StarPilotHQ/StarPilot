# Route 9e (handoff 0.54/0.55), closed loop: the real CarController with volvo_c1.h validating every frame (test_c1_long's
# takeover bench).
import pytest
from types import SimpleNamespace

from opendbc.car.volvo.values import CarControllerParams
from opendbc.car.volvo.tests.test_c1_long import (ECM3_ENG, FSM0_ACTIVE, PID, STOPPING, Tko, lib, logs_of, press_gas_files,
                                                  tko_93, tko_95_launching, tko_to_hold)

CCP = CarControllerParams
FSM0_TRACKING = FSM0_ACTIVE[:7] + bytes([FSM0_ACTIVE[7] | 0x01])  # the camera with a target: 0x30 byte 7 8f, not 8e


@pytest.fixture
def takeover_flags(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  flags = (CCP.C1_OP_STOP_BRAKE_FLAG, CCP.C1_OP_FULLSTOP_FLAG, CCP.C1_OP_BRAKE_FLAG, CCP.C1_OP_TAKEOVER_FLAG)
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in flags)


def camera_cancels(tko, since):
  return sum(1 for s in tko.sent[since:] for _, d, b in s if b == 2 and d[7] == 0x10)


def templates(tko):
  for _ in range(100):
    tko.step(v=30.)  # the camera active: the takeover's templates
  assert tko.drive.cc.c1_tpl_160s.keys() == {0x00, 0x80}


STOP = dict(v=6., accel=-1.5, stop_braking=True, stop_decel=1.5)  # OP's stop below C1_SCOPED_ENTER_SPEED


def test_solo_stop_waits_out_a_lead_gap(takeover_flags, monkeypatch):
  # route 9e at 450.66: a lead turning left dropped leadVisible for 108 ms at 24.7 km/h inside an e2e stop; OP's solo stop and
  # the takeover's camera Cancel started in that gap. A gap shorter than C1_SOLO_NO_LEAD_FRAMES starts nothing
  logs = logs_of(monkeypatch)
  tko = Tko()
  cc = tko.drive.cc
  templates(tko)
  for _ in range(100):
    tko.step(lead=True, **STOP)
  start = len(tko.sent)
  for _ in range(11):  # 9e: 108 ms
    tko.step(lead=False, **STOP)
  for _ in range(50):
    tko.step(lead=True, **STOP)
  assert cc.c1_fs_stage == 0 and not cc.c1_tko_scoped
  assert camera_cancels(tko, start) == 0
  assert not any("0->1" in m or "tko start" in m for m in logs), logs
  assert lib.get_controls_allowed()


def test_solo_stop_starts_after_half_a_second_without_a_lead(takeover_flags, monkeypatch):
  # the lead gone for good (9e at 415.52's stop sign had none): OP's solo stop and the takeover start once it has been gone
  # C1_SOLO_NO_LEAD_FRAMES, not before
  logs = logs_of(monkeypatch)
  tko = Tko()
  cc = tko.drive.cc
  templates(tko)
  for _ in range(100):
    tko.step(lead=True, **STOP)
  for _ in range(CCP.C1_SOLO_NO_LEAD_FRAMES - 5):
    tko.step(lead=False, **STOP)
  assert cc.c1_fs_stage == 0 and not cc.c1_tko_scoped
  start = len(tko.sent)
  for _ in range(20):
    tko.step(lead=False, **STOP)
  assert cc.c1_fs_stage >= 1 and cc.c1_tko_scoped
  assert camera_cancels(tko, start) > 0  # cancelled for the camera only
  assert any("volvo_c1_tko start" in m for m in logs), logs
  assert lib.get_controls_allowed()


def test_no_lead_at_all_starts_at_once(takeover_flags):
  # a drive that never had a lead (the bench's tko_to_hold, routes 99/9c's solo stops): no extra wait
  tko = Tko()
  cc = tko.drive.cc
  templates(tko)
  for _ in range(5):
    tko.step(**STOP)
  assert cc.c1_fs_stage >= 1 and cc.c1_tko_scoped


def test_takeover_waits_while_the_camera_tracks_a_target(takeover_flags, monkeypatch):
  # route 9e at 450.66: the camera still tracked the turning car (0x30 8f) when OP cancelled it to standby, and the ECM dropped
  # ACC 1.2 s later. With 8f OP's stop runs on with the camera active; the takeover waits, then starts once the camera has no
  # target (8e)
  logs = logs_of(monkeypatch)
  tko = Tko(active_fsm0=FSM0_TRACKING)
  cc = tko.drive.cc
  templates(tko)
  start = len(tko.sent)
  for _ in range(100):
    tko.step(**STOP)
  assert cc.c1_fs_stage >= 1 and not cc.c1_tko_scoped
  assert camera_cancels(tko, start) == 0
  assert sum("volvo_c1_tko_gate waits" in m and "8f" in m for m in logs) == 1, logs  # once per stop
  assert lib.get_controls_allowed()
  tko.active_fsm0 = FSM0_ACTIVE  # the target gone: 8e
  start = len(tko.sent)
  for _ in range(20):
    tko.step(**STOP)
  assert cc.c1_tko_scoped and camera_cancels(tko, start) > 0
  assert any("volvo_c1_tko start" in m and "the gate had waited" in m for m in logs), logs
  assert lib.get_controls_allowed()


def test_a_lead_later_in_the_stop_still_takes_over(takeover_flags, monkeypatch):
  # route 9a at 115.2 / 192.97: the stop started without a lead above 25 km/h, a vision-only lead showed up < 0.5 s before
  # 25 km/h with the camera at 8e; the takeover held 24 s and launched fine. Only the stop's start is debounced
  logs = logs_of(monkeypatch)
  tko = Tko()
  cc = tko.drive.cc
  templates(tko)
  for _ in range(20):
    tko.step(v=8., accel=-1.5, stop_braking=True, stop_decel=1.5)  # 28.8 km/h: the solo stop, no takeover yet
  assert cc.c1_fs_stage >= 1 and not cc.c1_tko_scoped
  for i in range(130):  # ~-1 m/s^2 down through 25 km/h (the panda's byte 5 floor follows its own max speed); the lead from 26 km/h
    v = 8. - i * 0.01
    tko.step(v=v, accel=-1.5, stop_braking=True, stop_decel=1.5, lead=v < 7.3)
    if v < CCP.C1_SCOPED_ENTER_SPEED - 0.2:
      break
  for _ in range(5):
    tko.step(lead=True, v=v, accel=-1.5, stop_braking=True, stop_decel=1.5)
  assert cc.c1_tko_scoped
  assert any("lead during the stop" in m for m in logs), logs
  assert lib.get_controls_allowed()


def launch_from_a_stop_sign(tko):
  """Route 9e at 422.5: the driver's Resume in OP's takeover hold at a stop sign the planner still stops for."""
  tko_95_launching(tko)
  for i in range(140):  # 0 -> 5 km/h, the planner still stopping at -2.0 (9e: -2.01)
    tko.step(cam="standby", v=min(0.1 + i * 0.01, 1.3), accel=-2.0, stop_braking=True, long_state=STOPPING)


def test_launch_mark_through_the_stop_sign_launch(takeover_flags, monkeypatch):
  # route 9e at 424.42: selfdrived's stop handoff read the launch (stopBraking, -2.01, the car not slowing at 2-15 km/h) as a
  # stalled stop: BRAKE!. The car side marks the launch (C1_LAUNCH_FILE) until the stop it left is behind
  logs = logs_of(monkeypatch)
  files = press_gas_files(monkeypatch)
  tko = tko_93()
  cc = tko.drive.cc
  launch_from_a_stop_sign(tko)
  assert cc.c1_launch_mark and (CCP.C1_LAUNCH_FILE, True) in files
  for i in range(150):  # 9e: on to 7.5 km/h, the planner still stopping (the launch itself ends at 5 km/h)
    tko.step(cam="standby", v=min(1.3 + i * 0.01, 2.1), accel=-2.0, stop_braking=True, long_state=STOPPING)
  assert cc.c1_launch_mark and cc.c1_tko_launch_frame is None, [m for m in logs if 'launch' in m or 'tko' in m]
  assert sum(1 for p, on in files if p == CCP.C1_LAUNCH_FILE) == 1
  tko.step(cam="standby", v=2.1, accel=-2.0, stop_braking=False, long_state=STOPPING)  # a one-frame blip of the stop signal
  tko.step(cam="standby", v=2.1, accel=-2.0, stop_braking=True, long_state=STOPPING)  # ...doesn't end it
  assert cc.c1_launch_mark
  for _ in range(CCP.C1_LAUNCH_MARK_LEFT_FRAMES - 1):  # the planner leaves the stop sign (9e: 425.4)
    tko.step(cam="standby", v=2.1, accel=0.3, long_state=PID)
  assert cc.c1_launch_mark
  tko.step(cam="standby", v=2.1, accel=0.3, long_state=PID)
  assert not cc.c1_launch_mark and files[-1] == (CCP.C1_LAUNCH_FILE, False)
  assert any("volvo_c1_launch_mark end (the planner left the stop)" in m for m in logs), logs
  assert lib.get_controls_allowed()


@pytest.mark.parametrize("kwargs, why", [
  (dict(v=4.3, accel=-2.0, stop_braking=True, long_state=STOPPING), "speed"),  # 15.5 km/h: past the handoff's band
  (dict(v=2.0, accel=-2.0, stop_braking=True, long_state=STOPPING, gas=True, strict=False), "the takeover ended"),  # 9e: the gas
  (dict(v=2.0, accel=-2.0, stop_braking=True, long_state=STOPPING, brake=True, strict=False), "the takeover ended"),
])
def test_launch_mark_ends(takeover_flags, monkeypatch, kwargs, why):
  logs = logs_of(monkeypatch)
  tko = tko_93()
  cc = tko.drive.cc
  launch_from_a_stop_sign(tko)
  assert cc.c1_launch_mark
  tko.step(cam="standby", **kwargs)
  assert not cc.c1_launch_mark
  assert any(f"volvo_c1_launch_mark end ({why})" in m for m in logs), logs


def test_launch_mark_ends_with_a_new_stop(takeover_flags, monkeypatch):
  # the next stop (or a re-hold) is a real one: its stall check is back
  logs = logs_of(monkeypatch)
  tko = tko_93()
  cc = tko.drive.cc
  launch_from_a_stop_sign(tko)
  assert cc.c1_launch_mark
  cc._c1_fs_go(3, SimpleNamespace(out=SimpleNamespace(vEgo=0.)), "re-held")  # as _c1_tko_launch's re-hold
  assert not cc.c1_launch_mark
  assert any("volvo_c1_launch_mark end (a new stop)" in m for m in logs), logs


def test_no_launch_mark_without_a_launch(takeover_flags, monkeypatch):
  # a plain takeover stop and hold, no Resume: never marked
  files = press_gas_files(monkeypatch)
  tko = Tko()
  tko_to_hold(tko)
  for _ in range(100):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG, hold=True, accel=-0.4, stop_braking=True)
  assert not tko.drive.cc.c1_launch_mark
  assert not any(p == CCP.C1_LAUNCH_FILE for p, _ in files)


# Route a5 (handoff 0.71.2/0.72): the takeover-end-reason mislabel. At 441.30/499.10 the ECM dropped ACC itself at ~16 km/h on
# a solo no-lead takeover (0x145 byte 7 ff->fe); OP's own braking had already raised 0x1B0 BrakePress0 above the ~75-100
# BrakePedalActive threshold, so brakePressed tripped ~4 ms later with the brake light OFF the whole time. The end reason must
# name the ECM drop, not "brake" (it was no pedal). A genuine pedal lights 0x0F5 and still logs "brake".
ECM3_TKO_DROPPED = bytes.fromhex("a11068fc8dea51fe")  # 0x145 byte 7 fe: engaged bits (1-0) cleared, main on (byte 0 a1)


def tko_to_moving_standby(tko):
  """A solo takeover that has gone to standby while still moving (route a5: ~16-22 km/h, camera standby, ECM engaged, braking)."""
  cc = tko.drive.cc
  for _ in range(100):
    tko.step(v=30.)  # the camera active: the templates
  for _ in range(40):
    tko.step(v=6., accel=-1.5, stop_braking=True, stop_decel=1.5)  # OP's stop below 25 km/h: stage >=1, camera still active
  assert cc.c1_fs_stage >= 1 and cc.c1_tko_scoped
  for _ in range(20):
    tko.step(cam="standby", v=6., accel=-1.5, stop_braking=True, stop_decel=1.5)  # the camera cancelled to standby
  assert cc.c1_tko_standby and lib.get_controls_allowed()


def test_tko_end_reason_ecm_self_drop_not_mislabelled_brake(takeover_flags, monkeypatch):
  logs = logs_of(monkeypatch)
  tko = Tko()
  cc = tko.drive.cc
  tko_to_moving_standby(tko)
  # the ECM drops ACC (byte 7 fe) while OP is braking; brakePressed trips off OP's own pressure, brake light OFF (route a5).
  # strict=False: once the ECM drops ACC the panda drops the controls, so OP's long tx on this frame is refused (route a5:
  # longActive fell 14 ms after the drop) - the expected safetyTxBlocked, not a safety failure.
  tko.step(cam="standby", v=4., accel=-1.5, stop_braking=True, stop_decel=1.5, ecm3=ECM3_TKO_DROPPED, brake=True,
           brake_light=False, strict=False)
  assert not cc.c1_tko_scoped  # the takeover still ends (same frame as before)
  assert any("volvo_c1_tko end (the ECM dropped ACC)" in m for m in logs), logs
  assert not any("volvo_c1_tko end (brake)" in m for m in logs), logs


def test_tko_end_reason_real_driver_brake_still_brake(takeover_flags, monkeypatch):
  # a genuine pedal lights 0x0F5 (routes 269/391); the ECM stays engaged this frame -> it is correctly a "brake" end
  logs = logs_of(monkeypatch)
  tko = Tko()
  cc = tko.drive.cc
  tko_to_moving_standby(tko)
  tko.step(cam="standby", v=4., accel=-1.5, stop_braking=True, stop_decel=1.5, ecm3=ECM3_ENG, brake=True, brake_light=True)
  assert not cc.c1_tko_scoped
  assert any("volvo_c1_tko end (brake)" in m for m in logs), logs
  assert not any("volvo_c1_tko end (the ECM dropped ACC)" in m for m in logs), logs


def test_target_acquired_during_camera_cancel_stops_retries(takeover_flags):
  tko = Tko()
  templates(tko)
  for _ in range(100):
    tko.step(**STOP)
    if camera_cancels(tko, 0):
      break
  assert camera_cancels(tko, 0)
  tko.active_fsm0 = FSM0_TRACKING
  start = len(tko.sent)
  for _ in range(CCP.C1_TKO_CANCEL_RETRY_FRAMES + 1):
    tko.step(**STOP)
  assert not tko.drive.cc.c1_tko_scoped
  assert camera_cancels(tko, start) == 0
