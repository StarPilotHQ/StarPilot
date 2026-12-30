from opendbc.car.gwm.gwmcan import checksum

# Only select the normal bus for diagnostic queries. Firmware still owns identification.
LAYOUT = {(0, 0xA1): 8, (0, 0x13B): 64, (0, 0x147): 64, (0, 0x120): 64, (0, 0x60): 64,
          (2, 0x12B): 64, (2, 0x143): 64, (2, 0x2AB): 64}


def normal_bus_topology(packets):
  seen = set()
  for packet in packets:
    for frame in packet:
      key = frame.src, frame.address
      if key not in LAYOUT:
        continue
      if len(frame.dat) != LAYOUT[key]:
        return False
      if key in ((0, 0xA1), (0, 0x13B)) and checksum(frame.dat[1:8], 0x2D if frame.address == 0xA1 else 0x7F) != frame.dat[0]:
        return False
      seen.add(key)
  return len(seen) == len(LAYOUT)
