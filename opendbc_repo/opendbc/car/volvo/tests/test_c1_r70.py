"""V40 (C1) handoff 0.70: route a4's polish fixes, car side.

G1/G2: out of D with the stock standstill hold latched (Auto Brake Hold or the driver's Set at 0), CarState reads ACC off
from the first non-D gear frame and OP presses a 0.2 s stock Cancel. Route a4: the car dropped ACC itself 0.08-0.48 s after
D, but in 5 of 6 shifts the gear reached R first and openpilot, still engaged, showed TAKE CONTROL IMMEDIATELY / Reverse Gear.
L1: the engagement blend, 0.8 s from the measured angle to the controller's (a4 at 1016.0 s: the model's whole step at once,
the wheel 0.28 s later, 0.25 m past the lane centre). L2 (Fix C): after lateral drops with the brake pressed it comes back
only with the wheel within 35 deg of centre (a4 at 102.7 / 608.1 / 1044.8 s: back at -134 / -190 / -308 deg)."""
import gzip
import json
import os
from types import SimpleNamespace

import numpy as np
import pytest

from opendbc.can import CANParser
from opendbc.car import Bus, CanData, structs
from opendbc.car.volvo.carcontroller import CarController
from opendbc.car.volvo.carstate import CarState
from opendbc.car.volvo.interface import CarInterface
from opendbc.car.volvo.tests.test_c1_auto_hold import CAM_ACTIVE, Bench
from opendbc.car.volvo.tests.test_c1_pullaway import CEM_BUTTONS
from opendbc.car.volvo.tests.test_c1_steer import Act, drive_synthetic, load_episodes, packer, replay
from opendbc.car.volvo.values import C1_BUTTON_STOCK_SIGNALS, CAR, DBC, CarControllerParams as P
from opendbc.car.volvo.volvocan import create_c1_cancel
from opendbc.safety.tests.libsafety import libsafety_py
from opendbc.safety.tests.test_volvo_c1 import packet

lib = libsafety_py.libsafety
HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "testdata", "c1_a4_gear_exits.json.gz")
GS = structs.CarState.GearShifter
HOLD, NO_HOLD = bytes.fromhex("fc00e0000000c000"), bytes.fromhex("fc00a0000000c000")
CAM_STANDBY = bytes.fromhex("b1906f002000638a")
GEARS = {"P": 0, "R": 1, "N": 2, "D": 3}


# ---------------------------------------------------------------- G1: CarState
class Drive:
  def __init__(self):
    cp = CarInterface._get_params(CarInterface.get_non_essential_params(CAR.VOLVO_V40), CAR.VOLVO_V40,
                                  {0: {}, 1: {}, 2: {}}, [], True, False, False)
    self.cs = CarState(cp)
    self.parsers = self.cs.get_can_parsers(cp)
    self.t = 0

  def step(self, gear="D", hold=True, cam_active=True, kph=0., send_gear=True):
    self.t += 10_000_000
    frames = [CanData(0x30, CAM_ACTIVE if cam_active else CAM_STANDBY, 2), CanData(0x1B0, HOLD if hold else NO_HOLD, 0),
              CanData(*packer.make_can_msg("VehicleSpeed1", 0, {"VehicleSpeed": kph}))]
    if send_gear:
      frames.append(CanData(*packer.make_can_msg("TCM0", 0, {"GearShifter": GEARS[gear]})))
    for parser in self.parsers.values():
      parser.update([(self.t, frames)])
    return self.cs.update(self.parsers)


def test_out_of_d_with_the_stock_hold_reads_acc_off_from_the_first_non_d_frame():
  drive = Drive()
  assert all(drive.step().cruiseState.enabled for _ in range(50))
  assert not drive.step("N").cruiseState.enabled  # the N frame: a plain pcmDisable, not wrongGear's countdown
  assert not any(drive.step("R").cruiseState.enabled for _ in range(30))  # R finds openpilot off: no TAKE CONTROL
  assert not drive.step("D").cruiseState.enabled  # back to D before the car drops ACC: still off until it does
  assert not drive.step("D", hold=False, cam_active=False).cruiseState.enabled  # the car drops ACC: the latch ends
  assert drive.step("D").cruiseState.enabled  # the next hold reads normally


@pytest.mark.parametrize("kw", [dict(hold=False), dict(kph=3.), dict(send_gear=False)])
def test_no_latch_without_a_stock_standstill_hold(kw):
  # no brake-module hold, rolling, or no TCM0 yet (the parser's 0 is park): ACC reads as the camera says
  drive = Drive()
  gear = "D" if kw.get("send_gear") is False else "R"
  drive.step(**{k: v for k, v in kw.items() if k != "send_gear"})
  assert all(drive.step(gear, **kw).cruiseState.enabled for _ in range(20))
  assert not drive.cs.c1_gear_exit_hold


@pytest.mark.parametrize("flags", [dict(c1_tko_hold=True), dict(c1_c2_hold=True)])
def test_never_for_ops_own_takeover_or_c2_hold(flags):
  drive = Drive()
  for name, value in flags.items():
    setattr(drive.cs, name, value)
  drive.step()
  drive.step("N")
  assert not drive.cs.c1_gear_exit_hold


def load():
  with gzip.open(FIXTURE, "rt") as f:
    return json.load(f)


def replay_window(w):
  """The logged CAN (TCM0, 0x1B0, 0x150, 0x145 on bus 0, FSM0 on bus 2) through a fresh CarState at the logged carState times.
  Returns [(t, gear, new enabled, logged enabled)] after 1 s of parser warm-up."""
  drive = Drive()
  frames, fi, rows = w["frames"], 0, []
  for t, logged in w["cs"]:
    batch = []
    while fi < len(frames) and frames[fi][0] <= t:
      batch.append(CanData(frames[fi][1], bytes.fromhex(frames[fi][3]), frames[fi][2]))
      fi += 1
    for parser in drive.parsers.values():
      parser.update([(t * 100_000 + 1, batch)])
    r = drive.cs.update(drive.parsers)
    if t >= 10_000:
      rows.append((t, r.gearShifter, r.cruiseState.enabled, bool(logged)))
  return rows


def test_a4_latched_shifts_read_acc_off_before_r():
  windows = [w for w in load() if w["kind"] == "latched"]
  assert len(windows) == 6
  for w in windows:
    rows = replay_window(w)
    first = next(i for i, r in enumerate(rows) if r[1] != GS.drive)
    assert rows[first][1] == GS.neutral, w["t"]  # D-N-R: the lever passes N first
    assert all(r[2] == r[3] for r in rows[:first]), w["t"]  # nothing changes before the shift
    assert rows[first - 1][2], w["t"]  # engaged in the hold
    assert not rows[first][2], w["t"]  # off on the first N frame
    reverse = [r for r in rows[first:] if r[1] == GS.reverse]
    assert reverse and not any(r[2] for r in reverse), w["t"]  # every R frame finds openpilot off
  # the route as logged: openpilot was still engaged when R came in 5 of the 6 (1554.08 waited 0.52 s in N)
  logged_on_at_r = [next(r[3] for r in replay_window(w) if r[1] == GS.reverse) for w in windows]
  assert sum(logged_on_at_r) == 5


@pytest.mark.parametrize("kind", ["unlatched", "in_d"])
def test_a4_other_shifts_and_hold_exits_unchanged(kind):
  # R shifts with ACC in standby, and hold exits in D (brake taps, the 251 s timeout): CarState reads exactly as logged
  for w in [w for w in load() if w["kind"] == kind]:
    assert all(r[2] == r[3] for r in replay_window(w)), w["t"]


# ---------------------------------------------------------------- G2: the Cancel, closed loop with volvo_c1.h
@pytest.fixture
def held(tmp_path, monkeypatch):
  b = Bench(tmp_path, monkeypatch)
  b.run(0.5)
  b.stop()  # Auto Hold latches the stock hold
  assert b.hold and b.ecm[7] & 3 == 3
  b.run(1.0)
  return b


def test_shifting_out_of_d_presses_a_stock_cancel_the_panda_accepts(held):
  before = len(held.car_cancels())
  held.gear = "N"
  held.run(0.04)
  held.gear = "R"
  held.run(0.5)
  cancels = held.car_cancels()[before:]
  assert cancels, "no Cancel"
  assert len(cancels) <= P.C1_GEAR_EXIT_CANCEL_FRAMES
  assert not held.refused
  assert not held.hold and held.ecm[7] & 3 == 2  # the ECM dropped ACC on OP's Cancel and the brake module let go
  assert any(bus == 2 for _, bus in held.cancels)  # the camera's copy of the press


def test_the_cancel_stops_once_the_camera_drops_acc(held):
  held.ecm_ignores_cancel = True  # the car keeps ACC: OP's press is bounded
  before = len(held.car_cancels())
  held.gear = "N"
  held.run(1.0)
  assert len(held.car_cancels()) - before == P.C1_GEAR_EXIT_CANCEL_FRAMES
  assert not held.refused


def test_no_cancel_while_in_d(held):
  before = len(held.car_cancels())
  held.run(2.0)
  assert len(held.car_cancels()) == before


@pytest.mark.parametrize("param", [2, 114])
def test_the_stock_cancel_is_allowed_without_op_long(param):
  # a driver's own Set hold with OP long off (param 2): volvo_c1.h stock_cancel needs only the stock frame's bytes
  assert lib.set_safety_hooks(36, param) == 0
  lib.init_tests()
  lib.safety_rx_hook(packet((0x10, CEM_BUTTONS[0], 0)))
  parser = CANParser(DBC[CAR.VOLVO_V40][Bus.pt], [("CCButtons", 50)], 0)
  parser.update([(1, [(0x10, CEM_BUTTONS[0], 0)])])
  stock = {name: int(parser.vl["CCButtons"][name]) for name in C1_BUTTON_STOCK_SIGNALS}
  msg = create_c1_cancel(packer, stock)
  assert msg[1][7] == 0x10
  assert lib.safety_tx_hook(packet(msg))


# ---------------------------------------------------------------- L1: the engagement blend
def controller():
  cp = CarInterface.get_non_essential_params(CAR.VOLVO_V40)
  return CarController(DBC[cp.carFingerprint], cp)


def drive_lat(seq):
  """seq: [(wheel, desired, lat, brake, kph)] one per 100 Hz frame; returns [(direction, sent)] per FSM1 frame."""
  cc = controller()
  out = []
  for wheel, desired, lat, brake, kph in seq:
    cs = SimpleNamespace(c1_lka_torque=50, c1_buttons_stock=None, c1_button_frames=[], c1_gear_exit_hold=False,
                         c1_cam_acc_active=False,
                         c1_msg_pscm={"SteeringAngleServo": wheel, "byte0": 0, "byte3": 0, "byte4": 0, "byte7": 0, "LKAActive": 15})
    cs.out = SimpleNamespace(steeringAngleDeg=wheel, vEgo=kph / 3.6, vEgoRaw=kph / 3.6, standstill=False, gasPressed=False,
                             brakePressed=brake, gearShifter=GS.drive, cruiseState=SimpleNamespace(enabled=False))
    CC = SimpleNamespace(latActive=lat, actuators=Act(desired), cruiseControl=SimpleNamespace(cancel=False, resume=False),
                         longActive=False)
    _, sends = cc.update(CC, cs, 0)
    for addr, dat, _bus in sends:
      if addr == 0xD0:
        out.append((dat[7] & 3, (((dat[4] & 0x3F) << 8) | dat[5]) * P.C1_ANGLE_CAN_SCALE - 360.0384))
  return out, cc


def test_the_engagement_blends_the_step_over_0_8_s():
  # a4 at 1016.0 s in short: 46 km/h, wheel at -3.5, the model wants +0.5 the moment OP engages
  seq = [(-3.5, -3.5, False, False, 46.)] * 20 + [(-3.5, 0.5, True, False, 46.)] * 150
  out, _ = drive_lat(seq)
  steer = [a for d, a in out if d == 3]
  assert steer[9] < -3.5 + 0.55 * 4.  # 0.2 s in: about a quarter of the step (it was all of it, rate-limited, before)
  assert all(b >= a - 1e-6 for a, b in zip(steer, steer[1:], strict=False))  # monotone, no overshoot of the target
  assert max(steer) <= 0.5 + 0.05
  assert abs(steer[int(P.C1_ENGAGE_BLEND_FRAMES / 2) + 1] - 0.5) < 0.05  # at the target by 0.8 s


def test_the_blend_restarts_at_every_engagement():
  seq = ([(0., 0., False, False, 46.)] * 10 + [(0., 4., True, False, 46.)] * 100 + [(0., 4., False, False, 46.)] * 10 +
         [(0., 4., True, False, 46.)] * 20)
  out, _ = drive_lat(seq)
  second = [a for d, a in out[60:] if d == 3]
  assert second[0] < 0.5  # from the wheel again, not from the last command


def test_the_blend_never_makes_the_panda_block():
  wheel = [0.] * 30 + list(np.linspace(0., -60., 100)) + [-60.] * 100
  desired = [10.] * 230
  blocked, _ = drive_synthetic(wheel, desired, kph=46.)
  assert blocked == 0


# ---------------------------------------------------------------- L2: Fix C
def pause_and_turn(resume_at_deg):
  # steering near straight, the brake pauses lateral, the driver turns during the pause, lateral is back at the release
  seq = [(-10., -10., True, False, 25.)] * 50 + [(-10., -10., False, True, 20.)] * 20
  seq += [(float(a), -10., False, True, 18.) for a in np.linspace(-10., resume_at_deg, 100)]
  seq += [(float(resume_at_deg), 0., True, False, 18.)] * 100  # mid-turn, the model wants the wheel unwound
  seq += [(float(a), 0., True, False, 18.) for a in np.linspace(resume_at_deg, 0., 150)]  # the driver unwinds
  seq += [(0., 0., True, False, 20.)] * 100
  return seq


def test_fix_c_holds_lateral_until_the_wheel_is_near_centre():
  seq = pause_and_turn(-190.)
  out, _ = drive_lat(seq)
  fsm1 = list(zip(seq[0::2], out, strict=True))  # (the 100 Hz input of each 50 Hz FSM1 frame, even frames; what OP sent)
  after_pause = fsm1[35:]
  requested_mid_turn = [o for (w, _, lat, *_), o in after_pause if lat and abs(w) > P.C1_CENTER_GATE_DEG + 1.]
  assert len(requested_mid_turn) > 100 and all(o[0] == 0 for o in requested_mid_turn)  # never steers past 35 deg
  first_back = next(i for i, (_, o) in enumerate(after_pause) if o[0] == 3)
  wheel_back = after_pause[first_back][0][0]
  assert abs(wheel_back) <= P.C1_CENTER_GATE_DEG
  assert abs(after_pause[first_back][1][1] - wheel_back) < 2.  # the blend starts it from the wheel
  assert out[-1][0] == 3


def test_fix_c_lets_a_straight_resume_through():
  out, _ = drive_lat(pause_and_turn(-20.))
  resume = next(i for i, o in enumerate(out[85:]) if o[0] == 3)
  assert resume <= 1  # back on the first frame lateral is requested


def test_fix_c_only_after_a_brake_pause():
  # lateral off without the brake (the LKA switch, a disengage by Cancel), then back mid-turn: as before, steering at once
  seq = [(-10., -10., True, False, 25.)] * 50 + [(-10., -10., False, False, 20.)] * 20
  seq += [(-150., 0., True, False, 18.)] * 50
  out, _ = drive_lat(seq)
  assert out[-1][0] == 3


def test_fix_c_holding_is_not_a_rack_refusal():
  # the rack-refusal check (Fix B) only counts frames OP steered: the gated frames say "not requested"
  cc = controller()
  cs = SimpleNamespace(c1_lka_torque=0, c1_buttons_stock=None, c1_button_frames=[], c1_gear_exit_hold=False, c1_cam_acc_active=False,
                       c1_msg_pscm={"SteeringAngleServo": 0, "byte0": 0, "byte3": 0, "byte4": 0, "byte7": 0, "LKAActive": 13})
  for wheel, lat, brake in [(-10., True, False)] * 10 + [(-10., False, True)] * 10 + [(-200., True, False)] * 10:
    cs.out = SimpleNamespace(steeringAngleDeg=wheel, vEgo=5., vEgoRaw=5., standstill=False, gasPressed=False, brakePressed=brake,
                             gearShifter=GS.drive, cruiseState=SimpleNamespace(enabled=False))
    cc.update(SimpleNamespace(latActive=lat, actuators=Act(0.), longActive=False,
                              cruiseControl=SimpleNamespace(cancel=False, resume=False)), cs, 0)
  assert cs.c1_lat_requested is False and cs.c1_lat_steering is False


def test_logged_unwind_episodes_still_never_blocked():
  # the a3/9c unwinds with the blend on (Fix C doesn't arm there: the replay has no brake)
  for ep in load_episodes():
    assert replay(ep)[0] == 0
