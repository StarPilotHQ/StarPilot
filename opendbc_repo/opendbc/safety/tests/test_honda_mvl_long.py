"""Accord 11G (Bosch CAN FD, MVL) openpilot longitudinal: exact words 82/83, debug builds only."""
import pytest

from opendbc.car import structs
from opendbc.safety.tests.common import CANPackerSafety
from opendbc.safety.tests.libsafety import libsafety_py

NO_GAS = -30000
LOOK_ALIKES = (0x310, 0x6CD5558, 0x6CD5559, 0xF31AA52, 0xF31AA5C, 0x1A45AA4E)
RADAR_DIAG = 0x18DAB0F1
TESTER_PRESENT = bytes.fromhex("023e800000000000")
EXT_SESSION = bytes.fromhex("0210030000000000")
COM_CONT_DISABLE = bytes.fromhex("0328830300000000")
COM_CONT_ENABLE = bytes.fromhex("0328800300000000")
ECU_RESET = bytes.fromhex("0211010000000000")


@pytest.fixture
def safety():
  lib = libsafety_py.libsafety
  lib.init_tests()
  lib.set_alternative_experience(0)
  yield lib
  lib.init_tests()
  lib.set_safety_hooks(structs.CarParams.SafetyModel.noOutput, 0)


@pytest.fixture
def packer():
  return CANPackerSafety("honda_common_canfd_generated")


def setup(safety, word):
  assert safety.set_safety_hooks(structs.CarParams.SafetyModel.hondaBosch, word) == 0


def acc(packer, gas, accel, bus=0, **extra):
  return packer.make_can_msg_safety("ACC_CONTROL", bus, {"GAS_COMMAND": gas, "ACCEL_COMMAND": accel, **extra})


def raw(addr, bus, dat):
  return libsafety_py.make_CANPacket(addr, bus, dat)


@pytest.mark.parametrize("word", (82, 83))
def test_acc_control_limits(safety, packer, word):
  setup(safety, word)
  safety.set_controls_allowed(False)
  assert safety.safety_tx_hook(acc(packer, NO_GAS, 0))
  assert not safety.safety_tx_hook(acc(packer, 500, 0))
  assert not safety.safety_tx_hook(acc(packer, NO_GAS, -1.0))
  safety.set_controls_allowed(True)
  assert safety.safety_tx_hook(acc(packer, 1000, 0))
  assert safety.safety_tx_hook(acc(packer, NO_GAS, -3.0))
  assert not safety.safety_tx_hook(acc(packer, 2500, 0))
  assert not safety.safety_tx_hook(acc(packer, NO_GAS, -4.0))
  assert not safety.safety_tx_hook(acc(packer, NO_GAS, -1.0, AEB_BRAKING=1))
  # only on the powertrain bus
  assert not safety.safety_tx_hook(acc(packer, NO_GAS, 0, bus=2))


@pytest.mark.parametrize("word", (82, 83))
def test_radar_look_alikes_on_both_buses(safety, word):
  setup(safety, word)
  for addr in LOOK_ALIKES:
    for bus in (0, 2):
      assert safety.safety_tx_hook(raw(addr, bus, bytes(8))), (hex(addr), bus)
    assert not safety.safety_tx_hook(raw(addr, 1, bytes(8))), hex(addr)


@pytest.mark.parametrize("word", (82, 83))
def test_radar_disable_requests(safety, word):
  setup(safety, word)
  for dat in (TESTER_PRESENT, EXT_SESSION, COM_CONT_DISABLE):
    assert safety.safety_tx_hook(raw(RADAR_DIAG, 0, dat)), dat.hex()
    assert not safety.safety_tx_hook(raw(RADAR_DIAG, 2, dat)), dat.hex()
  for dat in (COM_CONT_ENABLE, ECU_RESET):
    assert not safety.safety_tx_hook(raw(RADAR_DIAG, 0, dat)), dat.hex()


def test_stock_word_keeps_radar_enabled(safety):
  setup(safety, 80)
  for dat in (EXT_SESSION, COM_CONT_DISABLE):
    assert not safety.safety_tx_hook(raw(RADAR_DIAG, 0, dat))
  assert not safety.safety_tx_hook(raw(0x310, 0, bytes(8)))
  assert safety.safety_fwd_hook(0, 0x18DAF1B0) == 2


@pytest.mark.parametrize("word", (82, 83))
def test_forwarding(safety, word):
  setup(safety, word)
  # the radar's UDS responses stay off the camera bus
  assert safety.safety_fwd_hook(0, 0x18DAF1B0) == -1
  # openpilot replaces the camera's steering and the radar's ACC_CONTROL / relay-checked look-alikes
  assert safety.safety_fwd_hook(2, 0xE4) == -1
  assert safety.safety_fwd_hook(2, 0x33D) == -1
  assert safety.safety_fwd_hook(0, 0x6CD5558) == -1
  assert safety.safety_fwd_hook(0, 0xF31AA5C) == -1
  # everything else is forwarded as stock
  assert safety.safety_fwd_hook(0, 0x310) == 2
  assert safety.safety_fwd_hook(0, 0x296) == 2
  assert safety.safety_fwd_hook(2, 0x30C) == 0


@pytest.mark.parametrize("word", (82, 83))
def test_camera_buttons_cancel_only_without_controls(safety, packer, word):
  setup(safety, word)
  safety.set_controls_allowed(False)
  assert safety.safety_tx_hook(packer.make_can_msg_safety("SCM_BUTTONS", 2, {"CRUISE_BUTTONS": 2}))
  assert not safety.safety_tx_hook(packer.make_can_msg_safety("SCM_BUTTONS", 2, {"CRUISE_BUTTONS": 4}))
  assert not safety.safety_tx_hook(packer.make_can_msg_safety("SCM_BUTTONS", 0, {"CRUISE_BUTTONS": 2}))
  safety.set_controls_allowed(True)
  assert safety.safety_tx_hook(packer.make_can_msg_safety("SCM_BUTTONS", 2, {"CRUISE_BUTTONS": 0, "CRUISE_SETTING": 1}))


@pytest.mark.parametrize("word", (82 | 32, 82 | 4, 82 | 8, 2 | 16 | 64 | 256))
def test_only_exact_words_qualify(safety, packer, word):
  setup(safety, word)
  safety.set_controls_allowed(True)
  assert not safety.safety_tx_hook(acc(packer, NO_GAS, 0))
  assert not safety.safety_tx_hook(raw(RADAR_DIAG, 0, EXT_SESSION))
  assert not safety.safety_tx_hook(raw(0x310, 0, bytes(8)))
