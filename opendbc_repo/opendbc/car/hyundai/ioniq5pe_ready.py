from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.torque_ev_scc import clock_boot_ns


class PEReadySource:
  address = 0x35
  length = 32

  @staticmethod
  def blocked(data):
    return bool(data[3] & 0x40)

  def __init__(self):
    self.observation = None
    self.last_stamp = 0
    self.last_counter = None

  def observe(self, packets):
    now = clock_boot_ns()
    if now <= 0:
      self.observation = None
      return
    self.update(packets, now)

  def update(self, packets, now_boot_ns):
    for stamp, frames in packets:
      # One CAN event can contain consecutive frames with the same producer
      # time. Qualify its timestamp once; replaying that event still fails.
      packet_current = type(stamp) is int and self.last_stamp < stamp <= now_boot_ns
      for address, data, bus in frames:
        if address != self.address or bus != 1:
          continue
        if not packet_current or len(data) != self.length:
          self.observation = None
          continue
        self.last_stamp = stamp
        if int.from_bytes(data[:2], 'little') != hkg_can_fd_checksum(address, None, bytearray(data)):
          self.observation = None
          continue
        counter = data[2]
        advancing = self.last_counter is not None and counter == (self.last_counter + 1) % 256
        self.last_counter = counter
        self.observation = (stamp, self.blocked(data)) if advancing else None

  def current(self, now_boot_ns, floor_ns, max_age_ns):
    if self.observation is None:
      return None
    stamp, ready = self.observation
    if not floor_ns < stamp <= now_boot_ns or now_boot_ns - stamp > max_age_ns:
      return None
    return ready


class WindCruiseAvailability(PEReadySource):
  address = 0x175
  length = 24

  @staticmethod
  def blocked(data):
    return bool(data[8] & 0x0C)  # TCS.ACCEnable is nonzero when factory cruise is unavailable.


class WindReadySource(PEReadySource):
  def __init__(self):
    super().__init__()
    self.cruise = WindCruiseAvailability()
    self.parked = False
    self.reason = "ready_state_unverified"

  def update(self, packets, now_boot_ns):
    super().update(packets, now_boot_ns)
    for _, frames in packets:
      for address, data, bus in frames:
        if address == self.address and bus == 1:
          self.parked = len(data) == self.length and data[24] & 7 == 0
    self.cruise.update(packets, now_boot_ns)

  def current(self, now_boot_ns, floor_ns, max_age_ns):
    ready = super().current(now_boot_ns, floor_ns, max_age_ns)
    if ready is None:
      self.reason = "ready_state_unverified"
      return None
    if ready:
      self.reason = "vehicle_already_ready"
      return True
    cruise_blocked = self.cruise.current(now_boot_ns, floor_ns, min(max_age_ns, 60_000_000))
    if cruise_blocked is None:
      self.reason = "cruise_state_unverified"
      return None
    if cruise_blocked:
      self.reason = "factory_cruise_unavailable"
      return None
    self.reason = "pre_ready_cruise_available"
    return False
