from unittest.mock import patch

import pytest

from openpilot.starpilot.software.branches import branch_choices
from openpilot.starpilot.ui.software_options import SoftwareOptions
from openpilot.starpilot.ui.tests.test_software_update import native_fixture


def version_fixture():
  update = native_fixture(lambda: True)
  update.status['installed']['commit'] = 'a' * 40
  rows = [{'hash': sha * 40, 'date': '2026-12-06T00:00:00Z', 'subject': subject}
          for sha, subject in [('b', 'Latest version'), ('a', 'Installed'), ('c', 'Previous')]]
  update.operations['history'] = {'recent': {'branch': update.branch, 'head': 'b' * 40, 'entries': rows},
                                  'installed': rows[1:], 'downloaded': [], 'previous': rows[2], 'downloadedCommits': [],
                                  'currentReleaseNotes': 'Installed notes', 'downloadedReleaseNotes': 'Prepared notes'}
  return update


def test_channels_are_stable_testing_then_other_and_retain_legacy_aliases():
  choices = branch_choices(['zebra', 'testing', 'stable', 'alpha'])
  assert [row['name'] for row in choices['primary']] == ['stable', 'testing']
  assert choices['other'] == ['alpha', 'zebra']
  legacy = branch_choices(['Dom', 'StarPilot', 'zebra'])
  assert [row['label'] for row in legacy['primary']] == ['Stable', 'Testing']
  assert [row['name'] for row in legacy['primary']] == ['StarPilot', 'Dom']
  assert not any(row['available'] for row in branch_choices([])['primary'])


@pytest.mark.parametrize('compact', [False, True])
def test_other_branch_uses_text_input_then_metadata_only(compact):
  update = version_fixture()
  update.operations['availableBranches'] = ['stable', 'testing', 'feature/example']
  options = SoftwareOptions(update, compact=compact)
  with patch.object(options, 'choose') as choose, patch.object(options, 'input') as input_field:
    options.branch()
    assert [row[0] for row in choose.call_args.args[1]] == ['Stable', 'Testing', update.branch, 'Other…']
    choose.call_args.args[3]('other:')
    input_field.assert_called_once()
    input_field.call_args.args[2](' feature/example ')
  assert update.owner.action.call_args.args[:2] == ('versions', {'action': 'versions', 'branch': 'feature/example'})


@pytest.mark.parametrize('compact', [False, True])
def test_branch_input_rechecks_permission_and_rejects_unknown_branches(compact):
  update = version_fixture()
  options = SoftwareOptions(update, compact=compact)
  with patch.object(options, 'choose') as choose, patch.object(options, 'input') as input_field, patch.object(options, 'information') as info:
    options.branch()
    choose.call_args.args[3]('other:')
    entered = input_field.call_args.args[2]
    entered('not-published')
    info.assert_called_once()
    update.permitted = lambda: False
    entered(update.branch)
  update.owner.action.assert_not_called()


def test_pinned_selection_download_install_and_prepared_restart_use_expected_revision():
  update = version_fixture()
  assert [row['hash'] for row in update.versions] == ['b' * 40, 'a' * 40, 'c' * 40]
  assert update.selection_payload() is None
  update.selected_commit = 'b' * 40
  expected = {'branch': update.branch, 'expectedCommit': 'a' * 40, 'selectedCommit': 'b' * 40}
  assert update.selection_payload() == {'action': 'version', **expected}
  assert update.selection_payload(download_only=True) == {'action': 'download-version', **expected}
  update.operations['preparedCommit'] = 'b' * 40
  update.status['updater']['finalizedUpdateReady'] = True
  assert update.selection_payload() == {'action': 'install', **expected}
  assert update.selection_payload(download_only=True) is None
  assert update.release_notes == 'Prepared notes'
  assert not update.download_available
  update.selected_commit = 'c' * 40
  assert update.selection_payload() == {'action': 'rollback', 'branch': update.status['installed']['branch']}


def test_prepared_version_on_another_branch_is_not_shown_as_ready():
  update = version_fixture()
  update.operations['preparedCommit'] = 'b' * 40
  update.status['updater'].update(finalizedUpdateReady=True, targetBranch='another')
  update.selected_commit = 'b' * 40
  assert update.selection_payload()['action'] == 'version'
  assert update.release_notes == ''
  assert update.download_available


def test_latest_download_selects_preview_branch_before_requesting_fresh_head():
  update = version_fixture()
  update.draft_branch = 'Dom'
  update.operations['history']['recent'].update(branch='Dom')
  assert update.submit('download')
  assert [call.args[0] for call in update.owner.action.call_args_list] == ['select', 'download']
  assert update.owner.action.call_args.args[1] == {'action': 'download', 'branch': 'Dom'}


def test_selection_confirmation_keeps_the_reviewed_revision_when_selection_changes():
  update = version_fixture()
  update.selected_commit = 'b' * 40
  options = SoftwareOptions(update)
  with patch.object(options, 'confirm') as confirm:
    options.install_selection()
    update.selected_commit = 'c' * 40
    confirm.call_args.args[1]()
  assert update.owner.action.call_args.args[1]['selectedCommit'] == 'b' * 40



def test_metadata_and_download_progress_do_not_mix_percentages_or_duplicate_them():
  update = version_fixture()
  update.operations['progress'] = {'detail': 'Receiving objects: 42%', 'percent': 42}
  update.status['updater']['fast'] = {'check': {'state': 'checking', 'detail': 'Checking version metadata'}}
  assert update.operation_detail == 'Receiving objects: 42%'
  assert update.metadata_detail == 'Checking version metadata'


@pytest.mark.parametrize('pending,stage', [({'state': 'pending'}, None), (None, 'agnos'), (None, 'fetch')])
def test_restart_is_disabled_while_an_update_is_pending_or_preparing(pending, stage):
  update = version_fixture()
  update.operations.update(request=pending, progress={'stage': stage})
  assert not update.available('restart')
  assert not update.submit('restart', confirmed=True)
  update.owner.action.assert_not_called()


def test_restart_confirmation_submits_only_after_confirmation_and_rechecks_permission():
  update = version_fixture()
  options = SoftwareOptions(update)
  with patch.object(options, 'confirm') as confirm:
    options.restart()
    update.owner.action.assert_not_called()
    update.permitted = lambda: False
    confirm.call_args.args[1]()
    update.owner.action.assert_not_called()
    update.permitted = lambda: True
    confirm.call_args.args[1]()
  assert update.owner.action.call_args.args[1] == {'action': 'restart', 'confirmed': True}
