from dataclasses import replace
import tempfile
import unittest
from unittest.mock import patch

from opendbc.car import gen_empty_fingerprint
from opendbc.car.tesla.interface import CarInterface
from opendbc.car.tesla.values import CAR, CANBUS
from openpilot.common.params import Params
from openpilot.starpilot.galaxy.settings import AuthorityContext, LiveContextSource, SettingsChanged, SettingsGateway


def vehicle(*, harness=True, marker=True, bus=1, length=8, alpha=False):
  fingerprint = gen_empty_fingerprint()
  if marker:
    fingerprint[CANBUS.autopilot_party][0x489] = 8
  if harness:
    fingerprint[bus][0x3DF] = length
  return CarInterface.get_params(CAR.TESLA_MODEL_3, fingerprint, [], alpha, False, False)


class TestTeslaScreenSettings(unittest.TestCase):
  def setUp(self):
    temporary = tempfile.TemporaryDirectory()
    self.addCleanup(temporary.cleanup)
    self.params = Params(temporary.name)
    cp = vehicle()
    self.context = AuthorityContext(True, cp, cp.to_bytes())
    self.gateway = SettingsGateway(self.params, self, clock=lambda: 100.0)

  def sample(self) -> AuthorityContext:
    return self.context

  def page(self, page='vehicle'):
    return self.gateway.page(page, 'session', b'generation')

  def tap(self):
    return next(row for row in self.page('wheel')['rows'] if row['label'] == 'Tesla screen / Three-finger tap')

  def intent(self, *, key='Disengage AOL on Brake', value='On', reset=False):
    page = self.page()
    index = next(i for i, row in enumerate(page['rows']) if row['label'] == key)
    return self.gateway.preview(page['view'], index, 0, 'session', b'generation',
                                value=None if reset else value, reset_default=reset)

  def confirm(self, intent):
    return self.gateway.confirm(intent['intent'], 'session', b'generation')

  def test_detected_harness_exposes_preferences_without_granting_native_permission(self):
    page = self.page()
    set_speed = {'Tesla CAN add-on cable', 'Comma can set speed on Tesla dashboard'}
    self.assertEqual({row['label'] for row in page['rows']},
                     {'Disengage AOL on Brake', 'Alpha Longitudinal', 'Tesla Co-op Steering', 'Go Offroad in Park'} | set_speed)
    self.assertTrue(all(row['available'] and row['value'] == 'Off' and row['defaultValue'] == 'Off'
                        for row in page['rows'] if row['label'] not in set_speed))
    cable, sync = (next(row for row in page['rows'] if row['label'] == label) for label in sorted(set_speed, reverse=True))
    self.assertEqual((cable['value'], cable['status'], [link['label'] for link in cable['links']]),
                     ('Detected', True, ['Buy the cable', 'Install guide']))
    self.assertEqual(cable['id'], 'tesla-cable-status')
    self.assertFalse(cable['action'])
    self.assertIs(sync.get('alphaLong'), True)
    # Alpha Longitudinal is off on this car, so the switch shows grayed with the reason.
    self.assertEqual((sync['value'], sync['available'], sync['defaultValue']), ('Off', False, 'Off'))
    self.assertIn('Vehicle Settings', {row['label'] for row in self.page('hub')['rows']})
    master = next(row for row in self.page('aol')['rows'] if row['label'] == 'Enable Always On Lateral')
    self.assertTrue(master['available'], 'The user must be able to enable AOL before requesting screen gestures')
    self.assertIn('Always On Lateral on/off', self.tap()['choices'], 'the three-finger tap is chosen in Wheel Controls')
    intent = self.intent()
    self.assertIn('next startup', intent['question'])
    self.assertTrue(self.confirm(intent))
    self.assertTrue(self.params.get_bool('TeslaAOLDisengageOnBrake'))
    self.assertIsNone(self.params.get('TeslaAOLScreenTap'), 'the brake preference does not touch the tap')
    self.assertEqual(self.context.cp.safetyConfigs[0].safetyParam, 0, 'Saving preferences does not mutate live native authority')
    self.gateway = SettingsGateway(self.params, self, clock=lambda: 100.0)
    self.assertTrue(self.confirm(self.intent(reset=True)))
    self.assertFalse(self.params.get_bool('TeslaAOLDisengageOnBrake'))

  def test_offroad_editor_keeps_loaded_alpha_locks_until_next_start(self):
    source = LiveContextSource(self.params)
    gateway = SettingsGateway(self.params, source)
    self.addCleanup(gateway.close)
    with patch.object(source, 'offroad', return_value=True), patch.object(source, 'runtime_vehicle') as runtime:
      for loaded in (False, True):
        cp = vehicle(alpha=loaded)
        runtime.return_value = cp, cp.to_bytes()
        for saved in (False, True):
          with self.subTest(loaded=loaded, saved=saved):
            self.params.put_bool('AlphaLongitudinalEnabled', saved, block=True)
            self.assertTrue(source.sample().configuration_longitudinal)
            self.assertEqual(gateway.alpha_long_off(), not loaded)
            for page, key in (('profiles', 'ForceStops'), ('slc', 'SpeedLimitController'), ('curve', 'CurveSpeedController')):
              view = gateway.page(page, 'session', b'generation')
              index = next(i for i, row in enumerate(view['rows']) if row['id'] == key)
              row = view['rows'][index]
              self.assertEqual(row.get('alphaLong', False), not loaded)
              if not loaded:
                self.assertFalse(row['available'])
                with self.assertRaises(SettingsChanged):
                  gateway.preview(view['view'], index, 1, 'session', b'generation')

  def test_missing_cable_takes_priority_over_alpha_long(self):
    cp = vehicle(harness=False)
    self.context = AuthorityContext(True, cp, cp.to_bytes())
    sync = next(row for row in self.page()['rows'] if row['id'] == 'TeslaSpeedSync')
    for row in (sync, self.tap()):
      self.assertTrue(row.get('cableRequired'))
      self.assertNotIn('alphaLong', row)
      self.assertNotIn('alphaLongChoices', row)

  def test_absent_wrong_bus_or_unqualified_car_hides_screen_controls(self):
    for options in ({'harness': False}, {'marker': False}, {'bus': 0}, {'length': 7}):
      with self.subTest(options=options):
        cp = vehicle(**options)
        self.context = AuthorityContext(True, cp, cp.to_bytes())
        labels = {row['label'] for row in self.page()['rows']}
        self.assertNotIn('Three-Finger AOL Tap', labels)
        self.assertEqual('Disengage AOL on Brake' in labels, options != {'marker': False})
        self.assertNotIn('Always On Lateral on/off', self.tap()['choices'])

  def test_stale_vehicle_or_onroad_change_rejects_saved_intent(self):
    intent = self.intent()
    before = self.params.get('TeslaAOLDisengageOnBrake')
    self.context = replace(self.context, parked=False)
    self.assertFalse(self.confirm(intent))
    self.assertEqual(self.params.get('TeslaAOLDisengageOnBrake'), before)
    self.assertFalse(any(row['available'] for row in self.page()['rows']))
    self.context = replace(self.context, parked=True)
    intent = self.intent()
    cp = vehicle(harness=False)
    self.context = AuthorityContext(True, cp, cp.to_bytes())
    with self.assertRaises(SettingsChanged):
      self.confirm(intent)
    self.assertFalse(self.params.get_bool('TeslaAOLDisengageOnBrake'))
