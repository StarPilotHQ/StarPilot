from types import SimpleNamespace
from unittest.mock import Mock, patch

from openpilot.starpilot.ui.software_update import NativeSoftwareUpdate


class ImmediateThread:
  def __init__(self, target, daemon):
    self.target = target

  def start(self):
    self.target()


def test_native_selected_branch_and_rollback_use_existing_owner():
  calls = []
  status = {"installed": {"branch": "Dom"}, "updater": {"fast": {"detail": "Receiving objects: 50%"}}}
  owner = SimpleNamespace(
    status=SimpleNamespace(snapshot=lambda **kwargs: dict(status)),
    snapshot=lambda **kwargs: {"selectedTarget": "Other", "canFastUpdate": True, "canRollback": True,
                              "progress": {"detail": "Receiving objects", "percent": 50}},
    action=lambda action, payload, authorized: calls.append((action, payload, authorized())),
  )
  with (
    patch('openpilot.starpilot.ui.software_update.SoftwareOperations', return_value=owner),
    patch('openpilot.starpilot.ui.software_update.threading.Thread', ImmediateThread),
  ):
    update = NativeSoftwareUpdate(lambda: True)
    update.refresh()
    assert update.detail() == "Receiving objects (50%)"
    assert update.available('fast')
    assert update.submit('fast')
    assert update.submit('rollback')
  assert calls == [('fast', {'action': 'fast', 'branch': 'Other'}, True), ('rollback', {'action': 'rollback', 'branch': 'Dom'}, True)]


def test_native_fresh_permission_loss_prevents_submission():
  allowed = [True]
  with patch('openpilot.starpilot.ui.software_update.SoftwareOperations') as owner:
    update = NativeSoftwareUpdate(lambda: allowed[0])
    allowed[0] = False
    assert not update.submit('fast')
    owner.return_value.action.assert_not_called()


def test_native_refresh_keeps_actions_stable_and_submission_blocks_them():
  queued, calls = [], []

  class DeferredThread(ImmediateThread):
    def start(self):
      queued.append(self.target)

  status = {"installed": {"branch": "Dom"}, "updater": {"fast": {"detail": "Already up to date."}}}
  owner = SimpleNamespace(
    status=SimpleNamespace(snapshot=lambda **kwargs: dict(status)),
    snapshot=lambda **kwargs: {"selectedTarget": "Dom", "canFastUpdate": True, "canRollback": True,
                              "progress": {"detail": "Already up to date."}},
    action=lambda action, payload, authorized: calls.append(action),
  )
  with (
    patch('openpilot.starpilot.ui.software_update.SoftwareOperations', return_value=owner),
    patch('openpilot.starpilot.ui.software_update.threading.Thread', DeferredThread),
  ):
    update = NativeSoftwareUpdate(lambda: True)
    update.refresh()
    assert not update.available('fast')
    queued.pop(0)()
    update.error = "Transient read failure"
    update.next_refresh = 0
    update.refresh()
    assert update.available('fast') and update.available('rollback')
    update.refresh()
    assert len(queued) == 1
    queued.pop(0)()
    assert update.detail() == "Already up to date."
    update.next_refresh = 0
    update.refresh()
    assert update.submit('fast')
    assert not update.available('fast') and not update.available('rollback')
    assert not update.submit('rollback')
    queued.pop(0)()
    assert not update.available('fast')
    assert calls == []
    queued.pop(0)()
    assert calls == ['fast']
    assert update.available('fast') and update.available('rollback')


def native_fixture(permitted):
  """Real UI adapter with an in-memory backend and synchronous worker."""
  operations = {'selectedTarget': 'SecretGoodStarPilot', 'availableBranches': ['SecretGoodStarPilot', 'Dom', 'new', 'old'],
                'canCheck': True, 'canDownload': True, 'canSelect': True, 'canInstall': True, 'canFastUpdate': True, 'canRollback': True,
                'canConfigure': True, 'automaticDownloads': True, 'progress': {}, 'request': None}
  status = {'installed': {'branch': 'SecretGoodStarPilot'}, 'updater': {'targetChangeFound': False, 'targetBranch': 'SecretGoodStarPilot', 'fast': None}}
  owner = SimpleNamespace(status=SimpleNamespace(snapshot=lambda: dict(status)), snapshot=lambda **kwargs: operations.copy(),
                          action=Mock(), close=Mock())
  with patch('openpilot.starpilot.ui.software_update.SoftwareOperations', return_value=owner):
    update = NativeSoftwareUpdate(permitted)
  update.status = dict(status, operations=operations)
  update.refresh = Mock()
  original_start = update._start
  def start(payload):
    with patch('openpilot.starpilot.ui.software_update.threading.Thread', ImmediateThread):
      original_start(payload)
  update._start = start
  return update


def test_compact_check_download_install_and_branch_use_shared_adapter():
  from openpilot.system.ui.lib.application import MousePos
  from openpilot.selfdrive.ui.mici.layouts.settings.software import CheckUpdateButton, TargetBranchButton
  from openpilot.selfdrive.ui.mici.widgets.button import BigButton
  update = native_fixture(lambda: True)
  with patch.object(BigButton, '_handle_mouse_release'):
    check = CheckUpdateButton.__new__(CheckUpdateButton)
    check.owner = update
    check._handle_mouse_release(MousePos(0, 0))
    assert update.owner.action.call_args.args[0] == 'check'
    update.status['updater']['targetChangeFound'] = True
    check._handle_mouse_release(MousePos(0, 0))
    assert update.owner.action.call_args.args[0] == 'check'
  branch = TargetBranchButton.__new__(TargetBranchButton)
  branch.owner = update
  branch._on_select('Dom')
  assert update.owner.action.call_args.args[:2] == ('versions', {'action': 'versions', 'branch': 'Dom'})


def test_native_capabilities_prevent_stale_install_and_offroad_actions():
  allowed = [True]
  update = native_fixture(lambda: allowed[0])
  update.operations['canInstall'] = False
  assert not update.submit('install')
  allowed[0] = False
  for action in ('check', 'download', 'select', 'update', 'rollback', 'preferences'):
    assert not update.submit(action)
  update.owner.action.assert_not_called()


def test_native_conflict_retry_uses_shared_request_target():
  update = native_fixture(lambda: True)
  update.operations['canUpdateAnyway'] = True
  update.operations['request'] = {'target': 'other-branch', 'state': 'failed'}
  assert update.submit('update-anyway')
  assert update.owner.action.call_args.args[:2] == ('update-anyway', {'action': 'update-anyway', 'branch': 'other-branch'})
