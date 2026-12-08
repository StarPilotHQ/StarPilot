import unittest

from opendbc.can import CANPacker, CANParser
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.fw_versions import match_fw_to_car
from opendbc.car.hyundai.carcontroller import CarController
from opendbc.car.hyundai.carstate import CarState, get_non_scc_cruise_signals
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.radar_interface import RadarInterface, get_radar_can_parser
from opendbc.car.hyundai.values import CAR, DBC, HyundaiFlags, HyundaiSafetyFlags
from opendbc.car.hyundai.fingerprints import FW_VERSIONS
from opendbc.car.structs import CarParams


NON_SCC_CARS = (
  CAR.GENESIS_G70_2021_NON_SCC, CAR.HYUNDAI_BAYON_1ST_GEN_NON_SCC,
  CAR.HYUNDAI_ELANTRA_2022_NON_SCC, CAR.HYUNDAI_ELANTRA_HEV_2022_NON_SCC,
  CAR.HYUNDAI_KONA_EV_NON_SCC, CAR.HYUNDAI_KONA_NON_SCC,
  CAR.KIA_CEED_PHEV_2022_NON_SCC, CAR.KIA_FORTE_2019_NON_SCC,
  CAR.KIA_FORTE_2021_NON_SCC, CAR.KIA_SELTOS_2023_NON_SCC,
)


def params(candidate, fingerprint=None, car_fw=None, alpha_long=True):
  return CarInterface.get_params(candidate, fingerprint or gen_empty_fingerprint(), car_fw or [], alpha_long, False, False)


class TestNonSccFamily(unittest.TestCase):
  def test_forte_sender_preserves_original_torque_scale_and_sibling_limits(self):
    cases = ((CAR.KIA_FORTE_2019_NON_SCC, 255), (CAR.KIA_FORTE_2021_NON_SCC, 255),
             (CAR.KIA_FORTE, 255), (CAR.HYUNDAI_KONA_NON_SCC, 270), (CAR.KIA_SELTOS_2023_NON_SCC, 384))
    for candidate, maximum in cases:
      for request in (-1., -.5, .5, 1.):
        with self.subTest(candidate=candidate, request=request):
          cp = params(candidate, alpha_long=False)
          state = CarState(cp)
          state.out = state.update(state.get_can_parsers(cp))
          controller = CarController(DBC[candidate], cp)
          parser = CANParser(DBC[candidate][Bus.pt], [('LKAS11', 100)], 0)
          control = structs.CarControl()
          control.latActive = True
          control.actuators.torque = request
          previous = 0
          for frame in range(180):
            stamp = 1_000_000_000 + frame * 10_000_000
            _, sent = controller.update(control.as_reader(), state, stamp)
            parser.update((stamp, sent))
            torque = parser.vl['LKAS11']['CR_Lkas_StrToqReq']
            self.assertLessEqual(abs(torque), maximum)
            self.assertGreaterEqual(torque * request, 0)
            self.assertLessEqual(abs(torque - previous), 3)
            previous = torque
          self.assertEqual(torque, round(request * maximum))
          self.assertTrue(parser.vl['LKAS11']['CF_Lkas_ActToi'])
          control.latActive = False
          _, sent = controller.update(control.as_reader(), state, stamp + 10_000_000)
          parser.update((stamp + 10_000_000, sent))
          self.assertEqual(parser.vl['LKAS11']['CR_Lkas_StrToqReq'], 0)
          self.assertFalse(parser.vl['LKAS11']['CF_Lkas_ActToi'])

  def test_all_ten_have_stock_longitudinal_ownership_and_lateral_only_controller(self):
    for candidate in NON_SCC_CARS:
      for alpha_long in (False, True):
        with self.subTest(candidate=candidate, alpha_long=alpha_long):
          cp = params(candidate, alpha_long=alpha_long)
          self.assertTrue(cp.flags & HyundaiFlags.NON_SCC)
          self.assertFalse(cp.alphaLongitudinalAvailable)
          self.assertFalse(cp.openpilotLongitudinalControl)
          self.assertTrue(cp.pcmCruise)
          self.assertTrue(cp.safetyConfigs[-1].safetyParam & HyundaiSafetyFlags.NON_SCC)
          self.assertFalse(cp.safetyConfigs[-1].safetyParam & HyundaiSafetyFlags.LONG)
          state = CarState(cp)
          parsers = state.get_can_parsers(cp)
          state.out = state.update(parsers)
          controller = CarController(DBC[cp.carFingerprint], cp)
          control = structs.CarControl()
          control.enabled = control.latActive = control.longActive = True
          _, sent = controller.update(control.as_reader(), state, 1_000_000_000)
          self.assertFalse({0x420, 0x421, 0x50A, 0x389, 0x38D, 0x483} & {addr for addr, _, _ in sent})

  def test_fuel_architectures_decode_actual_cruise_frames(self):
    families: tuple[tuple[str, dict[str, dict[str, float]]], ...] = (
      (CAR.KIA_FORTE_2021_NON_SCC, {"EMS16": {"CRUISE_LAMP_M": 1, "CRUISE_LAMP_S": 1},
                                     "LVR12": {"CF_Lvr_CruiseSet": 72}}),
      (CAR.HYUNDAI_ELANTRA_HEV_2022_NON_SCC,
       {"E_CRUISE_CONTROL": {"CRUISE_LAMP_M": 1, "CRUISE_LAMP_S": 1}, "ELECT_GEAR": {"SLC_SET_SPEED": 72}}),
      (CAR.HYUNDAI_KONA_EV_NON_SCC,
       {"LABEL11": {"CC_React": 1}, "EMS12": {"ACC_ACT": 1}, "E_EMS11": {"Cruise_Limit_Target": 72}}),
    )
    for candidate, messages in families:
      with self.subTest(candidate=candidate):
        cp = params(candidate)
        state = CarState(cp)
        parsers = state.get_can_parsers(cp)
        pt = parsers[Bus.pt]
        names = set(get_non_scc_cruise_signals(cp.flags)[::2])
        self.assertTrue(names <= set(pt.vl))
        self.assertNotIn("SCC12", names)
        packer = CANPacker(DBC[candidate][Bus.pt])
        frames = [packer.make_can_msg(name, 0, values) for name, values in messages.items()]
        self.assertEqual(pt.update((1_000_000_000, frames)), {frame[0] for frame in frames})
        out = state.update(parsers)
        self.assertTrue(out.cruiseState.available)
        self.assertTrue(out.cruiseState.enabled)
        self.assertAlmostEqual(out.cruiseState.speed, 20.0, places=4)
        self.assertFalse(out.accFaulted)
        self.assertFalse(out.cruiseState.standstill)
        self.assertFalse(out.cruiseState.nonAdaptive)

  def test_fca_source_and_lda_require_observed_configuration(self):
    fingerprint = gen_empty_fingerprint()
    fingerprint[1][0x602] = 8
    fingerprint[0][0x391] = 8
    kona = params(CAR.HYUNDAI_KONA_NON_SCC, fingerprint)
    self.assertTrue(kona.flags & HyundaiFlags.NON_SCC_RADAR_FCA)
    self.assertFalse(kona.radarUnavailable)
    self.assertTrue(kona.safetyConfigs[-1].safetyParam & HyundaiSafetyFlags.HAS_LDA_BUTTON)
    parsers = CarState(kona).get_can_parsers(kona)
    self.assertIn("FCA11", parsers[Bus.pt].vl)
    self.assertNotIn("FCA11", parsers[Bus.cam].vl)
    state = CarState(kona)
    state.update(parsers)
    self.assertIsNotNone(state.forte_lkas_sources)
    self.assertNotIn("BCM_PO_11", parsers[Bus.pt].vl)
    plain = params(CAR.HYUNDAI_KONA_NON_SCC)
    self.assertTrue(plain.radarUnavailable)
    self.assertFalse(plain.flags & HyundaiFlags.NON_SCC_RADAR_FCA)
    self.assertFalse(plain.safetyConfigs[-1].safetyParam & HyundaiSafetyFlags.HAS_LDA_BUTTON)
    camera = params(CAR.KIA_FORTE_2021_NON_SCC)
    self.assertIn("FCA11", CarState(camera).get_can_parsers(camera)[Bus.cam].vl)
    no_fca = params(CAR.KIA_FORTE_2019_NON_SCC)
    self.assertNotIn("FCA11", CarState(no_fca).get_can_parsers(no_fca)[Bus.cam].vl)

  def test_exact_firmware_and_unidentified_manual_kona_ev(self):
    self.assertNotIn(CAR.HYUNDAI_KONA_EV_NON_SCC, FW_VERSIONS)
    for candidate in NON_SCC_CARS:
      if candidate == CAR.HYUNDAI_KONA_EV_NON_SCC:
        continue
      with self.subTest(candidate=candidate):
        fw = [CarParams.CarFw(ecu=ecu, address=addr, subAddress=sub or 0, fwVersion=versions[0], brand="hyundai")
              for (ecu, addr, sub), versions in FW_VERSIONS[candidate].items()]
        exact, matches = match_fw_to_car(fw, "", allow_exact=True, allow_fuzzy=False, log=False)
        self.assertTrue(exact)
        self.assertEqual(matches, {candidate})

    # A shared partial ECU response cannot be promoted to either Kona sibling.
    key = (CarParams.Ecu.eps, 0x7d4, None)
    shared = set(FW_VERSIONS[CAR.HYUNDAI_KONA_NON_SCC][key]) & set(FW_VERSIONS[CAR.HYUNDAI_KONA][key])
    self.assertTrue(shared)
    partial = [CarParams.CarFw(ecu=key[0], address=key[1], subAddress=0, fwVersion=next(iter(shared)), brand="hyundai")]
    exact, matches = match_fw_to_car(partial, "", allow_exact=True, allow_fuzzy=False, log=False)
    self.assertTrue(exact)
    self.assertFalse(matches)
    # Unknown and contradictory firmware must not falsely identify the new variant.
    partial[0].fwVersion = b"unknown firmware"
    self.assertNotIn(CAR.HYUNDAI_KONA_NON_SCC,
                     match_fw_to_car(partial, "", allow_exact=True, allow_fuzzy=False, log=False)[1])

  def test_kona_receive_only_radar_tracks_and_freshness(self):
    fingerprint = gen_empty_fingerprint()
    fingerprint[1][0x602] = 8
    cp = params(CAR.HYUNDAI_KONA_NON_SCC, fingerprint)
    radar = RadarInterface(cp)
    parser = get_radar_can_parser(cp)
    self.assertIn("RADAR_TRACK_602", parser.vl)
    self.assertIn("RADAR_TRACK_611", parser.vl)
    self.assertNotIn("RADAR_TRACK_500", parser.vl)
    packer = CANPacker(DBC[cp.carFingerprint][Bus.radar])
    first = packer.make_can_msg("RADAR_TRACK_602", 1, {"1_DISTANCE": 25, "1_LATERAL": 1.5, "1_SPEED": -2,
                                                        "2_DISTANCE": 255.75})
    trigger = packer.make_can_msg("RADAR_TRACK_611", 1, {"1_DISTANCE": 255.75, "2_DISTANCE": 255.75})
    out = radar.update((1_000_000_000, [first, trigger]))
    self.assertEqual(len(out.points), 1)
    self.assertAlmostEqual(out.points[0].dRel, 25)
    self.assertAlmostEqual(out.points[0].yRel, 1.5, delta=0.02)  # 0.03 m DBC resolution
    self.assertAlmostEqual(out.points[0].vRel, -2)
    # A fresh trigger without a fresh 0x602 must withdraw the old point.
    out = radar.update((1_050_000_000, [trigger]))
    self.assertEqual(len(out.points), 0)
    self.assertIsNone(radar.update((1_100_000_000, [first])))
    out = radar.update((1_200_000_000, [trigger]))
    self.assertEqual(len(out.points), 0)  # old source cannot revive at a delayed trigger


def test_early_kona_ev_label_cruise_requires_exact_firmware_and_non_scc_layout():
  from opendbc.car.hyundai.discovery import kona_ev_non_scc_candidate

  fingerprint = gen_empty_fingerprint()
  fingerprint[0].update({0x251: 8, 0x371: 8, 0x386: 8, 0x394: 8, 0x4F1: 4, 0x50C: 8, 0x592: 8})
  fingerprint[2].update({0x340: 8, 0x38D: 8})
  fw = [
    CarParams.CarFw(ecu='eps', address=0x7D4, brand='hyundai', fwVersion=b'\xf1\x00OS  MDPS C 1.00 1.04 56310K4000\x00 4OEDC104'),
    CarParams.CarFw(ecu='fwdCamera', address=0x7C4, brand='hyundai',
                    fwVersion=b'\xf1\x00OSE LKAS AT USA LHD 1.00 1.00 95740-K4300 W50'),
  ]
  candidate = CAR.HYUNDAI_KONA_EV_NON_SCC
  assert kona_ev_non_scc_candidate(fingerprint, fw) == candidate
  assert kona_ev_non_scc_candidate(fingerprint, fw[:1]) is None
  assert kona_ev_non_scc_candidate(fingerprint, [*fw, CarParams.CarFw(ecu='fwdRadar', address=0x7D0)]) is None
  for address in (0x329, 0x420, 0x421):
    fingerprint[2][address] = 8
    assert kona_ev_non_scc_candidate(fingerprint, fw) is None
    del fingerprint[2][address]

  cp = params(candidate, fingerprint, fw)
  cp.carFw = fw
  ci = CarInterface(cp)
  parser = ci.can_parsers[Bus.pt]
  assert 'EMS12' not in parser.vl
  assert cp.pcmCruise and not cp.openpilotLongitudinalControl and not cp.dashcamOnly
  assert cp.safetyConfigs[-1].safetyParam == 0x1051
  from opendbc.car.hyundai.non_scc_aol import aol_word, qualified
  assert qualified(cp) and aol_word(cp) == 0x1451
  assert not cp.flags & HyundaiFlags.HAS_LDA_BUTTON
  assert params(candidate, fingerprint).safetyConfigs[-1].safetyParam == 0x1041
  packer = CANPacker(DBC[candidate][Bus.pt])
  for i, (available, enabled, throttle, button, block_enable) in enumerate(
    ((0, 1, 0, 0, True), (1, 1, 40, 2, True), (1, 1, 0, 2, False),
     (1, 0, 0, 4, True), (1, 1, 0, 1, False)),
  ):
    frames = [packer.make_can_msg('LABEL11', 0, {'CC_React': available, 'CC_Engaged': enabled}),
              packer.make_can_msg('E_EMS11', 0, {'Cruise_Limit_Target': 72, 'Accel_Pedal_Pos': throttle}),
              packer.make_can_msg('CLU11', 0, {'CF_Clu_CruiseSwState': button, 'CF_Clu_AliveCnt1': i})]
    parser.update((1_000_000_000 + i * 100_000_000, frames))
    state = ci.CS.update(ci.can_parsers)
    assert state.cruiseState.available == bool(available)
    assert state.cruiseState.enabled == bool(available and enabled)
    assert state.blockPcmEnable == block_enable
    assert abs(state.cruiseState.speed - 20.) < .001
