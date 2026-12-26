import unittest

from opendbc.can import CANPacker
from opendbc.car.ford.fordcan import CanBus
from opendbc.car.ford.radar_interface import (RAW_RADAR_MSG_COUNT, RAW_RADAR_TRACK_ID_BASE, STEER_ASSIST_BRIDGE_FRAMES,
                                              RadarInterface)
from opendbc.car.ford.tests.test_raw_radar import params
from opendbc.car.ford.values import CAR, RADAR

DT_NS = 50_000_000
LEAD_SPEED = 2.


class SteerAssistDriver:
  def __init__(self, candidate):
    self.CP = params(candidate)
    self.CAN = CanBus(self.CP)
    self.ri = RadarInterface(self.CP)
    self.packer = CANPacker(RADAR.STEER_ASSIST_DATA)
    self.raw_packer = CANPacker(RADAR.DELPHI_MRR_64)
    self.t = 0
    self.scan = 0

  def step(self, distance=None, rel_v=0., raw=None):
    out = []
    if raw is not None:
      for ii in range(1, RAW_RADAR_MSG_COUNT + 1):
        values = {f"CAN_SCAN_INDEX_2LSB_{ii:02d}_{iii:02d}": self.scan for iii in range(1, (6 if ii < RAW_RADAR_MSG_COUNT else 3) + 1)}
        if ii == 1:
          for slot, (dist, rate) in enumerate(raw, start=1):
            values.update({f"CAN_DET_VALID_LEVEL_01_{slot:02d}": 1, f"CAN_DET_RANGE_01_{slot:02d}": dist,
                           f"CAN_DET_AZIMUTH_01_{slot:02d}": 0., f"CAN_DET_RANGE_RATE_01_{slot:02d}": rate})
        out.append(self.raw_packer.make_can_msg(f"MRR_Detection_{ii:03d}", self.CAN.radar, values))
      self.scan = (self.scan + 1) % 4
    values = {"CmbbObjConfdnc_D_Stat": 0} if distance is None else {"CmbbObjConfdnc_D_Stat": 2, "CmbbObjDistLong_L_Actl": distance,
                                                                     "CmbbObjRelLong_V_Actl": rel_v, "CmbbObjDistLat_L_Actl": 0.}
    out.append(self.packer.make_can_msg("Steer_Assist_Data", self.CAN.camera, values))
    self.t += DT_NS
    ret = self.ri.update([(self.t, out)])
    return [p for p in ret.points if p.trackId < RAW_RADAR_TRACK_ID_BASE]


class TestSteerAssistLead(unittest.TestCase):
  def pull_away(self, driver, frames, start=8., raw=False):
    pts = []
    for k in range(frames):
      d = start + LEAD_SPEED * k * DT_NS / 1e9
      pts = driver.step(d, raw=[(d, LEAD_SPEED)] if raw else None)
    return pts

  def test_distance_derived_speed_is_not_under_read_while_history_fills(self):
    pts = self.pull_away(SteerAssistDriver(CAR.FORD_MUSTANG_MACH_E_MK1), 6)
    self.assertAlmostEqual(pts[0].vRel, LEAD_SPEED, delta=.3)

  def test_short_dropout_keeps_the_track_and_its_speed(self):
    driver = SteerAssistDriver(CAR.FORD_MUSTANG_MACH_E_MK1)
    before = self.pull_away(driver, 25)[0]
    track_id, d = before.trackId, before.dRel
    for _ in range(5):
      self.assertEqual(driver.step(None), [])
    after = driver.step(d + LEAD_SPEED * 6 * DT_NS / 1e9)[0]
    self.assertEqual(after.trackId, track_id)
    self.assertAlmostEqual(after.vRel, LEAD_SPEED, delta=.3)

  def test_long_dropout_or_a_different_object_is_a_new_track(self):
    driver = SteerAssistDriver(CAR.FORD_MUSTANG_MACH_E_MK1)
    track_id = self.pull_away(driver, 25)[0].trackId
    for _ in range(STEER_ASSIST_BRIDGE_FRAMES + 1):
      driver.step(None)
    self.assertNotEqual(driver.step(15.)[0].trackId, track_id)
    driver = SteerAssistDriver(CAR.FORD_MUSTANG_MACH_E_MK1)
    track_id = self.pull_away(driver, 25)[0].trackId
    driver.step(None)
    self.assertNotEqual(driver.step(30.)[0].trackId, track_id)

  def test_lightning_new_target_takes_raw_radar_doppler(self):
    driver = SteerAssistDriver(CAR.FORD_F_150_LIGHTNING_MK1)
    for k in range(8):
      driver.step(None, raw=[(8. + LEAD_SPEED * k * DT_NS / 1e9, LEAD_SPEED)])
    pts = driver.step(8.4, raw=[(8.4, LEAD_SPEED)])
    self.assertAlmostEqual(pts[0].vRel, LEAD_SPEED, delta=.1)

  def test_lightning_ignores_raw_clutter_that_disagrees_with_the_lead(self):
    driver = SteerAssistDriver(CAR.FORD_F_150_LIGHTNING_MK1)
    for _ in range(25):
      driver.step(20., raw=[(20., -10.)])
    driver.step(20., rel_v=-.1, raw=[(20., -10.)])
    pts = driver.step(20., raw=[(20., -10.)])
    self.assertAlmostEqual(pts[0].vRel, 0., delta=.3)

  def test_lightning_new_target_never_takes_the_doppler_alias(self):
    # Real event: the radar shows a car that drives away a second time, 29.8 m/s slower. The Ford target came back with
    # relative speed 0 (not closing) and took the alias: a full brake on a free road.
    for echoes in ([-21.3, 8.6], [8.6, -21.3], [-21.3]):
      driver = SteerAssistDriver(CAR.FORD_F_150_LIGHTNING_MK1)
      for k in range(8):
        driver.step(None, raw=[(80. + .43 * k, v) for v in echoes])
      for k in range(8, 14):
        pts = driver.step(80. + .43 * k, raw=[(80. + .43 * k, v) for v in echoes])
        self.assertGreater(pts[0].vRel, -.1)

  def test_lightning_keeps_the_ford_closing_speed(self):
    driver = SteerAssistDriver(CAR.FORD_F_150_LIGHTNING_MK1)
    for k in range(8):
      pts = driver.step(60. - .5 * k, rel_v=-10., raw=[(60. - .5 * k, -10.)])
    self.assertAlmostEqual(pts[0].vRel, -10., delta=.1)

  def test_stationary_clutter_short_of_a_departing_lead_is_not_its_speed(self):
    driver = SteerAssistDriver(CAR.FORD_F_150_LIGHTNING_MK1)
    for _ in range(8):
      driver.step(None, raw=[(3.4, 0.)])
    for k in range(6):
      pts = driver.step(5.2 + LEAD_SPEED * k * DT_NS / 1e9, raw=[(3.4, 0.)])
    self.assertAlmostEqual(pts[0].vRel, LEAD_SPEED, delta=.3)

  def test_other_fords_never_borrow_raw_speed(self):
    self.assertIsNone(SteerAssistDriver(CAR.FORD_F_150_MK14).ri.raw)


if __name__ == "__main__":
  unittest.main()
