import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.honda.clarity_brake import BRAKE_MAX, COMMAND_V, DECEL_BP, brake_command
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.tests.test_nidec_interceptor import source_frames
from opendbc.car.honda.values import CAR, DBC


def test_command_follows_the_measured_curve():
  for decel, command in zip(DECEL_BP, COMMAND_V, strict=True):
    assert brake_command(decel / 4.8, 10.0) == pytest.approx(command, abs=1)
  values = [brake_command(f / 200, 10.0) for f in range(201)]
  assert values == sorted(values)
  assert values[-1] == BRAKE_MAX == 320


def test_low_speed_never_brakes_less_than_the_linear_command():
  for fraction in (0.05, 0.1, 0.2, 0.33, 0.5):
    assert brake_command(fraction, 0.0) >= int(fraction * 256)
  assert brake_command(0.1, 3.0) == brake_command(0.1, 30.0)


@pytest.mark.parametrize("pedal", [False, True])
@pytest.mark.parametrize("identity, field, low, high", [(CAR.HONDA_CLARITY, 6, 310, 320), (CAR.HONDA_CIVIC, 0, 200, 205)])
def test_full_braking_on_the_real_controller(identity, field, low, high, pedal):
  fp = gen_empty_fingerprint()
  fp[0].update({0x184: 8, 0x1A3: 8})
  if pedal:
    fp[0][0x201] = 6
  cp = CarInterface.get_params(identity, fp, [], False, False, False)
  ci = CarInterface(cp)
  packer = CANPacker(DBC[identity][Bus.pt])
  for tick in range(50):
    ci.update([(1_000_000_000 + tick * 10_000_000, source_frames(cp, packer, tick, sensor=pedal))])
  command = structs.CarControl(enabled=True, longActive=True)
  command.actuators.accel = -4.0
  sent = []
  for tick in range(200):
    _, frames = ci.apply(command.as_reader(), 1_500_000_000 + tick * 10_000_000)
    sent += [int.from_bytes(data[field:field + 2], "big") >> 6 for addr, data, _ in frames if addr == 0x1FA]
  assert low <= max(sent) <= high


def test_stopping_keeps_adding_brake():
  assert CarInterface.get_non_essential_params(CAR.HONDA_CLARITY).stopAccel == -2.0
