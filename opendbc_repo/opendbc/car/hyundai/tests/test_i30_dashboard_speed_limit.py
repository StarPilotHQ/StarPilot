import unittest

from opendbc.can import CANPacker
from opendbc.car import Bus, gen_empty_fingerprint, structs
from opendbc.car.dashboard_speed_limit import Status
from opendbc.car.hyundai.fingerprints import FW_VERSIONS
from opendbc.car.hyundai.interface import CarInterface
from opendbc.car.hyundai.values import CAR, DBC

KPH = 1 / 3.6
TICK_NS = 10_000_000


class Drive:
  """Feeds every declared message each tick except the two speed limit sources, which are scripted."""

  def __init__(self):
    model = CAR.HYUNDAI_I30_2026
    fp = gen_empty_fingerprint()
    fp[2].update(dict.fromkeys((0x340, 0x420, 0x421, 0x485), 8))
    firmware = [structs.CarParams.CarFw.new_message(ecu=int(ecu), address=address, subAddress=subaddress or 0, fwVersion=versions[0])
                for (ecu, address, subaddress), versions in FW_VERSIONS[model].items()]
    ci = CarInterface(CarInterface.get_params(model, fp, firmware, False, False, False))
    self.state, self.parsers = ci.CS, ci.can_parsers
    self.packer = CANPacker(DBC[model][Bus.pt])
    self.tick = 0
    self.valid = []

  def run(self, ticks, camera=None, navi=None, cluster=True):
    for _ in range(ticks):
      frames = []
      for parser in self.parsers.values():
        for address in parser.addresses:
          name = parser.dbc.addr_to_msg[address].name
          if name in ("Navi_HU", "LKAS12") or (name == "CLU11" and not cluster):
            continue
          values = {"COUNTER": self.tick % 16} if "COUNTER" in parser.dbc.addr_to_msg[address].sigs else {}
          frames.append(self.packer.make_can_msg(name, parser.bus, values))
      if navi is not None and self.tick % 20 == 0:
        frames.append(self.packer.make_can_msg("Navi_HU", 0, {"SpeedLim_Nav_Clu": navi}))
      if camera is not None and self.tick % 10 == 0:
        address, data, bus = self.packer.make_can_msg("LKAS12", 2, {"CF_Lkas_TsrSpeed_Display_Clu": camera})
        frames.append((address, data.ljust(8, b"\x00"), bus))  # the car sends 8 bytes
      now = 1_000_000_000 + self.tick * TICK_NS
      for parser in self.parsers.values():
        parser.update([(now, frames)])
      self.state.out = self.state.update(self.parsers)
      self.valid.append(all(p.can_valid for p in self.parsers.values()))
      self.tick += 1
    return self.state.dashboard_limit.observation


class TestI30DashboardLimit(unittest.TestCase):
  def assert_limit(self, observation, kph):
    self.assertEqual(observation.status, Status.VALID)
    self.assertAlmostEqual(observation.speed_mps, kph * KPH, places=9)

  def test_camera_wins_over_navigation(self):
    self.assert_limit(Drive().run(400, camera=80, navi=120), 80)

  def test_navigation_fills_in_without_a_camera_number(self):
    drive = Drive()
    self.assert_limit(drive.run(400, camera=80, navi=120), 80)
    for raw in (0, 255):
      self.assert_limit(drive.run(400, camera=raw, navi=120), 120)

  def test_navigation_takes_over_when_the_camera_message_stops(self):
    drive = Drive()
    drive.run(400, camera=80, navi=120)
    self.assert_limit(drive.run(2000, navi=120), 120)

  def test_camera_works_without_navigation(self):
    self.assert_limit(Drive().run(400, camera=50), 50)

  def test_no_number_is_unknown(self):
    self.assertEqual(Drive().run(400, camera=0, navi=0).status, Status.UNKNOWN)

  def test_waits_for_cluster_units(self):
    drive = Drive()
    self.assertEqual(drive.run(400, camera=80, navi=120, cluster=False).observed_ns, 0)
    self.assert_limit(drive.run(20, camera=80, navi=120), 80)

  def test_sources_do_not_gate_can_valid(self):
    drive = Drive()
    drive.run(400)
    drive.run(400, camera=80, navi=120)
    drive.run(2000)
    self.assertTrue(all(drive.valid[50:]))


if __name__ == '__main__':
  unittest.main()
