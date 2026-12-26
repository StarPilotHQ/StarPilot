"""Galaxy defaults are written once for this Jeep and then left to the user."""
import json
import os
import tempfile
import unittest
from types import SimpleNamespace

from opendbc.car.chrysler.values import CAR
from opendbc.car.chrysler.wk2 import LANE_CENTERING_STRENGTH, LANE_CHANGE_DELAY_S
from openpilot.starpilot.car.chrysler.wk2_defaults import apply_saved_defaults
from openpilot.starpilot.lateral.lane_change_preferences import read_saved


class Files:
  """File-backed params with the device's typed get/put for the keys this migration touches."""
  TYPES = {'LaneCenteringStrength': float, 'LaneChangePreferences': dict, 'LongitudinalPersonalityProfiles': dict}

  def __init__(self, root):
    self.root = root
    self.bools = {}

  def get_param_path(self, key):
    return os.path.join(self.root, key)

  def get(self, key):
    path = self.get_param_path(key)
    if not os.path.exists(path):
      return None
    with open(path, 'rb') as handle:
      raw = handle.read()
    if key == 'LaneCenteringStrength':
      return float(raw)
    return json.loads(raw)

  def put(self, key, value):
    if not isinstance(value, self.TYPES[key]):
      raise TypeError(f"Type mismatch while writing param {key}")  # as openpilot Params
    os.makedirs(self.root, exist_ok=True)
    data = json.dumps(value) if isinstance(value, dict) else str(value)
    with open(self.get_param_path(key), 'w') as handle:
      handle.write(data)

  def put_bool(self, key, value):
    self.bools[key] = value


class TestWk2Defaults(unittest.TestCase):
  def test_generic_defaults_migrate_once(self):
    root = tempfile.mkdtemp()
    try:
      params = Files(root)
      from opendbc.car.chrysler.values import WK2_2019
      for fp in WK2_2019:
        for strength in (1.5, None):  # generic value, or never saved
          if strength is None:
            os.remove(params.get_param_path('LaneCenteringStrength'))
          else:
            params.put('LaneCenteringStrength', strength)
          params.put('LaneChangePreferences', {
            'version': 7, 'enabled': True, 'minimumSpeedMps': 2.2352, 'onePerSignal': True,
            'autoLaneChange': True, 'autoDelayS': 1.0, 'minimumLaneWidthM': 2.7432,
            'closeGap': True, 'closeGapSeconds': 0.75, 'durationS': 5.777777777777778,
            'turnSignalGuidance': True, 'autoRequiresCruise': True,
          })
          params.bools.clear()
          cp = SimpleNamespace(carFingerprint=fp)
          apply_saved_defaults(params, cp)
          self.assertEqual(params.get('LaneCenteringStrength'), float(LANE_CENTERING_STRENGTH))
          policy = read_saved(params).policy
          self.assertEqual(policy.auto_delay_s, LANE_CHANGE_DELAY_S)
          self.assertTrue(policy.auto_lane_change)
          self.assertTrue(policy.auto_requires_cruise)
          self.assertNotIn('ExperimentalMode', params.bools)
        params.bools.clear()
        params.put('LaneCenteringStrength', 1.2)
        apply_saved_defaults(params, cp)
        self.assertEqual(params.get('LaneCenteringStrength'), 1.2)
        self.assertNotIn('ExperimentalMode', params.bools)
    finally:
      for name in os.listdir(root):
        os.remove(os.path.join(root, name))
      os.rmdir(root)

  def test_other_cars_are_left_alone(self):
    params = Files(tempfile.mkdtemp())
    apply_saved_defaults(params, SimpleNamespace(carFingerprint=CAR.JEEP_GRAND_CHEROKEE))
    self.assertEqual(params.bools, {})

  def test_follow_policy_pack_is_written_once_while_profiles_are_generic(self):
    from openpilot.starpilot.longitudinal.profile_document import follow_policy_pack_document, native_profile_document
    from opendbc.car.chrysler.values import WK2_2019
    root = tempfile.mkdtemp()
    try:
      params = Files(root)
      params.put('LaneCenteringStrength', 1.2)
      params.put('LaneChangePreferences', {
        'version': 7, 'enabled': True, 'minimumSpeedMps': 2.2352, 'onePerSignal': True,
        'autoLaneChange': True, 'autoDelayS': 2.0, 'minimumLaneWidthM': 2.7432,
        'closeGap': True, 'closeGapSeconds': 0.75, 'durationS': 5.777777777777778,
        'turnSignalGuidance': True, 'autoRequiresCruise': True,
      })
      params.put('LongitudinalPersonalityProfiles', native_profile_document())
      cp = SimpleNamespace(carFingerprint=next(iter(WK2_2019)))
      apply_saved_defaults(params, cp)
      self.assertEqual(params.get('LongitudinalPersonalityProfiles'), follow_policy_pack_document())
      self.assertTrue(params.bools['CustomPersonalities'])
      custom = follow_policy_pack_document()
      custom['profiles']['relaxed']['following'] = {'preset': 'custom', 'curve': [1.8] * 10}
      params.put('LongitudinalPersonalityProfiles', custom)
      params.bools.clear()
      apply_saved_defaults(params, cp)
      self.assertEqual(params.get('LongitudinalPersonalityProfiles')['profiles']['relaxed']['following']['curve'], [1.8] * 10)
      self.assertNotIn('CustomPersonalities', params.bools)
    finally:
      for name in os.listdir(root):
        os.remove(os.path.join(root, name))
      os.rmdir(root)

  def test_weak_line_does_not_move_the_anchored_center(self):
    from openpilot.starpilot.lateral.lane_tracking import SingleLineTracker
    x = [float(i) for i in range(0, 40, 2)]
    def line(y):
      return SimpleNamespace(x=x, y=[y] * len(x), yStd=[0.05] * len(x))
    source = SimpleNamespace(
      laneLines=[line(0.0), line(-1.25), line(1.82), line(0.0)],
      laneLineProbs=[0.0, 0.95, 0.25, 0.0],
      laneLineStds=[0.0, 0.05, 0.05, 0.0],
      position=line(0.0),
      roadEdges=[],
      roadEdgeStds=[],
    )
    tracker = SingleLineTracker(spacing=1.55, min_clearance=1.227)
    tracker.target(source, 1, 15.0, 0.01, 0.0)
    spacing = tracker.spacing
    path = tracker.path
    self.assertIsNotNone(spacing)
    self.assertIsNotNone(path)
    assert spacing is not None and path is not None
    self.assertAlmostEqual(float(spacing), 1.55)
    self.assertAlmostEqual(float(path[1][0]), 0.30, places=2)
