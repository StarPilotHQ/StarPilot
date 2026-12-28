"""Tests for Curve Speed Controller upgrades: presets, weight prior, slippery mode, offline pretrain, and map-ahead."""

import math
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from openpilot.common.params import Params
from openpilot.starpilot.curve_speed.actions import apply_learning, learning_snapshot
from openpilot.starpilot.curve_speed.extra_prefs import (
  COMFORT_KEY,
  COMFORT_SCALES,
  CurveExtraPrefs,
  ESP_LATCH_NS,
  FORD_SLIPPERY_TTL_NS,
  MAP_AHEAD_KEY,
  SLIPPERY_KEY,
  SLIPPERY_WEATHER_REDUCTION,
  extra_prefs_path,
  read_extra_prefs,
  read_ford_slippery_mode,
  write_extra_prefs,
  write_ford_slippery_mode,
)
from openpilot.starpilot.curve_speed.host import CurveHost
from openpilot.starpilot.curve_speed.learning import CURVATURES, LearnedCurve, prior_scale_for_mass
from openpilot.starpilot.curve_speed.map_preview import METERS_PER_DEG_LAT, map_ahead_preview, mapd_speed_cap, route_profile
from openpilot.starpilot.curve_speed.offline_trainer import discover_segments, train_from_events, train_from_recent_drives
from openpilot.starpilot.curve_speed.preferences import DOCUMENT_KEY, MASTER_KEY, PreferenceHost
from openpilot.starpilot.curve_speed.runtime import Frame, Runtime
from openpilot.starpilot.curve_speed.target import APPROACH_DECEL, CurveProfile, evaluate
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner
from openpilot.starpilot.ui.feature_settings_state import FeatureSettingsRequest, SettingLevel, row_change


NOW = 20_000_000_000


def _arc_points(radius_m: float, start_straight_m: float = 50.0, arc_length_m: float = 160.0,
                step_m: float = 10.0, lat0: float = 37.0, lon0: float = -122.0) -> list[tuple[float, float]]:
  cos_lat = math.cos(math.radians(lat0))
  xy: list[tuple[float, float]] = []
  s = 0.0
  while s < start_straight_m:
    xy.append((0.0, s))
    s += step_m
  arc_steps = int(arc_length_m / step_m)
  for k in range(arc_steps + 1):
    theta = (k * step_m) / radius_m
    x = radius_m * (1.0 - math.cos(theta))
    y = start_straight_m + radius_m * math.sin(theta)
    xy.append((x, y))
  return [(lat0 + y / METERS_PER_DEG_LAT, lon0 + x / (METERS_PER_DEG_LAT * cos_lat)) for x, y in xy]


class _Bus:
  def __init__(self, messages, now=NOW):
    self.messages = messages
    self.logMonoTime = dict.fromkeys(messages, now)
    self.valid = dict.fromkeys(messages, True)
    self.alive = dict.fromkeys(messages, True)

  def __getitem__(self, name):
    return self.messages[name]


def _straight_messages(now=NOW, *, esp_active=False):
  return {
    'modelV2': NS(orientationRate=NS(z=[0.0] * 33), velocity=NS(x=[25.0] * 33),
                  position=NS(x=[float(i * 5) for i in range(33)], y=[0.0] * 33), timestampEof=now),
    'carState': NS(vCruise=108.0, vEgo=25.0, canValid=True, canTimeout=False, leftBlinker=False,
                   rightBlinker=False, gasPressed=False, brakePressed=False, standstill=False,
                   espActive=esp_active, gearShifter='drive'),
    'carControl': NS(longActive=True),
    'controlsState': NS(curvature=0.0, forceDecel=False),
    'selfdriveState': NS(enabled=True),
    'radarState': NS(leadOne=NS(present=False, radar=True, dRel=80.0, vLead=25.0,
                                aLeadK=0.0, modelProb=1.0, yRel=0.0)),
    'deviceState': NS(started=True, startedMonoTime=1_000_000_000),
  }


def _curved_messages(now=NOW, *, esp_active=False):
  msgs = _straight_messages(now, esp_active=esp_active)
  msgs['modelV2'] = NS(orientationRate=NS(z=[0.25] * 33), velocity=NS(x=[25.0] * 33),
                       position=NS(x=[float(i * 5) for i in range(33)], y=[0.0] * 33), timestampEof=now)
  msgs['controlsState'] = NS(curvature=0.01, forceDecel=False)
  return msgs


class TestCurveUpgrades(unittest.TestCase):
  def test_weight_scaled_cold_start_prior_scales_heavy_vehicles_smoothly(self):
    from openpilot.starpilot.curve_speed.learning import PRIOR_MASS_MIN_SCALE
    self.assertEqual(prior_scale_for_mass(1350.0), 1.0)
    self.assertEqual(prior_scale_for_mass(1650.0), 1.0)
    self.assertAlmostEqual(prior_scale_for_mass(2350.0), PRIOR_MASS_MIN_SCALE, places=4)
    self.assertAlmostEqual(prior_scale_for_mass(2950.0), PRIOR_MASS_MIN_SCALE, places=4)
    aviator_scale = prior_scale_for_mass(2230.0)
    self.assertTrue(PRIOR_MASS_MIN_SCALE < aviator_scale < 1.0)

    light = LearnedCurve(prior_scale=1.0)
    heavy = LearnedCurve(prior_scale=aviator_scale)
    self.assertLess(heavy.comfort(0.01), light.comfort(0.01))
    self.assertAlmostEqual(heavy.comfort(0.01), light.comfort(0.01) * aviator_scale, places=3)

    # Real observed samples progressively override the heavy cold-start prior (respecting monotone fit).
    cold_comfort = heavy.comfort(0.01)
    for _ in range(300):
      heavy.observe(0.01, 2.95)
    self.assertGreater(heavy.comfort(0.01), cold_comfort + 0.1)
    for k in CURVATURES:
      if k >= 0.008:
        for _ in range(300):
          heavy.observe(k, 3.0)
    self.assertGreater(heavy.comfort(0.01), 2.7)

  def test_comfort_presets_scale_envelope_and_roundtrip_extra_prefs(self):
    curve = LearnedCurve()
    profile = CurveProfile((0.01,), (20.0,), NOW)
    relaxed = evaluate(profile, curve, 30.0, comfort_scale=COMFORT_SCALES['Relaxed']).speed_mps
    normal = evaluate(profile, curve, 30.0, comfort_scale=COMFORT_SCALES['Normal']).speed_mps
    spirited = evaluate(profile, curve, 30.0, comfort_scale=COMFORT_SCALES['Spirited']).speed_mps
    self.assertLess(relaxed, normal)
    self.assertLess(normal, spirited)

    with tempfile.TemporaryDirectory() as tmp:
      params = Params(tmp)
      initial = read_extra_prefs(params)
      self.assertTrue(initial.valid and initial.readable)
      self.assertEqual(initial.prefs, CurveExtraPrefs('Normal', True, True))
      self.assertTrue(write_extra_prefs(params, CurveExtraPrefs('Relaxed', False, True),
                                        expected=initial.raw, authorized=lambda: True))
      loaded = read_extra_prefs(params)
      self.assertTrue(loaded.valid)
      self.assertEqual(loaded.prefs, CurveExtraPrefs('Relaxed', False, True))
      # Stale expected bytes fail closed.
      self.assertFalse(write_extra_prefs(params, CurveExtraPrefs('Spirited', True, True),
                                         expected=None, authorized=lambda: True))
      # PreferenceHost propagates comfort scale, slippery, and map_ahead live.
      owner = PreferenceHost(params)
      self.addCleanup(owner.close)
      host = owner.make_host(replay=True, mass_kg=2230.0)
      self.assertAlmostEqual(host.runtime.comfort_scale, 0.85, places=4)
      self.assertFalse(host.slippery_enabled)
      self.assertTrue(host.runtime.map_ahead_enabled)
      self.assertLess(host.runtime.curve.comfort(0.01), LearnedCurve().comfort(0.01))

  def test_slippery_road_esp_latch_and_ford_cd6_mode(self):
    cp = NS(openpilotLongitudinalControl=True, pcmCruise=False, carFingerprint='LINCOLN_AVIATOR_MK2')
    host_dry = CurveHost(enabled=True, replay=True)
    host_wet = CurveHost(enabled=True, replay=True)

    sm_dry = _Bus(_curved_messages(NOW, esp_active=False), NOW)
    sm_wet = _Bus(_curved_messages(NOW, esp_active=True), NOW)
    dry_speed = host_dry.sample(sm_dry, cp, NOW, follow_time_s=1.45).candidate_mps
    wet_speed = host_wet.sample(sm_wet, cp, NOW, follow_time_s=1.45).candidate_mps
    assert dry_speed is not None and wet_speed is not None
    self.assertLess(wet_speed, dry_speed)
    self.assertAlmostEqual(host_wet.active_weather_reduction, SLIPPERY_WEATHER_REDUCTION, places=4)

    # ESP clears next tick -> 10-minute latch stays active until expiry.
    sm_wet.messages['carState'].espActive = False
    t2 = NOW + 50_000_000
    sm_wet.logMonoTime = dict.fromkeys(sm_wet.messages, t2)
    sm_wet.messages['modelV2'].timestampEof = t2
    latched_speed = host_wet.sample(sm_wet, cp, t2, follow_time_s=1.45).candidate_mps
    assert latched_speed is not None
    self.assertAlmostEqual(latched_speed, wet_speed, places=4)

    # Turning slippery_enabled off clears latch immediately.
    host_wet.slippery_enabled = False
    t3 = t2 + 50_000_000
    sm_wet.logMonoTime = dict.fromkeys(sm_wet.messages, t3)
    sm_wet.messages['modelV2'].timestampEof = t3
    cleared_speed = host_wet.sample(sm_wet, cp, t3, follow_time_s=1.45).candidate_mps
    assert cleared_speed is not None
    self.assertAlmostEqual(cleared_speed, dry_speed, places=4)
    self.assertGreater(ESP_LATCH_NS, 0)

    # Ford CD6 IPC bridge respects freshness TTL and fail-closed on stale/expired state.
    with tempfile.TemporaryDirectory() as tmp:
      state_path = Path(tmp) / 'ford-slippery.json'
      write_ford_slippery_mode(True, NOW, path=state_path)
      self.assertTrue(read_ford_slippery_mode(NOW + 1_000_000_000, path=state_path))
      self.assertFalse(read_ford_slippery_mode(NOW + FORD_SLIPPERY_TTL_NS + 1, path=state_path))
      write_ford_slippery_mode(False, NOW + 2_000_000_000, path=state_path)
      self.assertFalse(read_ford_slippery_mode(NOW + 2_500_000_000, path=state_path))

  def test_map_ahead_menger_curvature_median_filter_and_mapd_fusion(self):
    # 1. Exact Menger curvature on a synthetic 100 m radius arc (kappa = 0.01) 50-210 m ahead.
    arc = _arc_points(100.0, start_straight_m=50.0, arc_length_m=180.0, step_m=10.0)
    prof = route_profile(arc, observed_ns=NOW)
    self.assertIsNotNone(prof)
    assert prof is not None
    self.assertAlmostEqual(max(prof.curvatures), 0.01, delta=0.001)

    # 2. Straight road with a single GPS spike is cleanly filtered out by 3-point median.
    straight = [(37.0 + i * 10.0 / METERS_PER_DEG_LAT, -122.0) for i in range(30)]
    straight[10] = (straight[10][0], -122.0 + 15.0 / (METERS_PER_DEG_LAT * math.cos(math.radians(37.0))))
    self.assertIsNone(route_profile(straight, observed_ns=NOW))

    # 3. mapdOut curve speed & advisory speed caps work when fresh and fail closed when stale/noMatch.
    sm = _Bus({
      **_straight_messages(NOW),
      'mapdOut': NS(tileLoaded=True, roadStatus='matchedLimit', mapCurveSpeed=18.0,
                    nextAdvisorySpeed=14.0, nextAdvisorySpeedDistance=40.0),
    }, NOW)
    cap = mapd_speed_cap(sm, boot_now_ns=NOW + 1_000_000_000)
    self.assertIsNotNone(cap)
    assert cap is not None
    expected_adv = math.sqrt(14.0**2 + 2 * APPROACH_DECEL * 40.0)
    self.assertAlmostEqual(cap, min(18.0, expected_adv), places=4)
    # Stale mapdOut fails closed.
    self.assertIsNone(mapd_speed_cap(sm, boot_now_ns=NOW + 10_000_000_000))
    sm.messages['mapdOut'].roadStatus = 'noMatch'
    self.assertIsNone(mapd_speed_cap(sm, boot_now_ns=NOW + 1_000_000_000))

    # 4. End-to-end map-ahead fusion anchors ego onto the route (GPS or remainingDistance),
    #    fails closed when unanchored/off-route, ignores passed trip-origin curves, slows early
    #    on a straight camera view when route curves ahead, and NEVER raises speed above vision.
    sm_unanchored = _Bus({
      **_straight_messages(NOW),
      'starpilotNavigation': NS(navigation=NS(
        version=2, enabled=True, controlValid=True, status='guiding', sessionId='s1', revision='r1',
        frameMonoTime=NOW - 100_000_000, startedMonoTime=1_000_000_000, locationMonoTime=NOW - 100_000_000,
        route=[NS(latitude=lat, longitude=lon) for lat, lon in arc],
      )),
    }, NOW)
    # Without GPS or remainingDistanceMeters, map_ahead_preview MUST fail closed (never assume route[0]!).
    self.assertIsNone(map_ahead_preview(sm_unanchored, NOW, model_ns=NOW)[0])

    # With fresh phoneGps anchored near arc[0], map_ahead_preview extracts the upcoming curve cleanly.
    sm_nav = _Bus({
      **_straight_messages(NOW),
      'starpilotNavigation': NS(
        navigation=NS(
          version=2, enabled=True, controlValid=True, status='guiding', sessionId='s1', revision='r1',
          frameMonoTime=NOW - 100_000_000, startedMonoTime=1_000_000_000, locationMonoTime=NOW - 100_000_000,
          route=[NS(latitude=lat, longitude=lon) for lat, lon in arc],
        ),
        phoneGps=NS(valid=True, latitude=arc[0][0], longitude=arc[0][1], sourceMonoTime=NOW - 100_000_000),
      ),
    }, NOW)
    nav_prof, _ = map_ahead_preview(sm_nav, NOW, model_ns=NOW)
    self.assertIsNotNone(nav_prof)

    # Off-route GPS (> 60 m laterally) fails closed.
    sm_off_route = _Bus({
      **_straight_messages(NOW),
      'starpilotNavigation': NS(
        navigation=NS(
          version=2, enabled=True, controlValid=True, status='guiding', sessionId='s1', revision='r1',
          frameMonoTime=NOW - 100_000_000, startedMonoTime=1_000_000_000, locationMonoTime=NOW - 100_000_000,
          route=[NS(latitude=lat, longitude=lon) for lat, lon in arc],
        ),
        phoneGps=NS(valid=True, latitude=arc[0][0], longitude=arc[0][1] + 0.01, sourceMonoTime=NOW - 100_000_000),
      ),
    }, NOW)
    self.assertIsNone(map_ahead_preview(sm_off_route, NOW, model_ns=NOW)[0])

    # Mid-route anchoring: curve at trip origin (first 230 m) followed by 600 m straight;
    # ego at 300 m along route must NOT brake for the trip-origin curve behind it!
    tail_lat, tail_lon = arc[-1]
    long_route = list(arc) + [(tail_lat + (i + 1) * 10.0 / METERS_PER_DEG_LAT, tail_lon) for i in range(60)]
    sm_mid = _Bus({
      **_straight_messages(NOW),
      'starpilotNavigation': NS(
        navigation=NS(
          version=2, enabled=True, controlValid=True, status='guiding', sessionId='s1', revision='r1',
          frameMonoTime=NOW - 100_000_000, startedMonoTime=1_000_000_000, locationMonoTime=NOW - 100_000_000,
          route=[NS(latitude=lat, longitude=lon) for lat, lon in long_route],
        ),
        phoneGps=NS(valid=True, latitude=long_route[len(arc) + 5][0], longitude=long_route[len(arc) + 5][1],
                    sourceMonoTime=NOW - 100_000_000),
      ),
    }, NOW)
    self.assertIsNone(map_ahead_preview(sm_mid, NOW, model_ns=NOW)[0])

    # mapdOut advisorySpeed (shadow mode), sharp < MIN_SPEED clamp, and apex-only weather/comfort scaling.
    sm_adv = _Bus({
      **_straight_messages(NOW),
      'mapdOut': NS(tileLoaded=True, roadStatus='matchedLimit', mapCurveSpeed=0.0,
                    advisorySpeed=4.0, nextAdvisorySpeed=10.0, nextAdvisorySpeedDistance=100.0),
    }, NOW)
    from openpilot.starpilot.curve_speed.target import MIN_SPEED
    cap_sharp = mapd_speed_cap(sm_adv, boot_now_ns=NOW + 1_000_000_000)
    assert cap_sharp is not None
    self.assertAlmostEqual(cap_sharp, MIN_SPEED, places=4)  # Clamped to MIN_SPEED instead of dropped to None!
    sm_next_only = _Bus({
      **_straight_messages(NOW),
      'mapdOut': NS(tileLoaded=True, roadStatus='matchedLimit', mapCurveSpeed=0.0,
                    advisorySpeed=0.0, nextAdvisorySpeed=14.0, nextAdvisorySpeedDistance=100.0),
    }, NOW)
    cap_wet = mapd_speed_cap(sm_next_only, boot_now_ns=NOW + 1_000_000_000, comfort_scale=0.85, weather_reduction=0.25)
    expected_apex_wet = 14.0 * math.sqrt(0.85 * 0.75)
    assert cap_wet is not None
    self.assertAlmostEqual(cap_wet, math.sqrt(expected_apex_wet ** 2 + 2.0 * APPROACH_DECEL * 100.0), places=4)

    cp = NS(openpilotLongitudinalControl=True, pcmCruise=False)
    host = CurveHost(enabled=True, replay=True)
    res_ahead = host.sample(sm_nav, cp, NOW, follow_time_s=1.45)
    self.assertIsNotNone(res_ahead.candidate_mps)
    assert res_ahead.candidate_mps is not None
    self.assertLess(res_ahead.candidate_mps, 30.0)  # Lowered below 108 km/h cruise!

    # Disabling map_ahead restores unconstrained straight cruise.
    host_off = CurveHost(enabled=True, replay=True)
    host_off.runtime.map_ahead_enabled = False
    res_off = host_off.sample(sm_nav, cp, NOW, follow_time_s=1.45)
    self.assertAlmostEqual(res_off.candidate_mps, 30.0, places=4)

    # Map-ahead can NEVER raise above vision's lower speed ceiling.
    rt = Runtime(enabled=True)
    tight_vision = CurveProfile((0.02,), (10.0,), NOW)
    gentle_map = CurveProfile((0.002,), (100.0,), NOW)
    res_v = rt.step(Frame(NOW, NOW, True, tight_vision, True, True, True, False, 30.0, 25.0, 0.0, False, False, False, False))
    rt2 = Runtime(enabled=True)
    res_vm = rt2.step(Frame(NOW, NOW, True, tight_vision, True, True, True, False, 30.0, 25.0, 0.0, False, False, False, False,
                            map_profile=gentle_map, map_speed_cap_mps=28.0))
    self.assertEqual(res_v.candidate_mps, res_vm.candidate_mps)

  def test_offline_trainer_filtering_discovery_and_parked_pretrain_action(self):
    def make_event(which_name, t_ns, **payload):
      return NS(which=lambda w=which_name: w, logMonoTime=t_ns, **{which_name: NS(**payload)})

    # Build a synthetic segment: 2.5 s manual clean cornering (lat_accel = 0.008 * 18^2 = 2.592 m/s^2)
    # plus rejected frames (engaged cruise, close lead, blinker on).
    events = []
    for i in range(60):  # 3.0 s @ 20 Hz
      t = 1_000_000_000 + i * 50_000_000
      events.append(make_event('carControl', t, longActive=False))
      events.append(make_event('controlsState', t, curvature=0.008))
      events.append(make_event('radarState', t, leadOne=NS(present=False, dRel=100.0)))
      events.append(make_event('carState', t, canValid=True, canTimeout=False, vEgo=18.0, aEgo=0.0,
                               leftBlinker=False, rightBlinker=False, gasPressed=False, brakePressed=False))
    # Add 40 ticks with lead present -> must NOT add samples.
    for i in range(60, 100):
      t = 1_000_000_000 + i * 50_000_000
      events.append(make_event('carControl', t, longActive=False))
      events.append(make_event('controlsState', t, curvature=0.015))
      events.append(make_event('radarState', t, leadOne=NS(present=True, dRel=20.0)))
      events.append(make_event('carState', t, canValid=True, canTimeout=False, vEgo=18.0, aEgo=0.0,
                               leftBlinker=False, rightBlinker=False, gasPressed=False, brakePressed=False))
    # Add 40 ticks with openpilot long active and no pedal -> must NOT add samples.
    for i in range(100, 140):
      t = 1_000_000_000 + i * 50_000_000
      events.append(make_event('carControl', t, longActive=True))
      events.append(make_event('controlsState', t, curvature=0.015))
      events.append(make_event('radarState', t, leadOne=NS(present=False, dRel=100.0)))
      events.append(make_event('carState', t, canValid=True, canTimeout=False, vEgo=18.0, aEgo=0.0,
                               leftBlinker=False, rightBlinker=False, gasPressed=False, brakePressed=False))

    curve = LearnedCurve()
    added = train_from_events(events, curve)
    self.assertGreater(added, 5)
    self.assertEqual(len(curve.document()['buckets']), 1)  # Only the 0.008 manual curve bucket!

    # Segment discovery skips active .lock segments, prefers fast qlog over rlog, and falls back to rlog.
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      locked = root / 'seg_active'
      locked.mkdir()
      (locked / '.lock').write_bytes(b'')
      (locked / 'qlog.zst').write_bytes(b'abc')

      closed_q = root / 'seg_closed_q'
      closed_q.mkdir()
      (closed_q / 'qlog.zst').write_bytes(b'q')
      (closed_q / 'rlog.zst').write_bytes(b'r')

      closed_r = root / 'seg_closed_r'
      closed_r.mkdir()
      (closed_r / 'rlog.zst').write_bytes(b'r2')

      found = discover_segments(root)
      self.assertEqual(set(found), {closed_q / 'qlog.zst', closed_r / 'rlog.zst'})

      res = train_from_recent_drives(root, events_loader=lambda _p: events)
      self.assertEqual(res.segments_scanned, 2)
      self.assertEqual(res.samples_added, added * 2)
      self.assertGreater(res.curve.progress, 0.0)

      # Parked apply_learning('curve_pretrain') commits atomically & respects active lease.
      params_dir = root / 'params'
      params_dir.mkdir()
      params = Params(str(params_dir))
      snap = learning_snapshot(params)
      self.assertTrue(snap.pretrainable)
      self.assertFalse(snap.resettable)

      # Active PreferenceHost lease blocks curve_pretrain.
      owner = PreferenceHost(params)
      owner.make_host(replay=True)
      blocked = apply_learning(params, 'curve_pretrain', snap.sources, authorized=lambda: True,
                               log_root=root, events_loader=lambda _p: events)
      self.assertFalse(blocked.committed)
      self.assertEqual(blocked.reason, 'learning_active')
      owner.close()

      # After lease closes, pretrain commits and updates progress.
      committed = apply_learning(params, 'curve_pretrain', snap.sources, authorized=lambda: True,
                                 log_root=root, events_loader=lambda _p: events)
      self.assertTrue(committed.committed)
      self.assertEqual(committed.reason, 'saved')
      after = learning_snapshot(params)
      self.assertTrue(after.has_samples and after.resettable)
      assert after.progress is not None
      self.assertGreater(after.progress, 0.0)
      self.assertIsNotNone(params.get(DOCUMENT_KEY))

      # Empty log directory returns no_recent_curves without modifying params.
      empty_logs = root / 'empty_logs'
      empty_logs.mkdir()
      snap2 = learning_snapshot(params)
      no_curves = apply_learning(params, 'curve_pretrain', snap2.sources, authorized=lambda: True,
                                 log_root=empty_logs, events_loader=lambda _p: [])
      self.assertFalse(no_curves.committed)
      self.assertEqual(no_curves.reason, 'no_recent_curves')

  def test_ui_owner_exposes_simple_curve_controls_applies_and_repairs(self):
    with tempfile.TemporaryDirectory() as tmp:
      params = Params(tmp)
      cp = NS(carFingerprint='LINCOLN_AVIATOR_MK2', openpilotLongitudinalControl=True,
              passive=False, dashcamOnly=False, notCar=False)
      owner = FeatureSettingsOwner(params, lambda _g: True,
                                   vehicle_fingerprint=lambda: 'LINCOLN_AVIATOR_MK2',
                                   vehicle_params=lambda: cp)
      state = owner.snapshot('curve', parked=True, system_long=True, lateral_context=True, metric=False)
      self.assertTrue(all(state.row_level(row) == SettingLevel.SIMPLE for row in state.rows))
      rows = {row.key: row for row in state.rows if row.key}
      for key in (COMFORT_KEY, SLIPPERY_KEY, MAP_AHEAD_KEY, 'curve_pretrain', 'curve_reset'):
        self.assertIn(key, rows)
      self.assertEqual(rows[COMFORT_KEY].value, 'Normal')
      self.assertEqual(rows[SLIPPERY_KEY].value, 'On')
      self.assertEqual(rows[MAP_AHEAD_KEY].value, 'On')
      self.assertTrue(rows['curve_pretrain'].available)

      # Apply comfort -> Spirited, slippery -> Off, map_ahead -> Off.
      _req = row_change(rows[COMFORT_KEY], 1)
      assert _req is not None
      self.assertTrue(owner.apply(_req))
      rows2 = {row.key: row for row in owner.snapshot('curve', parked=True, system_long=True, lateral_context=True, metric=False).rows if row.key}
      self.assertEqual(rows2[COMFORT_KEY].value, 'Spirited')
      _req = row_change(rows2[SLIPPERY_KEY], 1)
      assert _req is not None
      self.assertTrue(owner.apply(_req))
      rows3 = {row.key: row for row in owner.snapshot('curve', parked=True, system_long=True, lateral_context=True, metric=False).rows if row.key}
      self.assertEqual(rows3[SLIPPERY_KEY].value, 'Off')
      _req = row_change(rows3[MAP_AHEAD_KEY], 1)
      assert _req is not None
      self.assertTrue(owner.apply(_req))
      rows4 = {row.key: row for row in owner.snapshot('curve', parked=True, system_long=True, lateral_context=True, metric=False).rows if row.key}
      self.assertEqual(rows4[MAP_AHEAD_KEY].value, 'Off')

      # While driving (parked=False), curve_pretrain is unavailable while live toggles remain available.
      driving = {row.key: row for row in owner.snapshot('curve', parked=False, system_long=True, lateral_context=True, metric=False,
                                                        configure_while_driving=True).rows if row.key}
      self.assertFalse(driving['curve_pretrain'].available)
      self.assertTrue(driving[COMFORT_KEY].available)

      # Corrupt extra_prefs file shows repairable state and repairs cleanly to Normal.
      extra_prefs_path(params).write_bytes(b'{corrupt')
      broken = {row.key: row for row in owner.snapshot('curve', parked=True, system_long=True, lateral_context=True, metric=False).rows if row.key}
      self.assertEqual(broken[COMFORT_KEY].value, 'Invalid saved value')
      self.assertEqual(broken[COMFORT_KEY].repair_value, 'Normal')
      _req = row_change(broken[COMFORT_KEY], 1)
      assert _req is not None
      self.assertTrue(owner.apply(_req))
      self.assertTrue(read_extra_prefs(params).valid)

      # curve_pretrain requires confirmation and delegates to apply_learning.
      fresh = {row.key: row for row in owner.snapshot('curve', parked=True, system_long=True, lateral_context=True, metric=False).rows if row.key}
      req_unconfirmed = FeatureSettingsRequest('curve_pretrain', fresh['curve_pretrain'].source, 'confirm',
                                               confirmation=False, vehicle_fingerprint='LINCOLN_AVIATOR_MK2',
                                               dependencies=fresh['curve_pretrain'].dependencies)
      self.assertFalse(owner.apply(req_unconfirmed))
      with patch('openpilot.starpilot.ui.feature_settings_owner.apply_learning') as mocked:
        mocked.return_value = NS(committed=True, reason='saved')
        req_confirmed = FeatureSettingsRequest('curve_pretrain', fresh['curve_pretrain'].source, 'confirm',
                                               confirmation=True, vehicle_fingerprint='LINCOLN_AVIATOR_MK2',
                                               dependencies=fresh['curve_pretrain'].dependencies)
        self.assertTrue(owner.apply(req_confirmed))
        mocked.assert_called_once()

      # Master key sanity: CurveSpeedController remains intact.
      params.put_bool(MASTER_KEY, True, block=True)
      self.assertTrue(params.get_bool(MASTER_KEY))


if __name__ == '__main__':
  unittest.main()
