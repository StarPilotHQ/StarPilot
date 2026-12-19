import unittest

import numpy as np

from openpilot.starpilot.galaxy.drive_roads import DriveRoads, parse_query
from openpilot.starpilot.navigation.road_tiles import (
  DATA_ZOOM, EXTENT, MAJOR, MOTORWAY, STOP_SIGN, TRAFFIC_SIGNALS, TileKey, encode_road_tile, meters_per_tile, world_xy,
)


class Store:
  def __init__(self, tiles):
    self.tiles = tiles
    self.reads = []

  def read(self, key):
    self.reads.append(key)
    return self.tiles.get(key)


class DriveRoadsTest(unittest.TestCase):
  def setUp(self):
    self.lat, self.lon = 37.7793, -122.4193
    x, y = world_xy(self.lat, self.lon, DATA_ZOOM)
    self.key = TileKey(DATA_ZOOM, int(x), int(y))
    fx, fy = (x - int(x)) * EXTENT, (y - int(y)) * EXTENT
    # An east-west major road through the point and a motorway far outside the radius.
    major = np.array([[fx - 800, fy], [fx - 400, fy], [fx, fy], [fx + 400, fy], [fx + 800, fy]])
    far = np.array([[0, 0], [10, 0]]) + np.array([fx + 3000, fy + 3000])
    # A light 100 m east of the car and a stop sign far outside the radius.
    self.light_dx = 100 / meters_per_tile(self.lat, DATA_ZOOM) * EXTENT
    controls = [(TRAFFIC_SIGNALS, fx + self.light_dx, fy), (STOP_SIGN, fx + 3000, fy + 3000)]
    self.store = Store({self.key: encode_road_tile({MAJOR: [major], MOTORWAY: [far]}, controls)})

  def test_lines_are_local_meters_around_the_request(self):
    result = DriveRoads(self.store).nearby(self.lat, self.lon, 300)
    self.assertEqual(result['tiles'], 1)
    self.assertFalse(result['truncated'])
    self.assertEqual([road['c'] for road in result['roads']], [MAJOR])
    coords = np.array(result['roads'][0]['p']).reshape(-1, 2)
    self.assertLess(abs(coords[:, 1]).max(), 2.0)          # runs east-west through the car
    self.assertLess(coords[:, 0].min(), -100)
    self.assertGreater(coords[:, 0].max(), 100)

  def test_traffic_controls_near_the_car_are_local_meters(self):
    controls = DriveRoads(self.store).nearby(self.lat, self.lon, 300)['controls']
    self.assertEqual(len(controls), 1)
    self.assertEqual(controls[0]['k'], 'light')
    self.assertAlmostEqual(controls[0]['e'], 100.0, delta=1.0)
    self.assertAlmostEqual(controls[0]['n'], 0.0, delta=1.0)

  def test_missing_and_corrupt_tiles_are_skipped(self):
    self.store.tiles[self.key] = b'not a tile'
    self.assertEqual(DriveRoads(self.store).nearby(self.lat, self.lon, 300), {
      'origin': {'latitude': self.lat, 'longitude': self.lon}, 'roads': [], 'controls': [], 'tiles': 0, 'truncated': False})
    self.assertEqual(DriveRoads(Store({})).nearby(self.lat, self.lon, 300)['roads'], [])

  def test_query_is_strict(self):
    self.assertEqual(parse_query({'latitude': ['37.5'], 'longitude': ['-122.1'], 'radius': ['1500']}), (37.5, -122.1, 1500))
    for bad in ({'latitude': ['91'], 'longitude': ['0'], 'radius': ['500']},
                {'latitude': ['1'], 'longitude': ['0'], 'radius': ['50000']},
                {'latitude': ['nan'], 'longitude': ['0'], 'radius': ['500']},
                {'latitude': ['1'], 'longitude': ['0']},
                {'latitude': ['1', '2'], 'longitude': ['0'], 'radius': ['500']}):
      with self.subTest(bad=bad), self.assertRaises(ValueError):
        parse_query(bad)


if __name__ == '__main__':
  unittest.main()
