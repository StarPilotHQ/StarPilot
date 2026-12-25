"""Auto Brake Hold, the car side (C1_AUTO_HOLD_FLAG, handoff 0.48) closed loop: the real CarInterface and volvo_c1.h on one
simulated bus. Stopped in D with ACC on in standby and the brake light on, OP presses Set once per stop; the ECM engages and
holds as for the driver's own Set (routes 5d-99), the gas (brake module lets go ~30 ms) or a brake tap (ECM fe 0.55 s after
the light) leaves it, and it only comes back after the car has moved above 1.5 km/h. Every 0x10 OP sends must pass the panda."""
import pytest

from opendbc.can import CANPacker
from opendbc.car import structs
from opendbc.car.can_definitions import CanData
from opendbc.car.volvo.interface import CarInterface
from opendbc.car.volvo.values import CAR, CarControllerParams as CCP, VolvoSafetyFlags
from opendbc.car.volvo.tests.test_c1_pullaway import CEM_BUTTONS, RETIRED, light
from opendbc.safety.tests.libsafety import libsafety_py
from opendbc.safety.tests.test_volvo_c1 import packet

lib = libsafety_py.libsafety
packer = CANPacker("volvo_v40_2017_pt")
FSM0, ECM3, BRAKE_MSGS, BUTTONS, WHEELSPEED, TCM0 = 0x30, 0x145, 0x1B0, 0x10, 0xF5, 0x40
CAM_STANDBY = bytes.fromhex("b1906f002000638a")  # main on, not active, no cancel reason
CAM_ACTIVE = bytes.fromhex("b1906f000000638e")
ECM_STANDBY = bytes.fromhex("a11068fc8dea51fe")  # a1/fe
HOLD, NO_HOLD = bytes.fromhex("fc00e0000000c000"), bytes.fromhex("fc00a0000000c000")
GEARS = {"P": 0, "R": 1, "N": 2, "D": 3}
FLAGS = ("C1_OP_BRAKE_FLAG", "C1_OP_STOP_BRAKE_FLAG", "C1_OP_DEEPEN_FLAG", "C1_OP_FULLSTOP_FLAG", "C1_OP_C3_FLAG",
         "C1_OP_FULLSTOP_HOLD_FLAG", "C1_OP_NO_CLAMP_FLAG", "C1_OP_EARLY_CANCEL_FLAG", "C1_BRAKE_TEST_FLAG",
         "C1_OP_CMD_STOP_FLAG", "C1_OP_PULLAWAY_FLAG", "C1_OP_PULLAWAY_SPOOF_FLAG", "C1_SS2S_FLAG", "C1_PA_STATUS_FILE",
         "C1_GREEN_RESUME_FLAG", "C1_GREEN_RESUME_FILE", "C1_PRESS_GAS_ALERT_FILE", "C1_OP_STOP_FILE")


class Bench:
  def __init__(self, tmp_path, monkeypatch, toggle=True, param=114):
    self.flag = tmp_path / "volvo_c1_auto_hold"
    if toggle:
      self.flag.touch()
    monkeypatch.setattr(CCP, "C1_AUTO_HOLD_FLAG", str(self.flag))
    for name in FLAGS + RETIRED:
      monkeypatch.setattr(CCP, name, str(tmp_path / name))
    monkeypatch.setattr(CCP, "C1_RETIRED_FLAGS", tuple(str(tmp_path / name) for name in RETIRED))
    cp = CarInterface.get_non_essential_params(CAR.VOLVO_V40)
    cp = CarInterface._get_params(cp, CAR.VOLVO_V40, {0: {}, 1: {}, 2: {}}, [], True, False, False)
    cp.safetyConfigs[0].safetyParam = int(param)
    self.ci = CarInterface(cp)
    assert lib.set_safety_hooks(36, int(param)) == 0
    lib.init_tests()
    self.n = 0
    lib.set_timer(1_000_000)
    # the world: driving at 20 km/h, ACC on in standby
    self.kph = 20.
    self.gear = "D"
    self.brake = False  # the driver's foot (the brake light)
    self.gas = 0.
    self.fsm0 = CAM_STANDBY
    self.ecm = ECM_STANDBY
    self.hold = False
    self.engage_at = None  # the ECM's response to an accepted Set
    self.drop_at = None  # the ECM's fe after a brake tap in its hold
    self.prev_brake = False
    self.sets = []  # (n, bus) OP's accepted Set frames
    self.cancels = []  # (n, bus) OP's accepted Cancel frames
    self.cancel_drop_at = None  # the ECM's fe after an accepted Cancel (routes 9a/9b: 0.04-0.10 s)
    self.ecm_ignores_cancel = False
    self.button_b7 = 0  # the driver's press on the CEM's CCButtons (0x20 Resume)
    self.refused = []

  def _frames(self) -> list:
    n = self.n
    f = [(FSM0, self.fsm0, 2), (0x55, packer.make_can_msg("PedalandBrake", 0, {
      "AccPedal": self.gas, "BrakePedalActive": int(self.brake), "BrakePedalActive2": int(self.brake)})[1], 0)]
    if n % 2 == 0:
      f += [(BRAKE_MSGS, HOLD if self.hold else NO_HOLD, 0), (ECM3, self.ecm, 0), (WHEELSPEED, light(self.brake), 0),
            (0x150, packer.make_can_msg("VehicleSpeed1", 0, {"VehicleSpeed": self.kph})[1], 0),
            (TCM0, packer.make_can_msg("TCM0", 0, {"GearShifter": GEARS[self.gear]})[1], 0)]
    if n % 8 == 0:
      btn = CEM_BUTTONS[(n // 8) % 2]
      f.append((BUTTONS, btn[:7] + bytes([self.button_b7]) if self.button_b7 else btn, 0))
    return f

  def step(self):
    self.n += 1
    nanos = 1_000_000_000 + self.n * 10_000_000
    lib.set_timer((1_000_000 + self.n * 10_000) & 0xFFFFFFFF)
    frames = self._frames()
    for addr, dat, bus in frames:
      lib.safety_rx_hook(packet((addr, dat, bus)))
    self.ci.update([(nanos, [CanData(a, d, b) for a, d, b in frames])])
    cc = structs.CarControl.new_message(enabled=False)
    _, sends = self.ci.apply(cc.as_reader(), nanos)
    for addr, dat, bus in sends:
      if addr != BUTTONS:
        continue
      if not lib.safety_tx_hook(packet((addr, dat, bus))):
        self.refused.append((self.n, bus, dat.hex()))
      elif dat[7] == 0x10:
        self.cancels.append((self.n, bus))
        if bus == 0 and self.ecm[7] & 3 == 3 and self.cancel_drop_at is None and not self.ecm_ignores_cancel:
          self.cancel_drop_at = self.n + 5  # OP's stock Cancel: the ECM dropped ACC 0.04-0.10 s later (9a/9b)
      elif dat[7] == 0x80:
        self.sets.append((self.n, bus))
        if bus == 0 and self.brake and self.ecm[7] & 3 == 2 and self.engage_at is None:
          self.engage_at = self.n + 4  # the ECM engages ~40 ms after a Set with the brake on, and holds
    self._car()

  def _car(self):
    if self.engage_at is not None and self.n >= self.engage_at:
      self.ecm = bytes([0xB9]) + self.ecm[1:7] + bytes([0xFF])
      self.fsm0 = CAM_ACTIVE
      self.hold = True
      self.engage_at = None
    engaged = self.ecm[7] & 3 == 3
    if self.brake and not self.prev_brake and engaged and self.drop_at is None:
      self.drop_at = self.n + 55  # a brake tap: the ECM drops ACC 0.55 s after the light (routes 64-69)
    if self.cancel_drop_at is not None and self.n >= self.cancel_drop_at:
      self.ecm, self.fsm0, self.hold, self.cancel_drop_at = ECM_STANDBY, CAM_STANDBY, False, None
    if self.drop_at is not None and self.n >= self.drop_at:
      self.ecm, self.fsm0, self.hold, self.drop_at = ECM_STANDBY, CAM_STANDBY, False, None
    if self.gas and self.hold:
      self.hold = False  # the brake module lets go ~30 ms after the gas, the ECM stays engaged
      self.ecm = bytes([0xA1]) + self.ecm[1:]
    self.prev_brake = self.brake

  def run(self, seconds: float):
    for _ in range(int(round(seconds * 100))):
      self.step()

  def stop(self, still=1.0):
    """Brake to a stop and stand still on the brake."""
    self.brake = True
    self.kph = 0.
    self.run(still)

  def car_sets(self) -> list:
    return [n for n, bus in self.sets if bus == 0]

  def car_cancels(self) -> list:
    return [n for n, bus in self.cancels if bus == 0]

  def held_feet_off(self):
    self.stop()
    assert self.hold and self.ecm[0] == 0xB9
    self.brake = False
    self.run(1.0)
    assert self.hold


@pytest.fixture
def bench(tmp_path, monkeypatch):
  def make(**kw):
    b = Bench(tmp_path, monkeypatch, **kw)
    b.run(0.5)  # driving: armed
    return b
  return make


def test_latches_the_stock_hold_at_a_stop(bench):
  b = bench()
  b.stop()
  sets = b.car_sets()
  assert sets, "no Set"
  assert len(sets) <= CCP.C1_AUTO_HOLD_SET_FRAMES
  assert any(bus == 2 for _, bus in b.sets)  # the camera's copy of the press
  assert b.hold and b.ecm[0] == 0xB9 and b.ecm[7] == 0xFF
  assert not b.refused, b.refused[:5]


def test_waits_0_4_s_at_a_standstill(bench):
  b = bench()
  b.brake = True
  b.kph = 0.
  b.run(0.35)
  assert not b.sets
  b.run(0.2)
  assert b.sets
  assert not b.refused


def test_toggle_off_sends_nothing(bench):
  b = bench(toggle=False)
  b.stop(2.0)
  assert not b.sets and not b.hold


def test_at_the_pullaway_param_too(bench):
  b = bench(param=50 | VolvoSafetyFlags.C1_PULLAWAY)
  b.stop()
  assert b.hold and not b.refused


def test_never_without_the_brake_test_permission(bench):
  b = bench(param=50 & ~VolvoSafetyFlags.C1_BRAKE_TEST)
  b.stop(2.0)
  assert not b.sets


@pytest.mark.parametrize("gear", ["P", "R", "N"])
def test_never_outside_drive(bench, gear):
  b = bench()
  b.gear = gear
  b.stop(2.0)
  assert not b.sets and not b.refused


def test_never_without_the_foot_on_the_brake(bench):
  b = bench()
  b.kph = 0.
  b.run(2.0)
  assert not b.sets


def test_never_with_acc_already_engaged(bench):
  b = bench()
  b.fsm0 = CAM_ACTIVE
  b.ecm = bytes([0xB9]) + ECM_STANDBY[1:7] + bytes([0xFF])
  b.stop(2.0)
  assert not b.sets


def test_gas_releases_and_it_doesnt_relatch_until_it_moves(bench):
  b = bench()
  b.stop()
  assert b.hold
  b.brake = False
  b.run(0.5)
  n = len(b.sets)
  b.gas = 30.  # pulls away
  b.run(0.05)
  assert not b.hold
  b.kph = 1.0  # creeps less than 1.5 km/h, ACC off, brakes again
  b.gas = 0.
  b.ecm, b.fsm0 = ECM_STANDBY, CAM_STANDBY
  b.run(0.2)
  b.stop(2.0)
  assert len(b.sets) == n and not b.hold  # same stop
  b.brake = False
  b.kph = 10.
  b.run(0.5)
  b.stop()
  assert len(b.sets) > n and b.hold  # the next stop
  assert not b.refused


def test_a_brake_tap_releases_and_doesnt_relatch_at_the_same_stop(bench):
  b = bench()
  b.stop()
  assert b.hold
  b.brake = False  # feet off: the stock hold keeps the car
  b.run(1.0)
  assert b.hold
  n = len(b.sets)
  b.brake = True  # the tap: ECM fe 0.55 s later, the hold lets go
  b.run(0.6)
  assert not b.hold and b.ecm[7] == 0xFE
  b.run(3.0)  # foot still on the brake at 0 km/h in D, ECM standby: everything but the re-arm is met
  assert len(b.sets) == n and not b.hold
  assert not b.cancels  # the brake tap is the car's own exit: OP sends nothing
  assert not b.refused


def test_drivers_own_set_spends_the_stop(bench):
  b = bench()
  b.brake = True
  b.kph = 0.
  b.ecm = bytes([0xB9]) + ECM_STANDBY[1:7] + bytes([0xFF])  # the driver pressed Set first
  b.run(0.2)
  b.ecm = ECM_STANDBY  # ... and Cancel
  b.run(2.0)
  assert not b.sets


def test_not_armed_before_the_car_has_moved(tmp_path, monkeypatch):
  b = Bench(tmp_path, monkeypatch)
  b.stop(2.0)  # car start at a standstill
  assert not b.sets


def test_the_press_stops_when_the_foot_comes_off(bench):
  b = bench()
  b.brake = True
  b.kph = 0.
  for _ in range(100):
    b.step()
    if b.sets:
      break
  assert b.sets
  b.engage_at = None
  b.brake = False  # lifted on the press's first frame
  b.run(0.5)
  last = b.car_sets()[-1]
  assert last <= b.n - 45
  assert not b.refused


# Handoff 0.49 I: the gas exit. Routes 9a/9b: the gas let the brake module go but the ECM kept ACC (a1/ff) and stock ACC then
# pulled to its 28 km/h minimum set speed until the driver pressed Cancel. For a hold OP's Set latched, OP now presses Cancel.
def test_gas_exit_cancels_acc_like_a_modern_hold(bench):
  b = bench()
  b.held_feet_off()
  b.gas = 30.
  b.run(0.3)
  cancels = b.car_cancels()
  assert cancels, "no Cancel on the gas"
  assert any(bus == 2 for _, bus in b.cancels)  # the camera's copy of the press
  assert not b.hold and b.ecm[7] == 0xFE  # the brake module let go AND ACC is off
  assert cancels[-1] <= cancels[0] + 6  # stopped once the ECM dropped ACC (5 frames after the first)
  assert not b.refused, b.refused[:5]
  b.run(2.0)
  assert len(b.car_cancels()) == len(cancels)  # once


def test_gas_exit_cancel_is_bounded(bench):
  b = bench()
  b.held_feet_off()
  b.ecm_ignores_cancel = True
  b.gas = 30.
  b.run(1.0)
  assert len(b.car_cancels()) == CCP.C1_AUTO_HOLD_CANCEL_FRAMES == 20
  assert b.ecm[7] == 0xFF and not b.refused


def test_drivers_resume_keeps_acc(bench):
  b = bench()
  b.held_feet_off()
  b.button_b7 = 0x20  # the driver's Resume (they want ACC)
  b.run(0.1)
  b.button_b7 = 0
  b.run(0.1)
  b.gas = 30.
  b.run(0.5)
  assert not b.cancels and b.ecm[7] == 0xFF


def test_no_gas_cancel_for_the_drivers_own_hold(bench):
  b = bench(toggle=False)  # no Auto Brake Hold: the driver's own Set at 0 km/h (routes 9a/9b)
  b.brake, b.kph = True, 0.
  b.run(0.5)
  b.ecm, b.fsm0, b.hold = bytes([0xB9]) + ECM_STANDBY[1:7] + bytes([0xFF]), CAM_ACTIVE, True  # the driver's Set
  b.run(0.5)
  b.brake = False
  b.run(0.5)
  b.gas = 30.
  b.run(0.5)
  assert not b.cancels and b.ecm[7] == 0xFF  # stock as before


def test_gas_with_acc_already_off_sends_nothing(bench):
  b = bench()
  b.held_feet_off()
  b.brake = True  # the brake tap first: ECM fe 0.55 s later
  b.run(1.0)
  assert b.ecm[7] == 0xFE
  b.brake = False
  b.gas = 30.
  b.run(0.5)
  assert not b.cancels
