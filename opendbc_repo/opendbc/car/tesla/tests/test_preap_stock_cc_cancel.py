"""StockCCSpoofer never spoofs a cruise CANCEL into a drive inverter whose cruise is OFF.

The spoofed STW_ACTN_RQ always carries VSL_Enbl_Rq = 1 (the panda requires it). On a car whose stalk sends 0, a CANCEL
sent while DI_cruiseState is OFF armed the DI's cruise (OFF -> STANDBY, the grey set-speed marker on the cluster;
route 00000045 segment 4, 2026-12-15). A cancel the driver's own press makes necessary must still go out.
"""
from types import SimpleNamespace

from opendbc.car import structs
from opendbc.car.tesla.preap.buttons import CruiseButtons
from opendbc.car.tesla.preap.stock_cc import CANCEL_DELAY_FRAMES, CANCEL_OFF_WINDOW_FRAMES, StockCCSpoofer

FRAME_NS = 10_000_000


class Codec:
  def __init__(self):
    self.sent = []

  def create_action_request(self, button, bus, counter, msg_stw):
    self.sent.append(button)
    return (0x45, bytes(8), bus)


def car_state(frame):
  now_ns = 1_000_000_000 + frame * FRAME_NS
  out = SimpleNamespace(canValid=True, canTimeout=False, brakePressed=False, doorOpen=False, seatbeltUnlatched=False,
                        gearShifter=structs.CarState.GearShifter.drive, steerFaultPermanent=False,
                        steeringDisengage=False, steerFaultTemporary=False, accFaulted=False)
  return SimpleNamespace(out=out, msg_stw_actn_req={"MC_STW_ACTN_RQ": 0}, can_now_ns=now_ns,
                         physical_stw_stamp_ns=now_ns, preap_cc_cancel_needed=False, preap_cc_engage_needed=False,
                         di_cruise_state="OFF")


def run(di_state_at, frames=80, request_frame=5):
  spoofer, codec = StockCCSpoofer(), Codec()
  sent_frames = []
  for frame in range(frames):
    cs = car_state(frame)
    cs.di_cruise_state = di_state_at(frame)
    cs.preap_cc_cancel_needed = frame == request_frame
    before = len(codec.sent)
    spoofer.update(cs, frame, codec, 0)
    if len(codec.sent) > before:
      sent_frames.append(frame)
  return codec.sent, sent_frames, spoofer


def test_no_cancel_while_the_di_cruise_is_off():
  sent, _, spoofer = run(lambda frame: "OFF")
  assert sent == []
  assert not spoofer.cancel_pending  # dropped once the window has passed


def test_pending_cancel_is_kept_for_the_window_then_dropped():
  spoofer, codec = StockCCSpoofer(), Codec()
  for frame in range(5, 5 + CANCEL_OFF_WINDOW_FRAMES + 1):
    cs = car_state(frame)
    cs.preap_cc_cancel_needed = frame == 5
    spoofer.update(cs, frame, codec, 0)
    assert spoofer.cancel_pending
  cs = car_state(5 + CANCEL_OFF_WINDOW_FRAMES + 1)
  spoofer.update(cs, 5 + CANCEL_OFF_WINDOW_FRAMES + 1, codec, 0)
  assert not spoofer.cancel_pending and codec.sent == []


def test_cruise_the_drivers_press_arms_inside_the_window_is_still_cancelled():
  # The driver's own press armed the DI two DI_state reports after the request.
  sent, sent_frames, _ = run(lambda frame: "STANDBY" if frame >= 25 else "OFF")
  assert sent == [CruiseButtons.CANCEL]
  assert sent_frames[0] >= 25 and sent_frames[0] % 10 == 0


def test_cancel_against_active_stock_cruise_is_unchanged():
  for state in ("STANDBY", "ENABLED", "OVERRIDE", "STANDSTILL"):
    sent, sent_frames, _ = run(lambda frame, state=state: state)
    assert sent == [CruiseButtons.CANCEL], state
    assert sent_frames == [next(f for f in range(5 + CANCEL_DELAY_FRAMES, 80) if f % 10 == 0)], state


def test_cruise_armed_after_the_window_is_not_cancelled_by_a_stale_request():
  sent, _, _ = run(lambda frame: "STANDBY" if frame > 5 + CANCEL_OFF_WINDOW_FRAMES + 5 else "OFF")
  assert sent == []
