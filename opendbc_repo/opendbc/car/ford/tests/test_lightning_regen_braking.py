import unittest

from opendbc.car import gen_empty_fingerprint
from opendbc.car.ford.carcontroller import (LIGHTNING_REGEN_FALLBACK_S, LIGHTNING_REGEN_MAX_DECEL, LIGHTNING_REGEN_MIN_SPEED,
                                           LIGHTNING_REGEN_RESPONSE_S, CarController, LightningRegenBraking)
from opendbc.car.ford.interface import CarInterface
from opendbc.car.ford.values import CAR, DBC

DT = .02


def run(steps, accel, a_ego, v=8., lamp=True, regen=None):
  regen = regen or LightningRegenBraking(DT)
  return regen, [regen.update(accel, v, a_ego, lamp, True) for _ in range(steps)]


class TestLightningRegenBraking(unittest.TestCase):
  def test_followed_braking_stays_on_regen(self):
    _, used = run(200, -1.5, -1.5)
    self.assertTrue(all(used))

  def test_truck_not_following_falls_back_and_stays_on_the_brakes_until_braking_ends(self):
    regen, used = run(int((LIGHTNING_REGEN_RESPONSE_S + LIGHTNING_REGEN_FALLBACK_S) / DT) + 5, -1.5, -.6)
    self.assertTrue(used[0])
    self.assertFalse(used[-1])
    self.assertFalse(regen.update(-1.5, 8., -1.5, True, True))
    regen.update(0., 8., 0., True, True)
    self.assertTrue(regen.update(-1.5, 8., -1.5, True, True))

  def test_dark_stop_lamps_fall_back(self):
    _, used = run(int(LIGHTNING_REGEN_RESPONSE_S / DT) + 5, -1.5, -1.5, lamp=False)
    self.assertFalse(used[-1])
    _, used = run(100, -.4, -.4, lamp=False)
    self.assertTrue(all(used))

  def test_brakes_below_walking_pace_beyond_regen_and_when_not_eligible(self):
    for accel, v in ((-1., LIGHTNING_REGEN_MIN_SPEED - .01), (-LIGHTNING_REGEN_MAX_DECEL - .1, 8.)):
      with self.subTest(accel=accel, v=v):
        self.assertFalse(LightningRegenBraking(DT).update(accel, v, accel, True, True))
    self.assertFalse(LightningRegenBraking(DT).update(-1., 8., -1., True, False))

  def test_only_the_lightning_gets_regen_braking(self):
    for candidate in (CAR.FORD_F_150_LIGHTNING_MK1, CAR.FORD_MUSTANG_MACH_E_MK1, CAR.FORD_F_150_MK14):
      fp = gen_empty_fingerprint()
      fp[0][0x5A] = 8
      fp[2].update({0x3D6: 8, 0x186: 8})
      cp = CarInterface.get_params(candidate, fp, [], True, False, False)
      self.assertEqual(CarController(DBC[candidate], cp).regen is not None, candidate == CAR.FORD_F_150_LIGHTNING_MK1)


if __name__ == "__main__":
  unittest.main()
