from opendbc.car import structs
from opendbc.car.config_cache import cached_config
from opendbc.car.gm.values import (GMFlags, camera_acc_pedal_profile, is_volt_ascm_longitudinal,
                                   is_volt_ascm_stock, is_volt_cc_profile, is_volt_sdgm_accepted_envelope, volt_ascm_brake_base_word)

# PSCMStatus is expected at 10 Hz. Three periods bound first acquisition and missing feedback.
EPS_STATUS_TIMEOUT_NS = 300_000_000
STEERING_COMMAND_TIMEOUT_NS = 100_000_000
ButtonType = structs.CarState.ButtonEvent.Type
STEERING_SOURCE_LENGTHS = {0xC9: 8, 0xBE: 6, 0xBD: 7, 0x1E1: 7}


@cached_config
def monitored_profile(CP: structs.CarParams) -> bool:
  if is_volt_cc_profile(CP):
    return True
  profile = camera_acc_pedal_profile(CP)
  if profile is not None:
    return profile.topology == "ascm" and profile.longitudinal and volt_ascm_brake_base_word(CP) == 0xE403
  return ((is_volt_ascm_longitudinal(CP) or is_volt_ascm_stock(CP) or is_volt_sdgm_accepted_envelope(CP)) and
          not CP.flags & GMFlags.PEDAL_LONG)


class SteeringAuthority:
  def __init__(self, CP: structs.CarParams):
    self.enabled = monitored_profile(CP)
    self.ascm_longitudinal = self.enabled and is_volt_ascm_longitudinal(CP)
    self.ascm_cancel_handshake = self.ascm_longitudinal and volt_ascm_brake_base_word(CP) in (0x4E07, 0xE403)
    self.volt_cc = self.enabled and is_volt_cc_profile(CP)
    self.withdrawal_trigger_ns = 0
    self.cancel_pause_ns = 0
    self.last_emitted_active_ns = 0
    self.min_speed = CP.minSteerSpeed
    self.latched = False
    self.command_active = False
    self.neutral_since_ns = 0
    self.seen_active = False
    self.last_active_ns = 0
    self.active_since_ns = 0
    self.command_edge_ns = 0
    self.acquire_since_ns = 0
    self.status_ns = 0
    self.status = -1
    self.bad_since_ns = 0
    self.bad_samples = 0
    self.last_sample_ns = 0
    self.disable_ns = 0
    self.neutral_ns = 0
    self.main_off = False
    self.source_ns: dict[int, int] = {}

  def observe(self, can_packets):
    if not self.enabled:
      return
    self.source_ns.clear()
    malformed_status = False
    previous_status_ns = self.status_ns
    invalid_sources = set()
    for stamp, packets in can_packets:
      for address, data, bus in packets:
        if bus != 0:
          continue
        if address == 0x184:
          valid = stamp > 0 and len(data) == 8
          malformed_status |= not valid
          if stamp > self.status_ns and stamp > 0:
            if self.active_since_ns and stamp - max(self.status_ns, self.active_since_ns) > EPS_STATUS_TIMEOUT_NS:
              self.latched = True
            self.status_ns = stamp
            self.status = (data[0] >> 3) & 7 if valid else -1
        elif (length := STEERING_SOURCE_LENGTHS.get(address)) is not None:
          if stamp > 0 and len(data) == length:
            self.source_ns[address] = max(stamp, self.source_ns.get(address, 0))
          else:
            invalid_sources.add(address)
    for address in invalid_sources:
      self.source_ns.pop(address, None)
    if malformed_status and self.status_ns > previous_status_ns:
      self.status = -1

  def command(self, now_ns: int, active: bool):
    if not self.enabled:
      return
    # Driver steering resets refusal monitoring, but active requests can still be sent between updates.
    if self.ascm_cancel_handshake:
      self.last_emitted_active_ns = now_ns if active else 0
    # A paddle pull or Cancel release can send one neutral frame before the EPS reports inactive.
    # Only extend an actual withdrawal, never interrupt continuous lateral control.
    if (not active and not self.cancel_pause_ns and 0 < self.withdrawal_trigger_ns <= now_ns and
        now_ns - self.withdrawal_trigger_ns <= STEERING_COMMAND_TIMEOUT_NS and self.status == 1 and
        0 < self.status_ns <= now_ns and now_ns - self.status_ns <= EPS_STATUS_TIMEOUT_NS):
      self.cancel_pause_ns = now_ns
      self.withdrawal_trigger_ns = 0
    if not active and self.command_active:
      self.neutral_since_ns = now_ns
    if active:
      if not self.command_active:
        self.command_edge_ns = now_ns
        # After a full EPS status period of ASCM neutral output, the inactive
        # response can arrive just after the active command resumes.
        # Retain episode/feed history and the original acquisition deadline.
        if (not self.acquire_since_ns and self.neutral_since_ns and
            self.neutral_since_ns < self.status_ns <= now_ns and
            now_ns - self.status_ns <= EPS_STATUS_TIMEOUT_NS and
            (self.status == 0 or self.ascm_longitudinal and self.seen_active and self.status == 1 and
             now_ns - self.neutral_since_ns >= STEERING_COMMAND_TIMEOUT_NS)):
          self.acquire_since_ns = now_ns
      # A sustained emitted neutral with healthy inactive feedback is a new acquisition.
      # Brief withdrawals retain the confirmed episode; a fault latch never clears here.
      if (not self.latched and self.neutral_since_ns and
          now_ns - self.neutral_since_ns >= EPS_STATUS_TIMEOUT_NS and
          0 < self.status_ns <= now_ns and now_ns - self.status_ns <= EPS_STATUS_TIMEOUT_NS and
          self.status in (0, 1)):
        self.seen_active = False
        self.active_since_ns = 0
        self.acquire_since_ns = now_ns
        self.bad_since_ns = self.bad_samples = 0
        self.last_sample_ns = self.status_ns
      self.neutral_since_ns = 0
    self.command_active = active
    if active:
      self.last_active_ns = now_ns
      if not self.active_since_ns:
        self.active_since_ns = now_ns
    elif self.disable_ns and now_ns > self.disable_ns:
      self.neutral_ns = now_ns

  def update(self, CS: structs.CarState, now_ns: int):
    if not self.enabled:
      return
    healthy = CS.canValid and not CS.canTimeout

    def fresh(address):
      stamp = self.source_ns.get(address, 0)
      return 0 < stamp <= now_ns and now_ns - stamp <= STEERING_COMMAND_TIMEOUT_NS

    main_fresh = fresh(0xC9)
    buttons_fresh = fresh(0x1E1)
    pedal_fresh = (CS.brakePressed and (main_fresh or fresh(0xBE)) or
                   CS.regenBraking and fresh(0xBD))
    if self.volt_cc and healthy and CS.regenBraking and fresh(0xBD) and self.command_active:
      self.withdrawal_trigger_ns = now_ns
    cancel = buttons_fresh and any(b.type == ButtonType.cancel and b.pressed for b in CS.buttonEvents)
    if (self.ascm_cancel_handshake and healthy and buttons_fresh and not self.latched and
        0 < self.last_emitted_active_ns <= now_ns and now_ns - self.last_emitted_active_ns <= STEERING_COMMAND_TIMEOUT_NS):
      if cancel:
        self.cancel_pause_ns = now_ns
      elif not self.cancel_pause_ns and any(b.type == ButtonType.cancel and not b.pressed for b in CS.buttonEvents):
        # The press handoff may already be complete when release briefly withdraws AOL.
        self.withdrawal_trigger_ns = now_ns
    if self.cancel_pause_ns and (now_ns - self.cancel_pause_ns >= EPS_STATUS_TIMEOUT_NS or
                                 self.status == 0 and self.cancel_pause_ns < self.status_ns <= now_ns):
      self.cancel_pause_ns = 0
    if self.latched and healthy:
      if pedal_fresh or cancel or main_fresh and not CS.cruiseState.available:
        if not self.disable_ns:
          self.disable_ns = now_ns
        self.main_off |= main_fresh and not CS.cruiseState.available
      physical_enable = buttons_fresh and self.source_ns[0x1E1] > self.neutral_ns and CS.buttonEnable
      main_enable = self.main_off and main_fresh and self.source_ns[0xC9] > self.neutral_ns and CS.cruiseState.available
      if (self.neutral_ns > self.disable_ns > 0 and (physical_enable or main_enable) and
          CS.cruiseState.available and not CS.brakePressed and not CS.regenBraking):
        self.latched = False
        self.disable_ns = self.neutral_ns = 0
        self.main_off = False
        self.last_active_ns = self.active_since_ns = self.acquire_since_ns = 0
        self.seen_active = False
        self.bad_since_ns = self.bad_samples = 0

    deliberate_pause = (pedal_fresh or cancel or main_fresh and not CS.cruiseState.available or
                        CS.standstill or CS.vEgo < self.min_speed or CS.steeringPressed or
                        self.status in (2, 3) and 0 < self.status_ns <= now_ns and
                        now_ns - self.status_ns <= EPS_STATUS_TIMEOUT_NS)
    if healthy and deliberate_pause and not self.latched:
      self.seen_active = False
      self.command_active = False
      self.last_active_ns = self.active_since_ns = self.acquire_since_ns = 0
      self.bad_since_ns = self.bad_samples = 0
      self.last_sample_ns = self.status_ns
    # A missing EPS feed must retain a fault even after host health gates emit neutral.
    if (self.active_since_ns and not self.latched and
        now_ns - max(self.status_ns, self.active_since_ns) > EPS_STATUS_TIMEOUT_NS):
      self.latched = True

    recent_command = 0 < self.last_active_ns <= now_ns and now_ns - self.last_active_ns <= STEERING_COMMAND_TIMEOUT_NS
    eligible = ((healthy or self.status == -1) and self.command_active and recent_command and CS.cruiseState.available and
                not CS.brakePressed and not CS.regenBraking and not cancel and
                not CS.standstill and CS.vEgo >= self.min_speed and not CS.steeringPressed)
    fresh_status = 0 < self.status_ns <= now_ns and now_ns - self.status_ns <= EPS_STATUS_TIMEOUT_NS
    if eligible and fresh_status and self.status_ns > max(self.active_since_ns, self.command_edge_ns) and self.status_ns != self.last_sample_ns:
      self.last_sample_ns = self.status_ns
      if self.status == 1:
        self.acquire_since_ns = 0
        self.seen_active = True
        self.bad_since_ns = self.bad_samples = 0
      elif self.status not in (2, 3):
        if not self.bad_since_ns:
          self.bad_since_ns = self.status_ns
        self.bad_samples += 1
        if self.seen_active and (self.status != 0 or not self.acquire_since_ns):
          self.latched = True
      else:
        self.bad_since_ns = self.bad_samples = 0
    # A confirmed neutral acquisition has a fixed deadline, even if repeated edges
    # place every inactive sample before the latest active command.
    if eligible and self.acquire_since_ns and now_ns - self.acquire_since_ns >= EPS_STATUS_TIMEOUT_NS:
      self.latched = True
    if (eligible and self.bad_samples >= 2 and self.bad_since_ns and
        now_ns - max(self.active_since_ns, self.acquire_since_ns) >= EPS_STATUS_TIMEOUT_NS):
      self.latched = True
    if not recent_command or CS.steeringPressed or CS.standstill or CS.vEgo < self.min_speed:
      self.bad_since_ns = self.bad_samples = 0
    if self.latched:
      CS.steerFaultTemporary = True
