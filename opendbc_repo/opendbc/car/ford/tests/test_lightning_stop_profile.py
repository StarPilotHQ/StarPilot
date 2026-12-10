import unittest

from opendbc.car import gen_empty_fingerprint
from opendbc.car.ford.carcontroller import (LIGHTNING_STOP_BUDGET_M, LIGHTNING_STOP_MIN_DECEL, CarController,
                                           LightningStopProfile)
from opendbc.car.ford.interface import CarInterface
from opendbc.car.ford.values import CAR, DBC

DT = .02
STOP_ACCEL = -2.


def stop(v0, gain=1., cmd_ramp_from=-1.5):
  profile, v, dist, cmd, peak, outputs = LightningStopProfile(), v0, 0., cmd_ramp_from, 0., []
  for _ in range(int(10 / DT)):
    cmd = max(STOP_ACCEL, cmd - 1. * DT)
    out = profile.update(cmd, v, stopping=True, standstill=v < .01, dt=DT)
    outputs.append(out)
    if v <= 0.:
      break
    v = max(v + gain * out * DT, 0.)
    dist += v * DT
    peak = min(peak, gain * out)
  return dist, peak, outputs


class TestLightningStopProfile(unittest.TestCase):
  def test_passes_through_outside_a_rolling_stopping_handoff(self):
    profile = LightningStopProfile()
    self.assertEqual(profile.update(-1.2, 10., stopping=False, standstill=False, dt=DT), -1.2)
    self.assertEqual(profile.update(-2., .3, stopping=True, standstill=False, dt=DT), -2.)
    self.assertEqual(profile.update(-2., 0., stopping=True, standstill=True, dt=DT), -2.)

  def test_handoff_stops_gently_within_the_budget(self):
    for v0 in (3.0, 3.5, 4.2):
      dist, peak, _ = stop(v0)
      # the 0.5 m remaining-distance floor overruns the budget
      self.assertLessEqual(dist, 5.5)
      self.assertGreaterEqual(dist, LIGHTNING_STOP_BUDGET_M - 1.5)
      self.assertGreater(peak, min(-1.5, -v0 ** 2 / (2 * LIGHTNING_STOP_BUDGET_M)) - .1)

  def test_weaker_than_commanded_braking_still_stops_inside_the_handoff(self):
    dist, _, _ = stop(4.2, gain=.75)
    self.assertLess(dist, 6.)

  def test_standstill_returns_to_the_stopping_hold(self):
    _, _, outputs = stop(3.5)
    profile = LightningStopProfile()
    profile.update(-1.5, 3.5, stopping=True, standstill=False, dt=DT)
    held = [profile.update(STOP_ACCEL, 0., stopping=True, standstill=True, dt=DT) for _ in range(100)]
    self.assertEqual(held[-1], STOP_ACCEL)
    self.assertTrue(all(b >= a - 3. * DT - 1e-9 for a, b in zip(held[:-1], held[1:], strict=True)))
    self.assertLessEqual(max(o for o in outputs if o < 0), -LIGHTNING_STOP_MIN_DECEL + 1e-9)

  def test_only_the_lightning_gets_the_profile(self):
    for candidate in (CAR.FORD_F_150_LIGHTNING_MK1, CAR.FORD_F_150_MK14, CAR.FORD_MUSTANG_MACH_E_MK1, CAR.FORD_ESCAPE_MK4):
      fp = gen_empty_fingerprint()
      fp[0][0x5A] = 8
      fp[2].update({0x3D6: 8, 0x186: 8})
      cp = CarInterface.get_params(candidate, fp, [], True, False, False)
      controller = CarController(DBC[candidate], cp)
      self.assertEqual(controller.stop_profile is not None, candidate == CAR.FORD_F_150_LIGHTNING_MK1)


if __name__ == "__main__":
  unittest.main()
