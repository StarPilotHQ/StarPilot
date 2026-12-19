"""BogPilot's guided pedal calibration screens on the port's capture params: state -> screen, no window needed."""
from types import SimpleNamespace

import pytest

from opendbc.car.structs import car
from openpilot.common.params import Params
from openpilot.starpilot.car.tesla.pedal_capture import ARMED, STATUS
from openpilot.starpilot.ui import preap_pedal_cal as cal

GEAR = car.CarState.GearShifter


class Clock:
  def __init__(self):
    self.t = 100.0

  def __call__(self):
    return self.t


@pytest.fixture
def saved(tmp_path):
  params = Params(str(tmp_path))
  params.put("TeslaPreAPPedalSeenNow", 2, block=True)
  return params


def capture_status(params, stage, message=""):
  params.put(STATUS, {"version": 1, "stage": stage, "message": message}, block=True)


def save_calibration(params, factor=1.04, zero=4.8):
  for key, value in (("NAPPedalCalibDone", True), ("NAPPedalCalibFactor", factor), ("NAPPedalCalibZero", zero)):
    params.put(key, value, block=True)


def session(params, clock, moving=False, started=True):
  flags = SimpleNamespace(moving=moving, started=started)
  s = cal.PedalCalSession(params, started=lambda: flags.started, moving=lambda: flags.moving, monotonic=clock)
  return s, flags


def test_intro_has_bogpilots_text_with_the_slow_press_rule():
  html = cal.intro_html()
  assert html.startswith("<h2>Calibrate Comma Pedal</h2>") and "BogPilot" not in html
  assert "Press the accelerator pedal fully once, slowly, all the way down, then let go" in html
  assert "90 seconds" in html and cal.INTRO_BUTTONS == ("Start", "Cancel")


def test_status_text_follows_bogpilot(saved):
  assert cal.status_text(cal.read_snapshot(saved, started=False)) == "Not detected"
  assert cal.status_text(cal.read_snapshot(saved, started=True)) == "Needs calibration"
  capture_status(saved, "failed", "The accelerator was pressed too quickly.")
  assert cal.status_text(cal.read_snapshot(saved, started=True)) == "Needs calibration (last try failed)"
  save_calibration(saved)
  assert cal.status_text(cal.read_snapshot(saved, started=True)) == "Calibrated"
  assert cal.status_text(cal.read_snapshot(saved, started=False)) == "Not detected (calibrated)"
  saved.put("NAPPedalCalibFactor", 5.0, block=True)   # outside 0.82 to 3.0: startup would refuse it
  assert cal.status_text(cal.read_snapshot(saved, started=True)) == "Recalibrate: scale out of range"
  saved.put_bool(ARMED, True, block=True)
  assert cal.status_text(cal.read_snapshot(saved, started=True)) == "Calibrating"


def test_car_moving_needs_park_and_stopped_while_on():
  assert not cal.car_moving(False, None)
  assert cal.car_moving(True, None)
  assert not cal.car_moving(True, SimpleNamespace(vEgo=0.0, gearShifter=GEAR.park))
  assert cal.car_moving(True, SimpleNamespace(vEgo=0.0, gearShifter=GEAR.drive))
  assert cal.car_moving(True, SimpleNamespace(vEgo=0.2, gearShifter=GEAR.park))
  assert cal.car_moving(True, SimpleNamespace(vEgo=float("nan"), gearShifter=GEAR.park))


def test_blocked_start_never_arms(saved):
  clock = Clock()
  s, _ = session(saved, clock, moving=True)
  assert not s.begin() and not saved.get_bool(ARMED)
  screen = s.tick()
  assert screen.phase == cal.BLOCKED and screen.buttons == ("Close",) and "Park" in screen.detail
  s, _ = session(saved, clock, started=False)
  assert not s.begin() and not saved.get_bool(ARMED)
  assert "not being heard" in s.tick().detail


def test_a_full_attempt_maps_each_stage_to_bogpilots_screen(saved):
  clock = Clock()
  capture_status(saved, "saved", "Saved. Used from the next start.")   # a stale result from an earlier attempt
  s, _ = session(saved, clock)
  assert s.begin() and saved.get_bool(ARMED) and saved.get(STATUS) is None
  screen = s.tick()
  assert (screen.phase, screen.title, screen.buttons) == (cal.COAST, "Step 1 of 2", ("Cancel",))
  assert screen.steps[0] == ("Feet off both pedals", cal.ACTIVE) and "90 s left" in screen.detail
  capture_status(saved, "coast")
  assert s.tick().phase == cal.COAST
  capture_status(saved, "coast_ok")
  clock.t += 10
  screen = s.tick()
  assert (screen.phase, screen.title) == (cal.PRESS, "Step 2 of 2") and "80 s left" in screen.detail
  assert screen.instruction == "Press the accelerator pedal fully once, then let go"
  assert screen.steps[0][1] == cal.DONE_STEP and screen.steps[1][1] == cal.ACTIVE
  # The capture saves and disarms.
  save_calibration(saved, factor=1.043)
  capture_status(saved, "saved", "Saved. Used from the next start.")
  saved.put_bool(ARMED, False, block=True)
  screen = s.tick()
  assert (screen.phase, screen.instruction, screen.buttons) == (cal.SAVED, "Calibration saved", ("Done",))
  assert "Pedal scale: 1.043" in screen.detail and all(state == cal.DONE_STEP for _, state in screen.steps)


def test_a_capture_failure_shows_its_reason_and_try_again_rearms(saved):
  clock = Clock()
  s, _ = session(saved, clock)
  s.begin()
  capture_status(saved, "failed", "The accelerator was pressed too quickly. Try again.")
  saved.put_bool(ARMED, False, block=True)
  screen = s.tick()
  assert (screen.phase, screen.title, screen.buttons) == (cal.FAIL, "Failed", ("Close", "Try again"))
  assert screen.detail == "The accelerator was pressed too quickly. Try again. Your previous calibration was not changed."
  assert screen.steps[1] == ("Press the accelerator fully", cal.FAILED)
  assert s.retry() and saved.get_bool(ARMED) and saved.get(STATUS) is None
  assert s.tick().phase == cal.COAST


def test_timeout_and_moving_cancel_without_touching_the_calibration(saved):
  save_calibration(saved, factor=1.0095, zero=6.0956)
  clock = Clock()
  s, flags = session(saved, clock)
  s.begin()
  clock.t += cal.TIMEOUT_S
  screen = s.tick()
  assert screen.phase == cal.TIMED_OUT and screen.buttons == ("Close", "Try again") and not saved.get_bool(ARMED)
  s, flags = session(saved, clock)
  s.begin()
  flags.moving = True
  screen = s.tick()
  assert (screen.phase, screen.instruction) == (cal.MOVED, "The car moved") and not saved.get_bool(ARMED)
  assert (saved.get("NAPPedalCalibFactor"), saved.get("NAPPedalCalibZero"), saved.get_bool("NAPPedalCalibDone")) == \
    (1.0095, 6.0956, True)


def test_pedal_lost_while_running_waits(saved):
  clock = Clock()
  s, flags = session(saved, clock)
  s.begin()
  flags.started = False   # car turned off: the pedal cannot be heard
  screen = s.tick()
  assert (screen.phase, screen.instruction, screen.buttons) == (cal.PEDAL_LOST, "Waiting for the Comma Pedal", ("Cancel",))


def test_leaving_the_screen_always_disarms(saved):
  clock = Clock()
  s, _ = session(saved, clock)
  s.begin()
  capture_status(saved, "coast_ok")
  s.close()
  assert not saved.get_bool(ARMED)
  s.close()   # twice is harmless
  assert not saved.get_bool(ARMED)


def test_try_again_after_a_ui_cancel_waits_for_the_capture_to_see_it(saved):
  """The capture polls the armed flag every ~0.1 s: re-arming straight after a cancel could let it carry on with the
  old attempt. Try again after a UI-side stop (timeout) arms only after REARM_GAP_S, and the old stage never shows."""
  clock = Clock()
  s, _ = session(saved, clock)
  s.begin()
  capture_status(saved, "coast_ok")
  clock.t += cal.TIMEOUT_S
  assert s.tick().phase == cal.TIMED_OUT and not saved.get_bool(ARMED)
  assert s.retry() and not saved.get_bool(ARMED)
  assert s.tick().phase == cal.COAST          # not the old "press" stage
  clock.t += cal.REARM_GAP_S
  assert s.tick().phase == cal.COAST and saved.get_bool(ARMED) and saved.get(STATUS) is None


def test_an_attempt_started_while_already_armed_restarts_the_capture(saved):
  saved.put_bool(ARMED, True, block=True)
  capture_status(saved, "coast_ok")
  clock = Clock()
  s, _ = session(saved, clock)
  assert s.begin() and not saved.get_bool(ARMED)
  assert s.tick().phase == cal.COAST
  clock.t += cal.REARM_GAP_S
  s.tick()
  assert saved.get_bool(ARMED) and saved.get(STATUS) is None


def test_status_json_is_read_strictly(saved):
  saved.put(STATUS, {"version": 2, "stage": "saved", "message": "x"}, block=True)
  assert cal.read_snapshot(saved, True).stage == ""
