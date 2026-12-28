from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from opendbc.car import gen_empty_fingerprint
from opendbc.car.tesla.interface import CarInterface
from opendbc.car.tesla.values import CAR, CANBUS
from openpilot.common.params import Params
from openpilot.starpilot.galaxy.defaults_recovery import DefaultsRecovery
from openpilot.starpilot.galaxy.settings import AuthorityContext, LiveContextSource, SettingsChanged, SettingsGateway
from openpilot.starpilot.ui.feature_settings_owner import FeatureSettingsOwner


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
    return next(row for row in self.page('wheel')['rows'] if row['label'] == 'Three-finger tap')

  def intent(self, *, key='Disengage AOL on Brake', value='On', reset=False):
    page = self.page()
    index = next(i for i, row in enumerate(page['rows']) if row['label'] == key)
    return self.gateway.preview(page['view'], index, 0, 'session', b'generation',
                                value=None if reset else value, reset_default=reset)

  def confirm(self, intent):
    return self.gateway.confirm(intent['intent'], 'session', b'generation')

  def wheel_intent(self, label, value=None):
    page = self.page('wheel')
    index = next(i for i, row in enumerate(page['rows']) if row['label'] == label)
    return self.gateway.preview(page['view'], index, 1 if value is None else 0, 'session', b'generation', value=value)

  def test_galaxy_names_round_trip_through_unchanged_native_settings(self):
    native = FeatureSettingsOwner(self.params, lambda _: True, vehicle_params=lambda: self.context.cp,
                                  vehicle_fingerprint=lambda: self.context.cp.carFingerprint)
    assignments = Path(self.params.get_param_path('CarControlAssignments'))
    for galaxy, original in [('Disengage StarPilot', 'Disengage Openpilot'), ('Speed Limit Controller on/off', 'Toggle SpeedLimitController')]:
      self.assertTrue(self.confirm(self.wheel_intent('Nudge left', galaxy)))
      saved = json.loads(assignments.read_bytes())['bindings']['right_wheel_left']
      self.assertEqual(saved['label'], original)
      rows = {row.key: row for row in native.wheel.tesla.rows()}
      self.assertEqual(rows['tesla_input:right_wheel_left'].value, original)
      self.assertIn('Toggle NostalgiaMode', rows['tesla_input:right_wheel_left'].choices)
      self.assertEqual(rows['tesla_input:screen_three_finger_tap'].label, 'Tesla screen / Three-finger tap')
      self.assertEqual(next(row for row in self.page('wheel')['rows'] if row['label'] == 'Nudge left')['value'], galaxy)
    self.assertEqual([row.label for row in native.tesla_screen.set_speed.rows(True)],
                     ['Tesla CAN add-on cable', 'Comma can set speed on Tesla dashboard'])

  def test_galaxy_can_clear_a_retired_assignment(self):
    old = {'key': 'NostalgiaMode', 'value': None, 'label': 'Toggle NostalgiaMode'}
    saved = {'version': 1, 'vehicle': 'TESLA_MODEL_3', 'bindings': {'right_wheel_right': old}}
    path = Path(self.params.get_param_path('CarControlAssignments'))
    path.write_text(json.dumps(saved))
    row = next(row for row in self.page('wheel')['rows'] if row['label'] == 'Nudge right')
    self.assertNotIn(old['label'], row['choices'])
    self.assertEqual(row['repairValue'], 'Unassigned')
    self.assertEqual(json.loads(path.read_bytes()), saved)
    self.assertTrue(self.confirm(self.wheel_intent('Nudge right')))
    self.assertEqual(next(row for row in self.page('wheel')['rows'] if row['label'] == 'Nudge right')['value'], 'Unassigned')

  def test_tap_switch_changes_invalidate_pending_speed_and_assignment(self):
    cp = vehicle(alpha=True)
    self.context = AuthorityContext(True, cp, cp.to_bytes())
    self.assertTrue(self.confirm(self.wheel_intent('Three-finger tap', 'Set Speed To')))
    pending = [self.wheel_intent('Three-finger tap: set speed', '45'), self.wheel_intent('Three-finger tap', 'Bookmark')]
    path = Path(self.params.get_param_path('CarControlAssignments'))
    saved = path.read_bytes()
    self.params.put_bool('TeslaAOLScreenTap', True, block=True)
    for intent in pending:
      self.assertFalse(self.confirm(intent))
    self.assertEqual(path.read_bytes(), saved)
    self.assertEqual(self.tap()['value'], 'Always On Lateral on/off')
    self.assertNotIn('Three-finger tap: set speed', {row['label'] for row in self.page('wheel')['rows']})
    Path(self.params.get_param_path('TeslaAOLScreenTap')).write_bytes(b'bad')
    self.assertFalse(self.tap()['available'])
    self.assertTrue(self.confirm(self.wheel_intent('Nudge left', 'Bookmark')))

  def test_detected_harness_exposes_preferences_without_granting_native_permission(self):
    page = self.page()
    set_speed = {'Hardware', 'Tesla CAN add-on cable', 'Sync dashboard set speed'}
    self.assertEqual({row['label'] for row in page['rows']},
                     {'Disengage AOL on Brake', 'Alpha Longitudinal', 'Tesla Co-op Steering', 'Go Offroad in Park',
                      'Experimental Navigation', 'Nav Auto Drive'} | set_speed)
    self.assertTrue(all(row['available'] and row['value'] == 'Off' and row['defaultValue'] == 'Off'
                        for row in page['rows'] if row['label'] not in set_speed))
    cable, sync = (next(row for row in page['rows'] if row['label'] == label) for label in ('Tesla CAN add-on cable', 'Sync dashboard set speed'))
    # Once the cable is in, the buy and install links are gone.
    self.assertEqual((cable['value'], cable['status'], 'links' in cable), ('Detected', True, False))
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
    self.assertIn('Stop Always On Lateral when braking from the next car start?', intent['question'])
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

  def test_galaxy_switches_show_when_the_saved_choice_takes_effect(self):
    rows = {row['id']: row for row in self.page()['rows']}
    for key in ('TeslaAOLDisengageOnBrake', 'TeslaCoopSteering'):
      self.assertIn('next car start', rows[key]['reason'])
    self.assertNotIn('next car start', rows['TeslaSpeedSync']['reason'])
    intent = self.intent(key='Alpha Longitudinal')
    self.assertIn('next car start', intent['question'])
    self.assertIn(rows['AlphaLongitudinalEnabled']['reason'], intent['question'])
    self.assertLess(intent['question'].index('Sync dashboard set speed'), intent['question'].index('accelerate or brake unexpectedly'))
    for warning in ('accelerate or brake unexpectedly', 'fail to stop', 'automatic emergency braking', 'Do not rely on it'):
      self.assertIn(warning, rows['AlphaLongitudinalEnabled']['reason'])
      self.assertIn(warning, intent['question'])
    self.assertTrue(self.confirm(intent))
    updated = {row['id']: row for row in self.page()['rows']}
    self.assertEqual(updated['AlphaLongitudinalEnabled']['value'], 'On')
    self.assertIn('next car start', updated['TeslaSpeedSync']['reason'])

  def test_recovery_finds_tap_saved_off_before_wheel_assignments_existed(self):
    self.params.put_bool('TeslaAOLScreenTap', False, block=True)
    self.assertIsNone(self.params.get('CarControlAssignments'))
    recovery = DefaultsRecovery(self.gateway)
    view = recovery.snapshot('session', b'generation')
    selected = [row['id'] for row in view['rows'] if row['label'] == 'Three-finger tap' and row['resetAvailable']]
    self.assertEqual(len(selected), 1)
    pending = recovery.preview(view['view'], selected, 'session', b'generation')
    self.assertTrue(recovery.confirm(pending['intent'], 'session', b'generation')['saved'])
    self.assertEqual(self.tap()['value'], 'Always On Lateral on/off')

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
