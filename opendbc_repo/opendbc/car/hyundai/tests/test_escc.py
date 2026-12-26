from collections import Counter
from dataclasses import replace

import pytest

from opendbc.can import CANPacker
from opendbc.car import gen_empty_fingerprint, structs
from opendbc.car.hyundai import classic_long_aol, escc, hyundaican
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.radar_interface import RadarInterface
from opendbc.car.hyundai.tests.test_ordinary_classic_caller import classic_frames
from opendbc.car.hyundai.values import CAR
from opendbc.safety.tests.libsafety import libsafety_py as lib
from openpilot.common.params import Params
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
from openpilot.starpilot.ui.feature_settings_state import row_change
from openpilot.starpilot.vehicle_preferences import VehicleStartupPreferences

PACKER = CANPacker("hyundai_can_generated")
MSG = dict(ACC_ObjStatus=1, ObjValid=1, ACC_ObjDist=23.4, ACC_ObjRelSpd=-3.2, ACC_ObjLatPos=0.5, CF_VSM_Warn_SCC12=2,
           AEB_CmdAct=1, CF_VSM_DecCmdAct_SCC12=1, CR_VSM_DecCmd_SCC12=0.51, FCA_CmdAct=0, CF_VSM_DecCmdAct_FCA11=0,
           CF_VSM_Warn_FCA11=0, CR_VSM_DecCmd_FCA11=0.)


def profile(*, car=CAR.HYUNDAI_SONATA, alpha=True, enabled=True, size=8, bus=0, lda=False):
  fp = gen_empty_fingerprint()
  if size:
    fp[bus][escc.ADDRESS] = size
  if lda:
    fp[0][0x391] = 8
  cp = CarInterface.get_params(car, fp, [], alpha, False, False)
  return escc.prepare(cp, fp, enabled)


def native(cp):
  s = lib.libsafety
  s.set_alternative_experience(cp.alternativeExperience)
  assert s.set_safety_hooks(structs.CarParams.SafetyModel.hyundai, cp.safetyConfigs[0].safetyParam) == 0
  s.init_tests()
  return s


def packet(frame):
  return lib.make_CANPacket(frame[0], frame[2], frame[1])


def scc(cp, msg, accel=0.):
  return hyundaican.create_acc_commands(PACKER, True, accel, 1., 1, structs.CarControl().hudControl, 50, False, False, True, cp,
                                        escc_msg=msg)[1]


def test_parked_setting_and_actual_preferences(tmp_path):
  params = Params(str(tmp_path))
  cp = profile(alpha=False)
  owner = FeatureSettingsOwner(params, lambda _: True, vehicle_fingerprint=lambda: cp.carFingerprint,
                               vehicle_params=lambda: cp, configuration_vehicle=lambda: True)
  rows = owner.snapshot("vehicle", parked=True, system_long=False, lateral_context=True, metric=True).rows
  row = next(r for r in rows if r.key == "RedneckCruise")
  assert row.label == "Redneck Cruise" and row.default_value == row.value == "Off"
  from openpilot.starpilot.ui.vehicle_bool import confirmation_question
  request = row_change(row)
  assert "ESCC" in confirmation_question(request) and "StarPilot controls acceleration and braking" in confirmation_question(request)
  assert not owner.apply(request)
  assert owner.apply(replace(request, confirmation=True))
  prefs = VehicleStartupPreferences.read(params, enabled=True)
  cp = prefs.prepare(profile(enabled=False, size=0), fingerprints={0: {escc.ADDRESS: 8}})
  assert escc.selected(cp) and not cp.radarUnavailable
  assert not CarInterface.startup_required(cp)
  assert CarInterface.startup_owner(cp, None, requested=True) is None
  CarInterface.init(cp, None, None)
  CarInterface.deinit(cp, None, None)


def test_requires_both_choices_and_correct_hardware():
  for cp in (profile(alpha=False), profile(size=0), profile(size=7), profile(bus=2), profile(enabled=False)):
    assert not escc.selected(cp) and cp.pcmCruise and not cp.openpilotLongitudinalControl
    assert not cp.safetyConfigs[0].safetyParam & escc.MARKER
  for address in (0x420, 0x421, 0x389, 0x50A):
    stock = escc.prepare(profile(), {0: {escc.ADDRESS: 8, address: 8}}, True)
    assert stock.pcmCruise and not stock.openpilotLongitudinalControl and not stock.safetyConfigs[0].safetyParam & escc.MARKER
  ordinary = profile(enabled=False, size=0)
  assert not escc.selected(ordinary) and ordinary.openpilotLongitudinalControl and CarInterface.startup_required(ordinary)
  for car in (CAR.KIA_FORTE_2019_NON_SCC, CAR.KIA_EV6, CAR.HYUNDAI_ELANTRA_HEV_2024, CAR.HYUNDAI_KONA_EV_2022):
    assert not escc.eligible(profile(car=car))


def test_raw_escc_to_carstate_controller_and_radar():
  cp = profile()
  assert escc.selected(cp)
  ci, radar = CarInterface(cp), RadarInterface(cp)
  ci.update([])
  counts = Counter()
  cc = structs.CarControl().as_reader()
  for tick in range(110):
    now = (tick + 100) * 10_000_000
    frames = [f for f in classic_frames(ci, tick) if f[0] != escc.ADDRESS]
    if tick < 100 and tick % 2 == 0:
      frames.append(PACKER.make_can_msg("ESCC", 0, MSG if tick >= 40 else dict(MSG, AEB_CmdAct=0, CF_VSM_DecCmdAct_SCC12=0,
                                                                          CR_VSM_DecCmd_SCC12=0)))
    packets = [(now, frames)]
    state = ci.update(packets)
    _, sends = ci.apply(cc, now)
    data = radar.update(packets)
    if 20 <= tick < 100:
      assert state.canValid
      assert state.stockAeb == (tick >= 40) and state.stockFcw == (tick < 40)
      counts.update(f[0] for f in sends)
      if tick % 2 == 0:
        point, = data.points
        assert (point.dRel, point.vRel, point.yRel) == pytest.approx((23.4, -3.2, 0.5))
        out = next(f[1] for f in sends if f[0] == 0x421)
        assert out[2] == (51 if tick >= 40 else 0)
    assert not {f[0] for f in sends} & {0x38D, 0x483, 0x7D0}
    if tick >= 106:
      assert not data.points and data.errors.canError
      assert not {f[0] for f in sends} & {0x420, 0x421, 0x389, 0x50A, 0x4A2}
  assert [counts[a] for a in (0x420, 0x421, 0x389, 0x50A, 0x4A2)] == [40, 40, 40, 4, 0]


@pytest.mark.parametrize("aol,lda", [(False, False), (True, False), (True, True)])
def test_only_fresh_physical_braking_may_be_relayed(aol, lda):
  cp = profile(lda=lda)
  if aol:
    cp.alternativeExperience = 32
    cp.safetyConfigs[0].safetyParam = classic_long_aol.aol_word(cp)
  assert escc.selected(cp)
  s = native(cp)
  s.set_timer(1_000)
  out = packet(scc(cp, MSG, 1.))
  assert not s.safety_tx_hook(out)
  frame = PACKER.make_can_msg("ESCC", 0, MSG)
  s.safety_rx_hook(lib.make_CANPacket(escc.ADDRESS, 2, frame[1]))
  s.safety_rx_hook(lib.make_CANPacket(escc.ADDRESS, 0, frame[1][:7]))
  assert not s.safety_tx_hook(out)
  assert s.safety_rx_hook(packet(frame))
  assert s.safety_tx_hook(out)
  for key in ("AEB_CmdAct", "CF_VSM_DecCmdAct_SCC12", "CF_VSM_Warn_SCC12", "CR_VSM_DecCmd_SCC12"):
    assert not s.safety_tx_hook(packet(scc(cp, dict(MSG, **{key: 0}))))
  for address in (0x38D, 0x483, 0x7D0, escc.ADDRESS):
    assert not s.safety_tx_hook(lib.make_CANPacket(address, 0, bytes(8)))
  assert not s.safety_tx_hook(lib.make_CANPacket(0x4A2, 0, bytes(2)))
  s.set_timer(61_001)
  assert not s.safety_tx_hook(out)
  assert not native(profile(enabled=False, size=0)).safety_tx_hook(out)


def test_no_lead_and_malformed_or_lost_source():
  ri = RadarInterface(profile())
  for t, frame in enumerate(((0x2AB, bytes(7), 0), (0x2AB, bytes(8), 2))):
    data = ri.update([(1_000_000_000 + t * 20_000_000, [frame])])
    assert data.errors.canError and not data.points
  for t, status in enumerate((1, 0, 1)):
    data = ri.update([(1_100_000_000 + t * 20_000_000, [PACKER.make_can_msg("ESCC", 0, dict(MSG, ACC_ObjStatus=status))])])
    assert not data.errors.canError
    assert [p.trackId for p in data.points] == ([t // 2] if status else [])


def test_nexo_preserves_its_accelerator_source():
  cp = profile(car=CAR.HYUNDAI_NEXO_1ST_GEN)
  assert escc.selected(cp) and cp.safetyConfigs[0].safetyParam == 0x184
  s = native(cp)
  for gas in (1, 0):
    assert s.safety_rx_hook(packet(PACKER.make_can_msg("FCEV_ACCELERATOR", 0, {"ACCELERATOR_PEDAL": gas})))
    assert bool(s.get_gas_pressed_prev()) == bool(gas)


@pytest.mark.parametrize("stop", ["cancel", "brake", "relay"])
def test_escc_physical_engagement_and_withdrawal(stop):
  from opendbc.safety.tests.test_hyundai_classic_long_aol import ClassicLongAolFixture

  f = ClassicLongAolFixture()
  f.setUp()
  try:
    cp = profile(lda=True)
    cp.alternativeExperience = 32
    cp.safetyConfigs[0].safetyParam = classic_long_aol.aol_word(cp)
    word = cp.safetyConfigs[0].safetyParam
    f.reset(word)
    s = f.safety
    neutral = dict.fromkeys(MSG, 0)
    for b in [0] * 6 + [2, 0]:
      assert f.rx("ESCC", neutral)
      f.feed(word, button=b)
    assert f.request(3) == 3
    request = packet(scc(cp, neutral, 0.5))
    assert s.safety_tx_hook(request)
    if stop == "cancel":
      f.feed(word, button=4)
    elif stop == "brake":
      assert f.rx("TCS13", {"AliveCounterTCS": f.counter % 8, "DriverOverride": 2}, integrity=True)
    else:
      f.rx("SCC11", {})
      assert s.get_relay_malfunction()
    assert not s.safety_tx_hook(request)
    assert not f.request(3) & 2
  finally:
    f.tearDown()
