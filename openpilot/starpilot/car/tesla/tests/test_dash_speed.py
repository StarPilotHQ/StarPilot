"""Tesla dash speed match: learned per car, so the dash shows the set speed on any Tesla."""
import copy
import json
import math
import random

import pytest

from openpilot.starpilot.car.tesla import dash_speed as ds
from openpilot.starpilot.car.tesla.dash_speed import MIN_SAMPLES, MPH_TO_MS, DashSpeed


def dash_mph(true_mph, ratio, rounding):
  shown = true_mph * (1 + ratio)
  return math.floor(shown) if rounding == 'floor' else math.floor(shown + .5)


def drive(learner, set_mph, ratio, rounding, seconds=60, rng=None):
  """Hold the learner's target at a set speed for a while, as cruise does: a little wander around the target."""
  rng = rng or random.Random(1)
  for _ in range(int(seconds * 20)):
    true_mph = learner.planner_target(set_mph * MPH_TO_MS) / MPH_TO_MS + rng.uniform(-0.6, 0.6)
    learner.observe(true_mph * MPH_TO_MS, dash_mph(true_mph, ratio, rounding) * MPH_TO_MS, 0.0)


def shown_at_target(learner, set_mph, ratio, rounding):
  return dash_mph(learner.planner_target(set_mph * MPH_TO_MS) / MPH_TO_MS, ratio, rounding)


def test_nothing_changes_before_anything_is_learned(tmp_path):
  learner = DashSpeed('VIN1', tmp_path / 'd.json')
  for mph in (5, 20, 45, 77, 90):
    assert learner.planner_target(mph * MPH_TO_MS) == mph * MPH_TO_MS
  assert learner.overread_mps(30.) == 0.


def test_measured_model_3_77_set_is_76_1_true(tmp_path):
  # A measured Model 3 over-read: +0.93 mph at 77 (+0.87 mph over 70-79 mph).
  learner = DashSpeed('VIN1', tmp_path / 'd.json')
  drive(learner, 77, 0.012, 'round', seconds=120)
  target_mph = learner.planner_target(77 * MPH_TO_MS) / MPH_TO_MS
  assert 75.9 < target_mph < 76.4
  assert shown_at_target(learner, 77, 0.012, 'round') == 77


@pytest.mark.parametrize('ratio', [0.005, 0.012, 0.025])
@pytest.mark.parametrize('rounding', ['round', 'floor'])
def test_any_car_ends_up_showing_the_set_speed(tmp_path, ratio, rounding):
  # Each car's over-read and the dash's rounding are unknown to the learner; after some driving at each speed the
  # dash shows the set speed (the closed loop of hold -> dash -> learn).
  learner = DashSpeed('VIN1', tmp_path / 'd.json')
  rng = random.Random(7)
  speeds = (25, 30, 40, 50, 60, 70, 77, 80)
  for _ in range(3):
    for mph in speeds:
      drive(learner, mph, ratio, rounding, seconds=40, rng=rng)
  for mph in speeds:
    assert shown_at_target(learner, mph, ratio, rounding) == mph, (mph, ratio, rounding)


def test_never_raises_the_speed_and_is_capped(tmp_path):
  learner = DashSpeed('VIN1', tmp_path / 'd.json')
  # a dash under-reading (impossible on a real car) teaches nothing that raises the speed
  for _ in range(2000):
    learner.observe(30.0, 29.8, 0.0)
  assert learner.planner_target(30.0) == 30.0
  # a wildly over-reading dash is rejected sample by sample
  learner = DashSpeed('VIN2', tmp_path / 'e.json')
  for _ in range(2000):
    learner.observe(30.0, 33.0, 0.0)
  assert learner.learned() == []
  # within the sample gate, the correction is still capped at 3 % + 1 mph
  band = ds._band(30.0)
  assert band is not None
  learner.bands[band] = [ds.MIN_SAMPLES, 30.0, 5.0]
  assert learner.planner_target(30.0) >= 30.0 - (ds.MAX_RATIO * 30.0 + ds.MAX_EXTRA_MPS) - 1e-6


def test_only_steady_driving_counts(tmp_path):
  learner = DashSpeed('VIN1', tmp_path / 'd.json')
  for _ in range(5000):
    learner.observe(30.0, 30.4, 0.5)                  # accelerating
    learner.observe(30.0, 30.4, 0.0, standstill=True)
    learner.observe(30.0, 30.0, 0.0)                  # the port's fallback (dash unknown): exactly vEgo
    learner.observe(1.0, 1.5, 0.0)                    # below the lowest band
  assert learner.learned() == []


def test_a_band_needs_half_a_minute(tmp_path):
  learner = DashSpeed('VIN1', tmp_path / 'd.json')
  for _ in range(ds.MIN_SAMPLES - 1):
    learner.observe(30.0, 30.4, 0.0)
  assert learner.learned() == []
  learner.observe(30.0, 30.4, 0.0)
  assert learner.learned() == [(pytest.approx(30.0), pytest.approx(0.4))]


def test_low_speed_is_left_alone(tmp_path):
  learner = DashSpeed('VIN1', tmp_path / 'd.json')
  for _ in range(ds.MIN_SAMPLES):
    learner.observe(6.0, 6.2, 0.0)
  assert learner.planner_target(9 * MPH_TO_MS) == 9 * MPH_TO_MS


def test_saved_per_car(tmp_path):
  path = tmp_path / 'd.json'
  learner = DashSpeed('VIN1', path, now_s=0.)
  drive(learner, 60, 0.012, 'round')
  assert not learner.maybe_save(10.), 'not saved more often than every two minutes'
  assert learner.maybe_save(200.)
  again = DashSpeed('VIN1', path)
  assert again.learned() == learner.learned()
  other_car = DashSpeed('VIN2', path)
  assert other_car.learned() == [], 'another car starts afresh'


def test_a_damaged_file_is_ignored(tmp_path):
  path = tmp_path / 'd.json'
  path.write_text('{"version": 1, "vin": "VIN1", "bands": [[1, 2]]}')
  assert DashSpeed('VIN1', path).learned() == []
  path.write_text('not json')
  assert DashSpeed('VIN1', path).learned() == []


def test_a_saved_band_outside_its_speeds_is_ignored(tmp_path):
  path = tmp_path / 'd.json'
  good = [[MIN_SAMPLES, ds.BAND_MIN_MPS + (i + .5) * ds.BAND_MPS, 0.1] for i in range(ds.BANDS)]
  path.write_text(json.dumps({'version': ds.VERSION, 'vin': 'VIN1', 'bands': good}))
  assert len(DashSpeed('VIN1', path).learned()) == ds.BANDS
  # a mean speed of 0, or two bands at one speed (12 m/s, the edge between bands 1 and 2): a division by zero when used
  for band, mean in ((1, 0.0), (1, 12.0)):
    bad = copy.deepcopy(good)
    bad[band][1] = mean
    path.write_text(json.dumps({'version': ds.VERSION, 'vin': 'VIN1', 'bands': bad}))
    learner = DashSpeed('VIN1', path)
    assert learner.learned() == []
    assert learner.planner_target(30.) == 30.


def test_without_a_vin_nothing_is_read_or_saved(tmp_path):
  path = tmp_path / 'd.json'
  learner = DashSpeed('VIN1', path, now_s=0.)
  drive(learner, 60, 0.012, 'round')
  assert learner.maybe_save(200.)
  blank = DashSpeed('', path, now_s=0.)
  assert blank.learned() == [], "another car's file is never read"
  drive(blank, 60, 0.012, 'round')
  assert blank.learned() and not blank.maybe_save(1000.)


def test_only_the_modern_tesla_port_with_comma_speed_control():
  class CP:
    carFingerprint = 'TESLA_MODEL_3'
    openpilotLongitudinalControl = True
  assert ds.enabled(CP)
  CP.openpilotLongitudinalControl = False
  assert not ds.enabled(CP)
  CP.openpilotLongitudinalControl, CP.carFingerprint = True, 'TESLA_MODEL_S_HW1'
  assert not ds.enabled(CP)


def test_the_file_is_kept_per_vin_or_per_fingerprint_without_one(tmp_path):
  class CP:
    carVin = '5YJ3E1EA0KF000001'
    carFingerprint = 'TESLA_MODEL_3'
  assert ds.car_key(CP) == '5YJ3E1EA0KF000001'
  for unread in ('0' * 17, '', None):  # openpilot reports 17 zeros when the car doesn't answer the VIN query
    CP.carVin = unread
    assert ds.car_key(CP) == 'fingerprint:TESLA_MODEL_3', unread
  CP.carFingerprint = 'TESLA_MODEL_Y'
  assert ds.car_key(CP) == 'fingerprint:TESLA_MODEL_Y', 'another model starts afresh'
  CP.carFingerprint = ''
  assert ds.car_key(CP) == ''
  path = tmp_path / 'd.json'
  learner = DashSpeed('fingerprint:TESLA_MODEL_3', path, now_s=0.)
  drive(learner, 60, 0.012, 'round')
  assert learner.maybe_save(200.)
  assert DashSpeed('fingerprint:TESLA_MODEL_3', path).learned() == learner.learned()
  assert DashSpeed('fingerprint:TESLA_MODEL_Y', path).learned() == []


def test_planner_checks_compare_with_the_dash_corrected_speed():
  """On a Tesla the dash correction moves v_cruise below v_cruise_kph * KPH_TO_MS, so a planner check for "the target
  is the driver's own speed" must compare with selected_mps, or it never passes on a Tesla."""
  import inspect
  from openpilot.selfdrive.controls.lib import longitudinal_planner
  source = inspect.getsource(longitudinal_planner)
  assert 'v_cruise == v_cruise_kph * CV.KPH_TO_MS' not in source, 'compare with selected_mps instead'
