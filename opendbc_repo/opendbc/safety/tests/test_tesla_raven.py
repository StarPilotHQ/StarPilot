import pytest
from opendbc.can import CANPacker
from opendbc.car.tesla.teslacan_legacy import ModelSHW1CAN
from opendbc.safety.tests.test_tesla_hw1 import packet, lib


def codec():
  can = ModelSHW1CAN(CANPacker('tesla_raven_party'))
  can.powertrain = CANPacker('tesla_powertrain')
  return can


def init(word):
  assert lib.set_safety_hooks(10, word) == 0
  lib.init_tests()


def tx(frame, bus=0):
  return lib.safety_tx_hook(packet((*frame[:2], bus)))


def test_role_isolation():
  can = codec()
  steer = can.create_steering_control(0, 0, False)
  monitor = can.create_monitor(0)
  cancel = can.create_longitudinal_command(13, 0, 0, 10, False, False)
  drive = can.create_longitudinal_command(4, 1, 0, 10, True, False)
  for word in (8224, 8228, 8229):
    init(word)
    assert not tx(can.create_steering_control(0, 2, True))
    assert not tx(drive)
    for frame in (steer, monitor, cancel):
      assert bool(tx(frame)) == ((word == 8224) == (frame != cancel))
      assert not tx(frame, 1) and not tx(frame, 2)
      assert not tx((frame[0], frame[1][:-1] + bytes([frame[1][-1] ^ 1]), 0))
    lib.set_controls_allowed(True)
    assert bool(tx(drive)) == (word == 8229)
    assert not tx((0x2B9, drive[1], 0))
    assert lib.safety_fwd_hook(2, 0x2BF) == (-1 if word == 8229 else 0)


@pytest.mark.parametrize('word', [8224, 8228, 8229])
def test_brake_and_cruise_on_owner_bus(word):
  init(word)
  bus, cruise, brake = (1, 0x368, 0x20A) if word == 8224 else (0, 0x256, 0x1F8)
  for state in (1, 2):
    assert lib.safety_rx_hook(packet((cruise, bytes([0, state << 4]) + bytes(6), bus)))
  assert lib.get_controls_allowed()
  assert lib.safety_rx_hook(packet((brake, bytes([8]) + bytes(7), bus)))
  assert not lib.get_controls_allowed()


def test_stock_aeb_and_steering_take_priority():
  can = codec()
  init(8229)
  data = bytearray(can.create_longitudinal_command(4, 0, 1, 10, False, False)[1])
  data[2] |= 1
  data[-1] = (187 + sum(data[:-1])) % 256
  assert lib.safety_rx_hook(packet((0x2BF, data, 2)))
  assert lib.safety_fwd_hook(2, 0x2BF) == 0
  assert not tx(can.create_longitudinal_command(13, 0, 0, 10, False, False))
  init(8224)
  assert lib.safety_rx_hook(packet((0x488, bytes([64, 0, 129, 77]), 2)))
  assert lib.safety_fwd_hook(2, 0x488) == 0
  assert not tx(can.create_steering_control(0, 0, False))


def test_accel_limits_and_driver_override():
  init(8229)
  lib.set_controls_allowed(True)
  can = codec()
  drive = can.create_longitudinal_command(4, 2, 0, 10, True, False)
  assert tx(drive)
  data = bytearray(drive[1])
  data[5] += 16
  data[-1] = (187 + sum(data[:-1])) % 256
  assert not tx((0x2BF, data, 0))
  assert lib.safety_rx_hook(packet((0x106, bytes(6) + bytes([1, 0]), 0)))
  assert not tx(drive)
  init(8224)
  lib.set_controls_allowed(True)
  assert lib.safety_rx_hook(packet((0x370, bytes(4) + bytes([224, 0, 32, 0]), 0)))
  assert not lib.get_controls_allowed()


def gateway(counter, drive, *, bus=1, address=0x348, length=8, corrupt=False):
  data = bytearray([int(drive), 0xD3, 1, 0, 0, 0, counter, 0])
  data[7] = ((0x4B + sum(data)) & 0xFF) ^ corrupt
  lib.ignition_can_hook(packet((address, bytes(data[:length]), bus)))
  return lib.get_ignition_can()


def test_raven_ignition_before_safety_selection():
  lib.init_tests()
  assert not gateway(14, False)
  assert gateway(15, True)
  assert gateway(0, True)
  assert gateway(1, False, corrupt=True)
  assert gateway(2, False)
  assert not gateway(3, False)


def test_raven_ignition_rejects_invalid_or_unrelated_frames():
  lib.init_tests()
  assert not gateway(1, False)
  assert not gateway(2, True, bus=0)
  assert not gateway(2, True, bus=2)
  assert not gateway(2, True, length=7)
  assert not gateway(2, True, address=0x349)
  assert not gateway(2, True, corrupt=True)
  assert not gateway(3, True)
  assert not gateway(3, True)
  assert not gateway(5, True)
  assert gateway(6, True)
  assert not gateway(7, False)
