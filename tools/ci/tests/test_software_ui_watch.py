from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from tools.software_ui_watch import needs_build, source_state, update_running, watch
from tools.software_ui_sandbox import git, initialize


def test_source_watch_detects_edits_additions_deletions_and_ignores_cache(tmp_path):
  source = initialize(tmp_path / 'fixture') / 'publisher'
  baseline = source_state(source)
  (source / 'REVISION.txt').write_text('Changed file')
  edited = source_state(source)
  assert edited != baseline
  (source / 'new-ui.py').write_text('new = True')
  assert 'new-ui.py' in source_state(source)
  (source / 'new-ui.py').unlink()
  assert source_state(source) == edited
  (source / '.git/info/exclude').write_text('cache.tmp\n')
  (source / 'cache.tmp').write_text('Ignored')
  assert source_state(source) == edited
  git(source, 'add', 'REVISION.txt')
  git(source, 'commit', '-m', 'New HEAD')
  assert source_state(source)['.git:HEAD'] != edited['.git:HEAD']


def test_only_native_or_dependency_changes_require_rebuilding():
  assert not needs_build({'openpilot/selfdrive/ui/mici/layouts/settings/software.py', 'icon.png'})
  assert needs_build({'openpilot/starpilot/ui/native/_raylib_extra.pyx'})
  assert needs_build({'uv.lock'})


@pytest.mark.parametrize('reply,expected', [
  ({'software': {'updater': {'state': 'idle', 'fast': {}}}, 'operations': {}}, False),
  ({'software': {'updater': {'state': 'downloading...', 'fast': {}}}, 'operations': {}}, True),
  ({'software': {'updater': {'state': 'idle', 'fast': {'check': {'state': 'checking'}}}}, 'operations': {}}, True),
  ({'software': {'updater': {'state': 'idle', 'fast': {}}}, 'operations': {'request': {'state': 'pending'}}}, True),
])
def test_reload_waits_for_active_updates(reply, expected, tmp_path):
  with patch('tools.software_ui.request', return_value=reply):
    assert update_running(tmp_path) is expected


def test_not_yet_ready_ui_is_not_interrupted(tmp_path):
  with patch('tools.software_ui.request', side_effect=FileNotFoundError):
    assert update_running(tmp_path)


def test_watch_reloads_python_without_rebuilding_and_preserves_the_root(tmp_path):
  args = SimpleNamespace(root=tmp_path / 'device', profile='small', seconds=0)
  runtime = Mock(work=tmp_path, venv=tmp_path / 'venv')
  runtime.locked.return_value = nullcontext()
  runtime.environment.return_value = {}
  first, second = Mock(), Mock()
  first.poll.return_value = None
  second.poll.return_value = 0
  initial = {'software.py': 1}
  changed = {'software.py': 2}
  with patch('tools.software_ui_watch.source_state', side_effect=[initial, changed]), \
       patch('tools.software_ui_watch.time.sleep'), patch('tools.software_ui_watch.time.monotonic', side_effect=[10, 11]), \
       patch('tools.software_ui_watch.update_running', return_value=False), \
       patch('tools.software_ui_watch.subprocess.Popen', side_effect=[first, second]) as launch, \
       patch('tools.software_ui_watch.stop') as stop:
    assert watch(args, runtime=runtime) == 0
  assert runtime.sync.call_count == 2
  runtime.prepare.assert_called_once()
  runtime.build.assert_called_once()
  assert runtime.private_ipc.call_count == 2
  assert launch.call_args_list[0].args == launch.call_args_list[1].args
  assert str(args.root) in launch.call_args.args[0]
  stop.assert_any_call(first, timeout=35)
  stop.assert_any_call(second, timeout=35)


def test_watch_flag_dispatches_to_the_supervisor(tmp_path):
  from tools import software_ui
  with patch('tools.software_ui_watch.watch', return_value=0) as supervisor:
    assert software_ui.main(['--root', str(tmp_path), '--profile', 'small', '--watch']) == 0
  assert supervisor.call_args.args[0].watch
  assert supervisor.call_args.args[0].root == Path(tmp_path)



def test_failed_ui_restarts_on_the_next_edit(tmp_path):
  args = SimpleNamespace(root=tmp_path / 'device', profile='small', seconds=0)
  runtime = Mock(work=tmp_path, venv=tmp_path / 'venv')
  runtime.locked.return_value = nullcontext()
  runtime.environment.return_value = {}
  failed, fixed = Mock(), Mock()
  failed.poll.return_value = 1
  fixed.poll.return_value = 0
  initial, changed = {'software.py': 1}, {'software.py': 2}
  with (
    patch('tools.software_ui_watch.source_state', side_effect=[initial, initial, changed]),
    patch('tools.software_ui_watch.time.sleep'),
    patch('tools.software_ui_watch.time.monotonic', side_effect=[10, 11]),
    patch('tools.software_ui_watch.subprocess.Popen', side_effect=[failed, fixed]) as launch,
    patch('tools.software_ui_watch.stop'),
  ):
    assert watch(args, runtime=runtime) == 0
  assert launch.call_count == 2



def test_watch_does_not_nest_the_host_runtime_lock(tmp_path):
  with patch.dict('os.environ', {'SP_HOST_RUNTIME': '1'}), pytest.raises(RuntimeError, match='outside an existing'):
    watch(SimpleNamespace(root=tmp_path, profile='small', seconds=0))
