import copy
from types import SimpleNamespace

import pytest

from opendbc.can import CANPacker, CANParser
from opendbc.car import DT_CTRL, Bus, structs
from opendbc.car.volvo.carcontroller import CarController
from opendbc.car.volvo.eucd_params import LongMode
from opendbc.car.volvo.interface import CarInterface
from opendbc.car.volvo.values import CAR, DBC as DBCS, CarControllerParams
from opendbc.car.volvo.volvocan import C1_FSM2_MASK, c1_next_long_mode, c1_traction, create_c1_acc_mode, create_c1_acc_request
from opendbc.safety.tests.libsafety import libsafety_py
from opendbc.safety.tests.test_volvo_c1 import packet

DBC = "volvo_v40_2017_pt"
FSM2, FSM4 = 0x160, 0x280
BUTTONS = 0x10
BRAKE_MSGS = 0x1B0
FSM0_ID = 0x30

# stock camera frames, route 7c7d3d5e5ff31d51/0000000d (ACC stop and go); tools/volvo_c1/replay_encode.py checks every frame
FSM2_ACC_OFF = bytes.fromhex("9000df5408d001bf")
FSM2_ENGAGE = bytes.fromhex("b000dd54dbd001b0")
FSM2_BRAKE = bytes.fromhex("9000fd5433f001a5")
# (normal, the masked copy after it)
FSM2_MASKED_PAIRS = [
  (FSM2_ACC_OFF, bytes.fromhex("00000a140800013f")),
  (bytes.fromhex("b000dd54cfd001af"), bytes.fromhex("20000814cf00012f")),
  (bytes.fromhex("9000fd53f9f001a3"), bytes.fromhex("00002813f9200123")),
]
FSM2_FRAMES = [FSM2_ACC_OFF, FSM2_ENGAGE, FSM2_BRAKE] + [f for pair in FSM2_MASKED_PAIRS for f in pair]
# (0x280 frame, the 0x160 request raw before it)
FSM4_BRAKE = (bytes.fromhex("400000000015dc00"), 64)
FSM4_COAST = (bytes.fromhex("400000000002dda3"), 52)
FSM4_DRIVE = (bytes.fromhex("40000000001dde62"), 77)


def parse(name: str, addr: int, freq: int, dat: bytes) -> dict:
  cp = CANParser(DBC, [(name, freq)], 0)
  cp.update([(0, [(addr, dat, 0)])])
  return copy.copy(cp.vl[name])


def traction_value(b: int, mode: LongMode) -> int:
  return b - 256 if mode == LongMode.COAST and b > 127 else b


def request(stock: bytes, accel=None, brake=None) -> bytes:
  fsm2 = parse("FSM2", FSM2, 50, stock)
  return create_c1_acc_request(CANPacker(DBC), fsm2, fsm2["ACC_AccelRequest"] if accel is None else accel, brake)[1]


def mode_msg(stock: bytes, accel=None, mode=None) -> bytes:
  return create_c1_acc_mode(CANPacker(DBC), parse("FSM4", FSM4, 40, stock), accel, mode)[1]


@pytest.mark.parametrize("stock", FSM2_FRAMES)
def test_request_copy_is_byte_identical(stock):
  assert request(stock) == stock


@pytest.mark.parametrize("stock", [FSM4_BRAKE[0], FSM4_COAST[0], FSM4_DRIVE[0]])
def test_mode_copy_is_byte_identical(stock):
  assert mode_msg(stock) == stock


@pytest.mark.parametrize("normal,masked", FSM2_MASKED_PAIRS)
def test_masked_copy_is_the_frame_and_mask(normal, masked):
  assert bytes(a & b for a, b in zip(normal, C1_FSM2_MASK, strict=True)) == masked


@pytest.mark.parametrize("raw", range(128))
def test_request_writes_only_the_request_bits(raw):
  for stock in (FSM2_ENGAGE, FSM2_MASKED_PAIRS[1][1]):
    out = request(stock, (raw - 64) * 0.08)
    assert out[7] & 0x7F == raw
    assert out[7] & 0x80 == stock[7] & 0x80  # masked copies stay masked
    assert out[:7] == stock[:7]


def test_request_clamps_to_the_field():
  assert request(FSM2_ENGAGE, -10.)[7] & 0x7F == 0
  assert request(FSM2_ENGAGE, 10.)[7] & 0x7F == 127


def test_brake_sets_both_hydraulic_flags():
  out = request(FSM2_ENGAGE, -1.0, brake=True)
  assert (out[2] ^ FSM2_ENGAGE[2], out[5] ^ FSM2_ENGAGE[5]) == (0x20, 0x20)
  out = request(FSM2_BRAKE, -1.0, brake=False)
  assert (out[2] ^ FSM2_BRAKE[2], out[5] ^ FSM2_BRAKE[5]) == (0x20, 0x20)
  assert request(FSM2_BRAKE, brake=None) == FSM2_BRAKE


@pytest.mark.parametrize("stock,raw,mode", [(*FSM4_BRAKE, LongMode.BRAKE), (*FSM4_COAST, LongMode.COAST), (*FSM4_DRIVE, LongMode.DRIVE)])
def test_mode_and_traction_near_stock(stock, raw, mode):
  out = mode_msg(stock, (raw - 64) * 0.08, mode)
  assert out[:6] == stock[:6] and out[6] == stock[6]
  assert abs(traction_value(out[7], mode) - traction_value(stock[7], mode)) <= 5


def test_traction_range():
  assert c1_traction(-2.0, LongMode.BRAKE) == 0
  assert c1_traction(1.0, LongMode.DRIVE) == 93
  assert c1_traction(-1.0, LongMode.DRIVE) == 0
  assert c1_traction(5.0, LongMode.DRIVE) == 255
  assert c1_traction(-0.5, LongMode.COAST) == (-46 & 0xFF)
  assert c1_traction(0.5, LongMode.COAST) == 0xFF  # never positive in coast
  assert c1_traction(-5.0, LongMode.COAST) == (-127 & 0xFF)


def test_mode_hysteresis():
  assert c1_next_long_mode(LongMode.COAST, -0.56) == LongMode.COAST
  assert c1_next_long_mode(LongMode.COAST, -0.64) == LongMode.BRAKE
  assert c1_next_long_mode(LongMode.BRAKE, -0.08) == LongMode.BRAKE  # brake holds until the request is positive
  assert c1_next_long_mode(LongMode.BRAKE, 0.08) == LongMode.DRIVE
  assert c1_next_long_mode(LongMode.COAST, 0.0) == LongMode.COAST
  assert c1_next_long_mode(LongMode.COAST, 0.08) == LongMode.DRIVE
  assert c1_next_long_mode(LongMode.DRIVE, 0.0) == LongMode.DRIVE
  assert c1_next_long_mode(LongMode.DRIVE, -0.08) == LongMode.COAST


# Drive-and-coast controller against the panda: everything it sends must pass volvo_c1.h
lib = libsafety_py.libsafety
FSM2_DRIVE = bytes.fromhex("b000dd54cfd001c5")
ECM_ACC_ON = bytes.fromhex("7047e6f11a72a71c")  # route 00000041: 0x2C5 with ACC active (SpeedTargetACC 35.5 km/h)
ECM7_ON = bytes.fromhex("5036b293633fd74b")  # 0x2B5, byte 4 bit 0 set while ACC is active  # FSM2_ENGAGE's bytes 0-6, request raw 69 (+0.4)
ECM3_HOLD = bytes.fromhex("a91068fc86e2d1fe")  # 0x145 route 5b: byte0 0xA9 = standstill-hold flag set (0xA1 normal); byte6 D1 checksum, byte7 FE status
FSM4_DRIVE_FRAME = FSM4_DRIVE[0]


def long_params():
  cp = CarInterface.get_non_essential_params(CAR.VOLVO_V40)
  return CarInterface._get_params(cp, CAR.VOLVO_V40, {0: {}, 1: {}, 2: {}}, [], True, False, False)


FSM3_ID = 0x270
FSM3_CLEAN_60 = bytes.fromhex("0000ffff87000000")  # the camera's 0x270 (route 60), no counter or checksum
FSM3_CANCEL_60 = bytes.fromhex("0000ffff87000100")  # with its own ACC cancel (byte 6 bit 0), 69.06-74.09 in route 60's hold
FSM5_ID = 0x355


class Drive:
  def __init__(self, param=18):
    self.cc = CarController(DBCS[CAR.VOLVO_V40], long_params())
    self.c2_hold = False  # CarState.c1_c2_hold, kept between steps as the car's CarState keeps it
    self.tko_hold = False  # CarState.c1_tko_hold, the same
    assert lib.set_safety_hooks(36, param) == 0
    lib.init_tests()
    lib.set_timer(1_000_000)
    lib.set_controls_allowed(True)

  def step(self, accel, request=FSM2_DRIVE, mode=FSM4_DRIVE_FRAME, long_active=True, enabled=True, standstill=False, v_ego=20.,
           lka=False, lead=False, gas=False, brake_msg=None, fsm0=None, a_ego=0., lead_braking=None, stop_braking=False,
           stop_decel=0., plan_ahead=0., plan_accel=None, stopped_lead_decel=0., signal_ahead=0., brake_hold=False,
           resume=False, brake=False, cam_active=True, button=None, ecm=False, feed_speed=False, ecm3=ECM3_HOLD, fsm3=None, fsm5=None,
           brake_light=False, cruise_resume=False, stock_buttons=False, strict=True, brake_pressure=0, long_state=None,
           cam_frame=True):
    if feed_speed:
      for _ in range(3):
        lib.safety_rx_hook(packet(CANPacker(DBC).make_can_msg('VehicleSpeed1', 0, {'VehicleSpeed': (0. if standstill else v_ego) * 3.6})))
    # cam_frame=False: a control cycle without the camera's 0x160/0x280 (they are 50/40 Hz, the controller 100 Hz)
    for addr, dat in ((FSM2, request), (FSM4, mode)) if cam_frame else ():
      lib.safety_rx_hook(packet((addr, dat, 2)))
    if brake_msg is not None:
      lib.safety_rx_hook(packet((BRAKE_MSGS, brake_msg, 0)))
    if fsm3 is not None:
      lib.safety_rx_hook(packet((FSM3_ID, fsm3, 2)))
    if fsm5 is not None:
      lib.safety_rx_hook(packet((FSM5_ID, fsm5, 2)))
    if fsm0 is not None:
      lib.safety_rx_hook(packet((FSM0_ID, fsm0, 2)))
    if button is not None:
      lib.safety_rx_hook(packet((BUTTONS, button, 0)))
    if ecm:
      lib.safety_rx_hook(packet((0x2C5, ECM_ACC_ON, 0)))
      lib.safety_rx_hook(packet((0x2B5, ECM7_ON, 0)))
      lib.safety_rx_hook(packet((0x145, ecm3, 0)))
    buttons = [structs.CarState.ButtonEvent(pressed=True, type=structs.CarState.ButtonEvent.Type.resumeCruise)] if resume else []
    # cruiseState.enabled as CarState sets it: the camera's ACC active, or OP's C2/C3 hold reporting it active
    out = structs.CarState.new_message(standstill=standstill, vEgo=0. if standstill else v_ego, gasPressed=gas, aEgo=a_ego,
                                       brakePressed=brake, buttonEvents=buttons,
                                       cruiseState={'enabled': bool(cam_active or self.c2_hold or self.tko_hold)}).as_reader()
    stock = parse("CCButtons", BUTTONS, 50, button) if (stock_buttons and button is not None) else None
    cs = SimpleNamespace(out=out, c1_lka_torque=0, c1_brake_hold=brake_hold, c1_buttons_stock=stock, c1_lka_on=lka, c1_brake_light=brake_light,
                         c1_brake_pressure=brake_pressure,
                         c1_msg_pscm={'SteeringAngleServo': 0, 'byte0': 0, 'byte3': 0, 'byte4': 0, 'byte7': 0, 'LKAActive': 0},
                         c1_stock_acc_request_frames=[parse("FSM2", FSM2, 50, request)] if cam_frame else [],
                         c1_stock_acc_mode_frames=[parse("FSM4", FSM4, 40, mode)] if cam_frame else [],
                         c1_brake_msg_frames=[] if brake_msg is None else [parse("BrakeMessages", BRAKE_MSGS, 50, brake_msg)],
                         c1_fsm0_frames=[] if fsm0 is None else [parse("FSM0", FSM0_ID, 100, fsm0)],
                         c1_button_frames=[] if button is None else [parse("CCButtons", BUTTONS, 50, button)],
                         c1_cam_acc_active=cam_active, c1_c2_hold=self.c2_hold, c1_tko_hold=self.tko_hold,
                         c1_cam_target=fsm0 is not None and bool(fsm0[7] & 0x01),  # CarState: FSM0 ACCStatusTracking (8f)
                         c1_ecm_acc_frames=[parse("ACC", 0x2C5, 17, ECM_ACC_ON)] if ecm else [],
                         c1_ecm7_frames=[parse("ECM7", 0x2B5, 25, ECM7_ON)] if ecm else [],
                         c1_ecm3_frames=[parse("ECM3", 0x145, 50, ecm3)] if ecm else [],
                         c1_fsm3_frames=[] if fsm3 is None else [parse("FSM3", FSM3_ID, 36, fsm3)],
                         c1_fsm5_frames=[] if fsm5 is None else [parse("FSM5", FSM5_ID, 10, fsm5)])
    cc = structs.CarControl.new_message(longActive=long_active, enabled=enabled)
    cc.cruiseControl.resume = cruise_resume
    cc.actuators.accel = accel
    if long_state is not None:
      cc.actuators.longControlState = long_state
    cc.hudControl.leadVisible = lead
    from opendbc.car.volvo.carcontroller import C1Plan
    self.cc.c1_plan = C1Plan(lead if lead_braking is None else lead_braking, stop_braking, stop_decel, plan_ahead,
                             accel if plan_accel is None else plan_accel, stopped_lead_decel, signal_ahead)
    _, sends = self.cc.update(cc.as_reader(), cs, 0)
    self.c2_hold = cs.c1_c2_hold
    self.tko_hold = cs.c1_tko_hold
    long_sends = self.long_sends = [(a, d, b) for a, d, b in sends if a in (FSM2, FSM4)]
    self.cancels = [(a, d, b) for a, d, b in sends if a == BUTTONS]
    self.relays = [(a, d, b) for a, d, b in sends if a in (BRAKE_MSGS, FSM0_ID, 0x2C5, 0x2B5, 0x145, FSM3_ID, FSM5_ID)]
    self.refused = []  # strict=False: the panda's refusals recorded instead of failing the step
    # when the ECM drops ACC the panda drops the controls, so OP's long/cancel tx on that same frame is refused too
    # (route a5 441/499: longActive fell one frame after the drop) - record it under strict=False, as for the relays
    for msg in long_sends + self.cancels + self.relays:
      if not lib.safety_tx_hook(packet(msg)):
        assert not strict, msg
        self.refused.append(msg)
    return {a: d for a, d, _ in long_sends}


def test_controller_capped_to_camera_and_accepted():
  drive = Drive()
  for _ in range(200):
    out = drive.step(1.0)
  assert CarControllerParams.C1_LONG_CAMERA_CAP
  assert out[FSM2][7] & 0x7F == 69  # held to the camera's +0.4
  assert out[FSM4][6] & 0x3 == LongMode.DRIVE


def test_controller_never_brakes():
  # step 2a's own braking faulted stock ACC (route 00000013, 207 s): OP holds at its coast floor, no flags, no brake mode
  drive = Drive()
  for _ in range(300):
    out = drive.step(-3.0)
  assert (out[FSM2][7] & 0x7F) - 64 == -6  # -0.48
  assert out[FSM2][2] & 0x20 == 0 and out[FSM2][5] & 0x20 == 0
  assert out[FSM4][6] & 0x3 == LongMode.COAST


def test_controller_coasts_through_camera_engine_braking():
  # route 00000012 at 25 s: the camera flips 0x280 between coast and brake mode without the hydraulic flags (engine
  # braking). OP's request ramps down once without restarts, never with the flags; the camera's brake mode goes out as is.
  fsm2_coast = request(FSM2_ENGAGE, -0.16)
  drive = Drive()
  requests = []
  for i in range(150):
    mode = FSM4_BRAKE[0] if (i // 5) % 2 else FSM4_COAST[0]
    out = drive.step(-0.8, request=fsm2_coast, mode=mode)
    requests.append((out[FSM2][7] & 0x7F) - 64)
    assert out[FSM2][2] & 0x20 == 0 and out[FSM2][5] & 0x20 == 0
    if mode == FSM4_BRAKE[0]:
      assert out[FSM4] == FSM4_BRAKE[0]
    else:
      assert out[FSM4][6] & 0x3 == LongMode.COAST
  assert all(b <= a for a, b in zip(requests, requests[1:], strict=False))
  assert requests[-1] == -6


def test_controller_hands_standstill_to_camera():
  # the camera made this stop (it no longer asks to drive): at the standstill its frames go out, no cancel
  fsm2_zero = request(FSM2_ENGAGE, 0.)
  drive = Drive()
  for _ in range(300):
    drive.step(-3.0, request=fsm2_zero, v_ego=2.)
  assert drive.step(-3.0, request=fsm2_zero, standstill=True) == {FSM2: fsm2_zero, FSM4: FSM4_DRIVE_FRAME}
  assert not drive.cancels


def test_handoff_cancels_acc_when_op_would_stop_against_the_camera():
  # slow, OP braking, the camera asking to accelerate (+0.4): OP cancels stock ACC and keeps its own frames
  drive = Drive()
  for _ in range(CarControllerParams.C1_LONG_HANDOFF_PERSIST_FRAMES - 1):
    drive.step(-1.0, v_ego=3.)
    assert not drive.cancels  # the stop wish has to last 0.5 s
  drive.step(-1.0, v_ego=3.)
  assert drive.cancels and drive.cancels[0][1][7] == 0x10 and drive.cancels[0][2] == 0
  sent = 0
  for _ in range(30):
    out = drive.step(-1.0, v_ego=2.)
    sent += len(drive.cancels)
  assert sent == 30  # every frame while latched, so the camera's relay stays in its window
  assert (out[FSM2][7] & 0x7F) - 64 < 0  # OP's braking, not the camera's +0.4


def test_handoff_keeps_op_frames_at_standstill():
  drive = Drive()
  for _ in range(70):  # latched after 0.5 s, still within C1_LONG_HANDOFF_MAX_FRAMES of cancels
    drive.step(-1.0, v_ego=3.)
  out = drive.step(-1.0, standstill=True)
  assert (out[FSM2][7] & 0x7F) - 64 == -6 and out[FSM2][2] & 0x20 == 0  # still OP's coast, never the camera's +0.4
  assert out[FSM4][6] & 0x3 == LongMode.COAST


def test_handoff_ends_when_acc_is_off():
  drive = Drive()
  drive.step(-1.0, v_ego=3.)
  assert drive.step(-1.0, long_active=False, enabled=False) == {}
  drive.step(0.3, v_ego=20.)
  assert not drive.cancels


# route 00000026 at 506.6 s: at the engage the camera sent ACC_Mode 3 (traction counting down 32 -> 3) for 0.4 s, then drive
FSM2_ENGAGE_26 = bytes.fromhex("b000dd5730d001cb")
FSM4_MODE3 = [bytes.fromhex(h) for h in ("40000000002adf20", "40000000002adf1e", "400000000029df18", "400000000029df03")]
FSM4_AFTER_MODE3 = bytes.fromhex("400000000029defe")


def test_unknown_camera_mode_passes_the_camera_frames():
  # it crashed card (ValueError: 3 is not a valid LongMode): no frames went out, the panda still blocked the camera's,
  # and the camera latched its ACC fault 1.5 s later
  drive = Drive()
  for _ in range(20):
    drive.step(0.3, v_ego=9.4)
  for mode3 in FSM4_MODE3:
    out = drive.step(0.3, request=FSM2_ENGAGE_26, mode=mode3, v_ego=9.4)
    assert out == {FSM2: FSM2_ENGAGE_26, FSM4: mode3}  # unchanged, as the panda allows
  assert drive.cc.c1_cam_mode in tuple(LongMode)
  out = drive.step(0.3, request=FSM2_ENGAGE_26, mode=FSM4_AFTER_MODE3, v_ego=9.4)
  assert out[FSM4][6] & 0x3 in (LongMode.COAST, LongMode.DRIVE)  # OP's own frames again


def test_handoff_gives_up_when_acc_stays_on():
  # route 00000025: ACC ignored 194 cancels over 19 s. One second of cancels, then none until ACC is off
  drive = Drive()
  sent = 0
  for _ in range(500):
    drive.step(-1.0, v_ego=3.)
    sent += len(drive.cancels)
  assert sent == CarControllerParams.C1_LONG_HANDOFF_MAX_FRAMES
  drive.step(-1.0, long_active=False, enabled=False)
  for _ in range(CarControllerParams.C1_LONG_HANDOFF_PERSIST_FRAMES):
    drive.step(-1.0, v_ego=3.)
  assert drive.cancels  # a new engagement gets a new handoff


@pytest.mark.parametrize("kwargs", [
  dict(accel=-2.0, standstill=True),  # route 00000025 at 333.9 s: held by ACC, the lead pulls away, OP's planner still stopped
  dict(accel=-2.0, v_ego=0.3),  # creeping
  dict(accel=-1.0, v_ego=5.),  # above 14 km/h
  dict(accel=-0.2, v_ego=3.),  # only gentle coasting
  dict(accel=-0.46, v_ego=1.7),  # route 00000020 at 109.6 s: the lead pulls away, OP's planner lags behind
  dict(accel=-1.0, v_ego=3., request=request(FSM2_ENGAGE, 0.)),  # the camera isn't asking to accelerate
  dict(accel=-1.0, v_ego=3., request=FSM2_BRAKE, mode=FSM4_BRAKE[0]),  # the camera is braking
  dict(accel=-1.0, v_ego=3., long_active=False),  # override
])
def test_no_handoff(kwargs):
  drive = Drive()
  for _ in range(150):
    drive.step(**kwargs)
    assert not drive.cancels


def test_no_handoff_on_a_brief_stop_wish():
  drive = Drive()
  for _ in range(3):
    for _ in range(CarControllerParams.C1_LONG_HANDOFF_PERSIST_FRAMES - 10):
      drive.step(-1.0, v_ego=3.)
    for _ in range(5):
      drive.step(-0.5, v_ego=3.)  # the wish lapses: the count starts again
      assert not drive.cancels
  assert not drive.cc.c1_handoff


def test_no_handoff_right_after_the_camera_braked():
  # route 00000027 at 33.97 s: the camera braked hard for the lead, let go as it pulled away (asking to go again),
  # and OP's output, still catching up, stayed below -0.8 a little longer. Within 1 s of the camera's braking: no
  # handoff, however long OP's wish lasts; after that a real stop wish still hands over.
  drive = Drive()
  for _ in range(100):
    drive.step(-2.0, request=FSM2_BRAKE, mode=FSM4_BRAKE[0], v_ego=3.)
  sent = 0
  for _ in range(CarControllerParams.C1_LONG_HANDOFF_CAM_GRACE_FRAMES - 1):
    drive.step(-1.0, v_ego=3.)
    sent += len(drive.cancels)
  assert sent == 0
  for _ in range(CarControllerParams.C1_LONG_HANDOFF_PERSIST_FRAMES + 5):
    drive.step(-1.0, v_ego=3.)
    sent += len(drive.cancels)
  assert sent > 0


def test_controller_jerk_limited():
  # starts from the camera's +0.4, then down at 4 m/s^3 (0.04 per 10 ms step)
  drive = Drive()
  for _ in range(10):
    out = drive.step(-3.0)
  assert out[FSM2][7] & 0x7F == 64


def test_controller_passes_camera_braking_unchanged():
  drive = Drive()
  drive.step(0.5)
  out = drive.step(0.5, request=FSM2_BRAKE, mode=FSM4_BRAKE[0])
  assert out == {FSM2: FSM2_BRAKE, FSM4: FSM4_BRAKE[0]}


def test_controller_silent_when_disengaged():
  drive = Drive()
  assert drive.step(0.5, long_active=False, enabled=False) == {}


def test_controller_relays_camera_in_an_override():
  drive = Drive()
  drive.step(1.0)
  assert drive.step(1.0, long_active=False) == {FSM2: FSM2_DRIVE, FSM4: FSM4_DRIVE_FRAME}


def test_controller_takes_over_after_camera_braking_within_limits():
  drive = Drive()
  drive.step(0.5)
  drive.step(0.5, request=FSM2_BRAKE, mode=FSM4_BRAKE[0])  # camera at -2.4 with the brake flags
  out = drive.step(0.5)  # the camera drives again: OP ramps from its own floor, not the camera's -2.4
  assert (out[FSM2][7] & 0x7F) - 64 == -6
  assert out[FSM2][2] & 0x20 == 0 and out[FSM4][6] & 0x3 == LongMode.COAST


# Brake test (brake-test branch): flag file + LKA switch flip -> fixed -1.0 brake request with the flags, panda param 50
def set_depth(monkeypatch, text):
  depth = CarControllerParams.C1_BRAKE_TEST_DEPTHS[text]
  monkeypatch.setattr(CarController, "_c1_brake_test_flag", staticmethod(lambda: (True, depth)))


@pytest.fixture
def flag_file(monkeypatch):
  set_depth(monkeypatch, "1.0")


def brake_test(drive, frames, **kwargs):
  kwargs = {"v_ego": 15., **kwargs}
  for _ in range(5):
    drive.step(0.3, v_ego=kwargs["v_ego"])
  out = None
  for _ in range(frames):
    out = drive.step(0.3, lka=True, **kwargs)
  return out


def braking(out) -> bool:
  return bool(out[FSM2][2] & 0x20 and out[FSM2][5] & 0x20 and out[FSM4][6] & 0x3 == LongMode.BRAKE)


def test_brake_test_param_on_this_branch():
  assert long_params().safetyConfigs[0].safetyParam == 50


def test_brake_test_runs_on_lka_flip(flag_file):
  drive = Drive(param=50)
  out = brake_test(drive, 60)
  assert braking(out) and out[FSM4][7] == 0
  counts = (out[FSM2][7] & 0x7F) - 64
  assert -12 < counts < 0  # still ramping in at 1 m/s^3 from the camera's +0.4
  out = brake_test(drive, 250)
  assert (out[FSM2][7] & 0x7F) - 64 == -16  # -1.25 from the brake table for -1.0, OP's planner wanting +0.3 is ignored


def test_brake_test_flag_file_text(monkeypatch, tmp_path):
  flag = tmp_path / "volvo_c1_brake_test"
  monkeypatch.setattr(CarControllerParams, "C1_BRAKE_TEST_FLAG", str(flag))
  depths = CarControllerParams.C1_BRAKE_TEST_DEPTHS
  assert CarController._c1_brake_test_flag() == (False, depths["1.0"])
  for text, depth in (("", "1.0"), ("1.0\n", "1.0"), ("1.5", "1.5"), ("2.0", "2.0")):
    flag.write_text(text)
    assert CarController._c1_brake_test_flag() == (True, depths[depth])
  flag.write_text("3.0")  # not a depth: no test
  assert not CarController._c1_brake_test_flag()[0]


@pytest.mark.parametrize("text, counts, drop_kph", [("1.5", -22, 20), ("2.0", -27, 30)])
def test_deeper_brake_test(monkeypatch, text, counts, drop_kph):
  # step 2c stage 1: the brake table's request for -1.5 (-1.75) and -2.0 (-2.2), accepted by the panda (floor -28)
  set_depth(monkeypatch, text)
  drive = Drive(param=50)
  out = brake_test(drive, 250, v_ego=16.)
  assert braking(out) and (out[FSM2][7] & 0x7F) - 64 == counts
  assert drive.cc.c1_bt_accel == float("-" + text)
  # its own end drop: still running just above it, over just below it
  v0 = drive.cc.c1_bt_v0
  out = drive.step(0.3, v_ego=v0 - (drop_kph - 1) / 3.6, lka=True)
  assert drive.cc.c1_bt_active
  # 0x280 byte 5 stays within 15 km/h of the current speed, as the panda allows
  v = v0 - (drop_kph - 1) / 3.6
  assert out[FSM4][5] >= int((v - CarControllerParams.C1_BRAKE_TARGET_DROP) * 3.6) - 1
  out = drive.step(0.3, v_ego=v0 - (drop_kph + 1) / 3.6, lka=True)
  assert not drive.cc.c1_bt_active


def test_minus_2_brake_test_runs_6_s_and_stops_below_25_kmh(monkeypatch):
  # route 00000028: at -2.0 the pressure often came after 2.2-2.4 s, so the test runs up to 6 s (or 30 km/h)
  set_depth(monkeypatch, "2.0")
  drive = Drive(param=50)
  brake_test(drive, 550, v_ego=18.)  # 5.5 s, speed held for the test
  assert drive.cc.c1_bt_active
  brake_test(drive, 60, v_ego=18.)
  assert not drive.cc.c1_bt_active  # 6 s
  drive = Drive(param=50)
  brake_test(drive, 100, v_ego=10.)
  assert drive.cc.c1_bt_active
  drive.step(0.3, v_ego=6.9, lka=True)  # below 25 km/h
  assert not drive.cc.c1_bt_active


def test_minus_2_eases_off_instead_of_letting_go(monkeypatch):
  # route 00000029 ("grabby"): at -2.0 a 0.4 overshoot dropped the flags. Now the request eases off (up to 1.0) and the
  # flags only drop at 0.6 too hard, coming back within 0.2 of the target
  set_depth(monkeypatch, "2.0")
  drive = Drive(param=50)
  brake_test(drive, 400, v_ego=18.)
  out = None
  for _ in range(50):
    out = drive.step(0.3, v_ego=18., lka=True, a_ego=-2.5)
  counts = (out[FSM2][7] & 0x7F) - 64
  assert braking(out) and not drive.cc.c1_bt_release and -22 <= counts <= -19  # -2.2 eased by 0.5
  out = drive.step(0.3, v_ego=18., lka=True, a_ego=-2.65)
  assert drive.cc.c1_bt_release and out[FSM2][2] & 0x20 == 0
  drive.step(0.3, v_ego=18., lka=True, a_ego=-2.25)
  assert drive.cc.c1_bt_release  # not yet within 0.2
  drive.step(0.3, v_ego=18., lka=True, a_ego=-2.15)
  assert not drive.cc.c1_bt_release


def test_deep_request_builds_slower_past_minus_1_75(monkeypatch):
  set_depth(monkeypatch, "2.0")
  drive = Drive(param=50)
  brake_test(drive, 1, v_ego=18.)
  reqs = []
  for _ in range(250):
    reqs.append(drive.step(0.3, v_ego=18., lka=True)[FSM2][7] & 0x7F)
  counts = [r - 64 for r in reqs]
  t_175 = next(i for i, c in enumerate(counts) if c <= -22)  # -1.76
  t_22 = next(i for i, c in enumerate(counts) if c <= -27)  # -2.16
  assert (t_22 - t_175) * 0.01 >= 0.7  # 0.4 m/s^2 at 0.5 m/s^3 (was 1 m/s^3: 0.4 s)


def test_minus_1_shaping_unchanged():
  CC = CarController
  assert CC._c1_brake_release(-1.0, -1.29, False) is False and CC._c1_brake_release(-1.0, -1.31, False) is True
  assert CC._c1_brake_release(-1.0, -1.15, True) is True and CC._c1_brake_release(-1.0, -1.05, True) is False  # back above -1.1
  assert abs(CC._c1_brake_request(-1.0, -2.0) - (-1.25 + 0.5)) < 1e-6  # ease capped at 0.5


def test_brake_test_quick_onset(flag_file):
  # fast through the engine-braking zone, then 1 m/s^3: from the camera's +0.4 the request is at -0.5 within ~0.26 s
  drive = Drive(param=50)
  for _ in range(5):
    drive.step(0.3, v_ego=15.)
  for _ in range(30):
    out = drive.step(0.3, v_ego=15., lka=True)
  assert (out[FSM2][7] & 0x7F) - 64 <= -6  # past -0.48 after 0.3 s (at 1 m/s^3 it would still be near +0.1)
  for _ in range(45):
    out = drive.step(0.3, v_ego=15., lka=True)
  assert -16 < (out[FSM2][7] & 0x7F) - 64 <= -10  # then on the slow ramp


def test_brake_test_eases_off_when_braking_too_hard(flag_file):
  drive = Drive(param=50)
  brake_test(drive, 250)
  out = None
  for _ in range(100):
    out = drive.step(0.3, v_ego=15., lka=True, a_ego=-1.25)  # 0.25 harder than the target, under the limiter
  counts = (out[FSM2][7] & 0x7F) - 64
  assert braking(out) and -16 < counts <= -12  # eased by 1.0 * 0.25
  assert drive.cc.c1_bt_active


def test_brake_test_ends_after_max_time(flag_file):
  drive = Drive(param=50)
  out = brake_test(drive, round(CarControllerParams.C1_BRAKE_TEST_MAX_S / 0.01) + 20)
  assert not drive.cc.c1_bt_active and not braking(out)


@pytest.mark.parametrize("kwargs", [{"lead": True}, {"gas": True}])
def test_brake_test_needs_a_clear_road(flag_file, kwargs):
  drive = Drive(param=50)
  out = brake_test(drive, 60, **kwargs) if "gas" not in kwargs else None
  if "gas" in kwargs:
    brake_test(drive, 20)
    assert drive.cc.c1_bt_active
    drive.step(0.3, v_ego=15., lka=True, gas=True, long_active=False)
    assert not drive.cc.c1_bt_active
  else:
    assert not drive.cc.c1_bt_active and not braking(out)


def test_brake_test_sends_its_end_speed_as_the_target(flag_file):
  # 0x280 byte 5 (SpeedTarget): the camera drives with target 60, OP brakes from 54 km/h towards 54 - 15 = 39
  fsm4_60 = FSM4_DRIVE_FRAME[:5] + bytes([60]) + FSM4_DRIVE_FRAME[6:]
  drive = Drive(param=50)
  for _ in range(5):
    drive.step(0.3, v_ego=15., mode=fsm4_60)
  out = None
  for _ in range(60):
    out = drive.step(0.3, v_ego=15., lka=True, mode=fsm4_60)
  assert braking(out) and out[FSM4][5] == 39


def test_brake_test_target_over_camera_engine_braking(flag_file):
  # the camera's brake mode without flags (engine braking) mid-test: OP's brake frame with its target still goes out
  engine_brake_60 = FSM4_BRAKE[0][:5] + bytes([60]) + FSM4_BRAKE[0][6:]  # brake mode, no flags, cruising target
  drive = Drive(param=50)
  brake_test(drive, 60)
  out = drive.step(0.3, v_ego=15., lka=True, mode=engine_brake_60)
  assert braking(out) and out[FSM4][5] == 39  # OP's end speed, not the camera's 60
  out = drive.step(0.3, v_ego=15., lka=True, mode=FSM4_BRAKE[0])
  assert out[FSM4][5] == FSM4_BRAKE[0][5]  # the camera's 21 is already lower: kept


def test_brake_test_needs_the_flag_file():
  drive = Drive(param=50)
  out = brake_test(drive, 60)
  assert not drive.cc.c1_bt_active and not braking(out)


def test_brake_test_needs_speed(flag_file):
  drive = Drive(param=50)
  for _ in range(5):
    drive.step(0.3, v_ego=7.)
  out = None
  for _ in range(60):
    out = drive.step(0.3, v_ego=7., lka=True)
  assert not drive.cc.c1_bt_active and not braking(out)


# Test 2: the car's 0x1B0 relayed to the camera with the ACC braking status and pressures zeroed (route 00000019 frames)
BRAKE_ACC = bytes.fromhex("fc33a5020024c000")
BRAKE_NONE = bytes.fromhex("fc00a0000000c000")


def test_brake_test_relays_0x1b0_masked_to_the_camera(flag_file):
  drive = Drive(param=50)
  for _ in range(5):
    drive.step(0.3, v_ego=15., brake_msg=BRAKE_NONE)
  for _ in range(60):
    drive.step(0.3, v_ego=15., lka=True, brake_msg=BRAKE_ACC)
  relays = [r for r in drive.relays if r[0] == BRAKE_MSGS]
  assert drive.cc.c1_bt_active and len(relays) == 1
  _, dat, bus = relays[0]
  assert bus == 2 and dat[2] & 0x7 == 0 and dat[1] == 0 and dat[5] == 0 and dat[0] & 0x3 == 0
  assert dat[0] & 0xFC == BRAKE_ACC[0] & 0xFC and dat[3] == BRAKE_ACC[3] and dat[6:] == BRAKE_ACC[6:]


def test_relay_copies_frames_unchanged_when_not_acc_braking(flag_file):
  drive = Drive(param=50)
  brake_test(drive, 30)
  drive.step(0.3, v_ego=15., lka=True, brake_msg=BRAKE_NONE)
  assert [r[1] for r in drive.relays if r[0] == BRAKE_MSGS] == [BRAKE_NONE]


def test_relay_stops_after_the_test(flag_file):
  drive = Drive(param=50)
  for _ in range(5):
    drive.step(0.3, v_ego=15., brake_msg=BRAKE_NONE)
  for _ in range(round(CarControllerParams.C1_BRAKE_TEST_MAX_S / 0.01) + 5):
    drive.step(0.3, v_ego=15., lka=True, brake_msg=BRAKE_ACC)
  assert not drive.cc.c1_bt_active
  for _ in range(CarControllerParams.C1_BRAKE_TEST_RELAY_TAIL_FRAMES + 2):
    drive.step(0.3, v_ego=15., lka=True, brake_msg=BRAKE_NONE)
  assert not drive.relays


def test_no_relay_without_the_test():
  drive = Drive(param=50)
  for _ in range(50):
    drive.step(0.3, v_ego=15., brake_msg=BRAKE_ACC)
    assert not drive.relays


# Test 3: overshoot limiter and FSM0 ACCStatusTracking while OP brakes
FSM0_ACTIVE = bytes.fromhex("b1906f000000638e")


def test_overshoot_drops_and_reapplies_the_flags(flag_file):
  drive = Drive(param=50)
  out = brake_test(drive, 60, brake_msg=BRAKE_ACC, a_ego=-1.0)
  assert braking(out)
  out = drive.step(0.3, v_ego=15., lka=True, brake_msg=BRAKE_ACC, a_ego=-1.6)  # 0.6 harder than asked
  assert drive.cc.c1_bt_active and drive.cc.c1_bt_release
  assert out[FSM2][2] & 0x20 == 0 and out[FSM2][5] & 0x20 == 0  # flags off, pressure can release
  out = drive.step(0.3, v_ego=15., lka=True, brake_msg=BRAKE_NONE, a_ego=-1.2)
  assert drive.cc.c1_bt_release  # not yet back within 0.1 of the request
  out = drive.step(0.3, v_ego=15., lka=True, brake_msg=BRAKE_NONE, a_ego=-1.05)
  assert not drive.cc.c1_bt_release and braking(out)


def test_fsm0_relayed_with_tracking_while_op_brakes(flag_file):
  drive = Drive(param=50)
  for _ in range(5):
    drive.step(0.3, v_ego=15., fsm0=FSM0_ACTIVE)
  for _ in range(60):
    drive.step(0.3, v_ego=15., lka=True, brake_msg=BRAKE_ACC, fsm0=FSM0_ACTIVE)
  fsm0 = [r for r in drive.relays if r[0] == FSM0_ID]
  assert len(fsm0) == 1 and fsm0[0][2] == 0 and fsm0[0][1] == FSM0_ACTIVE[:7] + bytes([FSM0_ACTIVE[7] | 1])


def test_no_fsm0_relay_without_the_test():
  drive = Drive(param=50)
  for _ in range(30):
    drive.step(0.3, v_ego=15., fsm0=FSM0_ACTIVE)
    assert not drive.relays


# Step 2b: OP's planner braking behind a lead (flag file C1_OP_BRAKE_FLAG), same panda permission as the brake test
@pytest.fixture
def op_flag(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path == CarControllerParams.C1_OP_BRAKE_FLAG)


def op_brake(drive, frames, accel=-1.5, **kwargs):
  out = None
  for _ in range(frames):
    out = drive.step(accel, **{"v_ego": 15., "lead": True, **kwargs})
  return out


def test_op_brake_behind_a_lead(op_flag):
  drive = Drive(param=50)
  out = op_brake(drive, 200)
  assert drive.cc.c1_ob_active and braking(out) and out[FSM4][7] == 0
  assert (out[FSM2][7] & 0x7F) - 64 == -22  # the planner's -1.5, at the step 2c cap (-1.75 request)
  assert out[FSM4][5] <= 39  # target speed 54 - 15 km/h


def test_op_brake_capped_at_minus_1_5(op_flag):
  # step 2c stage 2: OP's own braking goes to -1.5 actual at most; firmer is the camera's
  drive = Drive(param=50)
  out = op_brake(drive, 300, accel=-1.9)  # more than -2.0 goes deeper (test_deeper_braking_when_needed)
  assert braking(out) and (out[FSM2][7] & 0x7F) - 64 == -22


def test_op_brake_follows_a_milder_planner(op_flag):
  drive = Drive(param=50)
  out = op_brake(drive, 200, accel=-0.75)
  assert braking(out) and (out[FSM2][7] & 0x7F) - 64 == -12  # -0.96 request from the table for -0.75


@pytest.mark.parametrize("kwargs", [{"lead": False}, {"v_ego": 4.}, {"accel": -0.3}, {"gas": True}])
def test_no_op_brake(op_flag, kwargs):
  drive = Drive(param=50)
  out = op_brake(drive, 200, **kwargs)
  assert not drive.cc.c1_ob_active and not braking(out)


def test_no_op_brake_slowing_for_the_set_speed(op_flag):
  # route 00000021 at 198 s: lead steady 42 m ahead, the planner slowing for the FSM's 40 km/h sign (source cruise)
  drive = Drive(param=50)
  out = op_brake(drive, 200, lead_braking=False)
  assert not drive.cc.c1_ob_active and not braking(out)


def test_op_brake_ramps_out_when_the_planner_stops_following_the_lead(op_flag):
  drive = Drive(param=50)
  op_brake(drive, 200)
  # held C1_OP_LEAD_HOLD_FRAMES while the plan still brakes, then -1.75 -> -0.48 at 2 m/s^3 takes ~0.65 s
  op_brake(drive, CarControllerParams.C1_OP_LEAD_HOLD_FRAMES + 90, lead_braking=False)
  out = op_brake(drive, 1, lead_braking=False)
  assert not drive.cc.c1_ob_active and not braking(out)


def test_no_op_brake_without_the_flag():
  drive = Drive(param=50)
  out = op_brake(drive, 200)
  assert not drive.cc.c1_ob_active and not braking(out)


def test_op_brake_hands_to_the_camera_braking(op_flag):
  drive = Drive(param=50)
  op_brake(drive, 100)
  out = drive.step(-1.5, request=FSM2_BRAKE, mode=FSM4_BRAKE[0], v_ego=15., lead=True)
  assert out == {FSM2: FSM2_BRAKE, FSM4: FSM4_BRAKE[0]}


def test_op_brake_ramps_out_when_the_lead_goes(op_flag):
  drive = Drive(param=50)
  op_brake(drive, 200)
  out = op_brake(drive, CarControllerParams.C1_OP_LEAD_HOLD_FRAMES + 30, lead=False)
  assert drive.cc.c1_ob_active  # held, then still ramping back up at 2 m/s^3 (-1.75 -> -0.48 takes ~0.65 s)
  out = op_brake(drive, 50, lead=False)
  assert not drive.cc.c1_ob_active and not braking(out)
  assert (out[FSM2][7] & 0x7F) - 64 >= -6  # back on the coast floor


def test_op_brake_overshoot_release(op_flag):
  drive = Drive(param=50)
  op_brake(drive, 200)
  # route 00000032 at 230.5 s: flags dropped at 0.36 past the target vented the pressure for 2 s. Now only eased up
  # to C1_OP_BRAKE_OVERSHOOT (0.8) past it
  out = op_brake(drive, 1, a_ego=-2.2)  # 0.7 harder than the -1.5 target: eased off, flags kept
  assert not drive.cc.c1_ob_release and braking(out)
  out = op_brake(drive, 1, a_ego=-2.4)  # 0.9 harder
  assert drive.cc.c1_ob_release and out[FSM2][2] & 0x20 == 0
  out = op_brake(drive, 1, a_ego=-1.45)
  assert not drive.cc.c1_ob_release and braking(out)


# Resume Assist (route 00000024): the car's CCButtons pairs, byte 0 toggling, as the CEM sent them while ACC held
CEM_BUTTONS = [bytes.fromhex("f9b1906f00008000"), bytes.fromhex("f8b1906f00008000")]
HOLD = bytes.fromhex("0000e10000000000")  # 0x1B0: status 1, hold flag (byte 2 bit 6)


FSM3_LEAD = bytes.fromhex("00000a8c87000000")  # the camera's 0x270 with a lead (bytes 2-3 not ffff)


def resume_burst(cam=lambda frame: (True, FSM3_LEAD), request_from=0, block_from=45):
  """Resume Assist's request in a stock hold, 45 frames. cam(frame) -> (0x30 tracking bit, this frame's 0x270): E4's camera lock
  (handoff 0.62). Returns {bus: [pressed frames sent]}, every one accepted by volvo_c1.h."""
  cc = CarController(DBCS[CAR.VOLVO_V40], CarInterface.get_params(CAR.VOLVO_V40, {i: {} for i in range(8)}, [], False, False, False))
  parser = CANParser(DBCS[CAR.VOLVO_V40][Bus.pt], [('CCButtons', 0)], 0)
  assert lib.set_safety_hooks(36, 2) == 0
  lib.init_tests()
  lib.set_timer(1_000_000)
  lib.safety_rx_hook(packet((0x30, bytes.fromhex("b1906f000000638f"), 2)))  # FSM0: ACC on and active
  lib.safety_rx_hook(packet((BRAKE_MSGS, HOLD, 0)))
  lib.set_controls_allowed(True)
  control = structs.CarControl.new_message(enabled=True)
  idle = structs.CarControl.new_message(enabled=True)
  control.cruiseControl.resume = True
  out = structs.CarState.new_message(standstill=True)
  out.cruiseState.enabled = True
  sent = {0: [], 2: []}
  fwd_blocked = []
  for frame in range(45):
    lib.set_timer(1_000_000 + frame * 10_000)
    lib.safety_rx_hook(packet((0xF5, bytes([0, 0, 0, 0x40, 0, 0, 0, 0]), 0)))  # the brake light off (Resume needs it fresh)
    cem = [CEM_BUTTONS[frame // 8 % 2]] if frame % 8 == 0 else []
    for dat in cem:
      lib.safety_rx_hook(packet((BUTTONS, dat, 0)))
    parser.update([(frame * 10_000_000, [(BUTTONS, dat, 0) for dat in cem])])
    frames = [{k: int(v[i]) for k, v in parser.vl_all['CCButtons'].items()} for i in range(len(parser.vl_all['CCButtons']['byte0']))]
    cc.c1_plan.resume_blocked = frame >= block_from
    tracking, fsm3 = cam(frame)
    cs = SimpleNamespace(out=out.as_reader(), c1_brake_hold=True, c1_buttons_stock=frames[-1] if frames else cc_stock(parser),
                         c1_button_frames=frames, c1_cam_target=tracking,
                         c1_fsm3_frames=[] if fsm3 is None else [parse("FSM3", FSM3_ID, 36, fsm3)])
    sends = []
    cc._c1_resume_buttons((control if frame >= request_from else idle).as_reader(), cs, sends)
    cc.frame += 1
    for addr, dat, bus in sends:
      assert addr == BUTTONS and dat[7] == 0x20
      assert lib.safety_tx_hook(packet((addr, dat, bus))), (frame, bus, dat.hex())
      sent[bus].append(dat)
    fwd_blocked.append(lib.safety_fwd_hook(0, BUTTONS) == -1)
  return sent, fwd_blocked


def test_stop_revokes_resume_during_a_burst():
  sent, _ = resume_burst(block_from=3)
  assert len(sent[0]) == 3 and len(sent[2]) == 1


def test_resume_reaches_the_car_and_the_camera():
  sent, fwd_blocked = resume_burst()
  assert len(sent[0]) == CarControllerParams.C1_RESUME_HOLD_FRAMES  # one 0.3 s burst on the car side
  assert all(d[1:4] == bytes.fromhex("b1906f") for d in sent[0])  # the stock shape, never the plain frame
  assert {d[0] for d in sent[2]} == {0xF9, 0xF8} and len(sent[2]) == 4  # each car frame during the burst, relayed pressed
  assert all(fwd_blocked[:CarControllerParams.C1_RESUME_HOLD_FRAMES])  # meanwhile the car's unpressed frames stay off the camera bus
  assert not fwd_blocked[-1]  # and reach it again once the burst is over


@pytest.mark.parametrize("cam,request_from", [
  (lambda frame: (False, FSM3_LEAD), 0),  # 8e: the camera has no target (9b/9d at the press)
  (lambda frame: (True, FSM3_CLEAN_60), 0),  # 0x270 ffff: no lead
  (lambda frame: (frame != 3, FSM3_LEAD), 10),  # one dropout earlier in the hold: never this hold, though locked again
  (lambda frame: (True, FSM3_LEAD if frame != 3 else FSM3_CLEAN_60), 10),  # one 0x270 ffff earlier in the hold
], ids=["8e", "270_ffff", "8f_dropout_before", "270_dropout_before"])
def test_resume_assist_needs_the_camera_locked_all_hold(cam, request_from):
  # E4 (handoff 0.62): Resume Assist presses only with 0x30 8f AND a 0x270 lead on every frame of the hold
  sent, _ = resume_burst(cam, request_from)
  assert not sent[0] and not sent[2]


@pytest.mark.parametrize("cam", [lambda frame: (frame < 5, FSM3_LEAD), lambda frame: (True, FSM3_LEAD if frame < 5 else FSM3_CLEAN_60)],
                         ids=["8f_lost", "270_lost"])
def test_resume_assist_burst_stops_when_the_camera_loses_its_target(cam, monkeypatch):
  logs = logs_of(monkeypatch)
  sent, _ = resume_burst(cam)
  assert len(sent[0]) == 5  # frames 0-4 pressed, none after the lock went
  assert any("volvo_c1_resume_assist burst stopped after 5 frames" in m for m in logs)


def cc_stock(parser):
  return {k: int(v) for k, v in parser.vl['CCButtons'].items()}


# Step 5 phase B: OP Braking for stops (its own flag file), while controlsd says the plan slows for a stop
@pytest.fixture
def stop_flag(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path == CarControllerParams.C1_OP_STOP_BRAKE_FLAG)


def stop_brake(drive, frames, accel=-1.5, **kwargs):
  # a stop OP brakes for has a stopDecel: only it opens a stop on its own (+ 0.01 for float32), never the planner's accel
  out = None
  for _ in range(frames):
    out = drive.step(accel, **{"v_ego": 10., "lead": False, "stop_braking": True,
                               "stop_decel": CarControllerParams.C1_OP_STOP_ONSET_DECEL + 0.01, **kwargs})
  return out


def stop_onset(drive, frames=30, **kwargs):
  # a stop on its own starts once stopDecel reaches C1_OP_STOP_ONSET_DECEL (the planner only coasting; + 0.01 for float32)
  return stop_brake(drive, frames, **{"accel": -0.3, "stop_decel": CarControllerParams.C1_OP_STOP_ONSET_DECEL + 0.01, **kwargs})


def test_stop_braking_without_a_lead(stop_flag):
  # a stop sign ahead, no lead: OP brakes like for a lead, to the same -1.5 cap (stopDecel opens a stop on its own)
  drive = Drive(param=50)
  out = stop_brake(drive, 300, accel=-1.9, stop_decel=CarControllerParams.C1_OP_STOP_ONSET_DECEL + 0.01)
  assert drive.cc.c1_ob_active and braking(out) and (out[FSM2][7] & 0x7F) - 64 == -22


@pytest.mark.parametrize("kwargs", [
  dict(stop_braking=False),  # the plan slows for something else (a speed limit, a curve, the set speed)
  dict(v_ego=4.),  # below 15 km/h the stop is the driver's
  dict(gas=True),
])
def test_no_stop_braking(stop_flag, kwargs):
  drive = Drive(param=50)
  out = stop_brake(drive, 200, **kwargs)
  assert not drive.cc.c1_ob_active and not braking(out)


def test_stop_braking_needs_its_own_toggle(op_flag):
  # OP Braking (behind a lead) alone doesn't brake for stops
  drive = Drive(param=50)
  out = stop_brake(drive, 200)
  assert not drive.cc.c1_ob_active and not braking(out)


# route 82 at 153/213 s (and 7c 392, 7f 283): OP braked from the first stop signal, 75-82 m out at 37-39 km/h with
# stopDecel 0.89-0.95; the brake module's own build stopped the car in 45-57 m, 20-37 m short of the line. (1.20: the
# gentlest that still waits at 37 km/h with the onset's 9 m margin, 1.29 there)
@pytest.mark.parametrize("stop_decel, accel", [(0.9, -0.5), (0.95, -0.7), (1.20, -0.6)])
def test_stop_onset_waits_for_the_required_decel(stop_flag, stop_decel, accel):
  drive = Drive(param=50)
  out = stop_brake(drive, 300, accel=accel, v_ego=37 / 3.6, stop_decel=stop_decel)
  assert not drive.cc.c1_ob_active and not braking(out) and not flags(out)
  assert (out[FSM2][7] & 0x7F) - 64 == -6  # the planner coasts (-0.48), no brake mode
  out = stop_brake(drive, 30, accel=accel, v_ego=37 / 3.6, stop_decel=CarControllerParams.C1_OP_STOP_ONSET_DECEL + 0.01)
  assert drive.cc.c1_ob_active and braking(out)


def test_stop_onset_route_82_moves_later():
  # route 82 at 213 s: 39.4 km/h, the model's horizon 81.5 m at the stop signal (the line ~83 m from the camera). The
  # onset was there (stopDecel 0.95); cruising on, it now starts with the horizon at ~6 + v + v^2/2.6 = 63 m, 18.5 m later
  v = 39.4 / 3.6
  def stop_decel(horizon):  # volvo_stop_braking.stop_decel with the full stop's 6 m margin and its 1 s brake delay
    return v ** 2 / (2. * max(horizon - 6. - v, 5.))
  assert stop_decel(81.5) < CarControllerParams.C1_OP_STOP_ONSET_DECEL
  horizon = next(h / 10 for h in range(815, 0, -1) if stop_decel(h / 10) >= CarControllerParams.C1_OP_STOP_ONSET_DECEL)
  assert 62. < horizon < 64.


@pytest.mark.parametrize("kwargs", [
  dict(accel=-0.7, lead=True),  # lead braking: the planner's lead, at once
])
def test_stop_onset_at_once_when_a_lead_brakes(stop_flag, op_flag, kwargs, monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: True)
  drive = Drive(param=50)
  out = stop_brake(drive, 100, **{"v_ego": 37 / 3.6, "stop_decel": 0.9, **kwargs})
  assert drive.cc.c1_ob_active and braking(out)


# route 8c at 41.4 s (night, a red light 95 m ahead at 42 km/h): while the stop waited for its onset OP didn't brake, so the
# long controller wound actuators.accel up to -1.31 against a plan of -1.05 and that opened the onset at stopDecel 1.08
# (also 88 at 327 s, 89 at 132 s, 86 at 476 s). Only stopDecel opens it now.
@pytest.mark.parametrize("accel, plan_accel", [(-1.31, -1.05), (-1.5, -1.5), (-2.0, None)])
def test_stop_onset_ignores_controller_windup(stop_flag, accel, plan_accel):
  drive = Drive(param=50)
  out = stop_brake(drive, 300, accel=accel, plan_accel=plan_accel, v_ego=42.1 / 3.6, stop_decel=1.08)
  assert not drive.cc.c1_ob_active and not braking(out) and not flags(out)
  out = stop_brake(drive, 30, accel=accel, plan_accel=plan_accel, v_ego=42.1 / 3.6,
                   stop_decel=CarControllerParams.C1_OP_STOP_ONSET_DECEL + 0.01)
  assert drive.cc.c1_ob_active and braking(out)


def test_stop_onset_does_not_end_a_started_stop(stop_flag):
  # once braking, stopDecel falling back under the onset (the car slowing harder than asked) keeps the stop on
  drive = Drive(param=50)
  stop_onset(drive, v_ego=37 / 3.6)
  out = stop_brake(drive, 200, accel=-0.5, v_ego=30 / 3.6, stop_decel=0.7)
  assert drive.cc.c1_ob_active and braking(out)


# route 8e at 126.9-131.7 s (a stop sign at 30 km/h): ch3's horizon ends ~10 m past where the car stops, so stopDecel (6 m
# margin) reached 1.20 at most and the driver braked at 131.7 s. The onset counts the stop C1_OP_STOP_ONSET_EXTRA_M nearer
# (a 9 m margin): 1.20 at 30 km/h is ~1.34 there, so it starts (128.8 s, 36 m out)
def test_stop_onset_uses_the_9m_margin(stop_flag):
  drive = Drive(param=50)
  out = stop_brake(drive, 30, accel=-0.4, v_ego=30. / 3.6, stop_decel=1.20)
  assert drive.cc.c1_ob_active and braking(out)


@pytest.mark.parametrize("v_kph, stop_decel", [
  (42.1, 1.08),  # 8c at 41.4 s (night red light, 95 m): 1.13 with 9 m
  (32.5, 0.95),  # 88 at 327.0 s: 1.02
  (29.0, 0.53),  # 89 at 132.1 s: 0.56
  (37.0, 1.20),  # the gentlest that still waits at 37 km/h (1.29)
])
def test_stop_onset_9m_margin_still_waits_far_out(stop_flag, v_kph, stop_decel):
  drive = Drive(param=50)
  out = stop_brake(drive, 300, accel=-1.31, plan_accel=-1.05, v_ego=v_kph / 3.6, stop_decel=stop_decel)
  assert not drive.cc.c1_ob_active and not braking(out) and not flags(out)


def test_stop_onset_margin_is_the_onset_only(stop_flag):
  # once braking the stop's own stopDecel (6 m) sets the decel, not the onset's 9 m one: OP's full stops already end short
  def request(onset_decel, decel):
    drive = Drive(param=50)
    stop_onset(drive, v_ego=30. / 3.6, accel=-0.4, stop_decel=onset_decel)
    out = stop_brake(drive, 300, accel=-0.4, v_ego=30. / 3.6, stop_decel=decel)
    assert drive.cc.c1_ob_active
    return (out[FSM2][7] & 0x7F) - 64
  # opened by the 9 m margin at 1.20 = opened at 1.31 then braking at 1.20; not braking at the onset's 1.34
  assert request(1.20, 1.20) == request(CarControllerParams.C1_OP_STOP_ONSET_DECEL + 0.01, 1.20) != request(1.34, 1.34)


def test_stop_onset_decel_is_the_9m_horizon_formula():
  # volvo_stop_braking.stop_decel's v^2 / 2 max(horizon - margin - v, 5) with 9 m instead of 6
  from opendbc.car.volvo.carcontroller import CarController
  for v in (15 / 3.6, 30 / 3.6, 42 / 3.6):
    for horizon in (25., 40., 60., 90.):
      six = v ** 2 / (2. * max(horizon - 6. - v, 5.))
      nine = v ** 2 / (2. * max(horizon - 9. - v, 5.))
      assert CarController._c1_onset_decel(six, v) == pytest.approx(nine, rel=1e-6)
  assert CarController._c1_onset_decel(0., 8.) == 0. and CarController._c1_onset_decel(1.3, 0.) == 0.


# route 8e at 324.20 s: at the frame CEM left cem_stop the planner reported lead0 for 0.11 s with no lead (leadVisible 0, no
# radar track); taken as lead braking it skipped the stop's onset gate and started a "lead" onset at stopDecel 0.40 (and a
# takeover). Lead braking needs a lead that is there
@pytest.mark.parametrize("all_flags", [False, True])
def test_no_onset_from_a_lead_source_with_no_lead(stop_flag, all_flags, monkeypatch):
  if all_flags:
    import opendbc.car.volvo.carcontroller as carcontroller
    monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: True)
  drive = Drive(param=50)
  out = stop_brake(drive, 20, accel=-1.13, v_ego=23.3 / 3.6, stop_decel=0.40, lead=False, lead_braking=True)
  assert not drive.cc.c1_ob_active and not braking(out)


def route_83_s3(drive, v_drop=21.4):
  # route 83 at 511-515.5 s: the stop starts at 39.9 km/h (stopDecel 1.54), brakes down through 30 km/h, then at 515.3 s
  # Enhanced Stop's model stop clears (light_cleared) and CEM falls to cem_hold: stopBraking goes, stopDecel 0
  stop_onset(drive, v_ego=39.9 / 3.6, stop_decel=1.54)
  stop_brake(drive, 200, accel=-1.4, v_ego=30 / 3.6, stop_decel=1.0)
  stop_brake(drive, 50, accel=-1.7, v_ego=v_drop / 3.6, stop_decel=0.41)
  assert drive.cc.c1_ob_active


@pytest.mark.parametrize("accel", [-1.7, -0.5, 0.0])  # the planner at the dropout (-1.73 logged), easing, or letting go
def test_stop_latches_through_a_mid_stop_dropout(stop_flag, accel):
  drive = Drive(param=50)
  route_83_s3(drive)
  out = stop_brake(drive, 100, accel=accel, v_ego=21.4 / 3.6, stop_braking=False)
  assert drive.cc.c1_ob_active and drive.cc.c1_ob_stop and braking(out)
  assert (out[FSM2][7] & 0x7F) - 64 <= -10  # at least the stop's floor (-0.8), not a ramp out
  out = stop_brake(drive, 100, accel=accel, v_ego=10 / 3.6, stop_braking=False)  # down through the full stop's speeds
  assert drive.cc.c1_ob_active and braking(out)


# route 8e at 212.39 s: cem_stop -> cem_hold at 25.6 km/h and, the same frame, the planner's lead0 for 0.2 s with no lead
# (leadVisible 0): the latch took it for a lead taking over and ended, and the car drove on. A lead that is there still does
@pytest.mark.parametrize("lead, latched", [(False, True), (True, False)])
def test_stop_latch_ignores_a_lead_source_with_no_lead(stop_flag, lead, latched):
  drive = Drive(param=50)
  route_83_s3(drive, v_drop=25.6)
  stop_brake(drive, 20, accel=-1.7, v_ego=25.6 / 3.6, stop_braking=False, lead=lead, lead_braking=True)
  out = stop_brake(drive, 50, accel=-0.7, v_ego=24. / 3.6, stop_braking=False)
  assert (drive.cc.c1_ob_latch_frame is not None) == latched
  if latched:
    assert drive.cc.c1_ob_active and drive.cc.c1_ob_stop and braking(out)


@pytest.mark.parametrize("kwargs", [dict(brake=True), dict(gas=True), dict(long_active=False)])  # driver brake, gas, Cancel
def test_stop_latch_yields_to_the_driver(stop_flag, kwargs):
  drive = Drive(param=50)
  route_83_s3(drive)
  stop_brake(drive, 20, accel=-0.5, v_ego=21.4 / 3.6, stop_braking=False)
  assert drive.cc.c1_ob_latch_frame is not None
  out = stop_brake(drive, 1, accel=-0.5, v_ego=21.4 / 3.6, stop_braking=False, **kwargs)
  assert drive.cc.c1_ob_latch_frame is None and not drive.cc.c1_ob_stop
  out = stop_brake(drive, 100, accel=-0.5, v_ego=21.4 / 3.6, stop_braking=False)  # and it doesn't come back
  assert not drive.cc.c1_ob_active and not braking(out)


def test_stop_latch_only_below_30_kmh(stop_flag):
  # above C1_OP_STOP_LATCH_SPEED the signal ending still ends the stop (a far false stop, the road clear)
  drive = Drive(param=50)
  route_83_s3(drive, v_drop=35.)
  out = stop_brake(drive, 100, accel=-0.5, v_ego=35 / 3.6, stop_braking=False)
  assert not drive.cc.c1_ob_active and not braking(out) and drive.cc.c1_ob_latch_frame is None


def test_stop_latch_needs_a_started_stop(stop_flag):
  # a stop still waiting for its onset (coasting, not braking) isn't latched by a dropout
  drive = Drive(param=50)
  stop_brake(drive, 100, accel=-0.3, v_ego=25 / 3.6, stop_decel=0.9)
  assert not drive.cc.c1_ob_active
  out = stop_brake(drive, 50, accel=-0.3, v_ego=25 / 3.6, stop_braking=False)
  assert not drive.cc.c1_ob_active and not braking(out) and drive.cc.c1_ob_latch_frame is None


def test_stop_latch_ends_when_the_signal_returns_or_after_its_max_time(stop_flag):
  drive = Drive(param=50)
  route_83_s3(drive)
  stop_brake(drive, 20, accel=-0.5, v_ego=21.4 / 3.6, stop_braking=False)
  stop_brake(drive, 1, accel=-0.5, v_ego=21.4 / 3.6, stop_decel=1.0)  # the signal is back: an ordinary stop again
  assert drive.cc.c1_ob_latch_frame is None and drive.cc.c1_ob_stop
  stop_brake(drive, CarControllerParams.C1_OP_STOP_LATCH_FRAMES + 1, accel=0.0, v_ego=21.4 / 3.6, stop_braking=False)
  assert drive.cc.c1_ob_latch_frame is None and not drive.cc.c1_ob_stop  # bounded: ramps out after it
  out = stop_brake(drive, 100, accel=0.0, v_ego=21.4 / 3.6, stop_braking=False)
  assert not drive.cc.c1_ob_active and not braking(out)


def test_stop_braking_ramps_out_when_the_stop_goes(stop_flag):
  drive = Drive(param=50)
  stop_brake(drive, 200)
  stop_brake(drive, 90, stop_braking=False)
  out = stop_brake(drive, 1, stop_braking=False)
  assert not drive.cc.c1_ob_active and not braking(out)


def test_stop_braking_ends_below_the_handoff(stop_flag):
  # it starts at 15 km/h or more, carries on below, and ends at C1_LONG_HANDOFF_MIN_SPEED (the handoff has it by then)
  drive = Drive(param=50)
  stop_brake(drive, 200)
  stop_brake(drive, 90, v_ego=0.4)
  out = stop_brake(drive, 1, v_ego=0.4)
  assert not drive.cc.c1_ob_active and not braking(out)


def test_handoff_cancel_copies_the_car_buttons_and_relays_them():
  # route 0000002e: the all-zero Cancel was ignored at 10.5 km/h. With the car's CCButtons seen, the Cancel carries
  # their bytes on the car side and each of the car's frames goes to the camera pressed, as volvo_c1.h allows
  stock = {"byte0": 0xF8, "byte1": 0xB1, "byte2": 0x90, "byte3": 0x6F, "byte4": 0, "byte5": 0, "byte6": 0,
           "ACCMinusBtn": 0, "TimeGapIncreaseBtn": 0, "TimeGapDecreaseBtn": 0}
  cc = CarController(DBCS[CAR.VOLVO_V40], long_params())
  cs = SimpleNamespace(c1_buttons_stock=stock, c1_button_frames=[stock, {**stock, "byte0": 0xF9}])
  sends = []
  cc._c1_cancel(cs, sends)
  assert [(a, b) for a, _, b in sends] == [(BUTTONS, 0), (BUTTONS, 2), (BUTTONS, 2)]
  for _, dat, _ in sends:
    assert dat[1:4] == bytes.fromhex("b1906f") and dat[7] == 0x10
  sends = []
  cc._c1_cancel(SimpleNamespace(c1_buttons_stock=dict.fromkeys(stock, 0), c1_button_frames=[stock]), sends)
  assert [(a, d, b) for a, d, b in sends] == [(BUTTONS, bytes(7) + b"\x10", 0)]  # nothing seen yet: the plain Cancel


@pytest.mark.parametrize("stop_decel, counts", [
  (1.2, -18),  # the steady decel that stops at the line (route 0000002e: ~0.9-1.6), the planner only wanting -0.3
  (0.3, -13),  # once started, the horizon receding: never gentler than -0.8 (request -1.02)
  (3.0, -27),  # a close stop: deeper, to -2.0 (test_deeper_braking_when_needed)
])
def test_steady_stop_braking(stop_flag, stop_decel, counts):
  drive = Drive(param=50)
  stop_onset(drive)
  out = stop_brake(drive, 300, accel=-0.3, stop_decel=stop_decel)
  assert drive.cc.c1_ob_active and braking(out) and (out[FSM2][7] & 0x7F) - 64 == counts


def test_steady_stop_decel_not_used_for_a_lead(op_flag):
  # OP Braking behind a lead follows the planner; a stopDecel without the stop toggle changes nothing
  drive = Drive(param=50)
  out = op_brake(drive, 300, accel=-0.75, stop_braking=True, stop_decel=1.5)
  assert braking(out) and (out[FSM2][7] & 0x7F) - 64 == -12


def test_op_brake_onset_goes_straight_to_brake_mode(op_flag):
  # route 0000002e: engine braking already near the planner's -0.8 eased the request above brake mode's -0.6, so OP
  # coasted 0.2-1.8 s before the brake module's build-up even started. Until pressure builds: brake mode, no easing
  drive = Drive(param=50)
  out = op_brake(drive, 30, accel=-0.8, a_ego=-0.9)
  assert drive.cc.c1_long_mode == LongMode.BRAKE and braking(out) and out[FSM4][7] == 0  # within 0.3 s
  out = op_brake(drive, 120, accel=-0.8, a_ego=-0.9)
  assert (out[FSM2][7] & 0x7F) - 64 == -13  # the table's -1.02 for -0.8, not eased


def test_op_brake_eases_once_pressure_builds(op_flag):
  drive = Drive(param=50)
  op_brake(drive, 150, accel=-0.8, a_ego=-0.9)
  drive.cc.c1_ob_pressure = True  # 0x1B0 pressure seen
  out = op_brake(drive, 100, accel=-0.8, a_ego=-0.9)
  assert (out[FSM2][7] & 0x7F) - 64 > -13  # eased while the car slows harder than asked


def test_op_brake_behind_a_lead_carries_on_below_20(op_flag):
  # route 00000030 at 378.7 s: OP let go at 18.8 km/h with the car ahead slowing and the camera asking to accelerate
  drive = Drive(param=50)
  op_brake(drive, 200, accel=-1.5, v_ego=25 / 3.6)
  out = op_brake(drive, 50, accel=-1.5, v_ego=16 / 3.6)
  assert drive.cc.c1_ob_active and braking(out)
  # but it never starts below 20 km/h
  drive = Drive(param=50)
  out = op_brake(drive, 200, accel=-1.5, v_ego=16 / 3.6)
  assert not drive.cc.c1_ob_active and not braking(out)


def test_stop_braking_carries_on_below_15(stop_flag):
  drive = Drive(param=50)
  stop_onset(drive, v_ego=30 / 3.6)
  stop_brake(drive, 200, accel=-1.2, v_ego=30 / 3.6)
  out = stop_brake(drive, 50, accel=-1.2, v_ego=12 / 3.6)
  assert drive.cc.c1_ob_active and braking(out)


@pytest.mark.parametrize("accel, stop_decel, counts", [
  (-2.6, 0., -27),  # the planner wants more than -2.0 (route 00000030 at 378 s): to -2.0 (-2.2 request)
  (-1.0, 1.8, -25),  # a stop needing -1.8 (route 00000030 at 283 s): -1.8 (-2.02 request)
  (-1.8, 1.31, -22),  # otherwise still the -1.5 cap (stopDecel above the onset, below C1_OP_STOP_DEEP_FROM)
])
def test_deeper_braking_when_needed(op_flag, stop_flag, monkeypatch, accel, stop_decel, counts):
  import opendbc.car.volvo.carcontroller as carcontroller
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: True)
  drive = Drive(param=50)
  out = None
  for _ in range(600):
    out = drive.step(accel, v_ego=40 / 3.6, lead=stop_decel == 0., stop_braking=stop_decel > 0., stop_decel=stop_decel)
  assert braking(out) and (out[FSM2][7] & 0x7F) - 64 == counts


def test_camera_collision_warning_hands_its_frames_back(op_flag):
  # City Safety (route 00000030 at 379.1 s): from the camera's warning OP sends no 0x160/0x280 for 3 s, as volvo_c1.h
  # refuses them, so the camera's own frames reach the car whatever bits its automatic braking uses
  drive = Drive(param=50)
  out = op_brake(drive, 200, fsm0=FSM0_ACTIVE)
  assert braking(out)
  warning = FSM0_ACTIVE[:3] + bytes([0x03]) + FSM0_ACTIVE[4:]
  lib.safety_rx_hook(packet((FSM0_ID, warning, 2)))
  for _ in range(CarControllerParams.C1_CAM_ALERT_FRAMES):
    assert op_brake(drive, 1, fsm0=warning) == {} and drive.relays == [] and not drive.cc.c1_ob_active
  lib.set_timer(1_000_000 + 3_100_000)  # the panda's 3 s, from the last warning frame
  assert op_brake(drive, 1, fsm0=FSM0_ACTIVE) == {}  # 3 s from the last warning frame here too
  out = op_brake(drive, CarControllerParams.C1_CAM_ALERT_FRAMES, fsm0=FSM0_ACTIVE)
  assert out  # OP is back, from the camera's request


FSM2_EASING = FSM2_DRIVE[:7] + bytes([(FSM2_DRIVE[7] & 0x80) | (64 - 12)])  # no brake flags, request -0.96


@pytest.mark.parametrize("planner, takes_over", [
  (-2.4, True),  # route 00000031 at 387.5 s: the camera eases out at -0.96, OP's plan wants -2.4
  (-1.0, False),  # about what the camera asks: the camera keeps it
])
def test_op_takes_over_when_the_camera_eases_out(op_flag, planner, takes_over):
  drive = Drive(param=50)
  for _ in range(5):
    drive.step(planner, request=FSM2_BRAKE, v_ego=30 / 3.6, lead=True)  # the camera brakes: its frames go out
  out = None
  for _ in range(CarControllerParams.C1_CAM_RELEASE_GUARD_FRAMES + 5):  # past the camera's release
    out = drive.step(planner, request=FSM2_EASING, v_ego=30 / 3.6, lead=True)
  assert drive.cc.c1_ob_active == takes_over
  assert braking(out) == takes_over  # OP's flags at once, so pressure doesn't fall away
  if not takes_over:
    assert out[FSM2] == FSM2_EASING  # the camera's frame unchanged


def test_no_takeover_without_op_braking(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: False)
  drive = Drive(param=50)
  out = None
  for _ in range(5):
    out = drive.step(-2.4, request=FSM2_EASING, v_ego=30 / 3.6, lead=True)
  assert not drive.cc.c1_ob_active and out[FSM2] == FSM2_EASING



def flags(out) -> bool:
  return bool(out[FSM2][2] & 0x20 or out[FSM2][5] & 0x20)


def test_ease_in_engine_brakes_before_op_braking(op_flag):
  # routes 2e-31: from cruising OP's hydraulic braking built pressure 1.4-2.5 s later, once the car already slowed
  # 0.26-0.5 s. With braking expected 0.5-2 s ahead, OP engine-brakes first like the camera: brake mode, no flags
  drive = Drive(param=50)
  out = op_brake(drive, 100, accel=-0.2, v_ego=40 / 3.6, plan_ahead=-0.8)
  assert drive.cc.c1_ease_in and not drive.cc.c1_ob_active
  assert out[FSM4][6] & 0x3 == LongMode.BRAKE and out[FSM4][7] == 0 and not flags(out)
  assert (out[FSM2][7] & 0x7F) - 64 == -6  # C1_LONG_ACCEL_MIN, -0.48
  # then the plan brakes: OP's braking carries on from there, flags at once
  out = op_brake(drive, 5, accel=-0.8, v_ego=40 / 3.6, plan_ahead=-0.9)
  assert drive.cc.c1_ob_active and not drive.cc.c1_ease_in and braking(out)


def test_ease_in_ends_when_the_plan_clears(op_flag):
  drive = Drive(param=50)
  op_brake(drive, 5, accel=-0.2, v_ego=40 / 3.6, plan_ahead=-0.8)
  op_brake(drive, 50, accel=-0.2, v_ego=40 / 3.6, plan_ahead=-0.1)
  assert drive.cc.c1_ease_in  # held at least C1_EASE_IN_MIN_FRAMES
  op_brake(drive, 100, accel=-0.2, v_ego=40 / 3.6, plan_ahead=-0.35)
  assert drive.cc.c1_ease_in  # not clear yet
  out = op_brake(drive, CarControllerParams.C1_EASE_IN_CLEAR_FRAMES + 5, accel=0.3, v_ego=40 / 3.6, plan_ahead=-0.1)
  assert not drive.cc.c1_ease_in and out[FSM4][6] & 0x3 != LongMode.BRAKE and not flags(out)


def test_ease_in_does_not_flap(op_flag):
  # routes 0000003b/3c: the look-ahead hovering around the old -0.4 switched the ease-in 45 times in 2 minutes, at
  # times while the plan accelerated, flipping brake / coast / drive (jerky)
  drive = Drive(param=50)
  starts = 0
  for i in range(600):
    was = drive.cc.c1_ease_in
    op_brake(drive, 1, accel=-0.1, v_ego=40 / 3.6, plan_ahead=-0.65 if i % 20 < 10 else -0.25)
    starts += drive.cc.c1_ease_in and not was
  assert starts <= 2
  drive = Drive(param=50)
  op_brake(drive, 100, accel=0.4, v_ego=40 / 3.6, plan_ahead=-0.9)  # the plan accelerating: no ease-in
  assert not drive.cc.c1_ease_in


@pytest.mark.parametrize("kwargs", [
  dict(plan_ahead=-0.5),  # nothing much expected
  dict(plan_ahead=-0.8, v_ego=15 / 3.6),  # below OP braking's 20 km/h
  dict(plan_ahead=-0.8, lead=False),  # no lead
  dict(plan_ahead=-0.8, gas=True),
])
def test_no_ease_in(op_flag, kwargs):
  drive = Drive(param=50)
  out = op_brake(drive, 100, **{"accel": -0.2, "v_ego": 40 / 3.6, **kwargs})
  assert not drive.cc.c1_ease_in and not flags(out)


def test_no_ease_in_without_op_braking(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: False)
  drive = Drive(param=50)
  out = op_brake(drive, 100, accel=-0.2, v_ego=40 / 3.6, plan_ahead=-0.8)
  assert not drive.cc.c1_ease_in and out[FSM4][6] & 0x3 != LongMode.BRAKE



def test_stop_braking_holds_on_when_the_model_loses_the_line(stop_flag):
  # route 00000033 at 115.8 s: at 11 km/h stopDecel was gone and the planner asked -0.5; OP let go, no handoff, the
  # car coasted 2 s. While the stop signal lasts OP keeps at least -0.8, and the handoff hands the stop over
  drive = Drive(param=50)
  stop_onset(drive, v_ego=30 / 3.6)
  stop_brake(drive, 200, accel=-1.2, v_ego=30 / 3.6, stop_decel=1.2)
  out = stop_brake(drive, 30, accel=-0.5, v_ego=11 / 3.6, stop_decel=0.)
  assert drive.cc.c1_ob_active and braking(out)
  stop_brake(drive, CarControllerParams.C1_LONG_HANDOFF_PERSIST_FRAMES, accel=-0.5, v_ego=11 / 3.6, stop_decel=0.)
  assert drive.cc.c1_handoff



def test_no_op_hydraulic_braking_while_the_camera_releases(op_flag):
  # route 00000035 at 848.6 s: OP's braking right on the camera's release; the brake module ignored it, the ECM flagged
  # and the camera cancelled with its fault (ACC unavailable until an ignition cycle). No OP flags for 1.5 s after
  drive = Drive(param=50)
  for _ in range(5):
    drive.step(-2.4, request=FSM2_BRAKE, v_ego=30 / 3.6, lead=True)
  for _ in range(CarControllerParams.C1_CAM_RELEASE_GUARD_FRAMES - 10):
    out = drive.step(-2.4, request=FSM2_DRIVE, v_ego=30 / 3.6, lead=True)  # released, asking to drive again
    assert not flags(out)
  for _ in range(20):
    out = drive.step(-2.4, request=FSM2_DRIVE, v_ego=30 / 3.6, lead=True)
  assert braking(out)  # then OP brakes as usual



def test_lead_braking_holds_through_a_lead_dropout(op_flag):
  # route 00000037 at 122.8 s: the queued cars at a red light dropped out a moment; OP let go as the pressure came
  drive = Drive(param=50)
  op_brake(drive, 200, accel=-1.2, v_ego=40 / 3.6)
  out = op_brake(drive, CarControllerParams.C1_OP_LEAD_HOLD_FRAMES - 10, accel=-1.2, v_ego=40 / 3.6, lead=False)
  assert drive.cc.c1_ob_active and braking(out)
  op_brake(drive, 200, accel=-1.2, v_ego=40 / 3.6, lead=False)
  assert not drive.cc.c1_ob_active  # gone for longer: released


def test_lead_hold_ends_when_the_plan_stops_braking(op_flag):
  drive = Drive(param=50)
  op_brake(drive, 200, accel=-1.2, v_ego=40 / 3.6)
  op_brake(drive, 100, accel=0.2, v_ego=40 / 3.6, lead=False)
  assert not drive.cc.c1_ob_active


def test_red_light_brakes_like_a_stop_sign_despite_controller_windup(stop_flag):
  # routes 00000037/38: above the set speed OP may only coast, so the controller wound up to -2.8 against a -1.2 plan;
  # the red light's stop braking then started at the -2.0 cap. It follows the steady stop decel instead, like route
  # 00000031's stop sign: the wound-up accel counts only to 0.3 below the plan's own target
  drive = Drive(param=50)
  out = stop_brake(drive, 300, accel=-2.8, plan_accel=-1.2, v_ego=50 / 3.6, stop_decel=1.31)
  assert not drive.cc.c1_ob_deep
  assert (out[FSM2][7] & 0x7F) - 64 == -22  # -1.5 (the plan's -1.2 less 0.3) at the -1.5 cap, not -2.0 deep
  drive = Drive(param=50)
  out = stop_brake(drive, 300, accel=-2.8, plan_accel=-2.8, v_ego=50 / 3.6, stop_decel=1.31)
  assert drive.cc.c1_ob_deep  # a plan that really wants -2.8 still goes deeper



@pytest.mark.parametrize("decel, counts, deep", [
  (1.2, -18, False),  # the steady decel to 30 km/h 35 m before the stopped car, the plan only -0.6
  (1.8, -25, True),  # needs more than -1.5: deeper, as for stops
])
def test_stopped_lead_brakes_to_the_approach_speed(op_flag, decel, counts, deep):
  # routes 25-37: the FSM stops and holds behind a stopped car itself below about 40 km/h within about 50 m, but at
  # 45-50 km/h it is late or never reacts. OP brings the car to its approach speed, steadily
  drive = Drive(param=50)
  out = op_brake(drive, 300, accel=-0.6, v_ego=50 / 3.6, stopped_lead_decel=decel)
  assert braking(out) and drive.cc.c1_ob_deep == deep and (out[FSM2][7] & 0x7F) - 64 == counts


def test_stopped_lead_needs_the_plan_to_agree(op_flag):
  # a parked car the model doesn't stop for: the plan isn't slowing, OP leaves it
  drive = Drive(param=50)
  out = op_brake(drive, 300, accel=0.0, v_ego=50 / 3.6, stopped_lead_decel=1.2)
  assert not drive.cc.c1_ob_active and not braking(out)


FSM2_CAM_GENTLE = FSM2_BRAKE[:7] + bytes([(FSM2_BRAKE[7] & 0x80) | (64 - 10)])  # the camera braking gently: -0.8


@pytest.fixture
def deepen_flags(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  flags_on = {CarControllerParams.C1_OP_BRAKE_FLAG, CarControllerParams.C1_OP_STOP_BRAKE_FLAG, CarControllerParams.C1_OP_DEEPEN_FLAG}
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in flags_on)


def deepen(drive, frames, **kwargs):
  out = None
  for _ in range(frames):
    args = {"request": FSM2_CAM_GENTLE, "v_ego": 45 / 3.6, "lead": True, **kwargs}
    out = drive.step(args.pop("accel", -0.6), **args)
  return out


def test_deepens_the_cameras_gentle_braking_for_a_stopped_car(deepen_flags):
  # route 0000003e at 09:14:09: a stopped car 92 m ahead, the camera braking at -0.8 to -1.1 and OP (wanting -1.8 and
  # more) locked out until the driver braked. Now the camera's frame, flags on, with OP's deeper request
  drive = Drive(param=50)
  out = deepen(drive, 1, accel=-0.6, stopped_lead_decel=1.8)
  assert out[FSM2] == FSM2_CAM_GENTLE  # starts from the camera's request
  out = deepen(drive, 200, accel=-0.6, stopped_lead_decel=1.8)
  assert out[FSM2][:7] == FSM2_CAM_GENTLE[:7]  # the camera's bytes and brake flags
  assert (out[FSM2][7] & 0x7F) - 64 == -25  # -1.8 deep: the brake table's -2.02, from the camera's -0.8


def test_deepen_ramps_down(deepen_flags):
  drive = Drive(param=50)
  deepen(drive, 1, accel=-0.6, stopped_lead_decel=1.8)
  out = deepen(drive, 25, accel=-0.6, stopped_lead_decel=1.8)
  counts = (out[FSM2][7] & 0x7F) - 64
  assert -14 <= counts <= -11  # 0.25 s at 1 m/s^3 below -0.8


@pytest.mark.parametrize("kwargs", [
  dict(accel=-0.3),  # OP wants less than the camera: the camera's frame unchanged
  dict(accel=-1.5, gas=True),
  dict(accel=-1.5, lead=False, lead_braking=False),  # no reason for OP braking
])
def test_never_weaker_or_without_reason(deepen_flags, kwargs):
  drive = Drive(param=50)
  out = deepen(drive, 200, **kwargs)
  assert out[FSM2] == FSM2_CAM_GENTLE


def test_deepen_holds_through_cycles_without_a_camera_frame(deepen_flags, monkeypatch):
  # route a3 at 356.7-360.1 s: the camera's 0x160 is 50 Hz, every other cycle had none, stage B ended and restarted every
  # cycle (168 times in 3.35 s) and never ramped past its first step. Now it starts once and ramps as with every frame
  import opendbc.car.volvo.carcontroller as carcontroller
  lines = []
  monkeypatch.setattr(carcontroller.carlog, "warning", lambda msg, *a, **k: lines.append(msg))
  drive = Drive(param=50)
  out = None
  for i in range(400):
    args = {"request": FSM2_CAM_GENTLE, "v_ego": 45 / 3.6, "lead": True, "stopped_lead_decel": 1.8, "cam_frame": i % 2 == 0}
    sent = drive.step(-0.6, **args)
    out = sent if FSM2 in sent else out
  assert sum("volvo_c1_deepen start" in line for line in lines) == 1
  assert not any("volvo_c1_deepen end" in line for line in lines)
  assert out[FSM2][:7] == FSM2_CAM_GENTLE[:7]
  assert (out[FSM2][7] & 0x7F) - 64 == -25  # the same depth as with a frame every cycle


def test_deepen_ends_when_the_camera_frames_stop(deepen_flags):
  drive = Drive(param=50)
  deepen(drive, 50, accel=-0.6, stopped_lead_decel=1.8)
  assert drive.cc.c1_deepen_req is not None
  for _ in range(CarControllerParams.C1_DEEPEN_FRAME_GAP + 1):
    drive.step(-0.6, request=FSM2_CAM_GENTLE, v_ego=45 / 3.6, lead=True, stopped_lead_decel=1.8, cam_frame=False)
  assert drive.cc.c1_deepen_req is None  # no camera frame for longer than the gap: not braking any more


def test_no_deepen_without_its_toggle(op_flag):
  drive = Drive(param=50)
  out = deepen(drive, 200, accel=-1.5, stopped_lead_decel=1.8)
  assert out[FSM2] == FSM2_CAM_GENTLE



def test_signal_ease_in_before_the_stop_signal(stop_flag):
  # routes 37/38/3e: red lights seen 4-5 s out, then the brakes 2-3 s late. A mapped light 120 m ahead, no lead and the
  # plan starting to slow: engine braking before the stop signal
  drive = Drive(param=50)
  out = stop_brake(drive, 50, accel=-0.2, v_ego=50 / 3.6, stop_braking=False, signal_ahead=120., plan_ahead=-0.4)
  assert drive.cc.c1_signal_ease and drive.cc.c1_ease_in and not drive.cc.c1_ob_active
  assert out[FSM4][6] & 0x3 == LongMode.BRAKE and not flags(out)
  out = stop_brake(drive, 5, accel=-1.2, v_ego=48 / 3.6, stop_braking=True, stop_decel=1.4, signal_ahead=100., plan_ahead=-1.4)
  assert drive.cc.c1_ob_active and braking(out)  # the stop braking takes over from there


@pytest.mark.parametrize("kwargs", [
  dict(signal_ahead=120., plan_ahead=0.1),  # a green light: the plan doesn't slow
  dict(signal_ahead=200., plan_ahead=-0.4),  # beyond 150 m
  dict(signal_ahead=0., plan_ahead=-0.4),  # no mapped light
  dict(signal_ahead=120., plan_ahead=-0.4, lead=True),  # a lead: its own braking decides
  dict(signal_ahead=120., plan_ahead=-0.4, v_ego=12 / 3.6),  # below the stop braking's 15 km/h
])
def test_no_signal_ease_in(stop_flag, kwargs):
  drive = Drive(param=50)
  stop_brake(drive, 50, **{"accel": -0.2, "v_ego": 50 / 3.6, "stop_braking": False, **kwargs})
  assert not drive.cc.c1_signal_ease


def test_no_signal_ease_in_without_the_stop_toggle(op_flag):
  drive = Drive(param=50)
  stop_brake(drive, 50, accel=-0.2, v_ego=50 / 3.6, stop_braking=False, signal_ahead=120., plan_ahead=-0.4, lead=False)
  assert not drive.cc.c1_signal_ease


# Phase C: OP's full stop and hold (C1_OP_FULLSTOP_FLAG)
@pytest.fixture
def fullstop_flags(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  flags = (CarControllerParams.C1_OP_STOP_BRAKE_FLAG, CarControllerParams.C1_OP_FULLSTOP_FLAG)
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in flags)
  monkeypatch.setattr(CarControllerParams, "C1_FULLSTOP_HOLD", True)  # the hold stages; the default hands over


def test_full_stop_hands_over_at_the_standstill(fullstop_flags, monkeypatch):
  # route 00000040: the camera faulted 0.6 s after OP's standstill; OP cancels first with both brake flags on
  monkeypatch.setattr(CarControllerParams, "C1_FULLSTOP_HOLD", False)
  drive = Drive(param=50)
  stop_brake(drive, 200, v_ego=6.)
  stop_brake(drive, 20, v_ego=0.5)
  out = stop_brake(drive, 1, standstill=True)
  assert drive.cc.c1_fs_stage == 5 and drive.cc.c1_handoff
  assert fs_bits(out)[:3] == (True, True, True) and fs_bits(out)[3] < -15
  out = stop_brake(drive, 5, standstill=True)
  assert drive.cancels and fs_bits(out)[1:3] == (True, True)


def fs_bits(out):
  d = out[FSM2]
  return bool(d[0] & 0x08), bool(d[2] & 0x20), bool(d[5] & 0x20), (d[7] & 0x7F) - 64


def to_hold(drive):
  stop_brake(drive, 200, v_ego=6.)  # approach, below the old handoff
  assert drive.cc.c1_fs_stage == 1 and not drive.cc.c1_handoff
  out = stop_brake(drive, 20, v_ego=0.5)
  assert drive.cc.c1_fs_stage == 2 and fs_bits(out) == (True, True, True, -25)  # stopping + creep clamp: -2.0 with both flags
  out = stop_brake(drive, 50, standstill=True)
  assert drive.cc.c1_fs_stage == 3 and fs_bits(out) == (True, True, True, 0)
  out = stop_brake(drive, 60, standstill=True)
  assert fs_bits(out) == (True, False, True, 0)  # the camera's hold pattern
  assert out[FSM4][6] & 0x3 == LongMode.BRAKE
  out = stop_brake(drive, 1, standstill=True, brake_hold=True)
  assert drive.cc.c1_fs_stage == 4
  return out


def test_full_stop_stops_and_holds_without_a_handoff(fullstop_flags):
  drive = Drive(param=50)
  to_hold(drive)
  out = stop_brake(drive, 500, standstill=True, brake_hold=True)
  assert drive.cc.c1_fs_stage == 4 and not drive.cc.c1_handoff and fs_bits(out)[:3] == (True, False, True)


def test_full_stop_ends_on_the_gas(fullstop_flags):
  drive = Drive(param=50)
  to_hold(drive)
  out = stop_brake(drive, 1, standstill=True, brake_hold=True, gas=True)
  assert drive.cc.c1_fs_stage == 0 and not fs_bits(out)[0]


def test_full_stop_creep_clamp_holds_a_true_zero_until_latched(fullstop_flags):
  # routes 59/5a: the automatic's idle creep beat the gentle -0.4/0 near 0, so OP brakes firmly while rolling + not latched
  drive = Drive(param=50)
  stop_brake(drive, 200, v_ego=6.)
  out = stop_brake(drive, 20, v_ego=0.5)  # rolling (1.8 km/h), not latched -> firm clamp -2.0 (request -25), both flags
  assert drive.cc.c1_fs_stage == 2 and fs_bits(out) == (True, True, True, -25)
  out = stop_brake(drive, 50, standstill=True)  # a true 0, not latched -> eases to the hold sequence (request 0)
  assert drive.cc.c1_fs_stage == 3 and fs_bits(out)[3] == 0
  out = stop_brake(drive, 1, v_ego=0.2)  # crept back up (0.7 km/h) while still not latched -> clamp re-applies
  assert drive.cc.c1_fs_stage == 3 and fs_bits(out)[3] == -25
  out = stop_brake(drive, 1, standstill=True, brake_hold=True)  # latched -> eases, lets the BCM hold
  assert fs_bits(out)[3] == 0


def test_no_clamp_flag_disables_the_creep_clamp(monkeypatch):
  # A/B test flag: with /data/volvo_c1_no_clamp the stop reverts to the gentle -0.4 (request -5), no firm -2.0 clamp
  import opendbc.car.volvo.carcontroller as carcontroller
  flags = (CarControllerParams.C1_OP_STOP_BRAKE_FLAG, CarControllerParams.C1_OP_FULLSTOP_FLAG, CarControllerParams.C1_OP_NO_CLAMP_FLAG)
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in flags)
  monkeypatch.setattr(CarControllerParams, "C1_FULLSTOP_HOLD", True)
  drive = Drive(param=50)
  stop_brake(drive, 200, v_ego=6.)
  out = stop_brake(drive, 20, v_ego=0.5)  # rolling, not latched: clamp OFF -> gentle -0.4 (request -5), not the -25 clamp
  assert drive.cc.c1_fs_stage == 2 and fs_bits(out)[3] == -5


@pytest.mark.parametrize("why", ["no hold", "creeping"])
def test_full_stop_falls_back_to_the_handoff(fullstop_flags, why):
  drive = Drive(param=50)
  stop_brake(drive, 200, v_ego=6.)
  stop_brake(drive, 20, v_ego=0.5)
  stop_brake(drive, 1, standstill=True)
  if why == "no hold":
    out = stop_brake(drive, 260, standstill=True)
  else:
    stop_brake(drive, 110, standstill=True, brake_hold=True)
    out = stop_brake(drive, 1, v_ego=0.6, brake_hold=True)
  assert drive.cc.c1_fs_stage == 5 and drive.cc.c1_handoff
  assert fs_bits(out)[:3] == (True, True, True) and fs_bits(out)[3] < -15  # brakes kept on while ACC is cancelled
  assert drive.cancels


def test_no_full_stop_behind_a_lead_or_without_its_toggle(stop_flag):
  drive = Drive(param=50)
  stop_brake(drive, 200, v_ego=6.)
  assert drive.cc.c1_fs_stage == 0


def test_full_stop_ends_on_the_planner(fullstop_flags):
  # 15-20 km/h the planner's braking (the model's stop point), the flags kept on even when it barely brakes
  drive = Drive(param=50)
  stop_brake(drive, 200, v_ego=6.)
  out = stop_brake(drive, 300, v_ego=5., accel=-0.2, stop_decel=1.5)
  assert drive.cc.c1_ob_active and braking(out) and -9 < fs_bits(out)[3] < 0  # not the -0.8 floor or the stop decel
  out = stop_brake(drive, 300, v_ego=5., accel=-1.2, stop_decel=0.5)
  assert fs_bits(out)[3] <= -12  # firmer when the planner is


@pytest.mark.parametrize("accel", [0.5, -0.05])
def test_full_stop_committed_below_15(fullstop_flags, accel):
  # route 7b at 512/636 s: at 5-7 km/h the planner went positive and OP let go 9-15 m before the line. Below 15 km/h the
  # committed stop decel (hudControl.stopDecel) holds, whatever the planner says
  drive = Drive(param=50)
  stop_brake(drive, 200, v_ego=6.)
  out = stop_brake(drive, 300, v_ego=1.6, accel=accel, stop_decel=0.5)
  assert drive.cc.c1_fs_stage == 1 and drive.cc.c1_ob_active and braking(out)
  assert fs_bits(out)[3] <= -6  # -0.5 m/s^2 = -6 counts, not the planner's
  out = stop_brake(drive, 300, v_ego=1.6, accel=-1.2, stop_decel=0.5)
  assert fs_bits(out)[3] <= -14  # the planner wins when it is firmer


def test_a_lead_never_ends_the_stop(fullstop_flags):
  # route 77 at 496: a car crossing the intersection (radar only, 0.7 s) dropped OP's stop and the handoff cancelled ACC
  # at 8.5 km/h. The stop carries on (the planner, braking for the lead, and the stop: the firmer) with no handoff
  drive = Drive(param=50)
  stop_brake(drive, 200, v_ego=6.)
  assert drive.cc.c1_fs_stage == 1
  out = stop_brake(drive, 70, v_ego=2.4, lead=True, accel=-1.8)
  assert drive.cc.c1_fs_stage == 1 and not drive.cc.c1_handoff and not drive.cancels and braking(out)
  assert fs_bits(out)[3] <= -20  # the lead's firmer braking gets through
  out = stop_brake(drive, 300, v_ego=2.4, lead=False)
  assert drive.cc.c1_fs_stage == 1 and not drive.cc.c1_handoff and not drive.cancels


def test_the_camera_braking_still_takes_the_stop_over(fullstop_flags):
  drive = Drive(param=50)
  stop_brake(drive, 200, v_ego=6.)
  stop_brake(drive, 5, v_ego=3., lead=True, request=FSM2_BRAKE, mode=FSM4_BRAKE[0])
  assert drive.cc.c1_fs_stage == 0


def test_without_full_stop_the_stop_floor_stays(stop_flag):
  drive = Drive(param=50)
  stop_onset(drive, v_ego=5.)
  out = stop_brake(drive, 300, v_ego=5., accel=-0.2, stop_decel=0.)
  assert braking(out) and (out[FSM2][7] & 0x7F) - 64 <= -9


def test_full_stop_keeps_braking_through_an_overshoot(fullstop_flags):
  # route 0000003f at 161.7 s: braking at -2.3 for -1.5, the flags dropped and the brake module ignored their return
  drive = Drive(param=50)
  stop_brake(drive, 200, v_ego=6.)
  assert drive.cc.c1_fs_stage == 1
  for _ in range(30):
    out = stop_brake(drive, 1, v_ego=3., a_ego=-3.0)
    assert braking(out) and not drive.cc.c1_ob_release


def test_full_stop_overshoot_ease_never_leaves_brake_mode(fullstop_flags):
  # route 7c at 304.1 s, a stop sign at 16.5 km/h (above the 15 km/h commit): braking at -2.2 for the planner's ~0, the
  # ease lifted the request to +0.08 > C1_BRAKE_EXIT, brake mode and the flags went, and the brake module ignored their
  # return 0.66 s later. The request stays at or below C1_FULLSTOP_REQUEST_MAX, so the flags never drop
  drive = Drive(param=50)
  stop_brake(drive, 200, v_ego=6.)
  assert drive.cc.c1_fs_stage == 1
  drive.cc.c1_ob_pressure = True  # the brake module's pressure is up (0x1B0), so the request follows the overshoot ease
  for accel in (-0.24, -0.14, -0.02, 0.07, 0.19):
    for _ in range(25):
      out = stop_brake(drive, 1, v_ego=4.6, a_ego=-2.2, accel=accel, stop_decel=0.6)
      assert braking(out), accel
      assert fs_bits(out)[3] <= -1 and drive.cc.c1_accel <= CarControllerParams.C1_FULLSTOP_REQUEST_MAX + 1e-6, accel


def test_full_stop_request_capped_for_the_stop_itself(fullstop_flags):
  # route 7c at 392-394 s: 36 km/h, the stop's request reached -1.6 (the planner -0.5..-1.0, stopDecel 1.35): the pressure
  # built ~35/s to -3.3 m/s^2 and the car stopped 25 m short. The stop's own request stops at C1_FULLSTOP_REQUEST_MIN
  drive = Drive(param=50)
  out = stop_brake(drive, 300, v_ego=10., accel=-0.6, stop_decel=1.35)
  assert drive.cc.c1_fs_stage == 1 and braking(out) and not drive.cc.c1_ob_deep
  assert fs_bits(out)[3] >= round(CarControllerParams.C1_FULLSTOP_REQUEST_MIN / 0.08)  # -1.0 = -12 counts, not -20


@pytest.mark.parametrize("kwargs", [dict(accel=-1.6, stop_decel=1.0),  # the planner wants more (a lead): it gets it
                                    dict(accel=-0.6, stop_decel=1.8)])  # a deep stop (stopDecel > 1.5)
def test_full_stop_request_cap_lets_real_need_through(fullstop_flags, kwargs):
  drive = Drive(param=50)
  stop_onset(drive, v_ego=10.)  # the stop starts on its stopDecel, then the planner or the stop asks for more
  out = stop_brake(drive, 300, v_ego=10., **kwargs)
  assert drive.cc.c1_fs_stage == 1 and braking(out)
  assert fs_bits(out)[3] < round(CarControllerParams.C1_FULLSTOP_REQUEST_MIN / 0.08)


def test_overshoot_still_releases_without_full_stop(stop_flag):
  drive = Drive(param=50)
  stop_brake(drive, 200, v_ego=6.)
  stop_brake(drive, 30, v_ego=6., a_ego=-3.5)
  assert drive.cc.c1_ob_release


# Phase C2: the camera in standby after OP's stop, OP holds (route 00000040 frames)
FSM0_STANDBY = bytes.fromhex("b1906f102000638a")
BUTTONS_STOCK = bytes.fromhex("f8b1906f00008000")


def c2_stop(drive, **kwargs):
  return stop_brake(drive, 1, fsm0=FSM0_ACTIVE, button=BUTTONS_STOCK, **kwargs)


def to_c2(drive):
  for _ in range(200):
    c2_stop(drive, v_ego=6.)
  for _ in range(20):
    c2_stop(drive, v_ego=0.5)
  c2_stop(drive, standstill=True)
  assert drive.cc.c1_fs_stage == 3 and drive.c2_hold
  for _ in range(9):
    c2_stop(drive, standstill=True)
  # every standby hold runs C3 now (routes 5e/5f), so no camera-only Cancel: the camera goes to standby on its own
  assert drive.cc._c1_c3_mode() and not drive.cancels
  out = stop_brake(drive, 1, standstill=True, fsm0=FSM0_STANDBY, cam_active=False)
  assert drive.cc.c1_c2 and lib.get_controls_allowed()
  held = [d for a, d, b in drive.relays if a == FSM0_ID]
  assert held and held[-1][7] == 0x8e and held[-1][3] == 0  # the car sees ACC active
  return out


def c2_hold(drive, frames, **kwargs):
  out = None
  for _ in range(frames):
    out = stop_brake(drive, 1, standstill=True, fsm0=FSM0_STANDBY, cam_active=False, **kwargs)
  return out


def test_c2_holds_until_the_gas(fullstop_flags):
  drive = Drive(param=50)
  to_c2(drive)
  c2_hold(drive, 100)
  out = c2_hold(drive, 1000, brake_hold=True)
  assert drive.cc.c1_fs_stage == 4 and drive.cc.c1_c2 and drive.c2_hold and lib.get_controls_allowed()
  assert fs_bits(out)[:3] == (True, False, True)
  out = c2_hold(drive, 1, brake_hold=True, gas=True)
  assert drive.cc.c1_fs_stage == 0 and not drive.cc.c1_c2 and not out  # OP lets go
  lib.safety_rx_hook(packet(CANPacker(DBC).make_can_msg('PedalandBrake', 0, {'AccPedal': 30})))  # the panda sees the gas
  assert not lib.get_controls_allowed()
  c2_hold(drive, 1, brake_hold=True, gas=True, long_active=False, enabled=False)
  assert not drive.c2_hold  # the driver drives off: ACC off at once


def test_c2_failure_lets_go_with_the_alert(fullstop_flags):
  drive = Drive(param=50)
  to_c2(drive)
  c2_hold(drive, 100)
  c2_hold(drive, 5, brake_hold=True)
  out = c2_hold(drive, 1)  # the hold is lost
  assert drive.cc.c1_fs_stage == 5 and not drive.cc.c1_c2 and not out and not drive.cc.c1_handoff
  c2_hold(drive, CarControllerParams.C1_C2_END_FRAMES - 5)
  assert drive.c2_hold  # still engaged for the BRAKE alert
  c2_hold(drive, 10)
  assert not drive.c2_hold


def test_c2_held_at_most_a_minute(fullstop_flags):
  drive = Drive(param=50)
  to_c2(drive)
  c2_hold(drive, 100)
  c2_hold(drive, 5, brake_hold=True)
  assert drive.cc.c1_fs_stage == 4
  c2_hold(drive, CarControllerParams.C1_C2_MAX_FRAMES, brake_hold=True)
  assert drive.cc.c1_fs_stage == 5


# C3: the camera shown the ECM's ACC state off from OP's stopping frames on (C1_OP_C3_FLAG)
@pytest.fixture
def c3_flags(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  flags = (CarControllerParams.C1_OP_STOP_BRAKE_FLAG, CarControllerParams.C1_OP_FULLSTOP_FLAG, CarControllerParams.C1_OP_C3_FLAG)
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in flags)
  assert not CarControllerParams.C1_FULLSTOP_HOLD


def c3_step(drive, **kwargs):
  return stop_brake(drive, 1, fsm0=kwargs.pop("fsm0", FSM0_ACTIVE), ecm=True, **kwargs)


def ecm_sent(drive):
  return [(a, d) for a, d, b in drive.relays if a in (0x2C5, 0x2B5) and b == 2]


def ecm3_sent(drive):
  return [d for a, d, b in drive.relays if a == 0x145 and b == 2]


def test_c3_shows_acc_off_while_op_stops_and_holds(c3_flags):
  drive = Drive(param=50)
  for _ in range(200):
    c3_step(drive, v_ego=6.)
  assert drive.cc.c1_fs_stage == 1 and not ecm_sent(drive)
  c3_step(drive, v_ego=0.5)
  assert drive.cc.c1_fs_stage == 2 and drive.c2_hold
  c3_step(drive, v_ego=0.5)
  sent = dict(ecm_sent(drive))
  # consistent ACC-off for the camera (double logic): 0x2C5 speed target zeroed, 0x2B5 BOTH active markers clear (byte4 bit0 + byte2 bit6)
  assert sent[0x2C5][1] == 0 and sent[0x2B5][4] & 1 == 0 and sent[0x2B5][2] & 0x40 == 0
  assert not [c for c in drive.cancels if c[2] == 2]  # no camera-only Cancel in C3
  c3_step(drive, v_ego=0.5, fsm0=FSM0_STANDBY, cam_active=False)  # standby while rolling
  assert drive.cc.c1_c2 and lib.get_controls_allowed()
  c3_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False)
  assert drive.cc.c1_fs_stage == 3
  for _ in range(100):
    c3_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False)
  out = None
  for _ in range(500):
    out = c3_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False, brake_hold=True)
  assert drive.cc.c1_fs_stage == 4 and drive.c2_hold and fs_bits(out)[:3] == (True, False, True) and ecm_sent(drive)


def test_c3_off_hands_over(fullstop_flags, monkeypatch):
  monkeypatch.setattr(CarControllerParams, "C1_FULLSTOP_HOLD", False)
  drive = Drive(param=50)
  for _ in range(200):
    c3_step(drive, v_ego=6.)
  c3_step(drive, v_ego=0.5)
  c3_step(drive, v_ego=0.5)
  assert not ecm_sent(drive) and not drive.c2_hold


# Commanded stop test: an LKA double-tap brakes to a stop and holds, planner-independent (C1_OP_CMD_STOP_FLAG)
@pytest.fixture
def cmd_stop_flag(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path == CarControllerParams.C1_OP_CMD_STOP_FLAG)
  assert not CarControllerParams.C1_FULLSTOP_HOLD  # no other hold path: proves the double-tap alone drives it


def double_tap(drive, v_ego=10., **kwargs):
  # two dash-LKA-switch edges within the window = a double-tap; prev starts False, so False,True,False gives two edges
  for lka in (False, True, False):
    out = drive.step(0., lka=lka, ecm=True, fsm0=FSM0_ACTIVE, v_ego=v_ego, **kwargs)
  return out


def cmd_step(drive, **kwargs):
  # the planner is NOT braking (accel 0, no stop_braking): proves the commanded stop is planner-independent
  return drive.step(0., lka=False, ecm=True, fsm0=kwargs.pop("fsm0", FSM0_ACTIVE), **kwargs)


def test_cmd_stop_arms_on_a_double_tap_only_in_range(cmd_stop_flag):
  drive = Drive(param=50)
  double_tap(drive, v_ego=20.)  # 72 km/h: out of the 30-45 km/h window
  assert not drive.cc.c1_cmd_stop
  double_tap(drive, v_ego=10.)  # 36 km/h: arms
  assert drive.cc.c1_cmd_stop


def test_cmd_stop_needs_two_edges_and_the_flag(cmd_stop_flag, monkeypatch):
  drive = Drive(param=50)
  drive.step(0., lka=False, ecm=True, fsm0=FSM0_ACTIVE, v_ego=10.)
  drive.step(0., lka=True, ecm=True, fsm0=FSM0_ACTIVE, v_ego=10.)  # a single toggle, one edge
  assert not drive.cc.c1_cmd_stop
  # and with the flag off, even a double-tap does nothing
  import opendbc.car.volvo.carcontroller as carcontroller
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: False)
  other = Drive(param=50)
  double_tap(other, v_ego=10.)
  assert not other.cc.c1_cmd_stop


# handoff 0.36: route 91's double-tap as the car sends it (CEM0 LKA_State 0 -> 1 -> 0 within 0.2-0.3 s), at the device's
# flags with either car-start param, commands OP's solo stop with the planner asking nothing
DEVICE_FLAGS = (CarControllerParams.C1_OP_EARLY_CANCEL_FLAG, CarControllerParams.C1_OP_FULLSTOP_HOLD_FLAG,
                CarControllerParams.C1_OP_BRAKE_FLAG, CarControllerParams.C1_OP_DEEPEN_FLAG, CarControllerParams.C1_OP_FULLSTOP_FLAG,
                CarControllerParams.C1_OP_STOP_BRAKE_FLAG)


def drive_at(param):
  drive = Drive(param=param)
  cp = long_params()
  cp.safetyConfigs[0].safetyParam = param
  drive.cc = CarController(DBCS[CAR.VOLVO_V40], cp)
  return drive


def route91_double_tap(drive, v_ego):
  for lka, frames in ((False, 5), (True, 25), (False, 5)):
    for _ in range(frames):
      drive.step(0., lka=lka, ecm=True, fsm0=FSM0_ACTIVE, v_ego=v_ego)


@pytest.mark.parametrize("param, takeover", [(178, False), (50 | 64, True)])
def test_cmd_stop_double_tap_commands_a_solo_stop_at_114_and_178(monkeypatch, param, takeover):
  import opendbc.car.volvo.carcontroller as carcontroller
  CCP = CarControllerParams
  flags = DEVICE_FLAGS + (CCP.C1_OP_CMD_STOP_FLAG,) + ((CCP.C1_OP_TAKEOVER_FLAG,) if takeover else (CCP.C1_OP_PULLAWAY_FLAG,))
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in flags)
  logs = []
  monkeypatch.setattr(carcontroller.carlog, "warning", lambda m, *a, **k: logs.append(m))
  drive = drive_at(param)
  assert drive.cc.c1_tko_capable == takeover
  route91_double_tap(drive, v_ego=32.8 / 3.6)  # route 91 67.17 s: 32.8 km/h, long active, no lead, feet off
  assert drive.cc.c1_cmd_stop and drive.cc.c1_cmd_stop_enabled
  assert any("volvo_c1_cmdstop armed (double-tap) at 32.8 km/h" in m for m in logs), logs
  for _ in range(100):  # the planner asks nothing (accel 0, no stop_braking)
    cmd_step(drive, v_ego=8.)
  assert drive.cc.c1_ob_stop and drive.cc.c1_fs_stage == 1 and drive.cc.c1_want <= CCP.C1_CMD_STOP_DECEL
  assert drive.cc.c1_tko_armed == takeover


def test_cmd_stop_double_tap_with_the_toggle_off_is_logged(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in DEVICE_FLAGS)  # route 91: no cmd-stop file
  logs = []
  monkeypatch.setattr(carcontroller.carlog, "warning", lambda m, *a, **k: logs.append(m))
  drive = drive_at(50 | 64)
  route91_double_tap(drive, v_ego=32.8 / 3.6)
  assert not drive.cc.c1_cmd_stop
  assert [m for m in logs if "cmdstop" in m] == ["volvo_c1_cmdstop double-tap ignored at 32.8 km/h: the vehicle page's commanded stop is Off"]


def test_cmd_stop_double_tap_out_of_conditions_logs_why(cmd_stop_flag, monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  logs = []
  monkeypatch.setattr(carcontroller.carlog, "warning", lambda m, *a, **k: logs.append(m))
  drive = Drive(param=50)
  double_tap(drive, v_ego=20., lead=True)  # 72 km/h behind a car
  assert not drive.cc.c1_cmd_stop
  assert any("double-tap ignored at 72.0 km/h: lead, outside 30-45 km/h" in m for m in logs), logs


def test_cmd_stop_brakes_to_a_standstill_and_holds_without_the_planner(cmd_stop_flag):
  drive = Drive(param=50)
  double_tap(drive, v_ego=10.)
  assert drive.cc.c1_cmd_stop
  for _ in range(200):  # planner asks nothing, yet OP brakes down on the commanded decel
    cmd_step(drive, v_ego=6.)
  assert drive.cc.c1_fs_stage == 1 and not ecm_sent(drive)
  cmd_step(drive, v_ego=0.5)
  assert drive.cc.c1_fs_stage == 2 and dict(ecm_sent(drive))  # the C3 double-logic mask goes out
  sent = dict(ecm_sent(drive))
  assert sent[0x2C5][1] == 0 and sent[0x2B5][4] & 1 == 0 and sent[0x2B5][2] & 0x40 == 0
  cmd_step(drive, v_ego=0.5, fsm0=FSM0_STANDBY, cam_active=False)
  cmd_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False)
  assert drive.cc.c1_fs_stage == 3
  out = None
  for _ in range(500):
    out = cmd_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False, brake_hold=True)
  assert drive.cc.c1_fs_stage == 4 and drive.cc.c1_cmd_stop and ecm_sent(drive) and fs_bits(out)[:3] == (True, False, True)


def test_cmd_stop_ends_on_the_gas(cmd_stop_flag):
  drive = Drive(param=50)
  double_tap(drive, v_ego=10.)
  for _ in range(50):
    cmd_step(drive, v_ego=6.)
  assert drive.cc.c1_fs_stage == 1 and drive.cc.c1_cmd_stop
  cmd_step(drive, v_ego=6., gas=True)
  assert not drive.cc.c1_cmd_stop and drive.cc.c1_fs_stage == 0


def test_cmd_stop_aborts_on_a_lead(cmd_stop_flag):
  drive = Drive(param=50)
  double_tap(drive, v_ego=10.)
  assert drive.cc.c1_cmd_stop
  cmd_step(drive, v_ego=6., lead=True)  # a car appears ahead: hand the stop back, don't force it
  assert not drive.cc.c1_cmd_stop


def fsm0_hold_sent(drive):
  return [d for a, d, b in drive.relays if a == FSM0_ID and b == 0]


def test_cmd_stop_hold_replays_the_active_fsm0_not_the_standby(cmd_stop_flag):
  # route 00000057: the hold frame built from the LIVE frame carried byte4=0x5c (standby) when the camera dropped out and
  # the brake module let go. It must replay the captured ACTIVE 0x30 (byte4=0) instead. FSM0_ACTIVE byte4=0, FSM0_STANDBY byte4=0x20.
  drive = Drive(param=50)
  double_tap(drive, v_ego=10.)  # captures the clean active 0x30 on the approach
  for _ in range(200):
    cmd_step(drive, v_ego=6.)
  cmd_step(drive, v_ego=0.5)
  cmd_step(drive, v_ego=0.5, fsm0=FSM0_STANDBY, cam_active=False)  # camera drops to standby
  held = None
  for _ in range(5):
    cmd_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False)
    s = fsm0_hold_sent(drive)
    if s:
      held = s[-1]
  assert held is not None
  assert held[4] == 0x00 and (held[7] & 0x04)  # the ACTIVE byte4 (not the standby 0x20), ACCStatusActive set


def test_cmd_stop_masks_the_brake_hold_to_the_camera(cmd_stop_flag):
  # routes 57/5a: the FSM faults if it sees the brake module's hold (0x1B0 byte2 bit6) while C3 shows ACC off. OP keeps
  # relaying 0x1B0 to the camera through the hold with the hold flag cleared (leomonde's V60 masks it too).
  drive = Drive(param=50)
  double_tap(drive, v_ego=10.)
  for _ in range(200):
    cmd_step(drive, v_ego=6.)
  brake_held = bytes([0x00, 0x00, 0x40, 0x00, 0x00, 0x00, 0x00, 0x00])  # the car reports BrakeHold (byte2 bit6)
  cmd_step(drive, v_ego=0.5, brake_msg=brake_held)
  cmd_step(drive, v_ego=0.5, fsm0=FSM0_STANDBY, cam_active=False, brake_msg=brake_held)
  relayed = None
  for _ in range(5):
    cmd_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False, brake_hold=True, brake_msg=brake_held)
    r = [d for a, d, b in drive.relays if a == BRAKE_MSGS and b == 2]
    if r:
      relayed = r[-1]
  assert relayed is not None and drive.cc.c1_c2  # relayed through the standstill hold
  assert relayed[2] & 0x40 == 0  # the hold flag masked to the camera (byte2 bit6 cleared)


def test_hold_masked_for_30_seconds(cmd_stop_flag):
  # the mask must hold the whole stop, not just the latch instant: relay 0x1B0 to the camera with the hold cleared for 30 s
  drive = Drive(param=50)
  double_tap(drive, v_ego=10.)
  for _ in range(200):
    cmd_step(drive, v_ego=6.)
  brake_held = bytes([0x00, 0x00, 0x40, 0x00, 0x00, 0x00, 0x00, 0x00])
  cmd_step(drive, v_ego=0.5, brake_msg=brake_held)
  cmd_step(drive, v_ego=0.5, fsm0=FSM0_STANDBY, cam_active=False, brake_msg=brake_held)
  relayed = masked = 0
  for _ in range(3000):  # 30 s at 100 Hz (every relayed frame is also tx-validated by the panda in step())
    cmd_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False, brake_hold=True, brake_msg=brake_held)
    r = [d for a, d, b in drive.relays if a == BRAKE_MSGS and b == 2]
    if r:
      relayed += 1
      masked += int(r[-1][2] & 0x40 == 0)
  assert drive.cc.c1_c2 and drive.cc.c1_fs_stage == 4  # held hands-free the whole 30 s
  assert relayed > 2900 and masked == relayed  # relay never lapsed; the hold stayed masked the whole time


def test_ecm3_hold_flag_masked_for_30_seconds(cmd_stop_flag):
  # The ECM standstill-hold flag (0x145 byte0 0xA9) precedes EVERY observed FSM fault by 20-40 ms (routes 57/5b/5c) while C3
  # tells the same camera "ACC off". C3 must hold it at 0xA1 (bits 3/4 cleared) to the camera for the whole stop - and replay
  # the counter/checksum/status intact or the camera rejects the frame. Every relayed frame is also panda-tx-validated in step().
  drive = Drive(param=50)
  double_tap(drive, v_ego=10.)
  for _ in range(200):
    cmd_step(drive, v_ego=6.)
  brake_held = bytes([0x00, 0x00, 0x40, 0x00, 0x00, 0x00, 0x00, 0x00])
  cmd_step(drive, v_ego=0.5, brake_msg=brake_held)
  cmd_step(drive, v_ego=0.5, fsm0=FSM0_STANDBY, cam_active=False, brake_msg=brake_held)
  sent = masked = 0
  for _ in range(3000):  # 30 s at 100 Hz
    cmd_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False, brake_hold=True, brake_msg=brake_held)
    r = ecm3_sent(drive)
    if r:
      sent += 1
      masked += int(r[-1][0] & 0x18 == 0)  # byte0 bits 3/4 (the hold-flag) cleared -> camera sees the normal state
  assert drive.cc.c1_c2 and drive.cc.c1_fs_stage == 4  # held hands-free the whole 30 s
  assert sent > 2900 and masked == sent  # the hold-flag stayed hidden the entire hold, never lapsed
  last = ecm3_sent(drive)[-1]
  assert last[0] == (ECM3_HOLD[0] & 0xE7) and last[6] == ECM3_HOLD[6] and last[7] == ECM3_HOLD[7]  # only byte0 changed


def test_hold_masked_for_190_seconds(cmd_stop_flag):
  # a long red light: the hold + mask must survive ~190 s (OP cap 195 s, panda 200 s, inside the 240 s factory limit)
  drive = Drive(param=50)
  double_tap(drive, v_ego=10.)
  for _ in range(200):
    cmd_step(drive, v_ego=6.)
  brake_held = bytes([0x00, 0x00, 0x40, 0x00, 0x00, 0x00, 0x00, 0x00])
  cmd_step(drive, v_ego=0.5, brake_msg=brake_held)
  cmd_step(drive, v_ego=0.5, fsm0=FSM0_STANDBY, cam_active=False, brake_msg=brake_held)
  masked = checked = 0
  for i in range(19000):  # 190 s at 100 Hz (every frame is also panda-tx-validated in step())
    cmd_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False, brake_hold=True, brake_msg=brake_held)
    if i % 500 == 0:
      r = [d for a, d, b in drive.relays if a == BRAKE_MSGS and b == 2]
      if r:
        checked += 1
        masked += int(r[-1][2] & 0x40 == 0)
  assert drive.cc.c1_c2 and drive.cc.c1_fs_stage == 4  # still holding at 190 s (not ended at the old 58 s cap)
  assert checked > 30 and masked == checked  # stayed masked throughout


# c1v40noaeb takeover (C1_OP_TAKEOVER_FLAG, param 114): the camera (FSM AEB) in standby only from OP's own stop approach below
# 25 km/h, through OP's hold and launch, to the resync Set above 33 km/h. Every frame OP sends goes through volvo_c1.h at 114.
C1_TKO_PARAM = 50 | 64
FSM2_STANDBY = bytes.fromhex("9000df5454d001bd")  # the camera's 0x160 in standby (byte 2 bit 1: its standby marker)
FSM2_MASK = bytes.fromhex("6fff2abfff2fff7f")  # the camera's every-5th masked copy = the previous frame AND this
ECM3_ENG = bytes.fromhex("a11068fc8dea51ff")  # 0x145: the ECM engaged (byte 7 ff), not holding (byte 0 a1)
ECM3_ENG_HOLD = bytes.fromhex("b91068fc8dee11ff")  # engaged and in its standstill hold (byte 0 b9)
BRAKE_MSG_HOLD = bytes.fromhex("fc00e0000000c000")  # 0x1B0 byte 2 bit 6: the BCM holds
BRAKE_MSG_FREE = bytes.fromhex("fc00a0000000c000")
FSM4_ACTIVE = bytes.fromhex("40000000001dde62")


def masked(dat: bytes) -> bytes:
  return bytes(a & b for a, b in zip(dat, FSM2_MASK, strict=True))


@pytest.fixture
def takeover_flags(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  flags = (CarControllerParams.C1_OP_STOP_BRAKE_FLAG, CarControllerParams.C1_OP_FULLSTOP_FLAG,
           CarControllerParams.C1_OP_BRAKE_FLAG, CarControllerParams.C1_OP_TAKEOVER_FLAG)
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in flags)


class Tko:
  """A drive at 100 Hz with the panda's clock advancing: the camera's 0x160 at 50 Hz (every 5th its masked copy), 0x30
  (byte 4 alternating 0x00/0x5c 60/40 as the camera's, route 8f), the ECM's 0x145, the brake light and the car's buttons every
  step; with fsm5 the camera's 0x355 at 10 Hz (0xCB active, 0xCF standby, byte 5 alternating)."""
  def __init__(self, fsm5=False, active_fsm0=None, fsm4_active=None, fsm4_standby=None, fsm2_active=None):
    self.drive = Drive(param=C1_TKO_PARAM)
    self.t = 1_000_000
    self.n = 0
    self.sent = []
    self.fsm5 = fsm5
    self.active_fsm0 = active_fsm0 or FSM0_ACTIVE  # the camera's active 0x30 (route 8f: 0x8e, its last frame 0x9e)
    self.fsm4_active = fsm4_active or FSM4_ACTIVE  # the camera's 0x280 (route 93: brake mode in the stop approach)
    self.fsm4_standby = fsm4_standby or self.fsm4_active
    self.fsm2_active = fsm2_active or FSM2_DRIVE  # the camera's active 0x160 (FSM2_DRIVE has byte 0 bit 5, route 93's doesn't)

  def step(self, cam="active", v=20., ecm3=ECM3_ENG, hold=False, fsm2=None, **kwargs):
    self.t += 10_000
    lib.set_timer(self.t)
    lib.safety_rx_hook(packet((0xF5, bytes([0, 0, 0, 0x40, 0, 0, 0, 0]), 0)))  # the brake light off
    # the driver's pedal reaches the panda too (0x55 AccPedal, 0.1 %), not only CarState
    lib.safety_rx_hook(packet(CANPacker(DBC).make_can_msg('PedalandBrake', 0, {'AccPedal': 300 if kwargs.get("gas") else 0})))
    self.n += 1
    base = fsm2 or (self.fsm2_active if cam == "active" else FSM2_STANDBY)
    request = masked(base) if self.n % 5 == 0 else base
    fsm0 = self.active_fsm0 if cam == "active" else FSM0_STANDBY
    fsm0 = fsm0[:4] + bytes([fsm0[4] | (0x5c if self.n % 5 in (1, 3) else 0)]) + fsm0[5:]
    if self.fsm5 and self.n % 10 == 0:
      kwargs.setdefault("fsm5", (FSM5_ACTIVE_65 if cam == "active" else FSM5_STANDBY_65)[(self.n // 10) % 2])
    if kwargs.get("resume"):
      lib.safety_rx_hook(packet((BUTTONS, BUTTONS_STOCK[:7] + b"\x20", 0)))  # the driver's press reaches the panda too
    mode = self.fsm4_active if cam == "active" else self.fsm4_standby
    out = self.drive.step(kwargs.pop("accel", 0.3), request=request, mode=mode, fsm0=fsm0, cam_active=cam == "active",
                          button=BUTTONS_STOCK, stock_buttons=True, ecm=True, ecm3=ecm3, feed_speed=True,
                          v_ego=v, standstill=v < 0.05, brake_hold=hold,
                          brake_msg=BRAKE_MSG_HOLD if hold else BRAKE_MSG_FREE, **kwargs)
    self.sent.append(self.drive.cancels)
    return out


def tko_to_hold(tko):
  """Drive, approach a stop below 25 km/h (the camera cancelled to standby), stop and hold; returns at stage 4."""
  cc = tko.drive.cc
  for _ in range(100):
    tko.step(v=30.)  # the camera active: the templates
  assert cc.c1_tpl_160s.keys() == {0x00, 0x80}
  for _ in range(40):
    tko.step(v=6., accel=-1.5, stop_braking=True, stop_decel=1.5)  # OP's stop: stage 1, the camera still active
  assert cc.c1_fs_stage >= 1 and cc.c1_tko_scoped
  assert any(b == 2 and d[7] == 0x10 for s in tko.sent[-40:] for _, d, b in s)  # cancelled for the camera only
  for _ in range(20):
    tko.step(cam="standby", v=6., accel=-1.5, stop_braking=True, stop_decel=1.5)
  assert cc.c1_tko_standby and lib.get_controls_allowed()
  for i in range(60):
    tko.step(cam="standby", v=max(6. - i * 0.15, 0.5), accel=-1.5, stop_braking=True, stop_decel=1.5)  # ~-1.5 m/s^2
  for _ in range(20):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, stop_braking=True, accel=-0.4)
  for _ in range(CarControllerParams.C1_FULLSTOP_FLAG_A_FRAMES + 20):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, stop_braking=True, accel=-0.4)
  assert cc.c1_fs_stage == 4 and lib.get_controls_allowed()


def test_takeover_full_cycle(takeover_flags, op_resume_is_green):
  # stop, hold (no early Cancel), Resume Assist's request -> launch, resync above 33 km/h, the camera back: every frame
  # accepted by volvo_c1.h at 114, the controls never dropped
  tko = Tko()
  cc = tko.drive.cc
  tko_to_hold(tko)
  hold_start = len(tko.sent)
  for _ in range(300):  # 3 s held: no Cancel to the ECM, the BCM's hold not the driver's brake
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  assert not any(b == 0 and d[7] == 0x10 for s in tko.sent[hold_start:] for _, d, b in s)
  assert cc.c1_fs_stage == 4 and lib.get_controls_allowed()
  for _ in range(5):  # the lead moved: Resume Assist's request -> OP's Resume to the ECM
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, cruise_resume=True)
  assert any(b == 0 and d[7] == 0x20 for s in tko.sent[-5:] for _, d, b in s)
  tko.step(cam="standby", v=0., ecm3=ECM3_ENG, hold=False, accel=-0.4)  # the ECM leaves its hold, the BCM lets go
  assert cc.c1_fs_stage == 0 and cc.c1_tko_launch_frame is not None
  out = None
  for _ in range(40):
    out = tko.step(cam="standby", v=0.3, accel=0.)  # openpilot not braking yet: the launch ramp drives
  assert (out[FSM2][7] & 0x7F) - 64 >= 5 and out[FSM4][6] & 0x3 == LongMode.DRIVE
  for i in range(60):
    tko.step(cam="standby", v=0.5 + i * 0.1, accel=1.0)
  assert cc.c1_tko_launch_frame is None  # OP's long has it from 5 km/h
  sets = []
  for i in range(400):
    tko.step(cam="standby", v=min(6. + i * 0.05, 11.), accel=1.0)
    sets += [d for s in tko.sent[-1:] for _, d, b in s if b == 2 and d[7] == 0x80]
  assert sets and lib.get_controls_allowed()  # the resync Set burst to the camera only
  for _ in range(20):
    tko.step(cam="active", v=11., accel=0.5)  # the camera back on: ACC the camera's again, OP still engaged
  assert not cc.c1_tko_scoped and lib.get_controls_allowed()


# Handoff 0.33: the takeover's hold in the stock hold's shape. Every OP-owned hold with the camera in standby was dropped by the
# ECM after 6-15 s (60/65/67/8f), while the camera's own hold ran 102 s (route 77). What the car saw differed in: the 0x160
# request (0 vs the camera's -1 count), its measured-accel bytes (8f: the moving capture's, frozen), 0x355 byte 0 (8f: 0xCB in
# the ECM's b9, the camera's own is 0xCF), 0x30 byte 4 (8f: one variant only) and byte 7 bit 4 (all four: 0x9e throughout).
FSM0_ACTIVE_9E = FSM0_ACTIVE[:7] + bytes([FSM0_ACTIVE[7] | 0x10])  # the camera's last active frame before its standby (8f)


def tko_hold_frames(tko, steps, **kwargs):
  """OP's 0x160 / 0x30 / 0x355 to the car over steps of the takeover's hold (each one tx-validated in Drive.step)"""
  req, fsm0, fsm5 = [], [], []
  for _ in range(steps):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, **kwargs)
    req += [d for a, d, b in tko.drive.long_sends if a == FSM2 and b == 0]
    fsm0 += [d for a, d, b in tko.drive.relays if a == FSM0_ID and b == 0]
    fsm5 += [d for a, d, b in tko.drive.relays if a == FSM5_ID and b == 0]
  return req, fsm0, fsm5


def test_takeover_hold_asks_for_minus_one_count(takeover_flags):
  # route 77: flag B only, request -1 on both 0x160 types (route 8f sent 0), the stopping bit on
  tko = Tko()
  tko_to_hold(tko)
  req, _, _ = tko_hold_frames(tko, 100)
  assert {d[0] & 0x80 for d in req} == {0x00, 0x80}
  assert all(d[0] & 0x08 and not d[2] & 0x20 and d[5] & 0x20 and (d[7] & 0x7F) - 64 == -1 for d in req)


@pytest.mark.parametrize("request_counts, ok", [(0, True), (-1, True), (-2, True), (-3, False)])
def test_panda_hold_request_floor(takeover_flags, request_counts, ok):
  # volvo_c1.h: flag B alone at a standstill down to VOLVO_C1_HOLD_REQUEST_MIN (-2: 8e's lead hold), not below
  tko = Tko()
  tko_to_hold(tko)
  req, _, _ = tko_hold_frames(tko, 5)
  for d in req[-2:]:  # one of each type
    frame = d[:7] + bytes([(d[7] & 0x80) | (64 + request_counts)])
    assert lib.safety_tx_hook(packet((FSM2, frame, 0))) == ok


def test_takeover_measured_accel_stays_live(takeover_flags):
  # route 8f held -0.9 m/s^2 (the moving capture) through the standstill; the camera's own hold reports ~0 (77: 0x14 0x04)
  tko = Tko()
  tko_to_hold(tko)
  live = FSM2_STANDBY[:3] + bytes([(FSM2_STANDBY[3] & 0xF8) | 0x04, 0x04]) + FSM2_STANDBY[5:]
  req, _, _ = tko_hold_frames(tko, 50, fsm2=live)
  assert req and all(d[3] & 0x07 == 0x04 and d[4] == 0x04 for d in req)
  assert all(d[3] & 0x80 == 0 for d in req)  # the template's bits, never the standby marker of the live frame
  frozen = req[-1][:4] + FSM2_DRIVE[4:5] + req[-1][5:]  # the template's own measured accel: refused now
  assert FSM2_DRIVE[4] != 0x04 and not lib.safety_tx_hook(packet((FSM2, frozen, 0)))


def test_takeover_fsm5_cf_in_the_ecm_hold_cb_after(takeover_flags):
  # the camera's own 0x355 goes 0xCB -> 0xCF with the ECM's b9 and back at the resume (8e 475.66 / 484.37); 8f sent 0xCB
  tko = Tko(fsm5=True)
  cc = tko.drive.cc
  tko_to_hold(tko)
  _, _, held = tko_hold_frames(tko, 300)
  assert len(held) >= 25 and all(d[0] == 0xCF for d in held)
  for _ in range(5):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, cruise_resume=True)
  after = []
  for i in range(100):  # the ECM out of its hold, the launch
    tko.step(cam="standby", v=0.3 + i * 0.02, ecm3=ECM3_ENG, accel=0.3)
    after += [d for a, d, b in tko.drive.relays if a == FSM5_ID and b == 0]
  assert cc.c1_tko_scoped and len(after) >= 8 and all(d[0] == 0xCB for d in after)
  bad = after[-1][:1] + after[-1][1:5] + bytes([0x55 if after[-1][5] == 0xAA else 0xAA]) + after[-1][6:]
  assert not lib.safety_tx_hook(packet((FSM5_ID, bytes([0xCF]) + bad[1:], 0)))  # 0xCF only in the ECM's hold


def test_takeover_hold_fsm0_follows_both_variants_bit4_clear(takeover_flags):
  # route 8f: both variants captured but the hold sent 0x00 only (1611/1616: _c1_fsm0_hold_src ran twice a frame and its flip
  # landed on the same template), all 0x9e. Now each hold frame takes the live frame's variant, byte 7 bit 4 cleared
  tko = Tko(active_fsm0=FSM0_ACTIVE_9E)
  tko_to_hold(tko)
  _, fsm0, _ = tko_hold_frames(tko, 500)
  assert len(fsm0) == 500
  assert sum(d[4] == 0x5c for d in fsm0) == 200 and sum(d[4] == 0x00 for d in fsm0) == 300  # the camera's 60/40
  assert all(d[7] == 0x8e and d[3] == 0 for d in fsm0)
  assert not lib.safety_tx_hook(packet((FSM0_ID, fsm0[-1][:7] + bytes([0x9a]), 0)))  # never the standby status


def test_takeover_hold_keeps_the_stock_shape_past_30_s(takeover_flags):
  # F2's pass mark (> 30 s): 35 s of the hold in the stock hold's shape, every frame accepted, controls and the takeover kept
  tko = Tko(fsm5=True, active_fsm0=FSM0_ACTIVE_9E)
  cc = tko.drive.cc
  tko_to_hold(tko)
  req, fsm0, fsm5 = tko_hold_frames(tko, 3500)
  assert cc.c1_fs_stage == 4 and cc.c1_tko_scoped and cc.c1_tko_standby and lib.get_controls_allowed()
  assert len(req) == 3500 and all((d[7] & 0x7F) - 64 == -1 and d[5] & 0x20 and not d[2] & 0x20 for d in req)
  assert all(d[3] & 0x07 == FSM2_STANDBY[3] & 0x07 and d[4] == FSM2_STANDBY[4] for d in req)  # live measured accel
  assert len(fsm0) == 3500 and {d[4] for d in fsm0} == {0x00, 0x5c} and all(d[7] == 0x8e for d in fsm0)
  assert len(fsm5) >= 340 and all(d[0] == 0xCF for d in fsm5)
  assert not any(b == 0 and d[7] == 0x10 for s in tko.sent[-3500:] for _, d, b in s)  # no Cancel to the ECM


# Handoff 0.34 Part B: what the camera receives. It follows the ECM, not the button: at all 6 real Cancels (8e/8f/90) the ECM's
# 0x145 byte 7 went ff/fb -> fe/fa, then 0x2B5's active markers, and the camera went to a clean standby 10-40 ms later. Route 8f's
# camera-only Cancel was held 21 s and left the ECM engaged on bus 2 (C3 only from stage 2, with 0x2C5's set speed zeroed, which
# stock standby keeps): the camera stayed active 5 s, to its own no-lead drop at the standstill, and in between (stage 3's last
# flag A + 0.3 s to that drop) the 0x1B0 relay was refused and it got the BCM's raw hold.
def tko_bus2(tko, steps, **kwargs):
  """steps of the takeover; per step OP's frames to the camera (bus 2) by address, each one tx-validated in Drive.step"""
  out = []
  for _ in range(steps):
    tko.step(**kwargs)
    frames = {}
    for a, d, b in tko.drive.relays + tko.drive.cancels:
      if b == 2 and (a, d, b) not in tko.drive.refused:
        frames.setdefault(a, []).append(d)
    out.append(frames)
  return out


def press_runs(steps) -> list[tuple[int, int]]:
  """(start, length) of the runs of steps with a camera-only Cancel"""
  runs = []
  for i, f in enumerate(steps):
    pressed = any(d[7] == 0x10 for d in f.get(BUTTONS, []))
    if pressed and (not runs or runs[-1][0] + runs[-1][1] != i):
      runs.append((i, 1))
    elif pressed:
      runs[-1] = (runs[-1][0], runs[-1][1] + 1)
  return runs


def test_takeover_cancel_is_a_press_not_held(takeover_flags):
  # a driver's Cancel is a press (~0.3 s); 8f held it 21 s. Pressed again each second while the camera stays active (the
  # panda's 1.5 s window for its drop), and never once it is in standby
  tko = Tko()
  for _ in range(100):
    tko.step(v=30.)
  steps = tko_bus2(tko, 300, v=6., accel=-1.5, stop_braking=True, stop_decel=1.5)  # the camera ignores it 3 s
  runs = press_runs(steps)
  assert tko.drive.cc.c1_tko_scoped and len(runs) == 3
  assert all(n == CarControllerParams.C1_TKO_CANCEL_FRAMES for _, n in runs)
  assert [b[0] - a[0] for a, b in zip(runs, runs[1:], strict=False)] == [CarControllerParams.C1_TKO_CANCEL_RETRY_FRAMES] * 2
  standby = tko_bus2(tko, 500, cam="standby", v=6., accel=-1.5, stop_braking=True, stop_decel=1.5)
  assert tko.drive.cc.c1_tko_standby and lib.get_controls_allowed()
  assert not press_runs(standby)


def test_takeover_shows_the_camera_the_ecm_standby_from_the_cancel(takeover_flags):
  # the stock order: the press, then ~60 ms later the ECM's standby (0x145 byte 7 ff -> fe, 0x2B5's markers off, 0x2C5 as it
  # is), all while the camera is still active and the car moving
  tko = Tko()
  for _ in range(100):
    tko.step(v=30.)
  steps = tko_bus2(tko, 40, v=6., accel=-1.5, stop_braking=True, stop_decel=1.5)
  press = press_runs(steps)[0][0]
  c3 = next(i for i, f in enumerate(steps) if 0x145 in f)
  assert CarControllerParams.C1_TKO_C3_DELAY_FRAMES <= c3 - press <= CarControllerParams.C1_TKO_C3_DELAY_FRAMES + 2  # with OP's flags
  after = steps[c3:]
  assert all(0x145 in f and 0x2B5 in f and 0x2C5 in f for f in after)
  assert all(d == bytes([ECM3_ENG[0] & 0xE7]) + ECM3_ENG[1:7] + bytes([0xFE]) for f in after for d in f[0x145])
  assert all(d == ECM7_ON[:2] + bytes([ECM7_ON[2] & 0xBF, ECM7_ON[3], ECM7_ON[4] & 0xFE]) + ECM7_ON[5:] for f in after for d in f[0x2B5])
  assert all(d == ECM_ACC_ON for f in after for d in f[0x2C5])  # the set speed (byte 1) kept
  for addr in (0x145, 0x2B5, 0x2C5):
    assert lib.safety_fwd_hook(0, addr) == -1  # the car's own frames stay off the camera meanwhile


def test_takeover_hold_shows_the_ecm_standby(takeover_flags):
  # in the hold too: 0x145 with the ECM's hold flag cleared (C3, as before) and byte 7 fe, 0x2C5 unchanged
  tko = Tko()
  tko_to_hold(tko)
  steps = tko_bus2(tko, 100, cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  assert all(d == bytes([0xA1]) + ECM3_ENG_HOLD[1:7] + bytes([0xFE]) for f in steps for d in f[0x145])
  assert all(d == ECM_ACC_ON for f in steps for d in f[0x2C5])


def test_takeover_relays_the_bcm_hold_until_the_cameras_drop(monkeypatch):
  # as 8e/8f: the camera stays active through the stop and drops ~2 s after the standstill (its own no-lead rule). Every
  # step from the BCM's hold on, the camera gets the masked 0x1B0 (Drive.step: accepted) and never the car's own
  import opendbc.car.volvo.carcontroller as carcontroller
  flags = (CarControllerParams.C1_OP_STOP_BRAKE_FLAG, CarControllerParams.C1_OP_FULLSTOP_FLAG, CarControllerParams.C1_OP_BRAKE_FLAG,
           CarControllerParams.C1_OP_TAKEOVER_FLAG, CarControllerParams.C1_OP_FULLSTOP_HOLD_FLAG)  # the device's (8f)
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in flags)
  tko = Tko()
  cc = tko.drive.cc
  for _ in range(100):
    tko.step(v=30.)
  for i in range(100):
    tko.step(v=max(6. - i * 0.06, 0.5), accel=-1.5, stop_braking=True, stop_decel=1.5)
  for _ in range(20):
    tko.step(v=0., ecm3=ECM3_ENG_HOLD, stop_braking=True, accel=-0.4)
  # strict=False: OP's tracking-bit copy of the camera's 0x30 is refused here once stage 3's flag A has ended (as on 8f;
  # the hold's 0x30 goes out the same cycle); this test is about the 0x1B0
  steps = tko_bus2(tko, CarControllerParams.C1_FULLSTOP_FLAG_A_FRAMES + 80, v=0., ecm3=ECM3_ENG_HOLD, hold=True,
                   stop_braking=True, accel=-0.4, strict=False)
  assert cc.c1_fs_stage == 4 and not cc.c1_tko_standby  # stage 3's flag A over, the camera still active
  assert all(f.get(BRAKE_MSGS) and not any(d[2] & 0x40 for d in f[BRAKE_MSGS]) for f in steps)
  assert lib.safety_fwd_hook(0, BRAKE_MSGS) == -1
  tko_bus2(tko, 20, cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)  # its drop: OP owns the hold
  assert cc.c1_tko_standby and lib.get_controls_allowed()


def test_resync_set_burst_unmasks_the_ecm(takeover_flags, op_resume_is_green):
  # the resync's Set burst goes out with the C3 masks dropped, so the camera sees the engaged ECM (ff) with the Set
  tko = Tko()
  cc = tko.drive.cc
  tko_to_hold(tko)
  for _ in range(300):  # held 3 s (Resume needs C1_TKO_RESUME_MIN_FRAMES), as test_takeover_full_cycle
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  for _ in range(5):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, cruise_resume=True)
  tko.step(cam="standby", v=0., ecm3=ECM3_ENG, hold=False, accel=-0.4)
  for _ in range(40):
    tko.step(cam="standby", v=0.3, accel=0.)
  for i in range(60):
    tko.step(cam="standby", v=0.5 + i * 0.1, accel=1.0)
  burst = None
  for i in range(400):
    f = tko_bus2(tko, 1, cam="standby", v=min(6. + i * 0.05, 11.), accel=1.0)[0]
    if any(d[7] == 0x80 for d in f.get(BUTTONS, [])):
      burst = (burst or 0) + 1
      assert not any(a in f for a in (0x145, 0x2B5, 0x2C5))
      if burst == 15:  # past 2x the panda's frame gap since the last C3 frame: the car's own 0x145 reaches the camera
        assert lib.safety_fwd_hook(0, 0x145) != -1
    elif burst:
      break
  assert burst == CarControllerParams.C1_RESYNC_SET_FRAMES and cc.c1_tko_scoped


def test_takeover_hold_outlasts_nothing_but_its_bounds(takeover_flags):
  # held 60 s (the old C2 hold had no limit issue there either) with the template ceiling still far
  tko = Tko()
  tko_to_hold(tko)
  for _ in range(6000):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  assert tko.drive.cc.c1_fs_stage == 4 and lib.get_controls_allowed()


def test_takeover_hands_over_before_the_template_ceiling(takeover_flags):
  # the car side ends the hold 185 s after the camera's last clean active frame (panda 190 s, replay ceiling 200 s): stage 5
  # (the BRAKE alert) and the ECM-led exit, every frame still accepted
  tko = Tko()
  cc = tko.drive.cc
  tko_to_hold(tko)
  ended = None
  for i in range(19000):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
    if not cc.c1_tko_scoped:
      ended = i
      break
  assert ended is not None and cc.c1_fs_stage == 5 and cc.c1_ecm_exit_frame is not None
  assert (tko.n - 100) * DT_CTRL < 190.  # since the camera's last active frame


def test_no_resume_while_the_planner_stops(takeover_flags):
  # Resume Assist's lead left, but the planner still stops for a sign or a light: no Resume, still held
  tko = Tko()
  tko_to_hold(tko)
  for _ in range(100):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, cruise_resume=True, stop_braking=True)
  assert not any(b == 0 and d[7] == 0x20 for s in tko.sent[-100:] for _, d, b in s)
  assert tko.drive.cc.c1_fs_stage == 4


# Handoff 0.38, route 92. Hold #4 (236.9 s): the camera's last active 0x160 before its standby asked -23 counts (-1.84 m/s^2,
# engine braking, no flags); the takeover's frozen template carried it, cam_brakes stayed True, OP's braking was refused and the
# stop dropped at 14.3 km/h with the FSM AEB in standby. Hold #2 (its template +11) finished.
FSM2_ENGINE_BRAKE = FSM2_DRIVE[:7] + bytes([0x80 | (64 - 23)])


def logs_of(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  logs = []
  monkeypatch.setattr(carcontroller.carlog, "warning", lambda m, *a, **k: logs.append(m))
  return logs


def tko_engine_brake_approach(tko):
  """Route 92 hold #4: the camera active and engine braking (-1.84 m/s^2) through OP's stop onset, then its standby."""
  cc = tko.drive.cc
  for _ in range(100):
    tko.step(v=8., fsm2=FSM2_ENGINE_BRAKE, accel=-1.4, stop_braking=True, stop_decel=2.5)
  for i in range(150):  # ~-1 m/s^2 to 21.6 km/h (the panda's target floor follows its own max speed)
    tko.step(v=8. - i * 0.0133, fsm2=FSM2_ENGINE_BRAKE, accel=-1.4, stop_braking=True, stop_decel=2.5)
  assert cc.c1_tko_scoped and cc.c1_fs_stage >= 1 and cc.c1_ob_active
  assert cc.c1_tpl_160s and all((f["ACC_AccelRequest"]) < -1.8 for f in cc.c1_tpl_160s.values())  # the frozen -1.84
  for i in range(20):
    tko.step(cam="standby", v=6. - i * 0.01, accel=-1.4, stop_braking=True, stop_decel=2.5)
  assert cc.c1_tko_standby
  for i in range(200):  # on down to 14.3 km/h (route 92 at 241.3 s)
    tko.step(cam="standby", v=5.8 - i * 0.0089, accel=-1.4, stop_braking=True, stop_decel=2.5)


def op_brakes(tko) -> bool:
  return any(a == FSM2 and b == 0 and d[2] & 0x20 and d[5] & 0x20 for a, d, b in tko.drive.long_sends)


def test_takeover_frozen_brake_template_doesnt_stop_op_braking(takeover_flags):
  tko = Tko()
  cc = tko.drive.cc
  tko_engine_brake_approach(tko)
  for _ in range(100):  # 14.3 km/h, the stop's signal weaker than the template (route 92 at 240.9-241.3 s)
    tko.step(cam="standby", v=14.3 / 3.6, accel=-1.3, stop_braking=True, stop_decel=1.5)
    assert op_brakes(tko) and cc.c1_ob_active and cc.c1_fs_stage >= 1
  assert lib.get_controls_allowed()


def test_takeover_stop_never_coasts_in_standby(takeover_flags, monkeypatch):
  # the planner lets go mid-stop (route 92 at 241.28 s: stopDecel 0): the takeover's stop still brakes on to the standstill
  logs = logs_of(monkeypatch)
  tko = Tko()
  cc = tko.drive.cc
  tko_engine_brake_approach(tko)
  for _ in range(CarControllerParams.C1_OP_STOP_LATCH_FRAMES + 100):  # past the planner's own 6 s stop latch
    tko.step(cam="standby", v=14.3 / 3.6, accel=0., stop_braking=False, stop_decel=0.)
    assert op_brakes(tko) and cc.c1_fs_stage >= 1
  assert sum("volvo_c1_tko stop carries on at 14.3 km/h" in m for m in logs) == 1, [m for m in logs if "tko" in m]
  for i in range(60):
    tko.step(cam="standby", v=max(4. - i * 0.1, 0.), accel=0.)
  assert cc.c1_fs_stage >= 2 and lib.get_controls_allowed()


def test_takeover_stop_ends_on_the_brake(takeover_flags):
  # the no-coast rule never outlasts the driver: the brake ends the stop and the takeover
  tko = Tko()
  cc = tko.drive.cc
  tko_engine_brake_approach(tko)
  tko.step(cam="standby", v=4., accel=0., brake=True, strict=False)
  assert not cc.c1_tko_scoped and cc.c1_fs_stage == 0


def press_gas_files(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  files = []
  real = carcontroller.CarController._c1_alert_file
  def record(path, on):
    files.append((path, on))
    real(path, on)
  monkeypatch.setattr(carcontroller.CarController, "_c1_alert_file", staticmethod(record))
  return files


@pytest.mark.parametrize("stop_braking", [False, True])
def test_takeover_driver_resume_launches(takeover_flags, monkeypatch, stop_braking):
  # route 92: the steering-wheel Resume in OP's hold only showed "Press Gas". Now it starts the launch: no OP burst (the press
  # reaches the ECM itself), the ECM leaves b9, +5 counts in drive mode ramping to +12, no "press gas"; also at a stop sign
  # (the planner still stopping) and after a commanded stop (its forced stop must not brake the launch)
  logs = logs_of(monkeypatch)
  files = press_gas_files(monkeypatch)
  CCP = CarControllerParams
  tko = Tko()
  cc = tko.drive.cc
  tko_to_hold(tko)
  for _ in range(300):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, stop_braking=stop_braking)
  cc.c1_cmd_stop = True  # as in a commanded stop's hold
  start = len(tko.sent)
  tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, resume=True, stop_braking=stop_braking)
  assert cc.c1_tko_go_frame is not None and cc.c1_tko_go_driver
  assert any("volvo_c1_tko resume driver after" in m for m in logs), logs
  for _ in range(7):  # ~70 ms: the ECM takes the press (route 92: +71-73 ms)
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, stop_braking=stop_braking)
  assert not any(b == 0 and d[7] & 0x20 for s in tko.sent[start:] for _, d, b in s)  # no OP Resume burst
  tko.step(cam="standby", v=0., ecm3=ECM3_ENG, hold=False, accel=-0.4)
  assert cc.c1_fs_stage == 0 and cc.c1_tko_launch_frame is not None and not cc.c1_cmd_stop
  reqs = []
  for _ in range(100):
    out = tko.step(cam="standby", v=0.3, accel=0.)
    reqs.append((out[FSM2][7] & 0x7F) - 64)
    assert out[FSM4][6] & 0x3 == LongMode.DRIVE and not out[FSM2][2] & 0x20 and not out[FSM2][0] & 0x08
    assert cc.c1_fs_stage == 0
  assert reqs[0] >= CCP.C1_PA_PREP_REQ and max(reqs) == CCP.C1_PA_REQ_MAX
  assert not any(p == CCP.C1_PRESS_GAS_ALERT_FILE and on for p, on in files)
  assert cc.c1_pg_frame is None and lib.get_controls_allowed()
  for i in range(60):
    tko.step(cam="standby", v=0.5 + i * 0.1, accel=1.0)
  assert cc.c1_tko_launch_frame is None  # OP's long from 5 km/h
  sets = []
  for i in range(400):
    tko.step(cam="standby", v=min(6. + i * 0.05, 11.), accel=1.0)
    sets += [d for s in tko.sent[-1:] for _, d, b in s if b == 2 and d[7] == 0x80]
  assert sets and lib.get_controls_allowed()  # then the resync Set to the camera above 33 km/h


# Handoff 0.39, route 93 at 133.94: the driver's Resume in OP's takeover hold started the launch (ECM b9 -> a1, +5 -> +12), but
# the 0x280 went out as the captured template, the camera's last engine braking before standby: brake mode, traction 0. The ECM
# re-held 0.44 s later, the car never moved, OP kept +12 into the BCM's hold, the relay stopped and the standby camera saw the
# car's BrakeHold for 3.24 s with the ECM's ACC off: the next Set hit the f9 lockout
FSM4_BRAKE_93 = bytes.fromhex("400000000025dc00")  # the camera's 0x280 at 124.62 (stop approach): brake mode, SpeedTarget 37
FSM4_STANDBY_93 = bytes.fromhex("4000000000fcdc00")  # its standby 0x280 from 125.09
FSM2_ACTIVE_93 = bytes.fromhex("9000dd5229d001cc")  # its active 0x160 at 124.78: byte 0 0x90 (0xb0 only at a Resume, 39 of 7858)


def tko_93():
  return Tko(fsm4_active=FSM4_BRAKE_93, fsm4_standby=FSM4_STANDBY_93, fsm2_active=FSM2_ACTIVE_93)


def tko_93_launch(tko):
  """route 93: hold 3 s, the driver's Resume, the ECM leaves b9 ~70 ms later; returns at the launch's first frame."""
  cc = tko.drive.cc
  tko_to_hold(tko)
  assert cc.c1_tpl_280 is not None and int(cc.c1_tpl_280["ACC_Mode"]) == LongMode.BRAKE
  for _ in range(300):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, resume=True)
  assert cc.c1_tko_go_frame is not None
  for _ in range(7):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  return tko.step(cam="standby", v=0., ecm3=ECM3_ENG, hold=True, accel=-0.4)  # b9 -> a1, the BCM still holding


def test_takeover_launch_drives_on_a_brake_mode_template(takeover_flags):
  # the launch's 0x280 in drive mode with traction on the brake-mode template (route 79's pull-away: de, traction to 0x59),
  # the template's other bytes kept (SpeedTarget 37), the Resume marker for ~0.3 s; volvo_c1.h accepts every frame
  CCP = CarControllerParams
  tko = tko_93()
  cc = tko.drive.cc
  out = tko_93_launch(tko)
  assert cc.c1_fs_stage == 0 and cc.c1_tko_launch_frame is not None
  frames = [out]
  for _ in range(60):
    frames.append(tko.step(cam="standby", v=0.3, accel=0.))
  for o in frames:
    assert o[FSM4][6] & 0x3 == LongMode.DRIVE and o[FSM4][:6] == FSM4_BRAKE_93[:6] and o[FSM4][6] & 0xFC == 0xDC
    assert not o[FSM2][2] & 0x20 and not o[FSM2][5] & 0x20 and not o[FSM2][0] & 0x08
  tractions = [o[FSM4][7] for o in frames]
  assert tractions[0] == c1_traction(CCP.C1_PA_PREP_REQ * 0.08, LongMode.DRIVE) and max(tractions) == c1_traction(0.96, LongMode.DRIVE) == 0x59
  marked = [bool(o[FSM2][0] & 0x20) for o in frames]
  assert all(marked[:CCP.C1_TKO_MARKER_FRAMES - 1]) and not any(marked[CCP.C1_TKO_MARKER_FRAMES + 1:])
  assert lib.get_controls_allowed()


def test_takeover_marker_refused_without_a_recent_resume(takeover_flags):
  # volvo_c1.h: the marker only within VOLVO_C1_TKO_MARKER_US (2.0 s) of the car-side Resume, never on the hold's frames
  tko = tko_93()
  out = tko_93_launch(tko)
  for _ in range(5):
    out = tko.step(cam="standby", v=0.3, accel=0.)
  assert out[FSM2][0] & 0x20
  hold_frame = bytes([out[FSM2][0] | 0x08]) + out[FSM2][1:5] + bytes([out[FSM2][5] | 0x20, out[FSM2][6], (out[FSM2][7] & 0x80) | 63])
  assert not lib.safety_tx_hook(packet((FSM2, hold_frame, 0)))  # stopping bit + flag B + -1: no marker allowed
  for _ in range(200):  # 2.1 s after the press
    out = tko.step(cam="standby", v=0.3, accel=0.)
  assert not out[FSM2][0] & 0x20
  assert lib.safety_tx_hook(packet((FSM2, out[FSM2], 0)))
  assert not lib.safety_tx_hook(packet((FSM2, bytes([out[FSM2][0] | 0x20]) + out[FSM2][1:], 0)))


def test_takeover_launch_rehold_goes_back_to_the_hold(takeover_flags, monkeypatch):
  # the ECM back in b9 during the launch at 0 km/h: OP's hold frames at once (no +12 into the hold), the BCM's hold masked from
  # the camera on every frame (the 0x1B0 relay never stops, never carries the hold bit), the "press gas" cue once it holds
  logs = logs_of(monkeypatch)
  files = press_gas_files(monkeypatch)
  CCP = CarControllerParams
  tko = tko_93()
  cc = tko.drive.cc
  tko_93_launch(tko)
  relays = []
  for _ in range(40):  # the BCM lets go, the car doesn't move (route 93: 134.08 -> 134.42)
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG, hold=False, accel=0.)
    relays.append([d for a, d, b in tko.drive.relays if a == BRAKE_MSGS and b == 2])
  out = tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=False, accel=0.)  # 134.46: the ECM's b9
  assert any("volvo_c1_tko launch failed: the ECM re-held" in m for m in logs), logs
  assert cc.c1_tko_launch_frame is None and cc.c1_fs_stage == 3
  assert out[FSM2][0] & 0x08 and out[FSM2][5] & 0x20 and (out[FSM2][7] & 0x7F) - 64 <= 0  # the hold's frame, not +12
  assert out[FSM4][6] & 0x3 == LongMode.BRAKE and out[FSM4][7] == 0
  assert not any(p == CCP.C1_PRESS_GAS_ALERT_FILE and on for p, on in files)  # not before the BCM holds
  for _ in range(CCP.C1_FULLSTOP_FLAG_A_FRAMES + 40):  # 134.51: the BCM holds again
    out = tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=0.)
    relays.append([d for a, d, b in tko.drive.relays if a == BRAKE_MSGS and b == 2])
    assert out[FSM2][0] & 0x08 and (out[FSM2][7] & 0x7F) - 64 <= 0
  assert cc.c1_fs_stage == 4 and cc.c1_tko_scoped and lib.get_controls_allowed()
  assert (CCP.C1_PRESS_GAS_ALERT_FILE, True) in files
  assert any("volvo_c1_press_gas start: the takeover's launch failed" in m for m in logs), logs
  assert all(r for r in relays)  # every frame: OP's relay, so the panda never forwards the car's own 0x1B0 to the camera
  assert not any(d[2] & 0x40 for r in relays for d in r)  # never the hold bit
  # the driver can Resume again from this hold
  for _ in range(150):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, resume=True)
  assert cc.c1_tko_go_frame is not None


def test_takeover_relay_masks_the_hold_through_the_launch(takeover_flags):
  # route 93 134.505-137.746: the BCM's hold on (e0) with OP not braking. OP's relay keeps hiding it from the standby camera
  tko = tko_93()
  tko_93_launch(tko)
  for _ in range(20):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG, hold=True, accel=0.)  # the ECM a1, the BCM still holding (the launch's start)
    relays = [d for a, d, b in tko.drive.relays if a == BRAKE_MSGS and b == 2]
    assert relays and not any(d[2] & 0x40 for d in relays)


# Handoff 0.41 C, route 95 at 107.63 / 157.73: both launches logged "launch end (a stop) after 0.93 s at 1.1-1.2 km/h": the
# planner kept stopBraking and its stopping state (-2.00) for ~1.5 s after the Resume, for the stop line the car stood at
STOPPING = structs.CarControl.Actuators.LongControlState.stopping
PID = structs.CarControl.Actuators.LongControlState.pid


def tko_95_launching(tko):
  """route 93's templates, the Resume, the BCM lets go: returns once the launch's request ramps, the car still at 0."""
  tko_93_launch(tko)
  for _ in range(10):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG, hold=False, accel=-2.0, stop_braking=True, long_state=STOPPING)
  assert tko.drive.cc.c1_tko_launch_frame is not None


def test_takeover_launch_survives_the_planners_stale_stop(takeover_flags, monkeypatch):
  # the stale stop (stopBraking + stopping, -2.00) through 1.3 m/s (4.7 km/h): the launch keeps ramping to +12, ends at 5 km/h
  logs = logs_of(monkeypatch)
  tko = tko_93()
  cc = tko.drive.cc
  tko_95_launching(tko)
  reqs = []
  for i in range(140):  # route 95: 0 -> 5 km/h in ~1.8 s
    out = tko.step(cam="standby", v=min(0.1 + i * 0.01, 1.3), accel=-2.0, stop_braking=True, long_state=STOPPING)
    reqs.append((out[FSM2][7] & 0x7F) - 64)
    assert cc.c1_tko_launch_frame is not None, logs
    assert out[FSM4][6] & 0x3 == LongMode.DRIVE and not out[FSM2][0] & 0x08
  assert min(reqs) > 0 and max(reqs) == CarControllerParams.C1_PA_REQ_MAX
  assert not any("launch end" in m for m in logs), logs
  tko.step(cam="standby", v=1.5, accel=0.6, long_state=PID)  # 5.4 km/h, the planner in pid
  assert cc.c1_tko_launch_frame is None
  assert any("volvo_c1_tko launch end (speed)" in m for m in logs), logs
  assert lib.get_controls_allowed()


@pytest.mark.parametrize("kwargs, why", [
  (dict(lead=True, lead_braking=True, accel=-2.0, stop_braking=True, long_state=STOPPING), "volvo_c1_tko launch end (a lead)"),  # a lead OP brakes for
  (dict(lead=True, lead_braking=True, accel=0.5, long_state=PID), "volvo_c1_tko launch end (a lead)"),  # radar's closing lead (volvo_stop_braking)
  (dict(stop_braking=True, accel=0., long_state=PID), "volvo_c1_tko launch end (a stop)"),  # the planner left stopping and still sees a stop: fresh
  (dict(stop_braking=True, accel=-2.0, long_state=STOPPING, long_active=False), "volvo_c1_tko end ("),  # Cancel / OP off: the takeover ends
  (dict(stop_braking=True, accel=-2.0, long_state=STOPPING, brake=True), "volvo_c1_tko end ("),  # the driver's brake: the takeover ends
])
def test_takeover_launch_still_ends_at_once(takeover_flags, monkeypatch, kwargs, why):
  logs = logs_of(monkeypatch)
  tko = tko_93()
  cc = tko.drive.cc
  tko_95_launching(tko)
  tko.step(cam="standby", v=0.5, **kwargs)  # 1.8 km/h, as route 95's "a stop" at 1.1-1.2
  assert cc.c1_tko_launch_frame is None
  assert any(why in m for m in logs), logs


def test_takeover_launch_lead_not_at_a_standstill(takeover_flags, monkeypatch):
  # as the old "a stop": nothing ends the launch for a lead before the car moves (0.3 m/s), so no new standstill end
  logs = logs_of(monkeypatch)
  tko = tko_93()
  cc = tko.drive.cc
  tko_95_launching(tko)
  tko.step(cam="standby", v=0.1, lead=True, lead_braking=True, accel=-2.0, stop_braking=True, long_state=STOPPING)
  assert cc.c1_tko_launch_frame is not None and not any("launch end" in m for m in logs), logs


def test_takeover_driver_resume_the_ecm_keeps_its_hold(takeover_flags, monkeypatch):
  # the ECM ignores the press: still held, and only then the "press gas" cue
  logs = logs_of(monkeypatch)
  files = press_gas_files(monkeypatch)
  CCP = CarControllerParams
  tko = Tko()
  cc = tko.drive.cc
  tko_to_hold(tko)
  for _ in range(300):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, resume=True)
  for _ in range(CCP.C1_TKO_RELEASE_MAX_FRAMES - 10):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  assert not any(p == CCP.C1_PRESS_GAS_ALERT_FILE and on for p, on in files)  # not before the release timeout
  for _ in range(20):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  assert cc.c1_fs_stage == 4 and cc.c1_tko_go_frame is None
  assert any("volvo_c1_tko resume (driver): the ECM kept its hold" in m for m in logs), logs
  assert (CCP.C1_PRESS_GAS_ALERT_FILE, True) in files


def test_takeover_driver_resume_needs_the_brake_light_off(takeover_flags):
  # the brake light (or the pedal) within C1_TKO_LIGHT_OFF_FRAMES: no launch
  tko = Tko()
  cc = tko.drive.cc
  tko_to_hold(tko)
  for _ in range(300):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  cc.c1_tko_light_frame = cc.frame
  tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, resume=True)
  assert cc.c1_tko_go_frame is None


def test_stock_hold_resume_still_shows_press_gas(takeover_flags, monkeypatch):
  # outside the takeover (a Set at 0 km/h, route 92 holds #3/#5: the camera active and holding) the cue is unchanged
  files = press_gas_files(monkeypatch)
  CCP = CarControllerParams
  tko = Tko()
  for _ in range(100):
    tko.step(cam="active", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  tko.step(cam="active", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, resume=True)
  for _ in range(CCP.C1_PRESS_GAS_DELAY_FRAMES + 5):
    tko.step(cam="active", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  assert (CCP.C1_PRESS_GAS_ALERT_FILE, True) in files and tko.drive.cc.c1_tko_go_frame is None


def test_hold_diag_logs_the_pressure_rise_and_the_brake_light(takeover_flags, monkeypatch):
  # route 92 hold #2 end: p0 flat ~139, then 188 (178.584 s) ... and the light 90 ms later, the ECM still b9/ff
  logs = logs_of(monkeypatch)
  tko = Tko()
  for i in range(300):  # settling and a slow creep 120 -> 139
    tko.step(cam="active", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, brake_pressure=120 + i // 16)
  assert not any("volvo_c1_hold" in m for m in logs), logs
  for p in (160, 188, 217):
    tko.step(cam="active", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, brake_pressure=p)
  tko.step(cam="active", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, brake_pressure=250, brake_light=True)
  tko.step(cam="active", v=0., ecm3=ECM3_ENG, hold=False, accel=-0.4, brake_pressure=528, brake_light=True)
  rise = [m for m in logs if "volvo_c1_hold pressure rise" in m]
  assert len(rise) == 1 and "-> 188" in rise[0] and "brake light off" in rise[0] and "ECM b9/ff" in rise[0], logs
  assert any("volvo_c1_hold brake light on at" in m and "p0 250" in m and "after the pressure rise" in m for m in logs), logs
  assert any("volvo_c1_hold end after" in m for m in logs), logs


def test_scoped_takeover_not_above_25_kmh(takeover_flags):
  # above 25 km/h the camera stays active (its AEB on): no takeover, no camera Cancel
  tko = Tko()
  for _ in range(100):
    tko.step(v=40., accel=-1.5, stop_braking=True, stop_decel=1.5)
  assert not tko.drive.cc.c1_tko_scoped
  assert not any(b == 2 and d[7] == 0x10 for s in tko.sent for _, d, b in s)


def test_takeover_off_leaves_it_alone(fullstop_flags):
  drive = Drive(param=50)  # no takeover param or flag
  out = None
  for _ in range(2):
    out = stop_brake(drive, 1, fsm0=FSM0_ACTIVE, button=BUTTONS_STOCK, feed_speed=True, v_ego=20., accel=1.0)
  assert not drive.cc.c1_tko_armed and out[FSM2][0] == FSM2_DRIVE[0]


@pytest.mark.parametrize("flags, param", [
  ((CarControllerParams.C1_OP_TAKEOVER_FLAG,), 114),
  ((CarControllerParams.C1_OP_TAKEOVER_FLAG, CarControllerParams.C1_OP_PULLAWAY_FLAG), 114),  # the takeover wins
  ((CarControllerParams.C1_OP_PULLAWAY_FLAG,), 178),
  ((), 50),
])
def test_takeover_param_at_car_start(monkeypatch, flags, param):
  import os
  monkeypatch.setattr(os.path, "exists", lambda path: path in flags)
  monkeypatch.setattr(os, "remove", lambda path: None)
  cp = long_params()
  assert cp.safetyConfigs[0].safetyParam == param
  assert CarController(DBCS[CAR.VOLVO_V40], cp).c1_tko_capable == (param == 114)


def test_gas_ends_the_takeover_and_the_exit_runs(takeover_flags):
  tko = Tko()
  cc = tko.drive.cc
  tko_to_hold(tko)
  tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, gas=True)
  assert not cc.c1_tko_scoped and cc.c1_ecm_exit_frame is not None


def test_gas_while_driving_off_runs_the_exit(takeover_flags, op_resume_is_green):
  # the driver's gas after the launch (the camera still in standby, the ECM engaged): the ECM-led exit at speed, accepted
  tko = Tko()
  cc = tko.drive.cc
  tko_to_hold(tko)
  for _ in range(150):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, cruise_resume=True)
  assert cc.c1_tko_go_frame is not None
  tko.step(cam="standby", v=0., ecm3=ECM3_ENG, accel=0.)
  assert cc.c1_tko_launch_frame is not None
  for i in range(100):
    tko.step(cam="standby", v=0.3 + i * 0.05, accel=0.5)
  tko.step(cam="standby", v=5.3, accel=0.5, gas=True)
  assert not cc.c1_tko_scoped and cc.c1_ecm_exit_frame is not None and cc.c1_ecm_exit_fast
  assert any(b == 0 and d[7] == 0x10 for s in tko.sent[-1:] for _, d, b in s)  # the Cancel to the ECM


# Route 0000005d (ff2cb9f349): the hold latched, then let go ~0.2 s later. Two leaks of the camera's standby to the car:
FSM0_ACTIVE_00 = bytes.fromhex("b1906f000000639e")  # the camera's active 0x30 toggles byte 4 0x00/0x5c frame to frame
FSM0_ACTIVE_5C = bytes.fromhex("b1906f005c00639e")
FSM0_STANDBY_5D = bytes.fromhex("b1906f107c00639a")
FSM0_STANDBY_20 = bytes.fromhex("b1906f102000639a")  # its other variant
FSM2_STOP_5D = bytes.fromhex("9000dd534ad001bf")  # the camera's 0x160 at the stop, active (byte 2 bit 1 clear)
FSM2_STANDBY_5D = bytes.fromhex("9000df5395d001bf")  # ... going to standby: byte 2 bit 1 set (ACC not active)


def test_hold_fsm0_survives_the_byte4_toggle(cmd_stop_flag):
  # OP's single captured active 0x30 had byte 4 0x5c, the panda's (one frame later) 0x00: once the live active frames
  # aged out the panda refused OP's hold frame and the camera's standby 0x30 reached the brake module, which let go.
  # Every 0x30 OP sends is panda-validated in step(); both byte 4 variants go out, in the live standby frame's variant (the
  # camera's standby keeps alternating, route 8f: 0x20/0x7c), with byte 7 bit 4 cleared (0x9e -> 0x8e, handoff 0.33).
  drive = Drive(param=50)
  double_tap(drive, v_ego=10.)
  for i in range(200):
    cmd_step(drive, v_ego=6., fsm0=(FSM0_ACTIVE_00, FSM0_ACTIVE_5C)[i % 2])
  cmd_step(drive, v_ego=0.5, fsm0=FSM0_ACTIVE_5C)  # OP's last active frame: byte 4 0x5c
  lib.safety_rx_hook(packet((FSM0_ID, FSM0_ACTIVE_00, 2)))  # the panda's last one: byte 4 0x00
  cmd_step(drive, v_ego=0.5, fsm0=FSM0_STANDBY_5D, cam_active=False)
  held = []
  for i in range(300):  # the live active frames are long gone from the panda's store
    cmd_step(drive, standstill=True, fsm0=(FSM0_STANDBY_5D, FSM0_STANDBY_20)[i % 2], cam_active=False, brake_hold=True)
    held += fsm0_hold_sent(drive)
  assert drive.cc.c1_fs_stage == 4 and len(held) >= 299
  assert {d[4] for d in held} == {0x00, 0x5c} and all(d[7] == 0x8e and d[3] == 0 for d in held)


def test_hold_request_hides_the_camera_standby_bit(cmd_stop_flag):
  # the camera set 0x160 byte 2 bit 1 going to standby in the hold; OP's copy carried it to the car and the brake module
  # dropped the hold 70 ms later. OP clears it (the panda allows clearing it in the full stop, never setting it).
  drive = Drive(param=50)
  double_tap(drive, v_ego=10.)
  for _ in range(200):
    cmd_step(drive, v_ego=6., request=FSM2_STOP_5D)
  cmd_step(drive, v_ego=0.5, request=FSM2_STOP_5D)
  out = cmd_step(drive, standstill=True, request=FSM2_STOP_5D)
  assert drive.cc.c1_fs_stage == 3 and out[FSM2][2] & 0x02 == 0
  bad = bytearray(out[FSM2])
  bad[2] |= 0x02
  assert not lib.safety_tx_hook(packet((FSM2, bytes(bad), 0)))  # OP can't invent the camera's standby marker
  for _ in range(300):
    out = cmd_step(drive, standstill=True, request=FSM2_STANDBY_5D, fsm0=FSM0_STANDBY_5D, cam_active=False, brake_hold=True)
    assert out[FSM2][2] & 0x02 == 0  # panda-accepted in step()
  assert drive.cc.c1_fs_stage == 4 and fs_bits(out)[:3] == (True, False, True)


def test_cmd_stop_holds_through_a_lead_at_the_standstill(cmd_stop_flag):
  # route 5d: a stationary radar return 16 m ahead showed up 90 ms into the hold and ended the commanded stop
  drive = Drive(param=50)
  double_tap(drive, v_ego=10.)
  for _ in range(200):
    cmd_step(drive, v_ego=6.)
  cmd_step(drive, v_ego=0.5)
  cmd_step(drive, v_ego=0.5, fsm0=FSM0_STANDBY, cam_active=False)
  cmd_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False)
  assert drive.cc.c1_fs_stage == 3
  for _ in range(200):
    cmd_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False, brake_hold=True, lead=True)
  assert drive.cc.c1_cmd_stop and drive.cc.c1_fs_stage == 4 and drive.cc.c1_c2


# The hold on a REAL clock (10 ms a frame): the frozen test clock hid route 5d's byte-4 race, as every captured frame stayed
# "fresh" forever. Route 5d's own frames, the camera in standby the whole hold, every OP frame panda-validated in step().
FSM4_STANDBY_5D = bytes.fromhex("4000000000fcdc00")  # the camera's 0x280 in standby: SpeedTarget 252
BRAKE_HOLD_5D = bytes.fromhex("fcb1e1000076c000")  # 0x1B0 holding: status 1, hold bit (byte 2 bit 6), pressure 0xb1


@pytest.mark.parametrize("seconds", [12, 60, 190])
def test_hold_stays_at_0_on_a_real_clock(cmd_stop_flag, seconds):
  drive = Drive(param=50)
  t = [1_000_000]

  def tick(**kwargs):
    t[0] += 10_000
    lib.set_timer(t[0])
    return cmd_step(drive, **kwargs)

  double_tap(drive, v_ego=10.)
  for i in range(200):
    tick(v_ego=6., request=FSM2_STOP_5D, fsm0=(FSM0_ACTIVE_00, FSM0_ACTIVE_5C)[i % 2])
  tick(v_ego=0.5, request=FSM2_STOP_5D, fsm0=FSM0_ACTIVE_5C)
  lib.safety_rx_hook(packet((FSM0_ID, FSM0_ACTIVE_00, 2)))  # route 5d's race: the panda's last active frame is the other one
  tick(standstill=True, request=FSM2_STOP_5D, fsm0=FSM0_ACTIVE_00, brake_msg=BRAKE_HOLD_5D, brake_hold=True)
  assert drive.cc.c1_fs_stage == 3

  car_0x30, flipped = [], []
  for i in range(int(seconds / DT_CTRL)):
    out = tick(standstill=True, request=FSM2_STANDBY_5D, mode=FSM4_STANDBY_5D, fsm0=(FSM0_STANDBY_5D, FSM0_STANDBY_20)[i % 2],
               cam_active=False, brake_msg=BRAKE_HOLD_5D, brake_hold=True)
    sent = fsm0_hold_sent(drive)
    car_0x30 += sent
    # what the brake module sees: OP's frames only, all ACC active, none of the camera's standby ones forwarded
    ok = (lib.get_controls_allowed() and drive.c2_hold and drive.cc.c1_c2 and sent and all(d[7] == 0x8e and d[3] == 0 for d in sent)
          and out[FSM2][2] & 0x02 == 0 and lib.safety_fwd_hook(2, FSM0_ID) == -1 and lib.safety_fwd_hook(2, FSM2) == -1
          and lib.safety_fwd_hook(2, FSM4) == -1 and (i < 150 or drive.cc.c1_fs_stage == 4))
    if not ok:
      flipped.append(i * DT_CTRL)
  assert not flipped, f"hold flipped at {flipped[:5]} s"
  assert drive.cc.c1_fs_stage == 4 and fs_bits(out) == (True, False, True, -1)  # stopping bit, flag A off, B on, request -1
  assert {d[4] for d in car_0x30} == {0x00, 0x5c}  # the active byte-4 toggle, as the camera sends it
  relayed = [d for a, d, b in drive.relays if a == BRAKE_MSGS and b == 2]
  assert relayed and relayed[-1][2] & 0x40 == 0  # the camera never sees the brake module holding


# Routes 5e/5f (64ec10babc): the hold latched for 1.3-1.5 s, then the camera's standby leaked again and the camera locked ACC out.
FSM2_STOP_5F = bytes.fromhex("9000df5427d001bf")  # the camera's 0x160 at the stop, active (byte 3 bit 7 clear)
FSM2_STANDBY_5F = bytes.fromhex("9000dfd427d001bf")  # ... going to standby: byte 3 bit 7 set
ECM3_RELEASE_5F = bytes.fromhex("b11068fc86e0f1fe")  # 0x145 as the hold drops: byte0 bit 4 (0xB1), up ~3 s
BRAKE_STOPPED_5F = bytes.fromhex("fc8fa100005fc000")  # 0x1B0 after the hold dropped: status 1, no hold bit


def test_hold_request_hides_the_camera_standby_bit_byte3(cmd_stop_flag):
  # 0x160 byte 3 bit 7: the camera set it going to standby, OP's copy carried it and the brake module let go 90-110 ms later
  drive = Drive(param=50)
  double_tap(drive, v_ego=10.)
  for _ in range(200):
    cmd_step(drive, v_ego=6., request=FSM2_STOP_5F)
  cmd_step(drive, v_ego=0.5, request=FSM2_STOP_5F)
  out = cmd_step(drive, standstill=True, request=FSM2_STOP_5F)
  assert drive.cc.c1_fs_stage == 3 and out[FSM2][3] & 0x80 == 0
  bad = bytearray(out[FSM2])
  bad[3] |= 0x80
  assert not lib.safety_tx_hook(packet((FSM2, bytes(bad), 0)))  # OP can't invent the camera's standby marker
  for _ in range(300):
    out = cmd_step(drive, standstill=True, request=FSM2_STANDBY_5F, fsm0=FSM0_STANDBY_5D, cam_active=False, brake_hold=True)
    assert out[FSM2][3] & 0x80 == 0 and out[FSM2][2] & 0x02 == 0  # panda-accepted in step()
  assert drive.cc.c1_fs_stage == 4


def test_planner_hold_runs_c3(monkeypatch):
  # route 5f: a planner stop with the AEB-on hold toggle held without C3, so the ECM's 0xB1 reached the camera unmasked
  import opendbc.car.volvo.carcontroller as carcontroller
  flags = (CarControllerParams.C1_OP_STOP_BRAKE_FLAG, CarControllerParams.C1_OP_FULLSTOP_FLAG,
           CarControllerParams.C1_OP_FULLSTOP_HOLD_FLAG)
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in flags)
  assert not CarControllerParams.C1_FULLSTOP_HOLD
  drive = Drive(param=50)
  for _ in range(200):
    c3_step(drive, v_ego=6.)
  assert not ecm_sent(drive)
  c3_step(drive, v_ego=0.5)
  c3_step(drive, v_ego=0.5)
  assert drive.cc.c1_fs_stage == 2 and dict(ecm_sent(drive)) and ecm3_sent(drive)[-1][0] & 0x18 == 0


def test_c3_tail_masks_the_ecm_hold_flag_after_the_hold_drops(cmd_stop_flag):
  # routes 5e/5f: the hold dropped, OP stopped C3 and the camera (standby) saw the ECM's 0xB1 for ~3 s -> it stored
  # 0x30 byte3 = 0x08 and refused ACC for the drive. OP keeps masking it, and the panda allows that without controls.
  drive = Drive(param=50)
  t = [1_000_000]

  def tick(**kwargs):
    t[0] += 10_000
    lib.set_timer(t[0])
    return cmd_step(drive, **kwargs)

  double_tap(drive, v_ego=10.)
  for _ in range(200):
    tick(v_ego=6.)
  tick(v_ego=0.5)
  tick(v_ego=0.5, fsm0=FSM0_STANDBY, cam_active=False)
  for _ in range(200):
    tick(standstill=True, fsm0=FSM0_STANDBY, cam_active=False, brake_hold=True)
  assert drive.cc.c1_fs_stage == 4 and ecm3_sent(drive)

  # the hold drops; openpilot disengages (controlsMismatch) and the panda drops the controls
  tick(standstill=True, fsm0=FSM0_STANDBY, cam_active=False, ecm3=ECM3_RELEASE_5F, brake_msg=BRAKE_STOPPED_5F)
  assert drive.cc.c1_fs_stage == 5
  masked, relayed = [], 0
  for i in range(int(4.5 / DT_CTRL)):
    tick(standstill=True, fsm0=FSM0_STANDBY, cam_active=False, ecm3=ECM3_RELEASE_5F, brake_msg=BRAKE_STOPPED_5F,
         long_active=False, enabled=i < 50)
    masked += ecm3_sent(drive)  # every one tx-validated by the panda in step()
    relayed += any(a == BRAKE_MSGS and b == 2 for a, _, b in drive.relays)
  assert not lib.get_controls_allowed() and not drive.c2_hold
  assert len(masked) >= 440 and all(d[0] == 0xA1 and d[6:] == ECM3_RELEASE_5F[6:] for d in masked)
  assert relayed >= 440 and lib.safety_fwd_hook(0, 0x145) == -1  # the car's own 0xB1 stays off the camera

  # the tail ends: OP stops after C1_C3_TAIL_FRAMES, and the panda refuses it once VOLVO_C1_C3_TAIL_US is over
  for _ in range(200):
    tick(standstill=True, fsm0=FSM0_STANDBY, cam_active=False, ecm3=ECM3_RELEASE_5F, long_active=False, enabled=False)
  assert not ecm3_sent(drive) and drive.cc.c1_c3_frame is None
  masked_frame = bytes([ECM3_RELEASE_5F[0] & 0xE7]) + ECM3_RELEASE_5F[1:]
  assert not lib.safety_tx_hook(packet((0x145, masked_frame, 2)))


def test_c3_tail_ends_when_the_camera_comes_back(cmd_stop_flag):
  drive = Drive(param=50)
  double_tap(drive, v_ego=10.)
  for _ in range(200):
    cmd_step(drive, v_ego=6.)
  cmd_step(drive, v_ego=0.5)
  cmd_step(drive, v_ego=0.5, fsm0=FSM0_STANDBY, cam_active=False)
  for _ in range(200):
    cmd_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False, brake_hold=True)
  cmd_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False, ecm3=ECM3_RELEASE_5F)
  assert drive.cc.c1_fs_stage == 5
  cmd_step(drive, standstill=True, fsm0=FSM0_STANDBY, cam_active=False, ecm3=ECM3_RELEASE_5F, long_active=False)
  assert ecm3_sent(drive)
  cmd_step(drive, standstill=True, fsm0=FSM0_ACTIVE, ecm3=ECM3_RELEASE_5F, long_active=False)  # the camera's ACC is back
  assert not ecm3_sent(drive) and drive.cc.c1_c3_frame is None
  masked_frame = bytes([ECM3_RELEASE_5F[0] & 0xE7]) + ECM3_RELEASE_5F[1:]
  assert not lib.safety_tx_hook(packet((0x145, masked_frame, 2)))


# Route 00000060 (8ee0a0c198): the hold held 12.8 s; the gas ended it while the ECM still had ACC engaged (0x145 byte 7 0xFF),
# the camera's standby reached the ECM first and the ECM refused the next Set for the drive. ECM-led exit: OP keeps the active
# view and presses Cancel until the ECM drops ACC.
ECM3_ENGAGED_60 = bytes.fromhex("b91068fc8dee11ff")  # holding, ECM ACC engaged (byte 7 bits 1-0 = 0b11)
ECM3_DROPPED_60 = bytes.fromhex("a11068fc8dea51fe")  # after the drop: main on, not engaged
FSM2_STANDBY_60 = bytes.fromhex("9000dfd404d001bf")  # the camera's 0x160 in standby (byte 2 bit 1, byte 3 bit 7 set)


def held_with_the_ecm_engaged(drive, tick, ecm3=ECM3_ENGAGED_60):
  double_tap(drive, v_ego=10., ecm3=ecm3)
  for _ in range(200):
    tick(v_ego=6., ecm3=ecm3)
  tick(v_ego=0.5, ecm3=ecm3)
  tick(v_ego=0.5, fsm0=FSM0_STANDBY, cam_active=False, ecm3=ecm3)
  for _ in range(200):
    tick(standstill=True, fsm0=FSM0_STANDBY, cam_active=False, brake_hold=True, request=FSM2_STANDBY_60, ecm3=ecm3)
  assert drive.cc.c1_fs_stage == 4 and drive.cc.c1_c2


def clock(drive):
  t = [1_000_000]

  def tick(**kwargs):
    t[0] += 10_000
    lib.set_timer(t[0])
    return cmd_step(drive, **kwargs)
  return tick


def gas_on():
  lib.safety_rx_hook(packet(CANPacker(DBC).make_can_msg('PedalandBrake', 0, {'AccPedal': 30})))


def car_0x30(drive):
  return [d for a, d, b in drive.relays if a == FSM0_ID and b == 0]


def test_gas_exit_waits_for_the_ecm_to_drop_acc(cmd_stop_flag):
  drive = Drive(param=50)
  tick = clock(drive)
  held_with_the_ecm_engaged(drive, tick)
  gas_on()  # the panda drops the controls on the gas, the ECM still engaged: its exit window opens
  standby = dict(standstill=True, fsm0=FSM0_STANDBY, cam_active=False, request=FSM2_STANDBY_60)
  for _ in range(5):
    out = tick(gas=True, long_active=False, ecm3=ECM3_ENGAGED_60, **standby)
    assert not lib.get_controls_allowed() and drive.cc.c1_fs_stage == 0 and drive.cc.c1_ecm_exit_frame is not None
    # every frame below passed volvo_c1.h in step(): the active 0x30, the 0x160 without the standby markers or any flags
    assert car_0x30(drive) and all(d[7] & 0x04 for d in car_0x30(drive))
    assert out[FSM2][2] & 0x22 == 0 and out[FSM2][3] & 0x80 == 0 and out[FSM2][5] & 0x20 == 0
    assert out[FSM2][7] == FSM2_STANDBY_60[7]  # the camera's own request
    assert out[FSM4][6] & 0x3 == LongMode.BRAKE and out[FSM4][7] == 0
    assert any(d[7] == 0x10 and b == 0 for _, d, b in drive.cancels)  # Cancel to the car: the ECM drops ACC first
  assert lib.safety_fwd_hook(2, FSM2) == -1  # the camera's standby 0x160 stays off the car meanwhile

  # the ECM dropped ACC (enabled=False: afterwards openpilot's usual unchanged copies are refused without controls anyway)
  out = tick(gas=True, long_active=False, enabled=False, ecm3=ECM3_DROPPED_60, **standby)
  assert drive.cc.c1_ecm_exit_frame is None and not car_0x30(drive) and FSM2 not in out and not drive.cancels
  assert lib.safety_fwd_hook(2, FSM2) != -1  # the camera's own frames reach the car again
  assert not lib.safety_tx_hook(packet((FSM0_ID, FSM0_ACTIVE, 0)))


def test_ecm_exit_times_out(cmd_stop_flag):
  drive = Drive(param=50)
  tick = clock(drive)
  held_with_the_ecm_engaged(drive, tick)
  gas_on()
  standby = dict(standstill=True, fsm0=FSM0_STANDBY, cam_active=False, request=FSM2_STANDBY_60, ecm3=ECM3_ENGAGED_60)
  sent = 0
  for i in range(CarControllerParams.C1_ECM_EXIT_FRAMES + 10):
    tick(gas=True, long_active=False, enabled=i <= CarControllerParams.C1_ECM_EXIT_FRAMES, **standby)
    sent += bool(car_0x30(drive))
  assert sent == CarControllerParams.C1_ECM_EXIT_FRAMES + 1 and drive.cc.c1_ecm_exit_frame is None
  for _ in range(20):
    tick(gas=True, long_active=False, enabled=False, **standby)
  assert not lib.safety_tx_hook(packet((FSM0_ID, FSM0_ACTIVE, 0)))  # the panda's 1 s is over too


def test_no_ecm_exit_when_the_ecm_is_not_engaged(cmd_stop_flag):
  drive = Drive(param=50)
  tick = clock(drive)
  held_with_the_ecm_engaged(drive, tick, ecm3=ECM3_HOLD)  # 0xFE: not engaged
  gas_on()
  out = tick(gas=True, long_active=False, standstill=True, fsm0=FSM0_STANDBY, cam_active=False, request=FSM2_STANDBY_60,
             ecm3=ECM3_HOLD)
  assert drive.cc.c1_ecm_exit_frame is None and not car_0x30(drive) and FSM2 not in out


def test_ecm_exit_after_a_lost_hold(cmd_stop_flag):
  # the hold drops without the gas (stage 5) while the panda still holds: the exit frames are accepted in the hold too
  drive = Drive(param=50)
  tick = clock(drive)
  held_with_the_ecm_engaged(drive, tick)
  out = tick(standstill=True, fsm0=FSM0_STANDBY, cam_active=False, request=FSM2_STANDBY_60, ecm3=ECM3_ENGAGED_60)
  assert drive.cc.c1_fs_stage == 5 and drive.cc.c1_ecm_exit_frame is not None
  assert car_0x30(drive) and out[FSM2][0] & 0x08 == 0 and out[FSM2][5] & 0x20 == 0  # no hold request: the exit frames
  tick(standstill=True, fsm0=FSM0_STANDBY, cam_active=False, request=FSM2_STANDBY_60, ecm3=ECM3_DROPPED_60)
  assert drive.cc.c1_ecm_exit_frame is None


def fsm3_sent(drive):
  return [d for a, d, b in drive.relays if a == FSM3_ID and b == 0]


def test_fsm3_cancel_masked_through_the_stop_and_hold(cmd_stop_flag):
  # routes 5e/5f/60: the camera's own cancel (0x270 byte 6 bit 0) reached the ECM while it had ACC engaged and the ECM refused
  # the next Set for the drive. OP sends the camera's 0x270 with that bit cleared from its stopping frames on, through the hold
  drive = Drive(param=50)
  tick = clock(drive)
  double_tap(drive, v_ego=10., ecm3=ECM3_ENGAGED_60, fsm3=FSM3_CLEAN_60)
  assert not fsm3_sent(drive)  # not before OP's stop
  for _ in range(200):
    tick(v_ego=6., ecm3=ECM3_ENGAGED_60, fsm3=FSM3_CLEAN_60)
  tick(v_ego=0.5, ecm3=ECM3_ENGAGED_60, fsm3=FSM3_CANCEL_60)
  assert drive.cc.c1_fs_stage >= 2 and fsm3_sent(drive) == [FSM3_CLEAN_60]
  tick(v_ego=0.5, fsm0=FSM0_STANDBY, cam_active=False, ecm3=ECM3_ENGAGED_60, fsm3=FSM3_CANCEL_60)
  sent = []
  for _ in range(500):  # 5 s, the length of route 60's cancel
    tick(standstill=True, fsm0=FSM0_STANDBY, cam_active=False, brake_hold=True, request=FSM2_STANDBY_60,
         ecm3=ECM3_ENGAGED_60, fsm3=FSM3_CANCEL_60)
    sent += fsm3_sent(drive)  # every one tx-validated by the panda in step()
    assert lib.safety_fwd_hook(2, FSM3_ID) == -1  # the camera's own 0x270 stays off the car
  assert drive.cc.c1_fs_stage == 4 and drive.cc.c1_c2
  assert len(sent) == 500 and all(d == FSM3_CLEAN_60 for d in sent)


def test_fsm3_cancel_masked_in_the_ecm_exit(cmd_stop_flag):
  drive = Drive(param=50)
  tick = clock(drive)
  held_with_the_ecm_engaged(drive, tick)
  gas_on()
  standby = dict(standstill=True, fsm0=FSM0_STANDBY, cam_active=False, request=FSM2_STANDBY_60, fsm3=FSM3_CANCEL_60)
  for _ in range(5):
    tick(gas=True, long_active=False, ecm3=ECM3_ENGAGED_60, **standby)
    assert not lib.get_controls_allowed() and drive.cc.c1_ecm_exit_frame is not None
    assert fsm3_sent(drive) == [FSM3_CLEAN_60]  # without controls, tx-validated in step()
    assert lib.safety_fwd_hook(2, FSM3_ID) == -1
  # the ECM dropped ACC first: the camera's own 0x270 may follow, as in stock (route 5d)
  tick(gas=True, long_active=False, enabled=False, ecm3=ECM3_DROPPED_60, **standby)
  assert drive.cc.c1_ecm_exit_frame is None and not fsm3_sent(drive)
  assert lib.safety_fwd_hook(2, FSM3_ID) != -1
  assert not lib.safety_tx_hook(packet((FSM3_ID, FSM3_CLEAN_60, 0)))


# 0x355 (FSM5, 10 Hz) on route 65: byte 0 0xCB with the camera's ACC active, 0xCF on but not engaged; byte 2 the vehicle speed;
# byte 5 alternates 0x55/0xAA. At 105.768 the camera's 0xCF reached the ECM while it still had ACC engaged -> lockout.
FSM5_MOVING_65 = (bytes.fromhex("cb2f050808552000"), bytes.fromhex("cb2f050808aa2000"))  # 103.069, active at 5 km/h
FSM5_ACTIVE_65 = (bytes.fromhex("cb2f000808552000"), bytes.fromhex("cb2f000808aa2000"))  # active at the standstill
FSM5_STANDBY_65 = (bytes.fromhex("cf2f000808552000"), bytes.fromhex("cf2f000808aa2000"))  # 105.768 on


def fsm5_sent(drive):
  return [d for a, d, b in drive.relays if a == FSM5_ID and b == 0]


def fsm5_clock(tick):
  """the camera's 0x355 every 10th tick (10 Hz), its byte 5 alternating as on the car"""
  n = [0]

  def tick5(frames, **kwargs):
    fsm5 = frames[(n[0] // 10) % 2] if n[0] % 10 == 0 else None
    n[0] += 1
    return tick(fsm5=fsm5, **kwargs)
  return tick5


def test_fsm5_active_frame_round_trips():
  # the parsed camera frame repacked with byte 0 and byte 5 replaced: every other byte (speed, road sign, ...) unchanged
  from opendbc.car.volvo.volvocan import create_c1_fsm5_active
  packer = CANPacker(DBC)
  for live in FSM5_STANDBY_65 + FSM5_MOVING_65 + (bytes.fromhex("cf2f2e0a08552000"),):
    for parity in (0x55, 0xAA):
      addr, dat, bus = create_c1_fsm5_active(packer, parse("FSM5", FSM5_ID, 10, live), 0xCB, parity)
      assert (addr, bus) == (FSM5_ID, 0)
      assert bytes(dat) == bytes([0xCB]) + live[1:5] + bytes([parity]) + live[6:]


def held_with_fsm5(drive, tick, tick5, ecm3=ECM3_ENGAGED_60, seconds=5):
  """OP's commanded stop from 10 km/h to a standby hold with the ECM engaged, the camera's 0x355 at 10 Hz; OP's 0x355 sent"""
  sent = []
  double_tap(drive, v_ego=10., ecm3=ecm3, fsm5=FSM5_MOVING_65[0])  # captures the active byte 0
  for _ in range(200):
    tick5(FSM5_MOVING_65, v_ego=6., ecm3=ecm3)
  assert not fsm5_sent(drive)  # not above the full-stop speed
  tick(v_ego=0.5, ecm3=ecm3, fsm5=FSM5_ACTIVE_65[0])
  sent += fsm5_sent(drive)
  # from OP's stopping frames on, the other byte 5; byte 0 0xCF while the ECM holds (b9), as the active camera's own
  b0 = 0xCF if ecm3[0] & 0x10 else 0xCB
  assert drive.cc.c1_fs_stage >= 2 and sent == [bytes([b0]) + FSM5_ACTIVE_65[1][1:]]
  tick5(FSM5_STANDBY_65, v_ego=0.5, fsm0=FSM0_STANDBY, cam_active=False, ecm3=ecm3)
  sent += fsm5_sent(drive)
  for _ in range(seconds * 100):
    tick5(FSM5_STANDBY_65, standstill=True, fsm0=FSM0_STANDBY, cam_active=False, brake_hold=True, request=FSM2_STANDBY_60,
          ecm3=ecm3)
    sent += fsm5_sent(drive)  # every one tx-validated by the panda in step()
    assert lib.safety_fwd_hook(2, FSM5_ID) == -1  # the camera's "not engaged" 0x355 stays off the car
  assert drive.cc.c1_fs_stage == 4 and drive.cc.c1_c2
  return sent


def test_fsm5_active_replay_through_the_stop_and_hold(cmd_stop_flag):
  # route 65: the camera's 0xCF reached the ECM in the hold while it had ACC engaged -> Set refused for the drive. OP sends the
  # car the camera's 0x355 with the active byte 0 and its own alternating byte 5, one per camera frame
  drive = Drive(param=50)
  tick = clock(drive)
  sent = held_with_fsm5(drive, tick, fsm5_clock(tick))
  assert len(sent) >= 50  # 10 Hz over 5 s, the camera's cadence
  assert all(d[0] == 0xCF and d[1:5] == bytes.fromhex("2f000808") and d[6:] == bytes.fromhex("2000") for d in sent)  # b9
  assert all(d[5] in (0x55, 0xAA) for d in sent)
  assert all(a[5] != b[5] for a, b in zip(sent, sent[1:], strict=False))  # strictly alternating


def test_fsm5_hands_back_when_the_ecm_drops(cmd_stop_flag):
  # route 66: the ECM dropped ACC by itself in the hold (ff -> fe); the camera's own 0x355 must follow it, as in stock
  drive = Drive(param=50)
  tick = clock(drive)
  tick5 = fsm5_clock(tick)
  held_with_fsm5(drive, tick, tick5, seconds=3)
  for _ in range(20):
    tick5(FSM5_STANDBY_65, standstill=True, fsm0=FSM0_STANDBY, cam_active=False, brake_hold=True, request=FSM2_STANDBY_60,
          ecm3=ECM3_DROPPED_60)
    assert not fsm5_sent(drive)
  assert lib.safety_fwd_hook(2, FSM5_ID) != -1
  assert not lib.safety_tx_hook(packet((FSM5_ID, bytes.fromhex("cb2f000808552000"), 0)))
  assert not lib.safety_tx_hook(packet((FSM5_ID, bytes.fromhex("cb2f000808aa2000"), 0)))


def test_fsm5_replayed_in_the_ecm_exit(cmd_stop_flag):
  drive = Drive(param=50)
  tick = clock(drive)
  tick5 = fsm5_clock(tick)
  held_with_fsm5(drive, tick, tick5, seconds=3)
  gas_on()
  standby = dict(standstill=True, fsm0=FSM0_STANDBY, cam_active=False, request=FSM2_STANDBY_60)
  sent = []
  for _ in range(30):
    tick5(FSM5_STANDBY_65, gas=True, long_active=False, ecm3=ECM3_ENGAGED_60, **standby)
    assert not lib.get_controls_allowed() and drive.cc.c1_ecm_exit_frame is not None
    sent += fsm5_sent(drive)  # without controls, tx-validated in step()
    assert lib.safety_fwd_hook(2, FSM5_ID) == -1
  assert len(sent) == 3 and all(d[0] == 0xCF for d in sent)  # the ECM still in its b9 hold
  tick5(FSM5_STANDBY_65, gas=True, long_active=False, enabled=False, ecm3=ECM3_DROPPED_60, **standby)
  assert drive.cc.c1_ecm_exit_frame is None and not fsm5_sent(drive)
  assert lib.safety_fwd_hook(2, FSM5_ID) != -1


def test_fsm5_not_sent_without_an_active_capture(cmd_stop_flag):
  # no 0x355 seen while the camera was active: nothing to replay, the camera's own frames reach the car
  drive = Drive(param=50)
  tick5 = fsm5_clock(clock(drive))
  double_tap(drive, v_ego=10., ecm3=ECM3_ENGAGED_60)
  for _ in range(200):
    drive_tick = tick5(FSM5_STANDBY_65, v_ego=0.5, ecm3=ECM3_ENGAGED_60)
  assert drive_tick is not None and drive.cc.c1_fs_stage >= 2 and drive.cc.c1_tpl_fsm5_b0 is None and not fsm5_sent(drive)


# Early ECM hand-back (C1_OP_EARLY_CANCEL_FLAG, routes 64-68): Cancel 0.3 s after the latch, until the ECM drops ACC
@pytest.fixture
def early_cancel_flag(monkeypatch):
  import opendbc.car.volvo.carcontroller as carcontroller
  flags = (CarControllerParams.C1_OP_CMD_STOP_FLAG, CarControllerParams.C1_OP_EARLY_CANCEL_FLAG)
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in flags)


EC_HOLD = dict(standstill=True, fsm0=FSM0_STANDBY, cam_active=False, brake_hold=True, request=FSM2_STANDBY_60)


def stopped_for_the_latch(drive, tick, ecm3=ECM3_ENGAGED_60):
  # the commanded stop down to the standstill, the camera in standby; the next tick is the first with BrakeHold
  double_tap(drive, v_ego=10., ecm3=ecm3)
  for _ in range(200):
    tick(v_ego=6., ecm3=ecm3)
  tick(v_ego=0.5, ecm3=ecm3)
  tick(v_ego=0.5, fsm0=FSM0_STANDBY, cam_active=False, ecm3=ecm3)


def car_cancels(drive):
  return [d for a, d, b in drive.cancels if b == 0 and d[7] == 0x10]


def test_early_cancel_after_the_latch_until_the_ecm_drops(early_cancel_flag):
  drive = Drive(param=50)
  tick = clock(drive)
  stopped_for_the_latch(drive, tick)
  CCP = CarControllerParams
  for i in range(CCP.C1_EARLY_CANCEL_DELAY_FRAMES + 20):
    out = tick(ecm3=ECM3_ENGAGED_60, **EC_HOLD)
    assert bool(car_cancels(drive)) == (i >= CCP.C1_EARLY_CANCEL_DELAY_FRAMES), i  # each one passed volvo_c1.h in step()
    assert drive.cc.c1_fs_stage == 3 and drive.cc.c1_c2 and FSM2 in out  # the hold's own frames carry on meanwhile
  for _ in range(CCP.C1_EARLY_CANCEL_MAX_FRAMES):
    out = tick(ecm3=ECM3_DROPPED_60, **EC_HOLD)
    assert not drive.cancels and FSM2 in out  # the ECM dropped ACC: no more presses, OP keeps holding
  assert drive.cc.c1_ec_done and drive.cc.c1_ec_frame is None
  for _ in range(CCP.C1_FULLSTOP_FLAG_A_FRAMES):
    tick(ecm3=ECM3_DROPPED_60, **EC_HOLD)
  assert drive.cc.c1_fs_stage == 4 and not drive.cancels


def test_early_cancel_gives_up_while_the_ecm_keeps_acc(early_cancel_flag):
  drive = Drive(param=50)
  tick = clock(drive)
  stopped_for_the_latch(drive, tick)
  CCP = CarControllerParams
  sent = 0
  for _ in range(CCP.C1_EARLY_CANCEL_DELAY_FRAMES + CCP.C1_EARLY_CANCEL_MAX_FRAMES + 50):
    tick(ecm3=ECM3_ENGAGED_60, **EC_HOLD)
    sent += bool(car_cancels(drive))
  assert sent == CCP.C1_EARLY_CANCEL_MAX_FRAMES and drive.cc.c1_ec_done  # ends by latch +0.8 s, before the camera's ~1.2 s


def test_full_stop_hold_always_brings_the_early_cancel(monkeypatch):
  # one switch sets both (op_stops_settings), and the hold without its early Cancel is never armed, even from a stale file
  import opendbc.car.volvo.carcontroller as carcontroller
  flags = (CarControllerParams.C1_OP_CMD_STOP_FLAG, CarControllerParams.C1_OP_FULLSTOP_HOLD_FLAG)  # no early-Cancel file
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in flags)
  drive = Drive(param=50)
  tick = clock(drive)
  stopped_for_the_latch(drive, tick)
  assert drive.cc.c1_fs_hold_armed and drive.cc.c1_early_cancel_armed
  sent = 0
  for _ in range(CarControllerParams.C1_EARLY_CANCEL_DELAY_FRAMES + 20):
    tick(ecm3=ECM3_ENGAGED_60, **EC_HOLD)
    sent += bool(car_cancels(drive))
  assert sent


def test_no_early_cancel_after_the_drivers_pedal(early_cancel_flag, monkeypatch):
  # routes 64/66: the driver's touch makes the ECM drop by itself; OP leaves that stop alone (the flag's A/B)
  import opendbc.car.volvo.carcontroller as carcontroller
  logs = []
  monkeypatch.setattr(carcontroller.carlog, "warning", lambda m, *a, **k: logs.append(m))
  drive = Drive(param=50)
  tick = clock(drive)
  stopped_for_the_latch(drive, tick)
  for i in range(CarControllerParams.C1_EARLY_CANCEL_DELAY_FRAMES + 50):
    tick(ecm3=ECM3_ENGAGED_60, brake=i == 5, brake_light=i == 5, **EC_HOLD)
    assert drive.cc.c1_ec_frame is None
  # the pedal ends OP's stop (fullstop -> 0) and the ECM-led exit hands ACC back, not the early Cancel
  assert not any("early_cancel start" in m for m in logs), logs
  assert any("fullstop 3->0 (brake)" in m for m in logs) and any("ecm_exit start (brake)" in m for m in logs), logs


def test_early_cancel_despite_ops_own_brake_light(early_cancel_flag, monkeypatch):
  # route 86 at 230.07/339.44 s: OP's standstill squeeze (accel -2.0, 0x1B0 pressure ~70 -> 245) lit 0x0F5 ~0.25 s after
  # 0 km/h with brakePressed 0, and the early Cancel was skipped as if the driver had braked. The light alone must not skip
  # it, and volvo_c1.h passes the stock Cancel with the light on (each press is tx-checked in step())
  import opendbc.car.volvo.carcontroller as carcontroller
  logs = []
  monkeypatch.setattr(carcontroller.carlog, "warning", lambda m, *a, **k: logs.append(m))
  CCP = CarControllerParams
  drive = Drive(param=50)
  tick = clock(drive)
  stopped_for_the_latch(drive, tick)
  sent = 0
  for _ in range(CCP.C1_EARLY_CANCEL_DELAY_FRAMES + 20):
    lib.safety_rx_hook(packet((0xF5, bytes([0, 0, 0, 0x80, 0, 0, 0, 0]), 0)))  # the brake light on, its inverse off
    tick(ecm3=ECM3_ENGAGED_60, brake=False, brake_light=True, **EC_HOLD)
    sent += bool(car_cancels(drive))
  assert sent == 20, sent
  assert not any("skipped" in m for m in logs), logs


def test_no_early_cancel_without_the_flag(cmd_stop_flag):
  drive = Drive(param=50)
  tick = clock(drive)
  stopped_for_the_latch(drive, tick)
  for _ in range(CarControllerParams.C1_EARLY_CANCEL_DELAY_FRAMES + 50):
    tick(ecm3=ECM3_ENGAGED_60, **EC_HOLD)
    assert not drive.cancels


def test_no_early_cancel_when_the_ecm_is_not_engaged(early_cancel_flag):
  drive = Drive(param=50)
  tick = clock(drive)
  stopped_for_the_latch(drive, tick, ecm3=ECM3_HOLD)  # 0xFE: main on, not engaged
  for _ in range(CarControllerParams.C1_EARLY_CANCEL_DELAY_FRAMES + 50):
    tick(ecm3=ECM3_HOLD, **EC_HOLD)
    assert not drive.cancels
  assert drive.cc.c1_ec_done


def test_no_early_cancel_before_the_latch(early_cancel_flag):
  drive = Drive(param=50)
  tick = clock(drive)
  stopped_for_the_latch(drive, tick)
  for _ in range(CarControllerParams.C1_FULLSTOP_FLAG_A_FRAMES - 1):
    tick(ecm3=ECM3_ENGAGED_60, **dict(EC_HOLD, brake_hold=False))
    assert not drive.cancels and drive.cc.c1_ec_latch_frame is None


def test_early_cancel_starts_over_at_the_next_standstill(early_cancel_flag):
  drive = Drive(param=50)
  tick = clock(drive)
  stopped_for_the_latch(drive, tick)
  for _ in range(CarControllerParams.C1_EARLY_CANCEL_DELAY_FRAMES + 1):
    tick(ecm3=ECM3_ENGAGED_60, **EC_HOLD)
  assert drive.cc.c1_ec_frame is not None
  drive.cc._c1_fs_go(3, SimpleNamespace(out=SimpleNamespace(vEgo=0.)), "standstill")
  assert drive.cc.c1_ec_latch_frame is None and drive.cc.c1_ec_frame is None and not drive.cc.c1_ec_done


# "Tap the brake" (route 7c at 398.3 s): the ECM ignored the early Cancel with a lead at the hold and locked ACC out at b9
@pytest.fixture
def tap_brake_file(tmp_path, monkeypatch):
  path = tmp_path / "volvo_c1_tap_brake"
  monkeypatch.setattr(CarControllerParams, "C1_TAP_BRAKE_ALERT_FILE", str(path))
  return path


def test_tap_brake_when_the_ecm_ignores_the_cancel(early_cancel_flag, tap_brake_file):
  CCP = CarControllerParams
  drive = Drive(param=50)
  tick = clock(drive)
  stopped_for_the_latch(drive, tick)
  on = []
  for _ in range(CCP.C1_EARLY_CANCEL_DELAY_FRAMES + CCP.C1_EARLY_CANCEL_MAX_FRAMES + 50):
    tick(ecm3=ECM3_ENGAGED_60, **EC_HOLD)
    on.append(tap_brake_file.exists())
  first = on.index(True)
  assert first == CCP.C1_EARLY_CANCEL_DELAY_FRAMES + CCP.C1_EARLY_CANCEL_ALERT_FRAMES  # latch +0.5 s, not the +0.8 timeout
  assert all(on[first:])  # still on after the Cancel gave up: the brake light is what's left
  tick(ecm3=ECM3_ENGAGED_60, brake_light=True, **EC_HOLD)
  assert not tap_brake_file.exists() and drive.cc.c1_tb_frame is None


def test_tap_brake_ends_when_the_ecm_drops(early_cancel_flag, tap_brake_file):
  CCP = CarControllerParams
  drive = Drive(param=50)
  tick = clock(drive)
  stopped_for_the_latch(drive, tick)
  for _ in range(CCP.C1_EARLY_CANCEL_DELAY_FRAMES + CCP.C1_EARLY_CANCEL_ALERT_FRAMES + 1):
    tick(ecm3=ECM3_ENGAGED_60, **EC_HOLD)
  assert tap_brake_file.exists()
  for _ in range(3):
    tick(ecm3=ECM3_DROPPED_60, **EC_HOLD)
  assert not tap_brake_file.exists()


def test_no_tap_brake_when_the_cancel_works(early_cancel_flag, tap_brake_file):
  # routes 69/7b/7d: the ECM dropped ACC 0.04-0.09 s into the Cancel
  drive = Drive(param=50)
  tick = clock(drive)
  stopped_for_the_latch(drive, tick)
  for i in range(CarControllerParams.C1_EARLY_CANCEL_DELAY_FRAMES + 300):
    tick(ecm3=ECM3_ENGAGED_60 if i < CarControllerParams.C1_EARLY_CANCEL_DELAY_FRAMES + 8 else ECM3_DROPPED_60, **EC_HOLD)
    assert not tap_brake_file.exists() and drive.cc.c1_tb_frame is None


def test_tap_brake_gives_up_after_the_b9(early_cancel_flag, tap_brake_file):
  CCP = CarControllerParams
  drive = Drive(param=50)
  tick = clock(drive)
  stopped_for_the_latch(drive, tick)
  for _ in range(CCP.C1_EARLY_CANCEL_DELAY_FRAMES + CCP.C1_EARLY_CANCEL_ALERT_FRAMES + CCP.C1_TAP_BRAKE_MAX_FRAMES + 5):
    tick(ecm3=ECM3_ENGAGED_60, **EC_HOLD)
  assert not tap_brake_file.exists()


def test_lead_at_the_standstill_taps_the_brake_from_the_cancel(monkeypatch, tap_brake_file):
  # route 7c at 397.4 s, a stop sign: OP's radar lead at 21 m (the camera active, without a target) as OP's stop reached
  # 0 km/h. OP still holds (the camera would cancel a stop it didn't make), and the alert starts with the Cancel
  import opendbc.car.volvo.carcontroller as carcontroller
  CCP = CarControllerParams
  flags = (CCP.C1_OP_STOP_BRAKE_FLAG, CCP.C1_OP_FULLSTOP_FLAG, CCP.C1_OP_EARLY_CANCEL_FLAG)
  monkeypatch.setattr(carcontroller.os.path, "exists", lambda path: path in flags)
  monkeypatch.setattr(CCP, "C1_FULLSTOP_HOLD", True)
  drive = Drive(param=50)
  t = [1_000_000]

  def tick(frames, **kwargs):
    for _ in range(frames):
      t[0] += 10_000
      lib.set_timer(t[0])
      stop_brake(drive, 1, ecm=True, ecm3=ECM3_ENGAGED_60, **kwargs)
  tick(200, v_ego=6.)
  tick(20, v_ego=0.5, lead=True)
  assert drive.cc.c1_fs_stage == 2
  tick(1, standstill=True, lead=True)
  assert drive.cc.c1_fs_stage == 3 and drive.cc.c1_fs_lead_stop
  on, cancels = [], []
  for _ in range(CCP.C1_EARLY_CANCEL_DELAY_FRAMES + 5):
    tick(1, standstill=True, lead=True, brake_hold=True)
    on.append(tap_brake_file.exists())
    cancels.append(bool(car_cancels(drive)))
  assert cancels.index(True) == on.index(True)  # from the Cancel's first frame, not 0.2 s into it
  assert on.index(True) == CCP.C1_EARLY_CANCEL_DELAY_FRAMES


FSM0_ACTIVE_TARGET = bytes.fromhex("b1906f000000638f")  # FSM0_ACTIVE with ACCStatusTracking (byte 7 bit 0): a target


def test_camera_target_at_the_standstill_is_the_cameras_hold(fullstop_flags):
  # the camera has its own target as OP's stop reaches 0 km/h: its stock lead-gated hold, no OP latch or early Cancel
  drive = Drive(param=50)
  stop_brake(drive, 200, v_ego=6.)
  stop_brake(drive, 20, v_ego=0.5)
  assert drive.cc.c1_fs_stage == 2
  stop_brake(drive, 1, standstill=True, lead=True, fsm0=FSM0_ACTIVE_TARGET)
  assert drive.cc.c1_fs_stage == 0 and not drive.c2_hold and not drive.cancels
  out = stop_brake(drive, 5, standstill=True, lead=True, fsm0=FSM0_ACTIVE_TARGET)
  assert out[FSM2] == FSM2_DRIVE and drive.cc.c1_fs_stage == 0  # the camera's own frames at the standstill


def test_no_lead_at_the_standstill_is_ops_hold(fullstop_flags):
  drive = Drive(param=50)
  to_hold(drive)
  assert not drive.cc.c1_fs_lead_stop



# Route 7f: selfdrived showed "Hold the Brake / OP stopped at the line" through every stock hold. It now needs OP's own stop,
# which the car side tells it by C1_OP_STOP_FILE from _c1_fullstop stage 1 until stage 0
def test_op_stop_file_follows_ops_own_stop(early_cancel_flag, tmp_path, monkeypatch):
  path = tmp_path / "volvo_c1_op_stop"
  monkeypatch.setattr(CarControllerParams, "C1_OP_STOP_FILE", str(path))
  drive = Drive(param=50)
  assert not path.exists()
  tick = clock(drive)
  stopped_for_the_latch(drive, tick)
  assert drive.cc.c1_fs_stage >= 1 and path.exists()
  float(path.read_text())  # its start, CLOCK_MONOTONIC (selfdrived ages a crashed card's file out)
  tick(gas=True, ecm3=ECM3_ENGAGED_60, **EC_HOLD)
  assert drive.cc.c1_fs_stage == 0 and not path.exists()


def test_no_op_stop_file_without_ops_stop(tmp_path, monkeypatch):
  path = tmp_path / "volvo_c1_op_stop"
  monkeypatch.setattr(CarControllerParams, "C1_OP_STOP_FILE", str(path))
  path.write_text("1.000")  # a crashed card's
  drive = Drive(param=50)
  assert not path.exists()  # gone at the start
  for _ in range(100):
    drive.step(0., standstill=True, brake_hold=True, ecm=True, ecm3=ECM3_ENGAGED_60)  # a stock hold: the camera's
  assert drive.cc.c1_fs_stage == 0 and not path.exists()


def _capture_templates(drive):
  for fsm0 in (FSM0_ACTIVE_00, FSM0_ACTIVE_5C):
    drive.step(0.3, fsm0=fsm0, fsm5=FSM5_MOVING_65[0], cam_active=True)
  cc = drive.cc
  assert cc.c1_tpl_160 is not None and cc.c1_tpl_280 is not None and cc.c1_tpl_fsm0 is not None
  assert set(cc.c1_tpl_fsm0s) == {False, True} and cc.c1_tpl_fsm5_b0 is not None


def _templates_gone(cc):
  return (cc.c1_tpl_160 is None and cc.c1_tpl_280 is None and cc.c1_tpl_fsm0 is None and cc.c1_tpl_fsm5_b0 is None and
          cc.c1_tpl_fsm0s == {} and cc.c1_tpl_fsm0s_frame == {})


def test_templates_only_from_this_engagement():
  # EUCD 9ca7a2a (route 81): a template from an earlier engagement made the ECM drop the drive-off. With stock ACC off
  # and no OP hold or ECM-led exit, every captured active template goes; the next engagement captures its own.
  drive = Drive(param=50)
  _capture_templates(drive)
  drive.step(0., cam_active=False, long_active=False, enabled=False)
  assert _templates_gone(drive.cc)
  _capture_templates(drive)


@pytest.mark.parametrize("owner", ["c2", "ecm_exit"])
def test_templates_kept_while_op_still_replays_them(owner):
  # the C2/C3 hold and the ECM-led exit replay them with the camera already in standby (ACC reported off)
  drive = Drive(param=50)
  _capture_templates(drive)
  if owner == "c2":
    drive.cc.c1_c2 = True
  else:
    drive.cc.c1_ecm_exit_frame = drive.cc.frame
  drive.cc._c1_tpl_hygiene(SimpleNamespace(out=SimpleNamespace(cruiseState=SimpleNamespace(enabled=False))))
  assert drive.cc.c1_tpl_160 is not None and set(drive.cc.c1_tpl_fsm0s) == {False, True}


def test_fsm0_template_variant_expires_after_200_s():
  # volvo_c1.h replays a captured active 0x30 only within VOLVO_C1_C2_MAX_US (200 s) of it; OP drops an older variant
  drive = Drive(param=50)
  _capture_templates(drive)
  cc = drive.cc
  cc.c1_tpl_fsm0s_frame[False] = cc.frame - CarControllerParams.C1_TPL_MAX_FRAMES  # the 0x00 variant last seen 200 s ago
  enabled = SimpleNamespace(out=SimpleNamespace(cruiseState=SimpleNamespace(enabled=True)))
  cc._c1_tpl_hygiene(enabled)
  assert set(cc.c1_tpl_fsm0s) == {False, True}  # exactly 200 s: still in
  cc.c1_tpl_fsm0s_frame[False] -= 1
  cc._c1_tpl_hygiene(enabled)
  assert set(cc.c1_tpl_fsm0s) == {True} and set(cc.c1_tpl_fsm0s_frame) == {True}
  live = [{"Byte_4_b6_0": 0x00}, {"Byte_4_b6_0": 0x5c}]  # the 0x00 variant gone: both live variants get the 0x5c one
  assert cc._c1_fsm0_hold_src(SimpleNamespace(c1_fsm0_frames=live)) == [cc.c1_tpl_fsm0s[True]] * 2
  assert CarControllerParams.C1_TPL_MAX_FRAMES * DT_CTRL == 200.


# Handoff 0.46 (route 99 L2, 544.02 s): the ECM enters its hold (b9) ~3.1 s after every standstill. L2's launch came 0.34 s
# into it, and the ECM answered with 12 b9/a1 re-holds in 0.76 s and dropped ACC at 2.9 km/h; L1/L3/L4 came 2.2-9.7 s into b9.
def tko_hold_ecm_released(tko, steps=150):
  """OP's hold (stage 4) with the BCM holding and the ECM engaged but not (yet) in its own hold: a1/ff."""
  for _ in range(steps):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG, hold=True, accel=-0.4)
  assert tko.drive.cc.c1_fs_stage == 4 and not tko.drive.cc.c1_ecm_hold


def test_takeover_op_resume_waits_for_the_ecms_hold(takeover_flags, op_resume_is_green):
  # Resume Assist's (or the green light's) request from the ECM's first b9 frame: OP's Resume only once b9 has lasted 1.0 s
  tko = Tko()
  cc = tko.drive.cc
  tko_to_hold(tko)
  tko_hold_ecm_released(tko)
  first = None
  for i in range(120):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, cruise_resume=True)
    if first is None and any(b == 0 and d[7] & 0x20 for _, d, b in tko.drive.cancels):
      first = i
  assert first is not None and first >= CarControllerParams.C1_TKO_ECM_HOLD_MIN_FRAMES - 1, first
  assert first <= CarControllerParams.C1_TKO_ECM_HOLD_MIN_FRAMES + 2, first
  assert cc.c1_tko_go_frame is not None and not cc.c1_tko_go_driver and lib.get_controls_allowed()


def test_takeover_op_resume_needs_the_ecm_hold_again_after_a_flicker(takeover_flags):
  # a b9 that drops out restarts the count: 0.9 s of b9, one a1 frame, then OP waits another full second
  tko = Tko()
  tko_to_hold(tko)
  tko_hold_ecm_released(tko)
  for _ in range(90):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  tko.step(cam="standby", v=0., ecm3=ECM3_ENG, hold=True, accel=-0.4)
  sent = []
  for _ in range(CarControllerParams.C1_TKO_ECM_HOLD_MIN_FRAMES - 5):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, cruise_resume=True)
    sent += [d for _, d, b in tko.drive.cancels if b == 0 and d[7] & 0x20]
  assert not sent and tko.drive.cc.c1_tko_go_frame is None


@pytest.mark.parametrize("b9_frames, early", [(34, True), (CarControllerParams.C1_TKO_ECM_HOLD_MIN_FRAMES + 10, False)])
def test_takeover_driver_resume_launches_and_logs_an_early_press(takeover_flags, monkeypatch, b9_frames, early):
  # the driver's press reaches the ECM on the car's bus whatever OP does (L2: b9 -> a1 +0.1 s), so OP still launches on it;
  # a press inside the ECM's first second of b9 is logged as early for the next drive's tally
  logs = logs_of(monkeypatch)
  tko = Tko()
  cc = tko.drive.cc
  tko_to_hold(tko)
  tko_hold_ecm_released(tko)
  for _ in range(b9_frames):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4, resume=True)
  assert cc.c1_tko_go_frame is not None and cc.c1_tko_go_driver
  line = [m for m in logs if "volvo_c1_tko resume driver after" in m]
  assert len(line) == 1 and ("early: the ECM in b9 only 0.3" in line[0]) == early, line
  for _ in range(7):
    tko.step(cam="standby", v=0., ecm3=ECM3_ENG_HOLD, hold=True, accel=-0.4)
  tko.step(cam="standby", v=0., ecm3=ECM3_ENG, hold=False, accel=-0.4)
  assert cc.c1_fs_stage == 0 and cc.c1_tko_launch_frame is not None
  out = tko.step(cam="standby", v=0.3, accel=0.)
  assert out[FSM4][6] & 0x3 == LongMode.DRIVE and lib.get_controls_allowed()


# Handoff 0.46: the camera's own ACC cancel while rolling (routes 98 at 335.575, 99 at 408.187: its target lost creeping after
# a Resume, ECM fe, a quiet disengage) raises "TAKE CONTROL". Routes 70-99: 24 drops with 0x10 at 1.9-25.8 km/h, all real; 0x08
# with the camera staying active (17, routes 74-86) is not a cancel.
FSM0_ACTIVE_98 = bytes.fromhex("b1902f005c00438e")
FSM0_CANCEL_98 = bytes.fromhex("b1902f107c00438a")  # route 98 at 335.575: byte 3 0x10, byte 7 8e -> 8a, 3.9 km/h
FSM0_CANCEL_08 = bytes.fromhex("b1902f080000438a")  # the 0x08 code with the drop
FSM0_ACTIVE_08 = bytes.fromhex("b1902f080000438f")  # 0x08 with the camera still active (route 81 at 282.24)


def cam_cancel_drive(monkeypatch, cancel=FSM0_CANCEL_98, v=1.1, after=30, **kwargs):
  """Stock ACC active at v m/s (openpilot not engaged), then the camera's frame `cancel`, then `after` steps of it."""
  files = press_gas_files(monkeypatch)
  logs = logs_of(monkeypatch)
  drive = Drive()
  for _ in range(20):
    drive.step(0., long_active=False, enabled=False, v_ego=v, fsm0=FSM0_ACTIVE_98)
  active = bool(cancel[7] & 0x04)
  for _ in range(after + 1):
    drive.step(0., long_active=False, enabled=False, v_ego=v, fsm0=cancel, cam_active=active, **kwargs)
  on = [p == CarControllerParams.C1_CAM_CANCEL_ALERT_FILE and o for p, o in files]
  return drive, files, logs, any(on)


@pytest.mark.parametrize("cancel", [FSM0_CANCEL_98, FSM0_CANCEL_08])
def test_camera_cancel_while_rolling_raises_take_control(monkeypatch, cancel):
  drive, files, logs, on = cam_cancel_drive(monkeypatch, cancel)
  assert on and drive.cc.c1_cc_frame is not None
  assert any("volvo_c1_cam_cancel start: the camera dropped ACC (0x30 byte 3 " in m and "at 4.0 km/h" in m for m in logs), logs


@pytest.mark.parametrize("kwargs", [dict(cancel=FSM0_ACTIVE_08), dict(v=0.2), dict(gas=True), dict(brake=True)])
def test_no_camera_cancel_alert(monkeypatch, kwargs):
  # 0x08 with the camera still active; nearly stopped (route 99's seatbelt at 0 km/h: the car's own logic, untouched); the
  # driver already on the gas or the brake
  drive, files, logs, on = cam_cancel_drive(monkeypatch, **kwargs)
  assert not on and drive.cc.c1_cc_frame is None and not any("cam_cancel start" in m for m in logs)


@pytest.mark.parametrize("end, why", [(dict(brake=True), "the brake"), (dict(gas=True), "the gas"), (dict(v_ego=0.1), "stopped")])
def test_camera_cancel_alert_ends(monkeypatch, end, why):
  drive, files, logs, on = cam_cancel_drive(monkeypatch, after=5)
  assert on
  kwargs = dict(dict(v_ego=1.1), **end)
  drive.step(0., long_active=False, enabled=False, fsm0=FSM0_CANCEL_98, cam_active=False, **kwargs)
  assert drive.cc.c1_cc_frame is None and files[-1] == (CarControllerParams.C1_CAM_CANCEL_ALERT_FILE, False)
  assert any(f"volvo_c1_cam_cancel end ({why})" in m for m in logs), logs


def test_camera_cancel_alert_times_out(monkeypatch):
  drive, files, logs, on = cam_cancel_drive(monkeypatch, after=CarControllerParams.C1_CAM_CANCEL_MAX_FRAMES + 2)
  assert on and drive.cc.c1_cc_frame is None and any("volvo_c1_cam_cancel end (timeout)" in m for m in logs)


def test_no_camera_cancel_alert_in_the_takeover(takeover_flags, monkeypatch):
  # OP's own camera-only Cancel puts the camera in standby on the stop approach (the bench's standby 0x30 carries 0x10 at
  # 6 km/h): that is the takeover, not a cancel to warn about
  files = press_gas_files(monkeypatch)
  tko = Tko()
  tko_to_hold(tko)
  assert FSM0_STANDBY[3] & 0x10 and not any(p == CarControllerParams.C1_CAM_CANCEL_ALERT_FILE and o for p, o in files)
