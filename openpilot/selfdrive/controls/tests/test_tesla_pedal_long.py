from types import SimpleNamespace

from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.controlsd import TESLA_GAS_RELEASE_FRAMES, tesla_gas_recent, tesla_pedal_long_active


def event(name, override=True):
  return SimpleNamespace(name=name, overrideLongitudinal=override)


GAS = event('gasPressedOverride')


def active(events, **overrides):
  args = {'pedal_commands': True, 'enabled': True, 'long_active': False, 'gas_pressed': True, 'brake_pressed': False,
          'selfdrive_enabled': True}
  args.update(overrides)
  return tesla_pedal_long_active(events=events, **args)


class TestTeslaPedalLong(OpenpilotTestCase):
  def test_runs_only_with_the_gas_override_event(self):
    self.assertTrue(active([GAS]))
    self.assertTrue(active([GAS, event('preEnableStandstill', override=False)]))

  def test_no_override_event_is_not_active(self):
    # Gas pressed but no override event (e.g. before selfdrived raises it): stays off
    self.assertFalse(active([]))
    self.assertFalse(active([event('preEnableStandstill', override=False)]))

  def test_any_other_longitudinal_override_is_not_active(self):
    self.assertFalse(active([GAS, event('brakeHold')]))
    self.assertFalse(active([event('brakeHold')]))

  def test_each_condition_is_required(self):
    for name, value in (('pedal_commands', False), ('enabled', False), ('long_active', True), ('gas_pressed', False),
                        ('brake_pressed', True), ('selfdrive_enabled', False)):
      with self.subTest(name=name):
        self.assertFalse(active([GAS], **{name: value}))

  def test_release_frame_bridged_while_the_event_is_listed(self):
    # carState reads the pedal up a frame before selfdrived clears the event: that frame stays on the pedal path
    # instead of switching the controller off (which restarts the planner from the car's acceleration)
    _, left = tesla_gas_recent(True, 0)
    gas, left = tesla_gas_recent(False, left)
    self.assertTrue(gas)
    self.assertTrue(active([GAS], gas_pressed=gas))
    # Once the event clears, the bridge alone does nothing
    self.assertFalse(active([], gas_pressed=gas))

  def test_release_bridge_is_short(self):
    _, left = tesla_gas_recent(True, 0)
    states = []
    for _ in range(TESLA_GAS_RELEASE_FRAMES + 2):
      gas, left = tesla_gas_recent(False, left)
      states.append(gas)
    self.assertEqual(states, [True] * TESLA_GAS_RELEASE_FRAMES + [False, False])
    # Never pressed: never recent
    self.assertEqual(tesla_gas_recent(False, 0), (False, 0))
