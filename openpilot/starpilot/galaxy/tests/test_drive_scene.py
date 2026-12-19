import json
import os
import tempfile
import time
import unittest
from types import SimpleNamespace as NS

from openpilot.starpilot.galaxy.drive_scene import SERVICES, DriveSceneSource, curve, detected_objects, planned_stop


def line(offset, bend=0.0):
  xs = [192.0 * (i / 32) ** 2 for i in range(33)]
  return NS(x=xs, y=[offset + bend * x * x for x in xs])


def lead(d, y_left, status=True):
  return NS(status=status, dRel=d, yRel=y_left, vLead=20.0, vRel=-1.0)


class Messages:
  def __init__(self, now):
    self.now = now
    self.seen = dict.fromkeys(SERVICES, False)
    self.valid = dict.fromkeys(SERVICES, False)
    self.logMonoTime = dict.fromkeys(SERVICES, 0)
    self.values = {}
    self.updates = []
    self.sock = {}

  def update(self, timeout):
    self.updates.append(timeout)

  def __getitem__(self, name):
    return self.values[name]

  def publish(self, name, value, *, age_ns=50_000_000, valid=True):
    self.values[name] = value
    self.seen[name], self.valid[name] = True, valid
    self.logMonoTime[name] = self.now - age_ns


def car_state(**overrides):
  values = {'vEgo': 25.0, 'aEgo': 0.2, 'yawRate': 0.01, 'steeringAngleDeg': -2.0, 'standstill': False, 'gearShifter': 'drive',
            'cruiseState': NS(enabled=True), 'vCruise': 29.0, 'vCruiseCluster': 29.0, 'leftBlinker': False, 'rightBlinker': True,
            'leftBlindspot': True, 'rightBlindspot': False}
  values.update(overrides)
  return NS(**values)


def model(lead_prob=0.0, speeds=None, should_stop=False):
  position = line(0.0)
  return NS(laneLines=[line(-5.4), line(-1.8), line(1.8), line(5.4)], laneLineProbs=[0.2, 0.9, 0.9, 0.3],
            roadEdges=[line(-7.0), line(7.0)], roadEdgeStds=[0.5, 0.6], position=position,
            velocity=NS(x=speeds or [25.0] * len(position.x)), action=NS(shouldStop=should_stop),
            leadsV3=[NS(prob=lead_prob, x=[31.52], y=[0.4], v=[22.0])])


class DriveSceneTest(unittest.TestCase):
  def setUp(self):
    self.now = 50_000_000_000
    self.wall = 100.0
    self.messages = Messages(self.now)
    folder = tempfile.TemporaryDirectory()
    self.addCleanup(folder.cleanup)
    self.objects = os.path.join(folder.name, 'objects.json')
    self.source = DriveSceneSource(self.messages, mono=lambda: self.now, wall=lambda: self.wall, objects=self.objects)
    self.addCleanup(self.source.close)

  def test_no_fresh_car_state_is_not_live_and_never_guesses(self):
    self.assertEqual(self.source.sample(), {'version': 1, 'live': False})
    self.messages.publish('carState', car_state(), age_ns=2_000_000_000)
    self.assertEqual(self.source.sample(), {'version': 1, 'live': False})
    self.assertEqual(self.messages.updates, [0, 0])

  def test_geometry_is_trimmed_rounded_and_in_one_right_positive_frame(self):
    self.messages.publish('carState', car_state())
    self.messages.publish('modelV2', model())
    self.messages.publish('radarState', NS(leadOne=lead(30.0, 0.5), leadTwo=lead(0.0, 0.0, status=False)))
    self.messages.publish('selfdriveState', NS(enabled=True, active=True, experimentalMode=False,
                                               alertText1='', alertText2='', alertStatus='normal'))
    self.messages.publish('carControl', NS(latActive=True, longActive=False))
    scene = self.source.sample()
    self.assertTrue(scene['live'])
    self.assertEqual(len(scene['lanes']), 4)
    for row in scene['lanes'] + scene['edges'] + [scene['path']]:
      self.assertLessEqual(len(row['x']), 17)
      self.assertLessEqual(max(row['x']), 120.0)
    self.assertEqual(scene['lanes'][1]['p'], 0.9)
    self.assertEqual(scene['leads'], [{'d': 30.0, 'y': -0.5, 'v': 20.0, 'vRel': -1.0, 'source': 'radar'}])
    self.assertEqual(scene['engaged'], {'enabled': True, 'active': True, 'lat': True, 'long': False, 'experimental': False})
    self.assertEqual(scene['blindspot'], {'left': True, 'right': False})
    self.assertEqual(scene['cruise'], {'enabled': True, 'set': 29.0})
    self.assertIsNone(scene['alert'])

  def test_model_lead_fills_in_only_when_radar_has_none(self):
    self.messages.publish('carState', car_state())
    self.messages.publish('modelV2', model(lead_prob=0.9))
    scene = self.source.sample()
    self.assertEqual(scene['leads'], [{'d': 30.0, 'y': 0.4, 'v': 22.0, 'vRel': None, 'source': 'model'}])
    self.messages.publish('modelV2', model(lead_prob=0.3))
    self.assertEqual(self.source.sample()['leads'], [])

  def test_invalid_model_and_stale_radar_are_left_out(self):
    self.messages.publish('carState', car_state())
    self.messages.publish('modelV2', model(), valid=False)
    self.messages.publish('radarState', NS(leadOne=lead(30.0, 0.0), leadTwo=lead(0.0, 0.0, False)), age_ns=1_500_000_000)
    scene = self.source.sample()
    self.assertEqual((scene['lanes'], scene['path'], scene['leads']), ([], None, []))

  def test_side_cars_need_motion_sit_in_next_lanes_and_merge_points(self):
    self.messages.publish('carState', car_state())
    self.messages.publish('modelV2', model())
    points = [NS(trackId=1, dRel=12.0, yRel=-3.5, vRel=0.0, measured=True),   # right lane, moving with us
              NS(trackId=2, dRel=13.5, yRel=-3.9, vRel=0.0, measured=True),   # same car, second point
              NS(trackId=3, dRel=40.0, yRel=0.2, vRel=0.0, measured=True),    # our lane: lead territory
              NS(trackId=4, dRel=20.0, yRel=3.6, vRel=-25.0, measured=True),  # parked roadside object
              NS(trackId=5, dRel=25.0, yRel=3.6, vRel=0.0, measured=False)]
    self.messages.publish('radarTracks', NS(points=points))
    cars = self.source.sample()['cars']
    self.assertEqual(len(cars), 1)
    self.assertEqual(cars[0]['id'], 1)
    self.assertAlmostEqual(cars[0]['y'], 3.7, places=2)

  def test_stopped_traffic_needs_to_have_moved_recently(self):
    stopped = car_state()
    stopped.vEgo = 0.0
    self.messages.publish('carState', stopped)
    self.messages.publish('modelV2', model())
    beside = NS(trackId=7, dRel=6.0, yRel=-3.6, vRel=0.0, measured=True)
    self.messages.publish('radarTracks', NS(points=[beside]))
    self.assertEqual(self.source.sample()['cars'], [])          # never seen moving: a pole or a parked car
    self.messages.publish('radarTracks', NS(points=[NS(trackId=7, dRel=6.0, yRel=-3.6, vRel=3.0, measured=True)]))
    self.assertEqual(len(self.source.sample()['cars']), 1)       # it moves
    self.wall += 10
    self.messages.publish('radarTracks', NS(points=[beside]))
    self.assertEqual(len(self.source.sample()['cars']), 1)       # stopped beside us at the light
    self.wall += 30
    self.assertEqual(self.source.sample()['cars'], [])

  def test_speed_limit_prefers_valid_slc_then_map(self):
    self.messages.publish('carState', car_state())
    self.messages.publish('mapdOut', NS(roadName='Main St', speedLimit=20.0, advisorySpeed=0.0))
    self.assertEqual((self.source.sample()['speedLimit'], self.source.sample()['road']), (20.0, 'Main St'))
    self.messages.publish('slcState', NS(observationKind='valid', speedLimit=24.6))
    self.assertEqual(self.source.sample()['speedLimit'], 24.6)
    self.messages.publish('slcState', NS(observationKind='none', speedLimit=30.0))
    self.assertEqual(self.source.sample()['speedLimit'], 20.0)

  def test_curve_drops_non_finite_and_far_points(self):
    row = curve(NS(x=[0.0, 10.0, float('nan'), 200.0], y=[0.0, 1.234, 0.0, 9.0]))
    self.assertEqual(row, {'x': [0.0, 10.0], 'y': [0.0, 1.23]})

  def test_closed_source_reports_not_live(self):
    self.source.close()
    self.assertEqual(self.source.sample(), {'version': 1, 'live': False})


  def _drive(self, scene_model, leads=()):
    self.messages.publish('carState', car_state())
    self.messages.publish('modelV2', scene_model)
    if leads:
      self.messages.publish('radarState', NS(leadOne=leads[0], leadTwo=lead(0, 0, status=False)))
    return self.source.sample()

  def test_planned_stop_shows_once_it_holds_and_not_behind_a_lead(self):
    xs = line(0.0).x
    speeds = [max(0.0, 12.0 - x * 0.3) for x in xs]  # slows to a stop about 37 m ahead
    self.assertAlmostEqual(planned_stop(speeds, xs), 36.67, places=1)
    self.assertIsNone(self._drive(model(speeds=speeds, should_stop=True))['stop'])
    stop = self._drive(model(speeds=speeds, should_stop=True))['stop']
    self.assertEqual(stop, {'d': 35.2, 'should': True})
    self.assertIsNone(self._drive(model(speeds=speeds), leads=[lead(20.0, 0.0)])['stop'])
    self.assertIsNone(self._drive(model())['stop'])

  def test_detector_objects_are_fresh_ground_points_without_vehicles(self):
    body = {'v': 1, 't': 1, 'f': 1, 'shed': False, 'lamps': [0, 0, 1, 0],
            'o': [[0, 0.9, 20.0, 0.0], [1, 0.8, 14.04, 3.2], [3, 0.7, 42.0, 4.5], [2, 0.3, 10.0, 2.0], [5, 0.9, 120.0, 4.0]]}
    with open(self.objects, 'w') as f:
      json.dump(body, f)
    now = time.time()  # noqa: TID251
    self.assertEqual(detected_objects(self.objects, now), [
      {'kind': 'person', 'd': 12.5, 'y': 3.2, 'lamp': None},
      {'kind': 'light', 'd': 40.5, 'y': 4.5, 'lamp': 'red'},
    ])
    self.assertEqual(detected_objects(self.objects, now + 5), [])
    self.assertEqual(detected_objects(self.objects + '.missing', now), [])

  def test_asking_for_the_scene_holds_the_detector_lease(self):
    self._drive(model())
    self.assertTrue(os.path.exists(self.objects + '.view'))


if __name__ == '__main__':
  unittest.main()
