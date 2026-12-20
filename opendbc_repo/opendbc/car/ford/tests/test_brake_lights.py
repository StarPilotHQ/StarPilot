import pytest

from opendbc.car import Bus, structs
from opendbc.car.brake_lights import BrakeLightReader
from opendbc.car.ford.carstate import CarState
from opendbc.car.ford.values import CAR


@pytest.mark.parametrize("identity", list(CAR))
@pytest.mark.parametrize("transmission", ["automatic", "manual"])
def test_bcm_stop_lamp_status(identity, transmission):
  cp = structs.CarParams(brand="ford", carFingerprint=str(identity), flags=int(identity.config.flags),
                         transmissionType=transmission, safetyConfigs=[{}])
  parsers = CarState.get_can_parsers(cp)
  pt = parsers[Bus.pt]
  assert (0x3C3 in pt.addresses) == (transmission == "manual")
  if transmission == "manual":
    assert not pt.message_states[0x3C3].require_exact_size
  reader = BrakeLightReader.for_parsers(parsers)
  assert reader is not None
  assert reader.parser is not pt

  def sample(ms, address, second_byte, bus=0):
    return reader.update([(1_000_000_000 + ms * 1_000_000, [(address, bytes([0, second_byte]) + bytes(6), bus)])])

  assert sample(0, 0x3C3, 1, bus=2) is None
  assert reader.update([(1_050_000_000, [(0x3C3, bytes([0, 1]), 0)])]) is None
  assert sample(100, 0x3C3, 0xfe) is False
  assert sample(200, 0x3C3, 1) is True
  assert sample(300, 0x76, 0) is True  # A separate brake request cannot clear the lamp.
  # Steady 1 Hz status with a short off/on transition between periodic frames.
  assert sample(1190, 0x76, 0) is True
  assert sample(1192, 0x3C3, 1) is True
  assert sample(1411, 0x3C3, 0) is False
  assert sample(1601, 0x3C3, 1) is True
  assert sample(2590, 0x76, 0) is True
  assert sample(3102, 0x76, 0) is None
  assert sample(3200, 0x3C3, 0) is False
