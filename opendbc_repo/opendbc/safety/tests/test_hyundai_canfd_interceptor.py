from types import SimpleNamespace

import pytest

from opendbc.can import CANPacker
from opendbc.car.structs import CarParams
from opendbc.car.hyundai.adas_drv_interceptor import options
from opendbc.safety.tests.libsafety import libsafety_py as native


@pytest.mark.parametrize('alpha', (False, True))
@pytest.mark.parametrize('alternate', (False, True))
@pytest.mark.parametrize('repeated_heartbeat', (False, True))
def test_interceptor_mode_controls_gated_without_changing_existing_modes(alpha, alternate, repeated_heartbeat):
  n = native.libsafety
  pack = CANPacker('hyundai_canfd_generated')
  can = SimpleNamespace(ACAN=0, ECAN=1)

  def pkt(frame):
    address, data, bus = frame
    return native.make_CANPacket(address, bus, data)

  n.set_alternative_experience(0)
  def option_packet():
    return pkt(options(pack, can, alpha))

  for safety_word in (0x11, 0x15, 0x91, 0x95, 0x811, 0x815):
    assert n.set_safety_hooks(28, safety_word) == 0
    n.init_tests()
    assert not n.safety_tx_hook(option_packet())
  assert n.set_safety_hooks(28, 0xd011 | (4 if alpha else 0) | (0x80 if alternate else 0)) == 0
  n.init_tests()
  n.set_timer(1000)
  def steering():
    return pkt(pack.make_can_msg('LFA', 1, {'StrTqReqVal': 2, 'ActToiSta': 1, 'Damping_Gain': 100}))

  def scc(accel):
    return pkt(pack.make_can_msg('SCC_CONTROL', 1, {'ACCMode': 1, 'aReqRaw': accel, 'aReqValue': accel, 'MainMode_ACC': 1}))

  assert not n.safety_tx_hook(steering())
  assert not n.safety_tx_hook(scc(0))
  assert n.safety_tx_hook(option_packet())
  camera_name = 'LKAS_ALT' if alternate else 'LKAS'
  camera_addr = 0x110 if alternate else 0x50
  assert n.safety_fwd_hook(2, camera_addr) == 0

  def rx(name, bus, fields):
    assert n.safety_rx_hook(pkt(pack.make_can_msg(name, bus, fields))), name

  n.set_timer(2000)
  for name in ('ACCELERATOR', 'TCS', 'WHEEL_SPEEDS', 'MDPS', 'CRUISE_BUTTONS'):
    rx(name, 1, {})
  if not alpha:
    rx('SCC_CONTROL', 1, {'ACCMode': 1})
  rx('LFA', 0, {})
  rx('ADRV_0x160', 1, {})
  n.safety_tick()
  assert n.aol_rx_healthy()
  n.set_controls_allowed(True)
  assert not n.safety_tx_hook(steering())

  for tick in (3000, 13000):
    n.set_timer(tick)
    heartbeat = pkt(pack.make_can_msg('INTERCEPTOR_HEARTBEAT', 0, {
      'CURRENT_SAFETY_MODE': 5, 'CURRENT_SAFETY_PARAM': 1, 'CURRENT_FEATURE_1': 1, 'CURRENT_FEATURE_2': 1,
      'CURRENT_FEATURE_NAV_SEGMENT': alpha, 'CURRENT_FEATURE_NAV_SEGMENT_UPDATE': alpha, 'CURRENT_FEATURE_NAV_PROFILE': alpha,
    }))
    assert n.safety_rx_hook(heartbeat)
    assert bool(n.safety_tx_hook(steering())) == (tick == 13000)
  assert not n.safety_tx_hook(scc(1.0))
  assert not n.safety_tx_hook(scc(4.0))

  # Replacement camera frames must match the latest physical source and
  # exactly one accepted E-CAN torque command.
  rx(camera_name, 2, {'LKA_SysWrn': 4})
  assert not n.safety_tx_hook(pkt(pack.make_can_msg(camera_name, 0, {'StrTqReqVal': 2, 'ActToiSta': 1})))
  assert n.safety_tx_hook(steering())
  assert not n.safety_tx_hook(pkt(pack.make_can_msg(camera_name, 0, {
    'StrTqReqVal': 3, 'ActToiSta': 1, 'LKA_SysWrn': 4,
  })))
  assert n.safety_tx_hook(steering())
  mirror = pkt(pack.make_can_msg(camera_name, 0, {'StrTqReqVal': 2, 'ActToiSta': 1, 'LKA_SysWrn': 4}))
  assert n.safety_tx_hook(mirror)
  assert not n.safety_tx_hook(mirror)
  assert n.safety_fwd_hook(2, camera_addr) == -1
  rx('LFA', 0, {'BCA_Rear_WrnSta': 1})
  assert n.safety_fwd_hook(2, camera_addr) == 0
  assert not n.safety_tx_hook(steering())
  assert not n.safety_tx_hook(scc(1.0))
  rx('LFA', 0, {})
  assert n.safety_tx_hook(steering())
  if repeated_heartbeat:
    n.set_timer(14000)
    assert n.safety_rx_hook(heartbeat)
  else:
    n.set_timer(115000)
  assert n.safety_fwd_hook(2, camera_addr) == 0
  assert not n.safety_tx_hook(steering())
  assert not n.safety_tx_hook(scc(0))


def test_alpha_needs_redirected_scc_and_faults_if_stock_returns():
  n = native.libsafety
  pack = CANPacker('hyundai_canfd_generated')
  can = SimpleNamespace(ACAN=0, ECAN=1)

  def pkt(frame):
    address, data, bus = frame
    return native.make_CANPacket(address, bus, data)

  def rx(name, bus, fields):
    assert n.safety_rx_hook(pkt(pack.make_can_msg(name, bus, fields))), name

  n.set_alternative_experience(0)
  assert n.set_safety_hooks(28, 0xD015) == 0
  n.init_tests()
  n.set_timer(1000)
  rx('SCC_CONTROL', 1, {'ACCMode': 0})
  assert not n.get_relay_malfunction()
  assert n.safety_tx_hook(pkt(options(pack, can, True)))
  heartbeat = {'CURRENT_SAFETY_MODE': 5, 'CURRENT_SAFETY_PARAM': 1,
               'CURRENT_FEATURE_1': 1, 'CURRENT_FEATURE_2': 1,
               'CURRENT_FEATURE_NAV_SEGMENT': 1, 'CURRENT_FEATURE_NAV_SEGMENT_UPDATE': 1,
               'CURRENT_FEATURE_NAV_PROFILE': 1}
  for tick in (2000, 50000, 95000):
    n.set_timer(tick)
    rx('INTERCEPTOR_HEARTBEAT', 0, heartbeat)
  n.set_timer(102000)
  for name in ('ACCELERATOR', 'TCS', 'WHEEL_SPEEDS', 'MDPS', 'CRUISE_BUTTONS', 'ADRV_0x160'):
    rx(name, 1, {})
  rx('LFA', 0, {})
  n.safety_tick()
  assert n.aol_rx_healthy()
  drive = pkt(pack.make_can_msg('SCC_CONTROL', 1, {'ACCMode': 1, 'aReqRaw': 1.0, 'aReqValue': 1.0}))
  neutral = pkt(pack.make_can_msg('SCC_CONTROL', 1, {'aReqRaw': 0, 'aReqValue': 0}))
  rx('SCC_CONTROL', 1, {'ACCMode': 1, 'MainMode_ACC': 1})
  assert not n.safety_tx_hook(neutral)
  rx('SCC_CONTROL', 1, {'ACCMode': 0})
  n.set_controls_allowed(True)
  assert not n.safety_tx_hook(neutral)
  n.set_controls_allowed(False)
  assert not n.safety_tx_hook(drive)
  rx('ACCELERATOR', 1, {'GEAR': 5})
  assert not n.safety_tx_hook(neutral)
  rx('ACCELERATOR', 1, {'GEAR': 0})
  assert n.safety_tx_hook(neutral)
  n.set_controls_allowed(True)
  for tick, counter in ((160000, 10), (181000, 10), (204000, 11)):
    n.set_timer(tick)
    rx('INTERCEPTOR_HEARTBEAT', 0, heartbeat)
    rx('LFA', 0, {})
    for name in ('ACCELERATOR', 'TCS', 'WHEEL_SPEEDS', 'MDPS', 'CRUISE_BUTTONS', 'ADRV_0x160'):
      rx(name, 1, {})
    n.safety_tick()
    assert n.aol_rx_healthy()
    rx('SCC_CONTROL', 0, {'ACCMode': 0, 'COUNTER': counter})
    assert bool(n.safety_tx_hook(drive)) == (counter == 11)
  rx('SCC_CONTROL', 1, {'ACCMode': 0})
  assert n.get_relay_malfunction()
  assert not n.safety_tx_hook(drive)

@pytest.mark.parametrize('word', (0xd491, 0xdc91, 0xd495, 0xdc95))
def test_direct_angle_feedback_and_display_keep_factory_faults(word):
  from opendbc.car.hyundai.adas_drv_interceptor import InterceptorDrive, angle_frames, display_frames

  n = native.libsafety
  n.set_alternative_experience(0)
  assert n.set_safety_hooks(28, word) == 0
  n.init_tests()
  alpha = bool(word & 4)
  packer = CANPacker('hyundai_canfd_generated')
  can = SimpleNamespace(ACAN=0, ECAN=1)
  interceptor = InterceptorDrive(SimpleNamespace(flags=1 << 7, openpilotLongitudinalControl=alpha))
  hud = SimpleNamespace(leadVisible=False, leadDistanceBars=2)
  control = SimpleNamespace(latActive=True, enabled=True, hudControl=hud, cruiseControl=SimpleNamespace(override=False))
  state = SimpleNamespace(steerFaultTemporary=False, steerFaultPermanent=False,
                          vEgo=10., cruiseState=SimpleNamespace(available=True))

  def pkt(frame):
    address, data, bus = frame
    return native.make_CANPacket(address, bus, data)

  def rx(name, bus, fields):
    frame = packer.make_can_msg(name, bus, fields)
    assert n.safety_rx_hook(pkt(frame)), name
    return frame

  n.set_timer(1000)
  assert n.safety_tx_hook(pkt(options(packer, can, alpha)))
  for tick in (2000, 12000):
    n.set_timer(tick)
    rx('INTERCEPTOR_HEARTBEAT', 0, {'CURRENT_SAFETY_MODE': 5, 'CURRENT_SAFETY_PARAM': 1,
                                    'CURRENT_FEATURE_1': 1, 'CURRENT_FEATURE_2': 1,
                                    'CURRENT_FEATURE_NAV_SEGMENT': alpha, 'CURRENT_FEATURE_NAV_SEGMENT_UPDATE': alpha,
                                    'CURRENT_FEATURE_NAV_PROFILE': alpha})
  camera = rx('LKAS_ALT', 2, {'LKA_SysWrn': 4})[1]
  warning = rx('CCNC_0x161', 0, {'ALERTS_2': 5, 'SOUNDS_2': 6})
  faults = rx('CCNC_0x162', 0, {'FAULT_LSS': 3, 'FAULT_FCA': 2})
  interceptor.observe([(12_000_000, [warning, faults])])

  wheels = dict.fromkeys(('WHL_SpdFLVal', 'WHL_SpdFRVal', 'WHL_SpdRLVal', 'WHL_SpdRRVal'), 36)
  for name, values in [('ACCELERATOR', {'GEAR': 5}), ('TCS', {}), ('WHEEL_SPEEDS', wheels),
                       ('MDPS', {}), ('CRUISE_BUTTONS', {}), ('ADRV_0x160', {})]:
    rx(name, 1, values)
  if not alpha:
    rx('SCC_CONTROL', 1, {'ACCMode': 1})
  rx('LFA', 0, {})
  rx('LFA_ALT', 0, {})
  n.safety_tick()
  assert n.aol_rx_healthy()
  direct, feedback = angle_frames(packer, can, True, 0., .5, camera)
  n.set_controls_allowed(False)
  assert not n.safety_tx_hook(pkt(direct))
  n.set_controls_allowed(True)
  n.set_aol_test_heartbeat(True)
  n.aol_set_host_request(1)
  assert n.safety_tx_hook(pkt(direct))
  assert n.safety_tx_hook(pkt(feedback))
  assert not n.safety_tx_hook(pkt(feedback))
  assert n.safety_fwd_hook(2, 0x110) == -1
  assert n.safety_fwd_hook(2, 0x362) == 0
  unsafe, _ = angle_frames(packer, can, True, 360., .5, camera)
  assert not n.safety_tx_hook(pkt(unsafe))
  for frame in display_frames(packer, can, interceptor, 5, 12_000_000, True, control, state, 80, alpha):
    assert n.safety_tx_hook(pkt(frame))
  assert not n.safety_tx_hook(pkt(packer.make_can_msg('CCNC_0x161', 1, {'LFA_ICON': 2})))
  assert not n.safety_tx_hook(pkt(packer.make_can_msg('CCNC_0x162', 1, {'LEAD': 2})))
  rx('LFA_ALT', 0, {'FCA_ESA_ActvSta': 1})
  assert not n.safety_tx_hook(pkt(direct))
  assert n.safety_fwd_hook(2, 0x110) == 0

def test_interceptor_longitudinal_modes_are_closed_in_release():
  release = native.ffi.dlopen(native._build_libsafety(release=True))
  packer = CANPacker('hyundai_canfd_generated')
  address, data, bus = options(packer, SimpleNamespace(ACAN=0, ECAN=1), True)
  message = native.make_CANPacket(address, bus, data)
  for word in (0xD015, 0xD095, 0xD495, 0xDC95):
    release.init_tests()
    assert release.set_safety_hooks(28, word) == 0
    assert not release.safety_config_valid()
    assert not release.safety_tx_hook(message)


def test_ev9_interceptor_checks_independent_angle_and_ordinary_cruise_outputs():
  n = native.libsafety
  try:
    if n.set_safety_hooks(CarParams.SafetyModel.allOutput, 0) != 0:
      pytest.skip('The EV9 interceptor longitudinal profile is debug-only')
    n.set_alternative_experience(32)
    assert n.set_safety_hooks(CarParams.SafetyModel.hyundaiCanfd, 0xDC95) == 0
    n.init_tests()
    n.set_alternative_experience(32)
    n.set_timer(1_000_000)
    packer = CANPacker('hyundai_canfd_generated')
    address, data, bus = options(packer, SimpleNamespace(ACAN=0, ECAN=1), True)
    assert n.safety_tx_hook(native.make_CANPacket(address, bus, data))
    n.set_controls_allowed(False)
    # Interceptor presence alone cannot authorize an angle command or a stock RESUME.
    angle = bytearray(24)
    angle[3] = 0x20
    assert not n.safety_tx_hook(native.make_CANPacket(0xCB, 1, angle))
    resume = bytearray(8)
    resume[2] = 1
    assert not n.safety_tx_hook(native.make_CANPacket(0x1CF, 1, resume))
    assert n.aol_get_permission_mask() == 0
  finally:
    n.set_alternative_experience(0)
    n.set_safety_hooks(0, 0)
