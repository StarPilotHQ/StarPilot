from types import SimpleNamespace

from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.controlsd import tesla_pedal_long_active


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
