"""Select the update host for checkouts of the official StarPilot project."""

import subprocess


GITHUB = 'https://github.com/StarPilotHQ/StarPilot.git'
GITLAB = 'https://gitlab.com/StarPilotHQ/starpilot.git'
GITHUB_ORIGINS = ('github.com/starpilothq/starpilot', 'github.com/starpilothq/openpilot',
                  'github.com/firestar5683/starpilot')
GITLAB_ORIGIN = 'gitlab.com/starpilothq/starpilot'


def official_origin(url):
  origin = url.strip().lower()
  for prefix in ('https://', 'ssh://git@', 'git@'):
    if origin.startswith(prefix):
      origin = origin.removeprefix(prefix).replace(':', '/', 1).rstrip('/').removesuffix('.git')
      if origin in GITHUB_ORIGINS or origin == GITLAB_ORIGIN:
        return origin
      break
  return None


def update_source(origin, probe):
  origin_id = official_origin(origin)
  if origin_id is None:
    return origin, probe('origin'), False
  try:
    return GITHUB, probe(GITHUB), origin_id == GITLAB_ORIGIN
  except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
    # An empty result from a reachable primary is authoritative.
    return GITLAB, probe(GITLAB), True


def update_is_forward(git, installed, target):
  if installed == target:
    return True
  deepen = 100
  while True:
    try:
      git('merge-base', '--is-ancestor', installed, target)
      return True
    except subprocess.CalledProcessError as e:
      if e.returncode != 1:
        raise

    if git('rev-parse', '--is-shallow-repository').strip() != 'true':
      return False
    git('fetch', f'--deepen={deepen}', '--filter=blob:none',
        '--no-tags', '--no-recurse-submodules', 'origin', target)
    deepen *= 2
