"""Jeep WK2 2019 alpha long: radar-assisted lead refinement and stationary-object creep cap."""
import math
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from hypothesis import given, settings, strategies as st
from opendbc.car.chrysler.values import CAR

from openpilot.starpilot.car.chrysler import radar, stationary_object as so

NOW = 10_000_000_000
PATH_X = [float(i * 3) for i in range(33)]
STRAIGHT_Y = [0.] * 33


def wk2_cp(**kw):
  base = {'brand': 'chrysler', 'carFingerprint': CAR.JEEP_GRAND_CHEROKEE_2019, 'openpilotLongitudinalControl': True,
          'radarUnavailable': False}
  base.update(kw)
  return NS(**base)


def stopped(track_id, d, y=0., v_ego=5.):
  return so.Obstacle(track_id, d, y, -v_ego)


def model_lead(x, y=0., v=0., prob=0.9):
  return NS(prob=prob, x=[x], y=[y], v=[v])


class TestGating(unittest.TestCase):
  def test_only_wk2_alpha_long_with_radar(self):
    self.assertIsNotNone(so.owner_for(wk2_cp(), 6.))
    self.assertTrue(radar.enabled_for(wk2_cp()))
    for cp in (wk2_cp(openpilotLongitudinalControl=False), wk2_cp(radarUnavailable=True),
               wk2_cp(carFingerprint=CAR.JEEP_GRAND_CHEROKEE), wk2_cp(carFingerprint=CAR.CHRYSLER_PACIFICA_2020),
               wk2_cp(brand='ford'), NS()):
      self.assertIsNone(so.owner_for(cp, 6.))
      self.assertFalse(radar.enabled_for(cp))


class TestStationaryObjectCap(unittest.TestCase):
  def run_frames(self, cap, obstacles, v_ego=5., n=so.PERSIST_FRAMES, path_y=STRAIGHT_Y, vision_lead=None):
    out = None
    for _ in range(n):
      out = cap.update(obstacles, PATH_X, path_y, v_ego, True, vision_lead=vision_lead)
    return out

  def test_in_path_stopped_car_caps_after_persistence(self):
    cap = so.StationaryObjectCap(6.)
    for _ in range(so.PERSIST_FRAMES - 1):
      self.assertIsNone(cap.update([stopped(1, 40.)], PATH_X, STRAIGHT_Y, 5., True))
    a = cap.update([stopped(1, 40.)], PATH_X, STRAIGHT_Y, 5., True)
    self.assertIsNotNone(a)
    self.assertGreaterEqual(a, 0.)
    self.assertLessEqual(a, so.CREEP_ACCEL_V[-1])

  def test_creep_profile_brakes_when_the_stop_gap_would_be_missed(self):
    caps = [so.creep_cap(d, 5., 6.) for d in (50., 30., 20., 10.)]
    self.assertEqual(caps, sorted(caps, reverse=True))
    self.assertGreater(so.creep_cap(50., 5., 6.), 0.)
    self.assertLess(so.creep_cap(10., 5., 6.), 0.)
    self.assertGreaterEqual(so.creep_cap(10., 5., 6.), -so.COMFORT_DECEL)
    self.assertEqual(so.creep_cap(6., 0., 6.), 0.)

  def test_vision_confirmed_stopped_car_inside_the_gap_brakes(self):
    cap = so.StationaryObjectCap(6.)
    lead = model_lead(x=8. + so.RADAR_TO_CAMERA, v=0.)
    braking = self.run_frames(cap, [stopped(1, 8., v_ego=8.)], v_ego=8., vision_lead=lead)
    self.assertIsNotNone(braking)
    self.assertLess(braking, 0.)
    self.assertGreaterEqual(braking, -so.COMFORT_DECEL)

  def test_radar_only_stopped_car_holds_acceleration_but_never_brakes(self):
    far_lead = model_lead(x=40., v=8.)  # model follows a moving car further out
    for lead in (None, model_lead(x=8. + so.RADAR_TO_CAMERA, v=0., prob=0.3), far_lead):
      cap = so.StationaryObjectCap(6.)
      self.assertEqual(self.run_frames(cap, [stopped(1, 8., v_ego=2.)], v_ego=2., vision_lead=lead), 0.)

  def test_close_radar_only_clutter_at_speed_is_ignored(self):
    # 2026-11-28: stationary returns 2-9 m ahead at 12.5 m/s with no vision lead were passed over.
    for d in (3., 9., 24.):
      self.assertIsNone(self.run_frames(so.StationaryObjectCap(6.), [stopped(1, d, v_ego=12.5)], v_ego=12.5), d)
    # A clutter return does not hide a farther stopped car.
    obstacles = [stopped(1, 5., v_ego=12.5), stopped(2, 45., v_ego=12.5)]
    cap = so.StationaryObjectCap(6.)
    self.assertIsNotNone(self.run_frames(cap, obstacles, v_ego=12.5))
    self.assertEqual(cap.last_track_id, 2)
    # The camera confirming the close object still lets the cap act on it.
    lead = model_lead(x=9. + so.RADAR_TO_CAMERA, v=0.)
    self.assertLess(self.run_frames(so.StationaryObjectCap(6.), [stopped(1, 9., v_ego=12.5)], v_ego=12.5,
                                    vision_lead=lead), 0.)
    # Far away the creep cap is positive and unaffected by vision.
    self.assertGreater(self.run_frames(so.StationaryObjectCap(6.), [stopped(1, 40.)]), 0.)

  def test_ignores_moving_out_of_path_close_and_far_objects(self):
    cases = [so.Obstacle(1, 40., 0., 0.),          # moving with traffic at ego speed
             so.Obstacle(2, 30., 0., -17.),        # oncoming
             stopped(3, 30., y=3.5),               # stopped in the adjacent lane
             stopped(4, so.MIN_DISTANCE - 1.),     # close: the vision lead's job
             stopped(5, so.MAX_DISTANCE + 5.)]
    for ob in cases:
      self.assertIsNone(self.run_frames(so.StationaryObjectCap(6.), [ob]), ob.track_id)

  def test_follows_curved_model_path(self):
    # Model y is right-positive; radar y is left-positive.
    curve_right = [0.002 * x * x for x in PATH_X]
    on_path = stopped(1, 30., y=-0.002 * (30. + so.RADAR_TO_CAMERA) ** 2)
    self.assertIsNotNone(self.run_frames(so.StationaryObjectCap(6.), [on_path], path_y=curve_right))
    self.assertIsNone(self.run_frames(so.StationaryObjectCap(6.), [stopped(2, 30.)], path_y=curve_right))

  def test_persistence_resets_when_object_leaves(self):
    cap = so.StationaryObjectCap(6.)
    self.run_frames(cap, [stopped(1, 40.)], n=so.PERSIST_FRAMES - 1)
    cap.update([], PATH_X, STRAIGHT_Y, 5., True)
    self.assertIsNone(cap.update([stopped(1, 40.)], PATH_X, STRAIGHT_Y, 5., True))

  def test_inactive_or_fast_never_caps(self):
    cap = so.StationaryObjectCap(6.)
    self.assertIsNone(self.run_frames(cap, [stopped(1, 40., v_ego=20.)], v_ego=20.))
    for _ in range(so.PERSIST_FRAMES):
      self.assertIsNone(cap.update([stopped(1, 40.)], PATH_X, STRAIGHT_Y, 5., False))

  @settings(max_examples=300, deadline=None)
  @given(st.lists(st.tuples(st.floats(-50, 200), st.floats(-20, 20), st.floats(-40, 40)), max_size=10),
         st.floats(0, 20), st.lists(st.floats(-10, 10), min_size=33, max_size=33))
  def test_cap_is_never_negative(self, raw, v_ego, path_y):
    cap = so.StationaryObjectCap(6.)
    obstacles = [so.Obstacle(i, d, y, v) for i, (d, y, v) in enumerate(raw)]
    for _ in range(so.PERSIST_FRAMES + 2):
      a = cap.update(obstacles, PATH_X, path_y, v_ego, True)
      self.assertTrue(a is None or (math.isfinite(a) and a >= 0.))


class Bus:
  def __init__(self, messages, now=NOW):
    self.messages = messages
    self.logMonoTime = dict.fromkeys(messages, now)
    self.valid = dict.fromkeys(messages, True)
    self.alive = dict.fromkeys(messages, True)

  def __getitem__(self, name):
    return self.messages[name]


def bus(points, **car):
  car_state = {'vEgo': 5., 'canValid': True, 'canTimeout': False, 'gasPressed': False, 'brakePressed': False}
  car_state.update(car)
  return Bus({'carState': NS(**car_state),
              'radarTracks': NS(points=[NS(trackId=i, dRel=d, yRel=y, vRel=v) for i, (d, y, v) in enumerate(points)]),
              'modelV2': NS(position=NS(x=PATH_X, y=STRAIGHT_Y)),
              'carControl': NS(longActive=True), 'selfdriveState': NS(enabled=True)})


class TestStationaryObjectSample(unittest.TestCase):
  def test_sample_caps_from_live_messages(self):
    cap = so.owner_for(wk2_cp(), 6.)
    sm = bus([(40., 0., -5.)])
    out = [cap.sample(sm, now_ns=NOW, drive_id=1, active=True) for _ in range(so.PERSIST_FRAMES)]
    self.assertIsNotNone(out[-1])

  def test_sample_brakes_only_with_matching_model_lead(self):
    close = [(8., 0., -2.)]
    for leads, expect_brake in (((), False), ((model_lead(x=8. + so.RADAR_TO_CAMERA),), True)):
      cap = so.owner_for(wk2_cp(), 6.)
      sm = bus(close, vEgo=2.)
      sm.messages['modelV2'].leadsV3 = leads
      out = [cap.sample(sm, now_ns=NOW, drive_id=1, active=True) for _ in range(so.PERSIST_FRAMES)][-1]
      self.assertEqual(out < 0., expect_brake, leads)
      self.assertGreaterEqual(out, -so.COMFORT_DECEL)

  def test_cap_state_changes_are_logged_once(self):
    cap = so.owner_for(wk2_cp(), 6.)
    sm = bus([(8., 0., -2.)], vEgo=2.)
    sm.messages['modelV2'].leadsV3 = (model_lead(x=8. + so.RADAR_TO_CAMERA),)
    with patch.object(so, 'cloudlog') as log:
      for _ in range(so.PERSIST_FRAMES + 5):
        cap.sample(sm, now_ns=NOW, drive_id=1, active=True)
      sm.messages['carState'].brakePressed = True
      cap.sample(sm, now_ns=NOW, drive_id=1, active=True)
    states = [(c.kwargs['prev'], c.kwargs['state'], c.kwargs['vision_confirmed']) for c in log.event.call_args_list]
    self.assertEqual(states, [('off', 'brake', True), ('brake', 'off', False)])

  def test_sample_resets_on_driver_input_or_stale_radar(self):
    for sm in (bus([(40., 0., -5.)], brakePressed=True), bus([(40., 0., -5.)], gasPressed=True)):
      cap = so.owner_for(wk2_cp(), 6.)
      self.assertTrue(all(cap.sample(sm, now_ns=NOW, drive_id=1, active=True) is None for _ in range(20)))
    stale = bus([(40., 0., -5.)])
    stale.logMonoTime['radarTracks'] = NOW - so.MAX_AGE_NS - 1
    cap = so.owner_for(wk2_cp(), 6.)
    self.assertTrue(all(cap.sample(stale, now_ns=NOW, drive_id=1, active=True) is None for _ in range(20)))


class FakeTrack:
  def __init__(self, d, y, v_lead):
    self.dRel, self.yRel, self.vLead = d, y, v_lead

  def get_RadarState(self, prob):
    return {'present': True, 'radar': True, 'dRel': self.dRel, 'vLead': self.vLead, 'modelProb': prob}


def vision(x=21.52, y=0., v=5.):
  return NS(x=[x], y=[y], v=[v], a=[0.], xStd=[1.], yStd=[0.5], vStd=[1.])


def vision_lead(lead_msg, v_ego, model_v_ego, prob):
  return {'present': True, 'radar': False, 'dRel': lead_msg.x[0] - 1.52, 'modelProb': prob}


class TestWk2LeadPolicy(unittest.TestCase):
  def setUp(self):
    self.policy = radar.Wk2LeadPolicy(vision_lead)

  def test_matching_track_refines_vision_lead(self):
    lead = self.policy.lead(5., True, {1: FakeTrack(21.5, 0.2, 5.3)}, vision(), 5., 0.9)
    self.assertTrue(lead['radar'])
    self.assertEqual(lead['dRel'], 21.5)

  def test_never_creates_radar_only_lead(self):
    close = {1: FakeTrack(8., 0., 0.)}
    self.assertFalse(self.policy.lead(1., True, close, vision(), 1., 0.4)['present'])
    self.assertFalse(self.policy.lead(1., False, close, vision(), 1., 0.9)['present'])

  def test_rejects_oncoming_mismatched_speed_range_and_lateral(self):
    for trk in (FakeTrack(20., 0., -12.),    # oncoming crossing in front (2026-11-28 standstill phantom)
                FakeTrack(20., 0., 0.),      # stationary point where vision sees a moving lead
                FakeTrack(35., 0., 5.),      # range disagrees
                FakeTrack(20., 3.5, 5.)):    # adjacent lane
      lead = self.policy.lead(5., True, {1: trk}, vision(), 5., 0.9)
      self.assertFalse(lead['radar'])

  def test_leads_uses_both_model_leads(self):
    rd = NS(v_ego=5., ready=True, tracks={}, lead_prob_filters=[NS(x=0.9), NS(x=0.2)])
    one, two = self.policy.leads(rd, [vision(), vision(40.)], 5.)
    self.assertTrue(one['present'])
    self.assertFalse(two['present'])


if __name__ == '__main__':
  unittest.main()
