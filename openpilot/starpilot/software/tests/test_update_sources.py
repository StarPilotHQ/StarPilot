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
