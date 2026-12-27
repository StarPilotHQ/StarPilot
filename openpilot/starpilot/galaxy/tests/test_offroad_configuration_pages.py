import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpilot.common.params import Params
from openpilot.starpilot.galaxy.settings import LiveContextSource, PAGES, SettingsChanged, SettingsGateway
from openpilot.starpilot.vehicle_selection import encode


class TestOffroadConfigurationPages(unittest.TestCase):
  def setUp(self):
    temporary = tempfile.TemporaryDirectory()
    self.addCleanup(temporary.cleanup)
    self.params = Params(temporary.name)
    self.params.put('LateralControllerSelection', {
      'vehicles': {'HYUNDAI_IONIQ_6': {'brand': 'hyundai', 'mode': 'starpilot'}}, 'version': 1,
    }, block=True)
    self.params.put('TorqueOverrideDocument', {'schemaVersion': 1, 'vehicles': {'HYUNDAI_IONIQ_6': {
      'basis': {'friction': 0.09000000357627869, 'latAccelFactor': 3.0, 'latAccelOffset': 0.0},
      'factor': {'customValue': 2.1, 'mode': 'source'}, 'friction': {'customValue': None, 'mode': 'source'},
    }}}, block=True)
    self.params.put_bool('OpenpilotEnabledToggle', True, block=True)
    self.params.put_bool('AlphaLongitudinalEnabled', True, block=True)
    self.params.put_bool('ForceAutoTuneOff', True, block=True)
    self.context = LiveContextSource(self.params)
    self.gateway = SettingsGateway(self.params, self.context)
    self.addCleanup(self.gateway.close)
    offroad = patch.object(self.context, 'offroad', return_value=True)
    self.offroad = offroad.start()
    self.addCleanup(offroad.stop)

  def page(self, name):
    return self.gateway.page(name, 'session', b'generation')

  @staticmethod
  def editable_inventory(page):
    return [(row['label'], row['available'], tuple(row['choices']), row['step'], row['minimum'], row['maximum'])
            for row in page['rows'] if row['choices'] or row['step']]

  def assert_no_car_cache(self):
    for key in ('CarParams', 'CarParamsPersistent', 'CarParamsCache'):
      self.assertFalse(Path(self.params.get_param_path(key)).exists(), key)

  def test_remote_climate_row_follows_hardware_and_selection(self):
    # Compare both UI contexts and image availability without reading or installing real firmware.
    label = 'Remote Climate Boots Comma'
    for kind, ready in (('pc', True), ('mici', True), ('mici', False)):
      with (self.subTest(kind=kind, ready=ready),
            patch('openpilot.starpilot.ui.panda_wake_feature.HARDWARE') as device,
            patch('openpilot.starpilot.ui.panda_wake_feature.firmware_ready', return_value=ready)):
        device.get_device_type.return_value = kind
        for selection in (None, 'HYUNDAI_IONIQ_6'):
          self.params.put('VehicleSelection', json.loads(encode(selection)), block=True)
          rows = self.editable_inventory(self.page('vehicle'))
          expected = [(label, ready, ('Off', 'On'), 0.0, 0.0, 0.0)] if kind == 'mici' and selection else []
          self.assertEqual([row for row in rows if row[0] == label], expected)
          self.assert_no_car_cache()

  def test_every_registered_page_matches_manual_configuration_without_cache(self):
    for alpha in (False, True):
      with self.subTest(alpha=alpha):
        self.params.put_bool('AlphaLongitudinalEnabled', alpha, block=True)
        self.params.put('VehicleSelection', json.loads(encode(None)), block=True)
        self.assertTrue(self.context.sample().editing_saved_vehicle)
        saved = {name: self.editable_inventory(self.page(name)) for name in sorted(PAGES)}
        self.params.put('VehicleSelection', json.loads(encode('HYUNDAI_IONIQ_6')), block=True)
        self.assertFalse(self.context.sample().editing_saved_vehicle)
        for name in sorted(PAGES):
          with self.subTest(page=name):
            current = self.editable_inventory(self.page(name))
            expected = saved[name]
            if name == 'developer':
              # gated by Park, not by the vehicle
              self.assertEqual([row[0] for row in expected[:2]], ['Use VOACC', 'Always Hold Enhanced Stops'])
              self.assertEqual([row[1] for row in expected[:2]], [False, False])
              self.assertEqual([row[1] for row in current[:2]], [True, True])
              expected = [(row[0], True, *row[2:]) for row in expected[:2]] + expected[2:]
            if name == 'vehicle':
              # Manual Galaxy profiles on comma hardware also offer an ignition-firmware action.
              # The saved native catalogue has no such action. The separate test checks its gates.
              from openpilot.common.hardware import HARDWARE
              if HARDWARE.get_device_type() in ('tici', 'tizi', 'mici'):
                label = 'Remote Climate Boots Comma'
                self.assertNotIn(label, [row[0] for row in expected])
                self.assertEqual([row[2:] for row in current if row[0] == label], [(('Off', 'On'), 0.0, 0.0, 0.0)])
                current = [row for row in current if row[0] != label]
            if name == 'profiles':
              # Saved configuration uses the native catalog; this preference is Galaxy-only.
              label = 'Disengage on Accelerator Pedal'
              self.assertNotIn(label, [row[0] for row in expected])
              self.assertEqual([row for row in current if row[0] == label],
                               [(label, True, ('Off', 'On'), 0.0, 0.0, 0.0)])
              current = [row for row in current if row[0] != label]
            self.assertEqual(expected, current)
        self.assert_no_car_cache()

  def test_stock_ioniq_configuration_can_save_slc_without_enabling_longitudinal(self):
    self.params.put_bool('AlphaLongitudinalEnabled', False, block=True)
    self.params.put('VehicleSelection', json.loads(encode('HYUNDAI_IONIQ_6')), block=True)
    context = self.context.sample()
    self.assertFalse(context.cp.openpilotLongitudinalControl)
    self.assertTrue(context.configuration_longitudinal)
    page = self.page('slc')
    index = next(i for i, row in enumerate(page['rows']) if row['label'].endswith('offset'))
    self.assertTrue(page['rows'][index]['available'])
    intent = self.gateway.preview(page['view'], index, 0, 'session', b'generation', value=3)
    self.assertTrue(self.gateway.confirm(intent['intent'], 'session', b'generation'))
    self.assertTrue(next(row for row in self.page('slc')['rows'] if row['label'] == 'Speed Limit Controller')['available'])
    self.assertFalse(self.params.get_bool('AlphaLongitudinalEnabled'))
    self.assertFalse(self.context.sample().cp.openpilotLongitudinalControl)
    self.assert_no_car_cache()

  def test_retired_fallback_is_absent_from_galaxy_without_rewriting_saved_bytes(self):
    path = Path(self.params.get_param_path('SLCFallback'))
    for raw in (b'0', b'1', b'2', b'broken'):
      with self.subTest(raw=raw):
        path.write_bytes(raw)
        self.assertFalse(any(row['label'] == 'Previous accepted limit' for row in self.page('slc')['rows']))
        self.assertEqual(path.read_bytes(), raw)

  def test_saved_and_manual_contexts_expose_expected_core_settings(self):
    offsets = self.page('slc')
    index = next(i for i, row in enumerate(offsets['rows']) if row['label'].endswith('offset'))
    intent = self.gateway.preview(offsets['view'], index, 0, 'session', b'generation', value=3)
    self.assertTrue(self.gateway.confirm(intent['intent'], 'session', b'generation'))
    self.assertTrue({'conditional', 'conditional/cem'}.isdisjoint(PAGES))
    expected = {
      'aol': ('Enable Always On Lateral', 'Brake pause below'),
      'lane_change': ('Allow lane changes', 'Minimum lane-change speed', 'Automatic Lane Changes', 'Lane Change Speed'),
      'slc': ('Speed Limit Controller', 'Confirm limits'),
      'profiles': ('Enhanced Stops', 'Selected Acceleration Profile', 'Selected Deceleration Profile'),
      'torque': ('Steering Controller', 'Turn Assist'),
      'torque/developer': ('Lat Accel', 'Friction', 'Actuator delay'),
      'wheel': ('Short press', 'Hold', 'Distance long press', 'MODE press', 'Star button'),
    }
    for selection in (None, 'HYUNDAI_IONIQ_6'):
      self.params.put('VehicleSelection', json.loads(encode(selection)), block=True)
      for name, labels in expected.items():
        with self.subTest(selection=selection, page=name):
          rows = {row['label']: row for row in self.page(name)['rows']}
          for label in labels:
            self.assertIn(label, rows)
            self.assertTrue(rows[label]['available'], (name, label))
            self.assertTrue(rows[label]['choices'] or rows[label]['step'], (name, label))
      self.assert_no_car_cache()

  def test_ioniq6_cruise_buttons_are_in_remapping_catalog(self):
    from openpilot.starpilot.car.hyundai.settings import configuration_wheel_policy
    cp = self.context.sample().cp
    policy = configuration_wheel_policy(cp)
    assert policy is not None
    self.assertFalse(policy.fixed_cruise_buttons)
    self.assertTrue(policy.lkas_button_supported)
    self.params.put('LKASButtonControl', 9, block=True)
    self.params.put('MainCruiseButtonControl', 10, block=True)
    labels = {row['label'] for row in self.page('wheel')['rows']}
    self.assertIn('LKAS press', labels)
    self.assertIn('Main cruise press', labels)
    self.assertIn('Distance long press', labels)
    self.assertEqual(self.params.get('LKASButtonControl'), 9)
    self.assertEqual(self.params.get('MainCruiseButtonControl'), 10)
    self.assert_no_car_cache()

  def test_every_advertised_default_is_accepted_by_its_owner(self):
    checked = 0
    for name in sorted(PAGES):
      count = len(self.page(name)['rows'])
      for index in range(count):
        page = self.page(name)
        if index >= len(page['rows']):
          break
        row = page['rows'][index]
        if not row['resetAvailable']:
          continue
        with self.subTest(page=name, label=row['label']):
          intent = self.gateway.preview(page['view'], index, 0, 'session', b'generation', reset_default=True)
          self.assertTrue(self.gateway.confirm(intent['intent'], 'session', b'generation'), (name, row['label'], row['defaultValue']))
          checked += 1
    self.assertGreater(checked, 100)
    self.assert_no_car_cache()

  def test_saved_configuration_cruise_force_stop_and_wheel_edits(self):
    self.params.put_bool("ForceStops", False, block=True)
    selection = self.params.get('VehicleSelection')
    profiles = self.page('profiles')
    rows = {row['label']: row for row in profiles['rows']}
    self.assertTrue(rows['Enhanced Stops']['available'])
    self.assertNotIn('Short press', rows)
    self.assertNotIn('Hold', rows)
    for label, key in (('Short press', 'CustomCruise'), ('Hold', 'CustomCruiseLong')):
      current = self.page('wheel')
      index = next(i for i, row in enumerate(current['rows']) if row['label'] == label)
      self.assertTrue(current['rows'][index]['available'], label)
      before = float(current['rows'][index]['value'])
      intent = self.gateway.preview(current['view'], index, 1, 'session', b'generation')
      self.assertTrue(self.gateway.confirm(intent['intent'], 'session', b'generation'))
      self.assertEqual(float(self.params.get(key)), before + 1.0)
    profiles = self.page('profiles')
    offset = next(row for row in profiles['rows'] if row['label'] == 'Stop Distance Adjustment')
    self.assertFalse(offset['available'])
    index = next(i for i, row in enumerate(profiles['rows']) if row['label'] == 'Enhanced Stops')
    intent = self.gateway.preview(profiles['view'], index, 1, 'session', b'generation')
    self.assertTrue(self.gateway.confirm(intent['intent'], 'session', b'generation'))
    self.assertTrue(self.params.get_bool('ForceStops'))
    self.assertTrue(next(row for row in self.page('profiles')['rows'] if row['label'] == 'Stop Distance Adjustment')['available'])
    for label, key in (('Distance long press', 'LongDistanceButtonControl'), ('MODE press', 'ModeButtonControl'),
                       ('Star button', 'StarButtonControl')):
      wheel = self.page('wheel')
      index = next(i for i, row in enumerate(wheel['rows']) if row['label'] == label)
      self.assertTrue(wheel['rows'][index]['available'], label)
      before = self.params.get(key)
      intent = self.gateway.preview(wheel['view'], index, 1, 'session', b'generation')
      self.assertTrue(self.gateway.confirm(intent['intent'], 'session', b'generation'))
      self.assertNotEqual(self.params.get(key), before)
    self.assertEqual(self.params.get('VehicleSelection'), selection)
    self.assert_no_car_cache()

  def test_alpha_off_allows_saved_long_preferences_without_runtime_activation(self):
    self.params.put_bool('AlphaLongitudinalEnabled', False, block=True)
    self.assertTrue(next(row for row in self.page('profiles')['rows'] if row['label'] == 'Enhanced Stops')['available'])
    rows = {row['label']: row for row in self.page('wheel')['rows']}
    for label in ('Short press', 'Hold'):
      self.assertTrue(rows[label]['available'], label)
    self.assertFalse(self.context.sample().cp.openpilotLongitudinalControl)
    self.assertFalse(self.params.get_bool('AlphaLongitudinalEnabled'))
    self.assert_no_car_cache()

  def test_saved_configuration_edit_is_revoked_by_onroad_or_selection_change(self):
    for change in ('onroad', 'selection'):
      with self.subTest(change=change):
        self.offroad.return_value = True
        self.params.put('VehicleSelection', json.loads(encode(None)), block=True)
        page = self.page('wheel')
        index = next(i for i, row in enumerate(page['rows']) if row['label'] == 'MODE press')
        before = self.params.get('ModeButtonControl')
        intent = self.gateway.preview(page['view'], index, 1, 'session', b'generation')
        if change == 'onroad':
          self.offroad.return_value = False
        else:
          self.params.put('VehicleSelection', json.loads(encode('CHEVROLET_BOLT_CC_2018_2021')), block=True)
        with self.assertRaises(SettingsChanged):
          self.gateway.confirm(intent['intent'], 'session', b'generation')
        self.assertEqual(self.params.get('ModeButtonControl'), before)
        self.assert_no_car_cache()
