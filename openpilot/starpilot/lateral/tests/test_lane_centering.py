"""Native model-message fixtures for the standalone curvature contribution."""
from dataclasses import replace
from collections import deque
import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
import unittest
from unittest.mock import patch

import numpy as np

from openpilot.cereal import messaging
from openpilot.selfdrive.controls.lib.drive_helpers import clip_curvature
from openpilot.starpilot.lateral.lane_centering import (ControlMode, LaneCenteringController, LaneCenteringInput,
                                                       LaneCenteringSettings, MAX_CORRECTION, raw_correction)


XS = [float(i) for i in range(51)]


def model(*, left=-1.5, right=2.1, path=0.0, path_std=0.1, prob=0.9, std=0.1):
  message = messaging.new_message("modelV2")
  m = message.modelV2
  m.init("laneLines", 4)
  for line, y in zip(m.laneLines, (0.0, left, right, 0.0), strict=True):
    line.x = XS
    line.y = [y] * len(XS)
  m.laneLineProbs = [0.0, prob, prob, 0.0]
  m.laneLineStds = [0.0, std, std, 0.0]
  m.position.x = XS
  m.position.y = [path] * len(XS)
  m.position.yStd = [path_std] * len(XS)
  return m


def observation(m=None, **updates):
  source = LaneCenteringInput(m if m is not None else model(), 1, True, 0.0002, 20.0,
                              ControlMode.LATERAL_ONLY, True, LaneCenteringSettings(True, 0.0, 0.0, True), 0.01)
  return replace(source, **updates)


def settled(controller, source, ticks=300):
  result = None
  for _ in range(ticks):
    result = controller.update(source)
  assert result is not None
  return result


class TestCurvePositionFeedback(unittest.TestCase):
  @staticmethod
  def source(displacement=.6, curvature=.003, *, authority=.5):
    m = model()
    x = np.asarray(XS)
    center = .5 * curvature * x ** 2 - displacement
    for index, shift in ((1, -1.8), (2, 1.8)):
      m.laneLines[index].y = (center + shift).tolist()
    m.position.y = (.5 * curvature * x ** 2).tolist()
    return observation(m, base_curvature=curvature, measured_curvature=curvature,
                       speed_mps=25., lateral_delay_s=.1,
                       settings=LaneCenteringSettings(True, e2e_authority=authority))

  @staticmethod
  def run_fresh(controller, source, ticks, *, following=True):
    result = None
    start = (controller._tracker.last_id or 0) + 1
    for tick in range(ticks):
      current = replace(source, model_sample_id=start + tick // 5)
      if following and source.measured_curvature is not None:
        current = replace(current, measured_curvature=source.base_curvature + controller._correction)
      result = controller.update(current)
    assert result is not None
    return result

  def test_near_observed_single_line_reference_retains_position_feedback(self):
    for missing_right, sign in ((True, 1.), (False, -1.)):
      for slope in (-.001, .001):
        with self.subTest(missing_right=missing_right, slope=slope):
          m = single(missing_right=missing_right, line=-1.4, edge=10.)
          index = 1 if missing_right else 2
          m.laneLines[index].y = [m.laneLines[index].y[0] + slope * x for x in XS]
          m.laneLineStds[index] = .02
          m.position.y = [slope * x for x in XS]
          controller = LaneCenteringController()
          source = observation(m, base_curvature=0., measured_curvature=0., lateral_delay_s=.1,
                               settings=LaneCenteringSettings(True, e2e_authority=.5))
          result = self.run_fresh(controller, source, 500, following=False)
          self.assertEqual(result.reason, 'qualified')
          self.assertGreater(sign * controller._position_trim, .05)
          self.assertGreater(sign * result.correction, 0.)
          self.assertLessEqual(abs(result.correction), MAX_CORRECTION)

  def test_precise_lane_acquires_small_sustained_spacing_bias(self):
    for sign in (-1., 1.):
      with self.subTest(direction=sign):
        source = self.source(sign * .14, sign * .003)
        source.model.laneLineStds = [.1, .02, .02, .1]
        controller = LaneCenteringController()
        self.run_fresh(controller, source, 500)
        self.assertLess(sign * controller._position_trim, -.005)
        source = self.source(sign * .04, sign * .003)
        source.model.laneLineStds = [.1, .02, .02, .1]
        controller.reset()
        self.run_fresh(controller, source, 500)
        self.assertEqual(controller._position_trim, 0.)

  def test_position_feedback_does_not_extrapolate_a_distant_reference(self):
    m = single(line=-1.4, edge=10.)
    m.laneLines[1].x = [x + 1. for x in XS]
    m.laneLineStds[1] = .02
    controller = LaneCenteringController()
    result = self.run_fresh(controller, observation(m, base_curvature=0., measured_curvature=0., lateral_delay_s=.1), 500)
    self.assertEqual(result.reason, 'qualified')
    self.assertEqual(controller._position_trim, 0.)
    self.assertEqual(controller._position_age, 0.)

  def test_retained_spacing_bias_yields_to_opposing_curve_ahead(self):
    for sign in (-1., 1.):
      with self.subTest(direction=sign):
        source = self.source(sign * .3, sign * .003)
        source.model.laneLineStds = [.1, .02, .02, .1]
        controller = LaneCenteringController()
        self.run_fresh(controller, source, 500, following=False)
        self.assertLess(sign * controller._position_trim, -.005)
        x = np.asarray(XS)
        center = .5 * source.base_curvature * x ** 2 + sign * .03 * x - sign * .14
        for index, shift in ((1, -1.8), (2, 1.8)):
          source.model.laneLines[index].y = (center + shift).tolist()
        self.assertGreater(sign * cast(float, raw_correction(source.model, source.speed_mps, 0., .5)), 0.)
        self.run_fresh(controller, source, 1, following=False)
        self.assertEqual(controller._position_trim, 0.)
        self.run_fresh(controller, source, 500, following=False)
        self.assertEqual(controller._position_trim, 0.)

  def test_nominal_curve_response_can_build_a_bounded_position_bias(self):
    for sign in (-1., 1.):
      with self.subTest(direction=sign):
        source = self.source(sign * .6, sign * .003)
        controller = LaneCenteringController()
        result = self.run_fresh(controller, source, 1000, following=False)
        self.assertLess(sign * controller._position_trim, -.05)
        self.assertLessEqual(abs(controller._position_trim), MAX_CORRECTION * source.speed_mps ** 2 + 1e-12)
        self.assertLess(sign * result.correction, 0.)
        self.assertLessEqual(abs(result.correction), MAX_CORRECTION)

  def test_position_feedback_survives_loss_of_the_other_line(self):
    for sign in (-1., 1.):
      for missing in (1, 2):
        with self.subTest(direction=sign, missing=missing):
          source = self.source(sign * .6, sign * .003)
          # Cover the origin after projecting the line's normal spacing.
          for path, shift in ((source.model.position, 0.),
                              (source.model.laneLines[1], -1.8 - sign * .6),
                              (source.model.laneLines[2], 1.8 - sign * .6)):
            path.x = [-1., *XS]
            path.y = (.5 * sign * .003 * np.asarray(path.x) ** 2 + shift).tolist()
          source.model.position.yStd = [.1] * (len(XS) + 1)
          controller = LaneCenteringController()
          self.run_fresh(controller, source, 300)
          self.assertLess(sign * controller._position_trim, 0.)
          source.model.laneLineProbs[missing] = .05
          result = self.run_fresh(controller, source, 300)
          self.assertEqual(result.reason, 'qualified')
          self.assertEqual(controller._tracker.side, 1 if missing == 1 else 0)
          self.assertLess(sign * controller._position_trim, -.01)
          self.assertLess(sign * result.correction, 0.)
          self.assertLessEqual(abs(result.correction), MAX_CORRECTION)
          source.model.laneLineProbs = [0., .05, .05, 0.]
          controller.update(replace(source, model_sample_id=1000))
          self.assertEqual(controller._position_trim, 0.)

  def test_sustained_curve_position_error_extends_the_partial_path_nudge(self):
    for sign in (-1., 1.):
      source = self.source(sign * .6, sign * .003)
      controller = LaneCenteringController()
      result = self.run_fresh(controller, source, 1000)
      raw = raw_correction(source.model, source.speed_mps, 0., .5)
      assert raw is not None
      self.assertLess(sign * result.correction, 0.)
      self.assertGreater(abs(result.correction), abs(raw) * .3 * source.settings.strength * 1.1)
      self.assertLessEqual(abs(result.correction), MAX_CORRECTION)

  def test_mild_position_error_does_not_build_a_trim(self):
    source = self.source(.12)
    controller = LaneCenteringController()
    self.run_fresh(controller, source, 1000)
    self.assertEqual(controller._position_trim, 0.)

  def test_position_trim_does_not_wind_up_behind_the_steering_response(self):
    source = replace(self.source(), measured_curvature=.005)
    controller = LaneCenteringController()
    self.run_fresh(controller, source, 1000, following=False)
    self.assertEqual(controller._position_trim, 0.)

  def test_full_breakaway_releases_a_previously_acquired_trim(self):
    source = self.source()
    controller = LaneCenteringController()
    self.run_fresh(controller, source, 300)
    self.assertLess(controller._position_trim, 0.)
    source = replace(source, settings=replace(source.settings, e2e_authority=1.))
    result = self.run_fresh(controller, source, 1000)
    self.assertEqual(controller._position_trim, 0.)
    self.assertAlmostEqual(result.correction, 0., delta=1e-10)

  def test_feedback_cannot_wind_up_through_withdrawal_or_missing_motion(self):
    for reason in ('override', 'signal', 'confidence', 'motion', 'inactive'):
      source = self.source()
      controller = LaneCenteringController()
      self.run_fresh(controller, source, 300)
      self.assertLess(controller._position_trim, 0.)
      if reason == 'override':
        source = replace(source, driver_override=True)
      elif reason == 'signal':
        source = replace(source, turn_signal_active=True)
      elif reason == 'confidence':
        source.model.laneLineProbs = [.0, .1, .1, .0]
      elif reason == 'motion':
        source = replace(source, lateral_delay_s=None)
      else:
        source = replace(source, lateral_active=False)
      controller.update(replace(source, model_sample_id=1000))
      self.assertEqual(controller._position_trim, 0.)

  def test_planner_recovery_discards_opposing_position_memory(self):
    from openpilot.starpilot.lateral.lane_clearance import _center_motion
    source = self.source()
    controller = LaneCenteringController()
    self.run_fresh(controller, source, 300)
    source = self.source(0.)
    x, y, _ = _center_motion(source.base_curvature, source.base_curvature, source.speed_mps, .1)
    x, y = np.r_[0., x, 50.], np.r_[0., y, y[-1]]
    for index, shift in ((1, -1.8), (2, 1.8)):
      source.model.laneLines[index].x = x.tolist()
      source.model.laneLines[index].y = (y + shift).tolist()
    result = controller.update(replace(source, model_sample_id=1000))
    assert result.candidate_curvature is not None
    assert source.measured_curvature is not None and source.lateral_delay_s is not None
    final = controller.guard_applied(source.model, source.base_curvature, result.candidate_curvature,
                                     source.measured_curvature, source.speed_mps, source.lateral_delay_s)
    self.assertAlmostEqual(final, source.base_curvature, delta=1e-8)
    self.assertAlmostEqual(controller._position_trim, 0., delta=1e-5)

  def test_feedback_build_and_reversal_retain_the_acceleration_rate_bound(self):
    controller = LaneCenteringController()
    previous = 0.
    for tick in range(900):
      source = self.source(.8 if tick < 450 else -.8)
      result = controller.update(replace(source, model_sample_id=tick + 1))
      self.assertLessEqual(abs(result.correction), MAX_CORRECTION)
      self.assertLessEqual(abs(result.correction - previous) * source.speed_mps ** 2,
                           source.elapsed_seconds + 1e-12)
      previous = result.correction

  def test_delayed_curve_tracking_settles_a_biased_planner_within_the_quiet_zone(self):
    for speed in (25., 35.):
      for sign in (-1., 1.):
        with self.subTest(speed=speed, direction=sign):
          controller = LaneCenteringController()
          road, bias = sign * .003, sign * .6
          offset, heading, measured = bias, 0., road
          base = road
          commands = deque([road] * 20)
          x = np.asarray(XS)
          m = model()
          for tick in range(2000):
            if tick % 5 == 0:
              center = .5 * road * x ** 2 - offset - heading * x
              for index, shift in ((1, -1.8), (2, 1.8)):
                m.laneLines[index].y = (center + shift).tolist()
              lookahead = speed * 1.2
              base = road + 2 * (bias - offset - heading * lookahead) / lookahead ** 2
              m.position.y = (.5 * base * x ** 2).tolist()
            source = observation(m, model_sample_id=1 + tick // 5, base_curvature=base,
                                 measured_curvature=measured, speed_mps=speed, lateral_delay_s=.2,
                                 settings=LaneCenteringSettings(True, e2e_authority=.5))
            result = controller.update(source)
            assert result.candidate_curvature is not None
            command = controller.guard_applied(m, base, result.candidate_curvature, measured, speed, .2)
            commands.append(command)
            measured += (commands.popleft() - measured) * (1 - math.exp(-.01 / .15))
            heading += speed * (measured - road) * .01
            offset += speed * math.sin(heading) * .01
            self.assertLessEqual(abs(offset), .65)
            self.assertLessEqual(abs(result.correction), MAX_CORRECTION)
          self.assertLess(abs(offset), .10)


class TestLaneCentering(unittest.TestCase):
  def test_lane_width_avoids_first_use_numpy_median_import(self):
    from openpilot.starpilot.lateral.lane_tracking import SingleLineTracker
    tracker = SingleLineTracker()
    with patch.object(np, 'median', side_effect=AssertionError('No lazy masked-array import in Controls')):
      result = tracker.target(model(), 1, 10.0, 0.01, 0.0)
    self.assertFalse(result.blocked)
    assert tracker.width is not None
    self.assertAlmostEqual(tracker.width, 3.6, places=5)

  def test_single_line_spacing_avoids_first_use_numpy_median_import(self):
    from openpilot.starpilot.lateral.lane_tracking import SingleLineTracker
    tracker = SingleLineTracker()
    with patch.object(np, 'median', side_effect=AssertionError('No lazy masked-array import in Controls')):
      for frame in range(8):
        tracker.target(single(line=-1.7, edge=10.), frame, 20., .05, 0.)
    assert tracker.spacing is not None
    self.assertAlmostEqual(tracker.spacing, 1.7, places=5)

  def test_lane_width_rejects_nonfinite_gradient_before_median(self):
    from openpilot.starpilot.lateral.lane_tracking import SingleLineTracker
    for value in (float('nan'), float('inf'), float('-inf')):
      tracker = SingleLineTracker()
      with patch.object(np, 'gradient', return_value=np.full(len(XS), value)):
        result = tracker.target(model(), 1, 10.0, 0.01, 0.0)
      self.assertTrue(result.blocked)
      self.assertIsNone(tracker.width)

  def test_reader_cache_detects_mutation_samples_and_reset(self):
    from openpilot.starpilot.lateral import lane_centering as module
    builder = model()
    reader = builder.as_reader()
    source = observation(reader)
    controller = LaneCenteringController()
    with patch.object(module, '_path_xy', wraps=module._path_xy) as evaluate:
      first = controller.update(source)
      second = controller.update(source)
      self.assertGreater(second.correction, first.correction)
      self.assertEqual(evaluate.call_count, 4)
      builder.laneLines[2].y = [2.5] * len(XS)
      controller.update(source)
      self.assertEqual(evaluate.call_count, 8)
      builder.laneLineProbs = [0., .1, .1, 0.]
      self.assertEqual(controller.update(source).reason, 'unqualified_model')
      self.assertEqual(evaluate.call_count, 12)
      controller.update(replace(source, model_sample_id=0))
      self.assertEqual(evaluate.call_count, 16)
      controller.update(replace(source, model=reader.as_builder().as_reader()))
      self.assertEqual(evaluate.call_count, 20)
      controller.reset()
      controller.update(source)
      self.assertEqual(evaluate.call_count, 24)
      controller.update(replace(source, time_discontinuity=True))
      controller.update(source)
      self.assertEqual(evaluate.call_count, 28)

  def test_explicit_axis_authority(self):
    for mode, allowed in ((ControlMode.OFF, False), (ControlMode.LATERAL_ONLY, True),
                          (ControlMode.LONGITUDINAL_ONLY, False), (ControlMode.COMBINED, True)):
      with self.subTest(mode=mode):
        result = LaneCenteringController().update(observation(mode=mode))
        self.assertEqual(result.correction > 0.0, allowed)
        assert result.candidate_curvature is not None
        self.assertAlmostEqual(result.candidate_curvature, 0.0002 + result.correction)

  def test_held_model_sample_advances_filter_as_in_frozen_controller(self):
    controller = LaneCenteringController()
    source = observation()
    first = controller.update(source).correction
    second = controller.update(source).correction
    raw = raw_correction(source.model, 20.0, 0.0, 0.0)
    assert raw is not None
    expected_target = raw * 0.30 * 1.5
    self.assertAlmostEqual(first, expected_target * (1.0 - math.exp(-0.01 / 0.4)))
    self.assertAlmostEqual(second, expected_target * (1.0 - math.exp(-0.02 / 0.4)))
    self.assertGreater(second, first)

  def test_strength_increases_sublimit_correction_without_changing_default(self):
    source = observation()
    standard, explicit, stronger = LaneCenteringController(), LaneCenteringController(), LaneCenteringController()
    for _ in range(100):
      before = standard.update(source)
      same = explicit.update(replace(source, settings=replace(source.settings, strength=1.5)))
      boosted = stronger.update(replace(source, settings=replace(source.settings, strength=3.0)))
      self.assertEqual(before, same)
      self.assertAlmostEqual(boosted.correction, before.correction * 2, delta=1e-15)
      self.assertLess(abs(boosted.correction), MAX_CORRECTION)

  def test_strength_preserves_absolute_filter_and_axis_bounds(self):
    for strength in (0.5, 1.5, 3.0):
      controller = LaneCenteringController()
      source = observation(model(left=-0.3, right=3.3), settings=LaneCenteringSettings(True, strength=strength))
      previous = 0.0
      for index in range(200):
        source = replace(source, model=model(left=-0.3, right=3.3) if index < 100 else model(left=-3.3, right=0.3))
        correction = controller.update(source).correction
        self.assertLessEqual(abs(correction), MAX_CORRECTION)
        self.assertLessEqual(abs(correction - previous), 2 * MAX_CORRECTION * (1 - math.exp(-0.01 / 0.4)) + 1e-15)
        previous = correction
      self.assertEqual(controller.update(replace(source, lateral_active=False)).correction, 0)
      self.assertEqual(controller.update(replace(source, time_discontinuity=True)).correction, 0)
    for invalid in (True, float("nan"), 0.49, 3.001):
      self.assertEqual(LaneCenteringController().update(replace(observation(), settings=LaneCenteringSettings(True, strength=invalid))).reason,
                       "invalid_input")

  def test_stronger_centering_remains_bounded_with_lane_uncertainty_and_sign_changes(self):
    for speed in (5., 35.):
      controller = LaneCenteringController()
      previous = 0.
      for index in range(120):
        dt = (.01, .02, .05)[index % 3]
        displacement = (.079, .081, .159, .161)[index % 4] * (1 if index < 60 else -1)
        source = observation(model(left=-1.8 + displacement, right=1.8 + displacement, std=.29999998211860657),
                             speed_mps=speed, elapsed_seconds=dt,
                             settings=LaneCenteringSettings(True, e2e_authority=0., strength=3.0))
        result = controller.update(source)
        self.assertEqual(result.reason, "qualified")
        self.assertLessEqual(abs(result.correction), MAX_CORRECTION)
        self.assertLessEqual(abs(result.correction - previous),
                             2 * MAX_CORRECTION * (1 - math.exp(-dt / .4)) + 1e-15)
        previous = result.correction
      self.assertEqual(controller.update(replace(source, driver_override=True)).correction, 0.)

  def test_strength_does_not_replace_model_path_authority(self):
    shifted = model(path=0.5)
    for authority in (0.0, 0.5, 1.0):
      source = observation(shifted, settings=LaneCenteringSettings(True, e2e_authority=authority))
      normal = settled(LaneCenteringController(), source).correction
      stronger = settled(LaneCenteringController(), replace(source, settings=replace(source.settings, strength=3.0))).correction
      self.assertAlmostEqual(stronger, normal * 2, delta=1e-15)

  def test_native_builder_trace_matches_frozen_source(self):
    # Frozen controller at 678af783; native modelV2, ten held 0.01 s ticks.
    expected = (8.147727264677505e-06, 1.6094286426420937e-05, 2.3844644343388891e-05,
                3.1403645241574984e-05, 3.8776013742606983e-05, 4.5966357816788907e-05,
                5.2979171663232737e-05, 5.9818838518878981e-05, 6.6489633398162377e-05,
                7.2995725765035352e-05)
    controller = LaneCenteringController()
    source = observation()
    source = replace(source, settings=replace(source.settings, strength=1.0))
    for reference in expected:
      self.assertAlmostEqual(controller.update(source).correction, reference, delta=1e-15)

  def test_filter_elapsed_time_matches_repeated_frozen_10ms_ticks(self):
    source = observation()
    ten_ms, twenty_ms = LaneCenteringController(), LaneCenteringController()
    for _ in range(10):
      result_ten = ten_ms.update(source)
    for _ in range(5):
      result_twenty = twenty_ms.update(replace(source, elapsed_seconds=0.02))
    self.assertAlmostEqual(result_ten.correction, result_twenty.correction, delta=1e-15)

  def test_candidate_passes_through_existing_curvature_limiter(self):
    result = settled(LaneCenteringController(), observation())
    self.assertIsNotNone(result.candidate_curvature)
    clipped, _ = clip_curvature(20.0, 0.0, result.candidate_curvature, 0.0)
    self.assertGreater(clipped, 0.0)
    self.assertLessEqual(clipped, result.candidate_curvature)

  def test_both_directions_offset_deadband_and_bounds(self):
    right = settled(LaneCenteringController(), observation(model())).correction
    left = settled(LaneCenteringController(), observation(model(left=-2.1, right=1.5))).correction
    self.assertGreater(right, 0.0)
    self.assertLess(left, 0.0)
    self.assertEqual(settled(LaneCenteringController(), observation(model(left=-1.75, right=1.85))).correction, 0.0)
    settings = LaneCenteringSettings(True, 0.3, 0.0)
    narrow = observation(model(left=-1.3, right=1.3), settings=settings)
    safe_limit = replace(narrow, settings=replace(settings, offset_m=0.2))
    self.assertAlmostEqual(settled(LaneCenteringController(), narrow).correction,
                           settled(LaneCenteringController(), safe_limit).correction)
    extreme = settled(LaneCenteringController(), observation(model(left=0.0, right=3.0)))
    self.assertAlmostEqual(extreme.correction, MAX_CORRECTION, delta=1e-6)

  def test_e2e_break_in_requires_confident_path(self):
    shifted = model(left=-1.0, right=2.6)
    no_e2e = settled(LaneCenteringController(), observation(shifted)).correction
    full_e2e = settled(LaneCenteringController(), observation(
      shifted, settings=LaneCenteringSettings(True, 0.0, 1.0))).correction
    uncertain = settled(LaneCenteringController(), observation(
      model(left=-1.0, right=2.6, path_std=0.6), settings=LaneCenteringSettings(True, 0.0, 1.0))).correction
    self.assertGreater(no_e2e, 0.0)
    self.assertAlmostEqual(full_e2e, 0.0)
    self.assertAlmostEqual(uncertain, no_e2e)

  def test_hard_gates_reset_and_reenable(self):
    for change in ("disabled", "override", "lane_change", "low_speed", "invalid_model", "long_only"):
      with self.subTest(change=change):
        controller = LaneCenteringController()
        source = observation()
        before = settled(controller, source).correction
        if change == "disabled":
          blocked = replace(source, settings=replace(source.settings, enabled=False))
        elif change == "override":
          blocked = replace(source, driver_override=True)
        elif change == "low_speed":
          blocked = replace(source, speed_mps=4.9)
        elif change == "invalid_model":
          blocked = replace(source, model_valid=False)
        elif change == "long_only":
          blocked = replace(source, mode=ControlMode.LONGITUDINAL_ONLY)
        else:
          changed_model = model()
          changed_model.meta.laneChangeState = "laneChangeStarting"
          blocked = replace(source, model=changed_model)
        self.assertGreater(before, 0.0)
        self.assertEqual(controller.update(blocked).correction, 0.0)
        reacquired = controller.update(source).correction
        self.assertGreater(reacquired, 0.0)
        self.assertLess(reacquired, before)

  def test_signal_and_confidence_release_then_reacquire(self):
    controller = LaneCenteringController()
    source = observation()
    before = settled(controller, source).correction
    signal = controller.update(replace(source, turn_signal_active=True))
    self.assertGreater(signal.correction, 0.0)
    self.assertLess(signal.correction, before)
    self.assertEqual(signal.reason, "signal_release")
    no_pause = replace(source, settings=replace(source.settings, pause_on_signal=False), turn_signal_active=True)
    self.assertGreater(controller.update(no_pause).correction, signal.correction)
    fading = controller.update(replace(source, model=model(prob=0.2)))
    self.assertGreater(fading.correction, 0.0)
    self.assertLess(fading.correction, before)
    self.assertEqual(fading.reason, "unqualified_model")
    self.assertGreater(controller.update(source).correction, fading.correction)

  def test_lane_change_clears_seeded_correction_even_with_signal_pause(self):
    from openpilot.cereal import log
    for state in (log.LaneChangeState.preLaneChange, log.LaneChangeState.laneChangeStarting,
                  log.LaneChangeState.laneChangeFinishing):
      for signal in (False, True):
        for pause in (False, True):
          with self.subTest(state=state, signal=signal, pause=pause):
            controller = LaneCenteringController()
            source = observation(settings=LaneCenteringSettings(True, 0., 0., pause))
            self.assertGreater(settled(controller, source).correction, 0.)
            changed_model = model()
            changed_model.meta.laneChangeState = state
            changed = controller.update(replace(source, model=changed_model, turn_signal_active=signal))
            self.assertEqual(changed.reason, 'lane_change')
            self.assertEqual(changed.correction, 0.)
            self.assertEqual(changed.candidate_curvature, source.base_curvature)
            self.assertEqual(controller._correction, 0.)
            self.assertIsNone(controller._tracker.path)
            self.assertEqual(controller.guard_applied(changed_model, source.base_curvature, source.base_curvature,
                                                     source.base_curvature, source.speed_mps, .1), source.base_curvature)


  def test_unqualified_native_models_have_no_new_correction(self):
    for bad_model in (model(prob=0.2), model(std=0.4), model(left=-0.5, right=0.5),
                      model(path=float("nan"))):
      with self.subTest(model=bad_model):
        self.assertEqual(LaneCenteringController().update(observation(bad_model)).correction, 0.0)

  def test_missing_lookahead_and_nonmonotonic_path_rejected(self):
    short = model()
    short.laneLines[1].x = XS[:10]
    short.laneLines[1].y = [-1.5] * 10
    self.assertIsNone(raw_correction(short, 20.0, 0.0, 0.0))
    reversed_path = model()
    reversed_path.position.x = list(reversed(XS))
    self.assertIsNone(raw_correction(reversed_path, 20.0, 0.0, 0.0))

  def test_malformed_inputs_rejected_without_unsafe_candidate(self):
    for updates in ({"base_curvature": float("nan")}, {"speed_mps": float("inf")},
                    {"elapsed_seconds": float("nan")}, {"elapsed_seconds": -0.01},
                    {"base_curvature": True}, {"base_curvature": "0.0002"},
                    {"speed_mps": False}, {"speed_mps": "20"},
                    {"elapsed_seconds": True}, {"elapsed_seconds": "0.01"},
                    {"settings": LaneCenteringSettings(True, float("nan"))},
                    {"settings": LaneCenteringSettings(True, True)},
                    {"settings": LaneCenteringSettings(True, cast(Any, "0.2"))},
                    {"settings": LaneCenteringSettings(True, 0.0, cast(Any, "1.0"))},
                    {"time_discontinuity": "false"}):
      with self.subTest(updates=updates):
        controller = LaneCenteringController()
        settled(controller, observation())
        result = controller.update(observation(**updates))
        self.assertEqual(result.correction, 0.0)
        self.assertEqual(result.reason, "invalid_input")
        if "base_curvature" in updates:
          self.assertIsNone(result.candidate_curvature)

  def test_invalid_observation_type_is_inert(self):
    controller = LaneCenteringController()
    settled(controller, observation())
    result = controller.update(cast(Any, object()))
    self.assertEqual(result.reason, "invalid_input")
    self.assertIsNone(result.candidate_curvature)
    self.assertEqual(result.correction, 0.0)

  def test_numeric_strings_in_model_path_rejected(self):
    native_model = model()
    wrong_path = SimpleNamespace(x=[str(x) for x in XS], y=native_model.position.y,
                                 yStd=native_model.position.yStd)
    changed_model = SimpleNamespace(laneLines=native_model.laneLines, laneLineProbs=native_model.laneLineProbs,
                                    laneLineStds=native_model.laneLineStds, position=wrong_path)
    self.assertIsNone(raw_correction(changed_model, 20.0, 0.0, 0.0))

  def test_time_discontinuity_explicitly_resets(self):
    controller = LaneCenteringController()
    settled(controller, observation())
    result = controller.update(observation(elapsed_seconds=0.2, time_discontinuity=True))
    self.assertEqual(result.reason, "time_discontinuity")
    self.assertEqual(result.correction, 0.0)

  def test_elapsed_time_does_not_infer_a_discontinuity(self):
    controller = LaneCenteringController()
    result = controller.update(observation(elapsed_seconds=0.2))
    self.assertEqual(result.reason, "qualified")
    self.assertGreater(result.correction, 0.0)


def single(*, missing_right=True, line=-0.9, edge=3.0, path=0.0):
  m = model(left=line if missing_right else -3.0, right=2.0 if missing_right else -line, path=path)
  m.laneLineProbs = [0., .95 if missing_right else .05, .05 if missing_right else .95, 0.]
  m.init('roadEdges', 2)
  for item, y in zip(m.roadEdges, (-3.0 if missing_right else -edge, edge if missing_right else 3.0), strict=True):
    item.x = XS
    item.y = [y] * len(XS)
  m.roadEdgeStds = [.1, .1]
  return m


class TestSingleBoundary(unittest.TestCase):
  def test_recorded_bd_missing_right_line_recovers_bounded_clearance(self):
    fixture = json.loads((Path(__file__).parent / 'fixtures/route_bd_single_boundary.json').read_text())
    m = messaging.new_message('modelV2').modelV2
    m.from_dict(fixture['model'])
    self.assertTrue(fixture['recordedCarControl']['latActive'])
    self.assertEqual(fixture['recordedFeedback']['requestedCorrection'], 0.)
    self.assertEqual(fixture['recordedFeedback']['reason'], 'unqualified_model')
    self.assertLess(m.laneLineProbs[2], .6)
    raw = raw_correction(m, fixture['speedMps'], 0., 0.)
    assert raw is not None
    self.assertGreater(raw, 0.)
    self.assertAlmostEqual(raw, fixture['expectedRaw'], places=12)
    result = settled(LaneCenteringController(), observation(m, speed_mps=fixture['speedMps']))
    self.assertLessEqual(abs(result.correction), MAX_CORRECTION)
    # At the exact earlier bookmark BOTH line probabilities are low and the
    # left-line std is .919 m. Preserve that refusal rather than invent a lane.
    refused = messaging.new_message('modelV2').modelV2
    refused.from_dict(fixture['firstBookmarkRefusal']['model'])
    self.assertIsNone(raw_correction(refused, 15.75, 0., 0.))

  def test_missing_either_line_recovers_clearance_without_centering_on_edge(self):
    for missing_right, sign in ((True, 1), (False, -1)):
      for edge in (2.5, 3.0):
        with self.subTest(missing_right=missing_right, edge=edge):
          m = single(missing_right=missing_right, edge=edge)
          raw = raw_correction(m, 20., 0., 0.)
          assert raw is not None
          self.assertAlmostEqual(raw, sign * 2. * (.2 - .08) / 400., places=8)
          result = settled(LaneCenteringController(), observation(m))
          self.assertEqual(result.reason, 'qualified')
          self.assertGreater(sign * result.correction, 0.)
          self.assertLessEqual(abs(result.correction), MAX_CORRECTION)

  def test_safe_model_path_is_retained_and_missing_line_geometry_is_unused(self):
    m = single(line=-1.5)
    self.assertEqual(raw_correction(m, 20., 0., 0.), 0.)
    m.laneLines[2].x = []
    m.laneLines[2].y = []
    self.assertEqual(raw_correction(m, 20., 0., 0.), 0.)

  def test_refuses_both_missing_and_unqualified_path_edge_or_corridor(self):
    for defect in ('both', 'path_std', 'edge_std', 'nan_edge', 'no_edge', 'crossed', 'wide', 'narrow',
                   'path_outside', 'near_crossing', 'missing_std', 'short_edge', 'bad_x', 'nan_prob'):
      with self.subTest(defect=defect):
        m = single()
        if defect == 'both':
          m.laneLineProbs = [0., .05, .05, 0.]
        elif defect == 'path_std':
          m.position.yStd = [.36] * len(XS)
        elif defect == 'edge_std':
          m.roadEdgeStds = [.1, .31]
        elif defect == 'nan_edge':
          m.roadEdges[1].y = [float('nan')] * len(XS)
        elif defect == 'no_edge':
          m.roadEdges = []
        elif defect == 'crossed':
          m.roadEdges[1].y = [-2.] * len(XS)
        elif defect == 'wide':
          m.roadEdges[1].y = [4.] * len(XS)
        elif defect == 'narrow':
          m.roadEdges[1].y = [1.] * len(XS)
        elif defect == 'path_outside':
          m.position.y = [-1.] * len(XS)
        elif defect == 'near_crossing':
          m.roadEdges[1].y = [-2. if x <= 10 else 3. for x in XS]
        elif defect == 'missing_std':
          m.position.yStd = []
        elif defect == 'short_edge':
          m.roadEdges[1].x = XS[:10]
          m.roadEdges[1].y = [3.] * 10
        elif defect == 'bad_x':
          m.roadEdges[1].x = list(reversed(XS))
        else:
          m.laneLineProbs = [0., .95, float('nan'), 0.]
        self.assertIsNone(raw_correction(m, 20., 0., 0.))

  def test_current_edge_is_rechecked_for_held_reader(self):
    m = single()
    source = observation(m.as_reader())
    controller = LaneCenteringController()
    first = controller.update(source)
    self.assertGreater(first.correction, 0.)
    m.roadEdgeStds = [.1, .31]
    refused = controller.update(source)
    self.assertEqual(refused.reason, 'unqualified_model')
    self.assertAlmostEqual(refused.correction, first.correction * math.exp(-.01 / .2))
    m.roadEdgeStds = [.1, .1]
    self.assertEqual(controller.update(source).reason, 'qualified')

  def test_single_boundary_still_obeys_override_freshness_signal_and_axis(self):
    source = observation(single())
    for updates in ({'driver_override':True}, {'model_valid':False}, {'lateral_active':False},
                    {'time_discontinuity':True}):
      controller = LaneCenteringController()
      self.assertGreater(settled(controller, source).correction, 0.)
      self.assertEqual(controller.update(replace(source, **updates)).correction, 0.)
    controller = LaneCenteringController()
    prior = settled(controller, source).correction
    faded = controller.update(replace(source, turn_signal_active=True))
    self.assertEqual(faded.reason, 'signal_release')
    self.assertLess(faded.correction, prior)


class TestSingleLineTracking(unittest.TestCase):
  def test_large_single_line_disagreement_stays_bounded_without_dropping_tracking(self):
    from openpilot.starpilot.lateral.lane_tracking import SingleLineTracker
    for missing_right, sign in ((True, 1), (False, -1)):
      with self.subTest(missing_right=missing_right):
        m = single(missing_right=missing_right, line=-.7, edge=10.)
        m.laneLineStds[1 if missing_right else 2] = .02
        controller = LaneCenteringController()
        source = observation(m, base_curvature=0., measured_curvature=0., lateral_delay_s=.1,
                             settings=LaneCenteringSettings(True, e2e_authority=.5))
        for frame in range(10):
          result = controller.update(replace(source, model_sample_id=frame + 1, elapsed_seconds=.05))
        self.assertEqual(result.reason, 'qualified')
        self.assertGreater(sign * result.correction, 0.)
        self.assertIsNotNone(controller._tracker.path)
        assert controller._tracker.spacing is not None
        self.assertAlmostEqual(controller._tracker.spacing, 1.7)
        raw = raw_correction(m, 20., 0., .5, _single_target=sign * 1.)
        assert raw is not None
        self.assertAlmostEqual(sign * raw, (SingleLineTracker.MAX_PATH_DISAGREEMENT - .04) / 20. ** 2)
        self.assertEqual(raw_correction(m, 20., 0., 1., _single_target=sign * 1.), 0.)
        m.laneLineProbs = [0., .1, .1, 0.]
        released = controller.update(replace(source, model_sample_id=11, elapsed_seconds=.05))
        self.assertEqual(released.reason, 'unqualified_model')
        self.assertLess(abs(released.correction), abs(result.correction))

  def test_two_line_guard_rejects_auxiliary_path_bias_when_command_is_centered(self):
    for direction in (-1., 1.):
      m = model(left=-1.8, right=1.8, path=direction * .5)
      controller = LaneCenteringController()
      source = observation(m, base_curvature=0., measured_curvature=0., lateral_delay_s=.1)
      result = controller.update(source)
      self.assertEqual(result.correction, 0.)
      assert result.candidate_curvature is not None
      self.assertEqual(controller.guard_applied(m, 0., result.candidate_curvature, 0., 20., .1), 0.)
      self.assertEqual(controller._correction, 0.)

  def test_centered_planned_curves_do_not_build_an_opposing_nudge(self):
    from openpilot.starpilot.lateral.lane_clearance import _center_motion
    for curvature in (-.006, -.002, .002, .006):
      x, y, _ = _center_motion(curvature, curvature, 25., .1)
      x, y = np.r_[0., x, 50.], np.r_[0., y, y[-1]]
      m = model()
      for index, shift in ((1, -1.8), (2, 1.8)):
        m.laneLines[index].x, m.laneLines[index].y = x.tolist(), (y + shift).tolist()
      m.position.x, m.position.y = x.tolist(), (y - math.copysign(.6, curvature)).tolist()
      m.position.yStd = [.1] * len(x)
      controller = LaneCenteringController()
      source = observation(m, base_curvature=curvature, measured_curvature=curvature,
                           speed_mps=25., lateral_delay_s=.1)
      self.assertAlmostEqual(controller.update(source).correction, 0., delta=1e-8)

  def test_curve_spacing_limit_shapes_the_target_before_it_ramps(self):
    from openpilot.starpilot.lateral.lane_clearance import _center_motion, limit_tracking
    from openpilot.starpilot.lateral.lane_centering import ACQUIRE_TAU
    for sign in (-1., 1.):
      base, delta, speed = sign * .004, sign * .00004, 25.
      x, y, _ = _center_motion(base + delta, base, speed, .1)
      x, y = np.r_[0., x, 50.], np.r_[0., y, y[-1]]
      m = model()
      for index, shift in ((1, -1.8), (2, 1.8)):
        m.laneLines[index].x, m.laneLines[index].y = x.tolist(), (y + shift).tolist()
      m.position.x, m.position.y = x.tolist(), (y - sign * .7).tolist()
      m.position.yStd = [.1] * len(x)
      source = observation(m, base_curvature=base, measured_curvature=base, speed_mps=speed, lateral_delay_s=.1)
      controller = LaneCenteringController()
      first = controller.update(source)
      self.assertGreater(sign * first.correction, 0.)
      self.assertLess(abs(first.correction), abs(delta) * .04)
      raw = raw_correction(m, speed, 0., 0.)
      assert raw is not None
      path = controller._tracker.path
      assert path is not None
      target = limit_tracking(path, base, raw * .3 * 1.5, base, speed, .1)
      self.assertAlmostEqual(first.correction, target * (1. - math.exp(-.01 / ACQUIRE_TAU)), delta=1e-12)
      assert first.candidate_curvature is not None
      applied = controller.guard_applied(m, base, first.candidate_curvature, base, speed, .1) - base
      self.assertAlmostEqual(applied, first.correction, delta=1e-12)

  def test_guard_rejection_of_clipped_step_preserves_the_rest_of_the_correction(self):
    speed = 22.
    for sign in (-1., 1.):
      controller = LaneCenteringController()
      source = observation(model(left=-1.8, right=1.8, path=0.), base_curvature=0., speed_mps=speed,
                           measured_curvature=0., lateral_delay_s=.3)
      controller.update(source)
      controller._correction = sign * .3 / speed ** 2
      rejected_step = sign * .05 / speed ** 2

      applied = controller.guard_applied(source.model, 0., rejected_step, 0., speed, .3)

      self.assertEqual(applied, 0.)
      self.assertAlmostEqual(controller._correction * speed ** 2, sign * .25)
      following = controller.update(source)
      self.assertLessEqual(abs(following.correction - sign * .25 / speed ** 2) * speed ** 2, .01 + 1e-12)

      self.assertEqual(controller.guard_applied(source.model, 0., rejected_step, 0., speed, None), 0.)
      self.assertEqual(controller._correction, 0.)

  def test_nudge_build_and_reversal_respect_lateral_acceleration_rate(self):
    for speed in (5., 20., 35.):
      controller = LaneCenteringController()
      previous = 0.
      for tick in range(160):
        sign = 1. if tick < 80 else -1.
        dt = (.01, .02, .05)[tick % 3]
        source = observation(model(left=-1.8 + sign * 1.4, right=1.8 + sign * 1.4),
                             speed_mps=speed, elapsed_seconds=dt, model_sample_id=tick,
                             settings=LaneCenteringSettings(True, e2e_authority=0., strength=3.))
        result = controller.update(source)
        self.assertLessEqual(abs(result.correction - previous) * speed * speed / dt, 1. + 1e-12)
        previous = result.correction
      self.assertLess(previous, 0.)
      self.assertEqual(controller.update(replace(source, driver_override=True)).correction, 0.)
      self.assertEqual(controller.update(replace(source, lateral_active=False)).correction, 0.)

  def test_two_line_tracking_interpolates_shared_coordinates_and_bounds_offset(self):
    m = model(left=-1.31, right=1.31)
    m.laneLines[2].x = [float(x) + .25 for x in XS]
    controller = LaneCenteringController()
    source = observation(m, base_curvature=0., settings=LaneCenteringSettings(True, .3, 0., True),
                         measured_curvature=0., lateral_delay_s=.1)
    controller.update(source)
    path = controller._tracker.path
    assert path is not None
    self.assertEqual(path[0][0], 1.)
    np.testing.assert_allclose(path[1], 0., atol=1e-6)
    with patch('openpilot.starpilot.lateral.lane_centering.limit_tracking', return_value=0.) as guard:
      self.assertEqual(controller.guard_applied(m, 0., .002, 0., 20., .1), 0.)
    np.testing.assert_allclose(guard.call_args.args[0][1], .21, atol=1e-6)

  def test_tracking_guard_has_continuous_small_corrections_near_the_objective(self):
    from openpilot.starpilot.lateral.lane_clearance import _center_motion, limit_tracking
    for sign in (1., -1.):
      previous = 0.
      for step in range(1, 51):
        target = sign * step * 1e-6
        x, y, _ = _center_motion(target, 0., 20., .1)
        path = np.r_[0., x, 50.], np.r_[0., y, y[-1]]
        allowed = limit_tracking(path, 0., sign * .0012, 0., 20., .1)
        self.assertGreater(sign * allowed, 0.)
        self.assertLess(abs(allowed - previous), 2e-6)
        bx, by, _ = _center_motion(0., 0., 20., .1)
        cx, cy, _ = _center_motion(allowed, 0., 20., .1)
        selected = bx >= 2.
        self.assertLess(np.mean((cy[selected] - np.interp(cx[selected], *path)) ** 2),
                        np.mean((by[selected] - np.interp(bx[selected], *path)) ** 2))
        previous = allowed
      self.assertEqual(limit_tracking(path, 0., -sign * .0012, 0., 20., .1), 0.)

  def test_two_distinct_frames_confirm_line_without_learning_model_drift(self):
    from openpilot.starpilot.lateral.lane_tracking import SingleLineTracker
    tracker = SingleLineTracker()
    m = single(line=-1.5, edge=10.)
    self.assertIsNone(tracker.target(m, 1, 20., .01, 0., revision=0).y)
    m.position.y = [.3] * len(XS)
    for revision in range(1, 7):
      self.assertIsNone(tracker.target(m, 1, 20., .01, 0., revision=revision).y)
    target = tracker.target(m, 2, 20., .01, 0.)
    self.assertFalse(target.blocked)
    assert target.y is not None
    self.assertAlmostEqual(target.y, .2)
    assert tracker.spacing is not None
    self.assertAlmostEqual(tracker.spacing, 1.7)

  def test_precise_tracked_line_uses_smaller_quiet_zone_without_chasing_noise(self):
    for missing_right, sign in ((True, 1), (False, -1)):
      with self.subTest(missing_right=missing_right):
        m = single(missing_right=missing_right, line=-1.64, edge=10.)
        index = 1 if missing_right else 2
        m.laneLineStds[index] = .02
        raw = raw_correction(m, 20., 0., 0., _single_target=sign * .06)
        assert raw is not None
        self.assertAlmostEqual(raw, sign * .0001, places=8)
        self.assertEqual(raw_correction(m, 20., 0., 0., _single_target=sign * .03), 0.)
        self.assertEqual(raw_correction(m, 20., 0., 1., _single_target=sign * .6), 0.)
        m.laneLineStds[index] = .1
        self.assertEqual(raw_correction(m, 20., 0., 0., _single_target=sign * .06), 0.)
    self.assertEqual(raw_correction(model(left=-1.8, right=1.8, path=.06), 20., 0., 0.), 0.)

  def test_without_width_tracks_independent_spacing_in_both_directions(self):
    from openpilot.starpilot.lateral.lane_tracking import SingleLineTracker
    for missing_right, sign in ((True, 1), (False, -1)):
      for distance in (1.45, 1.5, 1.55):
        with self.subTest(missing_right=missing_right, distance=distance):
          tracker = SingleLineTracker()
          m = single(missing_right=missing_right, line=-distance, edge=10.)
          for frame in range(8):
            target = tracker.target(m, frame, 20., .05, 0.)
          self.assertIsNone(tracker.width)
          assert tracker.pending is not None and tracker.spacing is not None and target.y is not None
          self.assertAlmostEqual(tracker.pending, distance)
          self.assertAlmostEqual(tracker.spacing, 1.7)
          self.assertFalse(target.blocked)
          self.assertAlmostEqual(target.y, sign * (1.7 - distance))
          raw = raw_correction(m, 20., 0., 0., _single_target=target.y)
          assert raw is not None
          self.assertGreater(sign * raw, 0.)

  def test_observed_narrow_width_precedes_nominal_and_edge_still_vetoes(self):
    from openpilot.starpilot.lateral.lane_tracking import SingleLineTracker
    for known_width in (False, True):
      with self.subTest(known_width=known_width):
        tracker = SingleLineTracker()
        if known_width:
          tracker.target(model(left=-1.35, right=1.35), 0, 20., .05, 0.)
        blocked = False
        for frame in range(1, 10):
          target = tracker.target(single(line=-1.35, edge=1.35), frame, 20., .05, 0.)
          blocked |= target.blocked
          if not known_width:
            self.assertIsNone(target.y)
        if known_width:
          self.assertFalse(target.blocked)
          assert tracker.spacing is not None and target.y is not None
          self.assertAlmostEqual(tracker.spacing, 1.35)
          self.assertAlmostEqual(target.y, 0.)
        else:
          self.assertTrue(blocked)
          self.assertIsNone(target.y)

  def test_spacing_preference_cannot_bypass_current_line_geometry_or_path_uncertainty(self):
    m = single(line=-1.2, edge=10.)
    m.laneLines[1].x = XS[:10]
    m.laneLines[1].y = [-1.2] * 10
    self.assertIsNone(raw_correction(m, 20., 0., 0., _single_target=.6))
    m = single(line=-1.2, edge=10.)
    m.position.yStd = [.36] * len(XS)
    self.assertIsNone(raw_correction(m, 20., 0., 0., _single_target=.6))

  def test_trusted_width_transfers_to_current_line_across_wide_road(self):
    controller = LaneCenteringController()
    for frame in range(10):
      controller.update(observation(model(left=-1.8, right=1.8), model_sample_id=1_000_000_000 + frame * 50_000_000,
                                    elapsed_seconds=.05))
    for frame in range(10, 30):
      m = single(line=-1.2, edge=10.)
      result = controller.update(observation(m.as_reader(), model_sample_id=1_000_000_000 + frame * 50_000_000,
                                             elapsed_seconds=.05))
    self.assertEqual(result.reason, 'qualified')
    self.assertGreater(result.correction, .0002)
    assert controller._tracker.spacing is not None
    self.assertAlmostEqual(controller._tracker.spacing, 1.8, places=6)

  def test_normal_offset_tracks_a_sloping_line_in_both_directions(self):
    from openpilot.starpilot.lateral.lane_tracking import SingleLineTracker
    for side in (0, 1):
      tracker = SingleLineTracker()
      for frame in range(10):
        m = model(left=-1.8, right=1.8)
        for index, intercept in ((1, -1.8), (2, 1.8)):
          m.laneLines[index].y = [intercept + .15 * x for x in XS]
        m.position.y = [.15 * x for x in XS]
        tracker.target(m, frame, 20., .05, 0.)
      m.laneLineProbs = [0., .95 if side == 0 else .05, .05 if side == 0 else .95, 0.]
      for index, intercept in ((1, -1.8), (2, 1.8)):
        m.laneLines[index].y = [intercept + .2 + .15 * x for x in XS]
      target = tracker.target(m, 11, 20., .05, 0.)
      self.assertFalse(target.blocked)
      assert target.y is not None
      self.assertAlmostEqual(target.y, 3.2, places=5)

  def test_new_line_needs_acquisition_and_jumps_discard_spacing(self):
    from openpilot.starpilot.lateral.lane_tracking import SingleLineTracker
    tracker = SingleLineTracker()
    for frame in range(8):
      target = tracker.target(single(line=-1.7, edge=10.), frame, 20., .05, 0.)
      if frame == 0:
        self.assertIsNone(target.y)
      else:
        self.assertIsNotNone(target.y)
    assert tracker.spacing is not None
    self.assertAlmostEqual(tracker.spacing, 1.7, places=6)
    jump = tracker.target(single(line=-1.1, edge=10.), 9, 20., .05, 0.)
    self.assertTrue(jump.blocked)
    self.assertIsNone(jump.y)
    self.assertIsNone(tracker.spacing)

  def test_missing_sources_and_driver_override_cannot_keep_line_history(self):
    controller = LaneCenteringController()
    for frame in range(12):
      source = observation(single(line=-1.7, edge=10.), model_sample_id=frame + 1, elapsed_seconds=.05)
      controller.update(source)
    self.assertIsNotNone(controller._tracker.spacing)
    controller.update(replace(source, driver_override=True))
    self.assertIsNone(controller._tracker.spacing)
    for frame in range(20, 32):
      controller.update(replace(source, model_sample_id=frame))
    controller.update(replace(source, turn_signal_active=True, model_sample_id=33))
    self.assertIsNone(controller._tracker.spacing)

  def test_line_loss_and_reacquisition_remain_filtered_and_bounded(self):
    controller = LaneCenteringController()
    previous = 0.
    for frame in range(100):
      m = model(left=-1.8, right=1.8) if frame < 10 or frame >= 70 else single(line=-1.2, edge=10.)
      if 45 <= frame < 50:
        m.laneLineProbs = [0., .05, .05, 0.]
      result = controller.update(observation(m, model_sample_id=frame + 1, elapsed_seconds=.05))
      self.assertLessEqual(abs(result.correction), MAX_CORRECTION)
      self.assertLessEqual(abs(result.correction - previous), 2 * MAX_CORRECTION * (1 - math.exp(-.05 / .2)) + 1e-15)
      if 45 <= frame < 50:
        self.assertEqual(result.reason, 'unqualified_model')
        self.assertLessEqual(abs(result.correction), abs(previous))
      previous = result.correction


class TestTrackingRecovery(unittest.TestCase):
  def test_planner_recovery_reduces_the_added_nudge(self):
    from openpilot.starpilot.lateral.lane_clearance import limit_tracking
    source = observation(model(left=-1.5, right=2.1), base_curvature=.0007,
                         measured_curvature=.0007, lateral_delay_s=.1)
    controller = LaneCenteringController()
    result = controller.update(source)
    path = controller._tracker.path
    assert path is not None
    raw = raw_correction(source.model, 20., 0., 0.)
    assert raw is not None
    full = limit_tracking(path, .0007, min(MAX_CORRECTION, raw * .3 * 1.5), .0007, 20., .1)
    self.assertGreater(result.correction, 0.)
    self.assertLess(result.correction, full * (1. - math.exp(-.01 / .4)) * .95)
    assert result.candidate_curvature is not None
    self.assertAlmostEqual(controller.guard_applied(source.model, .0007, result.candidate_curvature,
                                                   .0007, 20., .1) - .0007, result.correction, delta=1e-12)

  def test_boundary_approach_preserves_nudge_and_immediate_override(self):
    from openpilot.starpilot.lateral.lane_clearance import limit_tracking
    source = observation(model(left=-.9, right=2.7), base_curvature=.0007,
                         measured_curvature=.0007, lateral_delay_s=.1)
    controller = LaneCenteringController()
    result = controller.update(source)
    path = controller._tracker.path
    assert path is not None
    raw = raw_correction(source.model, 20., 0., 0.)
    assert raw is not None
    full = limit_tracking(path, .0007, min(MAX_CORRECTION, raw * .3 * 1.5), .0007, 20., .1)
    expected = min(full * (1. - math.exp(-.01 / .4)), .01 / 20. / 20.)
    self.assertGreater(result.correction, 0.)
    self.assertAlmostEqual(result.correction, expected, delta=1e-12)
    self.assertEqual(controller.update(replace(source, driver_override=True)).correction, 0.)
    self.assertEqual(controller.update(replace(source, lateral_active=False)).correction, 0.)


class TestVehicleClearance(unittest.TestCase):
  def test_required_unknown_body_preserves_nominal_and_clears_retained_state(self):
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions
    for body in (None, BodyDimensions(1.88, math.nan)):
      with self.subTest(body=body):
        controller = LaneCenteringController(body=body, body_required=True)
        controller._correction = .001
        controller._tracker.path = (np.array(XS), np.full(len(XS), .3))
        source = observation(base_curvature=-.006)
        result = controller.update(source)
        self.assertEqual((result.candidate_curvature, result.correction, result.reason), (-.006, 0., 'unqualified_body'))
        self.assertIsNone(controller._tracker.path)
        self.assertIsNone(controller._geometry_cache)
        controller._correction = .001
        controller._tracker.path = (np.array(XS), np.full(len(XS), .3))
        self.assertEqual(controller.guard_applied(source.model, -.006, -.005, -.006, 20., .1), -.006)
        self.assertEqual(controller._correction, 0.)
        self.assertIsNone(controller._tracker.path)

  def test_required_known_body_retains_prediction_and_withdraws_when_lost(self):
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions
    controller = LaneCenteringController(body=BodyDimensions(1.88, 4.855), body_required=True)
    m = single(edge=10.)
    m.roadEdges[0].y = [-10.] * len(XS)
    for frame in range(30):
      source = observation(m, model_sample_id=frame + 1, elapsed_seconds=.05,
                           measured_curvature=0., lateral_delay_s=.1)
      result = controller.update(source)
    self.assertGreater(result.correction, 0.)
    self.assertIsNotNone(controller._tracker.path)
    controller._body = None
    result = controller.update(replace(source, turn_signal_active=True))
    self.assertEqual((result.candidate_curvature, result.correction), (source.base_curvature, 0.))
    self.assertIsNone(controller._tracker.path)

  def test_final_command_guard_rejects_worsening_tracking_and_preserves_limits(self):
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions
    controller = LaneCenteringController(body=BodyDimensions(1.88, 4.855))
    m = single(edge=3.)
    controller._correction = .001
    result = controller.guard_applied(m, .006, .007, .006, 20., .1)
    self.assertEqual(result, .006)
    self.assertEqual(controller._correction, 0.)
    controller._tracker.path = (np.array(XS), np.full(len(XS), .3))
    self.assertEqual(controller.guard_applied(m, -.006, -.007, -.006, 20., .1), -.006)

  def test_commanded_curvature_is_checked_independently_of_model_position(self):
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions, limit_correction
    body = BodyDimensions(1.88, 4.855)
    m = single(line=-1.8, edge=3.)
    self.assertEqual(m.position.y[20], 0.)
    # Same perceived path, different actual commanded motion: adding rightward
    # steering to an already rightward command must not worsen edge intrusion.
    self.assertEqual(limit_correction(m, .006, .001, .006, 20., .1, body), 0.)
    self.assertEqual(limit_correction(m, .006, -.001, .006, 20., .1, body), -.001)

  def test_wide_clear_corridor_keeps_the_requested_contribution(self):
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions, limit_correction
    m = single(line=-1.8, edge=10.)
    m.roadEdges[0].y = [-10.] * len(XS)
    body = BodyDimensions(1.88, 4.855)
    for correction in (-.001, .001):
      self.assertEqual(limit_correction(m, 0., correction, 0., 20., .1, body), correction)

  def test_short_or_malformed_edge_does_not_gain_extrapolated_clearance(self):
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions, limit_correction
    for bad in ('short', 'nan', 'reversed', 'negative_std'):
      with self.subTest(bad=bad):
        m = single(edge=10.)
        if bad == 'short':
          m.roadEdges[1].x = XS[:5]
          m.roadEdges[1].y = [10.] * 5
        elif bad == 'nan':
          m.roadEdges[1].y = [math.nan] * len(XS)
        elif bad == 'reversed':
          m.roadEdges[1].x = list(reversed(XS))
        else:
          m.roadEdgeStds = [.1, -.1]
        self.assertEqual(limit_correction(m, 0., .001, 0., 20., .1, BodyDimensions(1.88, 4.855)), 0.)

  def test_body_guard_withdraws_extra_correction_without_changing_nominal_command(self):
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions
    controller = LaneCenteringController(body=BodyDimensions(1.88, 4.855))
    m = single(edge=10.)
    m.roadEdges[0].y = [-10.] * len(XS)
    for frame in range(30):
      source = observation(m, model_sample_id=frame + 1, elapsed_seconds=.05,
                           measured_curvature=0., lateral_delay_s=.1)
      result = controller.update(source)
    self.assertGreater(result.correction, 0.)
    refused = controller.update(replace(source, measured_curvature=None))
    self.assertEqual(refused.reason, 'clearance_limited')
    self.assertEqual(refused.correction, 0.)
    self.assertEqual(refused.candidate_curvature, source.base_curvature)
    self.assertEqual(controller.update(replace(source, driver_override=True)).correction, 0.)

  def test_dimensions_are_explicit_and_invalid_values_are_rejected(self):
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions, interface_dimensions
    self.assertIsNone(interface_dimensions(object(), object()))
    for width, length in ((True, 4.8), (1.8, math.nan), (0., 4.8), (1.8, 20.)):
      self.assertFalse(BodyDimensions(width, length).valid)
    for dimensions in ((1.88,), (1.88, 4.855, 0.), 'unknown', (1.88, math.nan)):
      interface = SimpleNamespace(get_lateral_body_dimensions=lambda cp, bounds=dimensions: bounds)
      self.assertIsNone(interface_dimensions(interface, object()))

  def test_height_envelope_rejects_close_edges_and_keeps_wide_observed_space(self):
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions, limit_correction
    body = BodyDimensions(1.88, 4.855, 1.495)
    for side in (0, 1):
      for distance, expected in ((1.8, 0.), (10., .001)):
        m = single(edge=10.)
        m.roadEdgeStds = [1., 1.]
        m.roadEdgeStds[side] = .1
        m.roadEdges[side].y = [distance * (-1 if side == 0 else 1)] * len(XS)
        contribution = .001 * (-1 if side == 0 else 1)
        self.assertEqual(abs(limit_correction(m, 0., contribution, 0., 20., .1, body)), expected)

  def test_height_envelope_requires_absolute_margin_on_the_same_left_edge(self):
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions, _center_motion, limit_correction
    m = single(edge=10.)
    x, y, _ = _center_motion(.006, .006, 20., .1)
    m.roadEdges[0].y = (np.interp(XS, np.r_[0., x], np.r_[0., y]) - 1.8).tolist()
    m.roadEdgeStds = [0., 1.]
    self.assertEqual(limit_correction(m, .006, -.001, .006, 20., .1, BodyDimensions(1.88, 4.855, 1.495)), 0.)

  def test_height_clearance_transitions_preserve_native_curvature_rate_and_nominal(self):
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions
    controller = LaneCenteringController(body=BodyDimensions(1.88, 4.855, 1.495), body_required=True)
    previous = 0.
    nonzero = 0
    for frame in range(90):
      m = model(left=-1.2, right=2.4)
      m.init('roadEdges', 2)
      for edge, side in zip(m.roadEdges, (-1., 1.), strict=True):
        edge.x, edge.y = XS, [10. * side] * len(XS)
      m.roadEdgeStds = [.1, .1]
      if frame >= 20:
        m.laneLineProbs = [0., .9, .1, 0.]
      if 40 <= frame < 60:
        m.roadEdges[1].y = [1.8] * len(XS)
      source = observation(m, model_sample_id=frame + 1, base_curvature=0., measured_curvature=0., lateral_delay_s=.1)
      result = controller.update(source)
      self.assertIsNotNone(result.candidate_curvature)
      proposed, _ = clip_curvature(20., previous, result.candidate_curvature, 0.)
      nominal, _ = clip_curvature(20., previous, 0., 0.)
      applied = controller.guard_applied(m, nominal, proposed, 0., 20., .1)
      self.assertLessEqual(abs(applied - previous), 5. / 20. ** 2 * .01 + 1e-12)
      if 40 <= frame < 60:
        self.assertEqual((result.correction, applied), (0., nominal))
      elif frame >= 60:
        nonzero += applied != nominal
      previous = applied
    self.assertGreater(nonzero, 0)
    controller._body = None
    refused = controller.update(replace(source, model_sample_id=100))
    self.assertEqual((refused.reason, refused.correction, refused.candidate_curvature), ('unqualified_body', 0., 0.))
    self.assertIsNone(controller._tracker.path)

  def test_height_envelope_checks_the_edge_between_rectangle_corners(self):
    from openpilot.starpilot.lateral.lane_clearance import _interval_edge_margin
    bounds = np.array([0.]), np.array([10.]), np.array([2.])
    margin = _interval_edge_margin(bounds, np.array([0., 4., 5., 6., 10.]), np.array([10., 10., 1., 10., 10.]), 1)
    self.assertLess(margin[0], 0.)

  def test_height_envelope_contains_unknown_camera_reference_and_initial_roll(self):
    from itertools import product
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions, _center_motion, _interval_body_bounds
    body = BodyDimensions(1.88, 4.855, 1.495)
    bounds = _interval_body_bounds(.015, -.003, 20., .2, body)
    x, y, heading = _center_motion(.015, -.003, 20., .2)
    poses = np.column_stack((np.r_[0., x], np.r_[0., y], np.r_[0., heading]))
    corners = list(product((-body.length / 2, body.length / 2), (-body.width / 2, body.width / 2), (0., body.height)))
    combinations = np.asarray(list(product(corners, corners, corners)))
    point, reference, camera = combinations[:, 0], combinations[:, 1], combinations[:, 2]
    for index in range(16):
      for fraction in (.25, .5, .75):
        tx, ty, angle = poses[index] * (1 - fraction) + poses[index + 1] * fraction
        relative = point - reference
        px = tx + reference[:, 0] - camera[:, 0] + np.cos(angle) * relative[:, 0] - np.sin(angle) * relative[:, 1]
        py = ty + reference[:, 1] - camera[:, 1] + np.sin(angle) * relative[:, 0] + np.cos(angle) * relative[:, 1]
        pz = point[:, 2] - camera[:, 2]
        self.assertGreaterEqual(float(np.min(px)), bounds[0][index] - 1e-12)
        self.assertLessEqual(float(np.max(px)), bounds[1][index] + 1e-12)
        for roll in (-math.pi, -.7, 0., math.pi / 2, math.pi):
          projected = py * math.cos(roll) - pz * math.sin(roll)
          self.assertLessEqual(float(np.max(np.abs(projected))), bounds[2][index] + 1e-12)

  def test_height_envelope_refuses_short_or_invalid_observation_and_bounds(self):
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions, limit_correction
    for bad in ('short', 'nonfinite', 'duplicate', 'negative_std', 'nan_std'):
      m = single(edge=10.)
      m.roadEdges[0].y = [-10.] * len(XS)
      if bad == 'short':
        m.roadEdges[1].x, m.roadEdges[1].y = XS[:5], [10.] * 5
      elif bad == 'nonfinite':
        m.roadEdges[1].y = [math.nan] * len(XS)
      elif bad == 'duplicate':
        m.roadEdges[1].x = [0.] * len(XS)
      else:
        m.roadEdgeStds = [.1, -.1 if bad == 'negative_std' else math.nan]
      self.assertEqual(limit_correction(m, 0., .001, 0., 20., .1, BodyDimensions(1.88, 4.855, 1.495)), 0.)
    for height in (True, 0., math.nan, math.inf, 4.):
      self.assertFalse(BodyDimensions(1.88, 4.855, height).valid)



class TestCamryHighwayCentering(unittest.TestCase):
  def test_small_centering_correction_is_damped_at_speed(self):
    source = observation(model(left=-1.67, right=1.93), base_curvature=0., measured_curvature=0.,
                         speed_mps=26., lateral_delay_s=.32)
    baseline = TestCurvePositionFeedback.run_fresh(LaneCenteringController(), source, 300, following=False)
    damped = TestCurvePositionFeedback.run_fresh(LaneCenteringController(damp_centered_highway=True), source, 300, following=False)
    self.assertGreater(baseline.correction, 0.)
    self.assertAlmostEqual(damped.correction / baseline.correction, .25, places=4)

  def test_full_correction_remains_at_lower_speed_or_with_more_displacement(self):
    for speed, left, right in ((17., -1.67, 1.93), (26., -1.40, 2.20)):
      with self.subTest(speed=speed):
        source = observation(model(left=left, right=right), base_curvature=0., measured_curvature=0.,
                             speed_mps=speed, lateral_delay_s=.32)
        baseline = TestCurvePositionFeedback.run_fresh(LaneCenteringController(), source, 300, following=False)
        damped = TestCurvePositionFeedback.run_fresh(LaneCenteringController(damp_centered_highway=True), source, 300, following=False)
        self.assertGreater(baseline.correction, 0.)
        self.assertEqual(damped, baseline)

  def test_sustained_position_feedback_stays_active(self):
    source = observation(model(left=-1.58, right=2.02), base_curvature=0., measured_curvature=0.,
                         speed_mps=26., lateral_delay_s=.32)
    baseline = LaneCenteringController()
    damped = LaneCenteringController(damp_centered_highway=True)
    for controller in (baseline, damped):
      TestCurvePositionFeedback.run_fresh(controller, source, 300, following=False)
    self.assertGreater(baseline._position_trim, 0.)
    self.assertEqual(damped._position_trim, baseline._position_trim)


class TestUniversalCurbGuard(unittest.TestCase):
  def test_single_line_vetoes_push_toward_close_curb_even_with_higher_edge_std(self):
    # Reproduces 44 mph curbed suburban left curve: left line visible, right curb at 1.95 m (std=0.45 m).
    controller = LaneCenteringController()  # body=None (universal all-car guard)
    for tick in range(15):
      m = single(missing_right=True, line=-1.35, edge=1.95)
      m.roadEdgeStds = [0.60, 0.45]
      res = controller.update(observation(
        m.as_reader(), base_curvature=-0.0015, measured_curvature=-0.0012,
        speed_mps=19.7, lateral_delay_s=0.38,
        model_sample_id=1_000_000_000 + tick * 50_000_000, elapsed_seconds=0.05,
      ))
    self.assertEqual(res.correction, 0.0)
    self.assertEqual(res.candidate_curvature, -0.0015)

  def test_single_line_still_protects_when_encroaching_visible_line(self):
    # If car drifts within 1.15 m of the visible left line, escape hatch allows pushing away from it.
    controller = LaneCenteringController()
    for tick in range(15):
      m = single(missing_right=True, line=-1.05, edge=2.20)
      m.roadEdgeStds = [0.60, 0.45]
      res = controller.update(observation(
        m.as_reader(), base_curvature=0.0, measured_curvature=0.0,
        speed_mps=19.7, lateral_delay_s=0.38,
        model_sample_id=1_000_000_000 + tick * 50_000_000, elapsed_seconds=0.05,
      ))
    self.assertGreater(res.correction, 0.0)

  def test_both_lines_tapers_outward_curve_fight_near_road_edge(self):
    # Right curve (+0.0016/m) with nearby left edge (-2.8 m, std=0.5 m) and no inside encroachment:
    # do not fight curve entry outward toward the close edge.
    controller = LaneCenteringController()
    for tick in range(25):
      m = model(left=-1.75, right=1.35)
      m.init('roadEdges', 2)
      m.roadEdgeStds = [0.50, 0.50]
      for edge, y in zip(m.roadEdges, (-2.8, 5.5), strict=True):
        edge.x = XS
        edge.y = [y] * len(XS)
      res = controller.update(observation(
        m.as_reader(), base_curvature=0.0016, measured_curvature=0.0014,
        speed_mps=19.8, lateral_delay_s=0.38,
        model_sample_id=1_000_000_000 + tick * 50_000_000, elapsed_seconds=0.05,
      ))
    self.assertEqual(res.correction, 0.0)

  def test_both_lines_fights_inside_corner_cutting_with_clear_outside_room(self):
    # Reproduces Drive 16 seg 6 left curve (-1.74/km) where car cuts inside left line (-0.95 m)
    # while both painted lines are visible and outside edge has clear room (2.60-3.20 m):
    # Lane Centering MUST push outward back toward lane center instead of allowing corner cutting.
    for right_edge in (3.20, 2.60):
      with self.subTest(right_edge=right_edge):
        controller = LaneCenteringController()
        for tick in range(25):
          m = model(left=-0.95, right=1.80)
          m.init('roadEdges', 2)
          m.roadEdgeStds = [0.75, 0.65]
          for edge, y in zip(m.roadEdges, (-4.2, right_edge), strict=True):
            edge.x = XS
            edge.y = [y] * len(XS)
          res = controller.update(observation(
            m.as_reader(), base_curvature=-0.0017, measured_curvature=-0.0015,
            speed_mps=18.5, lateral_delay_s=0.42,
            model_sample_id=1_000_000_000 + tick * 50_000_000, elapsed_seconds=0.05,
          ))
        self.assertGreater(res.correction, 0.0)

  def test_single_line_sharp_curve_never_pushes_outward_into_curb(self):
    # Reproduces 31 mph sharp left curve (-4.8/km) where car hugs inside left line (-0.86 m)
    # with an unlined right curb (2.3 m, std=0.62 m): must never push outward toward curb.
    controller = LaneCenteringController()
    for tick in range(15):
      m = single(missing_right=True, line=-0.86, edge=2.30)
      m.roadEdgeStds = [0.95, 0.62]
      res = controller.update(observation(
        m.as_reader(), base_curvature=-0.0048, measured_curvature=-0.0032,
        speed_mps=14.1, lateral_delay_s=0.38,
        model_sample_id=1_000_000_000 + tick * 50_000_000, elapsed_seconds=0.05,
      ))
    self.assertEqual(res.correction, 0.0)

  def test_gm_t1xx_body_dimensions_provided(self):
    from opendbc.car.gm.interface import CarInterface
    from opendbc.car.gm.values import GM_NEXTEER_T1XX_CARS
    from openpilot.starpilot.lateral.lane_clearance import interface_dimensions
    for fp in GM_NEXTEER_T1XX_CARS:
      cp = SimpleNamespace(carFingerprint=fp)
      body = interface_dimensions(CarInterface, cp)
      self.assertIsNotNone(body, str(fp))
      assert body is not None
      self.assertAlmostEqual(body.width, 2.063)
      self.assertTrue(body.valid, str(fp))
    self.assertIsNone(interface_dimensions(CarInterface, SimpleNamespace(carFingerprint="UNKNOWN_GM")))

  def test_universal_highway_center_damping_scales_proportionally_and_preserves_trim(self):
    source = observation(model(left=-1.67, right=1.93), base_curvature=0., measured_curvature=0.,
                         speed_mps=26., lateral_delay_s=.32)
    baseline = TestCurvePositionFeedback.run_fresh(LaneCenteringController(), source, 300, following=False)
    universal = TestCurvePositionFeedback.run_fresh(LaneCenteringController(highway_center_damping=0.45), source, 300, following=False)
    self.assertGreater(baseline.correction, 0.)
    self.assertAlmostEqual(universal.correction / baseline.correction, 0.55, places=4)

  def test_highway_center_damping_releases_at_22cm_and_in_freeway_curves(self):
    # At 23 cm straight displacement, damping has released to full 100% authority
    drift_src = observation(model(left=-1.57, right=2.03), base_curvature=0., measured_curvature=0.,
                            speed_mps=29., lateral_delay_s=.42)
    drift_base = TestCurvePositionFeedback.run_fresh(LaneCenteringController(), drift_src, 150, following=False)
    drift_hwy = TestCurvePositionFeedback.run_fresh(LaneCenteringController(highway_center_damping=0.45), drift_src, 150, following=False)
    self.assertGreater(drift_base.correction, 0.)
    self.assertAlmostEqual(drift_hwy.correction / drift_base.correction, 1.0, places=4)

    # In a 65 mph freeway curve (base=-0.0010), 15 cm inside-corner offset gets full 100% outward authority
    curve_src = observation(model(left=-1.65, right=1.95), base_curvature=-0.0010, measured_curvature=-0.0010,
                            speed_mps=29., lateral_delay_s=.42)
    curve_base = TestCurvePositionFeedback.run_fresh(LaneCenteringController(), curve_src, 150, following=False)
    curve_hwy = TestCurvePositionFeedback.run_fresh(LaneCenteringController(highway_center_damping=0.45), curve_src, 150, following=False)
    self.assertGreater(curve_base.correction, 0.)
    self.assertAlmostEqual(curve_hwy.correction / curve_base.correction, 1.0, places=4)

  def test_pingpong_damper_stays_active_with_highway_center_damping_at_suburban_speeds(self):
    # Route 26 Seg 9 regression: 32 mph (14.5 m/s) 0.25 Hz straight weave must engage the
    # reversal-gated ping-pong damper even when highway_center_damping=0.45 is enabled on Ford angle cars.
    ctrl = LaneCenteringController(highway_center_damping=0.45)
    for step in range(1600):  # 16 s @ 100 Hz (4 full cycles @ 0.25 Hz)
      t = step * 0.01
      off = 0.12 + 0.12 * math.sin(2.0 * math.pi * 0.25 * t)
      base_k = 0.0006 * math.sin(2.0 * math.pi * 0.25 * t)
      obs = observation(
        model(left=-1.80 + off, right=1.80 + off),
        model_sample_id=step // 5,
        base_curvature=base_k,
        measured_curvature=base_k,
        speed_mps=14.5,
        lateral_delay_s=0.40,
      )
      ctrl.update(obs)
    self.assertGreater(ctrl._pingpong_intensity, 0.70)

  def test_single_line_curve_escapes_prevent_line_crossing_and_preserve_sharp_curb_veto(self):
    # 1. Route 27 Seg 34: 39 mph right bend (+1.4/km), car drifting over left yellow line (-0.95 m)
    #    with clear right edge (+2.27 m, std=0.25 m). Rightward correction HELPS the curve (inward) -> MUST apply!
    ctrl_in = LaneCenteringController()
    for tick in range(15):
      m = single(missing_right=True, line=-0.95, edge=2.27)
      m.roadEdgeStds = [0.60, 0.25]
      res_in = ctrl_in.update(observation(
        m.as_reader(), base_curvature=0.0014, measured_curvature=0.0012,
        speed_mps=17.5, lateral_delay_s=0.38,
        model_sample_id=1_000_000_000 + tick * 50_000_000, elapsed_seconds=0.05,
      ))
    self.assertGreater(res_in.correction, 0.0)

    # 2. Route 27 Seg 38: 37 mph left bend (-3.0/km), car cutting inside left yellow line (-0.91 m)
    #    with high-confidence clear right edge (+2.15 m, std=0.22 m -> 1.93 m margin >= 1.75 m) -> MUST apply!
    ctrl_out = LaneCenteringController()
    for tick in range(15):
      m = single(missing_right=True, line=-0.91, edge=2.15)
      m.roadEdgeStds = [0.60, 0.22]
      res_out = ctrl_out.update(observation(
        m.as_reader(), base_curvature=-0.0030, measured_curvature=-0.0026,
        speed_mps=16.5, lateral_delay_s=0.38,
        model_sample_id=1_000_000_000 + tick * 50_000_000, elapsed_seconds=0.05,
      ))
    self.assertGreater(res_out.correction, 0.0)

  def test_pingpong_damper_survives_brief_single_line_flickers_at_40mph(self):
    # Route 27 Seg 45: 40 mph (17.9 m/s) 0.24 Hz ping-pong where worn/dashed right line drops out
    # for 0.6 s every 2.0 s (~30% single-line frames). Damper must hold reversals and ramp above 0.60!
    ctrl = LaneCenteringController(highway_center_damping=0.45)
    for step in range(1600):  # 16 s @ 100 Hz
      t = step * 0.01
      off = 0.14 * math.sin(2.0 * math.pi * 0.24 * t)
      base_k = 0.0005 * math.sin(2.0 * math.pi * 0.24 * t)
      m = model(left=-1.80 + off, right=1.80 + off)
      if (t % 2.0) < 0.6:
        m.laneLineProbs = [0.0, 0.90, 0.20, 0.0]
        m.init('roadEdges', 2)
        for edge, y in zip(m.roadEdges, (-4.5, 3.0), strict=True):
          edge.x = XS
          edge.y = [y] * len(XS)
        m.roadEdgeStds = [0.15, 0.15]
      obs = observation(
        m, model_sample_id=step // 5,
        base_curvature=base_k, measured_curvature=base_k,
        speed_mps=17.9, lateral_delay_s=0.40,
      )
      ctrl.update(obs)
    self.assertGreater(ctrl._pingpong_intensity, 0.60)

  def test_missing_lane_lines_road_edge_side_hold_lhd_rhd_and_safety_vetoes(self):
    def make_edges_model(*, left_e, right_e, probs=(0.0, 0.9, 0.9, 0.0), edge_stds=(0.25, 0.25)):
      m = model(left=-1.8, right=1.8)
      m.laneLineProbs = list(probs)
      m.init('roadEdges', 2)
      for edge, y in zip(m.roadEdges, (left_e, right_e), strict=True):
        edge.x = XS
        edge.y = [y] * len(XS)
      m.roadEdgeStds = list(edge_stds)
      return m

    # 1. LHD (right road edge at +1.85 m) AND RHD / multi-lane left lane (left road edge at -1.85 m):
    #    memorize side while markings visible, gently nudge back to memorized side when markings vanish!
    for side, near_l, near_r, drift_l, drift_r, exp_sign in (
      ("LHD_right", -5.2, 1.85, -4.6, 2.50, +1.0),
      ("RHD_left", -1.85, 5.2, -2.50, 4.6, -1.0),
    ):
      with self.subTest(side=side):
        ctrl = LaneCenteringController()
        for tick in range(20):
          m_vis = make_edges_model(left_e=near_l, right_e=near_r)
          ctrl.update(observation(m_vis, base_curvature=0.0, measured_curvature=0.0,
                                  speed_mps=17.0, model_sample_id=tick + 1, elapsed_seconds=0.05))
        # Markings disappear and car drifts toward center of road
        res_drift = None
        for tick in range(20, 40):
          m_miss = make_edges_model(left_e=drift_l, right_e=drift_r, probs=(0.0, 0.05, 0.05, 0.0))
          res_drift = ctrl.update(observation(m_miss, base_curvature=0.0, measured_curvature=0.0,
                                              speed_mps=17.0, model_sample_id=tick + 1, elapsed_seconds=0.05))
        from openpilot.starpilot.lateral.lane_centering import EDGE_HOLD_MAX_CORRECTION
        assert res_drift is not None
        self.assertEqual(res_drift.reason, "qualified")
        self.assertGreater(exp_sign * res_drift.correction, 0.00005)
        self.assertLessEqual(abs(res_drift.correction), EDGE_HOLD_MAX_CORRECTION + 1e-9)

        # Turn signal clears edge memory immediately (driver intentionally changing lane / turning)
        res_sig = ctrl.update(observation(
          make_edges_model(left_e=drift_l, right_e=drift_r, probs=(0.0, 0.05, 0.05, 0.0)),
          base_curvature=0.0, measured_curvature=0.0, speed_mps=17.0,
          turn_signal_active=True, model_sample_id=41, elapsed_seconds=0.05,
        ))
        self.assertEqual(res_sig.reason, "signal_release")
        self.assertIsNone(ctrl._edge_side)

    # 2. Unmarked 2-lane road cold acquisition: holds steady side after 1.5 s, rejects narrow < 4.6 m roads & jumps
    ctrl_unm = LaneCenteringController()
    for tick in range(40):  # 2.0 s steady on right side of 7.0 m unmarked road
      m_u = make_edges_model(left_e=-5.2, right_e=1.85, probs=(0.0, 0.05, 0.05, 0.0))
      ctrl_unm.update(observation(m_u, base_curvature=0.0, measured_curvature=0.0,
                                  speed_mps=16.0, model_sample_id=tick + 1, elapsed_seconds=0.05))
    self.assertEqual(ctrl_unm._edge_side, 1)
    # Sudden 1.6 m road-edge jump (intersection/driveway) clears memory cleanly!
    m_jump = make_edges_model(left_e=-5.2, right_e=3.50, probs=(0.0, 0.05, 0.05, 0.0))
    res_jump = ctrl_unm.update(observation(m_jump, base_curvature=0.0, measured_curvature=0.0,
                                           speed_mps=16.0, model_sample_id=41, elapsed_seconds=0.05))
    self.assertEqual(res_jump.reason, "unqualified_model")
    self.assertIsNone(ctrl_unm._edge_side)

    # Narrow 3.8 m single-track road never acquires road-edge side-hold
    ctrl_nar = LaneCenteringController()
    for tick in range(50):
      m_n = make_edges_model(left_e=-2.0, right_e=1.80, probs=(0.0, 0.05, 0.05, 0.0))
      ctrl_nar.update(observation(m_n, base_curvature=0.0, measured_curvature=0.0,
                                  speed_mps=15.0, model_sample_id=tick + 1, elapsed_seconds=0.05))
    self.assertIsNone(ctrl_nar._edge_side)

  def test_high_confidence_narrow_lane_centers_with_zero_offset_and_rejects_noisy_narrow(self):
    # Route 29 Seg 18 & Seg 20 regression: high-confidence narrow lane (w=2.31 m, std<=0.25)
    # must stay qualified and center cleanly with zero offset instead of dropping to unqualified_model!
    m_nar = model(left=-1.01, right=1.30, prob=0.90, std=0.08)
    ctrl_0 = LaneCenteringController()
    ctrl_off = LaneCenteringController()
    for tick in range(25):
      r0 = ctrl_0.update(observation(m_nar, base_curvature=0.0014, measured_curvature=0.0014,
                                     speed_mps=17.0, model_sample_id=tick + 1, elapsed_seconds=0.05))
      roff = ctrl_off.update(observation(m_nar, base_curvature=0.0014, measured_curvature=0.0014,
                                         speed_mps=17.0, model_sample_id=tick + 1, elapsed_seconds=0.05,
                                         settings=LaneCenteringSettings(True, offset_m=-0.25, e2e_authority=0.0)))
    self.assertEqual(r0.reason, "qualified")
    self.assertGreater(r0.correction, 0.0)
    self.assertAlmostEqual(roff.correction, r0.correction, places=9)
    self.assertIsNone(ctrl_0._tracker.width)  # narrow lane never shrinks cached single-line width

    # Noisy narrow lane (std=0.28 > 0.25) or ultra-narrow (<2.15 m) still refused cleanly
    self.assertIsNone(raw_correction(model(left=-1.01, right=1.30, prob=0.90, std=0.28), 17.0, 0.0, 0.0))
    self.assertIsNone(raw_correction(model(left=-0.95, right=1.00, prob=0.95, std=0.05), 17.0, 0.0, 0.0))

    # Route 29 Seg 7: single-line gentle left bend (-1.4/km) with ly=-1.04 and re=+2.38 (std=0.47, margin=1.91 m >= 1.75 m)
    ctrl_s7 = LaneCenteringController()
    for tick in range(15):
      ms7 = single(missing_right=True, line=-1.04, edge=2.38)
      ms7.roadEdgeStds = [0.60, 0.47]
      rs7 = ctrl_s7.update(observation(
        ms7.as_reader(), base_curvature=-0.0014, measured_curvature=-0.0012,
        speed_mps=14.0, lateral_delay_s=0.38,
        model_sample_id=1_000_000_000 + tick * 50_000_000, elapsed_seconds=0.05,
      ))
    self.assertGreater(rs7.correction, 0.0)

  def test_single_line_continuous_pingpong_engages_damper_while_drift_and_curves_stay_zero(self):
    # Route 2a Seg 5/6/7/8 regression: 94-99% single-line straight 0.20 Hz ping-pong must engage
    # the reversal-gated damper (hunt > 0.70), while one-sided single-line drift and curves stay 0.0!
    ctrl_pp = LaneCenteringController(highway_center_damping=0.45)
    for step in range(1600):  # 16 s @ 100 Hz
      t = step * 0.01
      off = 0.14 * math.sin(2.0 * math.pi * 0.20 * t)
      base_k = 0.00045 * math.sin(2.0 * math.pi * 0.20 * t)
      m = single(missing_right=False, line=-1.80 + off, edge=4.5)
      obs = observation(
        m.as_reader(), model_sample_id=step // 5,
        base_curvature=base_k, measured_curvature=base_k,
        speed_mps=17.5, lateral_delay_s=0.40,
      )
      ctrl_pp.update(obs)
    self.assertGreater(ctrl_pp._pingpong_intensity, 0.70)

    # Steady one-sided drift on a single-line road (0 reversals) -> hunt stays strictly 0.0
    ctrl_drift = LaneCenteringController(highway_center_damping=0.45)
    for step in range(400):
      m = single(missing_right=False, line=-1.55, edge=4.5)
      obs = observation(
        m.as_reader(), model_sample_id=step // 5,
        base_curvature=0.0001, measured_curvature=0.0001,
        speed_mps=17.5, lateral_delay_s=0.40,
      )
      ctrl_drift.update(obs)
    self.assertEqual(ctrl_drift._pingpong_intensity, 0.0)

    # Real single-line curve (base = 0.0018 /m) -> hunt stays strictly 0.0
    ctrl_crv = LaneCenteringController(highway_center_damping=0.45)
    for step in range(400):
      t = step * 0.01
      m = single(missing_right=False, line=-1.80 + 0.14 * math.sin(2.0 * math.pi * 0.20 * t), edge=4.5)
      obs = observation(
        m.as_reader(), model_sample_id=step // 5,
        base_curvature=0.0018, measured_curvature=0.0018,
        speed_mps=17.5, lateral_delay_s=0.40,
      )
      ctrl_crv.update(obs)
    self.assertEqual(ctrl_crv._pingpong_intensity, 0.0)

  def test_closing_velocity_pd_damping_stops_overshoot_and_preserves_drift_and_curves(self):
    from openpilot.starpilot.lateral.lane_centering import _closing_velocity_scale, _path_heading_slope

    xs = np.asarray(XS, dtype=float)
    # 1. Curvature-invariant tangent slope: constant offset OR pure parabola y = y0 + 0.5*k*x^2 yields exact 0.0!
    s1 = _path_heading_slope((xs, np.full_like(xs, 0.18)), 0.5, 18.0)
    s2 = _path_heading_slope((xs, 0.18 + 0.5 * 0.004 * xs * xs), 0.0, 20.0)
    s3 = _path_heading_slope((xs, 0.18 + 0.5 * 0.004 * xs * xs), 0.5, 18.0)
    assert s1 is not None and s2 is not None and s3 is not None
    self.assertAlmostEqual(s1, 0.0, places=9)
    self.assertAlmostEqual(s2, 0.0, places=9)
    self.assertAlmostEqual(s3, 0.0, delta=2e-4)
    # Actively returning toward center (y0 = +0.18 m, slope = -0.018 rad -> closing at 0.32 m/s @ 18 m/s)
    slope_ret = _path_heading_slope((xs, 0.18 - 0.018 * xs + 0.5 * 0.003 * xs * xs), 0.5, 18.0)
    assert slope_ret is not None
    self.assertAlmostEqual(slope_ret, -0.018, delta=2e-4)
    self.assertEqual(_closing_velocity_scale(0.18, slope_ret, 18.0, 0.45), 0.0)
    # Drifting away (y0 = +0.18 m, slope = +0.018 rad) -> full 1.0 authority
    self.assertEqual(_closing_velocity_scale(0.18, +0.018, 18.0, 0.45), 1.0)
    # Parallel steady drift (slope = 0.0) -> full 1.0 authority
    self.assertEqual(_closing_velocity_scale(0.18, 0.0, 18.0, 0.45), 1.0)

    # 2. Live controller: build position trim on steady +0.25 m offset, then:
    #    (a) gentle closing angle (-0.005 rad, remaining_frac ~ 0.44 < 0.50): steady trim pauses
    #        (neither winds up further nor bleeds away road-crown/E2E bias) while proportional push drops.
    #    (b) steep closing angle (-0.020 rad, remaining_frac = 0.0): correction collapses sharply
    #        before crossing center.
    ctrl = LaneCenteringController(highway_center_damping=0.45, center_damping_min_speed=13.5)
    m_steady = model(left=-1.55, right=2.05)  # center = +0.25 m
    src_steady = observation(m_steady, base_curvature=0.0, measured_curvature=0.0, speed_mps=17.5, lateral_delay_s=0.45)
    res_steady = TestCurvePositionFeedback.run_fresh(ctrl, src_steady, 350, following=False)
    trim_before = ctrl._position_trim
    self.assertGreater(res_steady.correction, 0.0001)
    self.assertGreater(trim_before, 0.02)

    m_gentle = model(left=-1.55, right=2.05)
    for idx, shift in ((1, -1.80), (2, +1.80)):
      m_gentle.laneLines[idx].y = (0.25 - 0.005 * xs + shift).tolist()
    m_gentle.position.y = (-0.005 * xs).tolist()
    src_gentle = observation(m_gentle, base_curvature=0.0, measured_curvature=0.0, speed_mps=17.5, lateral_delay_s=0.45)
    res_gentle = TestCurvePositionFeedback.run_fresh(ctrl, src_gentle, 40, following=False)
    self.assertGreater(ctrl._position_trim, trim_before * 0.90)
    self.assertLessEqual(ctrl._position_trim, trim_before)
    self.assertLess(res_gentle.correction, res_steady.correction * 0.95)

    m_ret = model(left=-1.55, right=2.05)
    for idx, shift in ((1, -1.80), (2, +1.80)):
      m_ret.laneLines[idx].y = (0.25 - 0.020 * xs + shift).tolist()
    m_ret.position.y = (-0.020 * xs).tolist()
    src_ret = observation(m_ret, base_curvature=0.0, measured_curvature=0.0, speed_mps=17.5, lateral_delay_s=0.45)
    res_ret = TestCurvePositionFeedback.run_fresh(ctrl, src_ret, 40, following=False)
    self.assertLess(res_ret.correction, res_steady.correction * 0.25)

    # 3. Suburban centered damping (center_damping_min_speed=13.5) calms 38 mph (17 m/s) straights
    #    while default Camry threshold (18.0 m/s) stays untouched at 17 m/s.
    src_38 = observation(model(left=-1.67, right=1.93), base_curvature=0.0, measured_curvature=0.0,
                         speed_mps=17.0, lateral_delay_s=0.45)
    base_38 = TestCurvePositionFeedback.run_fresh(LaneCenteringController(), src_38, 300, following=False)
    ford_38 = TestCurvePositionFeedback.run_fresh(
      LaneCenteringController(highway_center_damping=0.45, center_damping_min_speed=13.5), src_38, 300, following=False,
    )
    self.assertAlmostEqual(ford_38.correction / base_38.correction, 0.55, places=3)

    # 4. Single-line anti-reinforcement calms redundant same-sign suburban straight push
    m_sl = single(missing_right=True, line=-1.55, edge=4.5)  # single left line -> center = +0.15 m
    src_sl_same = observation(m_sl.as_reader(), base_curvature=0.0004, measured_curvature=0.0004,
                              speed_mps=16.5, lateral_delay_s=0.45)
    src_sl_zero = observation(m_sl.as_reader(), base_curvature=0.0, measured_curvature=0.0,
                              speed_mps=16.5, lateral_delay_s=0.45)
    r_same = TestCurvePositionFeedback.run_fresh(LaneCenteringController(), src_sl_same, 200, following=False)
    r_zero = TestCurvePositionFeedback.run_fresh(LaneCenteringController(), src_sl_zero, 200, following=False)
    self.assertGreater(r_zero.correction, 0.0)
    self.assertLess(r_same.correction, r_zero.correction * 0.60)

  def test_freeway_crown_trim_acquires_and_survives_recovery_damping(self):
    # Route 2b Seg 18/27 regression: 69 mph (30.8 m/s) banked right sweeper (+1.0 /km) with
    # ~0.18 m/s^2 steady road-crown bias (+0.00019 /m) and car sitting 20 cm right of center:
    # (1) _position_trim must acquire (not be paralyzed by 0.10 m/s^2 tracking threshold), and
    # (2) damp_recovery output scaling must not wipe _position_trim while still displaced right.
    ctrl = LaneCenteringController(highway_center_damping=0.45, center_damping_min_speed=13.5)
    x = np.asarray(XS)
    m = model(std=0.05)
    center = 0.5 * 0.0010 * x ** 2 - 0.20
    for idx, shift in ((1, -1.80), (2, +1.80)):
      m.laneLines[idx].y = (center + shift).tolist()
    m.position.y = (0.5 * 0.0010 * x ** 2).tolist()
    src = observation(
      m, base_curvature=0.0010, measured_curvature=0.00118, speed_mps=30.8, lateral_delay_s=0.40,
      settings=LaneCenteringSettings(True, 0.0, 0.35, True, 1.35),
    )
    res = TestCurvePositionFeedback.run_fresh(ctrl, src, 300, following=False)
    self.assertLess(ctrl._position_trim, -0.05)
    self.assertLess(res.correction, -0.00008)
    trim_built = ctrl._position_trim

    # Mild partial recovery (damp_recovery scales output down, but undamped tracking still approves):
    # _position_trim must be preserved instead of amputated to ~0.
    m_rec = model(std=0.05)
    center_rec = 0.5 * 0.0010 * x ** 2 + 0.002 * x - 0.16
    for idx, shift in ((1, -1.80), (2, +1.80)):
      m_rec.laneLines[idx].y = (center_rec + shift).tolist()
    m_rec.position.y = (0.5 * 0.0010 * x ** 2).tolist()
    src_rec = observation(
      m_rec, base_curvature=0.0010, measured_curvature=0.0010, speed_mps=30.8, lateral_delay_s=0.40,
      settings=LaneCenteringSettings(True, 0.0, 0.35, True, 1.35),
    )
    TestCurvePositionFeedback.run_fresh(ctrl, src_rec, 10, following=False)
    self.assertLess(ctrl._position_trim, trim_built * 0.50)

  def test_route2d_exit_ramp_flare_highway_encroachment_and_single_line_curb_overdrive(self):
    from openpilot.starpilot.lateral.lane_tracking import SingleLineTracker

    # 1. Exit-ramp width flare (Route 2d Seg 25): normal 3.6 m lane widens to 4.65 m at an exit gore
    #    just before the right line drops out. Cached width MUST NOT be poisoned to 4.65 m (spacing=2.33 m).
    tracker = SingleLineTracker()
    for i in range(6):
      tracker.target(model(left=-1.80, right=1.80), i + 1, 29.0, 0.05, 0.0)
    assert tracker.width is not None
    self.assertAlmostEqual(tracker.width, 3.60, places=2)
    for i in range(6, 10):
      tracker.target(model(left=-1.95, right=2.70), i + 1, 29.0, 0.05, 0.0)
    assert tracker.width is not None
    self.assertAlmostEqual(tracker.width, 3.60, places=2)
    m_drop = single(missing_right=True, line=-2.10, edge=5.0)
    tracker.target(m_drop, 11, 29.0, 0.05, 0.0)
    assert tracker.spacing is not None
    self.assertLessEqual(tracker.spacing, 1.85)

    # 2. Highway painted-line encroachment barrier (Route 2d Seg 19/21/22/32/34):
    #    At 66 mph with e2e_authority=0.35 and crisp right line at 1.15 m (left at -2.45 m),
    #    pulls decisively LEFT compared to unboosted raw, while e2e_authority=1.0 still stays 0.0
    #    and centered highway straight stays 0.0.
    m_enc = model(left=-2.45, right=1.15, path=0.0, prob=0.92, std=0.08)
    raw_enc = raw_correction(m_enc, 29.5, 0.0, 0.35)
    assert raw_enc is not None
    res_enc = settled(
      LaneCenteringController(highway_center_damping=0.45),
      observation(m_enc, base_curvature=0.0, speed_mps=29.5,
                  settings=LaneCenteringSettings(True, 0.0, 0.35, True, 1.35)),
    )
    self.assertLess(res_enc.correction, raw_enc * 0.30 * 1.35 * 1.40)
    res_break = settled(
      LaneCenteringController(highway_center_damping=0.45),
      observation(m_enc, base_curvature=0.0, speed_mps=29.5,
                  settings=LaneCenteringSettings(True, 0.0, 1.0, True, 1.35)),
    )
    self.assertAlmostEqual(res_break.correction, 0.0, places=10)
    res_ctr = settled(
      LaneCenteringController(highway_center_damping=0.45),
      observation(model(left=-1.80, right=1.80), base_curvature=0.0, speed_mps=29.5,
                  settings=LaneCenteringSettings(True, 0.0, 0.35, True, 1.35)),
    )
    self.assertAlmostEqual(res_ctr.correction, 0.0, places=10)

    # 3. Single-line curbed same-sign overdrive guard (Route 2d Seg 45 Bookmark #2):
    #    When base is already steering +1.0/km toward an unlined right curb at 2.20 m,
    #    correction is strictly bounded (<= 0.22/km even when encroaching left line, 0.0 when clear).
    m_curb_enc = single(missing_right=True, line=-1.05, edge=2.20)
    m_curb_enc.roadEdgeStds = [0.50, 0.20]
    res_curb_enc = settled(
      LaneCenteringController(),
      observation(m_curb_enc.as_reader(), base_curvature=0.0010, measured_curvature=0.0009,
                  speed_mps=19.5, lateral_delay_s=0.40,
                  settings=LaneCenteringSettings(True, 0.0, 0.35, True, 1.35)),
      ticks=80,
    )
    self.assertLessEqual(res_curb_enc.correction, 0.00022 + 1e-6)
    m_curb_clr = single(missing_right=True, line=-1.45, edge=2.20)
    m_curb_clr.roadEdgeStds = [0.50, 0.20]
    res_curb_clr = settled(
      LaneCenteringController(),
      observation(m_curb_clr.as_reader(), base_curvature=0.0010, measured_curvature=0.0009,
                  speed_mps=19.5, lateral_delay_s=0.40,
                  settings=LaneCenteringSettings(True, 0.0, 0.35, True, 1.35)),
      ticks=80,
    )
    self.assertAlmostEqual(res_curb_clr.correction, 0.0, places=6)

    # 4. Symmetric straight oscillation (+-1.5/km, abs_base_dc ~ 0) keeps ping-pong damper armed!
    ctrl_pp = LaneCenteringController(highway_center_damping=0.45)
    for step in range(1400):
      t = step * 0.01
      off = 0.20 * math.sin(2.0 * math.pi * 0.22 * t)
      base_k = 0.0015 * math.sin(2.0 * math.pi * 0.22 * t)
      ctrl_pp.update(observation(
        model(left=-1.80 + off, right=1.80 + off),
        model_sample_id=1 + step // 5, base_curvature=base_k, measured_curvature=base_k,
        speed_mps=19.5, lateral_delay_s=0.40,
      ))
    self.assertGreater(ctrl_pp._pingpong_intensity, 0.50)

  def test_aviatortrack_suburban_narrow_encroachment_edge_hold_and_clearance_cache(self):
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions, limit_correction, parse_road_edges

    # 1. Suburban/narrow-lane painted-line encroachment (35 mph, 2.60 m lane, car crowding right line at 0.95 m):
    #    restores full lane authority vs E2E attenuation while preserving e2e_authority=1.0 full breakaway
    #    and leaving centered driving completely untouched.
    m_narrow_enc = model(left=-1.65, right=0.95)
    res_e2e_half = settled(
      LaneCenteringController(),
      observation(m_narrow_enc, base_curvature=0.0, speed_mps=15.5,
                  settings=LaneCenteringSettings(True, 0.0, 0.50, True, 1.35)),
    )
    res_e2e_zero = settled(
      LaneCenteringController(),
      observation(m_narrow_enc, base_curvature=0.0, speed_mps=15.5,
                  settings=LaneCenteringSettings(True, 0.0, 0.0, True, 1.35)),
    )
    self.assertLess(res_e2e_half.correction, -0.00055)
    self.assertAlmostEqual(res_e2e_half.correction, res_e2e_zero.correction, places=5)
    # Full e2e_authority=1.0 breakaway still yields 0.0 when error >= 0.50 m
    res_break = settled(
      LaneCenteringController(),
      observation(model(left=-2.00, right=0.80), base_curvature=0.0, speed_mps=15.5,
                  settings=LaneCenteringSettings(True, 0.0, 1.0, True, 1.35)),
    )
    self.assertAlmostEqual(res_break.correction, 0.0, places=10)

    # 2. Cached road-edge parsing & guard_applied deduplication match uncached limit_correction bit-for-bit!
    body = BodyDimensions(2.02, 5.06)
    m_edge = model(left=-1.80, right=1.80)
    m_edge.init('roadEdges', 2)
    m_edge.roadEdges[0].x, m_edge.roadEdges[0].y = XS, [-3.6] * len(XS)
    m_edge.roadEdges[1].x, m_edge.roadEdges[1].y = XS, [2.35] * len(XS)
    m_edge.roadEdgeStds = [0.2, 0.2]
    mr = m_edge.as_reader()
    parsed = parse_road_edges(mr)
    self.assertIsNotNone(parsed)
    for corr in (-0.0008, -0.0003, 0.0003, 0.0008, 0.0012):
      uncached = limit_correction(mr, 0.0005, corr, 0.0004, 24.0, 0.35, body)
      cached = limit_correction(mr, 0.0005, corr, 0.0004, 24.0, 0.35, body, _edges=parsed)
      self.assertAlmostEqual(cached, uncached, places=12)
    ctrl_c = LaneCenteringController(body=body)
    obs_c = observation(mr, base_curvature=0.0005, measured_curvature=0.0004, speed_mps=24.0, lateral_delay_s=0.35)
    res_c = ctrl_c.update(obs_c)
    assert res_c.candidate_curvature is not None
    g_same = ctrl_c.guard_applied(mr, 0.0005, res_c.candidate_curvature, 0.0004, 24.0, 0.35)
    self.assertAlmostEqual(g_same, res_c.candidate_curvature, places=12)

  def test_aviatortrack_asymmetric_exit_gore_anchor_and_curve_entry_trim_preservation(self):
    # 1. Asymmetric highway exit-ramp gore flare (LHD right exit + symmetric left exit):
    #    after establishing a 3.6 m lane, when ONE line peels outward by +0.9 m while the
    #    other stays straight, anchor to the continuing line instead of pulling into the gore!
    for side, l_flare, r_flare, exp_sign in (("right_exit", -1.80, 2.70, 0.0), ("left_exit", -2.70, 1.80, 0.0)):
      with self.subTest(side=side):
        ctrl = LaneCenteringController()
        for tick in range(15):
          ctrl.update(observation(model(left=-1.80, right=1.80), base_curvature=0.0, measured_curvature=0.0,
                                  speed_mps=29.0, model_sample_id=tick + 1, elapsed_seconds=0.05))
        assert ctrl._tracker.width is not None
        self.assertAlmostEqual(ctrl._tracker.width, 3.6, places=2)
        res_flare = ctrl.update(observation(
          model(left=l_flare, right=r_flare), base_curvature=0.0, measured_curvature=0.0,
          speed_mps=29.0, model_sample_id=20, elapsed_seconds=0.05,
        ))
        self.assertTrue(ctrl._tracker.gore_anchor)
        # Anchored to continuing line (+-1.80 -> center 0.0): must NOT pull toward the flaring gore!
        self.assertAlmostEqual(res_flare.correction, exp_sign, delta=1e-4)

    # 2. Curve-entry steering lag (|base - measured| * v^2 > 0.25) preserves learned bias trim
    #    in guard_applied() while still returning the strictly guarded output curvature!
    ctrl_t = LaneCenteringController()
    m_bias = model(left=-2.10, right=1.50)  # car 30 cm right of center
    for tick in range(60):
      obs = observation(m_bias, base_curvature=0.0, measured_curvature=0.0,
                        speed_mps=29.0, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35)
      r = ctrl_t.update(obs)
      assert r.candidate_curvature is not None
      ctrl_t.guard_applied(m_bias, 0.0, r.candidate_curvature, 0.0, 29.0, 0.35)
    trim_before = ctrl_t._position_trim
    self.assertLess(trim_before, -0.05)
    # Enter gentle right curve (base jumps +1.3/km while measured is transiently lagging at +0.4/km)
    obs_ent = observation(m_bias, base_curvature=0.0013, measured_curvature=0.0004,
                          speed_mps=29.0, model_sample_id=70, elapsed_seconds=0.05, lateral_delay_s=0.35)
    r_ent = ctrl_t.update(obs_ent)
    assert r_ent.candidate_curvature is not None
    ctrl_t.guard_applied(m_bias, 0.0013, r_ent.candidate_curvature, 0.0004, 29.0, 0.35)
    self.assertAlmostEqual(ctrl_t._position_trim, trim_before, delta=0.04)

  def test_issue14_narrow_city_street_truck_asymmetric_double_white_protection(self):
    """Issue #14 follow-up: narrow 2.40 m city street at 13 mph (5.8 m/s) protects right line when model shies from double-yellow."""
    ctrl_enc = LaneCenteringController()
    ctrl_ctr = LaneCenteringController()
    # Narrow 2.40 m lane: left double-yellow at -1.36 m, right double-white at +1.04 m (truck +16 cm right of center)
    m_enc = model(left=-1.36, right=1.04)
    m_enc.laneLineProbs = [0.0, 0.95, 0.95, 0.0]
    m_enc.laneLineStds = [0.5, 0.08, 0.08, 0.5]
    # Perfectly centered in the same 2.40 m narrow lane (-1.20 / +1.20): must stay quiet!
    m_ctr = model(left=-1.20, right=1.20)
    m_ctr.laneLineProbs = [0.0, 0.95, 0.95, 0.0]
    m_ctr.laneLineStds = [0.5, 0.08, 0.08, 0.5]
    settings = LaneCenteringSettings(enabled=True, e2e_authority=0.5)
    for tick in range(10):
      r_enc = ctrl_enc.update(observation(m_enc, base_curvature=0.0, measured_curvature=0.0, speed_mps=5.8,
                                          settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05))
      r_ctr = ctrl_ctr.update(observation(m_ctr, base_curvature=0.0, measured_curvature=0.0, speed_mps=5.8,
                                          settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05))
    self.assertEqual(r_enc.reason, "qualified")
    self.assertLess(r_enc.correction, -0.00045)  # strong leftward pull away from double-white back to lane center
    self.assertAlmostEqual(r_ctr.correction, 0.0, places=6)  # zero false push toward double-yellow when centered

  def test_route2e_freeway_right_crown_no_false_hunt_and_preserves_trim(self):
    """Route 2e Seg 18/25 regression: one-sided right-crown breathing never false-triggers hunt or instant-wipes trim."""
    # 1. Seg 25: 69 mph (+2.5 deg right crown), car breathes between +4 cm and +22 cm RIGHT (pos_err in [-0.22, -0.04])
    #    without ever crossing center -> hunt MUST stay 0.0 and _position_trim must stay negative (pulling left).
    ctrl = LaneCenteringController(highway_center_damping=0.45, center_damping_min_speed=13.5)
    settings = LaneCenteringSettings(enabled=True, e2e_authority=0.35, strength=1.50)
    for tick in range(360):  # 18 s @ 20 Hz
      t = tick * 0.05
      pos_err = -0.14 - 0.09 * math.sin(2.0 * math.pi * 0.22 * t)  # always [-0.23, -0.05] (right of center)
      m = model(left=-1.80 + pos_err, right=1.80 + pos_err, std=0.06)
      ctrl.update(observation(
        m, base_curvature=0.0001, measured_curvature=0.0001, speed_mps=30.8,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.32,
      ))
    self.assertEqual(ctrl._pingpong_intensity, 0.0)
    self.assertLess(ctrl._position_trim, -0.08)

    # 2. Seg 18: after building crown trim on +22 cm right offset, a brief 50 ms frame where limit_tracking pauses
    #    while car is STILL +20 cm right must relax trim gently instead of instant-zeroing to 0.0!
    trim_before = ctrl._position_trim
    xs = np.asarray(XS, dtype=float)
    m_pause = model(std=0.06)
    center = -0.20 + 0.005 * xs  # still +20 cm right at x=0, momentarily closing slightly
    for idx, shift in ((1, -1.80), (2, +1.80)):
      m_pause.laneLines[idx].y = (center + shift).tolist()
    m_pause.position.y = (0.0 * xs).tolist()
    ctrl.update(observation(
      m_pause, base_curvature=-0.00028, measured_curvature=-0.00040, speed_mps=30.8,
      settings=settings, model_sample_id=400, elapsed_seconds=0.05, lateral_delay_s=0.32,
    ))
    self.assertLess(ctrl._position_trim, trim_before * 0.85)

  def test_narrow_low_speed_encroachment_and_lane_center_anchored_edge_memory(self):
    # 1. Narrow 2.70 m city street @ 22 mph (9.8 m/s) with model pulling +30 cm right:
    #    both crisp painted lines visible -> low-speed lateral-accel ceiling opens above 0.0012 rad/m
    #    (while staying <= 0.0024 rad/m and <= 0.30 m/s^2) so wide SUVs/trucks stay inside the white line.
    ctrl = LaneCenteringController()
    m_nar = model(left=-1.65, right=1.05, prob=0.95, std=0.07)
    settings = LaneCenteringSettings(enabled=True, e2e_authority=0.45, strength=1.50)
    res = None
    for tick in range(80):
      res = ctrl.update(observation(
        m_nar, base_curvature=0.0, measured_curvature=0.0, speed_mps=9.8,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.25,
      ))
    assert res is not None
    self.assertLess(res.correction, -MAX_CORRECTION)
    self.assertGreaterEqual(res.correction, -0.0036 - 1e-9)

    # 2. Road-edge side-hold memory anchors to true painted lane center (not drifted car offset!):
    #    car is drifted -30 cm left (lines at -1.45 / +2.05, right edge at +2.35 -> true lane-center
    #    to right-edge spacing is 2.05 m, NOT 2.35 m!).
    ctrl_e = LaneCenteringController()
    m_e = model(left=-1.45, right=2.05, prob=0.95, std=0.07)
    m_e.init('roadEdges', 2)
    m_e.roadEdges[0].x, m_e.roadEdges[0].y = XS, [-4.70] * len(XS)
    m_e.roadEdges[1].x, m_e.roadEdges[1].y = XS, [2.35] * len(XS)
    m_e.roadEdgeStds = [0.35, 0.35]
    for tick in range(25):
      ctrl_e.update(observation(
        m_e, base_curvature=0.0, measured_curvature=0.0, speed_mps=17.0,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.25,
      ))
    self.assertEqual(ctrl_e._edge_side, 1)
    self.assertAlmostEqual(ctrl_e._edge_spacing, 2.05, delta=0.06)

  def test_disturbance_estimator_wide_gore_anchor_and_low_speed_single_line_escape(self):
    # 1. Steady road-crown / crosswind disturbance estimator: car rides parallel to straight lane
    #    (+25 cm right, lines at -2.05/+1.55) while steering -0.00040/m left to hold against a right
    #    crown/crosswind -> _disturbance_accel learns +0.35 m/s^2 and prevents limit_tracking from
    #    falsely zeroing leftward centering correction!
    ctrl_d = LaneCenteringController()
    settings = LaneCenteringSettings(enabled=True, e2e_authority=0.35, strength=1.50)
    res_d = None
    for tick in range(80):  # 4.0 s @ 20 Hz with realistic 1 mm camera ripple around +25 cm right
      rip = 0.002 * math.sin(0.5 * tick)
      m_d = model(left=-2.05 + rip, right=1.55 + rip, prob=0.95, std=0.06)
      res_d = ctrl_d.update(observation(
        m_d, base_curvature=0.0, measured_curvature=-0.00040, speed_mps=30.0,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    assert res_d is not None
    self.assertGreater(ctrl_d._disturbance_accel, 0.25)
    self.assertLess(res_d.correction, -0.00015)

    # 2. Long (> 150 m) and wide (> 4.8 m) freeway exit-ramp gore anchor holds continuing left line
    #    without expiring after 75 m or dropping LaneCentering when the right exit line flares past 4.8 m!
    ctrl_g = LaneCenteringController()
    for tick in range(12):
      ctrl_g.update(observation(
        model(left=-1.80, right=1.80, prob=0.95, std=0.06),
        base_curvature=0.0, measured_curvature=0.0, speed_mps=30.0,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.30,
      ))
    assert ctrl_g._tracker.width is not None
    self.assertAlmostEqual(ctrl_g._tracker.width, 3.60, places=2)
    res_g = None
    for tick in range(12, 132):  # 6.0 s * 30 m/s = 180 m (> 75 m normal width expiry!)
      # Right line flares to +3.60 m (total width 5.40 m > 4.80 m!) while left line stays at -1.80 m
      res_g = ctrl_g.update(observation(
        model(left=-1.80, right=3.60, prob=0.95, std=0.06),
        base_curvature=0.0, measured_curvature=0.0, speed_mps=30.0,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.30,
      ))
    assert res_g is not None
    self.assertTrue(ctrl_g._tracker.gore_anchor)
    self.assertEqual(res_g.reason, "qualified")
    self.assertAlmostEqual(res_g.correction, 0.0, delta=1e-4)

    # 3. Low-speed (< 33.5 mph) single-line visible-line escape: crowding left line (-0.98 m) at 19 mph
    #    with generous verified right road-edge clearance (+2.75 m) opens single-line authority above 0.00055/m.
    ctrl_sl = LaneCenteringController()
    m_sl = single(missing_right=True, line=-0.98, edge=2.75)
    m_sl.roadEdgeStds = [0.40, 0.20]
    res_sl = None
    for tick in range(40):
      res_sl = ctrl_sl.update(observation(
        m_sl.as_reader(), base_curvature=0.0, measured_curvature=0.0, speed_mps=8.7,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.22,
      ))
    assert res_sl is not None
    self.assertGreater(res_sl.correction, 0.00055)
    self.assertLessEqual(res_sl.correction, 0.00105 + 1e-9)

  def test_single_line_away_from_curb_return_and_crosswind_pingpong_release(self):
    from openpilot.starpilot.lateral.lane_centering import (
      FORD_ANGLE_HIGHWAY_CENTER_DAMPING,
      MAX_SINGLE_LINE_CORRECTION,
      SINGLE_LINE_RETURN_MAX_CORR,
    )
    self.assertAlmostEqual(FORD_ANGLE_HIGHWAY_CENTER_DAMPING, 0.28, places=4)
    settings = LaneCenteringSettings(True, 0.0, 0.25, True, 1.5)
    # 1. Single-line mode (only left line visible, unlined right curb): car drifted +0.55 m RIGHT
    #    toward unlined side (vis_dist = 2.35 m) -> pulling LEFT AWAY from curb opens up to 0.00105/m!
    ctrl_ret = LaneCenteringController()
    for tick in range(10):
      ctrl_ret.update(observation(
        model(left=-1.80, right=1.80, prob=0.95, std=0.06),
        base_curvature=0.0, measured_curvature=0.0, speed_mps=19.5,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    m_ret = single(missing_right=True, line=-2.35, edge=2.05)
    m_ret.roadEdgeStds = [0.50, 0.20]
    res_ret = None
    for tick in range(10, 55):
      res_ret = ctrl_ret.update(observation(
        m_ret.as_reader(), base_curvature=0.0, measured_curvature=0.0, speed_mps=19.5,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    assert res_ret is not None
    self.assertLess(res_ret.correction, -MAX_SINGLE_LINE_CORRECTION)
    self.assertGreaterEqual(res_ret.correction, -SINGLE_LINE_RETURN_MAX_CORR - 1e-9)

    # 2. Pushing TOWARD the unlined right curb at 44 mph (19.5 m/s) stays strictly capped <= 0.00055!
    ctrl_curb = LaneCenteringController()
    for tick in range(10):
      ctrl_curb.update(observation(
        model(left=-1.80, right=1.80, prob=0.95, std=0.06),
        base_curvature=0.0, measured_curvature=0.0, speed_mps=19.5,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    m_curb = single(missing_right=True, line=-1.25, edge=3.20)
    m_curb.roadEdgeStds = [0.50, 0.20]
    res_curb = None
    for tick in range(10, 55):
      res_curb = ctrl_curb.update(observation(
        m_curb.as_reader(), base_curvature=0.0, measured_curvature=0.0, speed_mps=19.5,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    assert res_curb is not None
    self.assertGreater(res_curb.correction, 0.0)
    self.assertLessEqual(res_curb.correction, MAX_SINGLE_LINE_CORRECTION + 1e-9)

  def test_route2f_low_speed_single_line_outward_escape_with_verified_edge(self):
    # Reproduces Route 2f Seg 33 (24.8 mph = 11.1 m/s, -5.2 /km left curve, left-only line at -0.89 m)
    # with verified clear opposite right edge (2.54 m, std=0.42 <= 0.50, margin 2.12 m >= 1.75 m):
    # low-speed single-line outward escape MUST rescue the vehicle off the double yellow line,
    # while uncertain opposite edge (std=0.62) MUST remain safely blocked.
    from openpilot.starpilot.lateral.lane_centering import _limit_curb_push

    m_clear = single(missing_right=True, line=-0.89, edge=2.54)
    m_clear.roadEdgeStds = [0.65, 0.42]
    rescued = _limit_curb_push(m_clear.as_reader(), -0.0052, 0.00050, 11.1, 0)
    self.assertGreater(rescued, 0.00035)

    # Same geometry at higher speed (45 mph = 20.1 m/s) or with uncertain curb std (0.62) stays blocked (0.0)
    self.assertEqual(_limit_curb_push(m_clear.as_reader(), -0.0052, 0.00050, 20.1, 0), 0.0)
    m_unc = single(missing_right=True, line=-0.89, edge=2.54)
    m_unc.roadEdgeStds = [0.65, 0.62]
    self.assertEqual(_limit_curb_push(m_unc.as_reader(), -0.0052, 0.00050, 11.1, 0), 0.0)

  def test_cycle6_exit_gore_persistence_dropout_trim_recall_and_narrow_city_encroachment(self):
    # 1. Exit-ramp gore anchor stays locked across near/mid samples even after far lookahead narrows back:
    ctrl_g = LaneCenteringController()
    for tick in range(15):
      ctrl_g.update(observation(
        model(left=-1.80, right=1.80, prob=0.95, std=0.07),
        base_curvature=0.0, measured_curvature=0.0, speed_mps=29.0,
        model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    # Gore flares +1.4 m right at near/mid distances (0..18 m) while lookahead (29 m) narrows back to normal
    m_gore = model(left=-1.95, right=1.65, prob=0.95, std=0.07)
    m_gore.laneLines[2].y = [1.65 + (1.40 if x <= 18.0 else 0.05) for x in XS]
    res_g = ctrl_g.update(observation(
      m_gore, base_curvature=0.00015, measured_curvature=0.00015, speed_mps=29.0,
      model_sample_id=16, elapsed_seconds=0.05, lateral_delay_s=0.35,
    ))
    self.assertTrue(ctrl_g._tracker.gore_anchor)
    self.assertLessEqual(res_g.correction, 0.0)  # never pulls positive into the flaring right exit gore!

    # 2. Brief (< 4 s) unqualified_model intersection dropout zeroes live trim during dropout
    #    (safe zero blind steer) and smoothly recalls decayed trim when lines return on the same side.
    ctrl_d = LaneCenteringController()
    src_bias = TestCurvePositionFeedback.source(0.25, 0.0, authority=0.25)
    src_bias.model.laneLineStds = [0.5, 0.07, 0.07, 0.5]
    TestCurvePositionFeedback.run_fresh(ctrl_d, src_bias, 250, following=False)
    trim_pre = ctrl_d._position_trim
    self.assertLess(trim_pre, -0.05)
    m_drop = model(prob=0.1, std=0.8)
    for tick in range(1, 21):  # 1.0 s dropout
      ctrl_d.update(observation(
        m_drop, base_curvature=0.0, measured_curvature=0.0, speed_mps=17.0,
        model_sample_id=300 + tick, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    self.assertEqual(ctrl_d._position_trim, 0.0)
    ctrl_d.update(replace(src_bias, model_sample_id=400, elapsed_seconds=0.05))
    self.assertLess(ctrl_d._position_trim, trim_pre * 0.50)

    # 3. Width-aware narrow city street (2.70 m lane @ 18 mph, +13 cm right): opens narrow-lane ceiling above 0.0018/m
    ctrl_nc = LaneCenteringController()
    m_nc = model(left=-1.48, right=1.22, prob=0.95, std=0.07)
    res_nc = None
    for tick in range(120):
      res_nc = ctrl_nc.update(observation(
        m_nc, base_curvature=0.0018, measured_curvature=0.0018, speed_mps=8.0,
        settings=LaneCenteringSettings(True, 0.0, 0.35, True, 1.5),
        model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    assert res_nc is not None
    self.assertLess(res_nc.correction, -0.0018)

  def test_cycle7_suburban_curve_encroachment_ceiling_and_highway_invariance(self):
    from openpilot.starpilot.lateral.lane_centering import SUBURBAN_ENCROACH_MAX_CORRECTION
    # 1. Tight suburban curve (3.20 m lane @ 35 mph = 15.6 m/s, base=-4.5/km, +32 cm right drift):
    #    curved lane lines follow 0.5*base*x^2 - 0.32 so authority opens above MAX_CORRECTION (0.00120/m)
    #    up to <= 0.48 / v^2 (<= 0.0020/m).
    x = np.asarray(XS)
    base_k = -0.0045
    center = 0.5 * base_k * x ** 2 - 0.32
    m_sub = model(left=-1.92, right=1.28, prob=0.95, std=0.07)
    m_sub.laneLines[1].y = (center - 1.60).tolist()
    m_sub.laneLines[2].y = (center + 1.60).tolist()
    m_sub.position.y = (0.5 * base_k * x ** 2).tolist()
    ctrl_sub = LaneCenteringController()
    res_sub = None
    for tick in range(160):
      res_sub = ctrl_sub.update(observation(
        m_sub, base_curvature=base_k, measured_curvature=base_k, speed_mps=15.6,
        settings=LaneCenteringSettings(True, 0.0, 0.35, True, 1.5),
        model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    assert res_sub is not None
    self.assertLess(res_sub.correction, -MAX_CORRECTION - 0.00015)
    self.assertGreaterEqual(res_sub.correction, -SUBURBAN_ENCROACH_MAX_CORRECTION - 1e-9)

    # 2. Highway (>= 45 mph = 20.1 m/s) stays strictly bounded <= MAX_CORRECTION.
    ctrl_hwy = LaneCenteringController()
    res_hwy = None
    for tick in range(160):
      res_hwy = ctrl_hwy.update(observation(
        m_sub, base_curvature=base_k, measured_curvature=base_k, speed_mps=20.1,
        settings=LaneCenteringSettings(True, 0.0, 0.35, True, 1.5),
        model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    assert res_hwy is not None
    self.assertGreaterEqual(res_hwy.correction, -MAX_CORRECTION - 1e-9)

  def test_cycle9_straight_curb_guard_and_transient_clearance_trim_preservation(self):
    """Cycle-9: straight curbed road biased model must not falsely veto LC, and brief edge clips decay trim smoothly."""
    from openpilot.starpilot.lateral.lane_clearance import BodyDimensions
    from openpilot.starpilot.lateral.lane_centering import EDGE_HOLD_MAX_CORRECTION

    # 1. Straight curbed suburban road (right edge at 2.25 m, road_curv=0, measured=0) with a
    #    strong -1.5 /km left-pulling biased model: Lane Centering must keep full rightward authority
    #    instead of mistaking the biased model's command for a real left curve!
    ctrl_str = LaneCenteringController()
    m_str = model(left=-1.50, right=1.95)
    m_str.init('roadEdges', 2)
    m_str.roadEdgeStds = [0.30, 0.20]
    for edge, y in zip(m_str.roadEdges, (-4.5, 2.25), strict=True):
      edge.x = XS
      edge.y = [y] * len(XS)
    res_str = None
    for tick in range(30):
      res_str = ctrl_str.update(observation(
        m_str.as_reader(), base_curvature=-0.0015, measured_curvature=0.0,
        speed_mps=16.8, lateral_delay_s=0.35,
        settings=LaneCenteringSettings(True, 0.0, 0.35, True, 1.5),
        model_sample_id=1 + tick, elapsed_seconds=0.05,
      ))
    assert res_str is not None
    self.assertGreater(res_str.correction, 0.00055)
    self.assertEqual(res_str.reason, 'qualified')

    # 2. Transient BodyDimensions clearance clip enforces guarded output immediately while decaying
    #    learned _position_trim smoothly instead of amnesia-wiping on a 1-frame apron/curb transient;
    #    invalid sensor (measured=None) still wipes trim and output immediately (fail-closed).
    ctrl_tr = LaneCenteringController(body=BodyDimensions(2.02, 5.06))
    m_open = model(left=-1.45, right=2.05)
    m_open.init('roadEdges', 2)
    m_open.roadEdgeStds = [0.20, 0.20]
    for edge, y in zip(m_open.roadEdges, (-4.5, 4.5), strict=True):
      edge.x = XS
      edge.y = [y] * len(XS)
    for tick in range(80):
      ctrl_tr.update(observation(
        m_open.as_reader(), base_curvature=-0.0004, measured_curvature=0.0,
        speed_mps=17.0, lateral_delay_s=0.30,
        settings=LaneCenteringSettings(True, 0.0, 0.35, True, 1.5),
        model_sample_id=1 + tick, elapsed_seconds=0.05,
      ))
    trim_before = ctrl_tr._position_trim
    self.assertGreater(trim_before, 0.05)
    m_tight = model(left=-1.45, right=2.05)
    m_tight.init('roadEdges', 2)
    m_tight.roadEdgeStds = [0.20, 0.20]
    for edge, y in zip(m_tight.roadEdges, (-4.5, 1.50), strict=True):
      edge.x = XS
      edge.y = [y] * len(XS)
    clipped = ctrl_tr.update(observation(
      m_tight.as_reader(), base_curvature=0.0, measured_curvature=0.0,
      speed_mps=17.0, lateral_delay_s=0.30,
      settings=LaneCenteringSettings(True, 0.0, 0.35, True, 1.5),
      model_sample_id=90, elapsed_seconds=0.05,
    ))
    self.assertEqual(clipped.reason, 'clearance_limited')
    self.assertEqual(clipped.correction, 0.0)
    self.assertGreater(ctrl_tr._position_trim, trim_before * 0.80)
    # Invalid sensor still fails closed immediately
    invalid_res = ctrl_tr.update(observation(
      m_open.as_reader(), base_curvature=-0.0004, measured_curvature=None,
      speed_mps=17.0, lateral_delay_s=0.30,
      settings=LaneCenteringSettings(True, 0.0, 0.35, True, 1.5),
      model_sample_id=91, elapsed_seconds=0.05,
    ))
    self.assertEqual(invalid_res.correction, 0.0)
    self.assertEqual(ctrl_tr._position_trim, 0.0)
    self.assertEqual(EDGE_HOLD_MAX_CORRECTION, MAX_CORRECTION)

  def test_cycle14_single_line_unverified_curb_smooth_ramp_and_zero_trim_windup(self):
    """Cycle-14: eliminate single-line bang-bang curb cliff, unverified DEFAULT_SPACING curb push, and trim windup."""
    from openpilot.starpilot.lateral.lane_centering import _limit_curb_push

    # 1. Unverified single-line curbed urban street (left=-1.35 m, right curb=+2.55 m, width=None):
    #    must output 0.0 correction and zero _position_trim windup into the unlined curb.
    ctrl = LaneCenteringController()
    m_urban = single(missing_right=True, line=-1.35, edge=2.55)
    m_urban.roadEdgeStds = [0.50, 0.45]
    for tick in range(40):
      res = ctrl.update(observation(
        m_urban.as_reader(), base_curvature=0.0, measured_curvature=0.0,
        speed_mps=19.5, lateral_delay_s=0.38,
        settings=LaneCenteringSettings(True, 0.0, 0.35, True, 1.5),
        model_sample_id=tick + 1, elapsed_seconds=0.05,
      ))
    self.assertAlmostEqual(res.correction, 0.0, places=6)
    self.assertAlmostEqual(ctrl._position_trim, 0.0, places=6)

    # 2. C0-continuous encroachment escape on unverified curb road (0.0 at 1.15 m, tiny nudge at 1.07 m,
    #    ramping smoothly to full protection by 0.85 m without any bang-bang step cliff!).
    m_clear = single(missing_right=True, line=-1.15, edge=2.50)
    m_clear.roadEdgeStds = [0.50, 0.45]
    self.assertEqual(_limit_curb_push(m_clear.as_reader(), 0.0, 0.00045, 19.5, 0, verified_width=False), 0.0)
    m_barely = single(missing_right=True, line=-1.07, edge=2.50)
    m_barely.roadEdgeStds = [0.50, 0.45]
    c_barely = _limit_curb_push(m_barely.as_reader(), 0.0, 0.00045, 19.5, 0, verified_width=False)
    self.assertGreater(c_barely, 0.0)
    self.assertLess(c_barely, 0.00005)
    m_close = single(missing_right=True, line=-0.85, edge=2.50)
    m_close.roadEdgeStds = [0.50, 0.45]
    c_close = _limit_curb_push(m_close.as_reader(), 0.0, 0.00045, 19.5, 0, verified_width=False)
    self.assertAlmostEqual(c_close, 0.00045, places=6)

    # 3. Verified two-line width uses C0-continuous linear ramp across 2.45..3.05 m (no step jump at 2.45 m).
    m_246 = single(missing_right=True, line=-1.35, edge=2.46)
    m_246.roadEdgeStds = [0.50, 0.40]
    m_275 = single(missing_right=True, line=-1.35, edge=2.75)
    m_275.roadEdgeStds = [0.50, 0.40]
    m_310 = single(missing_right=True, line=-1.35, edge=3.10)
    m_310.roadEdgeStds = [0.50, 0.40]
    c_246 = _limit_curb_push(m_246.as_reader(), 0.0, 0.00040, 19.5, 0, verified_width=True)
    c_275 = _limit_curb_push(m_275.as_reader(), 0.0, 0.00040, 19.5, 0, verified_width=True)
    c_310 = _limit_curb_push(m_310.as_reader(), 0.0, 0.00040, 19.5, 0, verified_width=True)
    self.assertLess(c_246, 0.00002)
    self.assertAlmostEqual(c_275, 0.00020, places=5)
    self.assertAlmostEqual(c_310, 0.00040, places=6)

  def test_cycle16_narrow_single_line_corridor_cap_visible_escape_and_closed_loop_responsiveness(self):
    """Cycle-16: narrow single-line corridor_w cap, visible-line deep escape without sawtooth trim wipe, and closed-loop tau."""
    from openpilot.starpilot.lateral.lane_centering import _limit_curb_push, SINGLE_LINE_RETURN_MAX_CORR
    from openpilot.starpilot.lateral.lane_tracking import SingleLineTracker

    # 1. Narrow unverified single-line curbed street (left=-1.34 m, right curb=+2.19 m -> corridor=3.53 m):
    #    SingleLineTracker bounds blind DEFAULT_SPACING (1.70 m) to corridor_w - 2.15 = 1.38 m instead of aiming into curb!
    tr = SingleLineTracker()
    m_nar_sl = single(missing_right=True, line=-1.34, edge=2.19)
    m_nar_sl.roadEdgeStds = [0.40, 0.30]
    for tick in range(5):
      tr.target(m_nar_sl.as_reader(), tick + 1, 16.0, 0.05, 0.0)
    self.assertIsNotNone(tr.effective_spacing)
    assert tr.effective_spacing is not None
    self.assertAlmostEqual(tr.effective_spacing, 1.38, delta=0.02)

    # 2. Crowding visible painted left line (ly=-1.00 m) on a straight road with biased model (-0.0004/m, road_curv=0)
    #    and clear opposite right edge (+2.58 m, std=0.30 -> 2.28 m net >= 2.15 m): opens deep_vis_escape without veto!
    m_vis = single(missing_right=True, line=-1.00, edge=2.58)
    m_vis.roadEdgeStds = [0.40, 0.30]
    esc = _limit_curb_push(
      m_vis.as_reader(), -0.0004, SINGLE_LINE_RETURN_MAX_CORR, 28.0, 0,
      measured=0.0, road_curv=0.0, verified_width=False,
    )
    self.assertGreater(esc, 0.00070)

    # 3. Closed-loop displacement (valid measured & delay, |pos_err| >= 0.03 m) responds crisply (tau < 0.40 s)
    #    while zero-error / open-loop observations retain exact upstream ACQUIRE_TAU = 0.40 s.
    c_cl = LaneCenteringController()
    m_off = model(left=-1.55, right=2.05)  # +0.25 m center error
    first_cl = c_cl.update(observation(m_off, base_curvature=0.0, measured_curvature=0.0, speed_mps=25.0, lateral_delay_s=0.35))
    c_ol = LaneCenteringController()
    first_ol = c_ol.update(observation(m_off, base_curvature=0.0, measured_curvature=None, speed_mps=25.0, lateral_delay_s=None))
    self.assertGreater(first_cl.correction, first_ol.correction * 1.35)

  def test_cycle17_suburban_straight_never_latches_gore_or_disturbance_bias(self):
    """Issue #25a: 25-35 mph suburban lane widening and pinion-vs-camera lag must not latch gore_anchor or disturbance bias."""
    ctrl = LaneCenteringController()
    settings = LaneCenteringSettings(enabled=True, e2e_authority=0.35, strength=1.0)
    # 1. Establish 3.10 m suburban street at 30 mph (13.4 m/s), then widen to 3.75 m while slightly right of center.
    for tick in range(15):
      ctrl.update(observation(
        model(left=-1.55, right=1.55, prob=0.95, std=0.06),
        base_curvature=0.0, measured_curvature=0.0, speed_mps=13.4,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.24,
      ))
    for tick in range(15, 45):
      ctrl.update(observation(
        model(left=-2.45, right=1.30, prob=0.95, std=0.06),
        base_curvature=0.0, measured_curvature=-0.0005, speed_mps=13.4,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.24,
      ))
    self.assertFalse(ctrl._tracker.gore_anchor)
    self.assertEqual(ctrl._disturbance_accel, 0.0)

  def test_cycle21_drive3a_edge_hold_safety_and_highway_second_order_damping(self):
    """Cycle-21 (Drive 3a): prevent intersection/ramp edge-hold yanks, highway 2nd-order overshoot,
    1.25s opposing-model dropout hold, and 35 mph turn-bay flare pulls."""
    from openpilot.starpilot.lateral.lane_centering import _closing_velocity_scale

    # 1. Road-edge side-hold rejects:
    #    (a) 51 mph divided-highway curve (Seg 31: eL=-1.7, eR=+5.0, base=-0.0015, v=23 m/s)
    #    (b) 43.5 mph 4-lane arterial intersection widening (Seg 36: eL=-8.5, eR=+2.2 -> +3.16, std=0.72)
    #    (c) 38 mph 2-lane road widening at an intersection/turn bay (totW expands 6.6 -> 7.8 m)
    def make_e(le, re, probs=(0.0, 0.9, 0.9, 0.0), estds=(0.25, 0.25)):
      m = model(left=-1.6, right=1.6, prob=0.95, std=0.06)
      m.laneLineProbs = list(probs)
      m.init('roadEdges', 2)
      m.roadEdges[0].x, m.roadEdges[0].y = XS, [le] * len(XS)
      m.roadEdges[1].x, m.roadEdges[1].y = XS, [re] * len(XS)
      m.roadEdgeStds = list(estds)
      return m

    ctrl_s31 = LaneCenteringController()
    for tick in range(15):
      ctrl_s31.update(observation(make_e(-1.65, 5.0), base_curvature=-0.0014, measured_curvature=-0.0014,
                                  speed_mps=23.0, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.25))
    res_s31 = ctrl_s31.update(observation(make_e(-2.05, 5.4, probs=(0.0, 0.06, 0.07, 0.0)),
                                          base_curvature=-0.0014, measured_curvature=-0.0014,
                                          speed_mps=22.5, model_sample_id=20, elapsed_seconds=0.05, lateral_delay_s=0.25))
    self.assertEqual(res_s31.reason, "unqualified_model")
    self.assertAlmostEqual(res_s31.correction, 0.0, places=6)

    ctrl_s36 = LaneCenteringController()
    for tick in range(15):
      ctrl_s36.update(observation(make_e(-8.4, 2.20, estds=(0.95, 0.30)), base_curvature=0.0, measured_curvature=0.0,
                                  speed_mps=19.4, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.25))
    res_s36 = ctrl_s36.update(observation(make_e(-8.9, 3.16, probs=(0.0, 0.20, 0.15, 0.0), estds=(1.30, 0.72)),
                                          base_curvature=-0.0004, measured_curvature=0.0,
                                          speed_mps=19.4, model_sample_id=20, elapsed_seconds=0.05, lateral_delay_s=0.25))
    self.assertEqual(res_s36.reason, "unqualified_model")
    self.assertAlmostEqual(res_s36.correction, 0.0, places=6)

    ctrl_wid = LaneCenteringController()
    for tick in range(15):
      ctrl_wid.update(observation(make_e(-4.8, 1.90), base_curvature=0.0, measured_curvature=0.0,
                                  speed_mps=16.5, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.25))
    res_wid = ctrl_wid.update(observation(make_e(-5.0, 2.45, probs=(0.0, 0.05, 0.05, 0.0)),
                                          base_curvature=0.0, measured_curvature=0.0,
                                          speed_mps=16.5, model_sample_id=20, elapsed_seconds=0.05, lateral_delay_s=0.25))
    self.assertEqual(res_wid.reason, "unqualified_model")
    self.assertIsNone(ctrl_wid._edge_side)

    # 2. 2nd-order rotational closing acceleration damps highway overshoot while keeping crosswind/drift intact:
    self.assertLess(_closing_velocity_scale(-0.65, 0.0, 30.9, 0.25, closing_accel=0.67), 0.60)
    self.assertEqual(_closing_velocity_scale(-0.65, 0.0, 30.9, 0.25, closing_accel=0.05), 1.0)

    # 3. Opposing-model highway dropout releases rapidly (~0.08 s tau) instead of holding 1.25 s stale torque (Seg 22):
    ctrl_drop = LaneCenteringController()
    settings = LaneCenteringSettings(enabled=True, e2e_authority=0.35, strength=1.5)
    m_off = model(left=-2.25, right=0.95, prob=0.90, std=0.07)
    for tick in range(30):
      ctrl_drop.update(observation(m_off, base_curvature=0.0, measured_curvature=-0.0002, speed_mps=30.9,
                                   settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.25))
    pre_corr = ctrl_drop._correction
    self.assertLess(pre_corr, -0.0003)
    m_miss = model(left=-2.20, right=1.00, prob=0.08, std=0.80)
    res_fade = None
    for tick in range(30, 36):  # 0.30 s while model reverses +0.0006 right to catch swerve
      res_fade = ctrl_drop.update(observation(m_miss, base_curvature=0.0006, measured_curvature=-0.0006, speed_mps=30.9,
                                              settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.25))
    assert res_fade is not None
    self.assertGreater(res_fade.correction, pre_corr * 0.10)  # > 90% released within 0.30 s!

    # 4. 35 mph (15.5 m/s) massive right-turn-bay flare (3.02 -> 4.28 m, Seg 9) latches gore_anchor cleanly:
    ctrl_tb = LaneCenteringController()
    for tick in range(15):
      ctrl_tb.update(observation(model(left=-1.51, right=1.51, prob=0.95, std=0.06),
                                 base_curvature=0.0, measured_curvature=0.0, speed_mps=15.5,
                                 settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.25))
    res_tb = ctrl_tb.update(observation(model(left=-1.45, right=2.83, prob=0.95, std=0.06),
                                        base_curvature=-0.0004, measured_curvature=0.0, speed_mps=15.5,
                                        settings=settings, model_sample_id=20, elapsed_seconds=0.05, lateral_delay_s=0.25))
    self.assertTrue(ctrl_tb._tracker.gore_anchor)
    self.assertLessEqual(res_tb.correction, 0.0001)

  def test_cycle23_wide_curved_ramp_inside_cut_restores_outward_authority(self):
    # Drive 41 Bookmark #3: 4.15 m wide right-hand freeway ramp (+4.0 /km @ 49 mph = 22 m/s),
    # drifting -58 cm inside right (L=-2.655 m, R=+1.495 m -> R > old fixed 1.35 m threshold!).
    # Wide-lane curved ramp guard must restore outward left authority well before reaching -73 cm.
    ctrl = LaneCenteringController()
    settings = LaneCenteringSettings(enabled=True, e2e_authority=0.35, strength=1.5)
    m_ramp = model(left=-2.655, right=1.495, prob=0.90, std=0.07)
    res = None
    for tick in range(25):
      res = ctrl.update(observation(m_ramp, base_curvature=+0.0040, measured_curvature=+0.0040, speed_mps=22.0,
                                    settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35))
    assert res is not None
    self.assertLess(res.correction, -0.00035)

  def test_issue38_post_intersection_reacquire_ramp_and_suburban_overshoot_catch(self):
    """Issue #38: post-intersection line re-acquisition settles gently without step-kick, preserves
    boundary encroachment authority, and catches 36 mph rotational overshoot."""
    settings = LaneCenteringSettings(enabled=True, e2e_authority=0.35, strength=1.5)
    m_off = model(left=-1.92, right=1.48, prob=0.92, std=0.07)  # 3.40 m lane, +22 cm off-center
    m_drop = model(left=-1.70, right=1.70, prob=0.08, std=0.80)

    # Baseline without prior intersection dropout
    ctrl_cold = LaneCenteringController()
    cold_res = ctrl_cold.update(observation(
      m_off, base_curvature=0.0, measured_curvature=0.0, speed_mps=16.0,
      settings=settings, model_sample_id=1, elapsed_seconds=0.05, lateral_delay_s=0.35,
    ))

    # Post-intersection 1.0 s dropout followed by lines reappearing +22 cm off-center
    ctrl_int = LaneCenteringController()
    for tick in range(10):
      ctrl_int.update(observation(
        model(left=-1.70, right=1.70, prob=0.92, std=0.07), base_curvature=0.0, measured_curvature=0.0,
        speed_mps=16.0, settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    for tick in range(20):  # 1.0 s intersection line dropout
      ctrl_int.update(observation(
        m_drop, base_curvature=0.0, measured_curvature=0.0, speed_mps=16.0,
        settings=settings, model_sample_id=20 + tick, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    reacq_1 = ctrl_int.update(observation(
      m_off, base_curvature=0.0, measured_curvature=0.0, speed_mps=16.0,
      settings=settings, model_sample_id=50, elapsed_seconds=0.05, lateral_delay_s=0.35,
    ))
    self.assertLess(abs(reacq_1.correction), abs(cold_res.correction) * 0.55)

    # Boundary encroachment immediately after dropout releases re-acquire calming for full safety
    m_enc = model(left=-2.45, right=0.95, prob=0.92, std=0.07)  # right tire encroaching (< 1.02 m)
    reacq_enc = ctrl_int.update(observation(
      m_enc, base_curvature=0.0, measured_curvature=0.0, speed_mps=16.0,
      settings=settings, model_sample_id=51, elapsed_seconds=0.05, lateral_delay_s=0.35,
    ))
    self.assertGreater(abs(reacq_enc.correction), abs(reacq_1.correction) * 2.0)

    # 36 mph (16.0 m/s) rotational overshoot catch: when already swinging back strongly toward center
    # (measured=-0.0014 -> closing_accel_net ~ 0.25 m/s^2) and model reverses +0.0004 to catch overshoot,
    # Lane Centering yields instead of piling onto the snap-back.
    ctrl_no_catch = LaneCenteringController()
    ctrl_catch = LaneCenteringController()
    for tick in range(15):
      ctrl_no_catch.update(observation(
        m_off, base_curvature=0.0, measured_curvature=0.0, speed_mps=16.0,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
      ctrl_catch.update(observation(
        m_off, base_curvature=+0.0004, measured_curvature=-0.0014, speed_mps=16.0,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    self.assertLess(abs(ctrl_catch._correction), abs(ctrl_no_catch._correction) * 0.65)

  def test_issue37_poor_weather_noisy_highway_lines_calm_centered_jitter(self):
    """Issue #37: noisy poor-weather highway lines calm centered jitter without hurting dry lines or encroachment."""
    settings = LaneCenteringSettings(enabled=True, e2e_authority=0.35, strength=1.5)
    m_dry = model(left=-1.90, right=1.70, prob=0.95, std=0.06)    # 3.60 m lane, +10 cm centered offset
    m_wet = model(left=-1.90, right=1.70, prob=0.66, std=0.22)    # poor-weather noisy lines, same geometry

    ctrl_dry = LaneCenteringController()
    ctrl_wet = LaneCenteringController()
    res_dry = res_wet = None
    for tick in range(30):
      res_dry = ctrl_dry.update(observation(
        m_dry, base_curvature=0.0, measured_curvature=0.0, speed_mps=29.0,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
      res_wet = ctrl_wet.update(observation(
        m_wet, base_curvature=0.0, measured_curvature=0.0, speed_mps=29.0,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    assert res_dry is not None and res_wet is not None
    self.assertLess(abs(res_wet.correction), abs(res_dry.correction) * 0.78)

    # Once encroaching a lane edge (R=1.08 m, restore_frac=1.0), noisy-line calm releases cleanly
    m_wet_enc = model(left=-2.52, right=1.08, prob=0.72, std=0.18)
    for tick in range(30, 50):
      res_wet = ctrl_wet.update(observation(
        m_wet_enc, base_curvature=0.0, measured_curvature=0.0, speed_mps=29.0,
        settings=settings, model_sample_id=tick + 1, elapsed_seconds=0.05, lateral_delay_s=0.35,
      ))
    self.assertLess(res_wet.correction, -0.00045)


class TestCenteredDamping(unittest.TestCase):
  def test_reinforcement_is_reduced_but_needed_correction_is_preserved(self):
    for speed, base, offset, damped in ((11., .001, .13, True), (16., -.0005, -.13, True),
                                        (11., -.001, .13, False), (11., .001, .4, False),
                                        (11., .005, .13, False), (25., .0002, .13, False)):
      with self.subTest(speed=speed, base=base, offset=offset):
        source = TestCurvePositionFeedback.source(-offset, base, authority=0.)
        source = replace(source, speed_mps=speed, lateral_delay_s=.25)
        with patch('openpilot.starpilot.lateral.lane_centering._damp_centering_reinforcement', side_effect=lambda correction, *_: correction):
          baseline = TestCurvePositionFeedback.run_fresh(LaneCenteringController(), source, 80, following=False)
        candidate = TestCurvePositionFeedback.run_fresh(LaneCenteringController(), source, 80, following=False)
        self.assertGreater(abs(baseline.correction), 0.)
        if damped:
          self.assertLess(abs(candidate.correction), .5 * abs(baseline.correction))
          self.assertGreater(candidate.correction * baseline.correction, 0.)
        else:
          self.assertEqual(candidate, baseline)
