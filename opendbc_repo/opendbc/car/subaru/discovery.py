from opendbc.car.can_definitions import CanData
from opendbc.car.subaru.subarucan import subaru_checksum


# Gen2 angle steering on the main bus, EyeSight ACC on the alternate bus,
# and stock angle commands from the camera. This selects wiring, not identity.
NORMAL_BUS_LAYOUT = frozenset(((0, 0x48), (0, 0x119), (0, 0x11A),
                               (1, 0x221), (1, 0x222), (2, 0x124), (2, 0x321)))


def normal_bus_topology(packets: list[list[CanData]]) -> bool:
  observed = set()
  for packet in packets:
    for address, data, bus in packet:
      key = (bus, address)
      if key in NORMAL_BUS_LAYOUT:
        if len(data) != 8 or data[0] != subaru_checksum(address, None, bytearray(data)):
          return False
        observed.add(key)
  return observed == NORMAL_BUS_LAYOUT
