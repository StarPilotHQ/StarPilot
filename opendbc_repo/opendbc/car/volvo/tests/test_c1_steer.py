"""V40 (C1) lateral against volvo_c1.h volvo_c1_angle_cmd_checks, and the PSCM rack-refusal fault (handoff 0.64/0.65).

Route a3 at 372.2 and 430.8 s: AOL re-armed mid-turn after a brake pause, the driver unwound the wheel faster than OP's
rate limit, OP's command left the panda's +-20 deg window around the measured angle and stepped back at 1.55 deg/frame
where the panda wants at least 1.93: 157 FSM1 frames blocked, the PSCM dropped LKA and refused it ~5 s with OP still
reporting lateral active. Route 9c at 295 s: the same with OP long engaged."""
import gzip
import json
import math
import os
import random
import re
from types import SimpleNamespace

import numpy as np
import pytest

from opendbc.can import CANPacker, CANParser
from opendbc.car import Bus, CanData
from opendbc.car.volvo.carcontroller import CarController
from opendbc.car.volvo.carstate import CarState
from opendbc.car.volvo.helpers import C1RackMonitor
from opendbc.car.volvo.interface import CarInterface
from opendbc.car.volvo.values import CAR, DBC, CarControllerParams as P
from opendbc.safety.tests.libsafety import libsafety_py
from opendbc.safety.tests.test_volvo_c1 import packet

lib = libsafety_py.libsafety
K = 22.753128  # volvo_c1.h VOLVO_C1_ANGLE_DEG_TO_CAN
HERE = os.path.dirname(os.path.abspath(__file__))
VOLVO_C1_H = os.path.join(HERE, "..", "..", "..", "safety", "modes", "volvo_c1.h")
EPISODES = os.path.join(HERE, "testdata", "c1_unwind_episodes.json.gz")


def f32(x):
  return float(np.float32(x))


def panda_rate(v):
  """volvo_c1.h safety_interpolate over its angle_rate table (both lookups are the same), in float32 as the panda does"""
  return f32(np.interp(f32(v), P.C1_PANDA_ANGLE_RATE_BP, P.C1_PANDA_ANGLE_RATE_V))


def panda_up(v_min):
  return int(f32(f32(panda_rate(v_min - 1.)) * f32(K)) + 1.)


def panda_relaxed(v_max):
  return int(f32(f32(panda_rate(v_max + 1.)) * f32(K)) - 1.)


def test_panda_table_mirrors_volvo_c1_h():
  text = open(VOLVO_C1_H).read()
  block = text[text.index("VOLVO_C1_ANGLE_STEERING_LIMITS = {"):]
  for name in ("angle_rate_up_lookup", "angle_rate_down_lookup"):
    body = block[block.index(name):]
    rows = re.findall(r"\{([^{}]*)\}", body[:body.index("},\n    .") + 2])
    bp, v = ([float(x.strip().rstrip("f")) for x in row.split(",")] for row in rows[:2])
    assert bp == P.C1_PANDA_ANGLE_RATE_BP and v == P.C1_PANDA_ANGLE_RATE_V
  assert "angle_meas.max + 455 + 1" in text and "angle_meas.min - 455 - 1" in text
  assert abs(1. / P.C1_ANGLE_CAN_SCALE - K) < 1e-5


@pytest.mark.parametrize("v", np.arange(0., 45., 0.05))
def test_op_rate_within_the_panda_rate(v):
  # inside the window OP's own step must never exceed the panda's (v_min - 1 m/s, + 1 count)
  op_counts = float(np.interp(v, P.C1_ANGLE_DELTA_BP, P.C1_ANGLE_DELTA_UP)) / P.C1_ANGLE_CAN_SCALE
  assert math.ceil(op_counts) <= panda_up(v)


@pytest.mark.parametrize("v", np.arange(0., 45., 0.05))
@pytest.mark.parametrize("side", (1, -1))
def test_convergence_step_inside_the_panda_band(v, side):
  last, meas = side * 100., side * 40.  # 60 deg off the wheel
  new = CarController._c1_converge(last, last, v, meas)
  step = abs(CarController._c1_angle_counts(new) - CarController._c1_angle_counts(last))
  assert panda_relaxed(v) < step < panda_up(v)
  assert abs(new - meas) < abs(last - meas)  # toward the wheel


def test_convergence_leaves_commands_inside_the_window():
  for off in (0., 5., 19.9, -19.9):
    assert CarController._c1_converge(12.3, 30. + off, 20., 30.) == 12.3


def controller():
  cp = CarInterface.get_non_essential_params(CAR.VOLVO_V40)
  return CarController(DBC[cp.carFingerprint], cp)


class Act:
  def __init__(self, angle):
    self.steeringAngleDeg = angle

  def as_builder(self):
    return SimpleNamespace(steeringAngleDeg=self.steeringAngleDeg)


def panda(param=114):
  assert lib.set_safety_hooks(36, param) == 0
  lib.init_tests()
  lib.set_controls_allowed(True)


packer = CANPacker(DBC[CAR.VOLVO_V40][Bus.pt])


def pscm_frame(angle, lka_active=15, torque=0):
  return packer.make_can_msg("PSCM1", 0, {"SteeringAngleServo": angle, "LKAActive": lka_active, "LKATorque": torque})


def speed_frame(kph):
  return packer.make_can_msg("VehicleSpeed1", 0, {"VehicleSpeed": kph})


def drive_synthetic(wheel, desired, kph, converge=True, monkeypatch=None):
  """Closed form: one 50 Hz FSM1 frame per wheel sample; the panda sees each PSCM1/speed sample before OP's frame."""
  cc = controller()
  if not converge:
    monkeypatch.setattr(CarController, "_c1_converge", staticmethod(lambda apply, *_: apply))
  panda()
  for _ in range(6):
    lib.safety_rx_hook(packet(speed_frame(kph)))
  blocked = 0
  cs = SimpleNamespace(c1_lka_torque=50, c1_msg_pscm=None)
  for angle, want in zip(wheel, desired, strict=True):
    frame = pscm_frame(angle)
    lib.safety_rx_hook(packet(frame))
    lib.safety_rx_hook(packet(speed_frame(kph)))
    cs.out = SimpleNamespace(steeringAngleDeg=angle, vEgo=kph / 3.6, vEgoRaw=kph / 3.6, standstill=False, gasPressed=False,
                             brakePressed=False, cruiseState=SimpleNamespace(enabled=False))
    cs.c1_msg_pscm = {"SteeringAngleServo": angle, "byte0": 0, "byte3": 0, "byte4": 0, "byte7": 0, "LKAActive": 15}
    CC = SimpleNamespace(latActive=True, actuators=Act(want), cruiseControl=SimpleNamespace(cancel=False, resume=False),
                         longActive=False)
    for _ in range(2):  # 100 Hz control, FSM1 on the even frames
      _, sends = cc.update(CC, cs, 0)
      for msg in sends:
        if msg[0] == 0xD0 and not lib.safety_tx_hook(packet(msg)):
          blocked += 1
  return blocked, cc


def a3_unwind():
  # a3 366.7-373.7 s in short: the wheel held at -318 (EPS at its torque cap), then the driver unwinds at ~250 deg/s to +40
  wheel = [-318.] * 50 + list(np.linspace(-318., 40., 72)) + [40.] * 100
  return wheel, [-180.] * 50 + [100.] * 172


def test_a3_unwind_never_blocked():
  blocked, cc = drive_synthetic(*a3_unwind(), kph=17.)
  assert blocked == 0
  assert abs(cc.apply_angle_last - 40.) <= P.C1_ANGLE_ERROR + 0.1  # back with the wheel


def test_a3_unwind_blocked_without_the_convergence(monkeypatch):
  blocked, _ = drive_synthetic(*a3_unwind(), kph=17., converge=False, monkeypatch=monkeypatch)
  assert blocked > 20  # the route's bug, reproduced


@pytest.mark.parametrize("seed", range(12))
def test_random_driver_yanks_never_blocked(seed):
  rng = random.Random(seed)
  kph = rng.choice([3., 12., 17., 25., 33., 45., 60., 90.])
  wheel, angle = [], rng.uniform(-200., 200.)
  for _ in range(400):
    angle = float(np.clip(angle + rng.choice([0., 0., 1., -1., 5., -5., 9., -9.]), -500., 500.))
    wheel.append(angle)
  desired = [float(np.clip(w + rng.uniform(-60., 60.), -350., 350.)) for w in wheel]
  blocked, _ = drive_synthetic(wheel, desired, kph=kph)
  assert blocked == 0


def load_episodes():
  with gzip.open(EPISODES, "rt") as f:
    return json.load(f)


def replay(ep, lead=30):
  """The logged drive, open loop: carState/carControl/PSCM1/VehicleSpeed1 as logged (time unit 0.1 ms). The panda sees
  every rx frame up to `lead` units after OP's carState (the logged card -> sendcan latency is ~3 ms)."""
  cc = controller()
  panda(ep["param"])
  parser = CANParser(DBC[CAR.VOLVO_V40][Bus.pt], [("PSCM1", 50)], 0)
  rx = sorted([(t, 0x125, bytes.fromhex(x)) for t, x in ep["pscm"]] + [(t, 0x150, bytes.fromhex(x)) for t, x in ep["spd"]])
  ri = pi = ci = 0
  last_cc = None
  monitor = C1RackMonitor()
  cs = SimpleNamespace(c1_lka_torque=0, c1_msg_pscm=None, c1_lat_requested=False, c1_lat_steering=False)
  blocked, steered, trips, faulted = 0, 0, [], False
  for t, v, v_raw, angle in ep["cs"]:
    while pi < len(ep["pscm"]) and ep["pscm"][pi][0] <= t:
      parser.update([(ep["pscm"][pi][0] * 100_000, [(0x125, bytes.fromhex(ep["pscm"][pi][1]), 0)])])
      pi += 1
    while ci < len(ep["cc"]) and ep["cc"][ci][0] < t:
      last_cc = ep["cc"][ci]
      ci += 1
    if pi == 0 or last_cc is None:
      continue
    vl = dict(parser.vl["PSCM1"])
    fault = monitor.update(cs.c1_lat_requested, cs.c1_lat_steering, int(vl["LKAActive"]))
    if fault and not faulted:
      trips.append(t * 1e-4 + ep["start_s"])
    faulted = fault
    cs.out = SimpleNamespace(steeringAngleDeg=angle, vEgo=v, vEgoRaw=v_raw, standstill=v_raw < 0.1, gasPressed=False,
                             brakePressed=False, cruiseState=SimpleNamespace(enabled=False))
    cs.c1_lka_torque, cs.c1_msg_pscm = int(vl["LKATorque"]), vl
    CC = SimpleNamespace(latActive=bool(last_cc[1]), actuators=Act(last_cc[2]), longActive=False,
                         cruiseControl=SimpleNamespace(cancel=False, resume=False))
    _, sends = cc.update(CC, cs, 0)
    while ri < len(rx) and rx[ri][0] <= t + lead:
      lib.safety_rx_hook(packet((rx[ri][1], rx[ri][2], 0)))
      ri += 1
    lib.set_controls_allowed(True)
    for msg in sends:
      if msg[0] == 0xD0:
        steered += (msg[1][7] & 3) == 3
        blocked += not lib.safety_tx_hook(packet(msg))
  return blocked, steered, trips


@pytest.mark.parametrize("lead", (30, 250))  # the panda 3 ms or 25 ms (a newer wheel sample than OP's) ahead
def test_logged_unwinds_never_blocked(lead):
  for ep in load_episodes():
    blocked, steered, _ = replay(ep, lead)
    assert steered > 300, ep["route"]
    assert blocked == 0, (ep["route"], ep["start_s"])


def test_logged_unwinds_blocked_without_the_convergence(monkeypatch):
  monkeypatch.setattr(CarController, "_c1_converge", staticmethod(lambda apply, *_: apply))
  # as logged on the car: a3 80 + 77 blocked frames, 9c's episode too
  assert all(replay(ep)[0] > 30 for ep in load_episodes())


def test_logged_lockouts_raise_the_rack_fault_once_each():
  # a3: rack drops at 373.54 / 432.15 s, 9c at 295.35 s: one fault each, ~1.3 s in (refused steering adds up over the
  # 0.24 s retries), and none at a3 311.6 s (a zero-torque recovery with the rack fine)
  trips = [replay(ep)[2] for ep in load_episodes()]
  assert [len(x) for x in trips] == [1, 1, 1]
  for (trip,), drop in zip(trips, (373.54, 432.15, 295.35), strict=True):
    assert drop < trip < drop + 2.0


class TestRackMonitor:
  def run(self, frames):
    monitor = C1RackMonitor()
    return [monitor.update(*f) for f in frames]

  def test_trips_after_refused_steering(self):
    out = self.run([(True, True, 13)] * (P.C1_RACK_REFUSED_FRAMES + 1))
    assert not any(out[:-1]) and out[-1]

  def test_rack_steering_resets(self):
    frames = ([(True, True, 13)] * (P.C1_RACK_REFUSED_FRAMES - 1) + [(True, True, 15)]) * 5
    assert not any(self.run(frames))

  def test_recovery_frames_hold_the_count(self):
    first = P.C1_RACK_REFUSED_FRAMES // 2
    second = P.C1_RACK_REFUSED_FRAMES + 1 - first  # together one more than C1_RACK_REFUSED_FRAMES: trips on the last
    out = self.run([(True, True, 13)] * first + [(True, False, 13)] * 200 + [(True, True, 13)] * second)
    assert not any(out[:-1]) and out[-1]

  def test_not_requested_never_faults(self):
    assert not any(self.run([(False, False, 13)] * 1000 + [(False, True, 12)] * 100))

  def test_fault_is_held_for_the_lockout_then_retries(self):
    out = self.run([(True, True, 13)] * (P.C1_RACK_REFUSED_FRAMES + 1) + [(False, False, 13)] * (P.C1_RACK_LOCKOUT_FRAMES + 10))
    first = out.index(True)
    assert all(out[first:first + P.C1_RACK_LOCKOUT_FRAMES])
    assert not any(out[first + P.C1_RACK_LOCKOUT_FRAMES:])
    assert P.C1_RACK_LOCKOUT_FRAMES * 0.01 > 5.0  # longer than the PSCM's lockout (4.9-5.4 s after the drop, a3/9c)


@pytest.mark.parametrize("lka_active,faulted", [(13, True), (12, True), (15, False)])
def test_carstate_reports_the_refusal_as_a_temporary_fault(lka_active, faulted):
  cp = CarInterface.get_non_essential_params(CAR.VOLVO_V40)
  cs = CarState(cp)
  parsers = cs.get_can_parsers(cp)
  cs.c1_lat_requested = cs.c1_lat_steering = True  # as CarController leaves them after a steering frame
  faults = []
  for i in range(P.C1_RACK_REFUSED_FRAMES + 2):
    frames = [CanData(*pscm_frame(0., lka_active)), CanData(*speed_frame(40.))]
    for parser in parsers.values():
      parser.update([(10_000_000 * (i + 1), frames)])
    faults.append(cs.update(parsers).steerFaultTemporary)
  assert not any(faults[:P.C1_RACK_REFUSED_FRAMES])
  assert faults[-1] == faulted


def test_controller_tells_carstate_what_it_sent():
  cc = controller()
  cs = SimpleNamespace(out=SimpleNamespace(steeringAngleDeg=0., vEgo=10., vEgoRaw=10., standstill=False, gasPressed=False,
                                           brakePressed=False, cruiseState=SimpleNamespace(enabled=False)),
                       c1_lka_torque=0, c1_msg_pscm={"SteeringAngleServo": 0, "byte0": 0, "byte3": 0, "byte4": 0, "byte7": 0,
                                                     "LKAActive": 15})
  CC = SimpleNamespace(latActive=True, actuators=Act(1.), longActive=False, cruiseControl=SimpleNamespace(cancel=False, resume=False))
  seen = []
  for _ in range(60):  # zero torque: the controller's own recovery after 12 samples (direction 0)
    cc.update(CC, cs, 0)
    seen.append((cs.c1_lat_requested, cs.c1_lat_steering))
  assert all(r for r, _ in seen)
  assert seen[0][1] and not seen[-1][1]
