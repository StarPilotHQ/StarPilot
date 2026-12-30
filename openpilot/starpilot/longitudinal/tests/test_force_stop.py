import copy
from dataclasses import replace
import math
from types import SimpleNamespace
import unittest

from openpilot.starpilot.longitudinal.enhanced_stop import LIGHTNING_APPROACH, EnhancedStop, StopFrame, approach_ceiling, vehicle_tune
from openpilot.starpilot.longitudinal.enhanced_stop_runtime import model_slow_point


BASE = 100_000_000_000
TICK = 50_000_000


def frame(tick, **changes):
  return replace(StopFrame(BASE + tick * TICK, 10., 80., True, False, False, False, True, False,
                           False, False, 200., 30., False, 0., False, 0.), **changes)


class ModelSignStopTests(unittest.TestCase):
  def setUp(self):
    self.owner = EnhancedStop()
    self.tune = vehicle_tune('HYUNDAI_IONIQ_6')

  def sample(self, tick, **changes):
    defaults = {'model_sign_waypoint': True, 'light': False, 'speed_mps': 2., 'horizon_m': 40., 'sign': True,
                'acceleration_mps2': -.5, 'model_acceleration_mps2': -.5, 'actuator_delay_s': .5}
    return self.owner.step(frame(tick, **(defaults | changes)), self.tune)

  def test_model_only_handoff_leaves_final_stop_to_model_on_both_distance_policies(self):
    for vehicle in ('HYUNDAI_IONIQ_6', 'OTHER'):
      with self.subTest(vehicle=vehicle):
        owner = EnhancedStop()
        tune = vehicle_tune(vehicle)
        for tick in range(45):
          plan = owner.step(frame(tick, speed_mps=1.8, horizon_m=5., follow_model_stop=True), tune)
        self.assertTrue(plan.forcing)
        self.assertFalse(plan.should_stop)
        self.assertIsNone(plan.obstacle_m)
        self.assertIsNone(plan.speed_ceiling_mps)
        plan = owner.step(frame(45, speed_mps=1.0, horizon_m=4., follow_model_stop=True,
                                model_should_stop=True), tune)
        self.assertFalse(plan.should_stop)
        self.assertIsNone(plan.speed_ceiling_mps)
        plan = owner.step(frame(46, speed_mps=0., horizon_m=0., standstill=True,
                                follow_model_stop=True), tune)
        self.assertTrue(plan.manual_hold)
        plan = owner.step(frame(47, speed_mps=0., horizon_m=0., standstill=True,
                                follow_model_stop=True, resume_requested=True), tune)
        self.assertFalse(plan.should_stop)
        self.assertTrue(plan.resume_override)

  def test_uses_first_model_slow_point_before_departure(self):
    model = SimpleNamespace(position=SimpleNamespace(x=[0., 7., 11., 15., 22., 30.]),
                            velocity=SimpleNamespace(x=[5., 2., 1., 3., 2., .5]))
    self.assertEqual(model_slow_point(model, 5.), 11.)
    model.position.x[-1] = math.nan
    self.assertIsNone(model_slow_point(model, 5.))

  def test_sign_confirms_intent_without_substituting_sign_range(self):
    pending = self.sample(1, vision_distance_m=3.)
    self.assertFalse(pending.forcing)
    plan = self.sample(2, slow_point_m=8., vision_distance_m=3.)
    self.assertTrue(plan.forcing)
    self.assertFalse(plan.should_stop)
    self.assertEqual(plan.tracked_distance_m, 8.)
    self.assertIsNone(plan.obstacle_m)
    assert plan.model_sign_accel is not None
    self.assertGreaterEqual(plan.model_sign_accel, -.6)
    stopped_short = self.sample(3, speed_mps=0., standstill=True)
    self.assertFalse(stopped_short.forcing)

  def test_waits_for_queue_then_stops_for_model_waypoint(self):
    queued = self.sample(1, speed_mps=0., standstill=True, model_should_stop=True, slow_point_m=1.5,
                         lead_present=True, lead_distance_m=4., lead_speed_mps=0.)
    self.assertFalse(queued.manual_hold)
    departing = self.sample(2, speed_mps=.5, lead_present=True, lead_distance_m=12., lead_speed_mps=4.)
    self.assertFalse(departing.should_stop)
    own_stop = self.sample(3, slow_point_m=1.5, lead_present=True, lead_distance_m=18., lead_speed_mps=5.)
    self.assertTrue(own_stop.should_stop)
    self.assertFalse(own_stop.manual_hold)
    held = self.sample(4, speed_mps=0., standstill=True, sign=False, tracking_lead=True)
    self.assertTrue(held.manual_hold)
    released = self.sample(5, speed_mps=0., standstill=True, resume_requested=True)
    self.assertFalse(released.should_stop)
    self.assertTrue(released.resume_override)
    self.assertFalse(self.sample(6, speed_mps=0., standstill=True, slow_point_m=.5).forcing)

  def test_sign_handoff_requires_a_full_second_even_on_a_clear_scene(self):
    for waypoint in (False, True):
      for manual in (False, True):
        with self.subTest(waypoint=waypoint, manual=manual):
          self.owner.reset()
          for tick in range(15):
            self.sample(tick, model_sign_waypoint=waypoint, slow_point_m=1.)
          for tick in range(15, 60):
            plan = self.sample(tick, model_sign_waypoint=waypoint, standstill=True, speed_mps=0.,
                               sign=False, horizon_m=190., always_hold=manual, auto_resume_signs=True)
            self.assertEqual(plan.manual_hold, manual or tick < 35)
            self.assertEqual(plan.should_stop, manual or tick < 35)
            self.assertFalse(plan.resume_override)

  def test_sign_roll_restarts_timer_and_default_stays_manual(self):
    for waypoint in (False, True):
      for auto in (False, True):
        with self.subTest(waypoint=waypoint, auto=auto):
          self.owner.reset()
          for tick in range(15):
            self.sample(tick, model_sign_waypoint=waypoint, slow_point_m=1.)
          for tick in range(15, 65):
            plan = self.sample(tick, model_sign_waypoint=waypoint, standstill=tick != 30, speed_mps=.1 if tick == 30 else 0.,
                               sign=False, horizon_m=190., auto_resume_signs=auto)
            self.assertEqual(plan.manual_hold, not auto or tick < 51)
            self.assertFalse(plan.resume_override)

  def test_confirmed_waypoint_cannot_be_resurrected_on_mode_change(self):
    self.assertTrue(self.sample(1, slow_point_m=1.5).should_stop)
    self.sample(2, model_sign_waypoint=False, sign=False)
    self.assertFalse(self.sample(3, sign=False, slow_point_m=1.5).should_stop)


class ForceStopTests(unittest.TestCase):
  def test_carnival_dashboard_sign_preserves_model_approach(self):
    tune = vehicle_tune('KIA_CARNIVAL_HEV_4TH_GEN')
    carnival, stock = EnhancedStop(), EnhancedStop()
    for tick in range(11):
      sample = frame(tick, horizon_m=55.)
      self.assertEqual(carnival.step(sample, tune), stock.step(sample, vehicle_tune('OTHER')))

    sample = frame(11, horizon_m=48., sign=True, dashboard_sign=True)
    plan = carnival.step(sample, tune)
    self.assertGreater(plan.tracked_distance_m, stock.step(sample, vehicle_tune('OTHER')).tracked_distance_m)
    self.assertLessEqual(plan.tracked_distance_m, sample.horizon_m)

    farther = carnival.step(frame(12, horizon_m=49., sign=True, dashboard_sign=True), tune)
    self.assertLess(farther.tracked_distance_m, plan.tracked_distance_m)
    held = carnival.step(frame(13, speed_mps=0., standstill=True, sign=True, dashboard_sign=True), tune)
    self.assertTrue(held.should_stop and held.manual_hold)
    self.assertFalse(carnival.step(frame(14, pedal_override=True), tune).forcing)

  def test_carnival_dashboard_sign_preserves_urgent_and_ranged_stops(self):
    tune = vehicle_tune('KIA_CARNIVAL_HEV_4TH_GEN')
    standard = vehicle_tune('OTHER')
    for changes in ({'model_should_stop': True}, {'vision_distance_m': 13.},
                    {'lead_present': True, 'lead_distance_m': 18.}):
      with self.subTest(changes=changes):
        carnival, stock = EnhancedStop(), EnhancedStop()
        for tick in range(20):
          sample = frame(tick, horizon_m=48., sign=True, dashboard_sign=True, **changes)
          self.assertEqual(carnival.step(sample, tune), stock.step(sample, standard))

  def test_negative_offset_keeps_the_cold_approach_obstacle(self):
    for vehicle in ['OTHER','HYUNDAI_IONIQ_6']:
      plan = EnhancedStop().step(frame(0,speed_mps=8.,horizon_m=10.),vehicle_tune(vehicle),-20)
      self.assertFalse(plan.forcing)
      assert plan.obstacle_m is not None
      self.assertAlmostEqual(plan.obstacle_m,10*.93-20*.3048)

  def test_ioniq_negative_offset_keeps_the_existing_conservative_obstacle(self):
    owner = EnhancedStop()
    owner.last_model_ns = BASE+10*TICK
    owner.distance = 10.
    owner.distance_cap = 10.
    owner.forcing = True
    owner.timer = 1.
    plan = owner.step(frame(11,speed_mps=4.,horizon_m=10.),vehicle_tune('HYUNDAI_IONIQ_6'),-20)
    assert plan.obstacle_m is not None
    self.assertAlmostEqual(plan.obstacle_m,9.8*.93-20*.3048)

  def test_ioniq_offset_moves_the_endpoint_without_rescaling_the_offset(self):
    owner = EnhancedStop()
    owner.last_model_ns = BASE+10*TICK
    owner.distance = -1.
    owner.forcing = True
    owner.timer = 1.
    plan = owner.step(frame(11,speed_mps=4.,horizon_m=10.),vehicle_tune('HYUNDAI_IONIQ_6'),8)
    assert plan.obstacle_m is not None
    self.assertAlmostEqual(plan.obstacle_m,(-1.2+8*.3048)*.93)

  def test_ioniq_positive_offset_continues_to_consume_remaining_distance(self):
    owner = EnhancedStop()
    tune = vehicle_tune('HYUNDAI_IONIQ_6')
    for tick in range(100):
      plan = owner.step(frame(tick,speed_mps=4.,horizon_m=10.),tune,8)
    self.assertTrue(plan.should_stop)
    self.assertEqual(plan.tracked_distance_m,0.)
    self.assertEqual(plan.obstacle_m,0.)

  def test_ioniq_keeps_rolling_goal_and_stop_intent_separate(self):
    owner = EnhancedStop()
    tune = vehicle_tune('HYUNDAI_IONIQ_6')
    for tick in range(35):
      plan = owner.step(frame(tick,speed_mps=4.,horizon_m=10.),tune)
      if plan.forcing and plan.tracked_distance_m < 6:
        self.assertTrue(plan.should_stop)
        assert plan.speed_ceiling_mps is not None
        self.assertGreater(plan.speed_ceiling_mps,.5)
        self.assertIsNotNone(plan.obstacle_m)
    self.assertTrue(plan.should_stop)

  def test_episode_is_retained_until_release_and_new_commit_gets_new_identity(self):
    owner = EnhancedStop()
    tune = vehicle_tune('HYUNDAI_IONIQ_6')
    for tick in range(20):
      plan = owner.step(frame(tick),tune)
    episode = plan.episode_ns
    self.assertGreater(episode,BASE)
    for tick in range(20,30):
      self.assertEqual(owner.step(frame(tick),tune).episode_ns,episode)
    self.assertEqual(owner.step(frame(30,pedal_override=True),tune).episode_ns,0)
    for tick in range(31,260):
      plan = owner.step(frame(tick),tune)
    self.assertGreater(plan.episode_ns,episode)

  def setUp(self):
    self.owner = EnhancedStop()
    self.tune = vehicle_tune('HYUNDAI_IONIQ_6')

  def test_original_approach_commit_kinematics_and_obstacle(self):
    self.tune = vehicle_tune('OTHER')
    for tick in range(40):
      plan = self.owner.step(frame(tick, model_should_stop=True), self.tune)
      # The existing 0.5s accumulator crosses .5 on frame 10 with binary floats.
      distance = 80. if tick < 10 else 80. - (tick - 9) * .5
      self.assertEqual(plan.forcing, tick >= 10)
      assert plan.speed_ceiling_mps is not None
      self.assertAlmostEqual(plan.speed_ceiling_mps, math.sqrt(1.3 * (distance - 6)))
      assert plan.obstacle_m is not None
      self.assertAlmostEqual(plan.obstacle_m, distance * .93)
      self.assertEqual(plan.jerk_scale, .32)
      self.assertFalse(plan.should_stop)

  def test_activation_threshold_hysteresis_preserves_commit_timer(self):
    for tick in range(20):
      plan = self.owner.step(frame(tick, horizon_m=99. if tick % 2 == 0 else 103.), self.tune)
    self.assertTrue(plan.forcing)
    self.assertGreaterEqual(self.owner.timer, .5)
    cold = EnhancedStop()
    for tick in range(20):
      plan = cold.step(frame(tick, horizon_m=103.), self.tune)
    self.assertFalse(plan.forcing)
    self.assertGreater(plan.approach_distance_m, 0)

  def test_lead_and_curve_veto_before_commit(self):
    for changes in ({'lead_present': True, 'lead_distance_m': 40., 'lead_speed_mps': 9.},
                    {'tracking_lead': True}, {'driving_in_curve': True}):
      with self.subTest(changes=changes):
        self.owner.reset()
        for tick in range(20):
          plan = self.owner.step(frame(tick, **changes), self.tune)
          self.assertFalse(plan.forcing)
          self.assertIsNone(plan.speed_ceiling_mps)
          self.assertIsNone(plan.obstacle_m)

  def test_lead_appearing_takes_over_before_standstill(self):
    for tick in range(15):
      plan = self.owner.step(frame(tick), self.tune)
    self.assertTrue(plan.forcing)
    plan = self.owner.step(frame(15, speed_mps=0., standstill=True, perception_available=False, horizon_m=None,
                                 lead_present=True, lead_distance_m=3., lead_speed_mps=4., always_hold=True), self.tune)
    self.assertFalse(plan.forcing)
    self.assertFalse(plan.manual_hold)
    self.assertFalse(plan.should_stop)
    self.assertIsNone(plan.speed_ceiling_mps)
    self.assertIsNone(plan.obstacle_m)

  def test_stopped_behind_lead_does_not_start_a_hold_on_engagement(self):
    plan = self.owner.step(frame(0, speed_mps=0., standstill=True, raw_model_stopped=True, always_hold=True,
                                 lead_present=True, lead_distance_m=5., lead_speed_mps=0.), self.tune)
    self.assertFalse(plan.manual_hold)
    self.assertFalse(plan.should_stop)

  def test_accelerator_releases_then_suppresses_for_ten_seconds(self):
    for tick in range(15):
      self.owner.step(frame(tick), self.tune)
    for tick in range(15, 215):
      plan = self.owner.step(frame(tick, pedal_override=tick == 15), self.tune)
      self.assertFalse(plan.forcing)
      self.assertIsNone(plan.speed_ceiling_mps)
    resumed = self.owner.step(frame(215), self.tune)
    assert resumed.speed_ceiling_mps is not None

  def test_resume_releases_standstill_hold_but_does_not_create_override_when_idle(self):
    self.owner.step(frame(0, light=False, horizon_m=190., resume_requested=True), self.tune)
    self.assertEqual(self.owner.override_until_ns, 0)
    self.assertEqual(self.owner.resume_until_ns, 0)
    held = frame(1, speed_mps=0., horizon_m=30., standstill=True, raw_model_stopped=True)
    self.owner.reset()
    self.assertTrue(self.owner.step(held, self.tune).should_stop)
    released = self.owner.step(replace(held, model_ns=held.model_ns + TICK, resume_requested=True), self.tune)
    self.assertFalse(released.should_stop)
    self.assertFalse(released.forcing)
    self.assertTrue(released.resume_override)
    self.assertEqual(self.owner.override_until_ns, held.model_ns + TICK + 10_000_000_000)

  def test_light_release_requires_half_second_continuously_clear(self):
    for tick in range(15):
      self.owner.step(frame(tick), self.tune)
    for tick in range(15, 25):
      self.assertTrue(self.owner.step(frame(tick, light=False), self.tune).forcing)
    cleared = self.owner.step(frame(25, light=False), self.tune)
    self.assertFalse(cleared.forcing)
    self.assertIsNone(cleared.obstacle_m)

  def test_committed_stop_survives_unavailable_perception_and_uses_elapsed_odometry(self):
    for tick in range(15):
      previous = self.owner.step(frame(tick, horizon_m=30.), self.tune)
    # A valid current model event may have unusable predicted stop geometry.
    # Repeated unknown perception cannot become a clear-light release.
    for tick in range(15, 35):
      plan = self.owner.step(frame(tick, horizon_m=None, road_curvature=None,
                                   light=False, perception_available=False), self.tune)
      self.assertTrue(plan.forcing)
      self.assertAlmostEqual(plan.tracked_distance_m, max(0., previous.tracked_distance_m - .5))
      assert plan.speed_ceiling_mps is not None
      assert previous.speed_ceiling_mps is not None
      self.assertLessEqual(plan.speed_ceiling_mps, previous.speed_ceiling_mps)
      previous = plan
    held = self.owner.step(frame(35, speed_mps=0., standstill=True, horizon_m=None,
                                 road_curvature=None, light=False, perception_available=False), self.tune)
    self.assertTrue(held.should_stop)
    for tick in range(36, 75):
      self.assertTrue(self.owner.step(frame(tick, speed_mps=-1e-44, standstill=True, horizon_m=None,
                                          road_curvature=None, light=False, perception_available=False), self.tune).should_stop)
    expired = self.owner.step(frame(75, speed_mps=0., standstill=True, horizon_m=None,
                                    road_curvature=None, light=False, perception_available=False), self.tune)
    self.assertFalse(expired.forcing)
    self.assertFalse(expired.manual_hold)

  def test_missing_perception_distance_uses_actual_model_interval(self):
    for tick in range(15):
      previous = self.owner.step(frame(tick, horizon_m=30.), self.tune)
    # One skipped 20 Hz tick still carries fresh source authority. Odometry
    # integrates both intervals instead of moving the remembered stop line.
    plan = self.owner.step(frame(16, horizon_m=None, road_curvature=None, perception_available=False), self.tune)
    self.assertTrue(plan.forcing)
    self.assertAlmostEqual(plan.tracked_distance_m, previous.tracked_distance_m - 1.)

  def test_negative_light_with_stopping_path_cannot_release_commitment(self):
    for tick in range(15):
      self.owner.step(frame(tick, horizon_m=30.), self.tune)
    for tick in range(15, 55):
      plan = self.owner.step(frame(tick, horizon_m=30., light=False, raw_model_stopped=True), self.tune)
      self.assertTrue(plan.forcing)
    # It is not necessary to reach standstill after a qualified reopened path.
    for tick in range(55, 66):
      plan = self.owner.step(frame(tick, horizon_m=190., light=False), self.tune)
    self.assertFalse(plan.forcing)

  def test_unknown_perception_never_acquires_and_driver_release_still_works(self):
    for tick in range(20):
      plan = self.owner.step(frame(tick, horizon_m=None, road_curvature=None, perception_available=False), self.tune)
      self.assertFalse(plan.forcing)
      self.assertIsNone(plan.speed_ceiling_mps)
    for action in ('pedal_override', 'resume_requested'):
      self.owner.reset()
      for tick in range(15):
        self.owner.step(frame(tick), self.tune)
      plan = self.owner.step(frame(15, horizon_m=None, road_curvature=None, perception_available=False,
                                  **{action: True}), self.tune)
      self.assertFalse(plan.forcing)
      self.assertIsNone(plan.speed_ceiling_mps)

  def test_always_hold_waits_for_driver_after_light_clears_or_lead_departs(self):
    for action in ('pedal_override', 'resume_requested'):
      with self.subTest(action=action):
        self.owner.reset()
        for tick in range(15):
          self.owner.step(frame(tick, horizon_m=30., always_hold=True), self.tune)
        held = self.owner.step(frame(15, speed_mps=0., horizon_m=30., standstill=True, always_hold=True), self.tune)
        self.assertTrue(held.manual_hold)
        for tick in range(16, 415):
          plan = self.owner.step(frame(tick, speed_mps=.01 if tick > 200 else 0., horizon_m=190., light=False,
                                       standstill=tick <= 200, lead_present=True, tracking_lead=True,
                                       lead_distance_m=50., lead_speed_mps=10., always_hold=True), self.tune)
          self.assertTrue(plan.manual_hold)
          self.assertTrue(plan.should_stop)
          self.assertEqual(plan.speed_ceiling_mps, 0.)
        released = self.owner.step(frame(415, speed_mps=0., horizon_m=190., light=False, standstill=True,
                                         always_hold=True, **{action: True}), self.tune)
        self.assertFalse(released.manual_hold)
        self.assertFalse(released.forcing)
        self.assertFalse(released.should_stop)

  def test_always_hold_does_not_acquire_an_idle_stop_or_change_the_approach(self):
    from dataclasses import replace
    from openpilot.starpilot.longitudinal.enhanced_stop import EnhancedStop
    baseline = EnhancedStop()
    for tick in range(80):
      current = frame(tick, horizon_m=30., always_hold=True)
      self.assertEqual(self.owner.step(current, self.tune), baseline.step(replace(current, always_hold=False), self.tune))
    self.owner.reset()
    for tick in range(100):
      plan = self.owner.step(frame(tick, speed_mps=0., horizon_m=190., light=False, standstill=True, always_hold=True), self.tune)
      self.assertFalse(plan.manual_hold)
      self.assertFalse(plan.forcing)

  def test_always_hold_preserves_disabled_and_invalid_source_reset(self):
    for changes in ({'enabled': False}, {'model_ns': 0}):
      with self.subTest(changes=changes):
        self.owner.reset()
        self.assertTrue(self.owner.step(frame(0, speed_mps=0., horizon_m=30., standstill=True, always_hold=True), self.tune).manual_hold)
        self.assertFalse(self.owner.step(frame(1, speed_mps=0., horizon_m=30., standstill=True,
                                               always_hold=True, **changes), self.tune).manual_hold)

  def test_standstill_hold_expires_after_one_second_without_rearming(self):
    for tick in range(20):
      plan = self.owner.step(frame(tick, speed_mps=0., horizon_m=30., raw_model_stopped=True, standstill=True), self.tune)
      self.assertTrue(plan.forcing)
      self.assertTrue(plan.should_stop)
      self.assertTrue(plan.manual_hold)
    for tick in range(20, 240):
      plan = self.owner.step(frame(tick, speed_mps=0., horizon_m=30., raw_model_stopped=True, standstill=True), self.tune)
      self.assertFalse(plan.forcing)
      self.assertFalse(plan.should_stop)
      self.assertFalse(plan.manual_hold)

  def test_malformed_launch_cannot_expire_a_stop_but_resume_still_works(self):
    stopped = frame(0, speed_mps=0., horizon_m=30., raw_model_stopped=True, standstill=True)
    self.assertTrue(self.owner.step(stopped, self.tune).should_stop)
    for tick in range(1, 61):
      invalid = frame(tick, speed_mps=0., horizon_m=None, light=False, standstill=True,
                      perception_available=False, invalid_launch_path=True)
      self.assertTrue(self.owner.step(invalid, self.tune).should_stop)
    resume = frame(61, speed_mps=0., horizon_m=None, light=False, standstill=True,
                   perception_available=False, invalid_launch_path=True, resume_requested=True)
    self.assertFalse(self.owner.step(resume, self.tune).should_stop)

  def test_moving_stop_hold_expires_after_one_second(self):
    for tick in range(15):
      self.owner.step(frame(tick, horizon_m=30.), self.tune)
    for tick in range(15, 35):
      plan = self.owner.step(frame(tick, speed_mps=0., horizon_m=30., standstill=True), self.tune)
      self.assertTrue(plan.manual_hold)
    plan = self.owner.step(frame(35, speed_mps=0., horizon_m=30., standstill=True), self.tune)
    self.assertFalse(plan.forcing)
    self.assertFalse(plan.should_stop)

  def test_standstill_hold_releases_after_open_scene_dwell(self):
    self.assertTrue(self.owner.step(frame(0, speed_mps=0., horizon_m=30., raw_model_stopped=True,
                                         standstill=True), self.tune).manual_hold)
    for tick in range(1, 9):
      plan = self.owner.step(frame(tick, speed_mps=0., horizon_m=190., light=False, standstill=True), self.tune)
      self.assertTrue(plan.manual_hold)
    plan = self.owner.step(frame(9, speed_mps=0., horizon_m=190., light=False, standstill=True), self.tune)
    self.assertFalse(plan.manual_hold)
    self.assertFalse(plan.forcing)
    self.assertFalse(plan.should_stop)

  def test_manual_hold_survives_roll_until_each_driver_action(self):
    for action in ('resume_requested', 'pedal_override'):
      self.owner.reset()
      held = self.owner.step(frame(0, speed_mps=0., horizon_m=30., raw_model_stopped=True, standstill=True), self.tune)
      self.assertTrue(held.manual_hold)
      for tick in range(1, 31):
        plan = self.owner.step(frame(tick, speed_mps=.01, horizon_m=30., raw_model_stopped=True, standstill=False), self.tune)
        self.assertTrue(plan.manual_hold)
        self.assertEqual(plan.speed_ceiling_mps, 0.)
      release = self.owner.step(frame(31, speed_mps=0., horizon_m=30., raw_model_stopped=True, standstill=True,
                                     **{action: True}), self.tune)
      self.assertFalse(release.manual_hold)
      self.assertFalse(release.forcing)
      self.assertFalse(release.should_stop)

  def test_dashboard_sign_arms_only_slow_and_with_model_agreement(self):
    for changes, armed in (({}, True), ({'speed_mps': 18.5}, False), ({'horizon_m': 60.}, False),
                           ({'tracking_lead': True}, False)):
      with self.subTest(changes=changes):
        self.owner.reset()
        for tick in range(6):
          plan = self.owner.step(frame(tick, **{'speed_mps': 8., 'horizon_m': 45., 'light': False, 'sign': True, **changes}),
                                 self.tune)
        self.assertEqual(plan.forcing, armed)
        if armed:
          self.assertLessEqual(plan.tracked_distance_m, 27.)

  def test_dashboard_sign_hold_waits_for_each_driver_action(self):
    for action in ('pedal_override', 'resume_requested'):
      with self.subTest(action=action):
        self.owner.reset()
        for tick in range(15):
          self.owner.step(frame(tick, speed_mps=8., horizon_m=45., light=False, sign=True), self.tune)
        for tick in range(15, 415):
          plan = self.owner.step(frame(tick, speed_mps=0., horizon_m=190., light=False, standstill=True), self.tune)
          self.assertTrue(plan.manual_hold)
          self.assertTrue(plan.should_stop)
        released = self.owner.step(frame(415, speed_mps=0., horizon_m=190., light=False, standstill=True,
                                         **{action: True}), self.tune)
        self.assertFalse(released.manual_hold)
        self.assertFalse(released.forcing)
        for tick in range(416, 600):
          plan = self.owner.step(frame(tick, speed_mps=0., horizon_m=190., light=False, standstill=True), self.tune)
          self.assertFalse(plan.forcing)

  def test_latched_sign_survives_light_and_sign_dropout(self):
    for tick in range(15):
      self.owner.step(frame(tick, speed_mps=8., horizon_m=45., sign=True), self.tune)
    self.assertTrue(self.owner.sign_confirmed)
    for tick in range(15, 45):
      plan = self.owner.step(frame(tick, speed_mps=1., horizon_m=190., light=False), self.tune)
      self.assertTrue(plan.forcing)

  def test_sign_seed_never_moves_the_stop_farther(self):
    for tick in range(50):
      previous = self.owner.step(frame(tick, speed_mps=8., horizon_m=45., sign=True), self.tune)
    self.assertLess(previous.tracked_distance_m, 20.)
    plan = self.owner.step(frame(50, speed_mps=8., horizon_m=20., sign=True), self.tune)
    self.assertLessEqual(plan.tracked_distance_m, previous.tracked_distance_m)

  def test_sign_latches_and_seeds_over_long_path_once_light_committed(self):
    for tick in range(15):
      plan = self.owner.step(frame(tick, horizon_m=60.), self.tune)
    self.assertTrue(plan.forcing)
    self.assertGreater(plan.tracked_distance_m, 50.)
    plan = self.owner.step(frame(15, horizon_m=60., sign=True), self.tune)
    self.assertTrue(self.owner.sign_confirmed)
    self.assertLessEqual(plan.tracked_distance_m, 27.)
    plan = self.owner.step(frame(16, horizon_m=60., light=False), self.tune)
    self.assertLess(plan.tracked_distance_m, 27.)

  def test_long_path_sign_needing_a_hard_stop_is_ignored(self):
    for tick in range(15):
      plan = self.owner.step(frame(tick, speed_mps=13., horizon_m=90.), self.tune)
    self.assertTrue(plan.forcing)
    for tick in range(15, 55):
      plan = self.owner.step(frame(tick, speed_mps=13., horizon_m=90., sign=True, dashboard_sign=True), self.tune)
      self.assertFalse(self.owner.sign_confirmed)
      self.assertGreater(plan.tracked_distance_m, 50.)

  def test_long_path_sign_alone_does_not_commit(self):
    for tick in range(20):
      plan = self.owner.step(frame(tick, horizon_m=60., light=False, sign=True), self.tune)
    self.assertFalse(plan.forcing)
    self.assertFalse(self.owner.sign_confirmed)

  def test_vision_distance_replaces_assumed_sign_distance(self):
    for tick in range(15):
      plan = self.owner.step(frame(tick, horizon_m=60.), self.tune)
    plan = self.owner.step(frame(15, horizon_m=60., sign=True, vision_distance_m=35.), self.tune)
    self.assertTrue(self.owner.sign_confirmed)
    self.assertAlmostEqual(plan.tracked_distance_m, 35.)
    plan = self.owner.step(frame(16, horizon_m=60., sign=True), self.tune)
    self.assertAlmostEqual(plan.tracked_distance_m, 34.5)
    plan = self.owner.step(frame(17, horizon_m=60., sign=True, vision_distance_m=31.), self.tune)
    self.assertAlmostEqual(plan.tracked_distance_m, 32.5)

  def test_expired_dashboard_distance_does_not_relocate_light_stop(self):
    owner = EnhancedStop()
    tune = vehicle_tune('HYUNDAI_IONIQ_6')
    for tick in range(45):
      plan = owner.step(frame(tick, speed_mps=15., horizon_m=90., moving_preview=True,
                              sign=True, dashboard_sign=True), tune)
    self.assertTrue(plan.forcing)
    self.assertEqual(owner.dash_distance, 0.)
    plan = owner.step(frame(45, speed_mps=9.47, horizon_m=49.9, moving_preview=True,
                            sign=True, dashboard_sign=True), tune)
    self.assertTrue(plan.forcing)
    self.assertFalse(plan.should_stop or owner.sign_confirmed)
    self.assertAlmostEqual(plan.tracked_distance_m, 49.9)

  def test_dashboard_and_vision_distances_are_averaged(self):
    for tick in range(15):
      self.owner.step(frame(tick, horizon_m=60.), self.tune)
    plan = self.owner.step(frame(15, horizon_m=60., sign=True, dashboard_sign=True), self.tune)
    self.assertAlmostEqual(plan.tracked_distance_m, 27.)
    plan = self.owner.step(frame(16, horizon_m=60., sign=True, dashboard_sign=True, vision_distance_m=35.), self.tune)
    self.assertAlmostEqual(plan.tracked_distance_m, (26.5 + 35.) / 2)

  def test_sign_distance_expires_without_evidence_and_never_jumps_back(self):
    for tick in range(15):
      self.owner.step(frame(tick, horizon_m=60.), self.tune)
    self.owner.step(frame(15, horizon_m=60., sign=True, vision_distance_m=30.), self.tune)
    for tick in range(16, 70):
      plan = self.owner.step(frame(tick, speed_mps=4., horizon_m=60., light=True), self.tune)
      self.assertLess(plan.tracked_distance_m, 30.)
    self.assertIsNone(self.owner.vision_distance)

  def queue_behind_lead(self, sign=True):
    for tick in range(10):
      plan = self.owner.step(frame(tick, speed_mps=8., horizon_m=45., light=False, sign=sign, lead_present=True,
                                   lead_distance_m=20., lead_speed_mps=0.), self.tune)
      self.assertFalse(plan.forcing)
    for tick in range(10, 30):
      plan = self.owner.step(frame(tick, speed_mps=0., horizon_m=5., light=False, standstill=True, lead_present=True,
                                   lead_distance_m=5., lead_speed_mps=0.), self.tune)
      self.assertFalse(plan.forcing)

  def test_sign_behind_stopped_lead_stops_at_line_after_lead_leaves(self):
    self.queue_behind_lead()
    assert self.owner.queue_line is not None
    self.assertAlmostEqual(self.owner.queue_line, 9.5)
    for tick in range(30, 35):
      plan = self.owner.step(frame(tick, speed_mps=0., horizon_m=12., light=False, standstill=True, lead_present=True,
                                   lead_distance_m=7., lead_speed_mps=3.), self.tune)
      self.assertFalse(plan.forcing)
    for tick in range(35, 45):
      plan = self.owner.step(frame(tick, speed_mps=1., horizon_m=15., light=False), self.tune)
    self.assertTrue(plan.forcing)
    self.assertTrue(self.owner.sign_confirmed)
    self.assertAlmostEqual(plan.tracked_distance_m, 9.5 - 10 * .05)
    for tick in range(45, 100):
      plan = self.owner.step(frame(tick, speed_mps=0., horizon_m=15., light=False, standstill=True), self.tune)
      self.assertTrue(plan.manual_hold)
    released = self.owner.step(frame(100, speed_mps=0., horizon_m=15., light=False, standstill=True,
                                     pedal_override=True), self.tune)
    self.assertFalse(released.manual_hold)
    self.assertIsNone(self.owner.queue_line)

  def test_lead_stop_without_sign_is_not_remembered(self):
    self.queue_behind_lead(sign=False)
    self.assertIsNone(self.owner.queue_line)
    for tick in range(30, 50):
      plan = self.owner.step(frame(tick, speed_mps=1., horizon_m=15., light=False), self.tune)
      self.assertFalse(plan.forcing)

  def test_lead_moving_up_the_queue_is_followed_not_stopped_for(self):
    self.queue_behind_lead()
    for tick in range(30, 60):
      plan = self.owner.step(frame(tick, speed_mps=1., horizon_m=15., light=False, lead_present=True,
                                   lead_distance_m=6., lead_speed_mps=1.5), self.tune)
      self.assertFalse(plan.forcing)
    plan = self.owner.step(frame(60, speed_mps=0., horizon_m=5., light=False, standstill=True, lead_present=True,
                                 lead_distance_m=4., lead_speed_mps=0.), self.tune)
    self.assertFalse(plan.forcing)
    assert self.owner.queue_line is not None
    self.assertAlmostEqual(self.owner.queue_line, 8.5)

  def test_driver_gas_while_queued_forgets_the_sign(self):
    self.queue_behind_lead()
    self.owner.step(frame(30, speed_mps=0., horizon_m=5., light=False, standstill=True, pedal_override=True), self.tune)
    self.assertIsNone(self.owner.queue_line)
    for tick in range(31, 50):
      plan = self.owner.step(frame(tick, speed_mps=1., horizon_m=15., light=False), self.tune)
      self.assertFalse(plan.forcing)

  def roll_up_behind_departing_lead(self, tune):
    for tick in range(10):
      plan = self.owner.step(frame(tick, speed_mps=5., horizon_m=40., light=False, sign=True, lead_present=True,
                                   lead_distance_m=12., lead_speed_mps=.5), tune)
      self.assertFalse(plan.forcing)
    for tick in range(10, 30):
      plan = self.owner.step(frame(tick, speed_mps=2.5, horizon_m=15., light=False, sign=True, lead_present=True,
                                   lead_distance_m=12. + tick - 10, lead_speed_mps=4.), tune)
    self.assertTrue(plan.forcing)
    self.assertTrue(self.owner.sign_confirmed)
    for tick in range(30, 50):
      plan = self.owner.step(frame(tick, speed_mps=1., horizon_m=5., light=False, lead_present=True,
                                   lead_distance_m=30., lead_speed_mps=5.), tune)
      self.assertTrue(plan.forcing)
    return plan

  def test_sign_behind_a_lead_that_pulled_through_holds_at_the_line(self):
    for vehicle in ('HYUNDAI_IONIQ_6', 'FORD_F_150_LIGHTNING_MK1', 'OTHER'):
      with self.subTest(vehicle=vehicle):
        self.owner.reset()
        tune = vehicle_tune(vehicle)
        self.roll_up_behind_departing_lead(tune)
        for tick in range(50, 120):
          plan = self.owner.step(frame(tick, speed_mps=0., horizon_m=5., light=False, standstill=True, lead_present=True,
                                       lead_distance_m=22., lead_speed_mps=.3), tune)
          self.assertTrue(plan.manual_hold)
        released = self.owner.step(frame(120, speed_mps=0., horizon_m=5., light=False, standstill=True,
                                         pedal_override=True), tune)
        self.assertFalse(released.manual_hold)

  def test_lead_closing_on_us_still_takes_over_from_a_confirmed_sign(self):
    self.roll_up_behind_departing_lead(self.tune)
    plan = self.owner.step(frame(50, speed_mps=1., horizon_m=5., light=False, lead_present=True,
                                 lead_distance_m=6., lead_speed_mps=0.), self.tune)
    self.assertFalse(plan.forcing)

  def test_departing_lead_does_not_release_the_veto_without_a_sign_or_at_speed(self):
    for changes in ({'sign': False}, {'speed_mps': 8.}):
      with self.subTest(changes=changes):
        self.owner.reset()
        for tick in range(30):
          plan = self.owner.step(frame(tick, **{'speed_mps': 2.5, 'horizon_m': 15., 'light': False, 'sign': True,
                                                'lead_present': True, 'lead_distance_m': 15., 'lead_speed_mps': 10., **changes}),
                                 self.tune)
          self.assertFalse(plan.forcing)

  def test_positive_offset_keeps_stop_target_until_native_stop(self):
    for tick in range(40):
      plan = self.owner.step(frame(tick, horizon_m=12.), self.tune, 8)
      if plan.forcing:
        self.assertTrue(plan.should_stop or plan.obstacle_m is not None)
    self.assertTrue(plan.should_stop)

  def test_odometry_ceiling_bounds_reopened_model(self):
    for tick in range(15):
      self.owner.step(frame(tick), self.tune)
    cap = self.owner.distance_cap
    plan = self.owner.step(frame(15, horizon_m=190.), self.tune)
    self.assertAlmostEqual(self.owner.distance_cap, cap - .5)
    self.assertLessEqual(plan.tracked_distance_m, cap - .5 + 15)

  def test_offset_and_handoff_keep_native_should_stop(self):
    self.tune = vehicle_tune('OTHER')
    for offset in (-20, 0, 20):
      with self.subTest(offset=offset):
        self.owner.reset()
        for tick in range(15):
          plan = self.owner.step(frame(tick, horizon_m=12.), self.tune, offset)
        expected = max(0., plan.tracked_distance_m + offset * .3048 - 6)
        assert plan.speed_ceiling_mps is not None
        self.assertAlmostEqual(plan.speed_ceiling_mps, math.sqrt(1.3 * expected))
        assert plan.speed_ceiling_mps is not None
        self.assertEqual(plan.should_stop, plan.speed_ceiling_mps <= .5)

  def test_lightning_approach_follows_the_driver_profile_with_a_faded_model_bias(self):
    tune = vehicle_tune('FORD_F_150_LIGHTNING_MK1')
    distances, speeds = LIGHTNING_APPROACH
    for effective, model, expected in ((100., False, speeds[distances.index(100.)]), (108., True, speeds[distances.index(100.)]),
                                       (20., True, speeds[distances.index(20.)]), (6., True, 0.)):
      with self.subTest(effective=effective, model=model):
        self.assertAlmostEqual(approach_ceiling(tune, effective, .65, model), expected)
    self.assertGreater(approach_ceiling(tune, 200., .65, False), speeds[-1])
    self.assertAlmostEqual(approach_ceiling(vehicle_tune('OTHER'), 60., .65, True), math.sqrt(1.3 * 54))

  def test_lightning_onset_builds_from_a_lift_off_into_the_profile(self):
    tune = vehicle_tune('FORD_F_150_LIGHTNING_MK1')
    distances, speeds = LIGHTNING_APPROACH
    for mph in (37, 45, 55):
      entry = mph / 2.237
      with self.subTest(mph=mph):
        for effective in (6., 10., 20., 30., 50.):
          self.assertAlmostEqual(approach_ceiling(tune, effective, .65, False, entry), approach_ceiling(tune, effective, .65, False))
        grid = [50. + i for i in range(400)]
        ceilings = [approach_ceiling(tune, d, .65, False, entry) for d in grid]
        self.assertTrue(all(b >= a - 1e-9 for a, b in zip(ceilings, ceilings[1:], strict=False)))
        start = next(d for d, c in zip(grid, ceilings, strict=False) if c >= entry - 1e-6)
        decels = [(ceilings[i + 1] ** 2 - ceilings[i] ** 2) / 2 for i in range(int(start) - 51)]
        self.assertLess(decels[-1], .5)
        self.assertGreater(decels[0], 1.2)
        self.assertTrue(all(b <= a + 1e-6 for a, b in zip(decels, decels[1:], strict=False)))
    self.assertAlmostEqual(approach_ceiling(tune, 100., .65, False, 10.), speeds[distances.index(100.)])
    self.assertAlmostEqual(approach_ceiling(vehicle_tune('OTHER'), 60., .65, True, 20.), math.sqrt(1.3 * 54))

  def test_lightning_counts_down_through_a_collapsing_close_horizon(self):
    tune = vehicle_tune('FORD_F_150_LIGHTNING_MK1')
    for model_stop in (False, True):
      with self.subTest(model_stop=model_stop):
        owner = EnhancedStop()
        true, speed = 60., 8.
        for tick in range(400):
          horizon = true if true > 25. else true * .65
          plan = owner.step(frame(tick, speed_mps=speed, horizon_m=horizon, model_should_stop=model_stop and true < 25.), tune)
          if plan.forcing:
            true -= speed * .05
            speed = max(2., speed - .05)
          if true < 12.:
            break
        self.assertTrue(plan.forcing)
        if model_stop:
          self.assertLessEqual(plan.tracked_distance_m, horizon + 1e-6)
        else:
          self.assertAlmostEqual(plan.tracked_distance_m, true, delta=1.)

  def test_lightning_first_sign_range_corrects_a_short_countdown_once(self):
    tune = vehicle_tune('FORD_F_150_LIGHTNING_MK1')

    def tracked(tune, first_range, later_range=None, horizon=100.):
      owner = EnhancedStop()
      # Commit about 10 m short of the line, then close in to 33 m.
      left = 95.
      for tick in range(400):
        ranged = left <= 33.
        value = later_range if later_range is not None and left <= 28. else first_range
        plan = owner.step(frame(tick, speed_mps=10., horizon_m=left - 10. if left > 80. else min(left, horizon), sign=ranged,
                                vision_distance_m=value - (33. - left) if ranged else None), tune)
        if left <= 25.:
          return plan.tracked_distance_m
        left -= .5
      raise AssertionError('never reached the sign')

    old = replace(tune, sign_cap_shortfall_m=None)
    self.assertLess(tracked(old, 33.), 19.)
    self.assertAlmostEqual(tracked(tune, 33.), 25., delta=1.)
    self.assertAlmostEqual(tracked(tune, 33., horizon=30.), tracked(old, 33., horizon=30.))
    short = next(value / 10 for value in range(200, 330) if tracked(tune, value / 10) != tracked(old, value / 10))
    self.assertAlmostEqual(tracked(tune, short - .5, later_range=45.), tracked(old, short - .5, later_range=45.))
    self.assertIsNone(vehicle_tune('HYUNDAI_IONIQ_6').sign_cap_shortfall_m)
    self.assertIsNone(vehicle_tune('FORD_MUSTANG_MACH_E_MK1').sign_cap_shortfall_m)

  def test_lightning_near_sign_range_corrects_the_countdown_only_over_a_clear_path(self):
    tune = vehicle_tune('FORD_F_150_LIGHTNING_MK1')

    def approach(tune, past_sign, seen_from=33., end=12., read_short=0., speed=8., model_stop=False):
      owner = EnhancedStop()
      # Commit about 10 m short of the line; the camera reads the sign `read_short` too close until 27 m.
      left = 95.
      for tick in range(800):
        ranged = left <= seen_from
        now = speed if left > 25. else min(speed, math.sqrt(2 * 1.4 * max(left - 4., .1)))
        value = left - (read_short if left > 27. else 0.)
        plan = owner.step(frame(tick, speed_mps=now, horizon_m=left - 10. if left > 80. else left + past_sign, sign=ranged,
                                vision_distance_m=value if ranged else None,
                                model_should_stop=model_stop and left <= 25.), tune)
        if left <= end:
          return plan
        left -= now * .05
      raise AssertionError('never reached the sign')

    old = replace(tune, sign_clear_path_m=None)
    for name, options in (('first range too short to correct', {'read_short': 6.}), ('sign seen late', {'seen_from': 14.})):
      with self.subTest(name):
        self.assertTrue(approach(old, 20., **options).tracked_distance_m < 7.)
        plan = approach(tune, 20., **options)
        self.assertGreater(plan.tracked_distance_m, 10.)
        self.assertFalse(plan.should_stop)
        # Drive 193: a railroad crossing in front of the sign keeps the model path short.
        self.assertEqual(approach(tune, 7., **options), approach(old, 7., **options))
        self.assertEqual(approach(tune, 20., model_stop=True, **options), approach(old, 20., model_stop=True, **options))
    self.assertEqual(approach(tune, 20., seen_from=14., speed=2.5), approach(old, 20., seen_from=14., speed=2.5))
    for fingerprint in ('HYUNDAI_IONIQ_6', 'FORD_MUSTANG_MACH_E_MK1', 'OTHER'):
      self.assertIsNone(vehicle_tune(fingerprint).sign_clear_path_m)

  def test_lightning_highway_path_end_brakes_gently_until_the_model_plans_a_stop(self):
    tune = vehicle_tune('FORD_F_150_LIGHTNING_MK1')

    def drive(ratios, speed=31., tune=tune, **changes):
      owner = EnhancedStop()
      return [owner.step(frame(tick, speed_mps=speed, horizon_m=240., path_end_speed_mps=None if ratio is None else ratio * speed, **changes), tune)
              for tick, ratio in enumerate(ratios)]

    full = drive([None] * 20)
    self.assertTrue(all(plan.obstacle_m is not None for plan in full))
    ramp = drive([.78] * 10 + [.61] + [.77] * 9)
    for tick, plan in enumerate(ramp):
      self.assertIsNone(plan.obstacle_m)
      self.assertGreater(plan.approach_distance_m, 0.)
      self.assertAlmostEqual(plan.speed_ceiling_mps, 31. - .5 * .05 * (tick + 1) - (.7 * .05 if tick >= 10 else 0.))
    stopping = drive([.78] * 5 + [.6] * 3)
    self.assertEqual([plan.obstacle_m is not None for plan in stopping], [False] * 7 + [True])
    for name, plans in (('stop from the first reading', drive([.7] * 20)), ('sign', drive([.78] * 20, sign=True)),
                        ('model stop', drive([.78] * 20, model_should_stop=True))):
      with self.subTest(name):
        self.assertTrue(all(plan.obstacle_m is not None for plan in plans))
    drops = []
    for ratio in (.9, .76, .73, .69, .65, .621):
      plans = drive([.78] * 5 + [ratio] * 10)
      self.assertTrue(all(plan.obstacle_m is None for plan in plans))
      drops.append((plans[-2].speed_ceiling_mps - plans[-1].speed_ceiling_mps) / .05)
    for drop, expected in zip(drops, (.5, .5, .65, .85, 1.05, 1.195), strict=True):
      self.assertAlmostEqual(drop, expected)
    self.assertEqual(drive([.7] * 20), full)
    self.assertEqual(drive([.9] * 20, speed=26.), drive([None] * 20, speed=26.))
    self.assertEqual(drive([.9] * 20, tune=vehicle_tune('OTHER')), drive([None] * 20, tune=vehicle_tune('OTHER')))

  def test_lightning_bend_is_not_a_stop_line_until_the_model_plans_a_stop(self):
    tune = vehicle_tune('FORD_F_150_LIGHTNING_MK1')

    def drive(ratios, speed=23.5, lateral=1., tune=tune, **changes):
      owner = EnhancedStop()
      return [owner.step(frame(tick, speed_mps=speed, horizon_m=190., road_curvature=-lateral / speed ** 2,
                               path_end_speed_mps=None if ratio is None else ratio * speed, **changes), tune)
              for tick, ratio in enumerate(ratios)]

    full = drive([None] * 20)
    self.assertTrue(all(plan.speed_ceiling_mps is not None and plan.obstacle_m is not None for plan in full))
    for plan in drive([.82] * 10 + [.44] * 2 + [.5] * 8):
      self.assertIsNone(plan.speed_ceiling_mps)
      self.assertIsNone(plan.obstacle_m)
      self.assertGreater(plan.approach_distance_m, 0.)
    stopping = drive([.82] * 5 + [.44] * 3 + [.8] * 5)
    self.assertEqual([plan.obstacle_m is not None for plan in stopping], [False] * 7 + [True] * 6)
    self.assertEqual([plan.speed_ceiling_mps is not None for plan in stopping], [False] * 7 + [True] * 6)
    self.assertEqual(drive([.6] * 20), full)
    owner = EnhancedStop()
    straightened = [owner.step(frame(tick, speed_mps=23.5, horizon_m=190., road_curvature=(1. if tick < 5 else .4) / 23.5 ** 2,
                                     path_end_speed_mps=.82 * 23.5), tune).obstacle_m is not None for tick in range(10)]
    self.assertEqual(straightened, [False] * 5 + [True] * 5)
    self.assertEqual(drive([.82] * 20, lateral=.3), drive([None] * 20, lateral=.3))
    self.assertEqual(drive([.82] * 20, speed=17.), drive([None] * 20, speed=17.))
    self.assertEqual(drive([.82] * 20, sign=True), drive([None] * 20, sign=True))
    self.assertEqual(drive([.82] * 20, model_should_stop=True), drive([None] * 20, model_should_stop=True))
    for car in ('OTHER', 'FORD_MUSTANG_MACH_E_MK1'):
      self.assertEqual(drive([.82] * 20, tune=vehicle_tune(car)), drive([None] * 20, tune=vehicle_tune(car)))

  def test_lightning_bend_still_commits_to_a_close_stop(self):
    tune = vehicle_tune('FORD_F_150_LIGHTNING_MK1')

    def commit(ratio):
      owner = EnhancedStop()
      return next(tick for tick in range(60) if owner.step(frame(tick, speed_mps=20., horizon_m=95., road_curvature=.0025,
                                                                path_end_speed_mps=ratio), tune).forcing)

    self.assertEqual(commit(18.), commit(None))

  def test_lightning_ceiling_drops_gradually_but_never_above_a_safe_stop(self):
    tune = vehicle_tune('FORD_F_150_LIGHTNING_MK1')
    for tick in range(15):
      plan = self.owner.step(frame(tick, speed_mps=12., horizon_m=80.), tune)
    before = plan.speed_ceiling_mps
    plan = self.owner.step(frame(15, speed_mps=12., horizon_m=60.), tune)
    assert before is not None and plan.speed_ceiling_mps is not None
    self.assertAlmostEqual(plan.speed_ceiling_mps, before - 1.2 * .05, delta=1e-6)
    for tick in range(16, 40):
      plan = self.owner.step(frame(tick, speed_mps=12., horizon_m=25.), tune)
      assert plan.speed_ceiling_mps is not None
      self.assertLessEqual(plan.speed_ceiling_mps,
                           max(approach_ceiling(tune, plan.tracked_distance_m, .65, True),
                               math.sqrt(2 * 2. * max(0., plan.tracked_distance_m - 6))) + 1e-6)

  def test_current_platform_rules(self):
    self.assertEqual(vehicle_tune('TOYOTA_CAMRY_TSS2').handoff_m, 4.5)
    self.assertEqual(vehicle_tune('TOYOTA_CAMRY_TSS2').distance_bias_m, 6.)
    self.assertEqual(vehicle_tune('HYUNDAI_ELANTRA_2021').lead_veto_m, 90.)
    self.assertEqual(vehicle_tune('HYUNDAI_ELANTRA_2021').jerk_scale, .8)
    santa_fe = vehicle_tune('HYUNDAI_SANTA_FE_2022')
    for tick in range(15):
      self.owner.step(frame(tick), santa_fe)
    for tick in range(15, 35):
      plan = self.owner.step(frame(tick, speed_mps=2., light=False, horizon_m=30.), santa_fe)
      self.assertTrue(plan.forcing)

  def test_old_duplicate_gap_and_disabled_clear_owner(self):
    for defect in ('duplicate', 'gap', 'disabled'):
      self.owner.reset()
      for tick in range(15):
        self.owner.step(frame(tick), self.tune)
      value = frame(14 if defect == 'duplicate' else 20 if defect == 'gap' else 15,
                    enabled=defect != 'disabled')
      self.assertFalse(self.owner.step(value, self.tune).forcing)
      self.assertFalse(self.owner.forcing)


  def test_resume_override_is_only_for_a_previous_hold_and_ends_at_speed_lead_or_timeout(self):
    for cause in ('speed', 'lead', 'tracked', 'timeout'):
      with self.subTest(cause=cause):
        self.owner.reset()
        held = frame(0, speed_mps=0., horizon_m=30., standstill=True, raw_model_stopped=True)
        self.owner.step(held, self.tune)
        self.assertTrue(self.owner.step(replace(held, model_ns=BASE + TICK, resume_requested=True), self.tune).resume_override)
        for tick in range(2, 123 if cause == 'timeout' else 3):
          changes = {'speed': {'speed_mps': 2.}, 'lead': {'lead_present': True},
                     'tracked': {'tracking_lead': True}, 'timeout': {}}[cause]
          result = self.owner.step(replace(held, model_ns=BASE + tick * TICK, **changes), self.tune)
        self.assertFalse(result.resume_override)
    self.owner.reset()
    first = self.owner.step(frame(0, speed_mps=0., horizon_m=30., standstill=True, raw_model_stopped=True, resume_requested=True), self.tune)
    self.assertFalse(first.resume_override)

def preview_frame(tick, **changes):
  return replace(frame(tick, speed_mps=4.0, horizon_m=30.0, raw_model_stopped=True), **changes)


class MovingPreviewTests(unittest.TestCase):
  def test_model_light_obstacle_does_not_consume_reanchor_margin_as_travel(self):
    tune = vehicle_tune('OTHER')
    for offset in (0, 4):
      owner = EnhancedStop()
      owner.last_model_ns = BASE
      owner.distance, owner.distance_cap = 25., 20.
      owner.forcing, owner.timer = True, 1.

      def sample(tick, owner=owner, offset=offset, **changes):
        return owner.step(preview_frame(tick, follow_model_stop=True, moving_preview=True, **changes), tune, offset)

      first = sample(1)
      second = sample(2)
      self.assertAlmostEqual(first.obstacle_m - second.obstacle_m, .93 * 4. * TICK / 1e9)
      self.assertLess(second.tracked_distance_m, first.tracked_distance_m - .2)
      self.assertAlmostEqual(sample(3, horizon_m=18.).obstacle_m, .93 * 18. + offset * .3048)
      self.assertIsNone(sample(4, horizon_m=4.).obstacle_m)

  def test_light_range_never_carries_into_sign_lead_or_fixed_stop(self):
    tune = vehicle_tune('OTHER')
    for guard in ({'sign': True}, {'lead_present': True, 'lead_distance_m': 8.}, {'secondary_lead': True},
                  {'model_should_stop': True}, {'moving_preview': False}, {'follow_model_stop': False},
                  {'perception_available': False}, {'standstill': True}, {'pedal_override': True}):
      with self.subTest(guard=guard):
        owner = EnhancedStop()
        for tick in range(20):
          owner.step(preview_frame(tick, moving_preview=True, follow_model_stop=True), tune)
        self.assertIsNotNone(owner.light_range_m)
        reference = copy.copy(owner)
        reference.light_range_m = None
        transition = replace(preview_frame(20, moving_preview=True, follow_model_stop=True), **guard)
        self.assertEqual(owner.step(transition, tune), reference.step(transition, tune))
        self.assertIsNone(owner.light_range_m)

  def test_moving_preview_does_not_become_an_odometry_countdown(self):
    owner = EnhancedStop()
    for tick in range(180):
      plan = owner.step(preview_frame(tick, moving_preview=True), vehicle_tune('HYUNDAI_IONIQ_6'))
    self.assertTrue(plan.forcing)
    self.assertFalse(plan.should_stop)
    self.assertEqual(plan.tracked_distance_m, 30.0)

  def test_both_fresh_horizons_extend_the_rolling_preview(self):
    for horizon in [24.59375, 32.34375]:
      owner = EnhancedStop()
      owner.last_model_ns = BASE
      owner.distance = owner.distance_cap = 6.19
      owner.forcing = True
      owner.timer = 1.0
      owner.entry_speed = 4.0
      owner.preview_tracking = True
      plan = owner.step(preview_frame(1, horizon_m=horizon, moving_preview=True), vehicle_tune('HYUNDAI_IONIQ_6'))
      self.assertFalse(plan.should_stop)
      self.assertEqual(plan.tracked_distance_m, horizon)

  def test_terminal_stop_cannot_reopen(self):
    owner = EnhancedStop()
    for tick in range(15):
      plan = owner.step(preview_frame(tick, horizon_m=5.0, moving_preview=True), vehicle_tune('HYUNDAI_IONIQ_6'))
    self.assertTrue(plan.should_stop)
    before = plan.tracked_distance_m
    plan = owner.step(preview_frame(15, horizon_m=35.0, moving_preview=True), vehicle_tune('HYUNDAI_IONIQ_6'))
    self.assertTrue(plan.should_stop)
    self.assertLess(plan.tracked_distance_m, before)

  def test_missing_geometry_keeps_last_preview_and_odometry(self):
    owner = EnhancedStop()
    for tick in range(15):
      before = owner.step(preview_frame(tick, moving_preview=True), vehicle_tune('HYUNDAI_IONIQ_6'))
    after = owner.step(preview_frame(15, horizon_m=None, road_curvature=None, perception_available=False, moving_preview=True), vehicle_tune('HYUNDAI_IONIQ_6'))
    self.assertAlmostEqual(after.tracked_distance_m, before.tracked_distance_m - 0.2)

  def test_confirmed_stop_and_sign_cannot_resume_preview_tracking(self):
    for kw in [{'model_should_stop': True}, {'sign': True}]:
      owner = EnhancedStop()
      owner.last_model_ns = BASE
      owner.distance = owner.distance_cap = 8.0
      owner.forcing = True
      owner.timer = 1.0
      owner.entry_speed = 4.0
      owner.preview_tracking = True
      fixed = owner.step(preview_frame(1, horizon_m=35.0, moving_preview=True, **kw), vehicle_tune('HYUNDAI_IONIQ_6'))
      after = owner.step(preview_frame(2, horizon_m=50.0, moving_preview=True), vehicle_tune('HYUNDAI_IONIQ_6'))
      self.assertFalse(owner.preview_tracking)
      self.assertLess(after.tracked_distance_m, fixed.tracked_distance_m)

  def test_terminal_stop_distance_cannot_reopen_on_new_sign_range(self):
    owner = EnhancedStop()
    for tick in range(15):
      before = owner.step(preview_frame(tick, horizon_m=5.0), vehicle_tune('HYUNDAI_IONIQ_6'))
    self.assertTrue(before.should_stop)
    after = owner.step(preview_frame(15, horizon_m=35.0, sign=True, vision_distance_m=30.), vehicle_tune('HYUNDAI_IONIQ_6'))
    self.assertTrue(after.should_stop)
    self.assertLess(after.tracked_distance_m, before.tracked_distance_m)

  def test_once_stationary_endpoint_seen_it_cannot_become_a_moving_preview_again(self):
    owner = EnhancedStop()
    for tick in range(15):
      owner.step(preview_frame(tick, moving_preview=True), vehicle_tune('HYUNDAI_IONIQ_6'))
    fixed = owner.step(preview_frame(15, horizon_m=20.0, moving_preview=False), vehicle_tune('HYUNDAI_IONIQ_6'))
    reopened = owner.step(preview_frame(16, horizon_m=35.0, moving_preview=True), vehicle_tune('HYUNDAI_IONIQ_6'))
    self.assertLess(reopened.tracked_distance_m, fixed.tracked_distance_m)

  def test_fixed_endpoint_above_forty_metres_cannot_reopen(self):
    owner = EnhancedStop()
    owner.last_model_ns = BASE
    owner.distance = owner.distance_cap = 80.
    owner.entry_speed = 4.
    owner.forcing = True
    owner.timer = 1.
    plan = owner.step(preview_frame(1, horizon_m=190., moving_preview=True), vehicle_tune('HYUNDAI_IONIQ_6'))
    self.assertLess(plan.tracked_distance_m, 80.)

  def test_other_profiles_retain_existing_distance_policy(self):
    owner = EnhancedStop()
    for tick in range(180):
      plan = owner.step(preview_frame(tick, moving_preview=True), vehicle_tune('OTHER'))
    self.assertTrue(plan.should_stop)
    self.assertLess(plan.tracked_distance_m, 6.0)


class Ioniq5PreviewTests(unittest.TestCase):
  def test_only_pe_selects_the_distance_control_tune(self):
    self.assertTrue(vehicle_tune('HYUNDAI_IONIQ_5_PE').distance_control)
    for fingerprint in ('HYUNDAI_IONIQ_5', 'OTHER'):
      self.assertFalse(vehicle_tune(fingerprint).distance_control)

  def test_recorded_early_stop_input_keeps_the_fresh_preview(self):
    owner = EnhancedStop()
    owner.last_model_ns = BASE
    owner.distance = owner.distance_cap = 6.29
    owner.forcing = True
    owner.timer = 1.
    owner.entry_speed = 6.54
    owner.preview_tracking = True
    plan = owner.step(preview_frame(1, speed_mps=4.019109725952148,
                                   horizon_m=27.711849212646484, moving_preview=True),
                      vehicle_tune('HYUNDAI_IONIQ_5_PE'))
    self.assertFalse(plan.should_stop)
    self.assertEqual(plan.tracked_distance_m, 27.711849212646484)

  def test_rolling_preview_is_not_counted_down(self):
    owner = EnhancedStop()
    for tick in range(180):
      plan = owner.step(preview_frame(tick, moving_preview=True), vehicle_tune('HYUNDAI_IONIQ_5_PE'))
    self.assertTrue(plan.forcing)
    self.assertFalse(plan.should_stop)
    self.assertEqual(plan.tracked_distance_m, 30.)

  def test_fixed_endpoint_above_forty_metres_cannot_reopen(self):
    owner = EnhancedStop()
    owner.last_model_ns = BASE
    owner.distance = owner.distance_cap = 80.
    owner.entry_speed = 4.
    owner.forcing = True
    owner.timer = 1.
    plan = owner.step(preview_frame(1, horizon_m=190., moving_preview=True), vehicle_tune('HYUNDAI_IONIQ_5_PE'))
    self.assertLess(plan.tracked_distance_m, 80.)

  def test_terminal_stop_cannot_resume_preview_tracking(self):
    owner = EnhancedStop()
    tune = vehicle_tune('HYUNDAI_IONIQ_5_PE')
    for tick in range(15):
      before = owner.step(preview_frame(tick, horizon_m=5., moving_preview=True), tune)
    self.assertTrue(before.should_stop)
    after = owner.step(preview_frame(15, horizon_m=35., moving_preview=True), tune)
    self.assertTrue(after.should_stop)
    self.assertLess(after.tracked_distance_m, before.tracked_distance_m)

  def test_fixed_model_or_confirmed_sign_ends_preview_tracking(self):
    for signal in ({'model_should_stop': True}, {'sign': True}):
      owner = EnhancedStop()
      tune = vehicle_tune('HYUNDAI_IONIQ_5_PE')
      for tick in range(15):
        owner.step(preview_frame(tick, moving_preview=True), tune)
      owner.step(preview_frame(15, moving_preview=True, **signal), tune)
      self.assertFalse(owner.preview_tracking)
      before = owner.distance
      after = owner.step(preview_frame(16, horizon_m=35., moving_preview=True), tune)
      self.assertLess(after.tracked_distance_m, before)

  def test_missing_geometry_keeps_odometry_and_gas_still_releases(self):
    owner = EnhancedStop()
    tune = vehicle_tune('HYUNDAI_IONIQ_5_PE')
    for tick in range(15):
      before = owner.step(preview_frame(tick, moving_preview=True), tune)
    after = owner.step(preview_frame(15, horizon_m=None, road_curvature=None,
                                     perception_available=False, moving_preview=True), tune)
    self.assertAlmostEqual(after.tracked_distance_m, before.tracked_distance_m - .2)
    self.assertFalse(owner.step(preview_frame(16, pedal_override=True), tune).forcing)


class VisionStopHandoffTests(unittest.TestCase):
  def test_confirmed_sign_cannot_abruptly_shorten_an_active_model_approach(self):
    owner = EnhancedStop()
    tune = vehicle_tune('HYUNDAI_IONIQ_6')
    for tick in range(15):
      before = owner.step(frame(tick, speed_mps=10., horizon_m=44., moving_preview=True), tune)
    self.assertTrue(before.forcing)
    sign = frame(15, speed_mps=10., horizon_m=44., moving_preview=True, sign=True,
                 vision_distance_m=19., vision_source_ns=BASE + 15 * TICK, acceleration_mps2=-1.4,
                 actuator_delay_s=.5)
    after = owner.step(sign, tune)
    self.assertTrue(after.forcing and owner.sign_confirmed)
    self.assertAlmostEqual(after.tracked_distance_m, before.tracked_distance_m - .5)
    assert after.obstacle_m is not None
    self.assertGreater(after.obstacle_m, 39.)
    closer_model = owner.step(replace(sign, model_ns=BASE + 16 * TICK, horizon_m=12., model_should_stop=True), tune)
    self.assertLessEqual(closer_model.tracked_distance_m, 12.)

  def test_sign_can_supply_a_consistent_distance_during_a_model_approach(self):
    owner = EnhancedStop()
    tune = vehicle_tune('HYUNDAI_IONIQ_6')
    for tick in range(15):
      owner.step(frame(tick, speed_mps=10., horizon_m=44., moving_preview=True), tune)
    plan = owner.step(frame(15, speed_mps=10., horizon_m=44., moving_preview=True, sign=True,
                            vision_distance_m=35., vision_source_ns=BASE + 15 * TICK, acceleration_mps2=-1.4,
                            actuator_delay_s=.5), tune)
    self.assertTrue(plan.forcing and owner.sign_confirmed)
    self.assertAlmostEqual(plan.tracked_distance_m, 35.)

  def test_fresh_slow_sign_range_can_finish_a_stop_after_a_sharp_handoff_was_rejected(self):
    from collections import deque

    from openpilot.starpilot.longitudinal.enhanced_stop_braking import distance_target

    owner = EnhancedStop()
    tune = vehicle_tune('HYUNDAI_IONIQ_6')
    for tick in range(15):
      owner.step(frame(tick, speed_mps=8.2, horizon_m=44., moving_preview=True), tune)
    sign = frame(15, speed_mps=8.2, horizon_m=44., moving_preview=True, sign=True,
                 vision_distance_m=13.39, vision_source_ns=BASE + 15 * TICK, acceleration_mps2=-1.63,
                 actuator_delay_s=.5, acceleration_ns=BASE + 15 * TICK, sample_ns=BASE + 15 * TICK)
    early = owner.step(sign, tune)
    self.assertGreater(early.tracked_distance_m, 40.)
    for tick in range(16, 52):
      speed = 8.2 - .1 * (tick - 15)
      sample_ns = BASE + tick * TICK
      fresh = tick == 34
      owner.step(replace(sign, model_ns=sample_ns, speed_mps=speed, sign=fresh,
                         vision_distance_m=9.81 if fresh else None, vision_source_ns=sample_ns if fresh else 0,
                         acceleration_mps2=-2., acceleration_ns=sample_ns, sample_ns=sample_ns), tune)
    speed, acceleration = 4.46, -1.94
    sample_ns = BASE + 52 * TICK
    latest = replace(sign, model_ns=sample_ns, speed_mps=speed, vision_distance_m=6.37,
                     vision_source_ns=sample_ns, acceleration_mps2=acceleration,
                     acceleration_ns=sample_ns, sample_ns=sample_ns)
    handoff = owner.step(latest, tune)
    self.assertAlmostEqual(handoff.tracked_distance_m, 6.37)
    self.assertEqual(handoff.sign_approach_decel, acceleration)
    self.assertGreaterEqual(distance_target(speed, acceleration, handoff.obstacle_m, .55, existing_brake=True), acceleration)

    # Use a delayed point-mass response to check that the comfort-qualified distance remains reachable.
    traveled = 0.
    peak = 0.
    commands = deque([acceleration] * 10)
    plan = handoff
    for tick in range(53, 153):
      command = distance_target(speed, acceleration, plan.obstacle_m, .55, approach_decel=plan.sign_approach_decel)
      peak = min(peak, command)
      commands.append(command)
      acceleration = commands.popleft()
      next_speed = max(0., speed + .05 * acceleration)
      traveled += (speed + next_speed) * .025
      speed = next_speed
      sample_ns = BASE + tick * TICK
      plan = owner.step(replace(latest, model_ns=sample_ns, speed_mps=speed, standstill=speed == 0.,
                                sign=False, vision_distance_m=None, vision_source_ns=0, acceleration_mps2=acceleration,
                                acceleration_ns=sample_ns, sample_ns=sample_ns), tune)
      if speed < .02:
        break
    self.assertLess(speed, .02)
    plan = owner.step(replace(latest, model_ns=sample_ns + TICK, speed_mps=0., standstill=True,
                              sign=False, vision_distance_m=None, vision_source_ns=0), tune)
    self.assertTrue(plan.should_stop and plan.manual_hold)
    self.assertLess(traveled, 6.37)
    self.assertGreater(peak, -2.5)
