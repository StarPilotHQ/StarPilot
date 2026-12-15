"""Park-only automatic use of the drive-state resolver on supported Teslas."""

import time

from openpilot.starpilot.drive_state.resolver import Mode
from openpilot.starpilot.parked_evidence import PANDA_TTL_NS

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

  def _reset(self):
    self.park_since = self.ignition_off_since = None
    self.can = None
    self.wake_gear = self.gear_counter = None
    self.wake_gear_since = 0
    self.gear_streak = 0
    self.autopark = None
    self.autopark_stamp = 0

  def _entry_ready(self):
    from capnp.lib.capnp import KjException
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
    if (not cs.canValid or cs.canTimeout or not cs.standstill or cs.gearShifter != car.CarState.GearShifter.park or
        sd.enabled or sd.active or cc.enabled or cc.latActive or cc.longActive):
      return False
    if self.park_since is not None and now - self.park_since < PARK_HOLD_NS:
      return True
    try:
      raw = self.params.get("CarParams")
      if raw and len(raw) < 1024 * 1024:
        with car.CarParams.from_bytes(raw) as cp:
          return supported(cp)
    except (KjException, OSError, RuntimeError, ValueError):
      return False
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
    if not self.enabled or mode != Mode.AUTO:
      self._reset()
      self.messages = None
      return mode
    now = time.monotonic_ns()
    if self.can is not None:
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
      from openpilot.cereal import messaging
      self.can = messaging.sub_sock('can')
      self.messages = None
      return Mode.OFFROAD
    return mode
