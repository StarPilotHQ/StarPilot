from dataclasses import dataclass

from opendbc.car.hyundai.hyundaicanfd import CanBus, hkg_can_fd_checksum
from opendbc.car.hyundai.values import HyundaiFlags

# notes: SunnyPilot wire protocol by Haibin Wen and DevTekVE, opendbc eb59c0e0.
HEARTBEAT_ADDRESS = 0x1258
HEARTBEAT_SIZE = 64
INTERCEPTOR_MODE = 5
INTERCEPTOR_VERSION = 1


def interceptor_bus(cp, fingerprint):
  if cp.brand != 'hyundai' or not cp.flags & HyundaiFlags.CANFD or not cp.flags & HyundaiFlags.CANFD_LKA_STEER_MSG:
    return None
  bus = CanBus(cp).ACAN
  return bus if fingerprint.get(bus, {}).get(HEARTBEAT_ADDRESS) == HEARTBEAT_SIZE else None


@dataclass(frozen=True)
class InterceptorHeartbeat:
  counter: int
  mode: int
  version: int
  features: int

  @property
  def protocol_active(self) -> bool:
    return self.mode == INTERCEPTOR_MODE and self.version == INTERCEPTOR_VERSION


def decode_heartbeat(address, data, bus, expected_bus):
  if expected_bus is None or address != HEARTBEAT_ADDRESS or bus != expected_bus or len(data) != HEARTBEAT_SIZE:
    return None
  if int.from_bytes(data[:2], 'little') != hkg_can_fd_checksum(address, None, bytearray(data)):
    return None
  return InterceptorHeartbeat(data[2], int.from_bytes(data[3:5], 'big'), int.from_bytes(data[5:7], 'big'), data[60] & 0x7F)


class InterceptorProbe:
  def __init__(self, bus):
    self.bus = bus
    self.deadline_ns = None
    self.previous = None

  def observe(self, can_list, now_ns):
    if self.deadline_ns is None:
      self.deadline_ns = now_ns + 3_000_000_000
    if now_ns >= self.deadline_ns:
      return None
    for stamp, frames in can_list:
      for address, data, bus in frames:
        current = decode_heartbeat(address, data, bus, self.bus)
        if current is None:
          continue
        previous = self.previous
        self.previous = (stamp, current)
        if previous is None:
          continue
        last_stamp, last = previous
        if (0 < stamp - last_stamp <= 1_000_000_000 and 0 < (current.counter - last.counter) % 256 < 128 and
            (current.mode, current.version) == (last.mode, last.version)):
          return current
    return None
