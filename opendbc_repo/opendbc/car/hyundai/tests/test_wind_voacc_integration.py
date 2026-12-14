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
  assert not pe_aol_qualified(pending.owner.cp)
  assert all(addr != 0x100 for addr, *_ in pending.first_replacement_ids)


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
    assert all(bus == 1 and address in (0xCB, 0x1A0, 0x1E0, 0x730, 0x345, 0x38C) for address, _, bus in sends)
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
      assert bool((acc[8] >> 4) & 7) == (not brake and not cancel)


class Batch(list):
  log_mono_time_ns = 3_000_000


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
