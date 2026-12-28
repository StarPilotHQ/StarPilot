import time

from opendbc.car import structs
from opendbc.car.hyundai.canfd_stock_aol import SPORTAGE_STANDBY_AOL_WORD
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.values import CAR, HyundaiFlags


MAX_AGE_NS = 50_000_000
OWNERSHIP_RESPONSE_NS = 100_000_000 + MAX_AGE_NS
DISPLAY_FAULT_HOLD_NS = 2_100_000_000
DISPLAY_RELEASE_NS = 150_000_000


def sportage_hybrid_handoff_profile(cp):
  return (cp.carFingerprint == CAR.KIA_SPORTAGE_5TH_GEN and
          cp.flags == (HyundaiFlags.CANFD | HyundaiFlags.HYBRID | HyundaiFlags.CANFD_CAMERA_SCC | HyundaiFlags.CANFD_ALT_BUTTONS) and
          len(cp.safetyConfigs) == 1 and cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.hyundaiCanfd and
          (cp.pcmCruise, cp.openpilotLongitudinalControl, cp.alternativeExperience, cp.safetyConfigs[0].safetyParam) in
          ((True, False, 0, 0x82A), (False, True, 32, 0x82E), (False, True, 32, SPORTAGE_STANDBY_AOL_WORD)))


def preserves_stock_lfa(cp):
  try:
    factory = CAR(cp.carFingerprint)
  except (ValueError, TypeError):
    return False
  excluded = HyundaiFlags.CANFD_ANGLE_STEERING | HyundaiFlags.NON_SCC
  return (cp.brand == 'hyundai' and bool(factory.config.flags & HyundaiFlags.CANFD) and
          not factory.config.flags & excluded and bool(cp.flags & HyundaiFlags.CANFD) and
          not cp.flags & (excluded | HyundaiFlags.CANFD_LKA_STEER_MSG) and
          cp.steerControlType == structs.CarParams.SteerControlType.torque and
          not (cp.passive or cp.dashcamOnly or cp.notCar) and
          factory not in (CAR.KIA_CARNIVAL_4TH_GEN, CAR.KIA_CARNIVAL_2025, CAR.KIA_CARNIVAL_HEV_4TH_GEN))


def preserves_stock_lkas_damping(cp):
  try:
    factory = CAR(cp.carFingerprint)
  except (ValueError, TypeError):
    return False
  excluded = HyundaiFlags.CANFD_ANGLE_STEERING | HyundaiFlags.NON_SCC
  return (cp.brand == 'hyundai' and bool(factory.config.flags & HyundaiFlags.CANFD) and
          not factory.config.flags & excluded and bool(cp.flags & HyundaiFlags.CANFD) and
          bool(cp.flags & HyundaiFlags.CANFD_LKA_STEER_MSG) and
          not cp.flags & excluded and not cp.openpilotLongitudinalControl and
          cp.steerControlType == structs.CarParams.SteerControlType.torque and
          not (cp.passive or cp.dashcamOnly or cp.notCar) and factory not in (
            CAR.KIA_CARNIVAL_4TH_GEN, CAR.KIA_CARNIVAL_2025,
            CAR.KIA_CARNIVAL_HEV_4TH_GEN, CAR.GENESIS_GV70_ELECTRIFIED_1ST_GEN))


class CANFDLfaStatus:
  ADDRESS = 0x12A
  LENGTH = 16
  MAX_AGE_NS = MAX_AGE_NS

  def __init__(self, bus, *, eps_response_margin_ns=0, track_camera_release=False, sportage_hybrid_handoff=False, ev6_stock=False):
    self.ev6_stock = ev6_stock
    self.ev6_request_ns = self.ev6_release_ns = 0
    self.bus = bus
    self.eps_response_margin_ns = eps_response_margin_ns
    self.track_camera_release = track_camera_release
    self.sportage_hybrid_handoff = sportage_hybrid_handoff
    self.sportage_transition_ns = 0
    self.sportage_host_active_ns = 0
    self.sportage_fault_ns = 0
    self.sportage_recovered_warning = None
    self.sportage_retry_ns = 0
    self.sportage_popup_sample_ns = 0
    self.sportage_popup_sample = None
    self.last_packet_ns = 0
    self.counter = None
    self.body = None
    self.observed_ns = 0
    self.eps_packet_ns = 0
    self.eps_counter = None
    self.eps_observed_ns = 0
    self.eps_active = False
    self.eps_healthy = False
    self.eps_active_since_ns = 0
    self.camera_integrity = False
    self.camera_healthy_ns = 0
    self.camera_fault_since_ns = 0
    self.camera_release_ns = 0
    self.camera_fault_same_batch_healthy = False
    self.request_active = False
    self.request_since_ns = 0
    self.display_fault_since_ns = 0
    self.display_last_active_ns = 0
    self.popup_last_applied_ns = 0
    self.ccnc_last_owned_ns = 0

  def update(self, can_packets):
    boot_clock = getattr(time, 'CLOCK_BOOTTIME', None)
    if boot_clock is None:
      return
    try:
      now_ns = time.clock_gettime_ns(boot_clock)
    except OSError:
      return
    for stamp, frames in can_packets:
      if type(stamp) is not int or not 0 < stamp <= now_ns:
        continue
      camera_eligible = self.last_packet_ns < stamp
      eps_eligible = self.ADDRESS == 0x12A and self.eps_packet_ns < stamp
      for address, data, bus in frames:
        if eps_eligible and address == 0xEA and bus == self.bus - 2:
          self.eps_packet_ns = stamp
          if len(data) != 24 or int.from_bytes(data[:2], 'little') != hkg_can_fd_checksum(address, None, bytearray(data)):
            self.eps_healthy = False
            self.sportage_transition_ns = self.sportage_host_active_ns = self.sportage_fault_ns = 0
            self.sportage_recovered_warning = None
            self.sportage_retry_ns = 0
            continue
          advancing = self.eps_counter is None or data[2] == (self.eps_counter + 1) % 256
          self.eps_counter = data[2]
          if not advancing:
            self.eps_healthy = False
            self.sportage_transition_ns = self.sportage_host_active_ns = self.sportage_fault_ns = 0
            self.sportage_recovered_warning = None
            self.sportage_retry_ns = 0
            continue
          active = data[6] & 3
          if active == 1 and not self.eps_active:
            self.eps_active_since_ns = stamp
          if (self.sportage_hybrid_handoff and active == 0 and self.eps_active and self.eps_healthy and
              0 < self.sportage_host_active_ns <= stamp <= self.sportage_host_active_ns + MAX_AGE_NS and
              self.camera_integrity and self.current(stamp) is not None and self.body[6] & 0xf0 == 0x10 and
              self._healthy_display(self.body)):
            self.sportage_transition_ns = stamp
          self.eps_active = active == 1
          self.eps_healthy = active in (0, 1) and data[5] >> 6 in (0, 1) and not (data[3] & 7 or data[6] & 0xFC)
          self.eps_observed_ns = stamp
        if not camera_eligible:
          continue
        if address == self.ADDRESS and bus == self.bus and len(data) != self.LENGTH:
          self.camera_integrity = False
          self.sportage_transition_ns = self.sportage_host_active_ns = self.sportage_fault_ns = 0
          self.sportage_recovered_warning = None
          self.sportage_retry_ns = 0
          if self.track_camera_release:
            self.camera_healthy_ns = 0
        if address != self.ADDRESS or bus != self.bus or len(data) != self.LENGTH:
          continue
        self.last_packet_ns = stamp
        if int.from_bytes(data[:2], 'little') != hkg_can_fd_checksum(address, None, bytearray(data)):
          self.camera_integrity = False
          self.sportage_transition_ns = self.sportage_host_active_ns = self.sportage_fault_ns = 0
          self.sportage_recovered_warning = None
          self.sportage_retry_ns = 0
          if self.track_camera_release:
            self.camera_healthy_ns = 0
          continue
        counter = data[2]
        advancing = self.counter is None or counter == (self.counter + 1) % 256
        self.counter = counter
        if not advancing:
          self.camera_integrity = False
          self.sportage_transition_ns = self.sportage_host_active_ns = self.sportage_fault_ns = 0
          self.sportage_recovered_warning = None
          self.sportage_retry_ns = 0
          if self.track_camera_release:
            self.camera_healthy_ns = 0
          continue
        self.camera_integrity = True
        body = bytes(data)
        camera_request = (body[6] >> 4) & 3
        camera_warning = self._system_fail(body)
        if (self.sportage_hybrid_handoff and not camera_warning and camera_request == 0 and self.eps_active and self.eps_healthy and
            self.request_active and 0 < self.sportage_host_active_ns <= stamp <= self.sportage_host_active_ns + MAX_AGE_NS and
            self.current(stamp) is not None and self.body[6] & 0xf0 == 0x10 and self._healthy_display(self.body) and
            not body[5] & 0xfe and body[6] == 8 and self._healthy_display(body)):
          self.sportage_transition_ns = stamp
        if self.sportage_hybrid_handoff:
          self._observe_sportage_recovery(body, stamp, camera_request)
        if self._ownership_warning(body) or (self.track_camera_release and camera_warning and camera_request == 1):
          if not self.camera_fault_since_ns:
            self.camera_fault_same_batch_healthy = (self.camera_healthy_ns == stamp and self.observed_ns == stamp and
                                                    self.body is not None and self.body[2] == (counter - 1) % 256)
            self.camera_fault_since_ns = stamp
          if camera_request:
            self.camera_release_ns = 0
          elif not self.camera_release_ns:
            self.camera_release_ns = stamp
        else:
          self.camera_fault_since_ns = self.camera_release_ns = 0
          self.camera_fault_same_batch_healthy = False
          indication = (body[4] >> 6) | ((body[5] & 1) << 2)
          normal = indication < 4 and not (body[6] & 0xC0 or body[7] >> 4 == 15)
          if normal and camera_request == 0:
            self.camera_healthy_ns = stamp
          elif not (self.track_camera_release and normal and camera_request == 1):
            self.camera_healthy_ns = 0
        self.body, self.observed_ns = body, stamp

  @staticmethod
  def _sportage_warning_signature(body):
    return body[3:5], body[7:]

  def _observe_sportage_recovery(self, body, stamp, camera_request):
    previous = self.current(stamp)
    if self.request_active or self.eps_active or not self.steering_feedback_current(stamp) or previous is None:
      self.sportage_recovered_warning = None
      self.sportage_retry_ns = 0
      return
    if (camera_request == 0 and body[6] == 8 and self._healthy_display(body) and self._ownership_warning(previous) and
        0 < self.display_last_active_ns <= stamp <= self.display_last_active_ns + DISPLAY_RELEASE_NS):
      self.sportage_recovered_warning = (stamp, self._sportage_warning_signature(previous))
      self.sportage_retry_ns = 0
    elif (camera_request == 1 and not previous[6] & 0x30 and self._healthy_display(previous) and
          self._healthy_display(body) and self.sportage_recovered_warning is not None):
      recovery_ns, _ = self.sportage_recovered_warning
      if 0 < stamp - recovery_ns <= DISPLAY_RELEASE_NS:
        self.sportage_retry_ns = stamp
    elif self.sportage_recovered_warning is not None and not self._healthy_display(body):
      _, signature = self.sportage_recovered_warning
      if not self._system_fail(body) or self._sportage_warning_signature(body) != signature:
        if self.sportage_retry_ns:
          self.sportage_fault_ns = 0
        self.sportage_recovered_warning = None
        self.sportage_retry_ns = 0

  def current(self, now_ns):
    if type(now_ns) is int and 0 < self.observed_ns <= now_ns and now_ns - self.observed_ns <= self.MAX_AGE_NS:
      return self.body
    return None


  @staticmethod
  def _healthy_display(body):
    return (((body[4] >> 6) | ((body[5] & 1) << 2)) < 4 and not body[6] & 0xc0 and body[7] >> 4 == 0)

  @staticmethod
  def _system_fail(body):
    return (((body[4] >> 6) | ((body[5] & 1) << 2)) == 4 and body[7] >> 4 == 15 and not body[6] & 0xC0)

  @staticmethod
  def _ownership_warning(body):
    return CANFDLfaStatus._system_fail(body) and not body[6] & 0x30

  def steering_feedback_current(self, now_ns):
    return self.eps_healthy and 0 < self.eps_observed_ns <= now_ns <= self.eps_observed_ns + MAX_AGE_NS

  def steering_active_current(self, now_ns):
    return self.eps_active and self.steering_feedback_current(now_ns)

  def sportage_legacy_display(self, cp, now_ns, *, healthy):
    if not (healthy and cp.carFingerprint == CAR.KIA_SPORTAGE_5TH_GEN and cp.openpilotLongitudinalControl and
            cp.alternativeExperience == 32 and len(cp.safetyConfigs) == 1 and
            cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.hyundaiCanfd and
            cp.safetyConfigs[0].safetyParam in (0x82C, 0x82E, SPORTAGE_STANDBY_AOL_WORD)):
      return False
    body = self.current(now_ns)
    if body is None or not self.camera_integrity or not self.eps_healthy:
      return False
    indication = (body[4] >> 6) | ((body[5] & 1) << 2)
    return (0 < self.eps_observed_ns <= now_ns <= self.eps_observed_ns + MAX_AGE_NS and
            not (body[6] & 0xC0) and
            ((indication < 4 and body[7] >> 4 == 0) or self._system_fail(body)))

  def owns_display_status(self, active, now_ns, *, healthy=False):
    if active and not self.request_active:
      self.request_since_ns = now_ns
    self.request_active = active
    body = self.current(now_ns)
    eps_fresh = 0 < self.eps_observed_ns <= now_ns and now_ns - self.eps_observed_ns <= MAX_AGE_NS
    if not healthy or body is None or not self.camera_integrity or not eps_fresh or not self.eps_healthy:
      self.ev6_request_ns = self.ev6_release_ns = 0
      self.request_since_ns = self.display_fault_since_ns = self.display_last_active_ns = 0
      self.sportage_transition_ns = self.sportage_host_active_ns = self.sportage_fault_ns = 0
      self.sportage_recovered_warning = None
      self.sportage_retry_ns = 0
      return False
    if self.ev6_stock:
      # The camera can release steering even on a straight road without a blinker.
      # Require a continuous handoff from a healthy request to neutral torque.
      if not active or not self.eps_active:
        self.ev6_request_ns = self.ev6_release_ns = 0
      elif self._healthy_display(body) and body[6] & 0xf0 == 0x10:
        self.ev6_request_ns, self.ev6_release_ns = self.observed_ns, 0
      elif self._healthy_display(body) and body[5:7] == b'\x00\x08':
        if 0 < self.ev6_request_ns < self.observed_ns <= self.ev6_request_ns + MAX_AGE_NS:
          self.ev6_release_ns = self.observed_ns
        self.ev6_request_ns = 0
      elif self.ev6_release_ns and self._ownership_warning(body) and body[5:8] == b'\x01\x08\xf0':
        if 80_000_000 <= self.camera_fault_since_ns - self.ev6_release_ns <= OWNERSHIP_RESPONSE_NS:
          return True
      else:
        self.ev6_request_ns = self.ev6_release_ns = 0
    if self.sportage_hybrid_handoff:
      if active and self.eps_active:
        self.sportage_host_active_ns = self.eps_observed_ns
      neutral_camera = not body[5] & 0xfe and body[6] == 8
      mismatch = (active and self.eps_active and neutral_camera or
                  not active and not self.eps_active and body[6] & 0xf0 == 0x10)
      warning = self._system_fail(body)
      if mismatch and warning:
        delay = self.camera_fault_since_ns - self.sportage_transition_ns
        if (self.sportage_transition_ns and 120_000_000 <= delay <= OWNERSHIP_RESPONSE_NS + self.eps_response_margin_ns):
          self.sportage_fault_ns = self.camera_fault_since_ns
        if not active and not self.eps_active and self.sportage_retry_ns and self.sportage_recovered_warning is not None:
          _, signature = self.sportage_recovered_warning
          retry_delay = self.camera_fault_since_ns - self.sportage_retry_ns
          if (120_000_000 <= retry_delay <= OWNERSHIP_RESPONSE_NS + self.eps_response_margin_ns and
              self._sportage_warning_signature(body) == signature):
            self.sportage_fault_ns = self.camera_fault_since_ns
      released = not active and not self.eps_active and neutral_camera
      if warning and 0 < self.sportage_fault_ns == self.camera_fault_since_ns:
        if active and mismatch:
          self.display_last_active_ns = now_ns
          return True
        if not active and ((mismatch or released) and now_ns <= self.sportage_fault_ns + DISPLAY_FAULT_HOLD_NS or
                           neutral_camera and 0 < self.display_last_active_ns <= now_ns <= self.display_last_active_ns + DISPLAY_RELEASE_NS):
          return True
      if self.sportage_fault_ns and not warning:
        self.sportage_recovered_warning = None
        self.sportage_retry_ns = 0
      if not mismatch:
        self.sportage_transition_ns = self.sportage_fault_ns = 0
    release_delay = self.camera_release_ns - self.camera_fault_since_ns
    # A short competing camera request can delay handover evidence until its release.
    camera_released = (not self.track_camera_release or release_delay == 0 or
                       (0 < release_delay <= MAX_AGE_NS + self.eps_response_margin_ns and
                        not body[5] & 0xFE and body[6] & 0x0F == 8))
    if not self._ownership_warning(body) or not camera_released:
      self.display_fault_since_ns = self.display_last_active_ns = 0
      return False
    established = self.display_fault_since_ns == self.camera_fault_since_ns and self.display_fault_since_ns > 0
    deadline = max(self.display_fault_since_ns + DISPLAY_FAULT_HOLD_NS, self.display_last_active_ns + DISPLAY_RELEASE_NS)
    if active:
      if established and self.eps_active:
        self.display_last_active_ns = now_ns
        return True
      qualified = (self.eps_active and 0 < self.request_since_ns <= self.eps_active_since_ns <= self.camera_fault_since_ns and
                   ((0 < self.camera_fault_since_ns - self.camera_healthy_ns <= MAX_AGE_NS) or
                    (self.camera_fault_since_ns == self.camera_healthy_ns and self.camera_fault_same_batch_healthy)) and
                   self.camera_fault_since_ns - self.eps_active_since_ns <= OWNERSHIP_RESPONSE_NS + self.eps_response_margin_ns)
      if qualified:
        self.display_fault_since_ns = self.camera_fault_since_ns
        self.display_last_active_ns = now_ns
        return True
      pending = 0 < self.request_since_ns <= now_ns <= self.request_since_ns + OWNERSHIP_RESPONSE_NS
      return established and pending and now_ns <= deadline
    if established and now_ns <= deadline:
      return True
    self.display_fault_since_ns = self.display_last_active_ns = 0
    return False

  def owns_disengage_popup(self, active, now_ns, *, healthy=False, qualified_warning=False, cluster_source=None):
    body = self.current(now_ns)
    eps_fresh = 0 < self.eps_observed_ns <= now_ns and now_ns - self.eps_observed_ns <= MAX_AGE_NS
    indication = ((body[4] >> 6) | ((body[5] & 1) << 2)) if body is not None else 7
    normal = body is not None and indication < 4 and not (body[6] & 0xF0 or body[7] >> 4 == 15)
    if not healthy or not self.camera_integrity or not eps_fresh or not self.eps_healthy or not (normal or qualified_warning):
      self.popup_last_applied_ns = self.sportage_popup_sample_ns = 0
      self.sportage_popup_sample = None
      return False
    if self.sportage_hybrid_handoff:
      sample = cluster_source.current(now_ns) if cluster_source is not None else None
      popup_stamp = cluster_source.observed_ns if sample is not None and sample[4] & 7 == 3 else 0
      if qualified_warning and self.sportage_fault_ns:
        self.sportage_popup_sample_ns = popup_stamp
        self.sportage_popup_sample = sample if popup_stamp else None
        return True
      if normal and self.sportage_popup_sample_ns and popup_stamp:
        previous = self.sportage_popup_sample
        delta_ns = popup_stamp - self.sportage_popup_sample_ns
        if delta_ns == 0:
          return True
        if (not active and not self.eps_active and previous is not None and
            40_000_000 <= delta_ns <= 60_000_000 and now_ns <= self.sportage_popup_sample_ns + DISPLAY_RELEASE_NS and
            sample[2] == (previous[2] + 1) % 256 and sample[3:] == previous[3:]):
          return True
      self.sportage_popup_sample_ns = 0
      self.sportage_popup_sample = None
    if active and self.eps_active and 0 < self.request_since_ns <= self.eps_active_since_ns:
      self.popup_last_applied_ns = now_ns
      return True
    return 0 < self.popup_last_applied_ns <= now_ns <= self.popup_last_applied_ns + DISPLAY_RELEASE_NS

  def owns_ccnc_fault_status(self, now_ns, *, display_sample_ns, healthy=False, qualified_warning=False):
    body = self.current(now_ns)
    eps_fresh = 0 < self.eps_observed_ns <= now_ns and now_ns - self.eps_observed_ns <= MAX_AGE_NS
    indication = ((body[4] >> 6) | ((body[5] & 1) << 2)) if body is not None else 7
    normal = body is not None and indication < 4 and not (body[6] & 0xF0 or body[7] >> 4 == 15)
    if (not healthy or body is None or not self.camera_integrity or not eps_fresh or not self.eps_healthy or
        not (normal or (qualified_warning and self._ownership_warning(body)))):
      self.ccnc_last_owned_ns = 0
      return False
    if qualified_warning:
      self.ccnc_last_owned_ns = now_ns
      return True
    last_owned_ns = self.ccnc_last_owned_ns
    if not 0 < last_owned_ns <= now_ns:
      return False
    if now_ns - last_owned_ns <= MAX_AGE_NS:
      return True
    return (last_owned_ns <= display_sample_ns <= last_owned_ns + MAX_AGE_NS and
            display_sample_ns <= now_ns <= display_sample_ns + MAX_AGE_NS)

  def last_fault(self):
    body = self.body
    if body is not None and (body[6] & 0xC0 or body[7] & 0xF0 or ((body[4] >> 6) | ((body[5] & 1) << 2)) >= 4):
      return body
    return None


class CANFDLkasDamping(CANFDLfaStatus):
  def __init__(self, bus, alternate):
    super().__init__(bus)
    self.ADDRESS = 0x110 if alternate else 0x50
    self.LENGTH = 32 if alternate else 16

  def current_damping(self, now_ns):
    body = self.current(now_ns)
    return body[8] if body is not None else None

  def last_fault(self):
    return None


class CANFDClusterStatus(CANFDLfaStatus):
  ADDRESS = 0x1E0
  MAX_AGE_NS = 100_000_000

  def last_fault(self):
    return None
