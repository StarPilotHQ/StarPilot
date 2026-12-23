"""Volt CC Pedal output calibration and channel order."""
import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, structs
from opendbc.car.gm import gmcan
from opendbc.car.gm.interface import CarInterface
from opendbc.car.gm.tests.test_cc_gateway_stock import pt_frames
from opendbc.car.gm.tests.test_volt_transitions import volt_cc_pedal_params
from opendbc.car.gm.values import DBC


def tracks(data):
  return int.from_bytes(data[:2], 'big'), int.from_bytes(data[2:4], 'big')


# Two requests from one 2017 Volt drive. The Bolt-order bytes were on the bus before the ECM fault.
@pytest.mark.parametrize('bolt_order, volt_order', (((663, 333), (373, 716)), ((1079, 541), (561, 1149))))
def test_recorded_requests_use_volt_output_calibration(bolt_order, volt_order):
  fraction = (bolt_order[0] * .125677 - 75.909) / 255.
  packer = CANPacker('gm_global_a_powertrain_generated')
  assert tracks(gmcan.create_pedal_command(packer, fraction, 1)[1]) == bolt_order
  assert tracks(gmcan.create_volt_cc_pedal_command(fraction, 1)[1]) == volt_order


def test_volt_frame_layout_matches_shared_pedal_message():
  packer = CANPacker('gm_global_a_powertrain_generated')
  for idx in range(4):
    assert gmcan.create_volt_cc_pedal_command(0., idx) == gmcan.create_pedal_command(packer, 0., idx)
    address, data, bus = gmcan.create_volt_cc_pedal_command(1., idx)
    assert (address, bus, len(data)) == (0x200, 0, 6)
    assert tracks(data) == (1264, 2765)
    assert data[4] == 0x80 | idx and data[5] == gmcan.pedal_crc(data)


@pytest.mark.parametrize('sensor_tracks, commands_gas', (((308, 604), True), ((604, 308), False), ((400, 400), False)))
def test_controller_requires_volt_sensor_order(sensor_tracks, commands_gas):
  cp = volt_cc_pedal_params(be=True, removed=True, radar=False)
  ci = CarInterface(cp)
  ci.CC.camera_pedal_input = type('Ready', (), {'update': lambda self, now: True})()
  packer = CANPacker(DBC[cp.carFingerprint][Bus.pt])
  control = structs.CarControl(enabled=True, longActive=True)
  control.actuators.accel = .5
  sent = []
  for tick in range(64):
    now = 1_000_000_000 + tick * 10_000_000
    frames = [frame for frame in pt_frames(packer, counter=tick % 4, acc_cruise=6) if frame[0] not in (0xBE, 0xF1)]
    frames += [packer.make_can_msg('ECMAcceleratorPos', 0, {}),
               packer.make_can_msg('ECMCruiseControl', 0, {'CruiseActive': 1, 'CruiseSetSpeed': 80}),
               packer.make_can_msg('EBCMRegenPaddle', 0, {})]
    if tick % 2 == 0:
      sensor = bytearray(sensor_tracks[0].to_bytes(2, 'big') + sensor_tracks[1].to_bytes(2, 'big') + bytes(2))
      sensor[4] = tick // 2 % 16
      sensor[5] = gmcan.pedal_crc(sensor)
      frames.append((0x201, bytes(sensor), 0))
    ci.update([(now, frames)])
    _, messages = ci.apply(control.as_reader(), now)
    sent += [data for address, data, _ in messages if address == 0x200]
  assert sent
  active = [data for data in sent if data[4] & 0x80]
  assert bool(active) == commands_gas
  assert all(tracks(data)[0] < tracks(data)[1] for data in active)
