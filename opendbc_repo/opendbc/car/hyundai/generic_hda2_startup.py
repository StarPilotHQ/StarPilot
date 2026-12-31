from copy import deepcopy
from typing import Any
import time

from opendbc.car.structs import CarParams, CarState
from opendbc.car.hyundai.canfd_stock_aol import GENERIC_HDA2_CARS as CARS, qualified as stock_qualified, qualified_long
from opendbc.car.hyundai.ecu_continuity import ContinuousECUStartup, StartupKeeper
from opendbc.car.hyundai.ecu_startup import Outcome, stock_copy
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.radar_hda2_startup import RadarHDA2Startup
from opendbc.car.hyundai.values import CAR, HyundaiFlags, is_blended

EXISTING_OWNERS_OR_DISTINCT_RECEIVERS = frozenset((
  CAR.HYUNDAI_KONA_EV_2ND_GEN,
  CAR.HYUNDAI_IONIQ_5,
  CAR.HYUNDAI_IONIQ_6,
  CAR.KIA_EV6,
  CAR.GENESIS_GV70_ELECTRIFIED_1ST_GEN,
  CAR.GENESIS_GV60_EV_1ST_GEN,
  CAR.HYUNDAI_IONIQ_5_PE,
  CAR.KIA_EV9,
  CAR.KIA_SORENTO_4TH_GEN,
  CAR.KIA_SORENTO_HEV_4TH_GEN,
  CAR.KIA_CARNIVAL_4TH_GEN,
  CAR.GENESIS_GV70_1ST_GEN,
  CAR.GENESIS_GV80,
))

def niro_requires_factory_cruise(cp, car_fw):
  return (cp.carFingerprint == CAR.KIA_NIRO_EV_2ND_GEN and
          cp.flags == (HyundaiFlags.CANFD | HyundaiFlags.EV | HyundaiFlags.CANFD_LKA_STEER_MSG | HyundaiFlags.CANFD_LKA_STEER_MSG_ALT) and
          any(fw.ecu == CarParams.Ecu.adas and fw.address == 0x730 and fw.bus == 1 and
              fw.fwVersion == b'\xf1\x00SG2 ADRV 1.00 1.05 220609' for fw in car_fw) and
          any(fw.ecu == CarParams.Ecu.fwdCamera and fw.address == 0x7C4 and fw.bus == 1 and
              fw.fwVersion == b'\xf1\x00SG2EMFC  AT USA LHD 1.01 1.08 99211-AT000 220531' for fw in car_fw))


def carnival_long(cp):
  return (cp.carFingerprint in (CAR.KIA_CARNIVAL_2025, CAR.KIA_CARNIVAL_HEV_4TH_GEN) and qualified_long(cp) and
          cp.safetyConfigs[0].safetyParam in (0x20B4, 0x28B4, 0x20B6, 0x28B6, 0x2CB6))


def sorento_mes_firmware(car_fw):
  from opendbc.car.hyundai.fingerprints import SORENTO_MES_CAMERA_FW
  return all({(fw.address, fw.bus, fw.fwVersion) for fw in car_fw if fw.ecu == ecu} == {expected}
             for ecu, expected in ((CarParams.Ecu.adas, (0x730, 1, b'\xf1\x00MQ4 FBL6 1.01 1.04 231206')),
                                   (CarParams.Ecu.fwdCamera, (0x7C4, 1, SORENTO_MES_CAMERA_FW))))


def sorento_mes_long(cp):
  return (cp.carFingerprint == CAR.KIA_SORENTO_2024 and qualified_long(cp) and
          cp.safetyConfigs[0].safetyParam in (0xB4, 0x8B4) and sorento_mes_firmware(cp.carFw))


def carnival_local_can(cp):
  if sorento_mes_long(cp):
    return True
  if not carnival_long(cp):
    return False
  if cp.carFingerprint == CAR.KIA_CARNIVAL_2025:
    adas = b'\xf1\x00KA4 FBL6 1.00 1.01 250913'
    camera = b'\xf1\x00KA4 MFC  AT CAN LHD 1.00 1.00 99210-R0700 250324'
  else:
    adas = b'\xf1\x00KA4 FBL6 1.00 1.04 240112'
    camera = b'\xf1\x00KA4HMFC  AT USA LHD 1.00 1.05 99210-R0500 240305'
  return (any(fw.ecu == CarParams.Ecu.adas and fw.address == 0x730 and fw.bus == 1 and fw.fwVersion == adas for fw in cp.carFw) and
          any(fw.ecu == CarParams.Ecu.fwdCamera and fw.address == 0x7C4 and fw.bus == 1 and fw.fwVersion == camera for fw in cp.carFw))


def carnival_replaces_adas(cp):
  return carnival_long(cp) and carnival_local_can(cp)


class CarnivalLocalCan:
  # Factory A-CAN motion messages. The 32-byte E-CAN 0x500 is unrelated.
  streams = {0x100: (24, 50_000_000), 0x500: (16, 250_000_000)}
  replaced = frozenset((0x12A, 0x160, 0x1A0, 0x1DA, 0x1E0, 0x1EA, 0x200, 0x345))
  muted = replaced | {0x161, 0x162, 0x1BA, 0x1E5, 0x38C}
  # Hybrid power state in the top three bits: 3 is accessory, 4 is READY.
  power_streams = {0x14A: (24, 13, 100_000_000), 0x2FA: (32, 14, 300_000_000)}

  def __init__(self, ack_ns=0, *, require_rear=False, full_mute=False, require_accessory=False):
    self.require_rear = require_rear
    self.require_accessory = require_accessory
    self.power = {}
    self.full_mute = full_mute
    self.rear_counter = None
    self.rear_ns = 0
    self.ack_ns = ack_ns
    self.conflict = False
    self.conflict_addr: int | None = None
    self.frozen_addr: int | None = None
    self.stock_scc_ns = 0
    self.last = {}
    self.valid = {}
    self.forwarded = {}

  def observe(self, packets, now_ns):
    for stamp, frames in packets:
      # Panda can put the camera TX receipt before its physical input within the same CAN event.
      receipts = {}
      for addr, data, bus in frames:
        if self.require_rear and bus == 1 and addr == 0x1BA:
          # Require consecutive physical warning frames even before CAN timeout or counter fault thresholds.
          valid = (self.ack_ns < stamp <= now_ns and stamp > self.rear_ns and len(data) == 24 and
                   int.from_bytes(data[:2], 'little') == hkg_can_fd_checksum(addr, None, bytearray(data)))
          advancing = valid and self.rear_counter is not None and data[2] == (self.rear_counter + 1) % 256
          if self.ack_ns and (not valid or (self.rear_counter is not None and not advancing)):
            self.frozen_addr = addr
          self.rear_ns = stamp if advancing else 0
          self.rear_counter = data[2] if valid else None
        if self.require_accessory and bus == 1 and addr in self.power_streams:
          length, index, _ = self.power_streams[addr]
          if (stamp <= now_ns and len(data) == length and
              int.from_bytes(data[:2], 'little') == hkg_can_fd_checksum(addr, None, bytearray(data))):
            previous, _, counter = self.power.get(addr, (0, 0, data[2]))
            self.power[addr] = (stamp if data[2] != counter else previous, data[index] >> 5, data[2])
          else:
            self.power.pop(addr, None)
        if not self.ack_ns and bus == 1 and addr == 0x1A0:
          idle = (len(data) == 32 and not data[8] & 0x70 and
                  int.from_bytes(data[:2], 'little') == hkg_can_fd_checksum(addr, None, bytearray(data)))
          self.stock_scc_ns = stamp if idle and self.stock_scc_ns < stamp <= now_ns else 0
        if self.ack_ns and self.full_mute:
          if stamp > self.ack_ns and ((bus == 1 and addr in self.muted) or (bus == 0 and addr in self.streams)):
            if self.conflict_addr is None:
              self.conflict_addr = addr
            self.conflict = True
          continue
        if self.ack_ns and ((bus == 1 and addr in self.replaced) or (bus == 0 and addr == 0x51)):
          if self.conflict_addr is None:
            self.conflict_addr = addr
          self.conflict = True  # Even a malformed physical frame proves the transmitter is still present.
        if addr not in self.streams or bus not in (0, 130):
          continue
        length, age = self.streams[addr]
        previous, body = self.last.get(addr, (0, b''))
        if bus == 130:
          receipts[addr] = data
          if addr in self.valid and body == data and previous <= stamp <= now_ns and stamp - previous <= 30_000_000:
            self.forwarded[addr] = previous
          continue
        if (not self.ack_ns < stamp <= now_ns or stamp < previous or len(data) != length or
            int.from_bytes(data[:2], 'little') != hkg_can_fd_checksum(addr, None, bytearray(data))):
          self.last.pop(addr, None)
          self.forwarded.pop(addr, None)
          self.valid.pop(addr, None)
          continue
        if self.ack_ns and body == data and stamp > previous:
          self.frozen_addr = addr
        self.last[addr] = (stamp, data)
        if (body and data[2] == (body[2] + 1) % 256 and stamp - previous <= age and
            (addr != 0x500 or stamp - previous >= 150_000_000)):
          self.valid[addr] = stamp
          if receipts.get(addr) == data:
            self.forwarded[addr] = stamp
        else:
          self.forwarded.pop(addr, None)
          self.valid.pop(addr, None)

  def ready(self):
    return any(state == 4 for _, state, _ in self.power.values())

  def current(self, now_ns, *, split=False):
    if self.ack_ns and self.full_mute:
      return not self.conflict
    if self.require_accessory and not all(
        addr in self.power and self.power[addr][1] == 3 and 0 <= now_ns - self.power[addr][0] <= age
        for addr, (_, _, age) in self.power_streams.items()):
      return False
    if self.require_rear and (not 0 < self.rear_ns <= now_ns or now_ns - self.rear_ns > 100_000_000):
      return False
    if not self.ack_ns and not (0 < self.stock_scc_ns <= now_ns and now_ns - self.stock_scc_ns <= 50_000_000):
      return False
    return not self.conflict and all(
      addr in self.valid and 0 <= now_ns - self.valid[addr] <= age and
      (not split or (addr in self.forwarded and 0 <= now_ns - self.forwarded[addr] <= age))
      for addr, (_, age) in self.streams.items())


def deferred_long(cp):
  from opendbc.car.hyundai.niro_mirror import supported
  return carnival_long(cp) or sorento_mes_long(cp) or (supported(cp) and qualified_long(cp))


STOCK_WORDS = (0x10, 0x11, 0x12, 0x90, 0x91, 0x92)


def required(cp):
  # Unreviewed future ordinary ECU-disable profiles must fail before publication.
  return (cp.carFingerprint not in EXISTING_OWNERS_OR_DISTINCT_RECEIVERS and not is_blended(cp) and len(cp.safetyConfigs) == 1 and
          cp.openpilotLongitudinalControl and bool(cp.flags & HyundaiFlags.CANFD) and
          not cp.flags & (HyundaiFlags.CANFD_CAMERA_SCC | HyundaiFlags.CANFD_ANGLE_STEERING))


def qualified(cp):
  allowed = (HyundaiFlags.CANFD | HyundaiFlags.EV | HyundaiFlags.HYBRID | HyundaiFlags.CCNC |
             HyundaiFlags.CANFD_LKA_STEER_MSG | HyundaiFlags.CANFD_LKA_STEER_MSG_ALT |
             HyundaiFlags.CANFD_ALT_GEARS | HyundaiFlags.CANFD_ALT_GEARS_2)
  if not required(cp) or cp.carFingerprint not in CARS:
    return False
  if carnival_long(cp) or sorento_mes_long(cp):
    return cp.alphaLongitudinalAvailable and cp.alternativeExperience == 0
  factory = CAR(cp.carFingerprint)
  stock = stock_copy(cp)
  return (cp.alphaLongitudinalAvailable and cp.alternativeExperience == 0 and not cp.pcmCruise and
          bool(cp.flags & HyundaiFlags.CANFD_LKA_STEER_MSG) and not int(cp.flags) & ~int(allowed) and
          bool(cp.flags & HyundaiFlags.CCNC) == bool(factory.config.flags & HyundaiFlags.CCNC) and
          stock_qualified(stock) and stock.safetyConfigs[0].safetyParam in STOCK_WORDS and
          cp.safetyConfigs[0].safetyParam == (stock.safetyConfigs[0].safetyParam | 4 |
            (0x2000 if cp.carFingerprint in (CAR.KIA_CARNIVAL_2025, CAR.KIA_CARNIVAL_HEV_4TH_GEN) else 0)))


class GenericHDA2Startup(RadarHDA2Startup):
  carnival_can: CarnivalLocalCan | None = None

  def __init__(self, cp, callbacks, *, clock=time.monotonic, keeper_factory=StartupKeeper):
    if not qualified(cp):
      raise ValueError('Exact source-selected ordinary HDA-II LONG configuration required before publication')
    ContinuousECUStartup.__init__(self, cp, callbacks, address=0x730, bus=1,
                                  label='Ordinary HDA-II LONG', clock=clock, keeper_factory=keeper_factory)
    self.stock_cp = stock_copy(cp)
    self.stock_monitor = None
    self.carnival_failure = None
    self.sorento = sorento_mes_long(cp)
    self.full_mute = carnival_replaces_adas(cp)
    self.carnival_can = (CarnivalLocalCan(require_rear=self.sorento, require_accessory=cp.carFingerprint == CAR.KIA_CARNIVAL_HEV_4TH_GEN)
                         if carnival_local_can(cp) else None)

  def prepare(self, *, admission):
    # Selective takeover is only available through the deferred, parked transaction.
    if self.carnival_can is not None:
      return super().prepare(admission=lambda: False)
    return super().prepare(admission=admission)

  def communication_control_request(self):
    # Enable RX, disable normal TX only on the request network (E-CAN). Require a positive response.
    return b'\x28\x01\xf1' if self.carnival_can is not None and not self.full_mute else super().communication_control_request()

  def sources_current(self, ci, now_ns):
    if not super().sources_current(ci, now_ns):
      return False
    return (self.carnival_can is None or self.outcome is Outcome.STOCK_UNTOUCHED or
            self.carnival_can.current(now_ns, split=self.outcome is Outcome.SENT_UNCONFIRMED))

  def observe_carnival_can(self, packets, now_ns, state):
    local = self.carnival_can
    if local is None or self.outcome is Outcome.STOCK_UNTOUCHED:
      return
    local.observe(packets, now_ns)
    if self.outcome is Outcome.PENDING and self.published and not local.ack_ns and local.ready():
      self.disable_response = 'hybrid_ready'
      self._wait_for_stock(self.ci)
      return
    if self.outcome is Outcome.SENT_UNCONFIRMED and not local.current(now_ns, split=True):
      if self.handed_off or local.conflict or now_ns - self.floor_ns > 1_000_000_000:
        state.canValid = False
        if not self.handed_off:
          self.keeper.stop()
          local.conflict = True
      return
    if self.outcome is not Outcome.PENDING or not local.ack_ns:
      return
    rear_lost = False
    if self.sorento:
      rear_lost = now_ns - max(local.ack_ns, local.rear_ns) > 100_000_000
    expired = None if self.full_mute else next((addr for addr, (_, age) in local.streams.items()
                                               if now_ns - local.last.get(addr, (local.ack_ns, b''))[0] > age), None)
    if (rear_lost or local.conflict or local.frozen_addr is not None or expired is not None or
        not 0 <= now_ns - local.ack_ns <= 500_000_000 or
        (self.sorento and (state.accFaulted or state.cruiseState.enabled)) or
        not state.standstill or state.gearShifter != CarState.GearShifter.park):
      self.outcome = Outcome.ABORT_UNCERTAIN
      # A positive reply can leave both local counters frozen. Restore before the TCS timeout.
      try:
        self._restore()
      except Exception:
        self.restored = False
      self._wait_for_stock(self.ci, now_ns=now_ns, expired=expired, rear_lost=rear_lost)

  def _wait_for_stock(self, ci, *, now_ns=0, expired=None, rear_lost=False):
    local = self.carnival_can
    if local is not None:
      # Preserve the rejected transaction across the onroad restart. Never use it for admission.
      self.carnival_failure = {
        "nrc": getattr(self, "disable_nrc", None), "attempt_boot_ms": getattr(self, "attempt_boot_ms", None),
        "response": self.disable_response, "restored": self.restored, "conflict": local.conflict,
        "frozen": local.frozen_addr, "expired": expired, "parked": ci.CS.out.standstill and ci.CS.out.gearShifter == CarState.GearShifter.park,
        "after_ack_ms": (now_ns - local.ack_ns) // 1_000_000 if now_ns and local.ack_ns else None,
      }
      if self.sorento:
        self.carnival_failure.update(conflict_addr=local.conflict_addr, rear_lost=rear_lost,
                                     acc_fault=ci.CS.out.accFaulted, cruise_enabled=ci.CS.out.cruiseState.enabled)
    self.outcome = Outcome.STOCK_RESTART_PENDING
    self.floor_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    self.stock_monitor = type(ci)(self.stock_cp)
    if self.carnival_can is not None:
      self.carnival_can = CarnivalLocalCan(require_rear=self.sorento)

  def continuity_required(self):
    return required(self.cp)

  def finalize_aol_configuration(self, ci):
    if self.published or self.closed or ci is not self.ci or not self.ready:
      raise RuntimeError('Ordinary HDA-II finalization requires configured startup')
    if self.prepared_for(ci.CP):
      return
    long_aol = self.outcome in (Outcome.PENDING, Outcome.SENT_UNCONFIRMED) and qualified_long(ci.CP, marked_only=True)
    if not long_aol and (self.outcome not in (Outcome.STOCK_UNTOUCHED, Outcome.STOCK_RESTORED) or
                         not stock_qualified(ci.CP, marked_only=True)):
      raise RuntimeError('Ordinary HDA-II startup does not admit this AOL configuration')
    expected: Any = deepcopy(self.prepared_cp)
    configs = expected.get('safetyConfigs', [])
    allowed_words = (*tuple(word | 4 for word in STOCK_WORDS), 0x20B4, 0x20B6) if long_aol else (*STOCK_WORDS, 0x20B0, 0x20B2)
    if self.sorento:
      allowed_words = (0xB4,) if long_aol else (0xB0,)
    if (len(configs) != 1 or configs[0]['safetyModel'] != 'hyundaiCanfd' or
        configs[0]['safetyParam'] not in allowed_words or expected['alternativeExperience'] != 0):
      raise RuntimeError('Ordinary HDA-II prepared stock profile cannot be finalized')
    configs[0]['safetyParam'] |= 0x800
    if long_aol:
      expected['alternativeExperience'] = 32
      from opendbc.car.hyundai.canfd_stock_aol import CARNIVAL_MAIN_SET
      if configs[0]['safetyParam'] == 0x28B6 and ci.CP.safetyConfigs[0].safetyParam == CARNIVAL_MAIN_SET:
        configs[0]['safetyParam'] = CARNIVAL_MAIN_SET
    if ci.CP.to_dict() != expected:
      raise RuntimeError('Ordinary HDA-II finalization changed unrelated CarParams')
    if long_aol and ci.CP.safetyConfigs[0].safetyParam == 0x895:
      from opendbc.car.hyundai.niro_mirror import supported
      if supported(ci.CP):
        ci.CP.safetyConfigs[0].safetyParam = 0x1895
        configs[0]['safetyParam'] = 0x1895
    self.prepared_cp = expected

  def prepare_when_controls_ready(self, *, admission):
    if not deferred_long(self.cp):
      return self.prepare(admission=admission)
    if self.outcome is not None or self.closed:
      raise RuntimeError('Ordinary HDA-II startup preparation is single-use')
    if admission() is not True:
      return self.prepare(admission=lambda: False)
    self.admission = admission
    self.floor_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    self.outcome = Outcome.PENDING
    self.prepared_cp = deepcopy(self.cp.to_dict())
    return self.cp

  def commit_pending(self, ci, *, sources_current, control_current):
    if (not deferred_long(ci.CP) or self.outcome is not Outcome.PENDING or self.closed or not self.published or
        ci is not self.ci or not self.prepared_for(ci.CP) or not sources_current or not control_current or
        self.admission is None or self.admission() is not True):
      raise RuntimeError('Ordinary HDA-II takeover requires current diagnostic, source and inactive control admission')
    local = self.carnival_can
    if local is not None:
      now_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
      if (not ci.CS.out.standstill or ci.CS.out.gearShifter != CarState.GearShifter.park or
          not local.current(now_ns) or (local.ack_ns and now_ns - local.ack_ns > 500_000_000)):
        return
      # Cover one full period of the 5 Hz factory messages before replacing them.
      if self.full_mute and local.ack_ns and now_ns - local.ack_ns < 250_000_000:
        return
    selective_failed = False
    try:
      if local is None or not local.ack_ns:
        self.attempt_boot_ms = time.clock_gettime_ns(time.CLOCK_BOOTTIME) // 1_000_000
        success = self._disable(self.callbacks[0], self._send, bus=self.bus, addr=self.address,
                                com_cont_req=self.communication_control_request())
        selective_failed = local is not None and (
          not success or (not self.full_mute and self.disable_response != 'positive_communication_control'))
        if not success or not self.disable_attempted or selective_failed:
          raise RuntimeError('Ordinary HDA-II pending ECU disable was not sent successfully')
        if local is not None:
          # Stay in diagnostic mode until both stock streams advance after the ACK, with E-CAN quiet.
          self.floor_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
          self.carnival_can = CarnivalLocalCan(self.floor_ns, require_rear=self.sorento, full_mute=self.full_mute)
          return
      self.outcome = Outcome.SENT_UNCONFIRMED
      self.floor_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
      from opendbc.car import make_tester_present_msg
      self.keeper = self.keeper_factory(
        lambda: self.callbacks[1]([make_tester_present_msg(self.address, self.bus, suppress_response=True)]), clock=self.clock)
      self.keeper.start()
    except BaseException:
      if self.keeper is not None:
        self.keeper.stop()
      try:
        restored = not (self.session_attempted or self.disable_attempted) or self._restore()
      except Exception:
        restored = False
      # A negative reply is not evidence of restored stock control. Never
      # reuse the published LONG configuration for a factory cruise session.
      fallback = (self.sorento or (selective_failed and self.cp.carFingerprint == CAR.KIA_CARNIVAL_HEV_4TH_GEN) or
                  (self.disable_attempted and (self.conditions_rejected or selective_failed) and carnival_long(ci.CP)))
      if fallback and ci.CS.out.gearShifter == CarState.GearShifter.park and ci.CS.out.standstill:
        self._wait_for_stock(ci)
        return
      self.outcome = Outcome.ABORT_UNCERTAIN
      if not restored:
        raise RuntimeError('Ordinary HDA-II pending takeover failed; stock restoration unverified') from None
      raise

  def stock_restart_ready(self, can_list, now_ns):
    if self.outcome is not Outcome.STOCK_RESTART_PENDING or self.closed or self.stock_monitor is None:
      return False
    state = self.stock_monitor.update(can_list)
    # Wait for the diagnostic session to expire and verify live factory SCC
    # and camera traffic independently of the LONG parser.
    return (now_ns - self.floor_ns >= 5_500_000_000 and state.standstill and state.gearShifter == CarState.GearShifter.park and
            not state.accFaulted and not state.cruiseState.enabled and self.sources_current(self.stock_monitor, now_ns))

  def before_control(self, **context):
    if self.outcome in (Outcome.PENDING, Outcome.STOCK_RESTART_PENDING):
      self.check()
      return False
    return super().before_control(**context)
