"""EV6 2025-26 HDA II: PE-shaped ADAS-ECU takeover longitudinal profile (developer builds only)."""
import unittest

from opendbc.car.hyundai import ioniq5pe_long_sender as sender
from opendbc.car.hyundai.hyundaicanfd import hkg_can_fd_checksum
from opendbc.car.hyundai.ioniq5pe_long_profile import (candidate, qualified, required, stock_qualified, EV6_LONG_PARAM,
                                                       EV6_STOCK_PARAM, LONG_PARAM)
from opendbc.car.hyundai.ioniq5pe_startup import (PEPendingStartup, EV6_COMM_CONTROL, PE_COMM_CONTROL, EV6_REPLACED_ACAN,
                                                  PE_REPLACED_ACAN, PE_REPLACED_ECAN)
from opendbc.car.hyundai.values import CAR
from opendbc.safety.tests.test_hyundai_mrr35_angle_four import params


def ev6(topology="lka_alt", release=False):
  """The exact 2026 EV6 HDA II car (test_ev6_2025.wind_hda2) with MRR35 radar; other topologies are contradictory."""
  from opendbc.car.hyundai.interface import CarInterface
  from opendbc.car.hyundai.radar_interface import MRR35_RADAR_START_ADDR
  from opendbc.car.hyundai.tests.test_ev6_2025 import wind_hda2
  fp, fw = wind_hda2()
  fp[0][MRR35_RADAR_START_ADDR] = 24
  if topology != "lka_alt":
    del fp[2][0x110]
    if topology == "lka":
      fp[2][0x50] = 16
    else:
      del fp[2][0x362]
  return CarInterface.get_params(CAR.KIA_EV6_2025, fp, fw, False, release, False)


class TestEV6HDA2LongProfile(unittest.TestCase):
  def test_stock_profile_advertises_alpha_long_only_on_developer_builds(self):
    cp = ev6()
    self.assertEqual(cp.safetyConfigs[0].safetyParam, EV6_STOCK_PARAM)
    self.assertFalse(cp.openpilotLongitudinalControl)
    self.assertTrue(cp.pcmCruise)
    self.assertTrue(stock_qualified(cp))
    self.assertTrue(cp.alphaLongitudinalAvailable)
    self.assertFalse(ev6(release=True).alphaLongitudinalAvailable)

  def test_candidate_is_long_word_and_qualified(self):
    long_cp = candidate(ev6(), enabled=True, is_release=False)
    self.assertIsNotNone(long_cp)
    self.assertEqual(long_cp.safetyConfigs[0].safetyParam, EV6_LONG_PARAM)
    self.assertTrue(long_cp.openpilotLongitudinalControl)
    self.assertFalse(long_cp.pcmCruise)
    self.assertTrue(required(long_cp))
    self.assertTrue(qualified(long_cp))

  def test_candidate_refused(self):
    self.assertIsNone(candidate(ev6(), enabled=False, is_release=False))
    self.assertIsNone(candidate(ev6(), enabled=True, is_release=True))
    # HDA II LKAS (non-ALT) topology has no captured ADAS-ECU behaviour yet.
    self.assertFalse(ev6("lka").alphaLongitudinalAvailable)
    self.assertIsNone(candidate(ev6("lka"), enabled=True, is_release=False))
    # HDA I EV6 stays on its own profiles.
    self.assertIsNone(candidate(ev6("lfa"), enabled=True, is_release=False))

  def test_no_always_on_lateral_and_exact_word(self):
    long_cp = candidate(ev6(), enabled=True, is_release=False)
    long_cp.alternativeExperience = 32
    self.assertFalse(qualified(long_cp))
    long_cp = candidate(ev6(), enabled=True, is_release=False)
    long_cp.safetyConfigs[0].safetyParam = LONG_PARAM
    self.assertFalse(qualified(long_cp))

  def test_mrr35_radar_in_both_words(self):
    # radard needs radarTracks; the long word must keep the MRR35 ACAN parser, not fall back to the MRR30 bank.
    from opendbc.car.hyundai.radar_interface import MRR35_RADAR_START_ADDR, RadarInterface, radar_dbc
    from opendbc.car.hyundai.values import HYUNDAI_MRR35_RADAR_DBC
    for cp in (ev6(), candidate(ev6(), enabled=True, is_release=False)):
      self.assertEqual(radar_dbc(cp), HYUNDAI_MRR35_RADAR_DBC)
      self.assertEqual(RadarInterface(cp).start_addr, MRR35_RADAR_START_ADDR)

  def test_pe_profile_unchanged(self):
    pe = params(CAR.HYUNDAI_IONIQ_5_PE, "lka_alt")
    pe_long = candidate(pe, enabled=True, is_release=False)
    if pe_long is not None:
      self.assertEqual(pe_long.safetyConfigs[0].safetyParam, LONG_PARAM)


class TestEV6HDA2LongStartup(unittest.TestCase):
  def test_startup_uses_verified_request_and_quiet_set(self):
    stock = ev6()
    long_cp = candidate(stock, enabled=True, is_release=False)
    startup = PEPendingStartup(long_cp, (lambda **_: [], lambda _: None), stock_cp=stock)
    self.assertEqual(startup.comm_control, EV6_COMM_CONTROL)
    self.assertEqual(EV6_COMM_CONTROL, (b'\x28\x03\x01', b'\x68\x03'))
    self.assertEqual(startup.replaced_acan, EV6_REPLACED_ACAN)
    self.assertEqual(EV6_REPLACED_ACAN, frozenset((0x100, 0x500)))
    self.assertEqual(PE_COMM_CONTROL, (b'\x28\x01\x01', b'\x68\x01'))
    self.assertEqual(PE_REPLACED_ACAN, frozenset((0x100,)))

  def test_startup_rejects_mismatched_stock(self):
    long_cp = candidate(ev6(), enabled=True, is_release=False)
    with self.assertRaises(ValueError):
      PEPendingStartup(long_cp, (lambda **_: [], lambda _: None), stock_cp=ev6("lfa"))


class TestEV6HDA2LongSender(unittest.TestCase):
  def test_templates_cover_every_replaced_ecan_frame(self):
    templates = sender._CCNC_ADRV_TEMPLATES[CAR.KIA_EV6_2025]
    generated = {0xCB, 0x12A, 0x1A0, 0x161, 0x162, 0x1BA, 0x1E5}
    self.assertEqual(set(templates) | generated, set(PE_REPLACED_ECAN))
    # 0x162 SPEEDLIMIT stays 0: a captured speed-limit value must not be replayed.
    self.assertEqual(templates[0x162][4], 0)

  def test_acan_0x100_encoding(self):
    msgs = sender.create_ev6_acan_messages(7, yaw_rate_dps=-1.5, steering_angle_deg=12.3, speed_ms=17.35, cruise_engaged=True)
    self.assertEqual([m.address for m in msgs], [0x100])
    d = msgs[0].dat
    self.assertEqual(len(d), 24)
    self.assertEqual(msgs[0].src, 0)
    self.assertEqual(int.from_bytes(d[:2], "little"), hkg_can_fd_checksum(0x100, None, bytearray(d)))
    self.assertEqual(d[2], 7)
    self.assertEqual(int.from_bytes(d[4:6], "little", signed=True), -150)
    self.assertEqual(int.from_bytes(d[6:8], "little", signed=True), 123)
    self.assertEqual(int.from_bytes(d[8:10], "little", signed=True), 1735)
    self.assertEqual(int.from_bytes(d[12:14], "little"), 0x1FFF)
    self.assertEqual(d[16:19], b"\x55\xff\xff")
    self.assertEqual(d[20], 0xA0)
    self.assertEqual(sender.create_ev6_acan_messages(8, 0, 0, 0, False)[0].dat[20], 0)

  def test_acan_0x500_rate_and_speed(self):
    sent = [m for f in range(100) for m in sender.create_ev6_acan_messages(f, 0, 0, 12.7, False) if m.address == 0x500]
    self.assertEqual(len(sent), 5)
    for m in sent:
      self.assertEqual(len(m.dat), 16)
      self.assertEqual(m.dat[3], 12)
      self.assertEqual(int.from_bytes(m.dat[:2], "little"), hkg_can_fd_checksum(0x500, None, bytearray(m.dat)))
    reverse = sender.create_ev6_acan_messages(0, 0, 0, -3.0, False)
    self.assertEqual(int.from_bytes(reverse[0].dat[8:10], "little", signed=True), -300)
    self.assertEqual(reverse[1].dat[3], 0)

  def test_scc_control_byte7_matches_stock_ev6(self):
    from opendbc.can import CANPacker
    from opendbc.car.hyundai.hyundaicanfd import CanBus
    packer, can = CANPacker("hyundai_canfd_generated"), CanBus(None, fingerprint={1: {}})

    def scc(status=None):
      kw = {} if status is None else {"scc_status": status}
      return sender.create_ccnc_acc_control(packer, can, False, 0.0, False, False, False, 0.0, 0, 0.0, 0.0, False, 0.0, **kw)
    # Stock EV6 HDA II never sends 0 in byte 7; the ESC reports ACCEnable=3 when it sees 0.
    ev6_frame = scc(1)
    self.assertEqual(ev6_frame.dat[7], 1)
    self.assertEqual(scc().dat[7], 0)  # PE unchanged
    self.assertEqual(int.from_bytes(ev6_frame.dat[:2], "little"), hkg_can_fd_checksum(0x1A0, None, bytearray(ev6_frame.dat)))


if __name__ == "__main__":
  unittest.main()
