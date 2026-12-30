import numpy as np
import pytest

from opendbc.car.honda.canfd_objects import OBJECT_TRACK_ID_BASE
from opendbc.car.honda.interface import CarInterface
from opendbc.car.honda.values import CAR, HondaFlags
from openpilot.cereal import log, messaging
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.radard import RADAR_TO_CAMERA, RadarD
from openpilot.starpilot.car.honda.canfd_lead import (FOLLOW_HOLD, FOLLOW_RAISE, HALF_WIDTH, HOLD, MIN_DISTANCE, MIN_SPEED, SETTLED, SWING_DISTANCE,
                                                        CanfdLeadPolicy, supported)

V = 30.0
HOLD_FRAMES = round(HOLD / DT_MDL)


def cp(long=True, canfd=True):
  p = CarInterface.get_non_essential_params(CAR.HONDA_ACCORD)
  p.openpilotLongitudinalControl = long
  p.flags = int(HondaFlags.BOSCH_CANFD) if canfd else 0
  return p


def camera(distance=110.0, speed=V, accel=0.0):
  return {'present': True, 'dRel': distance, 'yRel': 0.2, 'vRel': speed - V, 'vLead': speed, 'vLeadK': speed, 'aLeadK': accel,
          'aLeadTau': 0.3, 'modelProb': 0.95, 'radar': False, 'radarTrackId': -1}


def run(policy, frames, lead=None, distance=110.0, offset=0.0, v_rel=-6.0, v_ego=V, identifier=1):
  return [policy.lead(lead, v_ego, [(identifier, distance + v_rel * DT_MDL * i, offset, v_rel)]) for i in range(frames)]


def test_only_canfd_honda_with_openpilot_longitudinal():
  assert supported(cp())
  assert not supported(cp(long=False))
  assert not supported(cp(canfd=False))


def test_a_settled_slower_car_becomes_the_lead_after_the_hold():
  out = run(CanfdLeadPolicy(), HOLD_FRAMES + 3)
  assert out[:HOLD_FRAMES - 1] == [None] * (HOLD_FRAMES - 1)
  lead = out[-1]
  assert lead['present'] and lead['vLead'] == pytest.approx(V - 6.0) and lead['vRel'] == pytest.approx(-6.0)
  assert lead['modelProb'] == 0.0  # never a reason for a collision warning on its own


def test_it_corrects_the_cameras_speed_and_keeps_the_rest():
  lead = run(CanfdLeadPolicy(), HOLD_FRAMES, lead=camera())[-1]
  assert lead['vLead'] == lead['vLeadK'] == pytest.approx(V - 6.0)
  assert lead['modelProb'] == 0.95 and lead['yRel'] == 0.2 and lead['radarTrackId'] == -1


@pytest.mark.parametrize('lead', [camera(speed=V - 8.0), camera(speed=V - 6.2), camera(distance=60.0)])
def test_a_slower_or_other_camera_lead_is_left_alone(lead):
  assert run(CanfdLeadPolicy(), HOLD_FRAMES * 2, lead=lead) == [None] * (HOLD_FRAMES * 2)


@pytest.mark.parametrize('distance, same', [(114.0, True), (122.0, True), (126.0, False), (62.0, True), (59.0, False)])
def test_camera_reading_far_cars_too_far_is_still_the_same_car(distance, same):
  # recorded: camera 114 m, object list 86 m, one car
  policy = CanfdLeadPolicy()
  for _ in range(HOLD_FRAMES + 1):
    lead = policy.lead(camera(distance=distance), V, [(1, 86.0, 0.0, -10.0)])
  assert (lead is not None) == same
  if same:
    assert lead is not None
    assert lead['dRel'] == min(distance, 86.0) and lead['vLead'] == pytest.approx(V - 10.0)


@pytest.mark.parametrize('change', [
  {'offset': HALF_WIDTH + 0.1}, {'offset': -HALF_WIDTH - 0.1}, {'v_rel': 3.0}, {'v_rel': -V + 1.0}, {'v_ego': MIN_SPEED - 0.1},
  {'distance': MIN_DISTANCE - 1.0}, {'distance': float('nan')}, {'offset': float('nan')}, {'v_rel': float('nan')},
])
def test_other_objects_do_nothing(change):
  assert run(CanfdLeadPolicy(), HOLD_FRAMES * 2, **change) == [None] * (HOLD_FRAMES * 2)


def test_a_speed_that_is_still_rising_has_to_settle():
  policy, out = CanfdLeadPolicy(), []
  speeds = np.concatenate([np.linspace(V - 20.0, V - 3.0, HOLD_FRAMES * 2), np.full(HOLD_FRAMES, V - 3.0)])
  for speed in speeds:
    out.append(policy.lead(None, V, [(1, 140.0, 0.0, speed - V)]))
  used = [o['vLead'] for o in out if o]
  assert used and min(used) >= V - 3.0 - SETTLED


def test_a_car_that_brakes_is_followed_down():
  policy = CanfdLeadPolicy()
  run(policy, HOLD_FRAMES)
  out = [policy.lead(None, V, [(1, 105.0, 0.0, -6.0 - 4.0 * DT_MDL * i)]) for i in range(20)]
  last = out[-1]
  assert all(out) and last is not None and last['vLead'] < V - 9.0


# recorded 2026-12-29 at 113 km/h: (s, m, km/h) of one car that really drove 95-100 km/h
SWINGING = ((0.0, 124, 78), (0.4, 119, 73), (0.8, 116, 76), (1.2, 112, 81), (1.6, 111, 87), (2.0, 109, 97), (2.4, 106, 97), (2.8, 102, 86),
            (3.0, 100, 82), (3.8, 92, 83), (4.4, 83, 77), (5.0, 77, 75), (5.2, 77, 75), (5.4, 76, 81), (5.8, 75, 92), (6.2, 75, 97))


def swinging(lead_speed, closer=0.0):
  policy, out = CanfdLeadPolicy(), []
  v_ego = 113.0 / 3.6
  for t in np.arange(0.0, 6.2, DT_MDL):
    distance, speed = (float(np.interp(t, [p[0] for p in SWINGING], [p[i] for p in SWINGING])) for i in (1, 2))
    distance -= closer
    out.append(policy.lead(None if lead_speed is None else camera(distance=distance + 3.0, speed=lead_speed / 3.6), v_ego,
                           [(1, distance, 0.0, speed / 3.6 - v_ego)]))
  return [o['vLead'] * 3.6 for o in out[round(2.4 / DT_MDL):] if o]


@pytest.mark.parametrize('lead_speed', [None, 114.0])
def test_dips_of_a_swinging_speed_are_not_believed(lead_speed):
  used = swinging(lead_speed)
  assert used and min(used) > 90.0


@pytest.mark.parametrize('lead_speed, closer', [(80.0, 0.0), (114.0, 106.0 - SWING_DISTANCE)])
def test_a_low_speed_the_camera_confirms_or_a_near_car_is_believed(lead_speed, closer):
  assert min(swinging(lead_speed, closer)) < 78.0


def test_a_new_vehicle_under_the_same_id_starts_over():
  policy = CanfdLeadPolicy()
  assert run(policy, HOLD_FRAMES)[-1] is not None
  assert policy.lead(None, V, [(1, 60.0, 0.0, -6.0)]) is None


def test_never_faster_or_farther_than_the_camera():
  rng = np.random.default_rng(1)
  policy = CanfdLeadPolicy()
  for _ in range(20000):
    lead = camera(float(rng.uniform(15, 150)), float(rng.uniform(0, 40)), float(rng.normal(0, 1)))
    out = policy.lead(lead, float(rng.uniform(15, 35)), [(int(i), float(rng.uniform(80, 85)), float(rng.normal(0, .5)), float(rng.uniform(-8, -6)))
                                                       for i in range(rng.integers(0, 3))])
    if out is not None:
      assert out['vLead'] <= lead['vLead'] and out['dRel'] <= lead['dRel'] and out['aLeadK'] <= lead['aLeadK']


FOLLOW_FRAMES = round((FOLLOW_HOLD + FOLLOW_RAISE + 0.5) / DT_MDL)


def following(lead, frames=FOLLOW_FRAMES, distance=62.0, offset=0.0, v_rel=0.0, policy=None):
  policy = policy or CanfdLeadPolicy()
  objects = [(1, distance, offset, v_rel)]
  for _ in range(frames):
    policy.lead(lead, V, objects)
    policy.observe_follow(V, objects)
  return policy.follow(lead, V)


@pytest.mark.parametrize('error', [-2.0, -1.0, 0.0, 1.5])
def test_following_uses_the_lists_speed(error):
  lead = following(camera(distance=60.0, speed=V + error))
  assert lead is not None and lead['vLead'] == lead['vLeadK'] == pytest.approx(V) and lead['vRel'] == pytest.approx(0.0)
  assert lead['dRel'] == 60.0 and lead['modelProb'] == 0.95


@pytest.mark.parametrize('lead, change', [
  (camera(distance=60.0, speed=V - 2.0), {'v_rel': -3.0}),  # closing in
  (camera(distance=44.0, speed=V - 2.0), {'distance': 45.0}),  # short gap
  (camera(distance=60.0, speed=V - 2.0, accel=-1.0), {}),  # the camera sees it brake
  (camera(distance=50.0, speed=V - 2.0), {}),  # a car cutting in
  (camera(distance=95.0, speed=V - 2.0), {}),  # another car
  (camera(distance=60.0, speed=V - 2.0 * FOLLOW_RAISE), {}),  # they disagree
  (camera(distance=60.0, speed=V - 2.0), {'offset': HALF_WIDTH + 0.1}),
  (camera(distance=60.0, speed=V - 2.0), {'v_rel': float('nan')}),
  (camera(distance=60.0, speed=V - 2.0), {'frames': round(FOLLOW_HOLD / DT_MDL) - 2}),
])
def test_following_never_raises_the_speed(lead, change):
  out = following(lead, **change)
  assert out is None or out['vLead'] <= lead['vLead'] + 1e-6


def test_following_stops_at_once_for_a_nearer_or_new_object():
  policy = CanfdLeadPolicy()
  lead = camera(distance=60.0, speed=V - 2.0)
  assert following(lead, policy=policy) is not None
  policy.observe_follow(V, [(1, 62.0, 0.0, 0.0), (2, 30.0, 0.5, 0.0)])
  assert policy.follow(lead, V) is None


def test_following_raise_is_bounded_and_gradual():
  rng = np.random.default_rng(2)
  policy, before = CanfdLeadPolicy(), 0.0
  for _ in range(20000):
    lead = camera(float(rng.uniform(50, 75)), float(rng.uniform(V - 8, V + 4)), float(rng.normal(0, .5)))
    objects = [(1, float(rng.uniform(60, 63)), float(rng.normal(0, .4)), float(rng.uniform(-3, 3)))]
    policy.lead(lead, V, objects)
    policy.observe_follow(V, objects)
    assert policy.raise_limit <= min(before + 1.01 * DT_MDL, FOLLOW_RAISE)
    before = policy.raise_limit
    out = policy.follow(lead, V)
    if out is not None:
      assert out['vLead'] <= lead['vLead'] + policy.raise_limit + 1e-6 and out['dRel'] == lead['dRel']


class SM(dict):
  def __init__(self, data):
    super().__init__(data)
    self.valid = self.alive = self.updated = self.seen = dict.fromkeys(data, True)
    self.recv_frame = self.logMonoTime = dict.fromkeys(data, 1)

  def all_checks(self, *_):
    return True


def scene(lead_prob, lead_speed=V, **car):
  model = messaging.new_message('modelV2').modelV2
  model.position.x, model.position.y = [0.0, 100.0, 200.0], [0.0, 0.0, 0.0]
  model.velocity.x = [V]
  for lead in model.init('leadsV3', 2):
    lead.x, lead.y, lead.v, lead.a = [110.0 + RADAR_TO_CAMERA], [0.0], [lead_speed], [0.0]
    lead.xStd, lead.yStd, lead.vStd = [1.0], [1.0], [1.0]
  model.leadsV3[0].prob = lead_prob
  tracks = messaging.new_message('radarTracks').radarTracks
  point = tracks.init('points', 1)[0]
  point.trackId, point.dRel, point.yRel, point.vRel = OBJECT_TRACK_ID_BASE + 3, 108.0, 0.0, -6.0
  cs = messaging.new_message('carState').carState
  cs.vEgo = V
  for key, value in car.items():
    setattr(cs, key, value)
  return SM({'modelV2': model, 'radarTracks': tracks, 'carState': cs})


def lead_one(sm, enabled=True, **kw) -> log.RadarState.LeadData:
  radard = RadarD(honda_canfd_lead=enabled, **kw)
  for _ in range(HOLD_FRAMES + 2):
    radard.update(sm, sm['radarTracks'])
  assert radard.tracks == {}
  assert radard.radar_state is not None
  return radard.radar_state.leadOne


@pytest.mark.parametrize('prob', [0.0, 0.99])
def test_radard_hands_the_planner_the_right_speed(prob):
  lead = lead_one(scene(prob))
  assert lead.present and lead.vLead == pytest.approx(V - 6.0) and not lead.radar
  before = lead_one(scene(prob), enabled=False)
  assert before.present == (prob > 0.5) and (not before.present or before.vLead == pytest.approx(V))


def test_radard_smooths_both_leads_while_following():
  sm = scene(0.99, lead_speed=V - 1.5)
  sm['radarTracks'].points[0].dRel, sm['radarTracks'].points[0].vRel = 72.0, 0.0
  for lead in sm['modelV2'].leadsV3:
    lead.x, lead.prob = [70.0 + RADAR_TO_CAMERA], 0.99
  radard = RadarD(honda_canfd_lead=True)
  for _ in range(FOLLOW_FRAMES):
    radard.update(sm, sm['radarTracks'])
  assert radard.radar_state is not None
  assert radard.radar_state.leadOne.vLead == pytest.approx(V) and radard.radar_state.leadTwo.vLead == pytest.approx(V)


@pytest.mark.parametrize('kw, car', [({}, {'leftBlinker': True}), ({}, {'rightBlinker': True}), ({'use_voacc': True}, {})])
def test_radard_leaves_the_lead_alone(kw, car):
  assert not lead_one(scene(0.0, **car), **kw).present


@pytest.mark.parametrize('health', ['alive', 'valid'])
def test_stale_objects_are_ignored(health):
  sm = scene(0.0)
  setattr(sm, health, {'modelV2': True, 'carState': True, 'radarTracks': False})
  assert not lead_one(sm).present
