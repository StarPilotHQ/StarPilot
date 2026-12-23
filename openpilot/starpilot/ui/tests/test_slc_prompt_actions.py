from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from openpilot.starpilot.favorites.actions import ACCEPT_LIMIT, REJECT_LIMIT, mapped_actions
from openpilot.starpilot.ui.feature_settings_state import FeatureRow
from openpilot.starpilot.ui.onroad_state import SlcActionKind, SlcUiRequest
from openpilot.starpilot.ui.slc_prompt_actions import prompt_actions


def rig(**changes):
  live = NS(**({'enabled': True, 'hasPending': True, 'automaticAdoptionPending': False, 'sessionId': 'drive', 'decisionId': 7,
                'presentationId': 9, 'pendingSpeedLimit': 22., 'speedLimit': 0.} | changes))
  shell = NS(slc_car_actions=Mock(), _favorite_authority=Mock(return_value=True), _live_slc_message=Mock(return_value=live))
  shell.slc_car_actions.dispatch.return_value = True
  return shell, NS(params=NS(get_bool=Mock(return_value=False))), live


def press(action):
  assert action.invoke is not None
  return action.invoke()


@pytest.mark.parametrize('key,kind', [(ACCEPT_LIMIT, SlcActionKind.ACCEPT), (REJECT_LIMIT, SlcActionKind.REJECT)])
def test_answers_the_open_prompt(key, kind):
  shell, ui, _ = rig()
  action = prompt_actions(shell, ui, 'drive')[key]
  assert action.available and press(action)
  shell.slc_car_actions.dispatch.assert_called_once_with(SlcUiRequest(kind, 'drive', 7, 9, 22.))


@pytest.mark.parametrize('changes', [{'hasPending': False}, {'automaticAdoptionPending': True}, {'enabled': False}])
def test_unavailable_without_a_manual_prompt(changes):
  shell, ui, _ = rig(**changes)
  for action in prompt_actions(shell, ui, 'drive').values():
    assert not action.available and not press(action)
  shell.slc_car_actions.dispatch.assert_not_called()


def test_rechecks_the_prompt_and_authority_when_pressed():
  shell, ui, live = rig()
  action = prompt_actions(shell, ui, 'drive')[ACCEPT_LIMIT]
  live.hasPending = False
  assert not press(action)
  live.hasPending = True
  shell._favorite_authority.return_value = False
  assert not press(action)
  shell._favorite_authority.return_value = True
  ui.params.get_bool.return_value = True
  assert not press(action)
  shell.slc_car_actions.dispatch.assert_not_called()


def test_confirmation_setting_is_not_labelled_like_an_accept_button():
  row = FeatureRow('SLCConfirmation', 'Confirm limits', 'Off', choices=('Off', 'Both'), available=True)
  actions = mapped_actions(lambda page: NS(title='Speed Limit Controller', rows=(row,) if page == 'slc' else ()), Mock(),
                           lambda: NS(rows=()), Mock())
  assert actions['SLCConfirmation'].label == 'Change Limit Confirmation Mode'
  assert actions[ACCEPT_LIMIT].label == 'Accept Speed Limit' and actions[REJECT_LIMIT].label == 'Reject Speed Limit'
