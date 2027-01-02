import numpy as np
from opendbc.car.volkswagen import mqbcan
from types import SimpleNamespace
import random
import re
import unittest

from opendbc.can import CANPacker, CANParser
from opendbc.car import Bus, DT_CTRL, structs
from opendbc.car.structs import CarParams
from opendbc.car.fw_versions import match_fw_to_car, match_fw_to_car_exact
from opendbc.car.vin import VIN_UNKNOWN
from opendbc.car.volkswagen.carcontroller import CarController, HCAMitigation
from opendbc.car.volkswagen.carstate import CarState
from opendbc.car.volkswagen.interface import CarInterface
from opendbc.car.volkswagen.values import (CAR, DBC, CanBus, CarControllerParams as CCP, FW_QUERY_CONFIG, WMI,
                                            VolkswagenFlags, VolkswagenSafetyFlags)
from opendbc.car.volkswagen.fingerprints import FW_VERSIONS

Ecu = CarParams.Ecu

CHASSIS_CODE_PATTERN = re.compile('[A-Z0-9]{2}')
# TODO: determine the unknown groups
SPARE_PART_FW_PATTERN = re.compile(b'\xf1\x87(?P<gateway>[0-9][0-9A-Z]{2})(?P<unknown>[0-9][0-9A-Z][0-9])(?P<unknown2>[0-9A-Z]{2}[0-9])([A-Z0-9]| )')


class TestVolkswagenHCAMitigation(unittest.TestCase):
  STUCK_TORQUE_FRAMES = round(CCP.STEER_TIME_STUCK_TORQUE / (DT_CTRL * CCP.STEER_STEP))

  def test_same_torque_mitigation(self):
    """Same-torque nudge fires at the threshold, in the correct direction, and resets cleanly."""
    hca_mitigation = HCAMitigation(CCP)

    for actuator_value in (-CCP.STEER_MAX, -1, 0, 1, CCP.STEER_MAX):
      hca_mitigation.update(0, 0)  # Reset mitigation state
      for frame in range(self.STUCK_TORQUE_FRAMES + 2):
        should_nudge = actuator_value != 0 and frame == self.STUCK_TORQUE_FRAMES
        expected_torque = actuator_value - (1, -1)[actuator_value < 0] if should_nudge else actuator_value
        assert hca_mitigation.update(actuator_value, actuator_value) == expected_torque, f"{frame=}"

class TestMqbHold(unittest.TestCase):
  def test_gateway_electronic_parking_brake(self):
    fingerprint = {bus: {} for bus in range(8)}
    fingerprint[0][0xAD] = fingerprint[1][0xFD] = 8
    packer = CANPacker("vw_mqb")
    for alpha in (True, False):
      cp = CarInterface.get_params(CAR.SKODA_KODIAQ_MK1, fingerprint, [], alpha, False, False)
      state = CarState(cp)
      parsers = state.get_can_parsers(cp)
      state.update(parsers)
      for tick, (status, force, handbrake, expected) in enumerate(((0, 0, 0, False), (1, 17, 0, alpha), (2, 17, 0, False),
                                                                  (1, 0, 0, False), (0, 0, 1, True)), 1):
        frames = [packer.make_can_msg("EPB_01", 0, {"EPB_Status": status, "EPB_Spannkraft": force}),
                  packer.make_can_msg("Kombi_01", 0, {"KBI_Handbremse": handbrake})]
        parsers[Bus.pt].update((tick * 20_000_000, frames))
        self.assertEqual(state.update(parsers).parkingBrake, expected)

  def test_gateway_override_and_hold(self):
    fingerprint = {bus: {} for bus in range(8)}
    fingerprint[0][0xAD] = fingerprint[1][0xFD] = 8
    cp = CarInterface.get_params(CAR.SKODA_KODIAQ_MK1, fingerprint, [], True, False, False)
    state = CarState(cp)
    state.out = state.update(state.get_can_parsers(cp))
    state.out.cruiseState.available = True
    control = structs.CarControl(longActive=True)
    control.actuators.accel = -0.8
    controller = CarController(DBC[cp.carFingerprint], cp)
    for mode, hold, expected in (("stopping", False, 1), ("stopping", True, 3), ("pid", True, 4)):
      for veto in ("gas", "park", "brake", "inactive", None):
        state.out.brakePressed = veto == "brake"
        state.out.standstill = veto != "brake"
        state.esp_hold_confirmation = hold
        state.out.gasPressed = veto == "gas"
        state.out.parkingBrake = veto == "park"
        control.longActive = veto != "inactive"
        control.actuators.longControlState = mode
        controller.frame = 0
        _, sent = controller.update(control.as_reader(), state, 1_000_000_000)
        observed = CANParser("vw_mqb", [("ACC_06", 0), ("ACC_07", 0), ("ACC_02", 0)], 0)
        self.assertEqual(observed.update((1_000_000_000, sent)), {290, 302, 780})
        self.assertEqual(observed.vl["ACC_02"]["ACC_Status_Anzeige"], 2 if veto else 3)
        self.assertEqual(observed.vl["ACC_06"]["ACC_Status_ACC"], 2 if veto else 3)
        self.assertEqual(observed.vl["ACC_07"]["ACC_Anforderung_HMS"], (3 if hold else 0) if veto else expected)
        for msg in ("ACC_06", "ACC_07"):
          self.assertAlmostEqual(observed.vl[msg]["ACC_Sollbeschleunigung_02"], 3.01 if veto else -.8)
          self.assertEqual(observed.vl[msg]["ACC_Anhalten"], not veto and mode == "stopping")
          self.assertEqual(observed.vl[msg]["ACC_Anfahren"], not veto and mode == "pid")


class TestMqbRadarAccFault(unittest.TestCase):
  def test_gateway_acc_fault_follows_drivetrain(self):
    for alpha in (False, True):
      with self.subTest(alpha=alpha):
        self.check_gateway_radar_fault(alpha)

  def check_gateway_radar_fault(self, alpha):
    fingerprint = {bus: {} for bus in range(8)}
    fingerprint[0][0xAD] = 8
    fingerprint[1][0xFD] = 8
    cp = CarInterface.get_params(CAR.SKODA_KODIAQ_MK1, fingerprint, [], alpha, False, False)
    dbc = DBC[CAR.SKODA_KODIAQ_MK1]
    state = CarState(cp)
    parsers = state.get_can_parsers(cp)
    state.update(parsers)
    packer = CANPacker(dbc[Bus.pt])

    def update(seconds, status, text=None, corrupt=False, display=None, bus=2, tsk=3):
      frames = [packer.make_can_msg("TSK_06", 0, {"TSK_Status": tsk}),
                packer.make_can_msg("ACC_06", 2, {"ACC_Status_ACC": status, "ACC_Typ": 2})]
      if text is not None:
        address, payload, bus = packer.make_can_msg("ACC_04", 2, {"ACC_Texte": text})
        frames.append((address, bytes([payload[0] ^ 1]) + payload[1:] if corrupt else payload, bus))
      if display is not None:
        address, payload, bus = packer.make_can_msg("ACC_02", bus, {"ACC_Status_Anzeige": display})
        frames.append((address, bytes([payload[0] ^ 1]) + payload[1:] if corrupt else payload, bus))
      now = round(seconds * 1e9)
      for parser in parsers.values():
        parser.update((now, frames))
      state.out = state.update(parsers).as_reader()

    update(1.00, 3, 1)
    self.assertFalse(state.out.accFaulted)
    update(1.20, 7)
    self.assertFalse(state.out.accFaulted)
    update(1.22, 7, 1, corrupt=True)
    self.assertFalse(state.out.accFaulted)
    update(1.24, 7, 1)
    self.assertFalse(state.out.accFaulted)
    update(1.26, 7, 0)
    self.assertFalse(state.out.accFaulted)

    # A drivetrain fault must still inhibit output with a healthy factory radar.
    update(1.27, 2, 0, tsk=6)
    self.assertTrue(state.out.accFaulted)
    update(1.28, 2, 0, tsk=7)
    self.assertTrue(state.out.accFaulted)
    if alpha:
      control = structs.CarControl(latActive=True, longActive=True)
      control.actuators.torque = 0.3
      control.actuators.accel = -0.8
      controller = CarController(dbc, cp)
      for mode in ("stopping", "pid"):
        control.actuators.longControlState = mode
        controller.frame = 0
        _, sent = controller.update(control.as_reader(), state, 1_280_000_000)
        observed = CANParser(dbc[Bus.pt], [("ACC_06", 0), ("ACC_07", 0), ("HCA_01", 0)], 0)
        self.assertEqual(observed.update((1_280_000_000, sent)), {0x122, 0x12E, 0x126})
        self.assertEqual(observed.vl["ACC_06"]["ACC_Status_ACC"], 6)
        self.assertEqual(observed.vl["ACC_06"]["ACC_StartStopp_Info"], 0)
        self.assertAlmostEqual(observed.vl["ACC_06"]["ACC_Sollbeschleunigung_02"], 3.01)
        self.assertEqual(observed.vl["ACC_07"]["ACC_Anforderung_HMS"], 0)
        self.assertEqual(observed.vl["HCA_01"]["HCA_01_LM_Offset"], 0)

    update(1.30, 2, 0)
    self.assertFalse(state.out.accFaulted)

    # Some radars report a permanent fault on the primary display only.
    update(2.00, 2, 0, display=7)
    self.assertFalse(state.out.accFaulted)
    update(2.20, 7, 0)
    self.assertFalse(state.out.accFaulted)
    update(2.21, 2, display=2)
    update(2.22, 7, display=7, bus=0)
    self.assertFalse(state.out.accFaulted)
    update(2.24, 7, display=7, corrupt=True)
    self.assertFalse(state.out.accFaulted)
    update(2.26, 7, display=6)
    self.assertFalse(state.out.accFaulted)
    update(2.28, 7, 0, display=7)
    self.assertFalse(state.out.accFaulted)
    update(2.40, 7, 0, display=0)
    self.assertFalse(state.out.accFaulted)
    update(2.42, 2, 0, display=2)
    self.assertFalse(state.out.accFaulted)
    update(2.44, 3, 0, display=3)
    update(2.46, 7, 0, display=7)
    self.assertFalse(state.out.accFaulted)


class TestVolkswagenPlatformConfigs(unittest.TestCase):
  MEB_BATCH = (CAR.VOLKSWAGEN_ID3_MK1, CAR.VOLKSWAGEN_ID3_MK2,
               CAR.AUDI_Q4_MK1, CAR.AUDI_Q4_MK2,
               CAR.SKODA_ENYAQ_MK1, CAR.SKODA_ENYAQ_MK2)

  def test_meb_firmware_only_ambiguity_stays_within_generation(self):
    # Shared radar part numbers cannot identify the body/chassis without VIN.
    for car_model in self.MEB_BATCH:
      with self.subTest(car_model=car_model):
        live = {ecu[1:]: set(versions) for ecu, versions in FW_VERSIONS[car_model].items()}
        matches = match_fw_to_car_exact(live, "volkswagen")
        self.assertIn(car_model, matches)
        self.assertTrue(all(CAR[name].config.flags & VolkswagenFlags.MEB for name in matches))
        self.assertTrue(all(bool(CAR[name].config.flags & VolkswagenFlags.MEB_GEN2) ==
                            bool(car_model.config.flags & VolkswagenFlags.MEB_GEN2) for name in matches))

  def test_meb_production_matcher_requires_matching_vin(self):
    for car_model in (*self.MEB_BATCH, CAR.VOLKSWAGEN_ID4_MK1, CAR.VOLKSWAGEN_ID4_MK2, CAR.CUPRA_BORN_MK1):
      with self.subTest(car_model=car_model):
        car_fw = [CarParams.CarFw(ecu=ecu, address=addr, subAddress=0 if sub is None else sub,
                                 fwVersion=versions[0], brand="volkswagen")
                  for (ecu, addr, sub), versions in FW_VERSIONS[car_model].items()]
        vin = ["0"] * 17
        vin[:3] = next(iter(car_model.config.wmis))
        vin[6:8] = next(iter(car_model.config.chassis_codes))
        vin[9] = next(iter(car_model.config.model_years)) if car_model.config.model_years else "M"
        raw_exact = match_fw_to_car_exact({(addr, sub): {versions[0]} for (_, addr, sub), versions in FW_VERSIONS[car_model].items()},
                                          "volkswagen")
        exact, matches = match_fw_to_car(car_fw, "".join(vin), log=False)
        self.assertEqual(exact, len(raw_exact) == 1)
        self.assertEqual(matches, {car_model})

        for unknown_vin in (VIN_UNKNOWN, "bad", "".join(vin[:6] + ["0", "0"] + vin[8:])):
          exact, unresolved = match_fw_to_car(car_fw, unknown_vin, log=False)
          self.assertTrue(exact)
          self.assertEqual(unresolved, raw_exact)

    # A newer VIN cannot turn older-generation firmware into a candidate.
    older = CAR.VOLKSWAGEN_ID3_MK1
    old_fw = [CarParams.CarFw(ecu=ecu, address=addr, subAddress=0 if sub is None else sub,
                             fwVersion=versions[0], brand="volkswagen")
              for (ecu, addr, sub), versions in FW_VERSIONS[older].items()]
    mismatched = ["0"] * 17
    mismatched[:3] = "WVW"
    mismatched[6:8] = "E1"
    mismatched[9] = "R"
    exact, unresolved = match_fw_to_car(old_fw, "".join(mismatched), log=False)
    self.assertTrue(exact)
    self.assertGreater(len(unresolved), 1)
    self.assertNotIn(CAR.VOLKSWAGEN_ID3_MK2, unresolved)

  def test_meb_generation_years_disambiguate_shared_chassis(self):
    pairs = ((CAR.VOLKSWAGEN_ID3_MK1, CAR.VOLKSWAGEN_ID3_MK2),
             (CAR.AUDI_Q4_MK1, CAR.AUDI_Q4_MK2),
             (CAR.SKODA_ENYAQ_MK1, CAR.SKODA_ENYAQ_MK2))
    for older, newer in pairs:
      for expected, year in ((older, next(iter(older.config.model_years))),
                             (newer, next(iter(newer.config.model_years))), (None, "0")):
        with self.subTest(older=older, newer=newer, year=year):
          vin = ["0"] * 17
          vin[:3] = next(iter(older.config.wmis))
          vin[6:8] = next(iter(older.config.chassis_codes))
          vin[9] = year
          radar_fw = FW_VERSIONS[older][Ecu.fwdRadar, 0x757, None][0]
          matches = FW_QUERY_CONFIG.match_fw_to_car_fuzzy({(0x757, None): [radar_fw]}, "".join(vin), FW_VERSIONS)
          self.assertEqual(matches, {expected} if expected is not None else set())

  def test_id4_chassis_year_and_radar_firmware_match(self):
    radar_fw = FW_VERSIONS[CAR.VOLKSWAGEN_ID4_MK1][Ecu.fwdRadar, 0x757, None][0]
    for wmi in ("1V2", "WVW", "WVG", "XXX"):
      for chassis in ("E2", "E8"):
        for year in ("M", "N", "P", "R", "S", "L", "T", "0"):
          vin = list("00000000000000000")
          vin[:3], vin[6:8], vin[9] = wmi, chassis, year
          expected = set()
          if wmi != "XXX":
            if year in ("M", "N", "P"):
              expected = {CAR.VOLKSWAGEN_ID4_MK1}
            elif chassis == "E8" and year in ("R", "S"):
              expected = {CAR.VOLKSWAGEN_ID4_MK2}
          for firmware in ({(0x757, None): [radar_fw]}, {}, {(0x757, None): [b"unknown"]}):
            with self.subTest(wmi=wmi, chassis=chassis, year=year, firmware=firmware):
              matches = FW_QUERY_CONFIG.match_fw_to_car_fuzzy(firmware, "".join(vin), FW_VERSIONS)
              self.assertEqual(matches, expected if firmware.get((0x757, None)) == [radar_fw] else set())

  def test_six_meb_interfaces_and_native_controller_frames(self):
    for car_model in self.MEB_BATCH:
      gen2 = bool(car_model.config.flags & VolkswagenFlags.MEB_GEN2)
      for gateway in (False, True):
        for alpha_long in (False, True):
          with self.subTest(car_model=car_model, gateway=gateway, alpha_long=alpha_long):
            fingerprint = {bus: {} for bus in range(8)}
            if gateway:
              fingerprint[1][0x13D] = 32  # observed QFK_01 at J533
            fingerprint[0][0x24C] = 16  # optional Side Assist
            cp = CarInterface.get_params(car_model, fingerprint, [], alpha_long, False, False)
            self.assertTrue(cp.flags & VolkswagenFlags.MEB)
            self.assertEqual(bool(cp.flags & VolkswagenFlags.MEB_GEN2), gen2)
            self.assertEqual(cp.safetyConfigs[-1].safetyModel, CarParams.SafetyModel.volkswagenMeb)
            self.assertEqual(cp.safetyConfigs[-1].safetyParam,
                             VolkswagenSafetyFlags.MEB_ALT_CRC if gen2 else 0)
            self.assertEqual(DBC[car_model][Bus.pt], "vw_meb_2024_generated" if gen2 else "vw_meb_generated")
            self.assertEqual(cp.dashcamOnly, not gateway)
            self.assertTrue(cp.openpilotLongitudinalControl)  # retained gateway system-long default
            self.assertFalse(cp.pcmCruise)
            if not gateway:
              # card.py makes dashcamOnly configurations passive with no-output safety.
              continue

            can = CanBus(cp)
            packer = CANPacker(DBC[car_model][Bus.pt])
            state = CarState(cp)
            parsers = state.get_can_parsers(cp)
            state.update(parsers)  # register lazily accessed DBC messages
            bsm_bus = can.pt if gen2 else can.cam
            bsm_parser = parsers[Bus.pt] if gen2 else parsers[Bus.cam]
            bsm = packer.make_can_msg("MEB_Side_Assist_01", bsm_bus, {"Blind_Spot_Info_Driver": 1})
            self.assertEqual(bsm_parser.update((1_000_000_000, [bsm])), {0x24C})
            incoming = [packer.make_can_msg("Motor_51", can.pt, {"TSK_Status": 3}),
                        packer.make_can_msg("Motor_54", can.pt, {"Engine_On": 1})]
            self.assertEqual(parsers[Bus.pt].update((1_000_000_000, incoming)), {0x10B, 0x14C})
            state.out = state.update(parsers)
            self.assertTrue(state.out.leftBlindspot)
            self.assertTrue(state.out.cruiseState.available)
            self.assertFalse(state.out.accFaulted)

            control = structs.CarControl()
            control.enabled = control.longActive = True
            control.actuators.accel = 1.0
            control.actuators.longControlState = structs.CarControl.Actuators.LongControlState.pid
            controller = CarController(DBC[car_model], cp)
            _, sent = controller.update(control.as_reader(), state, 1_000_000_000)
            self.assertEqual([(addr, len(data), bus) for addr, data, bus in sent],
                             [(0x303, 24, can.pt), (0x14D, 32, can.pt), (0x397, 8, can.pt), (0x300, 48, can.pt)])
            observed = CANParser(DBC[car_model][Bus.pt], [("HCA_03", 0), ("ACC_18", 0), ("ACC_19", 0)], can.pt)
            self.assertEqual(observed.update((1_010_000_000, sent)), {0x303, 0x14D, 0x300})
            self.assertEqual(observed.vl["ACC_18"]["ACC_Status_ACC"], 3)
            self.assertAlmostEqual(observed.vl["ACC_18"]["ACC_Sollbeschleunigung_02"], 1.0)

  def test_spare_part_fw_pattern(self):
    # Relied on for determining if a FW is likely VW
    for platform, ecus in FW_VERSIONS.items():
      with self.subTest(platform=platform.value):
        for fws in ecus.values():
          for fw in fws:
            assert SPARE_PART_FW_PATTERN.match(fw) is not None, f"Bad FW: {fw}"

  def test_chassis_codes(self):
    for platform in CAR:
      with self.subTest(platform=platform.value):
        assert len(platform.config.wmis) > 0, "WMIs not set"
        assert len(platform.config.chassis_codes) > 0, "Chassis codes not set"
        assert all(CHASSIS_CODE_PATTERN.match(cc) for cc in
                   platform.config.chassis_codes), "Bad chassis codes"

        # MEB model generations can share a chassis when VIN years separate them.
        for comp in CAR:
          if platform == comp:
            continue
          shared = platform.config.chassis_codes & comp.config.chassis_codes
          if shared:
            both_meb = bool(platform.config.flags & VolkswagenFlags.MEB and comp.config.flags & VolkswagenFlags.MEB)
            years_a = getattr(platform.config, "model_years", set())
            years_b = getattr(comp.config, "model_years", set())
            assert both_meb and years_a and years_b and not years_a & years_b, f"Shared chassis codes: {comp}"

  def test_custom_fuzzy_fingerprinting(self):
    all_radar_fw = list({fw for ecus in FW_VERSIONS.values() for fw in ecus[Ecu.fwdRadar, 0x757, None]})

    for platform in CAR:
      with self.subTest(platform=platform.name):
        for wmi in WMI:
          for chassis_code in platform.config.chassis_codes | {"00"}:
            for model_year in getattr(platform.config, "model_years", set()) or {"0"}:
              vin = ["0"] * 17
              vin[0:3] = wmi
              vin[6:8] = chassis_code
              vin[9] = model_year
              vin = "".join(vin)

              # VW radar part numbers are shared; VIN family/year resolves the car.
              for radar_fw in random.sample(all_radar_fw, 5) + [b'\xf1\x875Q0907572G \xf1\x890571', b'\xf1\x877H9907572AA\xf1\x890396']:
                should_match = ((wmi in platform.config.wmis and chassis_code in platform.config.chassis_codes) and
                                radar_fw in all_radar_fw)

                live_fws = {(0x757, None): [radar_fw]}
                matches = FW_QUERY_CONFIG.match_fw_to_car_fuzzy(live_fws, vin, FW_VERSIONS)

                expected_matches = {platform} if should_match else set()
                assert expected_matches == matches, "Bad match"


class TestMqbAccHudHandoff(unittest.TestCase):
  @staticmethod
  def interface(offset=0, alpha=True, gateway=True):
    fingerprint = {bus: {} for bus in range(8)}
    fingerprint[offset][0xAD] = fingerprint[offset + 2][0x126] = 8
    if gateway:
      fingerprint[offset + 1][0xFD] = 8
    return CarInterface(CarInterface.get_params(CAR.SKODA_KODIAQ_MK1, fingerprint, [], alpha, False, False))

  @staticmethod
  def send(ci, ms, frames):
    now = ms * 1_000_000
    ci.update([(now, frames)])
    ci.CC.frame = (ms - 1000) // 10
    _, sent = ci.apply(structs.CarControl().as_reader(), now)
    return next(data for addr, data, bus in sent if addr == 0x30C and bus == ci.CC.CAN.pt)

  def test_takeover_after_rejected_frames(self):
    packer = CANPacker("vw_mqb")
    for offset in (0, 4):
      for aol in (False, True):
        ci = self.interface(offset)
        if aol:
          ci.CP.safetyConfigs[-1].safetyParam |= 8
          ci.CP.alternativeExperience = 32

        def mirrored(counter, offset=offset):
          return [packer.make_can_msg("ACC_02", bus, {"COUNTER": counter}) for bus in (offset + 2, offset)]

        first = self.send(ci, 1000, mirrored(14))
        self.assertEqual(first[1] & 15, 15)
        second = self.send(ci, 1060, [*mirrored(15), (0x30C, first, offset + 192)])
        self.assertEqual(second[1] & 15, 0)
        third = self.send(ci, 1120, [(0x30C, second, offset + 192), mirrored(0)[0]])
        self.assertEqual(third, second)
        fourth = self.send(ci, 1180, [(0x30C, third, offset + 128), *mirrored(8)])
        self.assertEqual(fourth[1] & 15, 1)
        self.assertEqual(self.send(ci, 1240, mirrored(9))[1] & 15, 2)

  def test_no_resync_from_untrusted_or_stale_frames(self):
    addr, data, _ = CANPacker("vw_mqb").make_can_msg("ACC_02", 0, {"COUNTER": 9})
    bad = bytes([data[0] ^ 1]) + data[1:]
    for src, dst, ms in ((data, None, 1000), (None, data, 1000), (bad, bad, 1000), (data, bad, 1000), (data, data, 1120)):
      ci = self.interface()
      ci.update([(1_000_000_000, [(addr, d, b) for b, d in ((2, src), (0, dst)) if d is not None])])
      self.assertEqual(self.send(ci, ms, [])[1] & 15, 0)
    ci = self.interface()
    frames = [(addr, data, bus) for bus in (0, 2)]
    self.assertEqual(self.send(ci, 1000, frames)[1] & 15, 10)
    self.assertEqual(self.send(ci, 1060, [(addr, data, 192), *frames])[1] & 15, 11)
    self.assertFalse(self.interface(alpha=False).CC.acc_hud_handoff)
    self.assertFalse(self.interface(gateway=False).CC.acc_hud_handoff)


class TestMqbEpsForwarding(unittest.TestCase):
  def test_gateway_lane_warning_handoff(self):
    for offset in (0, 4):
      for alpha, aol in ((True, True), (False, True), (True, False)):
        with self.subTest(offset=offset, alpha=alpha, aol=aol):
          self.check_gateway_lane_warning_handoff(offset, alpha, aol)

  def check_gateway_lane_warning_handoff(self, offset, alpha, aol):
    fingerprint = {bus: {} for bus in range(8)}
    fingerprint[offset][0xAD] = fingerprint[offset + 1][0xFD] = fingerprint[offset + 2][0x126] = 8
    cp = CarInterface.get_params(CAR.SKODA_KODIAQ_MK1, fingerprint, [], alpha, False, False)
    ci = CarInterface(cp)
    if aol:
      cp.safetyConfigs[-1].safetyParam |= 8
      cp.alternativeExperience = 32
    packer = CANPacker("vw_mqb")
    control = structs.CarControl(latActive=True)
    control.actuators.torque = .05

    ci.update([(900_000_000, [])])

    def hud(ms, camera, echo, alert="none", radar=7):
      now = ms * 1_000_000
      packets = [packer.make_can_msg("ACC_06", offset + 2, {"ACC_Status_ACC": radar}),
                 packer.make_can_msg("TSK_06", offset, {"TSK_Status": 2})]
      for bus, text in ((offset + 2, camera), (offset + 128, echo)):
        if text is not None:
          packets.append(packer.make_can_msg("LDW_02", bus, {"LDW_Texte": text}))
      state = ci.update([(now, packets)])
      self.assertFalse(state.accFaulted)
      control.hudControl.visualAlert = alert
      ci.CC.frame = ms // 10
      _, sent = ci.apply(control.as_reader(), now)
      return next(dat[2] & 15 for addr, dat, bus in sent if addr == 0x397 and bus == offset)

    self.assertEqual(hud(1000, 1, 0), 0)
    self.assertEqual(hud(1100, 1, 1), int(alpha and aol))
    self.assertEqual(hud(1200, 1, 1, "steerRequired"), 8)
    self.assertEqual(hud(1300, 0, 1), 0)
    self.assertEqual(hud(1400, 1, 1, radar=2), 0)
    self.assertEqual(hud(1500, 1, 1), int(alpha and aol))
    self.assertEqual(hud(1700, None, 1), 0)
    self.assertEqual(hud(1900, 1, None), 0)

  def test_mqb_hud_resumes_on_first_owned_steering_frame(self):
    for alpha in (False, True):
      for aol in (False, True):
        fingerprint = {bus: {} for bus in range(8)}
        fingerprint[0][0xAD] = fingerprint[1][0xFD] = fingerprint[2][0x126] = 8
        cp = CarInterface.get_params(CAR.SKODA_KODIAQ_MK1, fingerprint, [], alpha, False, False)
        controller = CarController(DBC[cp.carFingerprint], cp)
        if aol:
          cp.safetyConfigs[-1].safetyParam |= 8
          cp.alternativeExperience = 32
        state = CarState(cp)
        cs = state.update(state.get_can_parsers(cp))
        cs.cruiseState.available = True
        state.out = cs.as_reader()
        control = structs.CarControl()
        hud_frames = []
        for frame in range(51):
          control.latActive = frame < 30
          control.actuators.torque = 0. if 8 <= frame < 16 else .01
          _, sent = controller.update(control.as_reader(), state, frame * 10_000_000)
          if any(addr == 0x397 for addr, _, _ in sent):
            hud_frames.append(frame)
            if aol:
              hca = next(data for addr, data, _ in sent if addr == 0x126)
              self.assertTrue(int.from_bytes(hca, "little") >> 16 & 511)
              self.assertTrue(hca[3] & 0x40)
        self.assertEqual(hud_frames, [0, 16, 26] if aol else [0, 10, 20, 30, 40, 50])

  def test_gateway_eps_source_follows_steering_ownership(self):
    for alpha in (False, True):
      for aol in (False, True):
        with self.subTest(alpha=alpha, aol=aol):
          fingerprint = {bus: {} for bus in range(8)}
          fingerprint[0][0xAD] = fingerprint[1][0xFD] = fingerprint[2][0x126] = 8
          cp = CarInterface.get_params(CAR.SKODA_KODIAQ_MK1, fingerprint, [], alpha, False, False)
          controller = CarController(DBC[CAR.SKODA_KODIAQ_MK1], cp)
          if aol:
            cp.safetyConfigs[-1].safetyParam |= 8
            cp.alternativeExperience = 32
          state = CarState(cp)
          state.out = state.update(state.get_can_parsers(cp)).as_reader()
          for active, torque, fault in ((False, 0., False), (True, 0., False), (True, .3, False),
                                        (True, .3, True), (False, 0., False)):
            cs = state.out.as_builder()
            cs.cruiseState.available = True
            cs.accFaulted = fault
            state.out = cs.as_reader()
            control = structs.CarControl(latActive=active)
            control.actuators.torque = torque
            # Advance to the next HUD slot so each case exercises a due transmission.
            controller.frame = ((controller.frame + controller.CCP.LDW_STEP - 1) // controller.CCP.LDW_STEP) * controller.CCP.LDW_STEP
            _, sent = controller.update(control.as_reader(), state, 1_000_000_000 + controller.frame * 10_000_000)
            owns = active and torque != 0 and not (alpha and fault)
            self.assertEqual(sum(addr == 0x9F and bus == 2 for addr, _, bus in sent), int(not aol or owns))
            self.assertEqual(sum(addr == 0x397 and bus == 0 for addr, _, bus in sent), int(not aol or owns))


class TestVolkswagenMqbLeadIcon(unittest.TestCase):
  def test_position_scale(self):
    # At the radar's reference gap (~4.2 m + 0.9 s) the lead reads ~101; far reads at the radar's maximum
    assert abs(mqbcan.lead_icon_position(4.16 + 0.90 * 25., 25.) - 118) < 1
    assert mqbcan.lead_icon_position(150., 25.) == 972
    # Stopped behind a car is never shown as inside the gap; at speed it can be
    assert mqbcan.lead_icon_position(2., 0.) == 101
    assert mqbcan.lead_icon_position(10., 30.) == 34

  def test_position_monotonic(self):
    # Further away reads further; the same gap at a higher speed reads closer, like the stock radar
    positions = [mqbcan.lead_icon_position(d, 25.) for d in range(5, 150, 5)]
    assert positions == sorted(positions)
    assert mqbcan.lead_icon_position(40., 30.) < mqbcan.lead_icon_position(40., 15.)

  def test_icon_snaps_to_notches_and_glides(self):
    icon = mqbcan.LeadIcon(0.06)
    first = icon.update(40., 25.)
    assert first in mqbcan.LEAD_ICON_NOTCHES  # a new lead is placed directly on a notch
    # Small changes in distance don't move the icon off its notch
    for d in (39., 41., 40.5, 39.5):
      assert icon.update(d, 25.) == first
    # A clearly further lead moves to a further notch, easing there over a few seconds rather than jumping
    steps = [icon.update(60., 25.) for _ in range(150)]
    assert steps[-1] > first
    assert steps == sorted(steps)
    assert max(np.diff([first] + steps)) < 67 / 2  # glides, never jumps a whole notch
    assert steps[-1] in mqbcan.LEAD_ICON_NOTCHES
    # Losing the lead clears the icon
    assert icon.update(0., 25.) == 0

  @staticmethod
  def _sent_lead_distance(lead_visible, lead_distance, enabled=True, upscale=True):
    CP = CarInterface.get_params(CAR.VOLKSWAGEN_GOLF_MK7, {bus: {} for bus in range(8)}, [], True, False, False)
    controller = CarController(DBC[CP.carFingerprint], CP)
    controller.frame = controller.CCP.ACC_HUD_STEP * 200  # a frame that sends ACC_02, after the 1 s display delay
    CS = SimpleNamespace(out=SimpleNamespace(gasPressed=False, parkingBrake=False, brakePressed=False, standstill=False,
                                             cruiseState=SimpleNamespace(available=True),
                                             accFaulted=False, steeringPressed=False, steeringTorque=0.0, vEgo=10.0, vEgoRaw=10.0),
                         upscale_lead_car_signal=upscale, ldw_stock_values={}, gra_stock_values={"COUNTER": 0},
                         acc_type=0, esp_hold_confirmation=False, eps_stock_values={}, stock_acc_lead_index=0)
    CC = structs.CarControl(enabled=enabled, longActive=enabled)
    CC.hudControl.leadVisible = lead_visible
    controller.hud_lead_distance_m = lead_distance
    sent = [d for addr, d, bus in controller.update(CC.as_reader(), CS, 0)[1] if addr == 0x30C]
    return (int.from_bytes(bytes(sent[0]), 'little') >> 24) & 0x3FF

  def test_hud_uses_openpilot_lead(self):
    assert self._sent_lead_distance(True, 25.0) == mqbcan.LeadIcon(0.06).update(25.0, 10.0)
    for unavailable in (0.0, float("nan"), float("inf")):
      assert self._sent_lead_distance(True, unavailable) == 512
    assert self._sent_lead_distance(False, 25.0) == 0
    assert self._sent_lead_distance(True, 25.0, upscale=False) == 8  # analogue cluster scale unknown: unchanged

  def test_hud_lead_same_when_not_engaged(self):
    # The icon follows the lead the same way in standby as when engaged (route 00000042 sat at 512 in standby)
    assert self._sent_lead_distance(True, 25.0, enabled=False) == self._sent_lead_distance(True, 25.0, enabled=True)
