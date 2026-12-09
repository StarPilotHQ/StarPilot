from opendbc.car.can_definitions import CanData
from opendbc.car.crc import CRC8J1850, mk_crc8_fun
from opendbc.car.rivian.riviancan import rivian_checksum

# Powertrain and camera traffic, including the GEN1 steering-wheel message.
# This selects diagnostic wiring. VIN, firmware and CAN fingerprinting still determine identity.
NORMAL_BUS0_LAYOUT = {
  (0, 0x150): (7, 0x9A),
  (0, 0x380): (5, 0x1E),
  (0, 0x321): (7, None),
  (2, 0x100): (8, 0x5F),
  (2, 0x120): (8, None),
}
crc8 = mk_crc8_fun(CRC8J1850)


def normal_bus0_topology(packets: list[list[CanData]]) -> bool:
  observed = set()
  for packet in packets:
    for address, data, bus in packet:
      key = (bus, address)
      if key in NORMAL_BUS0_LAYOUT:
        length, crc_xor = NORMAL_BUS0_LAYOUT[key]
        if len(data) != length:
          return False
        checksum = rivian_checksum(address, None, data) if crc_xor is None else crc8(data[1:]) ^ crc_xor
        if data[0] != checksum:
          return False
        observed.add(key)
  return observed == NORMAL_BUS0_LAYOUT.keys()
