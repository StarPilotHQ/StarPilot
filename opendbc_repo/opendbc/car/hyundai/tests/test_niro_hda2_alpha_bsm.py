import pytest

from opendbc.can import CANPacker
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.hyundai.canfd_stock_aol import qualified_long
from opendbc.car.hyundai.ecu_startup import Outcome
from opendbc.car.hyundai.generic_hda2_startup import GenericHDA2Startup
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.niro_mirror import frame
from opendbc.car.hyundai.values import CAR, niro_hda2_alpha_disables_bsm


def niro_interface(alpha, adas_version=b''):
  fingerprint = gen_empty_fingerprint()
  fingerprint[1].update({0x1BA: 24, 0x1A0: 32, 0x130: 32, 0x1CF: 8})
  fingerprint[2].update({0x110: 32, 0x362: 32})
  firmware = [structs.CarParams.CarFw(ecu=structs.CarParams.Ecu.adas, address=0x730, bus=1, fwVersion=adas_version)]
  cp = CarInterface.get_params(CAR.KIA_NIRO_EV_2ND_GEN, fingerprint, firmware, alpha, False, False)
  cp.carFw = firmware
  return CarInterface(cp)


@pytest.mark.parametrize('alpha', [True, False])
def test_niro_hda2_bsm_tracks_adas_ownership(alpha):
  ci = niro_interface(alpha)
  cp = ci.CP
  assert cp.deprecated.enableBsm and cp.openpilotLongitudinalControl == alpha
  assert niro_hda2_alpha_disables_bsm(cp) == alpha
  ecu = ci.can_parsers[Bus.pt]
  ci.CS.update_canfd(ci.can_parsers)
  assert (0x1BA in ecu.message_states) != alpha
  assert (0x36A in ecu.message_states) == alpha
  assert 0x175 in ecu.message_states


@pytest.mark.parametrize('side_state,detection', [(0x12, (True, False)), (0x0A, (False, True)), (0x1A, (True, True))])
def test_niro_alpha_warns_only_from_fresh_side_packet(side_state, detection):
  ci = niro_interface(True)
  ecs = ci.can_parsers[Bus.pt]
  packer = CANPacker(ecs.dbc_name)
  ts = 10_000_000_000
  frame = packer.make_can_msg("BLINDSPOTS_FRONT_CORNER_2", ecs.bus, {"COUNTER": 2, "SIDE_DETECT_STATE": side_state})
  broken = bytearray(frame[1])
  broken[0] ^= 0x01

  def read(time, can_frame):
    ecs.update([(time, [can_frame])])
    state = ci.CS.update_canfd(ci.can_parsers)
    return state.leftBlindspot, state.rightBlindspot

  assert read(ts - 2, (frame[0], frame[1], ecs.bus + 1)) == (False, False)
  assert read(ts - 1, (frame[0], bytes(broken), ecs.bus)) == (False, False)
  assert read(ts, frame) == detection
  unrelated = packer.make_can_msg("TCS", ecs.bus, {"COUNTER": 1})
  assert read(ts + 100_000_001, unrelated) == (False, False)


@pytest.mark.parametrize('adas_version,expected_param', [(b'\xf1\x00SG2 ADRV 1.00 1.05 220609', 0x1895), (b'other', 0x895)])
def test_niro_mirror_selector_preserves_alpha_long(adas_version, expected_param):
  ci = niro_interface(True, adas_version)
  owner = GenericHDA2Startup(ci.CP, (list, list))
  owner.prepared_cp = ci.CP.to_dict()
  owner.outcome = Outcome.SENT_UNCONFIRMED
  owner.ci = ci
  owner.ready = True
  ci.CP.safetyConfigs[0].safetyParam = 0x895
  ci.CP.alternativeExperience = 32
  expected = ci.CP.to_dict()

  owner.finalize_aol_configuration(ci)

  actual = ci.CP.to_dict()
  assert actual['safetyConfigs'][0]['safetyParam'] == expected_param
  actual['safetyConfigs'][0]['safetyParam'] = 0x895
  assert actual == expected
  assert qualified_long(ci.CP, marked_only=True) and owner.prepared_for(ci.CP)


@pytest.mark.parametrize('side_bits,lamps', [(2, 0), (0x12, 1), (0x0A, 4), (0x1A, 5)])
def test_niro_mirror_frame_changes_only_lamps_and_integrity_fields(side_bits, lamps):
  address, data, bus = frame(87, side_bits)
  assert (address, bus, len(data)) == (0x1BA, 1, 24)
  assert data[16] == lamps
  assert data[3:16] + data[17:] == frame(0, 0)[1][3:16] + frame(0, 0)[1][17:]
  assert data[2] == 87
  assert int.from_bytes(data[:2], 'little') == hkg_can_fd_checksum(address, None, data)


@pytest.mark.parametrize(('gear', 'profile', 'enabled', 'expect_factory_idle'), (
  ('park', 0x1895, False, True),
  ('park', 0x0895, False, False),
  ('drive', 0x1895, False, False),
  ('park', 0x1895, True, False),
))
def test_niro_only_replaces_parked_inactive_scc_with_observed_factory_body(gear, profile, enabled, expect_factory_idle):
  ci = niro_interface(True, b'\xf1\x00SG2 ADRV 1.00 1.05 220609')
  ci.CP.safetyConfigs[0].safetyParam = profile
  ci.CP.alternativeExperience = 32
  ci.CS.update_canfd(ci.can_parsers)
  ci.CS.out = structs.CarState(gearShifter=gear, standstill=True, canValid=True)
  control = structs.CarControl(enabled=enabled, longActive=enabled, hudControl={'setSpeed': 70.833333})
  idle = bytes.fromhex('fef77f64000000000000080000fff33f0e0a000000fe07000000000000')
  for t in (1_000_000_000, 1_010_000_000, 1_020_000_000):
    _, frames = ci.CC.update(control.as_reader(), ci.CS, t)
    for address, data, bus in frames:
      if address != 0x1A0:
        continue
      assert bus == 1 and len(data) == 32
      assert int.from_bytes(data[:2], 'little') == hkg_can_fd_checksum(address, None, data)
      assert (data[3:] == idle) is expect_factory_idle
      if expect_factory_idle:
        assert data[8] == data[12] == 0
  assert any(address == 0x1A0 for address, _, _ in frames)


@pytest.mark.parametrize(('hda2', 'both_firmware_match', 'alpha', 'release'), (
  (True, True, True, False),
  (True, True, False, False),
  (True, True, True, True),
  (True, False, True, False),
  (False, True, True, False),
))
def test_niro_alpha_fault_honors_driver_selection(hda2, both_firmware_match, alpha, release, tmp_path):
  from types import SimpleNamespace
  from unittest.mock import patch
  from opendbc.car.hyundai.canfd_stock_aol import qualified as stock_qualified
  from opendbc.car.hyundai.generic_hda2_startup import required
  from openpilot.selfdrive.car.car_events import CarEvents, EventName
  from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner

  fingerprint = gen_empty_fingerprint()
  fingerprint[int(hda2)].update({0x130: 16, 0x1CF: 8, 0x1BA: 24})
  fingerprint[1 if hda2 else 2][0x1A0] = 32
  if hda2:
    fingerprint[2].update({0x110: 32, 0x362: 32})
  firmware = [
    structs.CarParams.CarFw(ecu=structs.CarParams.Ecu.adas, address=0x730, bus=1,
                           fwVersion=b'\xf1\x00SG2 ADRV 1.00 1.05 220609'),
    structs.CarParams.CarFw(ecu=structs.CarParams.Ecu.fwdCamera, address=0x7C4, bus=1,
                           fwVersion=b'\xf1\x00SG2EMFC  AT USA LHD 1.01 1.08 99211-AT000 220531' if both_firmware_match else b'other'),
  ]
  cp = CarInterface.get_params(CAR.KIA_NIRO_EV_2ND_GEN, fingerprint, firmware, alpha, release, False)
  cp.carFw = firmware
  affected = hda2 and both_firmware_match
  fault = affected and alpha and not release
  assert cp.alphaLongitudinalAvailable == (not release)
  assert cp.openpilotLongitudinalControl == (alpha and not affected and not release)

  ci = CarInterface(cp)
  ci.CS.update_canfd(ci.can_parsers)
  cs = structs.CarState(gearShifter='drive', canValid=True, cruiseState={'available': True, 'enabled': True})
  cc = structs.CarControl(enabled=True, longActive=True, latActive=True)
  events = CarEvents(cp).update(cs, structs.CarState(), cc)
  assert (EventName.accFaulted in events.names) == fault

  if affected:
    assert not required(cp) and not cp.dashcamOnly and cp.deprecated.enableBsm
    assert cp.pcmCruise == (not fault)
    assert (cp.safetyConfigs[0].safetyModel == structs.CarParams.SafetyModel.noOutput) == fault
    assert stock_qualified(cp) == (not fault)
    assert 0x1BA in ci.can_parsers[Bus.pt].message_states
    with patch('opendbc.car.hyundai.interface.disable_ecu') as disable:
      ci.init(cp, list, list)
    disable.assert_not_called()
    if fault:
      ci.CS.out = cs.as_reader()
      _, frames = ci.CC.update(cc.as_reader(), ci.CS, 1_000_000_000)
      assert frames == []

  owner = SimpleNamespace(
    vehicle_params=lambda: cp,
    vehicle_fingerprint=lambda: str(cp.carFingerprint),
    authority=lambda _: True,
    _galaxy=lambda: True,
    params=SimpleNamespace(get_param_path=lambda key: tmp_path / key),
  )
  owner._alpha_long_capability = lambda: FeatureSettingsOwner._alpha_long_capability(owner)
  saved = tmp_path / 'AlphaLongitudinalEnabled'
  saved.write_bytes(b'1' if alpha else b'0')
  (tmp_path / 'IsReleaseBranch').write_bytes(b'1' if release else b'0')
  rows = FeatureSettingsOwner._alpha_long_rows(owner, parked=True)
  if release:
    assert rows == ()
  else:
    row, = rows
    assert row.value == ('On' if alpha else 'Off') and row.available and row.choices == ('Off', 'On')
  assert saved.read_bytes() == (b'1' if alpha else b'0')
