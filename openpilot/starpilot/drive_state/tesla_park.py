"""Park-only automatic use of the drive-state resolver."""

import time

from openpilot.starpilot.drive_state.resolver import Mode
from openpilot.starpilot.parked_evidence import PANDA_TTL_NS
from openpilot.starpilot.power.offroad_preferences import read_saved

PARAM = "TeslaParkOffroad"
PLATFORMS = frozenset(("TESLA_MODEL_3", "TESLA_MODEL_Y", "TESLA_MODEL_X"))
PARK_HOLD_NS = 3_000_000_000
WAKE_GEARS = (2, 4)
IDLE_AUTOPARK = (0, 1, 6, 8)


def supported(cp):
  return cp is not None and cp.brand == "tesla" and cp.carFingerprint in PLATFORMS and not cp.notCar


class TeslaParkOffroad:
  def __init__(self, params):
    self.params = params
    self.enabled = False
    self.generic_enabled = False
    self.parked_cp = self.reader = None
    self.deadline = 0
    self.wait_for_shift = False
    self.messages = None
    self.can = None
    self.park_since = None
    self.ignition_off_since = None
    self.wake_gear = None
    self.wake_gear_since = 0
    self.gear_counter = None
    self.gear_streak = 0
    self.autopark = None
    self.autopark_stamp = 0

  def refresh_preference(self):
    self.enabled = self.params.get_bool(PARAM)
    self.generic_enabled = read_saved(self.params).policy.offroad_in_park

  def _reset(self):
    if self.reader is not None:
      self.reader.close()
    self.reader = self.parked_cp = None
    self.park_since = self.ignition_off_since = None
    self.can = None
    self.wake_gear = self.gear_counter = None
    self.wake_gear_since = 0
    self.gear_streak = 0
    self.autopark = None
    self.autopark_stamp = 0

  def _entry_ready(self):
    from fastcapnp.lib.capnp import KjException
    from openpilot.cereal import messaging
    from opendbc.car.structs import car

    if self.messages is None:
      self.messages = messaging.SubMaster(['carState', 'selfdriveState', 'carControl'])
    sm = self.messages
    sm.update(0)
    now = time.monotonic_ns()
    if not (sm.all_alive() and sm.all_valid()) or any(not 0 <= now - sm.logMonoTime[name] <= PANDA_TTL_NS for name in sm.services):
      return False
    cs, sd, cc = sm['carState'], sm['selfdriveState'], sm['carControl']
    if cs.canValid and not cs.canTimeout and str(cs.gearShifter) in ('drive', 'reverse', 'neutral'):
      self.wait_for_shift = False
    if (not cs.canValid or cs.canTimeout or not cs.standstill or cs.gearShifter != car.CarState.GearShifter.park or
        sd.enabled or sd.active or cc.enabled or cc.latActive or cc.longActive):
      return False
    if self.wait_for_shift:
      return False
    if self.generic_enabled:
      from openpilot.starpilot.parked_vehicle import stationary
      if not stationary(cs):
        return False
    if self.park_since is not None and now - self.park_since < PARK_HOLD_NS:
      return True
    try:
      raw = self.params.get("CarParams")
      if raw and len(raw) < 1024 * 1024:
        with car.CarParams.from_bytes(raw) as cp:
          if cp.brand == 'tesla':
            return self.enabled and supported(cp)
          if self.generic_enabled and not cp.notCar:
            from opendbc.car.values import PLATFORMS as vehicles
            if cp.carFingerprint in vehicles:
              if self.park_since is not None:
                self.parked_cp = cp.as_builder().as_reader()
              return True
    except (KjException, OSError, RuntimeError, ValueError):
      return False
    return False

  def _still_parked(self, now, started, pandas):
    # Wait for normal shutdown before decoding CAN. Never latch on a missing signal.
    if started or not pandas or any(str(p.safetyModel) != "noOutput" or p.controlsAllowed for p in pandas):
      return self.reader is None and now < self.deadline
    try:
      from openpilot.starpilot.parked_vehicle import ParkedVehicleReader, MAX_AGE_NS
      if self.reader is None:
        self.reader = ParkedVehicleReader(self.parked_cp, monitor_park=True)
        self.deadline = now + 1_000_000_000
      self.reader.poll()
      sample = self.reader.sample
      if sample is None:
        state = self.reader.state.out
        return now < self.deadline and not (state.canValid and str(state.gearShifter) not in ('unknown', 'park'))
      self.deadline = 0
      return 0 <= time.clock_gettime_ns(time.CLOCK_BOOTTIME) - sample.source_boot_ns <= MAX_AGE_NS
    except Exception:
      from openpilot.common.swaglog import cloudlog
      cloudlog.exception("Park monitoring unavailable; returning to automatic drive state")
      return False

  def _wake_ready(self):
    from openpilot.cereal import messaging

    # Card is stopped by the normal offroad transition. Use the live Tesla Party bus until it returns.
    now = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    gear_stamp = 0
    for _ in range(24):
      msg = messaging.recv_one_or_none(self.can)
      if msg is None:
        break
      now = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
      if not msg.valid or not 0 <= now - msg.logMonoTime <= PANDA_TTL_NS:
        continue
      for f in msg.can:
        addr, data = f.address, f.dat
        if f.src != 0 or addr not in (0x118, 0x286) or len(data) != 8:
          continue
        if ((addr & 255) + (addr >> 8) + sum(data[1:])) & 255 != data[0]:
          continue
        if addr == 0x118:
          gear, counter = data[2] >> 5, data[1] & 15
          sequential = self.gear_counter is not None and counter == (self.gear_counter + 1) % 16
          self.gear_streak = min(self.gear_streak + 1, 2) if gear == self.wake_gear and sequential else 1
          if gear != self.wake_gear:
            self.wake_gear_since = msg.logMonoTime
          self.wake_gear, self.gear_counter = gear, counter
          gear_stamp = msg.logMonoTime
        else:
          self.autopark = (data[3] >> 1) & 15
          self.autopark_stamp = msg.logMonoTime
    return (gear_stamp > 0 and self.wake_gear in WAKE_GEARS and self.gear_streak == 2 and
            now - gear_stamp <= PANDA_TTL_NS and self.wake_gear_since <= self.autopark_stamp <= now <= self.autopark_stamp + PANDA_TTL_NS and
            self.autopark in IDLE_AUTOPARK)

  def effective_mode(self, mode, *, started, ignition, panda_current, pandas):
    if not self.generic_enabled or (panda_current and not ignition):
      self.wait_for_shift = False
    if not (self.enabled or self.generic_enabled) or mode != Mode.AUTO:
      self._reset()
      self.messages = None
      return mode
    now = time.monotonic_ns()
    if self.parked_cp is not None:
      if self.generic_enabled and ignition and panda_current and self._still_parked(now, started, pandas):
        return Mode.OFFROAD
      self.wait_for_shift = ignition and self.generic_enabled
      self._reset()
      return mode
    if self.can is not None:
      if not self.enabled:
        self._reset()
        return mode
      if panda_current and ignition:
        self.ignition_off_since = None
        if self._wake_ready() and pandas and all(str(p.safetyModel) == "noOutput" and not p.controlsAllowed for p in pandas):
          self._reset()
          return mode
      elif panda_current:
        if self.ignition_off_since is None:
          self.ignition_off_since = now
        elif now - self.ignition_off_since >= 5_000_000_000:
          self._reset()
          return mode
      return Mode.OFFROAD
    if not (started and ignition and panda_current and self._entry_ready()):
      self.park_since = None
    elif self.park_since is None:
      self.park_since = now
    elif now - self.park_since >= PARK_HOLD_NS:
      if self.parked_cp is not None:
        self.deadline = now + PARK_HOLD_NS
      else:
        from openpilot.cereal import messaging
        self.can = messaging.sub_sock('can')
      self.messages = None
      return Mode.OFFROAD
    return mode
