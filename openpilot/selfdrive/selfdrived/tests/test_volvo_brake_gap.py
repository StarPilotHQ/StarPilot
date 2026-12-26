import pytest

from openpilot.selfdrive.selfdrived.volvo_brake_gap import BrakeGapWarning, HOLD_S, STOP_HANDOFF_HOLD_S, StopHandoffAlert, stopping_decel

DT = 0.01
# route 00000016 at 126 s: 40 km/h, OP wants -0.94 but only its -0.48 coast goes out, stopped car 58 m ahead
RED_LIGHT = {'long_active': True, 'v_ego': 11.1, 'desired_accel': -0.94, 'output_accel': -0.48, 'lead_present': True, 'd_rel': 58., 'v_rel': -11.1}


def run(seconds: float, **frame) -> bool:
  warning = BrakeGapWarning()
  fired = False
  for i in range(round(seconds / DT)):
    fired = warning.update(i * DT, **frame)
  return fired


def test_stopping_decel():
  assert stopping_decel(58., -11.1) == pytest.approx(11.1 ** 2 / (2 * 54.))
  assert stopping_decel(20., 0.) == 0. and stopping_decel(20., 2.) == 0.
  assert stopping_decel(3., -2.) == pytest.approx(4.)  # inside the standoff: 0.5 m floor


def test_fires_approaching_stopped_car_after_hold():
  assert not run(HOLD_S - 0.05, **RED_LIGHT)
  assert run(HOLD_S + 0.05, **RED_LIGHT)


@pytest.mark.parametrize("change", [
  {'long_active': False},
  {'v_ego': 2.0},  # walking pace
  {'output_accel': -0.68, 'desired_accel': -1.46},  # OP braking off: the camera's early braking (route 13 at 157.7 s)
  {'output_accel': -2.0, 'op_braking': True},  # the camera is braking: its own request went out
  {'desired_accel': -1.2, 'output_accel': -1.25, 'op_braking': True},  # OP's own braking already gives what it wants
  {'desired_accel': -0.6},  # OP only wants gentle coasting
  {'lead_present': False},
  {'v_rel': 0.5},  # lead pulling away
  {'d_rel': 25., 'v_rel': -2.0},  # closing slowly: coasting is enough (route 16 at 304-309 s)
])
def test_quiet(change):
  assert not run(2.0, **{**RED_LIGHT, **change})


def test_fires_when_op_braking_is_not_enough():
  # step 2b: OP brakes at its ~-1.0 limit (request -1.25) but wants -2.0 with a stopped car close ahead
  assert run(HOLD_S + 0.05, **{**RED_LIGHT, 'desired_accel': -2.0, 'output_accel': -1.25, 'd_rel': 35., 'op_braking': True})


def test_restarts_hold_when_condition_breaks():
  warning = BrakeGapWarning()
  t = 0.
  for _ in range(20):
    assert not warning.update(t, **RED_LIGHT)
    t += DT
  assert not warning.update(t, **{**RED_LIGHT, 'output_accel': -1.5})
  for _ in range(round(HOLD_S / DT) - 1):
    t += DT
    assert not warning.update(t, **RED_LIGHT)


# route 0000002e at 190.4 s: OP braked for a stop sign down to 10.5 km/h and still wanted -1.85; its Cancel was ignored
STOP_HANDOFF = {'long_active': True, 'v_ego': 10.5 / 3.6, 'desired_accel': -1.85, 'stop_braking': True}


def run_handoff(seconds: float, **frame) -> bool:
  alert = StopHandoffAlert()
  fired = False
  for i in range(round(seconds / DT)):
    fired = alert.update(i * DT, **frame)
  return fired


def test_brake_alert_at_the_stop_handoff():
  assert not run_handoff(STOP_HANDOFF_HOLD_S - 0.05, **STOP_HANDOFF)
  assert run_handoff(STOP_HANDOFF_HOLD_S + 0.05, **STOP_HANDOFF)


@pytest.mark.parametrize("change", [
  {'stop_braking': False},  # slowing for a lead or a limit: the camera's stop, or no stop at all
  {'v_ego': 20 / 3.6},  # above 15 km/h OP still brakes for the stop itself
  {'v_ego': 1 / 3.6},  # stopped
  {'desired_accel': -0.2},  # OP doesn't really want to stop
  {'long_active': False},  # ACC off: the driver has it
])
def test_no_brake_alert(change):
  assert not run_handoff(2.0, **{**STOP_HANDOFF, **change})


def test_full_stop_alerts_only_when_the_stop_stalls():
  # route 0000003f at 161.6 s: with OP full stop on, OP finishes the stop; the alert waits for a stall (not slowing)
  assert not run_handoff(3.0, **STOP_HANDOFF, full_stop=True, a_ego=-1.5)
  assert not run_handoff(0.9, **STOP_HANDOFF, full_stop=True, a_ego=0.)
  assert run_handoff(1.1, **STOP_HANDOFF, full_stop=True, a_ego=0.)  # at 162-167 s it crawled at 8.5 km/h


def run_stop(frames, **frame):
  alert, fired = StopHandoffAlert(), []
  for i, f in enumerate(frames):
    fired.append(alert.update(i * DT, **{**STOP_HANDOFF, 'v_ego': 0., 'full_stop': True, **frame, **f}))
  return fired


def test_full_stop_holds_without_the_alert():
  # C2: stopped and held, openpilot engaged: no BRAKE (the stop signal may end while held)
  frames = [{}] * 60 + [{'brake_hold': True}] * 1000 + [{'brake_hold': True, 'stop_braking': False}] * 500
  assert not any(run_stop(frames))


def test_full_stop_alerts_when_the_hold_goes():
  assert run_stop([{}] * 60 + [{'brake_hold': True}] * 100 + [{'stop_braking': False}])[-1]


def test_full_stop_alerts_when_no_hold_comes():
  fired = run_stop([{}] * 250)
  assert not fired[190] and fired[210]


def test_no_alert_when_the_driver_goes():
  assert not any(run_stop([{}] * 60 + [{'brake_hold': True}] * 100 + [{'long_active': False}] * 50))


def test_full_stop_handoff_alerts_at_the_standstill():
  # without the hold (C1_FULLSTOP_HOLD off) OP cancels at the standstill: hold the brake at once
  assert run_handoff(0.05, **{**STOP_HANDOFF, 'v_ego': 0.}, full_stop=True, full_stop_hold=False)


def test_hold_brake_alert_only_when_stopped():
  from openpilot.selfdrive.selfdrived.volvo_brake_gap import hold_brake_alert
  assert hold_brake_alert(0., True)  # stopped at the line: "Hold the Brake"
  assert not hold_brake_alert(10 / 3.6, True)  # still rolling: BRAKE!
  assert not hold_brake_alert(0., False)


def test_tap_brake_alert_follows_the_car_sides_file(tmp_path):
  from openpilot.selfdrive.selfdrived.volvo_brake_gap import TAP_BRAKE_MAX_AGE_S, TapBrakeAlert
  path = tmp_path / "volvo_c1_tap_brake"
  alert = TapBrakeAlert(str(path))
  assert not alert.active(100.)  # no file: no alert
  path.write_text("100.000")  # the car side's start, CLOCK_MONOTONIC
  assert alert.active(100.) and alert.active(100. + TAP_BRAKE_MAX_AGE_S - 0.1)
  assert alert.active(99.9996)  # read back within the same ms: the rounded start may lead `now`
  assert not alert.active(100. + TAP_BRAKE_MAX_AGE_S + 0.1)  # a stale file (a crashed card) never shows it
  path.write_text("")
  assert not alert.active(100.)  # half-written
  path.unlink()
  assert not alert.active(100.)


# Route 7f at 447-471 s: a stock hold (Set at 0 with the brake: engaged at a standstill, the planner's stop signal on) showed
# "Hold the Brake / OP stopped at the line" all hold. Only OP's own stop (the car side's C1_OP_STOP_FILE) hands over
def test_no_hold_brake_in_a_stock_hold():
  stock = {**STOP_HANDOFF, 'v_ego': 0.}
  assert not run_handoff(3.0, **stock, full_stop=True, full_stop_hold=False, op_stop=False)
  assert run_handoff(0.05, **stock, full_stop=True, full_stop_hold=False, op_stop=True)  # route 7f at 289.1: OP's stop
  assert not any(run_stop([{}] * 300 + [{'brake_hold': False}] * 100, op_stop=False))  # C2's rules too


def test_hands_free_hold_mirrors_the_car_side():
  from openpilot.selfdrive.selfdrived.volvo_brake_gap import hands_free_hold
  # the hold file always brings the early Cancel on the car side: OP stops, hands back, the driver holds the brake (the
  # route 7f stop-sign cue). A plain read of the file as "OP holds" would have dropped that cue
  assert not hands_free_hold(False, True, False) and not hands_free_hold(False, True, True)
  assert hands_free_hold(True, False, False)  # C1_FULLSTOP_HOLD without the early Cancel: C2
  assert not hands_free_hold(True, False, True) and not hands_free_hold(False, False, False)


def test_driver_going_clears_the_hold_brake_tail():
  from openpilot.selfdrive.selfdrived.volvo_brake_gap import driver_going
  assert driver_going(0., True)  # the gas (route 7f at 468.1 s: 3 s more, to 20 km/h)
  assert driver_going(0.35, False)
  assert not driver_going(0.2, False) and not driver_going(0., False)


def test_alert_files_age_by_their_own_limit(tmp_path):
  from openpilot.selfdrive.selfdrived.volvo_brake_gap import OP_STOP_MAX_AGE_S, PRESS_GAS_MAX_AGE_S, TapBrakeAlert
  path = tmp_path / "volvo_c1_press_gas"
  path.write_text("100.000")
  press_gas = TapBrakeAlert(str(path), PRESS_GAS_MAX_AGE_S)
  assert press_gas.active(104.5) and not press_gas.active(100. + PRESS_GAS_MAX_AGE_S + 0.1)
  op_stop = TapBrakeAlert(str(path), OP_STOP_MAX_AGE_S)
  assert op_stop.active(300.) and not op_stop.active(100. + OP_STOP_MAX_AGE_S + 1.)  # a hold lasts up to 195 s


def test_cam_cancel_alert_follows_the_car_sides_file(tmp_path):
  # handoff 0.46: the camera's own ACC cancel while rolling; the car side ends it at C1_CAM_CANCEL_MAX_FRAMES (4 s), a file
  # older than CAM_CANCEL_MAX_AGE_S is a crashed card's
  from opendbc.car import DT_CTRL
  from opendbc.car.volvo.values import CarControllerParams
  from openpilot.selfdrive.selfdrived.volvo_brake_gap import (CAM_CANCEL_EVENT_TYPE, CAM_CANCEL_MAX_AGE_S, PRESS_GAS_EVENT_TYPE,
                                                              TAP_BRAKE_EVENT_TYPE, TapBrakeAlert)
  assert CAM_CANCEL_EVENT_TYPE == 'volvoCamCancel' and CAM_CANCEL_EVENT_TYPE not in (TAP_BRAKE_EVENT_TYPE, PRESS_GAS_EVENT_TYPE)
  assert CarControllerParams.C1_CAM_CANCEL_MAX_FRAMES * DT_CTRL < CAM_CANCEL_MAX_AGE_S
  assert CarControllerParams.C1_CAM_CANCEL_ALERT_FILE.startswith("/dev/shm/")
  path = tmp_path / "volvo_c1_cam_cancel"
  alert = TapBrakeAlert(str(path), CAM_CANCEL_MAX_AGE_S)
  assert not alert.active(100.)
  path.write_text("100.000")
  assert alert.active(100.) and alert.active(100. + CAM_CANCEL_MAX_AGE_S - 0.1)
  assert not alert.active(100. + CAM_CANCEL_MAX_AGE_S + 0.1)


# route 9e at 422.5-425.4 (handoff 0.54 D): the driver's Resume launched OP's takeover off a stop sign the planner still stopped
# for (stopBraking, stopping at -2.01); the stall check fired BRAKE! at 424.42, 1.0 s after 2 km/h
STOP_SIGN_LAUNCH = {'long_active': True, 'desired_accel': -2.01, 'stop_braking': True, 'full_stop': True, 'a_ego': 1.0,
                    'op_stop': False}


def run_launch(launch: bool) -> list[bool]:
  alert, fired = StopHandoffAlert(), []
  for i in range(300):  # 0 -> 7.5 km/h over 3 s, as 9e
    fired.append(alert.update(i * DT, v_ego=min(i * DT * 0.7, 7.5 / 3.6), launch=launch, **STOP_SIGN_LAUNCH))
  return fired


def test_stop_sign_launch_fired_brake_before():
  fired = run_launch(False)
  assert any(fired)  # 9e's false alert, reproduced


def test_no_brake_alert_in_the_takeovers_launch():
  assert not any(run_launch(True))


def test_launch_doesnt_hide_a_real_stall():
  # without the car side's launch file (a stop OP is still making, any stop after the launch) the stall check is as before
  assert run_handoff(1.1, **STOP_HANDOFF, full_stop=True, a_ego=0., launch=False)
  assert not run_handoff(1.1, **STOP_HANDOFF, full_stop=True, a_ego=0., launch=True)


def test_launch_leaves_the_standstill_handoff():
  # OP's own standstill (op_stop, no hold): "hold the brake" still fires with the launch file
  assert run_handoff(0.05, **{**STOP_HANDOFF, 'v_ego': 0.}, full_stop=True, full_stop_hold=False, launch=True)
  assert run_stop([{}] * 60 + [{'brake_hold': True}] * 100 + [{'stop_braking': False}], launch=True)[-1]


def test_launch_alert_follows_the_car_sides_file(tmp_path):
  from opendbc.car import DT_CTRL
  from opendbc.car.volvo.values import CarControllerParams
  from openpilot.selfdrive.selfdrived.volvo_brake_gap import LAUNCH_MAX_AGE_S, TapBrakeAlert
  assert CarControllerParams.C1_LAUNCH_FILE.startswith("/dev/shm/")
  assert CarControllerParams.C1_LAUNCH_MARK_MAX_FRAMES * DT_CTRL <= LAUNCH_MAX_AGE_S
  path = tmp_path / "volvo_c1_launch"
  launch = TapBrakeAlert(str(path), LAUNCH_MAX_AGE_S)
  assert not launch.active(100.)
  path.write_text("100.000")
  assert launch.active(100. + LAUNCH_MAX_AGE_S - 0.1) and not launch.active(100. + LAUNCH_MAX_AGE_S + 0.1)


# The stock standstill hold's own limit (handoff 0.69 C / 0.70): route a4's 657.86 s hold let go by itself at 909.25 s
def run_hold(seconds, hold=True, standstill=True, step=0.01):
  from openpilot.selfdrive.selfdrived.volvo_brake_gap import HoldTimeoutAlert
  alert, levels = HoldTimeoutAlert(), []
  for i in range(int(round(seconds / step))):
    levels.append(alert.update(i * step, hold, standstill))
  return alert, levels


def test_hold_timeout_warns_at_200_s_and_escalates_at_235_s():
  from openpilot.selfdrive.selfdrived.volvo_brake_gap import HOLD_TIMEOUT_CRITICAL_S, HOLD_TIMEOUT_WARN_S
  assert (HOLD_TIMEOUT_WARN_S, HOLD_TIMEOUT_CRITICAL_S) == (200.0, 235.0)
  _, levels = run_hold(251.4)  # a4: the whole hold until the car let go
  first_warn, first_critical = levels.index(1) * 0.01, levels.index(2) * 0.01
  assert abs(first_warn - 200.0) < 0.02 and abs(first_critical - 235.0) < 0.02
  assert set(levels[:19_990]) == {0} and levels[-1] == 2


def test_hold_timeout_resets_when_the_hold_ends_or_the_car_moves():
  alert, _ = run_hold(220.)
  assert alert.update(220.01, False, True) == 0  # a brake tap, the gas, the shift: the hold is gone
  assert alert.update(220.02, True, True) == 0  # a new hold counts from zero
  assert alert.update(420.05, True, True) == 1
  assert alert.update(420.06, True, False) == 0  # rolling


def test_hold_timeout_never_without_a_hold():
  _, levels = run_hold(300., hold=False)
  assert set(levels) == {0}
