import unittest
from dataclasses import replace
from types import SimpleNamespace as NS

from openpilot.starpilot.curve_speed.runtime import DriverEvent, Frame, Runtime
from openpilot.starpilot.curve_speed.status import StatusPublisher, observation
from openpilot.starpilot.curve_speed.target import ComfortShape, CurveProfile, evaluate


BASE = 10_000_000_000


def frame(n: int, **kwargs) -> Frame:
  now = BASE + n * 50_000_000
  profile = CurveProfile((0.01,), (0.0,), now)
  return replace(Frame(now, now, True, profile, True, True, True, False, 30.0, 25.0,
                       0.01, False, False, False, False, 1, False), **kwargs)


def arm_selected(rt: Runtime, **kwargs) -> None:
  for n in range(1, 27):
    item = frame(n, **kwargs)
    rt.step(item)
    rt.confirm_applied(item.now_ns, applied=True)
  assert rt.was_controlling


class TestCurveRuntime(unittest.TestCase):
  def test_vehicle_comfort_shape_owns_the_envelope(self):
    shape = ComfortShape((0.0026, 0.006), (2.0, 1.8))
    learned, shaped = Runtime(enabled=True), Runtime(enabled=True)
    shaped.comfort_shape = shape
    for n in range(1, 60):
      now = BASE + n * 50_000_000
      profile = CurveProfile((0.0, 0.0015), (0.0, 20.0), now, (35.0, 35.0))
      item = frame(n, profile=profile, cruise_mps=37.0, ego_mps=35.0, measured_curvature=0.0)
      before, after = learned.step(item), shaped.step(item)
      assert before.candidate_mps == evaluate(profile, learned.curve, 37.0).speed_mps
      assert after.candidate_mps == evaluate(profile, shape, 37.0).speed_mps
    assert before.ceiling_mps is not None and before.ceiling_mps < 35.0
    assert after.ceiling_mps is None and after.candidate_mps is not None and after.candidate_mps >= 36.5

  def test_runaway_plan_points_do_not_lower_the_ceiling(self):
    runaway, reachable = Runtime(enabled=True), Runtime(enabled=True)
    for n in range(1, 60):
      now = BASE + n * 50_000_000
      far = runaway.step(frame(n, profile=CurveProfile((0.0, 0.01), (0.0, 150.0), now, (35.0, 41.0)), cruise_mps=37.0,
                               ego_mps=35.0, measured_curvature=0.0))
      real = reachable.step(frame(n, profile=CurveProfile((0.0, 0.01), (0.0, 150.0), now, (35.0, 39.0)), cruise_mps=37.0,
                                  ego_mps=35.0, measured_curvature=0.0))
    assert far.candidate_mps == 37.0 and far.ceiling_mps is None
    assert real.ceiling_mps is not None and real.ceiling_mps < 35.0

  def test_clear_road_cruise_raise_is_not_a_ceiling(self):
    rt = Runtime(enabled=True)
    cruise = 15.0
    for n in range(1, 120):
      if n >= 28 and n % 14 == 0:
        cruise += 5 / 3.6
      straight = CurveProfile((0.0,), (0.0,), BASE + n * 50_000_000)
      self.assertIsNone(rt.step(frame(n, profile=straight, cruise_mps=cruise, ego_mps=14.0, measured_curvature=0.0)).ceiling_mps)

  def test_curve_right_after_cruise_raise_keeps_its_ceiling(self):
    rt = Runtime(enabled=True)
    for n in range(1, 40):
      now = BASE + n * 50_000_000
      profile = CurveProfile((0.0,), (0.0,), now) if n < 22 else CurveProfile((0.008,), (50.0,), now)
      cruise = 20.0 + (5 / 3.6 if n >= 21 else 0.0)
      ceiling = rt.step(frame(n, profile=profile, cruise_mps=cruise, ego_mps=19.0, measured_curvature=0.0)).ceiling_mps
      if n == 21:
        self.assertIsNone(ceiling)
        self.assertTrue(rt.cruise_lag)
      if n >= 22:
        self.assertIsNotNone(ceiling)
        self.assertEqual(ceiling, rt.filter.target)

  def test_cruise_raise_during_curve_release_keeps_its_ceiling(self):
    rt = Runtime(enabled=True)
    for n in range(1, 40):
      now = BASE + n * 50_000_000
      profile = CurveProfile((0.008,), (50.0,), now) if 20 <= n < 25 else CurveProfile((0.0,), (0.0,), now)
      cruise = 20.0 + (5 / 3.6 if n >= 26 else 0.0)
      result = rt.step(frame(n, profile=profile, cruise_mps=cruise, ego_mps=20.0, measured_curvature=0.0))
      self.assertFalse(rt.cruise_lag)
      if n >= 26 and rt.filter.target is not None and rt.filter.target < cruise - 0.5:
        self.assertEqual(result.ceiling_mps, rt.filter.target)

  def test_stale_frames_restart_clear_road_wait(self):
    rt = Runtime(enabled=True)
    for n in range(1, 30):
      rt.step(frame(n, profile=CurveProfile((0.0,), (0.0,), BASE + n * 50_000_000), cruise_mps=15.0, ego_mps=14.0,
                    measured_curvature=0.0))
    rt.step(frame(30, inputs_fresh=False, cruise_mps=15.0, ego_mps=14.0, measured_curvature=0.0))
    self.assertEqual(rt.clear_ns, 0)
    rt.step(frame(31, profile=CurveProfile((0.0,), (0.0,), BASE + 31 * 50_000_000), cruise_mps=15.0 + 5 / 3.6,
                  ego_mps=14.0, measured_curvature=0.0))
    self.assertFalse(rt.cruise_lag)

  def test_disabled_diagnostic_has_no_authority(self):
    result = Runtime(enabled=False).step(frame(1))
    assert result.candidate_mps is not None
    self.assertLess(result.candidate_mps, 30.0)
    self.assertIsNone(result.ceiling_mps)

  def test_qualified_cap_and_axis_exclusions(self):
    rt = Runtime(enabled=True)
    self.assertIsNotNone(rt.step(frame(1)).ceiling_mps)
    self.assertIsNone(rt.step(frame(2, system_longitudinal=False)).ceiling_mps)
    self.assertIsNone(rt.step(frame(3, force_decel=True)).ceiling_mps)
    self.assertIsNotNone(rt.step(frame(4, blinker=True)).ceiling_mps)
    self.assertIsNone(rt.step(frame(5, long_active=False)).ceiling_mps)

  def test_manual_gas_releases_cap_even_when_long_active_stays_true(self):
    rt = Runtime(enabled=True)
    arm_selected(rt)
    self.assertIsNone(rt.step(frame(27, gas_pressed=True)).ceiling_mps)
    self.assertIsNone(rt.step(frame(28, gas_pressed=False)).ceiling_mps)
    self.assertTrue(rt.override)

  def test_candidate_loses_to_other_cap_and_cannot_claim_feedback(self):
    rt = Runtime(enabled=True)
    for n in range(1, 27):
      item = frame(n)
      self.assertIsNotNone(rt.step(item).ceiling_mps)
      self.assertTrue(rt.confirm_applied(item.now_ns, applied=False))
    self.assertFalse(rt.was_controlling)
    rt.step(frame(27, brake_pressed=True, long_active=False))
    self.assertEqual(rt.curve.revision, 0)
    self.assertFalse(rt.glow)

  def test_glow_starts_with_a_shallow_applied_cap_and_bridges_a_brief_outbid(self):
    rt = Runtime(enabled=True)

    def run(n: int, applied: bool):
      item = frame(n, ego_mps=29.6)
      result = rt.step(item)
      rt.confirm_applied(item.now_ns, applied=applied)
      return result

    for n in range(1, 6):
      result = run(n, True)
    assert result.ceiling_mps is not None
    self.assertGreater(result.ceiling_mps, 29.0)
    self.assertFalse(rt.was_controlling)
    self.assertTrue(rt.glow)
    run(6, False)
    self.assertTrue(rt.glow)
    run(7, True)
    for n in range(8, 18):
      run(n, False)
    self.assertTrue(rt.glow)
    run(18, False)
    self.assertFalse(rt.glow)

  def test_accel_press_latches_override_and_confirmation_does_not(self):
    rt = Runtime(enabled=True)
    arm_selected(rt)
    press = DriverEvent('card-a', 1, BASE + 26 * 50_000_000, 'curveAccelPress', 'accel', BASE + 26 * 50_000_000)
    self.assertIsNone(rt.step(frame(27), event=press).ceiling_mps)
    self.assertIsNone(rt.step(frame(28)).ceiling_mps)
    self.assertTrue(rt.override)
    # An old producer session cannot reset the high-water mark.
    replay = DriverEvent('card-old', 3, BASE + 26 * 50_000_000, 'curveAccelPress', 'accel', BASE + 26 * 50_000_000)
    rt.step(frame(29), event=replay)
    self.assertEqual(rt.event_session, 'card-a')
    rt.step(frame(30, measured_curvature=0.0, profile=CurveProfile((0.0,), (0.0,), BASE + 30 * 50_000_000)))
    self.assertFalse(rt.override)

  def test_gas_press_teaches_the_cornering_held_through_the_curve(self):
    rt = Runtime(enabled=True)
    arm_selected(rt, ego_mps=15.0)
    before = rt.curve.comfort(0.01)
    # controlsd drops longActive with the gas press
    driving = {'gas_pressed': True, 'long_active': False, 'ego_mps': 16.0}
    for n in range(27, 90):
      rt.step(frame(n, inputs_fresh=n != 40, **driving))
    self.assertEqual(rt.curve.revision, 0)
    for n in range(90, 120):
      rt.step(frame(n, measured_curvature=0.0, **driving))
    self.assertEqual(rt.curve.revision, 1)
    self.assertGreater(rt.curve.comfort(0.01), before + 0.1)
    self.assertLessEqual(rt.curve.comfort(0.01), 2.56)

  def test_gas_press_at_the_target_speed_never_teaches_slower(self):
    rt = Runtime(enabled=True)
    arm_selected(rt, ego_mps=15.0)
    target = rt.filter.target
    assert target is not None
    rt.step(frame(27, ego_mps=target, gas_pressed=True, long_active=False))
    self.assertEqual(rt.curve.revision, 0)
    self.assertTrue(rt.override)

  def test_gas_press_teaches_nothing_without_harder_cornering(self):
    rt = Runtime(enabled=True)
    arm_selected(rt, ego_mps=15.0, measured_curvature=0.004)
    for n in range(27, 340):
      rt.step(frame(n, gas_pressed=True, long_active=False, ego_mps=15.0, measured_curvature=0.004))
    self.assertEqual(rt.watch_until_ns, 0)
    self.assertEqual(rt.curve.revision, 0)

  def test_brake_cancels_the_gas_lesson(self):
    rt = Runtime(enabled=True)
    arm_selected(rt, ego_mps=15.0)
    rt.step(frame(27, gas_pressed=True, long_active=False, ego_mps=16.0))
    self.assertGreater(rt.watch_until_ns, 0)
    rt.step(frame(28, brake_pressed=True, long_active=False, ego_mps=16.0))
    self.assertEqual(rt.watch_until_ns, 0)
    self.assertEqual(rt.curve.revision, 0)

  def test_brake_in_curve_teaches_slower_unless_a_lead_explains_it(self):
    for lead, slower in ((False, True), (True, False)):
      with self.subTest(lead=lead):
        rt = Runtime(enabled=True)
        arm_selected(rt, ego_mps=15.0)
        before = rt.curve.comfort(0.01)
        rt.step(frame(27, brake_pressed=True, long_active=False, tracking_lead=lead, ego_mps=15.0))
        self.assertEqual(rt.curve.comfort(0.01) < before - 0.1, slower)

  def test_slow_passes_never_lower_comfort(self):
    rt = Runtime(enabled=True)
    before = rt.curve.comfort(0.01)
    for n in range(1, 80):
      result = rt.step(frame(n, long_active=False, ego_mps=13.0))
    self.assertEqual(rt.curve.revision, 0)
    self.assertFalse(result.training)
    self.assertEqual(result.learning_reason, 'learning_below_comfort')
    for n in range(80, 120):
      result = rt.step(frame(n, long_active=False, ego_mps=16.0))
    self.assertTrue(result.training)
    self.assertGreater(rt.curve.comfort(0.01), before)

  def test_blinker_only_suppresses_outside_curve(self):
    rt = Runtime(enabled=True)
    self.assertIsNotNone(rt.step(frame(1, blinker=True)).ceiling_mps)
    outside = frame(2, blinker=True, measured_curvature=0.0)
    self.assertIsNone(rt.step(outside).ceiling_mps)

  def test_stale_future_duplicate_and_gap_release(self):
    rt = Runtime(enabled=True)
    self.assertIsNotNone(rt.step(frame(1)).ceiling_mps)
    self.assertIsNone(rt.step(frame(2, model_ns=BASE + 50_000_000)).ceiling_mps)
    self.assertIsNone(rt.step(frame(3, model_ns=BASE + 500_000_000)).ceiling_mps)
    self.assertIsNotNone(rt.step(frame(4)).ceiling_mps)
    self.assertIsNotNone(rt.step(frame(20)).ceiling_mps)  # discontinuity resets filter, then fresh frame can rearm

  def test_isolated_stale_frame_holds_target_without_ceiling(self):
    rt = Runtime(enabled=True)
    arm_selected(rt)
    held = rt.filter.target
    assert held is not None
    stale = frame(27, inputs_fresh=False)
    self.assertIsNone(rt.step(stale).ceiling_mps)
    rt.confirm_applied(stale.now_ns, applied=False)
    self.assertTrue(rt.was_controlling)
    self.assertTrue(rt.glow)
    self.assertEqual(rt.filter.target, held)
    resumed = rt.step(frame(28)).ceiling_mps
    assert resumed is not None
    self.assertLessEqual(resumed, held)

  def test_stale_hold_publishes_valid_glowing_status(self):
    rt = Runtime(enabled=True)
    arm_selected(rt)
    stale = frame(27, inputs_fresh=False)
    result = rt.step(stale)
    rt.confirm_applied(stale.now_ns, applied=False)
    planner = NS(last_curve_ceiling_applied=False, last_curve_ceiling_status='absent')
    event = StatusPublisher().attach(None, NS(runtime=rt), result, planner, now_ns=stale.now_ns,
                                     model_ns=frame(26).now_ns, persistence_status='idle')
    status = observation(event.slcState, stale.now_ns)
    assert status is not None
    self.assertTrue(status.glow)
    self.assertFalse(status.controlling)

  def test_stale_hold_expires_after_max_step(self):
    rt = Runtime(enabled=True)
    arm_selected(rt)
    for n in range(27, 31):
      item = frame(n, inputs_fresh=False)
      rt.step(item)
      rt.confirm_applied(item.now_ns, applied=False)
    self.assertIsNotNone(rt.filter.target)
    item = frame(31, inputs_fresh=False)
    rt.step(item)
    rt.confirm_applied(item.now_ns, applied=False)
    self.assertIsNone(rt.filter.target)
    self.assertFalse(rt.glow)
    self.assertFalse(rt.was_controlling)

  def test_gas_override_during_stale_hold_still_latches(self):
    rt = Runtime(enabled=True)
    arm_selected(rt)
    stale = frame(27, inputs_fresh=False, gas_pressed=True)
    rt.step(stale)
    rt.confirm_applied(stale.now_ns, applied=False)
    self.assertIsNone(rt.step(frame(28, gas_pressed=True)).ceiling_mps)
    self.assertTrue(rt.override)

  def test_invalid_document_never_learns_or_persists(self):
    rt = Runtime({'version': 1, 'buckets': {'nan': {'average': 2.0, 'count': 1}}}, enabled=True)
    self.assertFalse(rt.document_valid)
    for n in range(1, 70):
      result = rt.step(frame(n, long_active=False))
    self.assertIsNone(result.ceiling_mps)
    self.assertIsNone(result.dirty_revision)
    self.assertEqual(rt.curve.revision, 0)

  def test_stale_settle_resets_and_disabled_feedback_stays_clean(self):
    rt = Runtime(enabled=True)
    for n in range(1, 35):
      rt.step(frame(n, long_active=False))
    self.assertEqual(rt.curve.revision, 0)
    for n in range(35, 40):
      rt.step(frame(n, inputs_fresh=False, long_active=False))
    for n in range(40, 72):
      rt.step(frame(n, long_active=False))
    self.assertEqual(rt.curve.revision, 0)
    rt.enabled = False
    rt.step(frame(72, brake_pressed=True, long_active=False))
    self.assertEqual(rt.curve.revision, 0)

  def test_one_late_input_does_not_restart_learning(self):
    rt = Runtime(enabled=True)
    for n in range(1, 65):
      rt.step(frame(n, long_active=False, inputs_fresh=n != 35))
    self.assertGreater(rt.curve.revision, 0)

  def test_disable_during_active_curve_does_not_nudge(self):
    rt = Runtime(enabled=True)
    arm_selected(rt)
    rt.enabled = False
    result = rt.step(frame(27, brake_pressed=True, long_active=False))
    self.assertIsNone(result.ceiling_mps)
    self.assertEqual(rt.curve.revision, 0)
    self.assertFalse(rt.override)

  def test_sLC_confirmation_does_not_nudge(self):
    rt = Runtime(enabled=True)
    rt.step(frame(1))
    event = DriverEvent('card', 1, BASE + 50_000_000, 'confirmationAccept', 'accel', BASE + 50_000_000)
    rt.step(frame(2), event=event)
    self.assertEqual(rt.curve.revision, 0)
    self.assertEqual(rt.watch_until_ns, 0)

  def test_brake_edge_nudges_once_but_transport_loss_does_not(self):
    rt = Runtime(enabled=True)
    arm_selected(rt)
    rt.step(frame(27, brake_pressed=True, long_active=False))
    self.assertEqual(rt.curve.revision, 1)
    rt.step(frame(28, brake_pressed=True, long_active=False))
    self.assertEqual(rt.curve.revision, 1)
    rt2 = Runtime(enabled=True)
    arm_selected(rt2)
    rt2.step(frame(27, inputs_fresh=False, long_active=False, brake_pressed=True))
    self.assertEqual(rt2.curve.revision, 0)

  def test_training_requires_driver_ownership_no_lead_and_quiet(self):
    rt = Runtime(enabled=True)
    for n in range(1, 150):
      rt.step(frame(n, long_active=False))
    self.assertGreater(rt.curve.revision, 0)
    revision = rt.curve.revision
    for n in range(150, 200):
      rt.step(frame(n, long_active=True))
    self.assertEqual(rt.curve.revision, revision)
    rt2 = Runtime(enabled=True, no_lead=True)
    self.assertIsNone(rt2.step(frame(1, following_lead=None)).ceiling_mps)
    self.assertIsNone(rt2.step(frame(2, following_lead=True)).ceiling_mps)
    self.assertIsNotNone(rt2.step(frame(3, following_lead=False)).ceiling_mps)

  def test_learning_holds_after_radar_lead_dropout(self):
    rt = Runtime(enabled=True)
    for n in range(1, 130):
      rt.step(frame(n, long_active=False, tracking_lead=True))
    self.assertEqual(rt.curve.revision, 0)
    for n in range(130, 145):
      rt.step(frame(n, long_active=False, tracking_lead=False))
    self.assertEqual(rt.curve.revision, 0)
    for n in range(145, 210):
      rt.step(frame(n, long_active=False, tracking_lead=False))
    self.assertGreater(rt.curve.revision, 0)

  def test_filtered_tracking_and_following_have_separate_authority(self):
    rt = Runtime(enabled=True, no_lead=True)
    # A tracked but distant lead does not block the NoLead control gate;
    # it still blocks manual training.
    for n in range(1, 80):
      rt.step(frame(n, long_active=False, tracking_lead=True, following_lead=False))
    self.assertEqual(rt.curve.revision, 0)
    self.assertIsNotNone(rt.step(frame(80, tracking_lead=True, following_lead=False)).ceiling_mps)
    self.assertIsNone(rt.step(frame(81, tracking_lead=False, following_lead=True)).ceiling_mps)
    self.assertIsNone(rt.step(frame(82, tracking_lead=False, following_lead=None)).ceiling_mps)

  def test_drive_change_resets_event_and_target(self):
    rt = Runtime(enabled=True)
    rt.step(frame(1))
    self.assertIsNotNone(rt.filter.target)
    result = rt.step(frame(2, drive_id=2, inputs_fresh=False))
    self.assertIsNone(result.ceiling_mps)
    self.assertIsNone(rt.filter.target)
    old = DriverEvent('old-card', 1, BASE + 50_000_000, 'curveAccelPress', 'accel', BASE + 50_000_000)
    rt.step(frame(3, drive_id=2), event=old)
    self.assertEqual(rt.event_session, '')


if __name__ == '__main__':
  unittest.main()
