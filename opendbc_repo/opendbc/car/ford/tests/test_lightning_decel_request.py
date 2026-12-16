import unittest

from opendbc.can import CANPacker, CANParser
from opendbc.car import gen_empty_fingerprint
from opendbc.car.ford import fordcan
from opendbc.car.ford.carcontroller import LIGHTNING_DECEL_OFF, LIGHTNING_DECEL_ON, CarController, LightningDecelRequest
from opendbc.car.ford.interface import CarInterface
from opendbc.car.ford.values import CAR, DBC
from opendbc.car import Bus


def params(candidate):
  fp = gen_empty_fingerprint()
  fp[0][0x5A] = 8
  fp[2].update({0x3D6: 8, 0x186: 8})
  return CarInterface.get_params(candidate, fp, [], True, False, False)


class TestLightningDecelRequest(unittest.TestCase):
  def test_decel_bit_waits_for_stock_like_braking_and_releases_with_hysteresis(self):
    req = LightningDecelRequest()
    step = lambda a: req.update(a, coast_allowed=True, brake_request=True, long_active=True)  # noqa: E731
    self.assertFalse(step(LIGHTNING_DECEL_ON + .01))
    self.assertTrue(step(LIGHTNING_DECEL_ON - .01))
    self.assertTrue(step(LIGHTNING_DECEL_OFF - .01))
    self.assertFalse(step(LIGHTNING_DECEL_OFF + .01))

  def test_outside_coasting_the_decel_bit_follows_the_brake_request(self):
    req = LightningDecelRequest()
    self.assertTrue(req.update(-.05, coast_allowed=False, brake_request=True, long_active=True))
    self.assertFalse(req.update(-1., coast_allowed=False, brake_request=False, long_active=True))
    self.assertFalse(req.update(-1., coast_allowed=True, brake_request=True, long_active=False))

  def test_message_carries_pre_charge_and_decel_separately(self):
    cp = params(CAR.FORD_F_150_LIGHTNING_MK1)
    packer, can = CANPacker(DBC[cp.carFingerprint][Bus.pt]), fordcan.CanBus(cp)
    parser = CANParser(DBC[cp.carFingerprint][Bus.pt], [("ACCDATA", 0)], can.main)
    for precharge, decel in ((True, False), (True, True), (False, False)):
      addr, dat, bus = fordcan.create_acc_msg(packer, can, True, -.3, -.3, False, precharge, 0., decel_request=decel)
      parser.update([(0, [(addr, dat, bus)])])
      self.assertEqual(parser.vl["ACCDATA"]["AccBrkPrchg_B_Rq"], int(precharge))
      self.assertEqual(parser.vl["ACCDATA"]["AccBrkDecel_B_Rq"], int(decel))

  def test_only_the_lightning_splits_the_bits(self):
    for candidate in (CAR.FORD_F_150_LIGHTNING_MK1, CAR.FORD_MUSTANG_MACH_E_MK1, CAR.FORD_F_150_MK14):
      cp = params(candidate)
      self.assertEqual(CarController(DBC[candidate], cp).decel_request is not None, candidate == CAR.FORD_F_150_LIGHTNING_MK1)


if __name__ == "__main__":
  unittest.main()
