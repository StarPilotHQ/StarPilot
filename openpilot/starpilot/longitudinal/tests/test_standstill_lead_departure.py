"""Standstill radar-lead departure release, takeoff light clearance, and ForceStop queue hold tests."""
import tempfile
from types import SimpleNamespace
import unittest

from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR
from opendbc.car.structs import CarParams
from openpilot.common.params import Params
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.starpilot.conditional_mode.stop_release import StoppedLeadRelease
from openpilot.starpilot.longitudinal.enhanced_stop import EnhancedStop as ForceStop, StopPlan, vehicle_tune
from openpilot.starpilot.longitudinal.enhanced_stop_runtime import EnhancedStopRuntime as ForceStopRuntime
from openpilot.starpilot.longitudinal.ioniq6_start import StartEvidence
from openpilot.starpilot.longitudinal.lead_takeoff import LeadTakeoff, project as project_takeoff
from openpilot.starpilot.longitudinal.takeoffs import TakeoffStart
from openpilot.starpilot.longitudinal.tests.test_force_stop import frame as stop_frame
from openpilot.starpilot.longitudinal.tests.test_force_stop_runtime import BASE, DRIVE, Frame as RuntimeFrame


def _launch_profile(extent: float, *, prefix_jitter: bool = False):
  xs = [extent * i / 32.0 for i in range(33)]
  if prefix_jitter:
    xs[1] = 0.002
    xs[2] = -0.001
  vs = [0.0] + [min(10.0, 0.3 + 9.7 * i / 31.0) for i in range(32)]
  return xs, vs


def _departing_runtime_frame(tick: int, *, extent: float = 40.0, d_rel: float = 4.4, v_lead: float = 0.8,
                             a_lead: float = 0.6, y_rel: float = 0.0, radar: bool = True, prob: float = 1.0,
                             should_stop: bool = False, desired_accel: float = 0.5, v_ego: float = 0.0,
                             v_ego_raw: float = 0.0, prefix_jitter: bool = True, present: bool = True):
  sm = RuntimeFrame(tick, horizon=extent, stopped=True)
  car = sm['carState']
  car.vEgo = v_ego
  car.vEgoRaw = v_ego_raw
  car.standstill = True
  car.gearShifter = 'drive'
  car.canValid = True
  car.canTimeout = False
  sm['carControl'].enabled = True
  sm['carControl'].longActive = True
  sm['selfdriveState'].enabled = True
  model = sm['modelV2']
  xs, vs = _launch_profile(extent, prefix_jitter=prefix_jitter)
  model.position.x = xs
  model.position.y = [0.0] * 33
  model.position.t = list(ModelConstants.T_IDXS)
  model.velocity.x = vs
  model.velocity.t = list(ModelConstants.T_IDXS)
  model.action.shouldStop = should_stop
  model.action.desiredAcceleration = desired_accel
  lead1 = sm['radarState'].leadOne
  lead1.present = present
  lead1.radar = radar
  lead1.radarTrackId = 42 if radar else -1
  lead1.dRel = d_rel
  lead1.vLead = v_lead
  lead1.vLeadK = v_lead
  lead1.aLeadK = a_lead
  lead1.yRel = y_rel
  lead1.modelProb = prob
  sm['radarState'].leadTwo.present = False
  return sm


class StandstillLeadDepartureTests(unittest.TestCase):
  def test_cem_release_clears_for_close_radar_lead_with_shorter_path(self):
    cp = CarParams(openpilotLongitudinalControl=True, carFingerprint='LINCOLN_AVIATOR_MK2')
    owner = StoppedLeadRelease()
    detector = SimpleNamespace(committed=True, standstill_committed=True, standstill_reason='light', commit_distance_m=0.0)
    planner = SimpleNamespace(mpc=SimpleNamespace(solution_status=0), output_should_stop=False, output_a_target=0.5,
                              force_stop_plan=SimpleNamespace(forcing=False, should_stop=False))
    results = []
    for tick in range(13):
      sm = _departing_runtime_frame(tick, extent=38.0, d_rel=4.2, v_lead=0.8, a_lead=0.5, radar=True)
      results.append(owner.sample(sm, cp, planner, detector, now_ns=sm.stamp + 1_000_000, drive_id=DRIVE))
    self.assertFalse(any(results[:10]))
    self.assertTrue(all(results[10:]))

  def test_cem_release_radar_lead_does_not_reset_dwell_when_turn_path_length_crosses_45m(self):
    cp = CarParams(openpilotLongitudinalControl=True, carFingerprint='LINCOLN_AVIATOR_MK2')
    owner = StoppedLeadRelease()
    detector = SimpleNamespace(committed=True, standstill_committed=True, standstill_reason='light', commit_distance_m=0.0)
    planner = SimpleNamespace(mpc=SimpleNamespace(solution_status=0), output_should_stop=False, output_a_target=0.5,
                              force_stop_plan=SimpleNamespace(forcing=False, should_stop=False))
    results = []
    for tick in range(13):
      extent = 35.2 if tick < 3 else 39.0
      sm = _departing_runtime_frame(tick, extent=extent, d_rel=4.4, v_lead=1.0, a_lead=0.7, radar=True)
      sm['carState'].leftBlinker = True
      # Path length crosses MIN_TURN_PATH_M (45 m) on tick 3 as the turn path extends.
      y_end = -18.0 if tick < 3 else -28.0
      sm['modelV2'].position.y = [y_end * i / 32.0 for i in range(33)]
      results.append(owner.sample(sm, cp, planner, detector, now_ns=sm.stamp + 1_000_000, drive_id=DRIVE))
    self.assertFalse(any(results[:10]))
    self.assertTrue(all(results[10:]))

  def test_cem_release_keeps_strict_vetoes_for_vision_red_light_sign_and_second_stopped_lead(self):
    cp = CarParams(openpilotLongitudinalControl=True, carFingerprint='LINCOLN_AVIATOR_MK2')
    for defect in ('vision', 'model_stop', 'short_extent', 'sign', 'second_stopped'):
      with self.subTest(defect=defect):
        owner = StoppedLeadRelease()
        detector = SimpleNamespace(committed=True, standstill_committed=True,
                                   standstill_reason='sign' if defect == 'sign' else 'light',
                                   commit_distance_m=0.0)
        planner = SimpleNamespace(mpc=SimpleNamespace(solution_status=0), output_should_stop=False, output_a_target=0.5,
                                  force_stop_plan=SimpleNamespace(forcing=False, should_stop=False))
        results = []
        for tick in range(13):
          sm = _departing_runtime_frame(
            tick,
            extent=12.0 if defect == 'short_extent' else 38.0,
            d_rel=4.2,
            v_lead=0.8,
            a_lead=0.5,
            radar=defect != 'vision',
            should_stop=defect == 'model_stop',
          )
          if defect == 'second_stopped':
            l2 = sm['radarState'].leadTwo
            l2.present, l2.radar, l2.radarTrackId = True, True, 99
            l2.dRel, l2.vLead, l2.aLeadK, l2.yRel, l2.modelProb = 5.0, 0.0, 0.0, 0.0, 1.0
          results.append(owner.sample(sm, cp, planner, detector, now_ns=sm.stamp + 1_000_000, drive_id=DRIVE))
        self.assertFalse(any(results))

  def test_takeoff_light_clears_for_corroborated_radar_lead_even_with_prefix_jitter_and_neg_vego(self):
    with tempfile.TemporaryDirectory() as tmp:
      params = Params(tmp)
      params.put_bool('ForceStops', True, block=True)
      cp = CarInterface.get_non_essential_params(CAR.HONDA_CIVIC)
      runtime = ForceStopRuntime(params)
      takeoff = LeadTakeoff()
      plan = StopPlan()
      out = (0.0, True)
      for tick in range(10):
        sm = _departing_runtime_frame(
          tick, extent=40.0, d_rel=4.4, v_lead=0.75, a_lead=0.55,
          v_ego=-0.012 if tick % 2 else 0.0, v_ego_raw=0.0, prefix_jitter=True,
        )
        now = sm.stamp + 1_000_000
        plan = runtime.sample(sm, cp, now_ns=now, now_boot_ns=sm.stamp + 2_001_000_000,
                              drive_id=DRIVE, follow_seconds=1.45, traffic_mode=False, takeoff_enabled=True)
        if tick == 0:
          continue  # First sample initializes clock_offset in ForceStopRuntime.
        self.assertTrue(plan.takeoff_light_observed)
        self.assertFalse(plan.takeoff_light)
        frame = project_takeoff(sm, cp, now_ns=now, drive_id=DRIVE, stop_plan=plan,
                                acceleration_max=3.5, mpc_accel=0.0, follow_seconds=1.45)
        self.assertIsNotNone(frame)
        self.assertFalse(frame.blocked)
        out = takeoff.step(True, frame, 0.0, True)
      self.assertFalse(out[1])
      self.assertEqual(out[0], 3.5)

  def test_takeoff_light_stays_blocked_without_radar_lead_or_when_model_stops_or_always_hold(self):
    for case in ('no_lead', 'vision_only', 'model_stop', 'low_accel', 'stopped_lead', 'always_hold'):
      with self.subTest(case=case):
        with tempfile.TemporaryDirectory() as tmp:
          params = Params(tmp)
          params.put_bool('ForceStops', True, block=True)
          if case == 'always_hold':
            params.put_bool('AlwaysHoldEnhancedStops', True, block=True)
          cp = CarInterface.get_non_essential_params(CAR.HONDA_CIVIC)
          runtime = ForceStopRuntime(params)
          plan = StopPlan()
          for tick in range(3):
            sm = _departing_runtime_frame(
              tick,
              extent=40.0,
              present=case != 'no_lead',
              radar=case != 'vision_only',
              should_stop=case == 'model_stop',
              desired_accel=0.1 if case == 'low_accel' else 0.5,
              v_lead=0.1 if case == 'stopped_lead' else 0.8,
            )
            now = sm.stamp + 1_000_000
            plan = runtime.sample(sm, cp, now_ns=now, now_boot_ns=sm.stamp + 2_001_000_000,
                                  drive_id=DRIVE, follow_seconds=1.45, traffic_mode=False, takeoff_enabled=True)
          self.assertTrue(plan.takeoff_light_observed)
          self.assertTrue(plan.takeoff_light)

  def test_takeoff_start_accepts_bounded_standstill_kalman_undershoot_only(self):
    start = TakeoffStart()
    ev = StartEvidence(True, True, False, 1, 1_000_000_000)
    cs_ok = SimpleNamespace(vEgo=-0.012, vEgoRaw=0.0, standstill=True, brakePressed=False,
                            gasPressed=False, canValid=True, canTimeout=False,
                            cruiseState=SimpleNamespace(standstill=False))
    self.assertTrue(start.select(active=True, CS=cs_ok, target=1.5, should_stop=False, limits=(-3.0, 3.5), evidence=ev))
    ev2 = StartEvidence(True, True, False, 1, 1_010_000_000)
    cs_moving_raw = SimpleNamespace(vEgo=-0.012, vEgoRaw=0.02, standstill=True, brakePressed=False,
                                    gasPressed=False, canValid=True, canTimeout=False,
                                    cruiseState=SimpleNamespace(standstill=False))
    self.assertFalse(start.select(active=True, CS=cs_moving_raw, target=1.5, should_stop=False, limits=(-3.0, 3.5), evidence=ev2))
    ev3 = StartEvidence(True, True, False, 1, 1_020_000_000)
    cs_too_neg = SimpleNamespace(vEgo=-0.08, vEgoRaw=0.0, standstill=True, brakePressed=False,
                                 gasPressed=False, canValid=True, canTimeout=False,
                                 cruiseState=SimpleNamespace(standstill=False))
    self.assertFalse(start.select(active=True, CS=cs_too_neg, target=1.5, should_stop=False, limits=(-3.0, 3.5), evidence=ev3))

  def test_force_stop_skips_unclassified_hold_behind_close_lead_but_keeps_sign_and_always_hold(self):
    tune = vehicle_tune('LINCOLN_AVIATOR_MK2')
    # Non-sign, non-always_hold light commit stopping 3.6 m behind a car does not trigger Enhanced Stop hold.
    owner = ForceStop()
    for tick in range(15):
      owner.step(stop_frame(tick, horizon_m=30.0), tune)
    self.assertTrue(owner.forcing)
    stopped = owner.step(stop_frame(15, speed_mps=0.0, horizon_m=0.3, standstill=True,
                                    lead_present=True, lead_distance_m=3.6, lead_speed_mps=0.0), tune)
    self.assertFalse(stopped.manual_hold)
    self.assertFalse(stopped.forcing)

    # Confirmed stop signs still hold behind a close or departing lead; AlwaysHoldEnhancedStops
    # yields to an active departing lead before standstill (StarPilot 7.1.0 lead-priority policy)
    # and holds once already in standstill manual hold.
    owner = ForceStop()
    for tick in range(15):
      owner.step(stop_frame(tick, speed_mps=8.0, horizon_m=30.0, sign=True), tune)
    held = owner.step(stop_frame(15, speed_mps=0.0, horizon_m=40.0, standstill=True,
                                 lead_present=True, lead_distance_m=4.5, lead_speed_mps=1.5,
                                 model_should_stop=False), tune)
    self.assertTrue(held.manual_hold)
    self.assertTrue(held.should_stop)

    owner_ah = ForceStop()
    for tick in range(15):
      owner_ah.step(stop_frame(tick, speed_mps=8.0, horizon_m=30.0, always_hold=True), tune)
    held_ah = owner_ah.step(stop_frame(15, speed_mps=0.0, horizon_m=0.3, standstill=True,
                                       always_hold=True), tune)
    self.assertTrue(held_ah.manual_hold)
    still_held = owner_ah.step(stop_frame(16, speed_mps=0.0, horizon_m=40.0, standstill=True,
                                          lead_present=True, lead_distance_m=4.5, lead_speed_mps=1.5,
                                          model_should_stop=False, always_hold=True), tune)
    self.assertTrue(still_held.manual_hold)
    self.assertTrue(still_held.should_stop)


if __name__ == '__main__':
  unittest.main()
