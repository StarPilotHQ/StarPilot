from opendbc.car.can_definitions import CanData
from opendbc.car.hyundai.hyundaicanfd import create_fca_warning_light, hkg_can_fd_checksum

ECAN_FRAMES = {
  0x161: (5, "0000000000c0fff0c003000040000000000000000000ff000000000000"),
  0x162: (5, "2600000000c0ff00000000000000000000000000000000000000000000"),
  0x1DA: (100, "2200110000000000000000000000000000000000000000000000000000"),
  0x1EA: (5, "080000000000000000000000ff000000000000000000000000000f0f00"),
  0x200: (5, "08402c0000"),
  0x345: (20, "1500560000"),
  0x38C: (20, "f79f000000000000000000000000000000000000000000000000000000"),
}
HYBRID_ECAN_FRAMES = ECAN_FRAMES | {
  0x161: (5, "c000000000c0fff0c003000040000000000000000000ff000000000000"),
  0x162: (5, "2700000000c0ff00000000000000000000000000000000000000000000"),
  0x1DA: (100, "2200410000000000000000000000000000000000000000000000000000"),
  0x200: (5, "1480190000"),
}
CORNER_PARKED = "00000000000000220300000080"
CORNER_DRIVE = "00000000000000220200000080"
PARKED_ACAN_FRAMES = {
  0x100: (1, "00fdffe8ff00000000873b000000ffff0008000000"),
  0x500: (20, "00000000000000000000000000"),
}
HYBRID_PARKED_ACAN_FRAMES = PARKED_ACAN_FRAMES | {
  0x100: (1, "00ffff3c00000000005202000000ffff0008000000"),
}


def _frame(address, body, counter, bus):
  data = bytearray(3) + bytearray.fromhex(body)
  data[2] = counter & 0xFF
  data[:2] = hkg_can_fd_checksum(address, None, data).to_bytes(2, "little")
  return CanData(address, bytes(data), bus)


def create_carnival_adrv_messages(packer, CAN, frame, *, parked, drive_gear, hybrid=False):
  ret = create_fca_warning_light(packer, CAN, frame)
  for address, (period, body) in (HYBRID_ECAN_FRAMES if hybrid else ECAN_FRAMES).items():
    if frame % period == 0:
      ret.append(_frame(address, body, frame // period, CAN.ECAN))
  if frame % 5 == 0:
    ret.append(_frame(0x1E5, CORNER_DRIVE if drive_gear else CORNER_PARKED, frame // 5, CAN.ECAN))
  if parked:
    for address, (period, body) in (HYBRID_PARKED_ACAN_FRAMES if hybrid else PARKED_ACAN_FRAMES).items():
      if frame % period == 0:
        ret.extend(_frame(address, body, frame // period, bus) for bus in (CAN.ACAN, CAN.CAM))
  return ret
