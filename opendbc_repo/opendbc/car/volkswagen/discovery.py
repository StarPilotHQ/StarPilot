"""Normal diagnostic wiring evidence for the fixed-selection Mk7 Golf."""
from opendbc.car.volkswagen.mqbcan import volkswagen_mqb_meb_checksum


NORMAL_MQB_LAYOUT = frozenset(((0, 0x9F), (0, 0x12B), (1, 0x86), (1, 0xFD), (1, 0x120)))


def golf_normal_bus_topology(packets):
  counters = {key: set() for key in NORMAL_MQB_LAYOUT}
  for packet in packets:
    for frame in packet:
      key = frame.src, frame.address
      if key not in counters:
        continue
      data = frame.dat
      if len(data) != 8 or volkswagen_mqb_meb_checksum(frame.address, None, data) != data[0]:
        return False
      counters[key].add(data[1] & 0xF)
  return all(len(seen) >= 2 for seen in counters.values())
