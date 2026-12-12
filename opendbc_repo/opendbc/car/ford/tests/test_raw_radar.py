import math
import unittest

from opendbc.can import CANPacker
from opendbc.car import gen_empty_fingerprint
from opendbc.car.ford.fordcan import CanBus
from opendbc.car.ford.interface import CarInterface
from opendbc.car.ford.radar_interface import (RAW_LATERAL_PRIOR, RAW_LATERAL_SETTLE, RAW_RADAR_HOLD_NS, RAW_RADAR_MSG_COUNT,
                                              RAW_RADAR_TRACK_ID_BASE, LateralOffset, RadarInterface, raw_radar_enabled)
from opendbc.car.ford.values import CAR, FORD_CANFD_CARS, FORD_CLASSIC_CARS, RADAR

DT_NS = 50_000_000


def params(candidate):
  fingerprint = gen_empty_fingerprint()
  fingerprint[0][0x5A] = 8
  fingerprint[2][0x3D6] = 8
  fingerprint[2][0x186] = 8
  return CarInterface.get_params(candidate, fingerprint, [], True, False, False)


class TestFordRawRadar(unittest.TestCase):
  def setUp(self):
    self.CP = params(CAR.FORD_F_150_LIGHTNING_MK1)
    self.CAN = CanBus(self.CP)
    self.raw_packer = CANPacker(RADAR.DELPHI_MRR_64)
    self.pt_packer = CANPacker(RADAR.STEER_ASSIST_DATA)
    self.ri = RadarInterface(self.CP)
    self.t = 0
    self.scan = 0

  def frames(self, detections, skip_raw=False):
    out = []
    if not skip_raw:
      for ii in range(1, RAW_RADAR_MSG_COUNT + 1):
        values = {}
        for iii in range(1, (6 if ii < RAW_RADAR_MSG_COUNT else 3) + 1):
          values[f"CAN_SCAN_INDEX_2LSB_{ii:02d}_{iii:02d}"] = self.scan
          slot = (ii - 1) * 6 + iii - 1
          if slot < len(detections):
            dist, azimuth, rate = detections[slot]
            values.update({f"CAN_DET_VALID_LEVEL_{ii:02d}_{iii:02d}": 1, f"CAN_DET_RANGE_{ii:02d}_{iii:02d}": dist,
                           f"CAN_DET_AZIMUTH_{ii:02d}_{iii:02d}": azimuth, f"CAN_DET_RANGE_RATE_{ii:02d}_{iii:02d}": rate})
        out.append(self.raw_packer.make_can_msg(f"MRR_Detection_{ii:03d}", self.CAN.radar, values))
    out.append(self.pt_packer.make_can_msg("Steer_Assist_Data", self.CAN.camera, {"CmbbObjConfdnc_D_Stat": 0}))
    self.t += DT_NS
    self.scan = (self.scan + 1) % 4
    return self.ri.update([(self.t, out)])

  def run_cycles(self, n, detections, skip_raw=False):
    ret = None
    for _ in range(n):
      ret = self.frames(detections, skip_raw) or ret
    return ret

  def test_enabled_only_on_the_lightning_and_mach_e(self):
    enabled = {CAR.FORD_F_150_LIGHTNING_MK1, CAR.FORD_MUSTANG_MACH_E_MK1}
    for candidate in FORD_CANFD_CARS | FORD_CLASSIC_CARS:
      with self.subTest(candidate=candidate):
        cp = params(candidate)
        self.assertEqual(raw_radar_enabled(cp), candidate in enabled)
        if not cp.radarUnavailable:
          self.assertEqual(RadarInterface(cp).raw is not None, candidate in enabled)

  def test_detection_becomes_a_left_positive_raw_track(self):
    ret = self.run_cycles(8, [(40.0, 0.05, -2.0)])
    raw = [p for p in ret.points if p.trackId >= RAW_RADAR_TRACK_ID_BASE]
    self.assertEqual(len(raw), 1)
    offset, slope = RAW_LATERAL_PRIOR[CAR.FORD_F_150_LIGHTNING_MK1]
    d_rel = 40.0 * math.cos(0.05)
    self.assertAlmostEqual(raw[0].dRel, d_rel, delta=0.05)
    self.assertAlmostEqual(raw[0].yRel, 40.0 * math.sin(0.05) - offset - slope * d_rel, delta=0.05)
    self.assertAlmostEqual(raw[0].vRel, -2.0, delta=0.05)
    self.assertLess(raw[0].trackId, 2 ** 31)

  def test_far_side_and_near_long_range_detections_are_dropped(self):
    ret = self.run_cycles(8, [(60.0, 0.4, 0.0), (20.0, 0.0, 0.0)])
    raw = [p for p in ret.points if p.trackId >= RAW_RADAR_TRACK_ID_BASE]
    self.assertEqual([round(p.dRel) for p in raw], [20])

  def test_lateral_offset_is_learned_from_any_start_and_ignores_outliers(self):
    for start in ((0., 0.), (.3, .007), RAW_LATERAL_PRIOR[CAR.FORD_F_150_LIGHTNING_MK1]):
      with self.subTest(start=start):
        learner = LateralOffset(*start)
        for k in range(4 * RAW_LATERAL_SETTLE):
          d = 10. + (k * 7) % 80
          learner.update(d, -.2 - .005 * d + (.3 if k % 2 else -.3))
        offset, slope = learner.estimate()
        for d in (30., 60.):
          self.assertAlmostEqual(offset + slope * d, -.2 - .005 * d, delta=.05)
        for _ in range(50):
          learner.update(40., 5.)
        self.assertEqual((offset, slope), learner.estimate())

  def test_ford_target_teaches_raw_detections_their_lateral_offset(self):
    self.ri.raw.lateral = LateralOffset(0., 0.)
    self.ri.raw.scan_offset = (0., 0.)
    true_offset = .6
    for _ in range(4 * RAW_LATERAL_SETTLE):
      self.frames_with_ford([(40.0, math.atan2(true_offset, 40.0), -2.0)], 40.0, 0.)
    raw = [p for p in self.frames_with_ford([(40.0, math.atan2(true_offset, 40.0), -2.0)], 40.0, 0.).points
           if p.trackId >= RAW_RADAR_TRACK_ID_BASE]
    self.assertAlmostEqual(raw[0].yRel, 0., delta=.1)

  def frames_with_ford(self, detections, distance, y_rel):
    out = []
    for ii in range(1, RAW_RADAR_MSG_COUNT + 1):
      values = {f"CAN_SCAN_INDEX_2LSB_{ii:02d}_{iii:02d}": self.scan for iii in range(1, (6 if ii < RAW_RADAR_MSG_COUNT else 3) + 1)}
      if ii == 1:
        for slot, (dist, azimuth, rate) in enumerate(detections, start=1):
          values.update({f"CAN_DET_VALID_LEVEL_01_{slot:02d}": 1, f"CAN_DET_RANGE_01_{slot:02d}": dist,
                         f"CAN_DET_AZIMUTH_01_{slot:02d}": azimuth, f"CAN_DET_RANGE_RATE_01_{slot:02d}": rate})
      out.append(self.raw_packer.make_can_msg(f"MRR_Detection_{ii:03d}", self.CAN.radar, values))
    out.append(self.pt_packer.make_can_msg("Steer_Assist_Data", self.CAN.camera, {
      "CmbbObjConfdnc_D_Stat": 2, "CmbbObjDistLong_L_Actl": distance, "CmbbObjDistLat_L_Actl": y_rel, "CmbbObjRelLong_V_Actl": -2.}))
    self.t += DT_NS
    self.scan = (self.scan + 1) % 4
    return self.ri.update([(self.t, out)])

  def test_missing_raw_frames_never_raise_a_radar_error(self):
    self.run_cycles(8, [(40.0, 0.0, 0.0)])
    held = self.run_cycles(3, [], skip_raw=True)
    self.assertFalse(held.errors.canError)
    self.assertEqual(len([p for p in held.points if p.trackId >= RAW_RADAR_TRACK_ID_BASE]), 1)
    gone = self.run_cycles(RAW_RADAR_HOLD_NS // DT_NS + 1, [], skip_raw=True)
    self.assertFalse(gone.errors.canError)
    self.assertEqual([p for p in gone.points if p.trackId >= RAW_RADAR_TRACK_ID_BASE], [])


if __name__ == "__main__":
  unittest.main()
