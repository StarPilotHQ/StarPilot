import unittest

from opendbc.car import gen_empty_fingerprint
from opendbc.car.ford.carcontroller import (LIGHTNING_REENGAGE_APPLY_JERK, LIGHTNING_REENGAGE_MAX_S, LIGHTNING_REENGAGE_STOPPING_S,
                                           LIGHTNING_STOP_APPLY_JERK, LIGHTNING_STOP_CREEP_DECEL, LIGHTNING_STOP_CREEP_MAX_M,
                                           LIGHTNING_STOP_CREEP_RELEASE_JERK, LIGHTNING_STOP_FINISH, LIGHTNING_STOP_HANDOVER_MAX_DECEL,
                                           LIGHTNING_STOP_HANDOVER_SPEED, LIGHTNING_STOP_REAPPLY_JERK, LIGHTNING_STOP_SETTLE_SPEED,
                                           LIGHTNING_STOP_TAPER_SPEED, CarController, LightningReengageCap, LightningStopProfile)
from opendbc.car.ford.interface import CarInterface
from opendbc.car.ford.values import CAR, DBC

DT = .02
STOP_ACCEL = -2.


def stop(v0, gain=1., cmd_ramp_from=-1.5):
  profile, v, dist, cmd, peak, trace = LightningStopProfile(), v0, 0., cmd_ramp_from, 0., []
  for _ in range(int(10 / DT)):
    cmd = max(STOP_ACCEL, cmd - 1. * DT)
    out = profile.update(cmd, v, stopping=True, standstill=v < .01, dt=DT)
    trace.append((v, out))
    if v <= 0.:
      break
    v = max(v + gain * out * DT, 0.)
    dist += v * DT
    peak = min(peak, gain * out)
  return dist, peak, trace


class TestLightningStopProfile(unittest.TestCase):
  def test_passes_through_outside_a_rolling_stopping_handoff(self):
    profile = LightningStopProfile()
    self.assertEqual(profile.update(-1.2, 10., stopping=False, standstill=False, dt=DT), -1.2)
    self.assertEqual(profile.update(-2., 0., stopping=True, standstill=True, dt=DT), -2.)

  def test_slow_entry_eases_to_a_light_brake_and_holds_it_until_standstill(self):
    profile, v, cmd, dist, trace = LightningStopProfile(), .45, -.6, 0., []
    while v > 0.:
      cmd = max(STOP_ACCEL, cmd - 1. * DT)
      out = profile.update(cmd, v, stopping=True, standstill=False, dt=DT)
      if v >= .05:
        trace.append(out)
      v = max(v + out * DT, 0.)
      dist += v * DT
    steps = [b - a for a, b in zip(trace, trace[1:], strict=False)]
    self.assertTrue(all(0. <= step <= LIGHTNING_STOP_CREEP_RELEASE_JERK * DT + 1e-9 for step in steps))
    self.assertAlmostEqual(trace[-1], -LIGHTNING_STOP_CREEP_DECEL)
    self.assertLess(dist, .4)
    self.assertEqual(profile.update(STOP_ACCEL, 0., stopping=True, standstill=True, dt=DT), profile.last)
    self.assertLess(profile.last, trace[-1])

  def test_creep_hold_gives_back_to_the_stopping_ramp_if_the_truck_keeps_rolling(self):
    profile, out, dist = LightningStopProfile(), 0., 0.
    for _ in range(int(10 / DT)):
      out = profile.update(STOP_ACCEL, .4, stopping=True, standstill=False, dt=DT)
      dist += .4 * DT
      if out <= STOP_ACCEL:
        break
    self.assertEqual(out, STOP_ACCEL)
    self.assertLess(dist, LIGHTNING_STOP_CREEP_MAX_M + -STOP_ACCEL / LIGHTNING_STOP_APPLY_JERK * .4 + .05)

  def test_handoff_stops_within_the_handoff_without_a_hard_grab(self):
    for v0 in (3.0, 3.5, 4.0):
      dist, peak, _ = stop(v0)
      self.assertLessEqual(dist, 6.)
      self.assertGreaterEqual(dist, v0 ** 2 / (2 * 1.8))
      self.assertGreater(peak, -1.9)

  def test_arriving_fast_never_grabs_past_the_cap(self):
    _, peak, _ = stop(5.2)
    self.assertGreaterEqual(peak, -2. - 1e-9)

  def test_weaker_than_commanded_braking_still_stops(self):
    dist, _, _ = stop(3.9, gain=.75)
    self.assertLess(dist, 7.)

  def test_braking_never_eases_through_the_friction_handover_except_to_the_cap(self):
    for v0 in (3.0, 3.9, 4.5):
      for gain in (.75, 1., 1.3):
        for ramp in (-1.5, -2.):
          _, _, trace = stop(v0, gain, ramp)
          handover = [out for v, out in trace if LIGHTNING_STOP_TAPER_SPEED < v <= LIGHTNING_STOP_SETTLE_SPEED]
          self.assertTrue(handover)
          self.assertTrue(all(b <= max(a, -LIGHTNING_STOP_HANDOVER_MAX_DECEL) + 1e-9 for a, b in zip(handover[:-1], handover[1:], strict=True)))
          self.assertLessEqual(handover[0], -LIGHTNING_STOP_FINISH[1][-1] + 1e-9)

  def test_a_firm_entry_releases_before_the_friction_handover(self):
    for v0 in (3.9, 4.5):
      for gain in (.75, 1., 1.3):
        _, _, trace = stop(v0, gain, cmd_ramp_from=-2.)
        settled = [out for v, out in trace if LIGHTNING_STOP_TAPER_SPEED < v <= LIGHTNING_STOP_SETTLE_SPEED]
        self.assertGreaterEqual(settled[0], -LIGHTNING_STOP_HANDOVER_MAX_DECEL - .02)
        self.assertTrue(all(b <= a + .011 for a, b in zip(settled[:-1], settled[1:], strict=True)))

  def test_finish_eases_in_the_last_mph_and_stays_under_the_soft_stop_limit(self):
    for v0 in (3.0, 4.4):
      for gain in (.75, 1., 1.3):
        _, _, trace = stop(v0, gain)
        last = [out for v, out in trace if .05 < v <= LIGHTNING_STOP_TAPER_SPEED]
        self.assertTrue(last)
        self.assertGreaterEqual(min(last), -LIGHTNING_STOP_HANDOVER_MAX_DECEL - 1e-9)
        self.assertGreater(last[-1], min(last) + .1)

  def test_standstill_returns_to_the_stopping_hold(self):
    profile = LightningStopProfile()
    profile.update(-1.5, 3.5, stopping=True, standstill=False, dt=DT)
    held = [profile.update(STOP_ACCEL, 0., stopping=True, standstill=True, dt=DT) for _ in range(100)]
    self.assertEqual(held[-1], STOP_ACCEL)
    self.assertTrue(all(b >= a - 3. * DT - 1e-9 for a, b in zip(held[:-1], held[1:], strict=True)))

  def test_eased_request_below_handover_is_rebuilt_gently(self):
    dist, _, trace = stop(1.4, cmd_ramp_from=-.45)
    outs = [out for _, out in trace]
    steps = [a - b for a, b in zip(outs, outs[1:], strict=False)]
    reached = next(i for i, out in enumerate(outs) if out <= -LIGHTNING_STOP_FINISH[1][-1] + 1e-9)
    self.assertTrue(all(step <= LIGHTNING_STOP_REAPPLY_JERK * DT + 1e-9 for step in steps[:reached]))
    self.assertLess(reached * DT, .7)
    self.assertLess(dist, 2.)

  def test_entry_above_handover_keeps_the_normal_apply_rate(self):
    profile = LightningStopProfile()
    first = profile.update(-.45, 3., stopping=True, standstill=False, dt=DT)
    second = profile.update(-.45, 3., stopping=True, standstill=False, dt=DT)
    self.assertGreater(first - second, LIGHTNING_STOP_REAPPLY_JERK * DT + 1e-6)

  def test_only_the_lightning_gets_the_profile(self):
    for candidate in (CAR.FORD_F_150_LIGHTNING_MK1, CAR.FORD_F_150_MK14, CAR.FORD_MUSTANG_MACH_E_MK1, CAR.FORD_ESCAPE_MK4):
      fp = gen_empty_fingerprint()
      fp[0][0x5A] = 8
      fp[2].update({0x3D6: 8, 0x186: 8})
      cp = CarInterface.get_params(candidate, fp, [], True, False, False)
      controller = CarController(DBC[candidate], cp)
      self.assertEqual(controller.stop_profile is not None, candidate == CAR.FORD_F_150_LIGHTNING_MK1)


class TestLightningReengageCap(unittest.TestCase):
  def run_cap(self, cap, accel, v, *, active=True, stopping=False, standstill=False):
    return cap.update(accel, v, long_active=active, stopping=stopping, standstill=standstill, dt=DT)

  def engage(self, v=.9):
    cap = LightningReengageCap()
    self.run_cap(cap, 0., v, active=False)
    return cap

  def test_request_after_a_slow_takeover_starts_at_the_creep_decel(self):
    cap = self.engage()
    self.assertAlmostEqual(self.run_cap(cap, -.46, .9), -LIGHTNING_STOP_CREEP_DECEL - LIGHTNING_REENGAGE_APPLY_JERK[0] * DT)
    self.assertEqual(self.run_cap(cap, -.2, .8), -.2)

  def test_firm_request_is_not_capped(self):
    cap = self.engage()
    self.assertEqual(self.run_cap(cap, -1.4, .9), -1.4)

  def test_fast_takeover_is_untouched(self):
    cap = self.engage(3.2)
    self.assertEqual(self.run_cap(cap, -.46, 3.1), -.46)

  def test_firmer_request_is_reached_before_the_cap_ends_without_a_step(self):
    for request in (-.46, -.9):
      cap = self.engage()
      outs = [self.run_cap(cap, request, .9) for _ in range(int(LIGHTNING_REENGAGE_MAX_S / DT) + 5)]
      self.assertGreater(outs[0], request)
      steps = [b - a for a, b in zip(outs, outs[1:], strict=False)]
      self.assertGreaterEqual(min(steps), -LIGHTNING_REENGAGE_APPLY_JERK[0] * DT - 1e-9)
      self.assertEqual(outs[int(LIGHTNING_REENGAGE_MAX_S / DT) - 1], request)

  def test_request_firming_at_the_end_of_the_window_is_still_ramped_into(self):
    cap = self.engage()
    for _ in range(int(LIGHTNING_REENGAGE_MAX_S / DT) - 5):
      self.run_cap(cap, -.29, .9)
    outs = [self.run_cap(cap, -.64, .9) for _ in range(60)]
    steps = [b - a for a, b in zip(outs, outs[1:], strict=False)]
    self.assertGreaterEqual(min(steps), -LIGHTNING_REENGAGE_APPLY_JERK[0] * DT - 1e-9)
    self.assertEqual(outs[-1], -.64)

  def test_faster_takeover_ramps_quicker_and_lets_only_firmer_requests_through(self):
    cap = self.engage(2.6)
    first = self.run_cap(cap, -1.2, 2.6)
    self.assertGreater(first, -.4)
    self.assertLess(first, -LIGHTNING_STOP_CREEP_DECEL - LIGHTNING_REENGAGE_APPLY_JERK[0] * DT)
    self.assertEqual(self.run_cap(cap, -1.6, 2.5), -1.6)
    self.assertEqual(self.run_cap(self.engage(.9), -1.2, .9), -1.2)

  def test_stopping_and_standstill_hand_back_to_the_stop_logic(self):
    cap = self.engage()
    outs = [self.run_cap(cap, -.46, .4, stopping=True) for _ in range(int(LIGHTNING_REENGAGE_STOPPING_S / DT) + 2)]
    self.assertEqual(outs[-1], -.46)
    self.assertEqual(self.run_cap(cap, -.46, .4), -.46)
    cap = self.engage()
    self.assertEqual(self.run_cap(cap, -.46, .9, standstill=True), -.46)
    self.assertEqual(self.run_cap(cap, -.46, .9), -.46)

  def test_stopping_left_over_from_the_last_stop_does_not_cancel(self):
    for active_first in (False, True):
      cap = self.engage(.7)
      if active_first:
        self.run_cap(cap, -.03, .7)
      for _ in range(int(.2 / DT)):
        self.run_cap(cap, -.12, .7, stopping=True)
      self.assertGreater(self.run_cap(cap, -.41, .73), -.41)

  def test_continuous_engagement_never_arms(self):
    cap = LightningReengageCap()
    self.run_cap(cap, 0., 5.)
    self.assertEqual(self.run_cap(cap, -.46, .9), -.46)

  def test_only_the_lightning_gets_the_cap(self):
    for candidate in (CAR.FORD_F_150_LIGHTNING_MK1, CAR.FORD_MUSTANG_MACH_E_MK1):
      fp = gen_empty_fingerprint()
      fp[0][0x5A] = 8
      fp[2].update({0x3D6: 8, 0x186: 8})
      cp = CarInterface.get_params(candidate, fp, [], True, False, False)
      controller = CarController(DBC[candidate], cp)
      self.assertEqual(controller.reengage_cap is not None, candidate == CAR.FORD_F_150_LIGHTNING_MK1)


if __name__ == "__main__":
  unittest.main()
