from types import SimpleNamespace

from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.controls.controlsd import tesla_pedal_long_active, tesla_pedal_sources_current


def event(name, override=True, **disables):
  flags = dict.fromkeys(("userDisable", "softDisable", "immediateDisable"), False)
  flags.update(disables)
  return SimpleNamespace(name=name, overrideLongitudinal=override, **flags)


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

  def run_frames(self, frames):
    # Feeds frames through the function the way controlsd does, carrying the previous result as was_active
    was_active, results = False, []
    for events, overrides in frames:
      was_active = active(events, was_active=was_active, **overrides)
      results.append(was_active)
    return results

  def test_held_after_the_pedal_comes_up_while_the_event_is_listed(self):
    # carState reads the pedal up a frame before the event clears: that frame stays on the pedal path instead of
    # switching the controller off (which restarts the planner from the car's acceleration)
    self.assertEqual(self.run_frames([
      ([GAS], {}),                                       # pedal down, event listed
      ([GAS], {'gas_pressed': False}),                   # pedal up, event not cleared yet
      ([], {'gas_pressed': False}),                      # event cleared: off (longActive takes over)
      ([GAS], {'gas_pressed': False}),                   # a stale event alone does not restart it
    ]), [True, True, False, False])

  def test_never_entered_without_the_pedal(self):
    self.assertEqual(self.run_frames([([GAS], {'gas_pressed': False})] * 3), [False] * 3)

  def test_brake_or_another_override_drops_the_hold(self):
    for events, overrides in (([GAS], {'brake_pressed': True}), ([GAS, event('brakeHold')], {}),
                              ([GAS], {'long_active': True}), ([GAS], {'enabled': False})):
      with self.subTest(events=[e.name for e in events], **overrides):
        self.assertEqual(self.run_frames([
          ([GAS], {}),
          (events, {'gas_pressed': False, **overrides}),
          ([GAS], {'gas_pressed': False}),
        ]), [True, False, False])

  def test_disable_events_veto_an_existing_handoff(self):
    for flag in ("userDisable", "softDisable", "immediateDisable"):
      self.assertFalse(active([GAS, event("brakeHold", override=False, **{flag: True})], was_active=True))

  def test_pedal_handoff_uses_only_fresh_valid_sources(self):
    names = ("carState", "selfdriveState", "longitudinalPlan", "onroadEvents")
    now = 3_000_000_000
    sm = SimpleNamespace(seen=dict.fromkeys(names, True), alive=dict.fromkeys(names, True),
                         valid=dict.fromkeys(names, True), logMonoTime=dict.fromkeys(names, now))
    self.assertTrue(tesla_pedal_sources_current(sm, now))
    for name in names:
      sm.logMonoTime[name] = 1
      self.assertFalse(tesla_pedal_sources_current(sm, now))
      sm.logMonoTime[name] = now
      sm.valid[name] = False
      self.assertFalse(tesla_pedal_sources_current(sm, now))
      sm.valid[name] = True
