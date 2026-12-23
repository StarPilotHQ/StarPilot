from types import SimpleNamespace
import unittest

from openpilot.starpilot.longitudinal.lead_gap_use import (MAX_BORROW, MIN_BRAKE_SCALE, MIN_FOLLOW, REPAY_RATE, LeadGapUse, camera_lead_ceiling,
                                                           lead_gap_use_owner)

DT = 0.05
FOLLOW = 1.2


def lead(d=0., v=0., a=0., present=True):
  return SimpleNamespace(present=present, dRel=d, vLead=v, aLeadK=a)


NONE = lead(present=False)


class TestLeadGapUse(unittest.TestCase):
  def settle(self, v_ego, first, second=NONE, follow=FOLLOW, seconds=2.):
    owner = LeadGapUse(DT)
    for _ in range(int(seconds / DT)):
      out = owner.update(v_ego, (first, second), follow, active=True)
    return owner, out

  def test_far_highway_lead_easing_off_is_discounted(self):
    _, (follow, scales) = self.settle(31., lead(85., 28., -1.))
    self.assertAlmostEqual(scales[0], MIN_BRAKE_SCALE)
    self.assertAlmostEqual(follow, FOLLOW - MAX_BORROW)

  def test_full_braking_when_room_is_short_or_speed_is_low(self):
    for name, v_ego, first in (("panic", 31., lead(45., 28., -6.)), ("close", 25., lead(12., 22., -2.)), ("town", 11., lead(40., 10., -1.)),
                               ("lead almost stopped", 20., lead(90., 5., -1.)), ("stopped", 20., lead(60., 0., 0.))):
      with self.subTest(name):
        _, (follow, scales) = self.settle(v_ego, first)
        self.assertEqual((follow, scales), (FOLLOW, (1., 1.)))

  def test_full_braking_returns_in_one_frame(self):
    owner, _ = self.settle(31., lead(85., 28., -1.))
    self.assertEqual(owner.update(31., (lead(45., 28., -6.), NONE), FOLLOW, active=True), (FOLLOW, (1., 1.)))

  def test_a_tight_second_lead_keeps_the_gap(self):
    _, (follow, scales) = self.settle(31., lead(85., 28., -1.), lead(20., 20., -3.))
    self.assertEqual((follow, scales[1]), (FOLLOW, 1.))

  def test_gap_is_given_back_slowly(self):
    owner, (before, _) = self.settle(31., lead(85., 28., -1.))
    after, _ = owner.update(31., (lead(85., 31., 0.), NONE), FOLLOW, active=True)
    self.assertAlmostEqual(after - before, REPAY_RATE * DT)

  def test_follow_never_drops_below_the_floor_or_a_shorter_setting(self):
    self.assertAlmostEqual(self.settle(31., lead(85., 28., -1.), follow=.9)[1][0], MIN_FOLLOW)
    self.assertEqual(self.settle(31., lead(85., 28., -1.), follow=.6)[1][0], .6)

  def test_inactive_resets(self):
    owner, _ = self.settle(31., lead(85., 28., -1.))
    self.assertEqual(owner.update(31., (lead(85., 28., -1.), NONE), FOLLOW, active=False), (FOLLOW, (1., 1.)))
    self.assertEqual(owner.borrow, 0.)

  def test_camera_only_slower_lead_never_adds_speed(self):
    camera = SimpleNamespace(present=True, dRel=100., vLead=13., radar=False)
    target = .5
    for _ in range(20):
      target = camera_lead_ceiling(18., camera, .5, target, DT)
    self.assertEqual(target, 0.)
    self.assertAlmostEqual(camera_lead_ceiling(18., camera, .5, .5, DT), .45)
    self.assertEqual(camera_lead_ceiling(18., camera, .1, .5, DT), .1)
    self.assertEqual(camera_lead_ceiling(18., camera, -1.5, 0., DT), -1.5)
    for name, v_ego, changes in (('radar', 18., {'radar': True}), ('no lead', 18., {'present': False}), ('same speed', 18., {'vLead': 17.}),
                                 ('near', 18., {'dRel': 50.}), ('slow', 7., {'vLead': 0.})):
      with self.subTest(name):
        self.assertEqual(camera_lead_ceiling(v_ego, SimpleNamespace(**{**vars(camera), **changes}), .5, 0., DT), .5)

  def test_lightning_only(self):
    for car, long, expected in (("FORD_F_150_LIGHTNING_MK1", True, True), ("FORD_F_150_LIGHTNING_MK1", False, False),
                                ("FORD_MUSTANG_MACH_E_MK1", True, False), ("HYUNDAI_IONIQ_6", True, False)):
      cp = SimpleNamespace(carFingerprint=car, openpilotLongitudinalControl=long)
      self.assertEqual(lead_gap_use_owner(cp, DT) is not None, expected)


if __name__ == "__main__":
  unittest.main()
