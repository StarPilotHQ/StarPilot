from opendbc.car import structs
from opendbc.car.can_definitions import CanData
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.values import CAR


def supported(cp):
  return (cp.carFingerprint == CAR.KIA_NIRO_EV_2ND_GEN and cp.flags == 0x2a01 and
          cp.openpilotLongitudinalControl and cp.deprecated.enableBsm and len(cp.safetyConfigs) == 1 and
          any(fw.ecu == structs.CarParams.Ecu.adas and fw.address == 0x730 and fw.bus == 1 and
              bytes(fw.fwVersion) == b'\xf1\x00SG2 ADRV 1.00 1.05 220609' for fw in cp.carFw))


def frame(counter, side_bits):
  data = bytearray.fromhex("000000020000008802000000000000000000000000000000")
  data[2] = counter
  data[16] = int(bool(side_bits & 0x10)) | (4 if side_bits & 0x08 else 0)
  data[:2] = hkg_can_fd_checksum(0x1BA, None, data).to_bytes(2, 'little')
  return CanData(0x1BA, bytes(data), 1)
