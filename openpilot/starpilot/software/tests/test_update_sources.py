import subprocess

import pytest

from openpilot.starpilot.software.update_sources import GITHUB, GITLAB, update_is_forward, update_source


@pytest.mark.parametrize('origin', [GITHUB, GITLAB, 'git@github.com:firestar5683/StarPilot.git',
                                    'https://github.com/StarPilotHQ/openpilot.git'])
def test_primary_wins_on_both_official_origins(origin):
  checked = []

  def probe(remote):
    checked.append(remote)
    return 'primary head'

  assert update_source(origin, probe) == (GITHUB, 'primary head', origin == GITLAB)
  assert checked == [GITHUB]


@pytest.mark.parametrize('failure', [subprocess.CalledProcessError(128, 'ls-remote'),
                                     subprocess.TimeoutExpired('ls-remote', 12)])
def test_unavailable_primary_uses_the_official_mirror(failure):
  checked = []

  def probe(remote):
    checked.append(remote)
    if remote == GITHUB:
      raise failure
    return 'mirror head'

  assert update_source(GITHUB, probe) == (GITLAB, 'mirror head', True)
  assert checked == [GITHUB, GITLAB]


def test_primary_can_authoritatively_report_no_branch():
  assert update_source(GITLAB, lambda url: '' if url == GITHUB else pytest.fail('queried mirror')) == (GITHUB, '', True)


@pytest.mark.parametrize('fork', ['https://gitlab.com/someone/starpilot.git', 'https://github.com/starpilothq/starpilot-copy',
                                  'https://github.com@elsewhere/starpilothq/starpilot'])
def test_forks_keep_their_own_origin(fork):
  assert update_source(fork, lambda name: name) == (fork, 'origin', False)


def test_lineage_guard_rejects_a_real_stale_or_unrelated_candidate(tmp_path):
  def git(*args):
    return subprocess.check_output(['git', '-C', str(tmp_path), *args], text=True).strip()

  git('init', '-q')
  git('config', 'user.name', 'Test')
  git('config', 'user.email', 'test@example.invalid')
  git('commit', '--allow-empty', '-m', 'first')
  first = git('rev-parse', 'HEAD')
  git('commit', '--allow-empty', '-m', 'next')
  next_commit = git('rev-parse', 'HEAD')
  assert update_is_forward(git, first, next_commit)
  assert update_is_forward(git, next_commit, next_commit)
  assert not update_is_forward(git, next_commit, first)
  git('checkout', '--orphan', 'other')
  git('commit', '--allow-empty', '-m', 'unrelated')
  assert not update_is_forward(git, next_commit, git('rev-parse', 'HEAD'))


@pytest.mark.parametrize('depth,updates,expected_deepens', [
  (1, 105, ['--deepen=100', '--deepen=200']),
  (100, 105, ['--deepen=100']),
  (100, 205, ['--deepen=100', '--deepen=200']),
])
def test_lineage_guard_deepens_shallow_history(tmp_path, depth, updates, expected_deepens):
  source, checkout = tmp_path / 'source', tmp_path / 'checkout'
  source.mkdir()
  checkout.mkdir()

  def source_git(*args):
    return subprocess.check_output(['git', '-C', str(source), *args], text=True).strip()

  fetches = []

  def git(*args):
    if args[0] == 'fetch':
      fetches.append(args)
    return subprocess.check_output(['git', '-C', str(checkout), *args], text=True).strip()

  source_git('init', '-q')
  source_git('config', 'user.name', 'Test')
  source_git('config', 'user.email', 'test@example.invalid')
  for index in range(350):
    source_git('commit', '--allow-empty', '-qm', f'older {index}')
  installed = source_git('rev-parse', 'HEAD')
  for index in range(updates):
    source_git('commit', '--allow-empty', '-qm', f'update {index}')
  target = source_git('rev-parse', 'HEAD')
  git('init', '-q')
  git('remote', 'add', 'origin', source.as_uri())
  git('fetch', '-q', '--depth=1', 'origin', installed)
  git('fetch', '-q', f'--depth={depth}', 'origin', target)
  with pytest.raises(subprocess.CalledProcessError):
    git('merge-base', '--is-ancestor', installed, target)

  fetches.clear()
  assert update_is_forward(git, installed, target)
  assert [args[1] for args in fetches] == expected_deepens
  assert git('rev-parse', '--is-shallow-repository') == 'true'
  assert not update_is_forward(git, target, installed)


def test_lineage_guard_propagates_git_errors():
  failure = subprocess.CalledProcessError(128, 'merge-base')

  def git(*args):
    assert args == ('merge-base', '--is-ancestor', 'installed', 'target')
    raise failure

  with pytest.raises(subprocess.CalledProcessError) as error:
    update_is_forward(git, 'installed', 'target')
  assert error.value is failure
