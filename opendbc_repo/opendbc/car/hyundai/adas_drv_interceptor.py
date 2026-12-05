from dataclasses import dataclass

from opendbc.car.hyundai.hyundaicanfd import CanBus, hkg_can_fd_checksum
from opendbc.car import structs
from opendbc.car.hyundai.values import CAR, HyundaiFlags

# notes: SunnyPilot wire protocol by Haibin Wen and DevTekVE, opendbc eb59c0e0.
HEARTBEAT_ADDRESS = 0x1258
HEARTBEAT_SIZE = 64
INTERCEPTOR_MODE = 5
INTERCEPTOR_VERSION = 1
INTERCEPTOR_TORQUE_PREFIX = 0xD000
_REQUIRED = HyundaiFlags.CANFD | HyundaiFlags.EV | HyundaiFlags.CANFD_LKA_STEER_MSG


_ANGLE_BASE = {CAR.HYUNDAI_IONIQ_5_PE: 0x5491, CAR.KIA_EV9: 0x5C91}


def base_safety_param(word):
  return word & 0x7fff if word in (0xd491, 0xd495, 0xdc91, 0xdc95) else word


def _base_profile(cp):
  if cp.flags & HyundaiFlags.CANFD_ANGLE_STEERING:
    return _ANGLE_BASE.get(cp.carFingerprint)
  if cp.flags & ~int(HyundaiFlags.CANFD_LKA_STEER_MSG_ALT | HyundaiFlags.CCNC) != _REQUIRED:
    return None
  return 0x91 if cp.flags & HyundaiFlags.CANFD_LKA_STEER_MSG_ALT else 0x11


def profile_word(base, alpha):
  prefix = 0x8000 if base & 0x4000 else INTERCEPTOR_TORQUE_PREFIX
  return prefix | base | (4 if alpha else 0)


def qualified(cp):
  base = _base_profile(cp)
  return (base is not None and cp.brand == 'hyundai' and
          not (cp.notCar or cp.passive or cp.dashcamOnly) and len(cp.safetyConfigs) == 1 and
          cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.hyundaiCanfd and
          cp.safetyConfigs[0].safetyParam == profile_word(base, cp.openpilotLongitudinalControl) and
          cp.pcmCruise != cp.openpilotLongitudinalControl and
          cp.alternativeExperience in ((0, 32) if base & 0x4000 else (0,)))


def candidate(cp, fingerprint, heartbeat, *, alpha):
  base = _base_profile(cp)
  alternate = bool(base is not None and base & 0x80)
  camera, length = (0x110, 32) if alternate else (0x50, 16)
  if (base is None or not isinstance(heartbeat, InterceptorHeartbeat) or cp.fuzzyFingerprint or
      interceptor_bus(cp, fingerprint) != 0 or fingerprint.get(1, {}).get(0x1CF) != 8 or
      fingerprint.get(2, {}).get(camera) != length or len(cp.safetyConfigs) != 1 or
      cp.safetyConfigs[0].safetyParam != base):
    return None
  result = cp.copy()
  if alpha and cp.carFingerprint == CAR.HYUNDAI_IONIQ_5_PE:
    from opendbc.car.hyundai.ioniq5pe_long_profile import candidate as pe_long_candidate
    result = pe_long_candidate(cp, enabled=True, is_release=False)
    if result is None:
      return None
  elif alpha and cp.carFingerprint == CAR.KIA_EV9:
    from opendbc.car.hyundai.ev9_longitudinal import candidate as ev9_long_candidate
    result = ev9_long_candidate(cp, enabled=True, is_release=False)
    if result is cp:
      return None
  result.alphaLongitudinalAvailable = True
  result.openpilotLongitudinalControl = alpha
  result.pcmCruise = not alpha
  result.safetyConfigs[0].safetyParam = profile_word(base, alpha)
  return result if qualified(result) else None


class InterceptorDrive:
  def __init__(self, cp):
    self.features = 0x4F if cp.openpilotLongitudinalControl else 3
    self.last = None
    self.ack_ns = 0
    self.camera_address = 0x110 if cp.flags & HyundaiFlags.CANFD_LKA_STEER_MSG_ALT else 0x50
    self.camera_size = 32 if self.camera_address == 0x110 else 16
    self.camera = b''
    self.camera_ns = 0
    self.display = {}
    self.lfa_on = False
    self.emergency = {}
    self.stock_lead = None
    self.stock_lead_ns = 0

  def observe(self, can_packets):
    for stamp, frames in can_packets:
      for address, payload, bus in frames:
        if address == self.camera_address and bus == 2:
          valid = len(payload) == self.camera_size and int.from_bytes(payload[:2], 'little') == hkg_can_fd_checksum(
            address, None, bytearray(payload))
          self.camera, self.camera_ns = (payload, stamp) if valid else (b'', 0)
        if bus in (0, 1) and address in (0x12a, 0xcb, 0x160):
          size = 24 if address == 0xcb else 16
          if len(payload) == size and int.from_bytes(payload[:2], 'little') == hkg_can_fd_checksum(
              address, None, bytearray(payload)):
            if address == 0x12a:
              active = bool(payload[7] & 0x0e or payload[8] & 0x31 or payload[11] & 0x1c == 0x0c or
                            payload[11] & 0x20 or payload[12] & 0x20)
            elif address == 0xcb:
              active = bool(payload[7] & 3 or payload[8])
            else:
              active = bool(payload[5])
            self.emergency[address] = stamp, active
        if address == 0x1a0 and bus in (0, 1):
          valid = len(payload) == 32 and int.from_bytes(payload[:2], 'little') == hkg_can_fd_checksum(
            address, None, bytearray(payload))
          if valid:
            dist = (int.from_bytes(payload[3:5], 'little') & 0x7ff) * .1
            relative = ((int.from_bytes(payload[4:6], 'little') >> 3) & 0x1ff) * .1 - 16.4
            self.stock_lead = (dist, relative) if not payload[5] & 0x40 and 0. < dist < 204.6 else None
            self.stock_lead_ns = stamp
        if bus in (0, 1) and address in _DISPLAY_NAMES:
          size = 16 if address == 0x1e0 else 32
          if len(payload) == size and int.from_bytes(payload[:2], 'little') == hkg_can_fd_checksum(
              address, None, bytearray(payload)):
            previous, _, advancing = self.display.get(address, (b'', 0, False))
            advanced = bool(previous and 0 < (payload[2] - previous[2]) % 256 < 128)
            self.display[address] = payload, stamp, advancing or advanced
            if bus == 0 and advanced:
              icon = (payload[5] >> 7) | ((payload[6] & 1) << 1) if address == 0x1e0 else (
                payload[28] & 0xf if address == 0x161 else 0)
              self.lfa_on |= bool(icon)
          else:
            self.display.pop(address, None)
        if address != HEARTBEAT_ADDRESS or bus != 0:
          continue
        beat = decode_heartbeat(address, payload, bus, 0)
        if beat is None or not beat.protocol_active or beat.features != self.features:
          self.last, self.ack_ns = None, 0
        else:
          previous = self.last
          self.last = beat.counter, stamp
          if previous is None or not 0 < (beat.counter - previous[0]) % 256 < 128 or not 0 < stamp - previous[1] <= 100_000_000:
            self.ack_ns = 0
          else:
            self.ack_ns = stamp

  def ready(self, now_ns):
    return 0 < self.ack_ns <= now_ns <= self.ack_ns + 100_000_000

  def camera_current(self, now_ns):
    return self.camera if 0 < self.camera_ns <= now_ns <= self.camera_ns + 30_000_000 else b''

  def display_current(self, address, now_ns):
    raw, stamp, _ = self.display.get(address, (b'', 0, False))
    return raw if 0 < stamp <= now_ns <= stamp + 100_000_000 else b''

  def lfa_press(self, address, frame, now_ns):
    _, _, advancing = self.display.get(address, (b'', 0, False))
    return bool(advancing and self.display_current(address, now_ns) and not self.lfa_on and frame % 50 < 2)

  def lead_current(self, now_ns):
    return self.stock_lead if 0 < self.stock_lead_ns <= now_ns <= self.stock_lead_ns + 100_000_000 else None

  def emergency_active(self, now_ns, *, braking_only=False):
    return any(active and 0 < stamp <= now_ns <= stamp + 100_000_000
               for addr, (stamp, active) in self.emergency.items() if not braking_only or addr == 0x160)


def options(packer, can, alpha):
  return packer.make_can_msg('ADAS_DRV_INTERCEPT_OPT', can.ACAN, {
    'REQUESTED_SAFETY_MODE': INTERCEPTOR_MODE,
    'REQUESTED_SAFETY_PARAM': INTERCEPTOR_VERSION,
    'FEATURE_1': 1, 'FEATURE_2': 1, 'FEATURE_NAV_SEGMENT': int(alpha),
    'FEATURE_NAV_SEGMENT_UPDATE': int(alpha), 'FEATURE_NAV_PROFILE': int(alpha),
  })


def torque_frames(packer, can, requested, torque, enabled, stock_camera, lfa_button=False):
  # notes: SunnyPilot mirrors the approved LFA request in the camera feedback.
  direct = packer.make_can_msg('LFA', can.ECAN, {'LKA_OptUsmSta': 2, 'LKA_SysIndReq': 2 if enabled else 1,
                                                'StrTqReqVal': torque, 'ActToiSta': int(requested), 'Damping_Gain': 100,
                                                'LFA_BUTTON': int(lfa_button)})
  layout = 'LKAS_ALT' if len(stock_camera) == 32 else 'LKAS'
  address, payload, bus = packer.make_can_msg(layout, can.ACAN, {
    'StrTqReqVal': torque, 'ActToiSta': int(requested), 'LFA_BUTTON': int(lfa_button),
  })
  feedback = _camera_feedback(address, payload, stock_camera, {5: 0xfe, 6: 0x3f, 7: 0x01})
  return direct, (address, feedback, bus)


def angle_frames(packer, can, active, angle, gain, stock_camera, lfa_button=False):
  # notes: SunnyPilot's direct LFA_ALT and zero-gain camera angle feedback.
  direct = packer.make_can_msg('LFA_ALT', can.ECAN, {
    'ADAS_ActvACILvl2Sta': 2 if active else 1,
    'ADAS_StrAnglReqVal': angle, 'ADAS_ACIAnglTqRedcGainVal': gain if active else 0,
  })
  address, payload, bus = packer.make_can_msg('LKAS_ALT', can.ACAN, {
    'StrTqReqVal': 0, 'ActToiSta': 0, 'LFA_BUTTON': int(lfa_button), 'Damping_Gain': 100,
    'ADAS_StrAnglReqVal': angle, 'LKAS_ANGLE_ACTIVE': 1, 'ADAS_ACIAnglTqRedcGainVal': 0,
  })
  feedback = _camera_feedback(address, payload, stock_camera, {
    5: 0xfe, 6: 0x3f, 7: 0x01, 8: 0xff, 9: 0x30, 10: 0xfc, 11: 0xff, 12: 0xff,
  })
  return direct, (address, feedback, bus)


_DISPLAY_NAMES = {353: 'CCNC_0x161', 354: 'CCNC_0x162', 480: 'LFAHDA_CLUSTER'}
_DISPLAY_LATERAL = {353: {3: 192, 4: 1, 8: 3, 10: 15, 11: 60, 28: 255, 29: 15}, 354: {}, 480: {3: 128, 5: 128, 6: 1}}
_DISPLAY_LONG = {353: {8: 252, 9: 255, 22: 224, 23: 255, 24: 255, 25: 255, 26: 255}, 354: {8: 255, 9: 255, 10: 127}, 480: {}}


def display_frames(packer, can, interceptor, frame, now_ns, ccnc, control, state, set_speed, accel_active):
  # notes: SunnyPilot's ADAS ECU display transport. Preserve factory warnings and chimes.
  active = bool(control.latActive and not state.steerFaultTemporary and not state.steerFaultPermanent)
  paused = bool(control.enabled and not active)
  lateral_icon = 2 if active else int(paused)

  if not ccnc:
    if raw := interceptor.display_current(0x1e0, now_ns):
      yield _display_frame(packer, can, 0x1e0, raw, {'LFA_ICON': lateral_icon, 'HDA_ICON': int(control.enabled)}, False)
    return

  values = {'LKA_ICON': 4 if active else 3, 'LFA_ICON': lateral_icon, 'CENTERLINE': int(active),
            'LANELINE_LEFT': 6 if active else 0, 'LANELINE_RIGHT': 6 if active else 0,
            'LCA_LEFT_ICON': 2 if active else 0, 'LCA_RIGHT_ICON': 2 if active else 0}
  alpha = interceptor.features == 0x4f
  lead = {}
  if alpha:
    main = state.cruiseState.available
    blinking = control.cruiseControl.override and frame % 100 < 60
    status = 2 if accel_active else 3 if control.enabled and blinking else 1 if main else 0
    track = interceptor.lead_current(now_ns)
    display_lead = (2 if accel_active else int(main)) if control.hudControl.leadVisible and track is not None else 0
    spacing = int(accel_active or (control.enabled and blinking))
    bars = control.hudControl.leadDistanceBars
    follow = (1.25, 1.45, 1.75)[min(2, max(0, bars - 1))]
    target = min(204.6, follow * state.vEgo + min(6., 3.5 + .5 * state.vEgo)) if control.enabled else 204.6
    values.update({'SETSPEED': status, 'SETSPEED_HUD': status, 'HDA_ICON': status,
                   'SETSPEED_SPEED': set_speed if main else 255, 'DISTANCE_SPACING': spacing,
                   'DISTANCE': bars if control.enabled else 4 if main else 0, 'DISTANCE_LEAD': display_lead,
                   'DISTANCE_CAR': 2 if control.enabled else int(main), 'TARGET': spacing, 'TARGET_DISTANCE': target})
    lead = {'LEAD': display_lead, 'LEAD_DISTANCE': track[0] if display_lead else 204.6, 'LEAD_LATERAL': 0}
  if raw := interceptor.display_current(0x161, now_ns):
    yield _display_frame(packer, can, 0x161, raw, values, alpha)
  if raw := interceptor.display_current(0x162, now_ns):
    yield _display_frame(packer, can, 0x162, raw, lead, alpha)


def _display_frame(packer, can, addr, stock, fields, alpha):
  _, payload, bus = packer.make_can_msg(_DISPLAY_NAMES[addr], can.ECAN, fields)
  lateral, longitudinal = _DISPLAY_LATERAL[addr], _DISPLAY_LONG[addr]
  masks = {idx: lateral.get(idx, 0) | longitudinal.get(idx, 0) for idx in lateral.keys() | longitudinal.keys()} if alpha else lateral
  return addr, _camera_feedback(addr, payload, stock, masks), bus


def _camera_feedback(address, payload, stock, owned):
  camera = bytearray(stock)
  camera[2] = payload[2]
  for index, mask in owned.items():
    camera[index] = (camera[index] & ~mask) | (payload[index] & mask)
  camera[:2] = hkg_can_fd_checksum(address, None, camera).to_bytes(2, 'little')
  return bytes(camera)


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
