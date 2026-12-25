"""Green-light virtual Resume, the car side (C1_GREEN_RESUME_FLAG, handoff §0.25): controlsd's green-only Resume request
(C1_GREEN_RESUME_FILE fresh) goes out as Resume Assist's 0x10 burst only in the pull-away's PREP, never before volvo_c1.h's
VOLVO_C1_PA_PREP_RESUME_US, never against the camera's flag B, never in release/drive/done/idle. The real CarInterface and
volvo_c1.h at param 178 on test_c1_pullaway's simulated bus; every 0x10 OP sends must pass the panda."""
import time

import pytest

from opendbc.car.volvo.values import CarControllerParams as CCP
from opendbc.car.volvo.tests.test_c1_pullaway import CAM_REQUEST, Bench, assert_clean, bits

FLAG_B = bits(CAM_REQUEST, 5, set_=0x20)  # 0x160 byte 5 bit 5, ACC_BrakeRequest_B
WAIT = CCP.C1_PA_PREP_RESUME_FRAMES + CCP.C1_PA_PREP_RESUME_MARGIN_FRAMES


class GreenBench(Bench):
  def __init__(self, tmp_path, monkeypatch, toggle=True, **kw):
    super().__init__(tmp_path, monkeypatch, **kw)
    if toggle:
      self.green_flag.touch()
    self.green = False  # controlsd's request is the green light's alone (it refreshes C1_GREEN_RESUME_FILE each cycle)

  def step(self):
    if self.green:
      self.green_file.write_text(f"{time.monotonic():.3f}")
    self.resume_request = self.green or self.resume_request
    super().step()
    # the ECM leaves its hold 70 ms after OP's accepted Resume, as after the driver's (route 70)
    if self.resume_sent and self.ecm_release_at is None and self.ecm[0] == 0xB9:
      self.ecm_release_at = self.resume_sent[0][0] + 7

  def op_resume_states(self) -> set:
    states = dict(self.states)
    return {states[n] for n, _ in self.resume_sent}

  def prep_tx(self) -> int:
    """OP's first accepted PREP 0x160 (volvo_c1.h's PREP clock starts on it)."""
    return self.pa_frames()[0][0]


@pytest.fixture
def bench(tmp_path, monkeypatch):
  def make(**kw):
    return GreenBench(tmp_path, monkeypatch, **kw)
  return make


def test_toggle_off_sends_nothing(bench):
  b = bench(toggle=False)
  b.arm()
  b.green = True
  b.run(2.0)
  assert not b.resume_sent and b.state == "prep"
  assert_clean(b)


def test_green_in_prep_waits_for_the_panda_then_releases(bench):
  b = bench(stage="15")
  b.green = True  # the planner released before the window opened
  b.arm()
  b.run(1.0)
  first = b.resume_sent[0][0]
  assert first - b.prep_tx() >= CCP.C1_PA_PREP_RESUME_FRAMES  # >= 200 ms on the panda's clock
  assert first - b.prep_tx() <= WAIT + 1
  assert b.op_resume_states() == {"prep"}  # all in PREP: the burst stops at the release
  assert any(st == "drive" for _, st in b.states[first:])  # the ECM left its hold, the BCM let go
  assert_clean(b)  # no 0x10 refused (nor any 0x160/0x280)


@pytest.mark.parametrize("age", [0, 5, 10, 15, WAIT - 1])
def test_prep_younger_than_200ms_waits(bench, age):
  b = bench()
  b.arm()
  start = b.prep_tx()
  b.run((start + age - b.n) * 0.01)
  b.green = True  # from PREP age `age` on
  b.run((start + WAIT - 1 - b.n) * 0.01)
  assert not b.resume_sent  # still < WAIT frames since the first PREP 0x160
  b.run(0.01)
  assert b.resume_sent and b.resume_sent[0][0] - start == WAIT >= CCP.C1_PA_PREP_RESUME_FRAMES
  assert_clean(b)


def test_flag_b_keeps_prep_shut_and_sends_nothing(bench):
  b = bench()
  b.cam_request = FLAG_B
  b.green = True
  b.run(3.0)
  assert b.state == "idle" and not b.pa_frames() and not b.resume_sent
  assert_clean(b)


@pytest.mark.parametrize("at", ["before 200 ms", "on the frame the burst would start", "mid-burst"])
def test_flag_b_in_prep_aborts_to_done_cleanly(bench, at):
  b = bench()
  b.bcm_releases = False
  b.arm()
  start = b.prep_tx()
  b.green = True
  if at == "before 200 ms":
    b.run((start + 10 - b.n) * 0.01)
  elif at == "on the frame the burst would start":
    b.run((start + WAIT - 1 - b.n) * 0.01)  # the next step is the burst's first
  else:
    b.ecm_release_at = 10 ** 9  # the ECM keeps its hold: only the flag ends PREP
    b.run((start + WAIT + 2 - b.n) * 0.01)
    assert b.resume_sent
  b.cam_request = FLAG_B
  flag_n = b.n + 1 + (b.n + 1) % 2  # the camera's next 0x160 (every 20 ms) carries it
  b.run(0.02)
  assert b.state == "done"
  assert not [n for n, _ in b.resume_sent if n >= flag_n]  # not one 0x10 from the flag's frame on
  sent = len(b.resume_sent)
  b.cam_request = CAM_REQUEST
  b.run(2.0)  # the hold stays, green still requested: done sends nothing
  assert len(b.resume_sent) == sent and b.state == "done"
  assert b.camera_back()
  assert_clean(b)


def test_never_in_release_or_drive(bench):
  b = bench(stage="15")
  b.arm()
  b.run(0.1)  # < 200 ms: nothing yet
  b.press_resume()  # the driver is first
  assert b.run(0.5, until=lambda: b.state == "drive")
  b.green = True
  b.run(3.0)
  assert not b.resume_sent
  assert_clean(b)


def test_never_in_idle_without_a_window(bench):
  # pull-away off (no window), stock hold latched: the green request alone never goes out (Resume Assist's would)
  b = bench(flag=False)
  b.green = True
  b.run(4.0)
  assert b.state == "idle" and not b.resume_sent
  assert_clean(b)


def test_never_in_idle_before_the_window_opens(bench):
  b = bench()
  b.green = True
  b.run(1.0)  # the hold hasn't latched C1_PA_HOLD_MIN_FRAMES: idle
  assert b.state == "idle" and not b.resume_sent


def test_never_in_done(bench):
  b = bench()
  b.arm()
  b.run(0.05)
  b.gas = 0.1  # the driver's gas ends it
  b.run(0.05)
  b.gas = 0.
  assert b.state == "done"
  b.green = True
  b.run(2.0)
  assert not b.resume_sent


def test_a_stale_mark_is_resume_assists_request(bench):
  # no fresh C1_GREEN_RESUME_FILE: a Resume request is Resume Assist's (lead moved), still held back in the window ...
  b = bench()
  b.arm()
  b.green_file.write_text(f"{time.monotonic() - CCP.C1_GREEN_RESUME_MAX_AGE_S - 1:.3f}")
  b.resume_request = True
  b.run(1.0)
  assert not b.resume_sent


def test_resume_assist_outside_the_window_unchanged(bench):
  # ... and outside it Resume Assist's burst goes as before, toggle on or off
  for toggle in (True, False):
    b = bench(flag=False, toggle=toggle)
    # E4 (handoff 0.62): Resume Assist presses only with the camera locked on its target (0x30 8f + a 0x270 lead) all hold
    b.fsm0 = b.fsm0[:7] + bytes([b.fsm0[7] | 0x01])
    b.fsm3 = bytes.fromhex("00000a8c87000000")
    v0, b.v = b.v, 2.0  # rolling up behind the car in front, the camera already locked on it
    b.run(0.3)
    b.v = v0
    b.run(1.0)
    b.resume_request = True
    b.run(0.5)
    assert len(b.resume_sent) >= CCP.C1_RESUME_HOLD_FRAMES // 2, toggle
    assert b.op_resume_states() == {"idle"}


def test_resume_assist_held_back_without_the_camera_lock(bench):
  # E4 (handoff 0.62): the same stock hold with the camera at 8e (no target, 9b/9d): no Resume Assist burst
  b = bench(flag=False, toggle=False)
  b.run(1.0)
  b.resume_request = True
  b.run(0.5)
  assert not b.resume_sent
