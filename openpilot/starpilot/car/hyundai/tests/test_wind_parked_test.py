import pytest

from opendbc.car.can_definitions import CanData
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.ioniq6_handoff import TimestampedCanPacket
from openpilot.starpilot.car.hyundai.wind_parked_test import probe


def packet(address, length, counter, set_bytes):
  data = bytearray(length)
  data[2] = counter
  for index, value in set_bytes.items():
    data[index] = value
  data[:2] = hkg_can_fd_checksum(address, None, data).to_bytes(2, 'little')
  return CanData(address, bytes(data), 1)


@pytest.mark.parametrize('case', ('accepted', 'settling', 'overlap', 'moving', 'reverse', 'ready', 'no_admission', 'rejected', 'restore_failure'))
def test_parked_handoff_attempt(case):
  now = 1_000_000_000
  counter = 0
  commands = []
  output = []
  quiet = False

  def receive(wait_for_one=False):
    nonlocal now, counter
    now += 10_000_000
    counter = (counter + 1) % 256
    frames = [packet(0x35, 32, counter, {3: 64 if case == 'ready' else 0, 24: 7 if case == 'reverse' else 0}),
              packet(0xa0, 24, counter, {8: int(case == 'moving' or case == 'settling' and now < 2_700_000_000)})]
    if not quiet or case == 'overlap':
      frames.append(packet(0x1a0, 32, counter, {8: 0x40}))
    return [TimestampedCanPacket(frames, now - 1000)]

  def exchange(recv, send, request, response, *, ecan_bus):
    nonlocal quiet
    assert ecan_bus == 1
    if case == "settling":
      assert now >= 2_700_000_000
    send([CanData(0x730, bytes([len(request)]) + request.ljust(7, b'\x00'), 1)])
    commands.append(request)
    if request == b'\x28\x01\x01':
      quiet = case != 'rejected'
      return quiet
    if request == b'\x28\x00\x01':
      if case == 'restore_failure':
        return False
      quiet = False
    return True

  outcome = probe(receive, output.extend, lambda: case != 'no_admission',
                  clock=lambda: now, exchange=exchange, sleep=lambda _: None)
  if case in ('moving', 'reverse', 'ready', 'no_admission'):
    assert output == []
    assert outcome['phase'] == 'noParkedBaseline'
    return
  assert commands == [b'\x10\x03', b'\x28\x01\x01', b'\x28\x00\x01', b'\x10\x01']
  assert all(frame.address == 0x730 and frame.src == 1 for frame in output)
  assert outcome['accepted'] == (case != 'rejected')
  assert outcome['quiet'] == (case in ('accepted', 'settling', 'restore_failure'))
  assert outcome['restored'] == outcome['resumed'] == (case != 'restore_failure')
