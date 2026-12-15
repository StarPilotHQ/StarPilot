import unittest
from dataclasses import FrozenInstanceError, replace

from openpilot.starpilot.ui.home_state import HomeAction, HomeActionKind, HomeInput
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.preview_home import reference_state


class TestHomeActions(unittest.TestCase):
  def setUp(self):
    self.actions = []
    self.state = reference_state()

  def test_compact_short_press_opens_settings_without_changing_state(self):
    handler = HomeInput(Profile.COMPACT, self.actions.append)
    handler.press(200, 100, 10)
    handler.release(200, 100, 10.5, self.state)
    self.assertEqual(self.actions, [HomeAction(HomeActionKind.OPEN_SETTINGS)])
    self.assertFalse(self.state.experimental_enabled)

  def test_compact_right_edge_is_upstream_alerts_pill_zone(self):
    handler = HomeInput(Profile.COMPACT, self.actions.append)
    handler.press(500, 200, 10)
    handler.release(500, 200, 10.5, self.state)
    self.assertEqual(self.actions, [HomeAction(HomeActionKind.OPEN_ALERTS)])

  def test_long_press_requests_one_change_and_consumes_release(self):
    for enabled in (False, True):
      with self.subTest(enabled=enabled):
        self.actions.clear()
        state = replace(self.state, experimental_enabled=enabled)
        handler = HomeInput(Profile.COMPACT, self.actions.append)
        handler.press(200, 100, 10)
        handler.tick(10.5, state)
        self.assertEqual(self.actions, [])
        handler.tick(10.501, state)
        handler.tick(12, state)
        handler.release(200, 100, 15, state)
        handler.tick(20, state)
        self.assertEqual(self.actions, [HomeAction(HomeActionKind.SET_EXPERIMENTAL, not enabled)])
        self.assertEqual(state.experimental_enabled, enabled)

  def test_unavailable_long_press_cannot_toggle_or_open_settings(self):
    handler = HomeInput(Profile.COMPACT, self.actions.append)
    handler.press(200, 100, 10)
    handler.release(200, 100, 11, replace(self.state, experimental_available=False))
    self.assertEqual(self.actions, [])

  def test_capability_is_rechecked_at_activation(self):
    handler = HomeInput(Profile.COMPACT, self.actions.append)
    handler.press(200, 100, 10)
    handler.tick(10.4, self.state)
    handler.tick(10.6, replace(self.state, experimental_available=False))
    handler.tick(12, self.state)
    self.assertEqual(self.actions, [])

  def test_leaving_home_restarts_hold_when_pointer_returns(self):
    handler = HomeInput(Profile.COMPACT, self.actions.append)
    handler.press(200, 100, 10)
    handler.move(600, 100, 10.4)
    handler.tick(11, self.state)
    handler.move(200, 100, 12)
    handler.tick(12.4, self.state)
    self.assertEqual(self.actions, [])
    handler.release(200, 100, 12.6, self.state)
    self.assertEqual(self.actions, [HomeAction(HomeActionKind.SET_EXPERIMENTAL, True)])

  def test_cancel_or_release_outside_cannot_dispatch(self):
    handler = HomeInput(Profile.COMPACT, self.actions.append)
    handler.press(200, 100, 10)
    handler.cancel()
    handler.release(200, 100, 11, self.state)
    handler.press(200, 100, 12)
    handler.release(600, 100, 13, self.state)
    handler.press(-1, 100, 14)
    handler.release(200, 100, 15, self.state)
    self.assertEqual(self.actions, [])

  def test_large_settings_and_mode_actions_respect_distinct_targets(self):
    handler = HomeInput(Profile.LARGE, self.actions.append)
    handler.press(140, 700, 10, self.state)
    handler.release(140, 700, 10.1, self.state)
    handler.press(520, 500, 11, self.state)
    handler.tick(15, self.state)
    handler.release(520, 500, 16, self.state)
    handler.press(520, 500, 21, self.state)
    handler.release(520, 682, 21.1, self.state)
    handler.press(100, 640, 22, self.state)
    handler.release(100, 690, 22.1, self.state)
    self.assertEqual(self.actions, [HomeAction(HomeActionKind.OPEN_SETTINGS), HomeAction(HomeActionKind.OPEN_TOGGLES)])

  def test_large_model_updates_and_week_card_only_activate_on_pointer_release(self):
    handler = HomeInput(Profile.LARGE, self.actions.append)
    for x, y, action in ((300, 390, HomeActionKind.OPEN_MODELS), (620, 700, HomeActionKind.OPEN_SOFTWARE),
                         (1500, 700, HomeActionKind.OPEN_JOURNAL)):
      with self.subTest(action=action):
        self.actions.clear()
        handler.press(x, y, 5, self.state)
        self.assertEqual(self.actions, [])
        handler.release(x, y, 5.1, self.state)
        self.assertEqual(self.actions, [HomeAction(action)])

  def test_journal_only_accepts_home_action_and_checks_current_view(self):
    handler = HomeInput(Profile.LARGE, self.actions.append)
    journal = replace(self.state, journal_open=True)
    handler.press(1500, 700, 1, self.state)
    handler.release(1500, 700, 1.1, journal)
    handler.press(140, 700, 2, journal)
    handler.release(140, 700, 2.1, journal)
    handler.press(140, 160, 3, journal)
    handler.release(140, 160, 3.1, journal)
    self.assertEqual(self.actions, [HomeAction(HomeActionKind.CLOSE_JOURNAL)])

  def test_big_home_connect_cell_is_the_only_pairing_entry_for_both_account_states(self):
    handler = HomeInput(Profile.LARGE, self.actions.append)
    for paired in (False, True):
      state = replace(self.state, paired=paired)
      handler.press(150, 830, 10, state)  # former standalone pairing button
      handler.release(150, 830, 10.1, state)
      handler.press(1330, 950, 11, state)
      self.assertEqual(self.actions, [])
      handler.release(1330, 950, 11.1, state)
      self.assertEqual(self.actions, [HomeAction(HomeActionKind.OPEN_CONNECT)])
      self.actions.clear()
      handler.press(1570, 950, 12, state)
      handler.release(1587, 950, 12.1, state)
      self.assertEqual(self.actions, [])

  def test_large_privacy_shortcut_only_exists_while_recording(self):
    handler = HomeInput(Profile.LARGE, self.actions.append)
    for recording in (False, True):
      state = replace(self.state, recording_audio=recording)
      handler.press(1060, 483, 1, state)
      handler.release(1060, 483, 1.1, state)
    self.assertEqual(self.actions, [HomeAction(HomeActionKind.OPEN_PRIVACY)])

  def test_nested_view_data_is_immutable(self):
    with self.assertRaises(FrozenInstanceError):
      assert self.state.stats is not None
      self.state.stats.all_time.__setattr__("drives", 5)
    with self.assertRaises(FrozenInstanceError):
      self.state.__setattr__("experimental_enabled", True)
    assert self.state.stats is not None
    self.assertIsInstance(self.state.stats.records, tuple)


if __name__ == "__main__":
  unittest.main()
