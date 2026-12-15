from dataclasses import replace
import tempfile
import unittest

from opendbc.car import gen_empty_fingerprint
from opendbc.car.tesla.interface import CarInterface
from opendbc.car.tesla.values import CAR, CANBUS
from openpilot.common.params import Params
from openpilot.starpilot.galaxy.defaults_recovery import DefaultsRecovery
from openpilot.starpilot.galaxy.settings import AuthorityContext, SettingsChanged, SettingsGateway


def vehicle(*, harness=True, marker=True, bus=1, length=8):
  fingerprint = gen_empty_fingerprint()
  if marker:
    fingerprint[CANBUS.autopilot_party][0x489] = 8
  if harness:
    fingerprint[bus][0x3DF] = length
  return CarInterface.get_params(CAR.TESLA_MODEL_3, fingerprint, [], False, False, False)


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

  def intent(self, *, key='Stop Always On Lateral when braking', value='On', reset=False):
    page = self.page()
    index = next(i for i, row in enumerate(page['rows']) if row['label'] == key)
    return self.gateway.preview(page['view'], index, 0, 'session', b'generation',
                                value=None if reset else value, reset_default=reset)

  def confirm(self, intent):
    return self.gateway.confirm(intent['intent'], 'session', b'generation')

  def test_detected_harness_exposes_preferences_without_granting_native_permission(self):
    page = self.page()
    set_speed = {'Hardware', 'Tesla CAN add-on cable', 'Sync dashboard set speed'}
    self.assertEqual({row['label'] for row in page['rows']},
                     {'Stop Always On Lateral when braking', 'Alpha Longitudinal', 'Tesla Co-op Steering'} | set_speed)
    self.assertTrue(all(row['available'] and row['value'] == 'Off' and row['defaultValue'] == 'Off'
                        for row in page['rows'] if row['label'] not in set_speed))
    cable, sync = (next(row for row in page['rows'] if row['label'] == label) for label in ('Tesla CAN add-on cable', 'Sync dashboard set speed'))
    # Once the cable is in, the buy and install links are gone.
    self.assertEqual((cable['value'], cable['status'], 'links' in cable), ('Detected', True, False))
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

  def test_galaxy_switches_show_when_the_saved_choice_takes_effect(self):
    rows = {row['id']: row for row in self.page()['rows']}
    for key in ('AlphaLongitudinalEnabled', 'TeslaAOLDisengageOnBrake', 'TeslaCoopSteering'):
      self.assertIn('next car start', rows[key]['reason'])
    self.assertNotIn('next car start', rows['TeslaSpeedSync']['reason'])
    intent = self.intent(key='Alpha Longitudinal')
    for warning in ('accelerate or brake unexpectedly', 'fail to stop', 'be ready to brake immediately', 'Never rely on it'):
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
        self.assertEqual('Stop Always On Lateral when braking' in labels, options != {'marker': False})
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
