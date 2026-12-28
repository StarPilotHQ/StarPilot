from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.hyundai import ioniq5pe_long_profile as profile
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.ioniq5pe_startup import Phase, WindPendingStartup
from opendbc.car.hyundai.values import CAR, EV6_2026_HDA2_CAMERA_FW, EV6_2026_HDA2_RADAR_FW


def stock():
  fp = gen_empty_fingerprint()
  fp[1].update({0x35: 32, 0xa0: 24, 0xea: 24, 0x175: 24, 0x1a0: 32, 0x1cf: 8})
  fp[2].update({0x110: 32, 0x362: 32})
  fw = [structs.CarParams.CarFw(ecu="fwdCamera", address=0x7c4, fwVersion=EV6_2026_HDA2_CAMERA_FW),
        structs.CarParams.CarFw(ecu="fwdRadar", address=0x7d0, fwVersion=EV6_2026_HDA2_RADAR_FW)]
  fw.append(structs.CarParams.CarFw(ecu=structs.CarParams.Ecu.adas, address=0x730,
                                   fwVersion=b'\xf1\x00CV1 FBL6 1.00 1.03 250923'))
  cp = CarInterface.get_params(CAR.KIA_EV6_2025, fp, fw, False, False, False)
  cp.carFw = fw

  cp.alphaLongitudinalAvailable = True
  return cp


def test_wind_profile_minimal_and_factory_off():
  cp = stock()
  before = cp.to_dict()
  assert profile.candidate(cp, enabled=False, is_release=False) is None
  assert profile.candidate(cp, enabled=True, is_release=True) is None
  assert cp.to_dict() == before and cp.pcmCruise
  assert CarInterface.startup_owner(cp, (Mock(), Mock()), requested=False) is None
  pending = CarInterface.startup_owner(cp, (Mock(), Mock()), requested=True)
  assert isinstance(pending, WindPendingStartup)
  assert pending.owner.cp.radarUnavailable
  assert pending.owner.cp.safetyConfigs[0].safetyParam == 0x7895
  assert pending.owner.cp.openpilotLongitudinalControl and not pending.owner.cp.pcmCruise
  from opendbc.car.hyundai.pe_long_aol import qualified as pe_aol_qualified
  assert pe_aol_qualified(pending.owner.cp)
  assert not pe_aol_qualified(pending.owner.cp, marked_only=True)
  marked = profile.copy_cp(pending.owner.cp)
  marked.alternativeExperience = 32
  assert pe_aol_qualified(marked, marked_only=True)
  marked.fuzzyFingerprint = True
  assert not pe_aol_qualified(marked)
  marked.fuzzyFingerprint = False
  marked.alternativeExperience = 33
  assert not pe_aol_qualified(marked)
  assert (0x100, 0, 24) in pending.first_replacement_ids


WIND_TX = {(1, 0xCB), (1, 0x1A0), (1, 0x1E0), (1, 0x730), (1, 0x345), (1, 0x38C), (0, 0x100), (0, 0x500), (2, 0x100), (2, 0x500),
           (1, 0x160), (1, 0x161), (1, 0x162), (1, 0x1BA), (1, 0x1E5), (1, 0x1EA), (1, 0x200), (1, 0x1DA)}
PARKED_ADRV = {
  0x100: (1, "000000000000210000000000fb02000070ffff0008000000"),
  0x500: (20, "00000000000000000000000000000000"),
  0x160: (2, "0000000000000000fffc0100a8001000"),
  0x161: (5, "000000c000000000c0fff0c003000040000000000000000000ff000000000000"),
  0x162: (5, "0000002700000000c0ff00000000000000000000000000000000000000000000"),
  0x1BA: (5, "0000000000000088020000000000000000010000000000ff"),
  0x1E5: (5, "00000000000000000000220300000080"),
  0x1EA: (5, "000000080000000000000000000000ff000000000000000000000000000f0f00"),
  0x200: (5, "0000000c401b0000"),
  0x1DA: (100, "0000002200310000000000000000000000000000000000000000000000000000"),
}


def check_parked_adrv(sends, frame, *, parked):
  acan = (0x100, 0x500)
  got = {(address, bus): data for address, data, bus in sends if address in PARKED_ADRV}
  want = {(address, bus) for address, (period, _) in PARKED_ADRV.items() if frame % period == 0
          for bus in ((0, 2) if address in acan else (1,)) if parked or address not in acan}
  assert set(got) == want and len(got) == len([1 for address, _, _ in sends if address in PARKED_ADRV])
  for (address, _), data in got.items():
    period, body = PARKED_ADRV[address]
    assert data[2] == (frame // period) & 0xFF and data[3:] == bytes.fromhex(body)[3:]
    assert int.from_bytes(data[:2], "little") == hkg_can_fd_checksum(address, None, bytearray(data))


def test_wind_acan_heartbeat_only_while_parked():
  cp = profile.candidate(stock(), enabled=True, is_release=False)
  ci = CarInterface(cp)
  ci.CC.pe_startup = SimpleNamespace(handed_off=True, can_emit=lambda _: True)
  ci.CS.out = structs.CarState(canValid=True, standstill=True, gearShifter="park",
                               cruiseState={"available": True}).as_reader()
  control = structs.CarControl()
  for frame in range(201):
    _, sends = ci.CC.update(control.as_reader(), ci.CS, 1_000_000_000 + 10_000_000*frame)
    assert all((bus, address) in WIND_TX for address, _, bus in sends)
    check_parked_adrv(sends, frame, parked=True)


@pytest.mark.parametrize("brake,cancel", [(False, False), (True, False), (False, True)])
def test_host_wind_only_sends_supported_frames(brake, cancel):
  cp = profile.candidate(stock(), enabled=True, is_release=False)
  ci = CarInterface(cp)
  ci.CC.pe_startup = SimpleNamespace(handed_off=True, can_emit=lambda _: True)
  state = structs.CarState(canValid=True, vEgoRaw=4., vEgo=4., gearShifter="drive",
                          brakePressed=brake, cruiseState={"available": True})
  ci.CS.out = state.as_reader()
  control = structs.CarControl(enabled=True, longActive=True)
  control.cruiseControl.cancel = cancel
  control.actuators.accel = .5
  control.actuators.longControlState = structs.CarControl.Actuators.LongControlState.pid
  for frame in range(41):
    _, sends = ci.CC.update(control.as_reader(), ci.CS, 1_000_000_000 + 10_000_000*frame)
    assert all((bus, address) in WIND_TX for address, _, bus in sends)
    check_parked_adrv(sends, frame, parked=False)
    cluster = [data for address, data, _ in sends if address == 0x1E0]
    if frame % 5 == 0:
      assert len(cluster) == 1
      assert cluster[0][2:] == bytes((frame // 5, 2)) + bytes(12)
      assert int.from_bytes(cluster[0][:2], "little") == hkg_can_fd_checksum(0x1E0, None, bytearray(cluster[0]))
    else:
      assert not cluster
    keepalives = {address: data for address, data, _ in sends if address in (0x345, 0x38C)}
    if frame % 20 == 0:
      assert {address: data[2:] for address, data in keepalives.items()} == {
        0x345: bytes((frame // 20,)) + bytes.fromhex("1500560000"),
        0x38C: bytes((frame // 20, 0xF7, 0x9F)) + bytes(27),
      }
      for address, data in keepalives.items():
        assert int.from_bytes(data[:2], "little") == hkg_can_fd_checksum(address, None, bytearray(data))
    else:
      assert not keepalives
    if frame % 2 == 0:
      acc = next(data for address, data, _ in sends if address == 0x1a0)
      assert bool((acc[8] >> 4) & 7) == (not brake)


@pytest.mark.parametrize("gas,long_active,mode", [(True, False, 2), (False, False, 0), (False, True, 1), (True, True, 2)])
def test_wind_gas_override_keeps_acc_mode(gas, long_active, mode):
  cp = profile.candidate(stock(), enabled=True, is_release=False)
  ci = CarInterface(cp)
  ci.CC.pe_startup = SimpleNamespace(handed_off=True, can_emit=lambda _: True)
  ci.CS.out = structs.CarState(canValid=True, vEgoRaw=15., vEgo=15., gearShifter="drive", gasPressed=gas,
                               cruiseState={"available": True}).as_reader()
  control = structs.CarControl(enabled=True, longActive=long_active)
  control.cruiseControl.override = not long_active
  control.actuators.accel = .5
  control.actuators.longControlState = structs.CarControl.Actuators.LongControlState.pid
  for frame in range(100):
    _, sends = ci.CC.update(control.as_reader(), ci.CS, 1_000_000_000 + 10_000_000*frame)
    for data in (data for address, data, _ in sends if address == 0x1a0):
      assert (data[8] >> 4) & 7 == mode
      if mode != 1:
        assert ((data[17] & 7) << 8 | data[16]) == 1023 and ((data[18] << 4) | (data[17] >> 4)) == 1023


def test_wind_echoed_acc_request_cancel_keeps_acc_active():
  cp = profile.candidate(stock(), enabled=True, is_release=False)
  ci = CarInterface(cp)
  ci.CC.pe_startup = SimpleNamespace(handed_off=True, can_emit=lambda _: True)
  ci.CS.out = structs.CarState(canValid=True, vEgoRaw=15., vEgo=15., gearShifter="drive",
                               cruiseState={"available": True, "enabled": True}).as_reader()
  control = structs.CarControl(enabled=True, longActive=True)
  control.cruiseControl.cancel = True
  control.actuators.accel = .5
  control.actuators.longControlState = structs.CarControl.Actuators.LongControlState.pid
  frames = []
  for frame in range(100):
    _, sends = ci.CC.update(control.as_reader(), ci.CS, 1_000_000_000 + 10_000_000*frame)
    frames += [data for address, data, _ in sends if address == 0x1a0]
  assert frames and all((data[8] >> 4) & 7 == 1 for data in frames)
  assert ((frames[-1][17] & 7) << 8 | frames[-1][16]) - 1023 > 0


def test_wind_stop_request_keeps_braking_until_held():
  cp = profile.candidate(stock(), enabled=True, is_release=False)
  ci = CarInterface(cp)
  ci.CC.pe_startup = SimpleNamespace(handed_off=True, can_emit=lambda _: True)
  ci.CS.out = structs.CarState(canValid=True, vEgoRaw=.2, vEgo=.2, gearShifter="drive",
                               cruiseState={"available": True, "enabled": True}).as_reader()
  control = structs.CarControl(enabled=True, longActive=True)
  control.cruiseControl.cancel = True
  control.actuators.accel = -1.
  control.actuators.longControlState = structs.CarControl.Actuators.LongControlState.stopping
  frames = []
  for frame in range(300):
    _, sends = ci.CC.update(control.as_reader(), ci.CS, 1_000_000_000 + 10_000_000*frame)
    frames += [data for address, data, _ in sends if address == 0x1a0]
  stop_req = [data for data in frames if (data[8] >> 4) & 7 == 1 and data[23] & 1]
  assert len(stop_req) > len(frames) // 2
  assert all(((data[17] & 7) << 8 | data[16]) - 1023 < 0 for data in stop_req)


@pytest.mark.parametrize("gas,brake,active", [(False, False, True), (True, False, True), (False, True, False)])
def test_wind_keeps_steering_under_gas(gas, brake, active):
  cp = profile.candidate(stock(), enabled=True, is_release=False)
  ci = CarInterface(cp)
  ci.CC.pe_startup = SimpleNamespace(handed_off=True, can_emit=lambda _: True)
  ci.CS.out = structs.CarState(canValid=True, vEgoRaw=15., vEgo=15., gearShifter="drive", gasPressed=gas, brakePressed=brake,
                               cruiseState={"available": True}).as_reader()
  control = structs.CarControl(enabled=True, latActive=True, longActive=not gas)
  control.actuators.steeringAngleDeg = 1.
  for frame in range(20):
    _, sends = ci.CC.update(control.as_reader(), ci.CS, 1_000_000_000 + 10_000_000*frame)
  lfa = [data for address, data, _ in sends if address == 0xcb]
  assert lfa and ((lfa[-1][3] >> 4) == 2) == active


class Batch(list):
  log_mono_time_ns = 3_000_000


@pytest.mark.parametrize('torque,pressed,low,high', (
  (lambda i: 160. if i // 12 % 2 else -160., False, .7, .85),
  (lambda i: 200., False, .4, .6),
  (lambda i: -600., True, 0., .2),
))
def test_wind_turn_gain_ignores_sensor_ringing_but_yields_to_driver(torque, pressed, low, high):
  cp = profile.candidate(stock(), enabled=True, is_release=False)
  ci = CarInterface(cp)
  ci.CC.pe_startup = SimpleNamespace(handed_off=True, can_emit=lambda _: True)
  ci.CS.out.canValid = True
  ci.CS.out.gearShifter = structs.CarState.GearShifter.drive
  ci.CS.out.vEgo = ci.CS.out.vEgoRaw = 8.
  control = structs.CarControl(enabled=True, latActive=True, longActive=True)
  for frame in range(400):
    ringing = frame >= 250
    ci.CS.out.steeringTorque = torque(frame) if ringing else 0.
    ci.CS.out.steeringPressed = pressed and ringing
    ci.CC.update(control.as_reader(), ci.CS, 1_000_000_000 + 10_000_000*frame)
    if frame == 249:
      assert ci.CC.angle_gain_last == pytest.approx(.848)
    if frame >= 330:
      assert low <= ci.CC.angle_gain_last <= high


@pytest.mark.parametrize("live", [False, True])
def test_restore_requires_actual_fresh_factory_scc(live):
  cp = stock()
  candidate = profile.candidate(cp, enabled=True, is_release=False)
  raw = bytearray(32)
  raw[:2] = hkg_can_fd_checksum(0x1a0, None, raw).to_bytes(2, "little")
  batch = Batch([(0x1a0, bytes(raw), 1)])
  timing = iter((0., .1, .4, .5))
  stamp = iter((2_000_000, 4_000_000, 5_000_000, 6_000_000))
  recv = Mock(return_value=[batch] if live else [])
  exchange = Mock(return_value=True)
  owner = WindPendingStartup(candidate, (recv, Mock()), stock_cp=cp,
                              clock=lambda: next(timing), boot_clock=lambda: next(stamp), exchange=exchange)
  owner.session_attempted = owner.takeover_attempted = True
  owner.diagnostic_admission = lambda: True
  assert owner._restore() == live
  assert owner.owner.phase is (Phase.RESTORED if live else Phase.ABORT)
  assert [call.args[-2] for call in exchange.call_args_list] == [b"\x10\x03", b"\x28\x00\x01", b"\x10\x01"]

def test_wind_alpha_selects_vision_without_reading_the_saved_toggle():
  from openpilot.starpilot.longitudinal.voacc import selected

  params = Mock()
  params.get_param_path.side_effect = AssertionError("Wind Alpha Long should not read UseVOACC")
  cp = stock()
  assert not selected(params, cp)
  candidate = profile.candidate(cp, enabled=True, is_release=False)
  assert selected(params, candidate)
