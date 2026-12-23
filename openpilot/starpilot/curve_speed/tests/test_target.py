import math
from types import SimpleNamespace
from typing import Any
import unittest
from openpilot.starpilot.curve_speed.learning import LearnedCurve
from openpilot.starpilot.curve_speed.target import ComfortShape, CurveProfile, Envelope, LIGHTNING_FAR_GAINS, TargetFilter, evaluate


class TestTarget(unittest.TestCase):
  def test_full_profile_selects_binding_apex_and_distance(self):
    result = evaluate(CurveProfile((0.0, 0.02, 0.01), (0.0, 150.0, 200.0), 100), LearnedCurve(), 30.0)
    assert result.binding_distance_m == 150
    self.assertAlmostEqual(result.speed_mps, math.sqrt((25 * 0.44704) ** 2 + 0.6 * 150))
    assert evaluate(CurveProfile((0.02,), (2000.0,), 100), LearnedCurve(), 30.0) == Envelope(30.0, 0.0)

  def test_farfield_correction_and_weather_only_lower_envelope(self):
    curve = LearnedCurve()
    profile = CurveProfile((0.004,), (30.0,), 100)
    corrected = evaluate(profile, curve, 35.0)
    expected = math.sqrt(curve.comfort(0.004 * 1.23) / (0.004 * 1.23) + 0.6 * 30)
    self.assertAlmostEqual(corrected.speed_mps, expected)
    assert evaluate(profile, curve, 35.0, weather_reduction=0.3).speed_mps < corrected.speed_mps
    assert evaluate(CurveProfile((-0.004,), (30.0,), 100), curve, 35.0) == corrected

  def test_lightning_far_curves_use_a_small_growing_correction(self):
    curve = LearnedCurve()
    for distance, gain in ((30.0, 1.0), (65.0, 1.075), (100.0, 1.15), (200.0, 1.15)):
      with self.subTest(distance=distance):
        magnitude = 0.0055 * gain
        expected = math.sqrt(curve.comfort(magnitude) / magnitude + 0.6 * distance)
        envelope = evaluate(CurveProfile((0.0055,), (distance,), 100), curve, 60.0, far_gains=LIGHTNING_FAR_GAINS)
        self.assertAlmostEqual(envelope.speed_mps, expected)

  def test_invalid_profile_rejected_before_arithmetic(self):
    for curvatures, distances in [
      ((), ()),
      ((0.1,), ()),
      ((math.nan,), (0.0,)),
      ((0.1,), (-1.0,)),
      ((0.1,), (math.inf,)),
      ((0.1, 0.2), (1.0, 0.0)),
      ((0.1,) * 130, (0.0,) * 130),
    ]:
      with self.subTest(curvatures=curvatures, distances=distances):
        with self.assertRaises(ValueError):
          CurveProfile(curvatures, distances, 100)

  def test_model_extraction_checks_whole_profile_and_low_speed(self):
    model = SimpleNamespace(
      orientationRate=SimpleNamespace(z=[0.3, -0.3, 0.3]), velocity=SimpleNamespace(x=[0.0, 10.0, 2.99]), position=SimpleNamespace(x=[0.0, 10.0, 20.0])
    )
    profile = CurveProfile.from_model(model, 100)
    assert profile == CurveProfile((0.0, 0.03, 0.0), (0.0, 10.0, 20.0), 100, (0.0, 10.0, 2.99))
    model.velocity.x[1] = math.inf
    assert CurveProfile.from_model(model, 100) is None

  def test_vehicle_comfort_shape_replaces_the_learned_level(self):
    shape = ComfortShape((0.0026, 0.006), (2.0, 1.8))
    for curvature, expected in ((0.0, 2.0), (0.0026, 2.0), (0.0043, 1.9), (0.006, 1.8), (0.02, 1.8)):
      self.assertAlmostEqual(shape.comfort(curvature), expected)
    gentle = CurveProfile((0.0015,), (0.0,), 100)
    self.assertAlmostEqual(evaluate(gentle, shape, 40.0).speed_mps, math.sqrt(2.0 / 0.0015))
    assert evaluate(gentle, shape, 40.0).speed_mps > evaluate(gentle, LearnedCurve(), 40.0).speed_mps
    tight = CurveProfile((0.012,), (0.0,), 100)
    self.assertAlmostEqual(evaluate(tight, shape, 40.0).speed_mps, math.sqrt(1.8 / 0.012))
    invalid: tuple[Any, ...] = (((0.006, 0.0026), (2.0, 1.8)), ((0.0026,), (2.0, 1.8)), ((), ()), ((0.0026, 0.006), (2.0, 4.1)),
                                ((0.0026, 0.006), (2.0, 0.0)), ((0.0026, math.nan), (2.0, 1.8)), ([0.0026, 0.006], (2.0, 1.8)))
    for curvatures, lateral in invalid:
      with self.subTest(curvatures=curvatures, lateral=lateral):
        with self.assertRaises(ValueError):
          ComfortShape(curvatures, lateral)

  def test_plan_points_far_above_the_set_and_current_speed_are_skipped(self):
    curve = LearnedCurve()
    near = evaluate(CurveProfile((0.0, 0.01), (0.0, 100.0), 100), curve, 33.0)
    far = evaluate(CurveProfile((0.0, 0.0, 0.01), (0.0, 100.0, 200.0), 100), curve, 33.0)
    both = CurveProfile((0.0, 0.01, 0.01), (0.0, 100.0, 200.0), 100, (30.0, 30.0, 36.1))
    assert evaluate(both, curve, 33.0) == near
    lone = CurveProfile((0.0, 0.0, 0.01), (0.0, 100.0, 200.0), 100, (30.0, 30.0, 36.1))
    assert evaluate(lone, curve, 33.0) == Envelope(33.0, 0.0)
    assert evaluate(lone, curve, 33.2) == evaluate(CurveProfile(lone.curvatures, lone.distances, 100), curve, 33.2)
    assert evaluate(CurveProfile(lone.curvatures, lone.distances, 100, (30.0, 30.0, 36.0)), curve, 33.0) == far
    # A cruise ceiling below the current speed must not hide the bend the car is still approaching.
    slowing = CurveProfile((0.0, 0.0, 0.01), (0.0, 100.0, 200.0), 100, (30.0, 28.0, 26.0))
    limited = evaluate(slowing, curve, 20.0)
    assert limited == evaluate(CurveProfile(slowing.curvatures, slowing.distances, 100), curve, 20.0)
    assert limited.binding_distance_m == 200.0 and limited.speed_mps < 20.0
    bad_speeds: tuple[Any, ...] = ((30.0,), (30.0, 30.0, -1.0), (30.0, 30.0, math.nan), [30.0, 30.0, 30.0])
    for speeds in bad_speeds:
      with self.assertRaises(ValueError):
        CurveProfile(lone.curvatures, lone.distances, 100, speeds)

  def test_turn_back_plan_is_kept_up_to_the_first_point_that_returns(self):
    model = SimpleNamespace(orientationRate=SimpleNamespace(z=[0.0, 0.3, 0.6, 0.6, 0.6]), velocity=SimpleNamespace(x=[10.0, 10.0, 10.0, 10.0, 10.0]),
                            position=SimpleNamespace(x=[0.0, 20.0, 35.0, 34.0, 36.0]))
    assert CurveProfile.from_model(model, 100) == CurveProfile((0.0, 0.03, 0.06), (0.0, 20.0, 35.0), 100, (10.0, 10.0, 10.0))
    model.position.x = [0.0, 20.0, 35.0, 50.0, 60.0]
    whole = CurveProfile.from_model(model, 100)
    assert whole is not None and len(whole.distances) == 5 and whole.speeds == (10.0,) * 5
    for rejected in ([-1.0, 20.0, 35.0, 34.0, 36.0], [0.0, 20.0, 19.0, 34.0, 36.0], [0.0, 20.0, 35.0, 34.0, math.inf],
                     [0.0, 20.0, 35.0, 34.0, math.nan]):
      model.position.x = rejected
      assert CurveProfile.from_model(model, 100) is None

  def test_seed_rate_limits_and_exit_recovery(self):
    target = TargetFilter()
    previous = 32.0
    for _ in range(150):
      current = target.step(Envelope(15.0, 20.0), ego_mps=30.0, cruise_mps=35.0, dt=0.05)
      assert 0 <= previous - current <= 2.5 * 0.05 + 1e-12
      previous = current
    assert current < 15.1
    released = target.step(Envelope(35.0, 0.0), ego_mps=15.0, cruise_mps=35.0, dt=0.05)
    self.assertAlmostEqual(released - current, 3.0 * 0.05)

  def test_model_origin_roundoff_is_normalized_without_relaxing_future_geometry(self):
    model = SimpleNamespace(orientationRate=SimpleNamespace(z=[0.1, 0.2, 0.3]),
                            velocity=SimpleNamespace(x=[10.0, 10.0, 10.0]),
                            position=SimpleNamespace(x=[-6.64888977208733e-11, 10.0, 20.0]))
    profile = CurveProfile.from_model(model, 100)
    assert profile is not None
    self.assertEqual(profile.distances, (0.0, 10.0, 20.0))
    self.assertLess(model.position.x[0], 0.0)
    for distances in ([-1.0001e-6, 10.0, 20.0], [0.0, -1e-11, 20.0], [-1e-11, 9.0, 10.0, 9.5]):
      with self.subTest(distances=distances):
        model.position.x = distances
        self.assertIsNone(CurveProfile.from_model(model, 100))

  def test_driver_reduction_is_immediate_ceiling_and_clock_gap_resets(self):
    target = TargetFilter()
    target.step(Envelope(35.0, 0.0), ego_mps=30.0, cruise_mps=35.0, dt=0.05)
    assert target.step(Envelope(15.0, 0.0), ego_mps=30.0, cruise_mps=15.0, dt=0.05) == 15.0
    with self.assertRaises(ValueError):
      target.step(Envelope(15.0, 0.0), ego_mps=30.0, cruise_mps=35.0, dt=1.0)
    assert target.target is None

  def test_unknown_weather_cannot_enter_envelope(self):
    for weather in [-0.1, 1.1, math.nan, True]:
      with self.subTest(weather=weather):
        with self.assertRaises(ValueError):
          evaluate(CurveProfile((0.01,), (0.0,), 100), LearnedCurve(), 30.0, weather_reduction=weather)
