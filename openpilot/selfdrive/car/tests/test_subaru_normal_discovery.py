from unittest.mock import patch

import pytest

from opendbc.car import car_helpers, structs
from opendbc.car.can_definitions import CanData
from opendbc.car.subaru.discovery import NORMAL_BUS_LAYOUT, normal_bus_topology
from opendbc.car.subaru.values import CAR
from openpilot.selfdrive.car.tests.test_registered_ford_discovery import FordEcus


class SubaruEcus(FordEcus):
  def send(self, frames):
    self.sent.extend(frames)
    for address, data, bus in frames:
      if data[0] >> 4 == 3:
        self.queued.extend(self.pending.pop((address, bus), []))
      elif data[0] >> 4 == 0:
        request = bytes(data[1:1 + data[0]])
        if (address, bus) not in self.versions:
          continue
        if request == b'\x3e\x00':
          self.reply(address, b'\x7e\x00', bus=bus)
        elif request == b'\x22\xf1\x82':
          self.reply(address, b'\x62\xf1\x82' + self.versions[address, bus], bus=bus)


def background():
  return [CanData(address, bytes([(address + (address >> 8)) & 255]) + bytes(7), bus)
          for bus, address in sorted(NORMAL_BUS_LAYOUT)]


@pytest.mark.parametrize('bad', ('missing', 'wrong_bus', 'checksum', 'short'))
def test_subaru_normal_bus_signature_requires_all_valid_witnesses(bad):
  frames = background()
  assert normal_bus_topology([frames])
  address, data, bus = frames.pop()
  if bad != 'missing':
    frames.append(CanData(address, data[1:] if bad == 'short' else
                          bytes([data[0] ^ 1]) + data[1:] if bad == 'checksum' else data,
                          0 if bad == 'wrong_bus' else bus))
  assert not normal_bus_topology([frames])


@pytest.mark.parametrize('engine', ('0422657007', 'ffffffff'))
def test_subaru_impreza_identifies_on_normal_can_with_real_firmware_query(engine):
  ecu = SubaruEcus(firmware={(0x787, 0): bytes.fromhex('1d210800460000000000'),
                            (0x7b0, 1): bytes.fromhex('a220240705'), (0x7a2, 1): bytes.fromhex(engine)},
                  background=background())
  with patch.object(car_helpers.time, 'monotonic', side_effect=lambda: ecu.clock), patch.object(car_helpers.time, 'sleep', side_effect=ecu.sleep):
    ci = car_helpers.get_car(ecu.recv, ecu.send, ecu.mux, False, True)
  assert ecu.mux_calls and not any(ecu.mux_calls)
  if engine == 'ffffffff':
    assert ci.CP.dashcamOnly
    return
  assert ci.CP.carFingerprint == CAR.SUBARU_IMPREZA_2025 and not ci.CP.fuzzyFingerprint
  assert ci.CP.fingerprintSource == structs.CarParams.FingerprintSource.fw
  assert ci.CP.pcmCruise and not ci.CP.alphaLongitudinalAvailable and not ci.CP.dashcamOnly
  assert any(data[0] >> 4 == 3 and address == 0x787 and bus == 0 for address, data, bus in ecu.sent)
