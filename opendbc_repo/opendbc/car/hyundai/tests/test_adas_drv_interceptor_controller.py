import pytest
from opendbc.can import CANPacker
from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.hyundai.adas_drv_interceptor import InterceptorDrive, InterceptorProbe, candidate, qualified
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import Buttons, CAR


@pytest.mark.parametrize('alpha', (False, True))
@pytest.mark.parametrize('alternate', (False, True))
def test_controller_wire_and_startup_bypass(alpha, alternate):
  fp = gen_empty_fingerprint()
  camera_name, camera_addr = ('LKAS_ALT', 0x110) if alternate else ('LKAS', 0x50)
  fp[2].update({0x110: 32, 0x362: 32} if alternate else {0x50: 16, 0x2a4: 24})
  fp[1].update({0x1cf: 8, 0x1a0: 32, 0x130: 16})
  fw = [structs.CarParams.CarFw(ecu='adas', address=0x730, bus=1, fwVersion=b'NE ADRV')]
  cp = CarInterface.get_params(CAR.HYUNDAI_IONIQ_5, fp, fw, alpha, False, False)
  assert candidate(cp, fp, None, alpha=alpha) is None
  fp[0][0x1258] = 64
  assert candidate(cp, fp, None, alpha=alpha) is None
  packer = CANPacker('hyundai_canfd_generated')
  probe = InterceptorProbe(0)
  beat = None
  for tick in (10, 20):
    beat = probe.observe([(tick, [packer.make_can_msg('INTERCEPTOR_HEARTBEAT', 0, {})])], tick)
  selected = candidate(cp, fp, beat, alpha=alpha)
  assert qualified(selected)
  assert not qualified(cp)
  assert CarInterface.startup_owner(selected, (None, None), requested=alpha) is None
  assert not CarInterface.startup_required(selected)
  CarInterface.init(selected, None, None)

  ci = CarInterface(selected)
  ci.CC.interceptor = InterceptorDrive(selected)
  packer = CANPacker('hyundai_canfd_generated')
  cs = ci.CS
  cs.out = structs.CarState(canValid=True, standstill=True, gearShifter='park')
  cc = structs.CarControl()
  def run(now):
    return ci.CC.create_canfd_msgs(True, 5, 60, 0.1, False, cc.hudControl, cs, cc, now)

  assert [frame[0] for frame in run(1_000_000_000)] == [0x1256]
  cs.out.gearShifter = 'drive'
  cs.out.standstill = False
  cc.enabled = cc.latActive = cc.longActive = True
  assert not run(1_020_000_000)

  for now in (1_030_000_000, 1_040_000_000):
    ci.CC.interceptor.observe([(now, [packer.make_can_msg('INTERCEPTOR_HEARTBEAT', 0, {
      'CURRENT_SAFETY_MODE': 5, 'CURRENT_SAFETY_PARAM': 1, 'CURRENT_FEATURE_1': 1, 'CURRENT_FEATURE_2': 1,
      'CURRENT_FEATURE_NAV_SEGMENT': alpha, 'CURRENT_FEATURE_NAV_SEGMENT_UPDATE': alpha, 'CURRENT_FEATURE_NAV_PROFILE': alpha,
    }), packer.make_can_msg(camera_name, 2, {'LKA_SysWrn': 4})])])
  frames = run(1_040_000_000)
  assert [frame[0] for frame in frames] == ([0x1256, 0x12a, camera_addr, 0x1a0] if alpha else [0x1256, 0x12a, camera_addr])
  assert (frames[2][1][7] & 0xf0) == (packer.make_can_msg(camera_name, 2, {'LKA_SysWrn': 4})[1][7] & 0xf0)
  if alpha:
    cs.out.gearShifter = 'park'
    cs.out.standstill = True
    cc.enabled = cc.latActive = cc.longActive = False
    _, payload, bus = next(frame for frame in run(1_050_000_000) if frame[0] == 0x1a0)
    assert bus == 1
    assert payload[3:] == bytes(13) + bytes((0xff, 0xf3, 0x3f)) + bytes(13)
  if not alpha:
    ci.CC.frame = 30
    cc.cruiseControl.cancel = True
    ci.CC.cancel_counter = 100
    button_frames = [frame for frame in run(1_055_000_000) if frame[0] == 0x1cf]
    assert len(button_frames) == 20
    assert all(bus == 1 and (payload[2] & 7) == Buttons.CANCEL for _, payload, bus in button_frames)
    ci.CC.frame += 30
    cc.cruiseControl.cancel = False
    cc.cruiseControl.resume = True
    button_frames = [frame for frame in run(1_060_000_000) if frame[0] == 0x1cf]
    assert len(button_frames) == 20
    assert all(bus == 1 and (payload[2] & 7) == Buttons.RES_ACCEL for _, payload, bus in button_frames)
  assert [frame[0] for frame in run(1_150_000_000)] == ([0x1256] if alpha else [])


@pytest.mark.parametrize('model', (CAR.KIA_EV9, CAR.HYUNDAI_IONIQ_5_PE))
@pytest.mark.parametrize('alpha', (False, True))
def test_angle_controller_when_detected(model, alpha):
  fp = gen_empty_fingerprint()
  fp[2].update({0x110: 32, 0x362: 32})
  fp[1].update({0x35: 32, 0x175: 24, 0xa0: 24, 0xea: 24, 0x1cf: 8, 0x1a0: 32, 0x130: 16})
  stock = CarInterface.get_params(model, fp, [], alpha, False, False)
  assert candidate(stock, fp, None, alpha=alpha) is None
  fp[0][0x1258] = 64
  packer = CANPacker('hyundai_canfd_generated')
  probe = InterceptorProbe(0)
  beat = None
  for tick in (10, 20):
    beat = probe.observe([(tick, [packer.make_can_msg('INTERCEPTOR_HEARTBEAT', 0, {})])], tick)
  selected = candidate(stock, fp, beat, alpha=alpha)
  assert qualified(selected)
  assert CarInterface.startup_owner(selected, (None, None), requested=alpha) is None
  assert not CarInterface.startup_required(selected)
  ci = CarInterface(selected)
  ci.CC.interceptor = InterceptorDrive(selected)
  cs = ci.CS
  cs.out = structs.CarState(canValid=True, gearShifter='drive', vEgo=10, vEgoRaw=10)
  cs.out.cruiseState.available = cs.out.cruiseState.enabled = True
  cc = structs.CarControl(enabled=True, latActive=True, longActive=alpha)
  for now in (1_030_000_000, 1_040_000_000):
    ci.CC.interceptor.observe([(now, [packer.make_can_msg('INTERCEPTOR_HEARTBEAT', 0, {
      'CURRENT_SAFETY_MODE': 5, 'CURRENT_SAFETY_PARAM': 1, 'CURRENT_FEATURE_1': 1, 'CURRENT_FEATURE_2': 1,
      'CURRENT_FEATURE_NAV_SEGMENT': alpha, 'CURRENT_FEATURE_NAV_SEGMENT_UPDATE': alpha, 'CURRENT_FEATURE_NAV_PROFILE': alpha,
    }), packer.make_can_msg('LKAS_ALT', 2, {}), packer.make_can_msg('CCNC_0x161', 0, {'ALERTS_2': 5, 'SOUNDS_2': 6}),
      packer.make_can_msg('CCNC_0x162', 0, {'FAULT_FCA': 3})])])
  sends = ci.CC.create_canfd_msgs(False, 0, 80, 0.1, False, cc.hudControl, cs, cc, 1_040_000_000)
  assert [frame[0] for frame in sends] == [0x1256, 0xcb, 0x110, 0x161, 0x162] + ([0x1a0] if alpha else [])
  assert sends[1][1][3] >> 4 == 2
  assert sends[2][1][12] == 0
  assert sends[4][1][27] & 7 == 3


@pytest.mark.parametrize('heartbeat', ('missing', 'corrupt', 'duplicate', 'advancing'))
def test_niro_affected_firmware_uses_interceptor_only_after_physical_heartbeat(heartbeat):
  fp = gen_empty_fingerprint()
  fp[0].update({0x100: 24, 0x110: 32})
  fp[1].update({0x130: 16, 0x1A0: 32, 0x1BA: 24, 0x1CF: 8})
  fp[2].update({0x110: 32, 0x362: 32})
  fw = [
    structs.CarParams.CarFw(ecu='adas', address=0x730, bus=1, fwVersion=b'\xf1\x00SG2 ADRV 1.00 1.05 220609'),
    structs.CarParams.CarFw(ecu='fwdCamera', address=0x7C4, bus=1,
                           fwVersion=b'\xf1\x00SG2EMFC  AT USA LHD 1.01 1.08 99211-AT000 220531'),
  ]
  stock = CarInterface.get_params(CAR.KIA_NIRO_EV_2ND_GEN, fp, fw, True, False, False)
  assert stock.alphaLongitudinalAvailable and stock.pcmCruise and not stock.openpilotLongitudinalControl
  assert stock.safetyConfigs[0].safetyParam == 0x91
  assert not CarInterface.startup_required(stock)

  selected_beat = None
  if heartbeat != 'missing':
    fp[0][0x1258] = 64
    probe = InterceptorProbe(0)
    packer = CANPacker('hyundai_canfd_generated')
    first = packer.make_can_msg('INTERCEPTOR_HEARTBEAT', 0, {})
    second = first if heartbeat == 'duplicate' else packer.make_can_msg('INTERCEPTOR_HEARTBEAT', 0, {})
    if heartbeat == 'corrupt':
      address, data, bus = second
      second = address, bytes([data[0] ^ 1]) + data[1:], bus
    assert probe.observe([(10, [first])], 10) is None
    selected_beat = probe.observe([(20, [second])], 20)

  selected = candidate(stock, fp, selected_beat, alpha=True)
  if heartbeat != 'advancing':
    assert selected is None
    CarInterface.init(stock, None, None)
    return

  assert selected is not None and qualified(selected)
  assert selected.openpilotLongitudinalControl and not selected.pcmCruise
  assert selected.safetyConfigs[0].safetyParam == 0xD095
  assert not CarInterface.startup_required(selected)
  assert CarInterface.startup_owner(selected, (None, None), requested=True) is None
  CarInterface.init(selected, None, None)
