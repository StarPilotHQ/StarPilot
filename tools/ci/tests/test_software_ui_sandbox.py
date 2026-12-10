import time
import json

import pytest

from tools.software_ui_sandbox import Sandbox, git, initialize, publish


def wait_for(predicate, timeout=15):
  deadline = time.monotonic() + timeout
  while time.monotonic() < deadline:
    value = predicate()
    if value:
      return value
    time.sleep(.05)
  raise AssertionError('Sandbox updater did not reach the expected state')


def test_real_git_check_prepare_install_and_restore(tmp_path):
  root = initialize(tmp_path / 'device')
  sandbox = Sandbox(root)
  try:
    backend = sandbox.owner
    original = git(root / 'installed', 'rev-parse', 'HEAD')
    latest = publish(root, 'New files for the simulator')
    backend.action('check', {'action': 'check'}, authorized=lambda: True)
    wait_for(lambda: (backend.snapshot(include_history=False)['request'] or {}).get('state') == 'complete')
    assert sandbox.params.get_bool('UpdaterFetchAvailable')
    assert sandbox.params.get('UpdaterLastFetchTime') is None
    assert not sandbox.finalized.exists()
    assert git(root / 'installed', 'rev-parse', 'HEAD') == original
    backend.action('download-version', {'action': 'download-version', 'branch': 'testing',
                                       'expectedCommit': original, 'selectedCommit': latest}, authorized=lambda: True)
    wait_for(lambda: (backend.snapshot(include_history=False)['request'] or {}).get('state') in ('complete', 'failed'))
    wait_for(lambda: backend.snapshot(include_history=False)['canInstall'])
    view = backend.snapshot(include_history=False)
    assert view['canInstall'], json.dumps(view) + str(sandbox.params.get('LastUpdateException'))
    assert git(sandbox.finalized, 'rev-parse', 'HEAD') == latest
    assert git(root / 'installed', 'rev-parse', 'HEAD') == original
    backend.action('install', {'action': 'install', 'branch': 'testing'}, authorized=lambda: True)
    wait_for(lambda: git(root / 'installed', 'rev-parse', 'HEAD') == latest)
    wait_for(lambda: not sandbox.params.get_bool('DoReboot'))
    assert (root / 'installed/REVISION.txt').read_text() == 'New files for the simulator\n'
    wait_for(lambda: backend.snapshot(include_history=False)['canRollback'])
    backend.action('rollback', {'action': 'rollback', 'branch': 'testing'}, authorized=lambda: True)
    wait_for(lambda: (backend.snapshot(include_history=False)['request'] or {}).get('state') in ('complete', 'failed'))
    assert git(root / 'installed', 'rev-parse', 'HEAD') == original, sandbox.params.get('LastUpdateException')
  finally:
    sandbox.shutdown()


def test_unmarked_or_symlink_filesystems_are_rejected(tmp_path):
  with pytest.raises(ValueError):
    Sandbox(tmp_path)
  root = initialize(tmp_path / 'device')
  (root / 'staging').symlink_to(tmp_path, target_is_directory=True)
  with pytest.raises(ValueError):
    Sandbox(root)


def test_invalid_release_fails_without_changing_the_installed_checkout(tmp_path):
  from tools.software_ui_sandbox import commit_release
  root = initialize(tmp_path / 'device')
  sandbox = Sandbox(root)
  try:
    original = git(sandbox.installed, 'rev-parse', 'HEAD')
    git(root / 'publisher', 'rm', '-r', 'panda')
    commit_release(root / 'publisher', 'Invalid release missing a vendored dependency')
    git(root / 'publisher', 'push', 'origin', 'HEAD:testing')
    sandbox.owner.action('download', {'action': 'download', 'branch': 'testing'}, authorized=lambda: True)
    wait_for(lambda: (sandbox.owner.snapshot(include_history=False)['request'] or {}).get('state') == 'failed')
    assert git(sandbox.installed, 'rev-parse', 'HEAD') == original
    assert not sandbox.owner.snapshot(include_history=False)['canInstall']
    assert sandbox.params.get('LastUpdateException')
  finally:
    sandbox.shutdown()


def test_only_one_ui_can_own_the_same_sandbox(tmp_path):
  root = initialize(tmp_path / 'device')
  sandbox = Sandbox(root)
  try:
    with pytest.raises(BlockingIOError):
      Sandbox(root)
  finally:
    sandbox.shutdown()


def test_virtual_drag_uses_native_touch_events_and_rejects_outside_coordinates(tmp_path):
  from types import SimpleNamespace
  from unittest.mock import patch
  import threading
  from tools.software_ui import Controls
  controls = Controls(tmp_path)
  app = SimpleNamespace(width=536, height=240, _mouse_events=[])
  try:
    done, result = threading.Event(), []
    controls.commands.put(({'action': 'drag', 'x': 460, 'y': 120, 'endX': 80, 'endY': 120, 'duration': .5}, done, result))
    with patch('tools.software_ui.time.monotonic', return_value=100):
      controls.before_frame(app, None, None)
    assert done.is_set() and result == [{'accepted': 'drag'}]
    assert app._mouse_events[0].left_pressed
    with patch('tools.software_ui.time.monotonic', return_value=101):
      controls.before_frame(app, None, None)
    assert app._mouse_events[-1].left_released
    assert app._mouse_events[-1].pos.x == 80
    done, result = threading.Event(), []
    controls.commands.put(({'action': 'tap', 'x': 900, 'y': 120}, done, result))
    controls.before_frame(app, None, None)
    assert 'error' in result[0]
    assert not controls.events
  finally:
    controls.close()


@pytest.mark.parametrize('existing_empty_directory', [False, True])
def test_run_initializes_a_missing_sandbox_and_preserves_it_on_reuse(tmp_path, existing_empty_directory):
  from tools.software_ui_sandbox import ensure_initialized
  root = tmp_path / 'device'
  if existing_empty_directory:
    root.mkdir()
  assert ensure_initialized(root) == root
  original = git(root / 'installed', 'rev-parse', 'HEAD')
  latest = publish(root, 'Preserve this update across launches')
  assert ensure_initialized(root) == root
  assert git(root / 'installed', 'rev-parse', 'HEAD') == original
  assert git(root / 'publisher', 'rev-parse', 'HEAD') == latest


def test_run_does_not_initialize_an_unrelated_directory(tmp_path):
  from tools.software_ui_sandbox import ensure_initialized
  file = tmp_path / 'keep.txt'
  file.write_text('Keep existing files')
  with pytest.raises(ValueError):
    ensure_initialized(tmp_path)
  assert file.read_text() == 'Keep existing files'
  assert not (tmp_path / 'publisher').exists()



def test_no_verb_launch_and_publish_option(tmp_path):
  from unittest.mock import patch
  from tools import software_ui
  root = tmp_path / 'device'
  with patch.object(software_ui, 'run') as launch:
    software_ui.main(['--root', str(root), '--profile', 'small'])
  assert launch.call_args.args[0].root == root
  assert launch.call_args.args[0].profile == 'small'
  initialize(root)
  original = git(root / 'installed', 'rev-parse', 'HEAD')
  software_ui.main(['--root', str(root), '--publish', 'A local test release'])
  assert git(root / 'remote.git', 'rev-parse', 'testing') != original
  assert git(root / 'installed', 'rev-parse', 'HEAD') == original


def test_clean_worktree_publishes_head_without_a_temporary_commit(tmp_path):
  from tools.software_ui_sandbox import snapshot_worktree
  source = initialize(tmp_path / 'source-device') / 'publisher'
  root = initialize(tmp_path / 'device')
  head = git(source, 'rev-parse', 'HEAD')
  result = snapshot_worktree(root, source)
  assert result['dirty'] is False
  assert result['commit'] == head
  assert git(root / 'remote.git', 'rev-parse', 'testing') == head
  published = publish(root, 'Optional test release with the same source files')
  assert published != head
  assert git(root / 'remote.git', 'rev-parse', published + '^{tree}') == git(source, 'rev-parse', 'HEAD^{tree}')


def test_dirty_worktree_snapshot_uses_a_private_index_and_real_git_files(tmp_path, monkeypatch):
  import hashlib
  from tools.software_ui_sandbox import snapshot_worktree
  source = initialize(tmp_path / 'source-device') / 'publisher'
  root = initialize(tmp_path / 'device')
  head = git(source, 'rev-parse', 'HEAD')
  (source / 'REVISION.txt').write_text('Staged content\n')
  git(source, 'add', 'REVISION.txt')
  (source / 'REVISION.txt').write_text('Actual worktree content\n')
  (source / 'new-ui.py').write_text('uncommitted = True\n')
  (source / 'RELEASES.md').unlink()
  (source / 'launch_env.sh').chmod(0o755)
  (source / 'revision-link').symlink_to('REVISION.txt')
  (source / '.git/info/exclude').write_text('ignored.tmp\n')
  (source / 'ignored.tmp').write_text('Do not publish this file')
  (source / '.git/info/exclude').write_text('ignored.tmp\nforced.tmp\n')
  (source / 'forced.tmp').write_text('Explicitly tracked despite ignore rules')
  git(source, 'add', '--force', 'forced.tmp')
  index_before = hashlib.sha256((source / '.git/index').read_bytes()).hexdigest()
  nested = source / '.host_runtime/worktree'
  nested.mkdir(parents=True)
  monkeypatch.chdir(nested)
  result = snapshot_worktree(root, source)
  commit = result['commit']
  assert result['dirty'] is True
  assert commit != head
  assert git(root / 'remote.git', 'show', commit + ':REVISION.txt') == 'Actual worktree content'
  assert git(root / 'remote.git', 'show', commit + ':new-ui.py') == 'uncommitted = True'
  assert git(root / 'remote.git', 'show', commit + ':forced.tmp') == 'Explicitly tracked despite ignore rules'
  assert git(root / 'remote.git', 'ls-tree', commit, 'RELEASES.md', 'ignored.tmp') == ''
  assert git(root / 'remote.git', 'ls-tree', commit, 'revision-link').startswith('120000')
  assert git(root / 'remote.git', 'ls-tree', commit, 'launch_env.sh').startswith('100755')
  assert git(source, 'rev-parse', 'HEAD') == head
  assert hashlib.sha256((source / '.git/index').read_bytes()).hexdigest() == index_before
  assert snapshot_worktree(root, source)['commit'] == commit
  git(root / 'installed', 'fetch', '--depth=1', 'origin', 'testing')
  assert git(root / 'installed', 'rev-parse', 'FETCH_HEAD') == commit
  assert git(root / 'installed', 'rev-parse', 'HEAD') != commit



def test_prepared_update_stays_installable_after_reload_with_new_source(tmp_path):
  root = initialize(tmp_path / 'device')
  first = Sandbox(root)
  prepared = publish(root, 'Prepare this version')
  try:
    first.owner.action('check', {'action': 'check'}, authorized=lambda: True)
    wait_for(lambda: (first.owner.snapshot(include_history=False)['request'] or {}).get('state') == 'complete')
    first.owner.action('download-version', {'action': 'download-version', 'branch': 'testing',
                                          'expectedCommit': git(first.installed, 'rev-parse', 'HEAD'),
                                          'selectedCommit': prepared}, authorized=lambda: True)
    first._queue.join()
    assert first.owner.snapshot(include_history=False)['canInstall']
  finally:
    first.shutdown()
  publish(root, 'A newer source version triggers reload')
  second = Sandbox(root)
  try:
    view = second.owner.snapshot(include_history=False)
    assert view['canInstall']
    assert view['preparedCommit'] == prepared
  finally:
    second.shutdown()



def test_normal_update_reboots_and_applies_automatically(tmp_path):
  root = initialize(tmp_path / 'device')
  sandbox = Sandbox(root)
  try:
    latest = publish(root, 'Apply automatically')
    sandbox.owner.action('download', {'action': 'download', 'branch': 'testing'}, authorized=lambda: True)
    wait_for(lambda: sandbox.params.get('GitCommit') == latest)
    assert git(sandbox.installed, 'rev-parse', 'HEAD') == latest
    assert not sandbox.params.get_bool('DoReboot')
  finally:
    sandbox.shutdown()



def test_multiple_download_only_versions_can_be_installed_offline(tmp_path):
  root = initialize(tmp_path / 'device')
  first = publish(root, 'Offline version one')
  second = publish(root, 'Offline version two')
  sandbox = Sandbox(root)
  try:
    original = git(sandbox.installed, 'rev-parse', 'HEAD')
    for selected in (first, second):
      sandbox.owner.action('download-version', {'action': 'download-version', 'branch': 'testing',
                           'expectedCommit': original, 'selectedCommit': selected}, authorized=lambda: True)
      sandbox._queue.join()
      assert not sandbox.params.get_bool('DoReboot')
      assert git(sandbox.installed, 'rev-parse', 'HEAD') == original
    (root / 'remote.git').rename(root / 'offline-remote.git')
    sandbox.owner.action('version', {'action': 'version', 'branch': 'testing',
                         'expectedCommit': original, 'selectedCommit': first}, authorized=lambda: True)
    sandbox._queue.join()
    assert sandbox.params.get('LastUpdateException') is None
    wait_for(lambda: sandbox.params.get('GitCommit') == first and not sandbox.params.get_bool('DoReboot'))
    assert (sandbox.installed / 'REVISION.txt').read_text() == 'Offline version one\n'
  finally:
    sandbox.shutdown()
