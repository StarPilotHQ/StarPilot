"""Accord 11G (Bosch CAN FD, MVL) openpilot longitudinal: exact words 82/83, and 114/115 with Always On Lateral
(alternative experience 32), debug builds only."""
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


# 114/115: the same profile with Always On Lateral, only under alternative experience 32
WORDS = (82, 83, 114, 115)


def setup(safety, word, experience=None):
  safety.set_alternative_experience(experience if experience is not None else (32 if word & 32 else 0))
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
  assert safety.safety_tx_hook(acc(packer, 1000, 2.0))
  assert not safety.safety_tx_hook(acc(packer, 1000, 2.01))  # the controller's own 2.0 m/s^2 cap, not 3.5
  assert not safety.safety_tx_hook(acc(packer, 1000, 3.5))
  assert not safety.safety_tx_hook(acc(packer, 2500, 0))
  assert not safety.safety_tx_hook(acc(packer, NO_GAS, -4.0))
  assert not safety.safety_tx_hook(acc(packer, NO_GAS, -1.0, AEB_BRAKING=1))
  # only on the powertrain bus
  assert not safety.safety_tx_hook(acc(packer, NO_GAS, 0, bus=2))


@pytest.mark.parametrize("word", (114, 115))
def test_acc_control_limits_with_always_on_lateral(word):
  # With Always On Lateral the longitudinal axis also needs the stock AOL module's sources (EPS, gear, main) and a
  # current host request, so engage through the real message stream rather than set_controls_allowed
  from opendbc.safety.tests.test_honda_stock_aol import CASES, TestHondaStockAol
  case = TestHondaStockAol()
  try:
    case.configure(next(row for row in CASES if row[2] == word))
    case.stream()
    case.normal_engage()
    case.safety.aol_set_host_request(3)
    assert case.safety.get_controls_allowed() and case.safety.aol_get_permission_mask() == 3
    tx = case.safety.safety_tx_hook
    assert tx(case.packet("ACC_CONTROL", {"GAS_COMMAND": 1000, "ACCEL_COMMAND": 0}, 0))
    assert tx(case.packet("ACC_CONTROL", {"GAS_COMMAND": NO_GAS, "ACCEL_COMMAND": -3.0}, 0))
    assert tx(case.packet("ACC_CONTROL", {"GAS_COMMAND": 1000, "ACCEL_COMMAND": 2.0}, 0))
    assert not tx(case.packet("ACC_CONTROL", {"GAS_COMMAND": 1000, "ACCEL_COMMAND": 2.01}, 0))
    assert not tx(case.packet("ACC_CONTROL", {"GAS_COMMAND": 2500, "ACCEL_COMMAND": 0}, 0))
    assert not tx(case.packet("ACC_CONTROL", {"GAS_COMMAND": NO_GAS, "ACCEL_COMMAND": -4.0}, 0))
    assert not tx(case.packet("ACC_CONTROL", {"GAS_COMMAND": NO_GAS, "ACCEL_COMMAND": 0}, 2))
    # the brake ends longitudinal: lateral stays, gas does not
    case.press_brake()
    assert case.safety.aol_get_permission_mask() == 1
    assert not tx(case.packet("ACC_CONTROL", {"GAS_COMMAND": 500, "ACCEL_COMMAND": 0}, 0))
    assert tx(case.packet("ACC_CONTROL", {"GAS_COMMAND": NO_GAS, "ACCEL_COMMAND": 0}, 0))
  finally:
    case.tearDown()


@pytest.mark.parametrize("word", (2, 3))
def test_classic_bosch_long_keeps_3_5(safety, packer, word):
  # the 2.0 m/s^2 cap is the Accord 11G alpha long's only: classic Bosch long (ACC_CONTROL on bus 1) keeps 3.5
  setup(safety, word, 0)
  safety.set_controls_allowed(True)
  assert safety.safety_tx_hook(acc(packer, 1000, 3.5, bus=1))
  assert not safety.safety_tx_hook(acc(packer, 1000, 3.51, bus=1))


@pytest.mark.parametrize("word", WORDS)
def test_radar_look_alikes_on_both_buses(safety, word):
  setup(safety, word)
  for addr in LOOK_ALIKES:
    for bus in (0, 2):
      assert safety.safety_tx_hook(raw(addr, bus, bytes(8))), (hex(addr), bus)
    assert not safety.safety_tx_hook(raw(addr, 1, bytes(8))), hex(addr)


@pytest.mark.parametrize("word", WORDS)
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


@pytest.mark.parametrize("word", WORDS)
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


@pytest.mark.parametrize("word", WORDS)
def test_camera_buttons_cancel_only_without_controls(safety, packer, word):
  setup(safety, word)
  safety.set_controls_allowed(False)
  assert safety.safety_tx_hook(packer.make_can_msg_safety("SCM_BUTTONS", 2, {"CRUISE_BUTTONS": 2}))
  assert not safety.safety_tx_hook(packer.make_can_msg_safety("SCM_BUTTONS", 2, {"CRUISE_BUTTONS": 4}))
  assert not safety.safety_tx_hook(packer.make_can_msg_safety("SCM_BUTTONS", 0, {"CRUISE_BUTTONS": 2}))
  safety.set_controls_allowed(True)
  assert safety.safety_tx_hook(packer.make_can_msg_safety("SCM_BUTTONS", 2, {"CRUISE_BUTTONS": 0, "CRUISE_SETTING": 1}))


@pytest.mark.parametrize("word,experience", ((82 | 32, 0), (83 | 32, 0), (114, 1), (114, 33), (82 | 4, 0), (82 | 8, 0),
                                             (2 | 16 | 64 | 256, 0), (114 | 4, 32), (114 | 128, 32)))
def test_only_exact_words_qualify(safety, packer, word, experience):
  setup(safety, word, experience)
  safety.set_controls_allowed(True)
  assert not safety.safety_tx_hook(acc(packer, NO_GAS, 0))
  assert not safety.safety_tx_hook(raw(RADAR_DIAG, 0, EXT_SESSION))
  assert not safety.safety_tx_hook(raw(0x310, 0, bytes(8)))
