from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import patch, MagicMock
import unittest

from openpilot.starpilot.ui.onroad_state import OnroadState, SpeedLimitObservation, ObservationKind, horizon_card
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.large_speed_geometry import LARGE_SIGN_SCALE
from openpilot.starpilot.ui.onroad_customization import default_document
from openpilot.starpilot.ui.speed_limit_widget import SpeedLimitWidget
from openpilot.starpilot.ui.stop_sign_widget import render_stop_sign, stop_sign_bounds


class TestStopSignWidget(unittest.TestCase):
  def state(self):
    state = OnroadState(True, True, 10., 55., SpeedLimitObservation(ObservationKind.VALID, 'vision', 15.))
    return replace(state, observed_ns=10_000_000_000, stop_sign_observed_ns=9_000_000_000)

  def test_approved_full_screen_positions(self):
    state = self.state()
    self.assertEqual(stop_sign_bounds(Profile.COMPACT, state)[:3], (220, 18, 70.))
    left, top, size, _ = stop_sign_bounds(Profile.LARGE, state)
    card = horizon_card(state)
    self.assertGreater(card.rect[0], state.viewport_width / 2)
    self.assertAlmostEqual(left + size + 24, card.rect[0])
    assert card.slot is not None
    self.assertAlmostEqual(top + size / 2, (card.slot[1] + card.slot[3]) / 2)
    self.assertAlmostEqual(size, 100 * LARGE_SIGN_SCALE)
    scaled = default_document()
    scaled['layouts']['large']['cruise_limits'].update(x=88, scale=125)
    scaled_state = replace(state, customization=scaled)
    scaled_card = horizon_card(scaled_state)
    v_left, v_top, v_size, _ = stop_sign_bounds(Profile.LARGE, scaled_state)
    self.assertLess(scaled_card.rect[0], state.viewport_width / 2)
    self.assertAlmostEqual(v_left, scaled_card.rect[0] + scaled_card.rect[2] + 24 * 1.25)
    assert scaled_card.slot is not None
    self.assertAlmostEqual(v_top + v_size / 2, (scaled_card.slot[1] + scaled_card.slot[3]) / 2)
    self.assertAlmostEqual(v_size, 100 * LARGE_SIGN_SCALE * 1.25)

  def test_camera_age_expiry_and_missing_observation_hide(self):
    state = self.state()
    for stamp, visible in [(9_000_000_000, True), (8_500_000_000, False), (0, False), (10_000_000_001, False)]:
      with patch('openpilot.starpilot.ui.stop_sign_widget.draw_stop_sign') as draw:
        render_stop_sign(NS(profile=Profile.COMPACT), replace(state, stop_sign_observed_ns=stamp))
        self.assertEqual(draw.called, visible)

  def test_stop_is_independent_of_a_missing_numeric_speed_read(self):
    state = replace(self.state(), speed_limit=SpeedLimitObservation())
    widget = SpeedLimitWidget.__new__(SpeedLimitWidget)
    widget.profile = Profile.COMPACT
    widget.fonts = MagicMock(profile=Profile.COMPACT)
    widget.pulse = MagicMock()
    with patch('openpilot.starpilot.ui.stop_sign_widget.draw_stop_sign') as draw:
      widget.render(state)
    draw.assert_called_once()

  def test_stop_remains_visible_when_speed_display_and_slc_are_disabled(self):
    state = self.state()
    state = replace(state, speed_limit=SpeedLimitObservation(),
                    appearance=replace(state.appearance, show_speed_limit_sign=False))
    self.assertFalse(state.speed_limit.action_enabled)
    widget = SpeedLimitWidget.__new__(SpeedLimitWidget)
    widget.profile = Profile.COMPACT
    widget.fonts = MagicMock(profile=Profile.COMPACT)
    widget.pulse = MagicMock()
    with patch('openpilot.starpilot.ui.stop_sign_widget.draw_stop_sign') as draw:
      widget.render(state)
    draw.assert_called_once()
