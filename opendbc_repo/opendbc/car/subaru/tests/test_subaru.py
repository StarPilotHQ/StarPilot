import unittest

from opendbc.can import CANParser
from opendbc.car.can_definitions import CanData
from opendbc.car.subaru.fingerprints import FW_VERSIONS


class TestSubaruFingerprint(unittest.TestCase):
  def test_fw_version_format(self):
    for platform, fws_per_ecu in FW_VERSIONS.items():
      for (ecu, _, _), fws in fws_per_ecu.items():
        fw_size = len(fws[0])
        for fw in fws:
          assert len(fw) == fw_size, f"{platform} {ecu}: {len(fw)} {fw_size}"


class TestSubaruPreglobalWheelSpeed(unittest.TestCase):
  def test_matches_car_speed(self):
    # Brake_Pedal and Wheel_Speeds from a 2019 Outback at a steady 57 mph. The car's own speed was within 0.4% of GPS.
    msgs = [CanData(0xD1, bytes.fromhex("54060084"), 0), CanData(0xD4, bytes.fromhex("5406570655065306"), 0)]
    for dbc in ("subaru_outback_2015_generated", "subaru_outback_2019_generated", "subaru_forester_2017_generated"):
      cp = CANParser(dbc, [("Brake_Pedal", 50), ("Wheel_Speeds", 50)], 0)
      cp.update([(1, msgs)])
      for wheel in ("FL", "FR", "RL", "RR"):
        with self.subTest(dbc=dbc, wheel=wheel):
          self.assertAlmostEqual(91.1, cp.vl["Brake_Pedal"]["Speed"], delta=0.1)
          self.assertAlmostEqual(cp.vl["Brake_Pedal"]["Speed"], cp.vl["Wheel_Speeds"][wheel], delta=0.5)
