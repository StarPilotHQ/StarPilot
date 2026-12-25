"""Pull-away (v40_pullaway_spec.md §3/§4) closed loop: the real CarInterface (CarState and CarController) and volvo_c1.h at safety
param 178 on the same simulated bus. The camera, ECM and BCM follow route 70's no-lead hold and route 6d's release (H1: the
BCM drops its hold 30 ms after the ECM leaves its own, only if the 0x160 the car gets has the stopping bit clear), the car
creeps at idle and accelerates on the traction of the 0x280 it gets. Every 0x160/0x280/0x10 OP sends must pass the panda."""
import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, structs
from opendbc.car.can_definitions import CanData
from opendbc.car.volvo.interface import CarInterface
from opendbc.car.volvo.values import CAR, CarControllerParams as CCP, VolvoSafetyFlags
from opendbc.car.volvo.volvocan import C1_FSM2_MASK
from opendbc.safety.tests.libsafety import libsafety_py
from opendbc.safety.tests.test_volvo_c1 import packet

LongCtrlState = structs.CarControl.Actuators.LongControlState

lib = libsafety_py.libsafety
packer = CANPacker("volvo_v40_2017_pt")
FSM2, FSM4, FSM0, FSM3, ECM3, BRAKE_MSGS, BUTTONS, WHEELSPEED = 0x160, 0x280, 0x30, 0x270, 0x145, 0x1B0, 0x10, 0xF5
ECM4, PEDAL = 0x28C, 0x55
ECM4_CAR = bytes.fromhex("c7be660000001000")  # route 78 at 353.80, the override bit (byte 1 bit 6) clear
CAM_DRIVES = 4.2  # km/h: having seen the driver's override, the camera clears its stopping bit here (routes 77/78)

# route 70 at 470.6 s, the no-lead stock hold (spec §1.1)
CAM_REQUEST = bytes.fromhex("9800dd5404d001bf")  # stopping bit (byte 0 bit 3) set, request -1
CAM_MODE = bytes.fromhex("40000000001cdc00")  # brake mode, traction 0, SpeedTarget 28
CAM_ACTIVE = bytes.fromhex("b1906f000000638e")
CAM_STANDBY = bytes.fromhex("b1906f102000638a")
FSM3_CLEAN = bytes.fromhex("0000ffff87000000")
ECM_HOLD = bytes.fromhex("b91068fc8dee11ff")  # b9: the ECM's standstill hold, byte 7 ff: ACC engaged
HOLD, NO_HOLD = bytes.fromhex("fc00e0000000c000"), bytes.fromhex("fc00a0000000c000")
CEM_BUTTONS = [bytes.fromhex("f9b1906f00008000"), bytes.fromhex("f8b1906f00008000")]
CREEP = 0.3  # m/s^2 idle creep in D, up to CREEP_KPH
CREEP_KPH = 6.
# the retired test toggles' flag files (CarControllerParams.C1_RETIRED_FLAGS)
RETIRED = ("C1_OP_TAKEOVER_FLAG", "C1_OP_PULLAWAY_STAGE_FLAG", "C1_OP_PULLAWAY_P2_FLAG", "C1_OP_PULLAWAY_P3_FLAG")
BREAKAWAY_REQ = 6  # route 7a: at +5 in drive mode with no brake pressure the car stayed still for 0.8-1.2 s, moving from +6/+7


def bits(dat: bytes, i: int, set_: int = 0, clear: int = 0) -> bytes:
  out = bytearray(dat)
  out[i] = (out[i] | set_) & ~clear & 0xFF
  return bytes(out)


def light(on: bool, inverse: bool | None = None) -> bytes:
  inverse = (not on) if inverse is None else inverse
  return bytes([0, 0, 0, (0x80 if on else 0) | (0x40 if inverse else 0), 0, 0, 0, 0])


def counts(dat: bytes) -> int:
  return (dat[7] & 0x7F) - 64


class Bench:
  def __init__(self, tmp_path, monkeypatch, stage: str | None = "0", flag=True, param=178, spoof: str | None = "off"):
    spoof_path = tmp_path / "volvo_c1_pa_spoof"
    if spoof is not None:
      spoof_path.write_text(spoof)
    monkeypatch.setattr(CCP, "C1_OP_PULLAWAY_SPOOF_FLAG", str(spoof_path))
    flag_path = tmp_path / "volvo_c1_pullaway"
    if flag:
      flag_path.touch()
    if stage is not None:
      monkeypatch.setattr(CCP, "C1_PA_STAGE", int(stage))  # the bench's stage; on the car always C1_PA_STAGE (15)
    monkeypatch.setattr(CCP, "C1_OP_PULLAWAY_FLAG", str(flag_path))
    self.press_gas_file = tmp_path / "volvo_c1_press_gas"
    monkeypatch.setattr(CCP, "C1_PRESS_GAS_ALERT_FILE", str(self.press_gas_file))
    monkeypatch.setattr(CCP, "C1_OP_STOP_FILE", str(tmp_path / "volvo_c1_op_stop"))
    self.ss2s_flag, self.status_file = tmp_path / "volvo_c1_ss2s", tmp_path / "volvo_c1_pa_status"
    monkeypatch.setattr(CCP, "C1_SS2S_FLAG", str(self.ss2s_flag))
    monkeypatch.setattr(CCP, "C1_PA_STATUS_FILE", str(self.status_file))
    self.green_flag, self.green_file = tmp_path / "volvo_c1_green_resume", tmp_path / "volvo_c1_green_resume_shm"
    monkeypatch.setattr(CCP, "C1_GREEN_RESUME_FLAG", str(self.green_flag))
    monkeypatch.setattr(CCP, "C1_GREEN_RESUME_FILE", str(self.green_file))
    retired = {name: str(tmp_path / name) for name in RETIRED}
    for name, path in retired.items():
      monkeypatch.setattr(CCP, name, path)
    monkeypatch.setattr(CCP, "C1_RETIRED_FLAGS", tuple(retired.values()))
    for name in ("C1_OP_BRAKE_FLAG", "C1_OP_STOP_BRAKE_FLAG", "C1_OP_DEEPEN_FLAG", "C1_OP_FULLSTOP_FLAG",
                 "C1_OP_C3_FLAG", "C1_OP_FULLSTOP_HOLD_FLAG", "C1_OP_NO_CLAMP_FLAG",
                 "C1_OP_EARLY_CANCEL_FLAG", "C1_BRAKE_TEST_FLAG", "C1_OP_CMD_STOP_FLAG"):
      monkeypatch.setattr(CCP, name, str(tmp_path / name))  # none of the other tests' flag files
    cp = CarInterface.get_non_essential_params(CAR.VOLVO_V40)
    cp = CarInterface._get_params(cp, CAR.VOLVO_V40, {0: {}, 1: {}, 2: {}}, [], True, False, False)
    if param & VolvoSafetyFlags.C1_PULLAWAY:
      cp.safetyConfigs[0].safetyParam |= VolvoSafetyFlags.C1_PULLAWAY.value
    self.ci = CarInterface(cp)
    assert lib.set_safety_hooks(36, param) == 0
    lib.init_tests()
    self.n = 0
    lib.set_timer(1_000_000)
    lib.set_controls_allowed(True)
    # the world
    self.v = 0.  # m/s
    self.hold = True
    self.ecm = ECM_HOLD
    self.ecm_release_at = None
    self.bcm_release_at = None
    self.bcm_releases = True  # H1
    self.cam_request = CAM_REQUEST
    self.cam_mode = CAM_MODE
    self.fsm0 = CAM_ACTIVE
    self.fsm3 = FSM3_CLEAN
    self.light = light(False)  # None: the frames stop
    self.gas = 0.
    self.brake = False
    self.ecm_frames = True
    self.resume_at = None
    self.enabled = True
    self.accel = 1.0  # the planner's
    self.long_state = LongCtrlState.pid  # openpilot's longitudinal controller
    self.creep_needs_request = False  # routes 79/7a: from a standstill the car moves only once its 0x160 asks BREAKAWAY_REQ
    self.lead_visible = False  # openpilot's planner has a lead
    self.resume_request = False  # controlsd's CarControl.cruiseControl.resume
    self.tx_delay_us = 0  # OP's frames reach the panda this late every other 40 ms (the car's USB/camera-frame jitter)
    self.car_160 = CAM_REQUEST  # what the car's ECM/BCM last got
    self.car_280 = CAM_MODE
    self.cam_follows_override = False  # the camera clears its stopping bit at CAM_DRIVES after seeing the override
    self.cam_override_n = None  # the last step the camera got a spoofed 0x28C/0x55
    # what happened
    self.spoofs = []  # (n, addr, bus, dat) OP's accepted override spoof frames
    self.refused = []
    self.op_160 = []  # (n, dat) OP's accepted 0x160s
    self.op_280 = []
    self.resume_sent = []
    self.window = []  # (n, the panda holds the camera's 0x160 back)
    self.speeds = []
    self.states = []  # (n, OP's pull-away state)
    self.ended_at = None  # the frame OP's window ended

  @property
  def t(self) -> float:
    return self.n * 0.01

  @property
  def state(self) -> str:
    return self.ci.CC.c1_pa_state

  def press_resume(self):
    self.resume_at = self.n

  def _frames(self) -> list:
    n = self.n
    f = [(FSM0, self.fsm0, 2), (0x55, packer.make_can_msg("PedalandBrake", 0, {
      "AccPedal": self.gas, "BrakePedalActive": int(self.brake), "BrakePedalActive2": int(self.brake)})[1], 0)]
    if n % 2 == 0:
      req = self.cam_request
      if (n // 2) % 5 == 4:
        req = bytes(a & b for a, b in zip(req, C1_FSM2_MASK, strict=True))  # every 5th, the masked copy
      f += [(FSM2, req, 2), (BRAKE_MSGS, HOLD if self.hold else NO_HOLD, 0),
            (0x150, packer.make_can_msg("VehicleSpeed1", 0, {"VehicleSpeed": self.v * 3.6})[1], 0)]
      if self.ecm_frames:
        f.append((ECM3, self.ecm, 0))
      if self.light is not None:
        f.append((WHEELSPEED, self.light, 0))
    if n % 4 == 0:
      f.append((ECM4, ECM4_CAR, 0))
    if n % 5 in (0, 2):
      f.append((FSM4, self.cam_mode, 2))
    if n % 3 == 0:
      f.append((FSM3, self.fsm3, 2))
    if n % 8 == 0:
      btn = CEM_BUTTONS[(n // 8) % 2]
      if self.resume_at is not None and 0 <= n - self.resume_at < 16:
        btn = btn[:7] + b"\x20"  # the driver's press
      f.append((BUTTONS, btn, 0))
    return f

  def step(self):
    self.n += 1
    nanos = 1_000_000_000 + self.n * 10_000_000
    lib.set_timer((1_000_000 + self.n * 10_000) & 0xFFFFFFFF)
    frames = self._frames()
    for addr, dat, bus in frames:
      lib.safety_rx_hook(packet((addr, dat, bus)))
    self.ci.update([(nanos, [CanData(a, d, b) for a, d, b in frames])])
    if not lib.get_controls_allowed():
      self.enabled = False  # openpilot follows the panda's controls (gas, the camera leaving ACC)
    cc = structs.CarControl.new_message(enabled=self.enabled, longActive=self.enabled and not self.gas)
    cc.actuators.accel = self.accel
    cc.actuators.longControlState = self.long_state
    cc.hudControl.planAccel = self.accel
    cc.hudControl.leadVisible = self.lead_visible
    cc.cruiseControl.resume = self.resume_request
    _, sends = self.ci.apply(cc.as_reader(), nanos)
    sent_160 = sent_280 = None
    if self.tx_delay_us and (self.n // 4) % 2 == 0:
      lib.set_timer((1_000_000 + self.n * 10_000 + self.tx_delay_us) & 0xFFFFFFFF)
    for addr, dat, bus in sends:
      if addr not in (FSM2, FSM4, BUTTONS, ECM4, PEDAL):
        continue
      ok = bool(lib.safety_tx_hook(packet((addr, dat, bus))))
      if not ok:
        self.refused.append((self.n, self.state, hex(addr), bus, dat.hex()))
        continue
      if addr == FSM2:
        sent_160 = dat
        self.op_160.append((self.n, dat))
      elif addr == FSM4:
        sent_280 = dat
        self.op_280.append((self.n, dat))
      elif addr in (ECM4, PEDAL):
        self.spoofs.append((self.n, addr, bus, dat))
        self.cam_override_n = self.n
      elif dat[7] == 0x20:
        self.resume_sent.append((self.n, bus))
    cam_160 = [d for a, d, b in frames if a == FSM2]
    cam_280 = [d for a, d, b in frames if a == FSM4]
    blocked = lib.safety_fwd_hook(2, FSM2) == -1
    self.window.append((self.n, blocked))
    if self.state == "done" and (not self.states or self.states[-1][1] != "done"):
      self.ended_at = self.n
    self.states.append((self.n, self.state))
    if sent_160 is not None:
      self.car_160 = sent_160
    elif cam_160 and not blocked:
      self.car_160 = cam_160[-1]
    if sent_280 is not None:
      self.car_280 = sent_280
    elif cam_280 and lib.safety_fwd_hook(2, FSM4) != -1:
      self.car_280 = cam_280[-1]
    self._physics()

  def _physics(self):
    # the camera (routes 77/78): with the override seen within 100 ms it leaves its standstill at ~4.2 km/h and drives itself
    if (self.cam_follows_override and self.cam_override_n is not None and self.n - self.cam_override_n <= 10 and
        self.v * 3.6 >= CAM_DRIVES and self.cam_request[0] & 0x08):
      self.cam_request = bits(CAM_REQUEST, 0, clear=0x08)[:7] + bytes([(CAM_REQUEST[7] & 0x80) | (11 + 64)])
    # ECM: out of its hold 70 ms after a Resume press while ACC is engaged (route 70: +0.07 s)
    if self.resume_at is not None and self.ecm_release_at is None and self.ecm[0] == 0xB9 and self.ecm[7] & 3 == 3:
      self.ecm_release_at = self.resume_at + 7
    if self.ecm_release_at is not None and self.n >= self.ecm_release_at and self.ecm[0] == 0xB9:
      self.ecm = bytes([0xA1]) + self.ecm[1:]
    # BCM (H1): lets go 30 ms after the ECM, only if the car's 0x160 has the stopping bit clear (route 6d +0.04 s)
    if self.hold and self.ecm[0] == 0xA1 and self.bcm_releases and not self.car_160[0] & 0x08 and self.bcm_release_at is None:
      self.bcm_release_at = self.n + 3
    if self.bcm_release_at is not None and self.n >= self.bcm_release_at:
      self.hold = False
    a = 0.
    if not self.hold:
      drive = self.car_280[6] & 3 == 2 and self.car_280[7] > 0
      a = CREEP if self.v * 3.6 < CREEP_KPH and (drive or not self.creep_needs_request) else 0.
      if self.car_280[6] & 3 == 2:
        a += self.car_280[7] / CCP.C1_TRACTION_GAIN
      a -= 0.05
      if self.creep_needs_request and self.v < 0.01 and counts(self.car_160) < BREAKAWAY_REQ:
        a = 0.
      if self.brake:
        a -= 3.
    self.v = max(0., self.v + a * 0.01)
    self.speeds.append(self.v)

  def run(self, seconds: float, until=None):
    for _ in range(int(round(seconds * 100))):
      self.step()
      if until is not None and until():
        return True
    return False

  def arm(self):
    assert self.run(2.0, until=lambda: self.state == "prep"), "no window"

  def released(self):
    self.arm()
    self.run(0.5)
    self.press_resume()
    assert self.run(0.5, until=lambda: self.state == "drive"), self.state

  def window_open(self) -> bool:
    return self.window[-1][1]

  def camera_back(self) -> bool:
    """The camera's own 0x160 reached the car within OP's quiet after the window (the panda's 50 ms gap or its abort)."""
    assert self.ended_at is not None
    return any(not blocked for n, blocked in self.window if self.ended_at <= n <= self.ended_at + CCP.C1_PA_QUIET_FRAMES)

  def window_speeds(self) -> list:
    return [v for (n, st), v in zip(self.states, self.speeds, strict=True) if st in ("prep", "release", "drive")]

  def pa_frames(self, since=0):
    """OP's pull-away 0x160s: the stopping bit cleared, a request of 0 or more (OP long's copies keep the camera's -1)."""
    return [(n, d) for n, d in self.op_160 if n >= since and not d[0] & 0x08 and counts(d) >= 0]


@pytest.fixture
def bench(tmp_path, monkeypatch):
  def make(**kw):
    return Bench(tmp_path, monkeypatch, **kw)
  return make


def assert_clean(b: Bench):
  assert not b.refused, b.refused[:5]


def test_arms_after_the_hold_has_latched(bench):
  b = bench()
  b.run(1.15)
  assert b.state == "idle" and not b.pa_frames()  # the panda's 1.0 s, OP waits 1.2 s
  b.arm()
  b.run(0.2)
  assert b.window_open()
  frames = b.pa_frames()
  assert frames and all(counts(d) == CCP.C1_PA_PREP_REQ for _, d in frames)
  assert any(not d[7] & 0x80 for _, d in frames) and any(d[7] & 0x80 for _, d in frames)  # both frame types
  assert all(d == CAM_MODE for _, d in b.op_280)  # the camera's 0x280 unchanged
  assert_clean(b)


def test_p1_releases_without_drive_mode(bench):
  b = bench(stage="0")
  b.released()
  rel = b.n
  b.run(2.5)
  assert not b.hold and b.state == "done"
  assert all(d[6] & 3 != 2 for _, d in b.op_280)  # never drive mode in P1
  reqs = [counts(d) for n, d in b.pa_frames(rel)]
  assert reqs[0] == CCP.C1_PA_PREP_REQ and min(reqs) == 0 and reqs == sorted(reqs, reverse=True)
  assert max(b.window_speeds()) * 3.6 < CCP.C1_PA_P1_MAX_KPH
  assert b.camera_back()  # the camera's frames reach the car again
  assert_clean(b)


def test_p1_driver_brakes_on_the_creep(bench):
  b = bench(stage="0")
  b.released()
  b.run(0.5)
  b.brake, b.light = True, light(True)
  b.run(0.05)
  assert b.state == "done" and b.camera_back()
  assert_clean(b)


def test_no_resume_gives_up_before_the_panda(bench):
  b = bench()
  b.arm()
  assert b.run(119.5, until=lambda: b.state == "done")
  assert 118.9 < b.n * 0.01 - 1.2 < 119.2
  assert b.hold and b.v == 0.  # no release without the Resume (H1's other half)
  b.run(0.2)
  assert b.camera_back()
  assert_clean(b)


@pytest.mark.parametrize("stage", ["5", "15", "32"])
def test_ramp_survives_late_frames(bench, stage):
  # route 75 (P3 at 390.03/436.32): OP stepped every 50 ms from its own increase, the new value went out on the next 20 ms
  # camera frame and reached the panda 38.6-39.8 ms after the last one; refused twice in a row, the panda's 50 ms gap
  # ended the window at 2-3 km/h and the camera's stopping bit reached the rolling car (0x30 byte 3 0x08)
  b = bench(stage=stage)
  b.tx_delay_us = 1500
  b.released()
  rel = b.n
  b.run(13.)
  assert_clean(b)
  if stage != "5":  # P2 tapers from 1 km/h, before the ramp gets there
    assert max(counts(d) for n, d in b.pa_frames(rel)) == CCP.C1_PA_REQ_MAX
  assert b.ended_at is not None and max(b.window_speeds()) * 3.6 > 0.5 * (int(stage) - CCP.C1_PA_TAPER_KPH)


@pytest.mark.parametrize("stage,cap", [("5", 5), ("15", 15), ("32", 32)])
def test_p2_p4_ramp_within_the_stage(bench, stage, cap):
  b = bench(stage=stage)
  b.released()
  rel = b.n
  b.run(13.)
  assert b.state in ("done", "idle")
  v_max = max(b.window_speeds()) * 3.6
  assert v_max <= min(cap, 32), v_max
  assert v_max > 0.5 * (cap - CCP.C1_PA_TAPER_KPH)  # it did drive
  reqs = [(n, counts(d)) for n, d in b.pa_frames(rel)]
  assert max(r for _, r in reqs) <= CCP.C1_PA_REQ_MAX
  ups = [n for (n, r), (_, r0) in zip(reqs[1:], reqs, strict=False) if r > r0]
  assert all(b2 - b1 >= 4 for b1, b2 in zip(ups, ups[1:], strict=False))  # >= 40 ms apart (OP's own: 50 ms)
  drive = [d for n, d in b.op_280 if d[6] & 3 == 2]
  assert drive and all(d[7] <= CCP.C1_PA_REQ_MAX * 8 + 8 for d in drive)
  assert_clean(b)


def test_p4_hands_back_below_the_panda_ceiling(bench):
  b = bench(stage="32")
  b.released()
  assert b.run(12., until=lambda: b.state == "done")
  assert b.v * 3.6 < 32
  b.run(0.1)
  assert b.camera_back()
  b.run(1.)  # OP long carries on: its frames pass the panda's normal rules again
  assert b.op_160[-1][0] >= b.n - 2
  assert_clean(b)


ABORTS = {
  "brake light": lambda b: setattr(b, "light", light(True)),
  "implausible brake light": lambda b: setattr(b, "light", light(False, False)),
  "brake light frames stop": lambda b: setattr(b, "light", None),
  "gas": lambda b: setattr(b, "gas", 20.),
  "collision warning": lambda b: setattr(b, "fsm0", bits(CAM_ACTIVE, 3, set_=0x01)),
  "camera standby": lambda b: setattr(b, "fsm0", CAM_STANDBY),
  "camera cancel reason": lambda b: setattr(b, "fsm0", bits(CAM_ACTIVE, 3, set_=0x10)),
  "camera 0x270 cancel": lambda b: setattr(b, "fsm3", bits(FSM3_CLEAN, 6, set_=0x01)),
  "camera flag A": lambda b: setattr(b, "cam_request", bits(CAM_REQUEST, 2, set_=0x20)),
  "camera flag B": lambda b: setattr(b, "cam_request", bits(CAM_REQUEST, 5, set_=0x20)),
  "camera standby marker": lambda b: setattr(b, "cam_request", bits(CAM_REQUEST, 3, set_=0x80)),
  "ECM drops ACC": lambda b: setattr(b, "ecm", bytes([b.ecm[0]]) + b.ecm[1:7] + b"\xfe"),
  "ECM frames stop": lambda b: setattr(b, "ecm_frames", False),
  "disengaged": lambda b: setattr(b, "enabled", False),
}


@pytest.mark.parametrize("phase", ["prep", "drive"])
@pytest.mark.parametrize("name", list(ABORTS))
def test_every_abort_ends_the_window_on_both_sides(bench, phase, name):
  b = bench(stage="15")
  if phase == "prep":
    b.arm()
    b.run(0.3)
  else:
    b.released()
    b.run(0.5)
  start = b.n
  ABORTS[name](b)
  assert b.run(0.15, until=lambda: b.state == "done"), name
  assert b.n - start <= 8  # within the panda's 100 ms freshness
  if name == "gas":
    b.enabled = False  # a gas override: OP long's plain copies would be refused meanwhile (as before the pull-away)
  b.run(0.1)
  assert b.camera_back()
  assert not b.pa_frames(b.ended_at + 1)
  assert_clean(b)


def test_no_release_gives_up_before_the_panda(bench):
  b = bench(stage="15")
  b.bcm_releases = False  # H1 wrong
  b.arm()
  b.run(0.3)
  b.press_resume()
  assert b.run(0.2, until=lambda: b.state == "release")
  r = b.n
  assert b.run(1.2, until=lambda: b.state == "done")
  assert 0.85 <= (b.n - r) * 0.01 <= 0.95
  assert b.hold
  assert_clean(b)


def test_moving_before_the_release_ends_it(bench):
  b = bench()
  b.arm()
  b.hold, b.v = False, 0.2  # the car rolls while it should be held
  b.run(0.03)
  assert b.state == "done"
  assert_clean(b)


@pytest.mark.parametrize("case", ["off", "flag after the start", "lead hold", "short hold"])
def test_no_window(bench, case, tmp_path):
  b = bench(flag=case == "lead hold" or case == "short hold", param=178 if case != "flag after the start" else 50)
  if case == "flag after the start":
    (tmp_path / "volvo_c1_pullaway").touch()  # the panda's param was set at the start, without the pull-away
  if case == "lead hold":
    b.cam_request = bits(CAM_REQUEST, 0, clear=0x08)  # the camera cleared its stopping bit itself: it drives
  if case == "short hold":
    b.run(1.0)
    b.hold = False
    b.run(0.02)
    b.hold = True
    b.run(1.0)
  else:
    b.run(3.)
  assert b.state == "idle" and not b.pa_frames()
  assert_clean(b)


def test_arms_once_the_cameras_flag_b_clears(bench):
  # route 70 at 693.6-695.8: in the stock hold the camera keeps hydraulic flag B ~2 s. The panda opens the window only once
  # it is clear; OP stays quiet meanwhile so its 1.7 s gap after its last stopping-bit copy has already run
  b = bench()
  b.cam_request = bits(CAM_REQUEST, 5, set_=0x20)
  b.run(2.5)
  assert b.state == "idle" and not b.pa_frames()
  assert not any(n > 50 for n, _ in b.op_160)  # quiet in the hold
  b.cam_request = CAM_REQUEST
  assert b.run(0.3, until=lambda: b.state == "prep")
  b.run(0.2)
  assert b.pa_frames()
  assert_clean(b)


def test_retired_flag_files_are_deleted_at_car_start_and_never_read(bench, tmp_path):
  for name in RETIRED:
    (tmp_path / name).write_text("0")  # the device's stage file said 0 (P1), under the P3 toggle
  b = bench(stage=None)
  assert not any((tmp_path / name).exists() for name in RETIRED)  # interface.py at car start
  assert not b.ci.CP.safetyConfigs[0].safetyParam & VolvoSafetyFlags.C1_TAKEOVER
  for name in RETIRED:
    (tmp_path / name).write_text("0")  # written again during the drive: still nothing
  b.run(1.5)
  assert b.ci.CC._c1_pullaway_flag() == (True, CCP.C1_PA_STAGE) == (True, 15)
  assert not b.ci.CC.c1_tko_armed


def test_the_fixed_stage_drives_within_15_kph(bench):
  b = bench(stage=None)
  b.released()
  b.run(13.)
  v_max = max(b.window_speeds()) * 3.6
  assert 0.5 * (15 - CCP.C1_PA_TAPER_KPH) < v_max <= 15, v_max
  assert any(d[6] & 3 == 2 for _, d in b.op_280)
  assert_clean(b)


def test_no_pull_away_without_its_flag(bench):
  b = bench(flag=False)
  assert b.ci.CC._c1_pullaway_flag() == (False, 0)


def test_ops_own_resume_is_held_back_in_the_window(bench):
  b = bench()
  b.arm()
  for _ in range(60):
    cc = structs.CarControl.new_message(enabled=True)
    cc.cruiseControl.resume = True
    sends = []
    b.ci.CC._c1_resume_buttons(cc.as_reader(), b.ci.CS, sends)
    assert not sends
    b.step()


def test_one_window_per_stop(bench):
  b = bench(stage="0")
  b.released()
  b.run(2.5)
  assert b.state == "done"
  b.v, b.hold, b.ecm, b.ecm_release_at, b.bcm_release_at, b.resume_at = 0., True, ECM_HOLD, None, None, None
  b.run(3.)
  assert b.state == "done"  # held again, but no move since
  b.v, b.hold = 7 / 3.6, False
  b.run(0.2)
  b.v, b.hold = 0., True
  b.arm()  # after 6 km/h a new hold may open the next one
  assert_clean(b)


def first(b: Bench, state: str) -> int:
  return next(n for n, st in b.states if st == state)


@pytest.mark.parametrize("text,sel", [(None, "28c"), ("28c", "28c"), ("55\n", "55"), ("OFF", "off"), ("0x28c", "off"), ("", "off")])
def test_spoof_flag(bench, text, sel):
  b = bench(spoof=text)
  assert b.ci.CC._c1_pa_spoof_flag() == sel


@pytest.mark.parametrize("spoof,addr", [("28c", ECM4), ("55", PEDAL)])
def test_spoof_hands_the_car_to_the_camera(bench, spoof, addr):
  b = bench(stage="15", spoof=spoof)
  b.cam_follows_override = True
  b.released()
  assert b.run(2.5, until=lambda: b.state == "done")
  release = first(b, "release")
  assert b.spoofs and all(n >= release for n, *_ in b.spoofs)  # never in PREP
  assert all(a == addr and bus == 2 for _, a, bus, _ in b.spoofs)  # the camera only
  if spoof == "28c":
    assert all(d == bits(ECM4_CAR, 1, set_=0x40) for *_, d in b.spoofs)
  else:
    assert all((((d[1] & 3) << 8) | d[2]) == CCP.C1_PA_SPOOF_PEDAL for *_, d in b.spoofs)
  # the camera cleared its stopping bit within the spoof's bounds, and OP handed it the car at once
  assert (b.ended_at - release) * 0.01 <= CCP.C1_PA_SPOOF_MAX_FRAMES * 0.01
  assert CAM_DRIVES <= b.speeds[b.ended_at - 1] * 3.6 < CCP.C1_PA_SPOOF_MAX_KPH
  assert b.spoofs[-1][0] < b.ended_at
  b.run(0.5)
  assert b.camera_back() and b.spoofs[-1][0] < b.ended_at
  assert_clean(b)


def test_spoof_off_sends_none(bench):
  b = bench(stage="15", spoof="off")
  b.cam_follows_override = True
  b.released()
  b.run(3.)
  assert not b.spoofs and b.cam_request[0] & 0x08
  assert_clean(b)


def test_spoof_never_in_p1(bench):
  b = bench(stage="0", spoof="28c")
  b.released()
  b.run(2.)
  assert not b.spoofs


@pytest.mark.parametrize("cap", ["time", "speed"])
def test_spoof_caps(bench, cap):
  # the camera never clears its stopping bit: the spoof ends on its own bounds and the window carries on
  b = bench(stage="15", spoof="28c")
  if cap == "time":
    b.accel, b.lead_visible = 0., True  # with a lead and the planner at 0 the floor keeps +5: the car is still slow at 1.9 s
  b.released()
  b.run(3.)
  release, last = first(b, "release"), b.spoofs[-1][0]
  assert (last - release) * 0.01 <= CCP.C1_PA_SPOOF_MAX_FRAMES * 0.01
  assert b.speeds[last - 1] * 3.6 < CCP.C1_PA_SPOOF_MAX_KPH
  if cap == "time":
    assert (last - release) * 0.01 > CCP.C1_PA_SPOOF_MAX_FRAMES * 0.01 - 0.05
  else:
    assert b.speeds[last] * 3.6 >= CCP.C1_PA_SPOOF_MAX_KPH - 0.1
  assert not b.ci.CC.c1_pa_spoof_on
  assert_clean(b)


@pytest.mark.parametrize("name", ["brake light", "collision warning", "camera flag A", "gas"])
def test_spoof_stops_on_an_abort(bench, name):
  b = bench(stage="15", spoof="28c")
  b.released()
  b.run(0.3)
  assert b.spoofs
  ABORTS[name](b)
  assert b.run(0.15, until=lambda: b.state == "done")
  stop = b.n
  if name == "gas":
    b.enabled = False  # as in test_every_abort_ends_the_window_on_both_sides
  b.run(0.5)
  assert not any(n > stop for n, *_ in b.spoofs)
  assert_clean(b)


def test_spoof_keeps_the_prep_request_but_never_against_a_braking_planner(bench):
  b = bench(stage="15", spoof="28c")
  b.accel = 0.
  b.released()
  drive = first(b, "drive")
  b.run(0.5)
  assert all(counts(d) >= CCP.C1_PA_PREP_REQ for n, d in b.pa_frames(drive))
  assert b.run(1., until=lambda: b.v > CCP.C1_PA_SPOOF_BRAKE_V + 0.1)
  b.accel = -0.5
  b.run(0.1)
  assert counts(b.pa_frames()[-1][1]) == 0
  assert_clean(b)


@pytest.mark.parametrize("state,v,keeps", [("starting", 0., True), ("stopping", 0.5, True), ("pid", 0., True), ("pid", 0.5, False)])
def test_spoof_floor_drops_only_for_a_braking_planner_in_pid(bench, state, v, keeps):
  b = bench(stage="15", spoof="28c")
  b.creep_needs_request = True
  b.accel, b.long_state = 0., LongCtrlState.pid
  b.released()
  if v:
    assert b.run(1., until=lambda: b.v > v)
  b.accel, b.long_state = -0.5, getattr(LongCtrlState, state)
  b.run(0.05)
  assert b.ci.CC.c1_pa_spoof_on
  assert (counts(b.pa_frames()[-1][1]) >= CCP.C1_PA_PREP_REQ) == keeps
  assert_clean(b)


def test_spoof_ramps_from_the_release_while_openpilot_still_says_stop(bench):
  # routes 79/7a: after the release openpilot stays in stopping (-2.0) until the planner's shouldStop flips, 0.5-1.25 s,
  # and the car doesn't move at +5 (7a w2: the camera cleared at 1.86 s of the 1.9). Ramping from the release, the car
  # moves at once and the camera clears early
  b = bench(stage="15", spoof="28c")
  b.cam_follows_override = True
  b.creep_needs_request = True
  b.accel, b.long_state = -2.0, LongCtrlState.stopping
  b.released()
  release, drive = first(b, "release"), first(b, "drive")
  assert b.run(1.25, until=lambda: b.state == "done")  # route 79 w5, the slowest: openpilot never left stopping
  moving = next(i for i, v in enumerate(b.speeds) if v > 0.01) + 1
  assert (moving - drive) * 0.01 <= 0.2
  assert (b.ended_at - release) * 0.01 <= 1.2  # "drives itself", 0.7 s inside the spoof's time
  assert CAM_DRIVES <= b.speeds[b.ended_at - 1] * 3.6 < CCP.C1_PA_SPOOF_MAX_KPH
  frames = b.pa_frames(drive)
  assert max(counts(d) for _, d in frames) == CCP.C1_PA_REQ_MAX
  assert_clean(b)  # every +1 inside the panda's 40 ms


def test_spoof_with_a_lead_keeps_prep_and_waits_for_the_planner(bench):
  b = bench(stage="15", spoof="28c")
  b.creep_needs_request = True
  b.lead_visible = True
  b.accel, b.long_state = -2.0, LongCtrlState.stopping
  b.released()
  drive = first(b, "drive")
  b.run(0.8)
  assert all(counts(d) == CCP.C1_PA_PREP_REQ for _, d in b.pa_frames(drive))
  assert b.v < 0.01  # route 7a: no motion at +5
  b.accel, b.long_state = 1.0, LongCtrlState.pid  # the planner rises: the ramp follows it
  b.run(0.5)
  assert counts(b.pa_frames()[-1][1]) > CCP.C1_PA_PREP_REQ and b.v > 0.
  assert_clean(b)


def test_a_lead_flicker_in_prep_keeps_the_window(bench):
  # route 7b holds 2/3 (262.82, 351.88): a lead flickering in and out of the camera's view (0x30 8e<->8f) toggled its
  # stopping bit while the car was held; OP ended the window at 0.0 km/h, and the driver's Resume after the lead left found
  # none. Now the window stays in PREP through the flicker and the Resume still pulls away
  b = bench(stage="15", spoof="28c")
  b.cam_follows_override = True
  b.creep_needs_request = True
  b.arm()
  for _ in range(3):
    b.fsm0 = CAM_ACTIVE[:7] + bytes([CAM_ACTIVE[7] | 0x01])
    b.cam_request = bits(CAM_REQUEST, 0, clear=0x08)
    b.run(0.4)
    assert b.state == "prep" and b.window_open()
    b.fsm0, b.cam_request = CAM_ACTIVE, CAM_REQUEST
    b.run(0.6)
    assert b.state == "prep" and b.window_open()
  b.press_resume()
  assert b.run(0.5, until=lambda: b.state == "drive"), b.state
  assert b.run(2.5, until=lambda: b.state == "done")
  assert b.cam_request[0] & 0x08 == 0 and b.v > 0.  # the camera cleared its stopping bit and drives
  assert_clean(b)


def test_spoof_waits_for_the_cameras_target_to_clear(bench):
  # route 7a w2: the target from the hold (0x30 8f) cleared 63 ms after the release; the spoof starts then, both sides
  b = bench(stage="15", spoof="28c")
  b.cam_follows_override = True
  b.creep_needs_request = True
  b.arm()
  b.fsm0 = CAM_ACTIVE[:7] + bytes([CAM_ACTIVE[7] | 0x01])
  b.run(0.5)
  b.press_resume()
  assert b.run(0.5, until=lambda: b.state == "release")
  release = b.n
  b.run(0.06)
  assert not b.spoofs and not b.ci.CC.c1_pa_spoof_on and b.ci.CC.c1_pa_spoof_wait
  b.fsm0 = CAM_ACTIVE
  assert b.run(1.9, until=lambda: b.state == "done")
  assert b.spoofs[0][0] - release >= 6
  assert b.ended_at - release <= CCP.C1_PA_SPOOF_MAX_FRAMES and b.cam_request[0] & 0x08 == 0  # it drives itself
  assert_clean(b)


def test_spoof_ends_on_a_target_once_started(bench):
  b = bench(stage="15", spoof="28c")
  b.creep_needs_request = True
  b.released()
  b.run(0.2)
  assert b.spoofs and b.ci.CC.c1_pa_spoof_on
  b.fsm0 = CAM_ACTIVE[:7] + bytes([CAM_ACTIVE[7] | 0x01])
  b.run(0.05)
  stop = b.n
  b.fsm0 = CAM_ACTIVE
  b.run(0.5)
  assert not b.ci.CC.c1_pa_spoof_on and not any(n > stop for n, *_ in b.spoofs)  # latched for the window
  assert_clean(b)


TARGET_8F = CAM_ACTIVE[:7] + bytes([CAM_ACTIVE[7] | 0x01])
CAM_CANCEL_M = 0.51  # route 81: the camera's 0x08 came at 0.51/0.54 m rolled without the override
ABORT_TOO_LATE_M = 0.40  # route 86 at 488.99 s: ended at 0.40 m, and the 0x08 still came at 0.53 m


def target_hold(bench, monkeypatch):
  """Route 81 kerb lane: a parked car ahead keeps the camera's 0x30 8f from the hold on; the launch rolls while it waits."""
  from opendbc.car.volvo import carcontroller
  logs = []
  monkeypatch.setattr(carcontroller.carlog, "warning", lambda m, *a, **k: logs.append(m))
  b = bench(stage="15", spoof="28c")
  b.cam_follows_override = True
  b.arm()
  b.fsm0 = TARGET_8F
  b.run(0.5)
  b.press_resume()
  assert b.run(0.5, until=lambda: b.state == "release")
  return b, b.n, logs


def rolled(b: Bench, since: int, until: int | None = None) -> float:
  return sum(b.speeds[since - 1:(b.n if until is None else until)]) * 0.01


def test_spoof_starts_when_the_target_clears_before_the_abort_distance(bench, monkeypatch):
  # route 81 at 644/667/685 s: the parked car left the camera's path after 0.15-0.21 m, then the spoof ran and it drove itself
  b, release, logs = target_hold(bench, monkeypatch)
  assert b.run(2.0, until=lambda: rolled(b, release) >= 0.2)
  assert b.state == "drive" and b.v > 0. and not b.spoofs and b.ci.CC.c1_pa_spoof_wait  # rolling on the launch, no spoof
  b.fsm0 = CAM_ACTIVE
  assert b.run(2.0, until=lambda: b.state == "done")
  assert b.spoofs and rolled(b, release, b.spoofs[0][0]) < CCP.C1_PA_SPOOF_TARGET_MAX_M
  assert b.cam_request[0] & 0x08 == 0  # it drives itself
  assert not any("never started" in m for m in logs)
  assert_clean(b)


def test_target_through_the_abort_distance_ends_the_window(bench, monkeypatch):
  # route 81 at 282/566 s: 8f never cleared, no spoof, and the camera cancelled (0x08) at 0.51/0.54 m. Route 86 at 488.99 s:
  # ending at 0.40 m still let the 0x08 through at 0.53 m, so the window must end well before that
  b, release, logs = target_hold(bench, monkeypatch)
  assert b.run(3.0, until=lambda: b.state == "done"), b.state
  d = rolled(b, release, b.ended_at)
  assert CCP.C1_PA_SPOOF_TARGET_MAX_M <= d < ABORT_TOO_LATE_M < CAM_CANCEL_M, d
  assert not b.spoofs
  assert any("spoof never started: camera target at 0.30 m" in m for m in logs), logs
  b.run(0.1)
  assert b.camera_back()  # the camera's own frames (stopping bit, brake mode) reach the car again
  b.run(1.0)
  assert b.enabled  # no cancel: ACC stays on (the bench doesn't model the camera's own braking, only that its frames are back)
  assert not b.pa_frames(b.ended_at + CCP.C1_PA_QUIET_FRAMES)  # one window per stop: none re-opens
  assert_clean(b)


# "Press gas to move" (route 7f at 465.5 s): the camera kept hydraulic flag B the whole hold, so no window opened (its gate
# unchanged), and the driver's Resume took the ECM out of its hold but the camera's stopping bit kept the BCM's
def flag_b_hold(bench):
  b = bench()
  b.cam_request = bits(CAM_REQUEST, 5, set_=0x20)  # flag B, all hold
  b.run(3.0)
  assert b.state == "idle" and not b.pa_frames()  # never arms on flag B
  b.press_resume()
  return b


def test_press_gas_when_resume_cant_release_the_hold(bench):
  b = flag_b_hold(bench)
  b.run((CCP.C1_PRESS_GAS_DELAY_FRAMES - 5) * 0.01)
  assert not b.press_gas_file.exists()  # a stock release takes ~0.1 s: not yet
  b.run(0.2)  # the press reaches the car with the next 0x10 (every 80 ms on the bench)
  assert b.ecm[0] == 0xA1 and b.hold and b.press_gas_file.exists()  # the ECM let go, the BCM didn't
  assert b.state == "idle" and not b.pa_frames()  # the cue only: still no window
  assert_clean(b)  # (with the gas the panda refuses OP long's plain copies, as with the pull-away off)
  b.gas = 20.
  b.run(0.05)
  assert not b.press_gas_file.exists() and b.ci.CC.c1_pg_frame is None


def test_press_gas_ends_on_motion_and_after_its_cap(bench):
  b = flag_b_hold(bench)
  b.run(1.0)
  assert b.press_gas_file.exists()
  b.hold, b.v = False, 0.5  # moving (the driver's gas between two frames, or a creep)
  b.run(0.05)
  assert not b.press_gas_file.exists()

  b = flag_b_hold(bench)
  b.run(0.5 + (CCP.C1_PRESS_GAS_MAX_FRAMES - 20) * 0.01)
  assert b.press_gas_file.exists()
  b.run(0.4)
  assert not b.press_gas_file.exists() and b.hold  # brief: it gives up, the driver has read it


def test_no_press_gas_when_the_window_releases(bench):
  b = bench()
  b.released()  # Resume in PREP: the BCM let go 30 ms after the ECM
  b.run(1.0)
  assert not b.press_gas_file.exists() and b.ci.CC.c1_pg_resume_frame is None


def test_no_press_gas_when_the_stock_hold_releases(bench):
  # the camera's own release (a lead hold: it cleared its stopping bit itself), no window needed
  b = bench()
  b.cam_request = bits(CAM_REQUEST, 0, clear=0x08)
  b.run(3.0)
  assert b.state == "idle"
  b.press_resume()
  b.run(1.0)
  assert not b.hold and not b.press_gas_file.exists()


def test_no_press_gas_without_a_resume(bench):
  b = bench()
  b.cam_request = bits(CAM_REQUEST, 5, set_=0x20)
  b.run(6.0)
  assert not b.press_gas_file.exists()


# The stop-sign 2 s shadow (controlsd) reads the window and the camera/BCM gates from C1_PA_STATUS_FILE
def status(b: Bench) -> dict:
  import json
  return json.loads(b.status_file.read_text())


def test_status_file_follows_the_window_only_with_the_shadow_on(bench):
  b = bench()
  b.ss2s_flag.touch()
  b.arm()
  b.run(0.1)
  st = status(b)
  assert st["state"] == "prep" and st["hold"] and st["stopbit"] and st["calm"] and not st["flag_b"] and not st["cam_target"]
  assert st["prep_t"] is not None and st["t"] >= st["prep_t"]
  b.fsm0 = bits(CAM_ACTIVE, 7, set_=0x01)  # 0x30 8f: the camera has a target
  b.run(0.1)
  assert status(b)["cam_target"]
  b.ss2s_flag.unlink()
  b.run(CCP.C1_BRAKE_TEST_FLAG_CHECK_FRAMES * 0.01 + 0.1)
  assert not b.status_file.exists()  # the shadow off: no file
  assert_clean(b)


def test_status_file_shows_a_stuck_flag_b(bench):
  # route 7f at 447-468 s: flag B all hold, no window
  b = bench()
  b.ss2s_flag.touch()
  b.cam_request = bits(CAM_REQUEST, 5, set_=0x20)
  b.run(3.0)
  st = status(b)
  assert st["state"] == "idle" and st["flag_b"] and not st["calm"] and st["hold"] and st["prep_t"] is None


def test_no_status_file_without_the_shadow(bench):
  b = bench()
  b.arm()
  b.run(1.5)
  assert not b.status_file.exists()
