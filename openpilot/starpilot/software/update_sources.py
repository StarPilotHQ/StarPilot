"""Select the update host for checkouts of the official StarPilot project."""

import re
import subprocess

import requests


GITHUB = 'https://github.com/StarPilotHQ/StarPilot.git'
GITLAB = 'https://gitlab.com/StarPilotHQ/starpilot.git'
GITHUB_ORIGINS = ('github.com/starpilothq/starpilot', 'github.com/starpilothq/openpilot',
                  'github.com/firestar5683/starpilot')
GITLAB_ORIGIN = 'gitlab.com/starpilothq/starpilot'
EMERGENCY_LOOKUP = 'https://update.firestar.link/'
EMERGENCY_URL = re.compile(r'https://(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*(?::443)?/[a-z0-9_./~-]+', re.ASCII | re.IGNORECASE)


def official_origin(url):
  origin = url.strip().lower()
  for prefix in ('https://', 'ssh://git@', 'git@'):
    if origin.startswith(prefix):
      origin = origin.removeprefix(prefix).replace(':', '/', 1).rstrip('/').removesuffix('.git')
      if origin in GITHUB_ORIGINS or origin == GITLAB_ORIGIN:
        return origin
      break
  return None


def emergency_update_source():
  try:
    with requests.get(EMERGENCY_LOOKUP, allow_redirects=False, stream=True, timeout=(3, 3)) as response:
      if response.status_code != 200:
        return None
      contents = bytearray()
      for chunk in response.iter_content(chunk_size=1024):
        contents.extend(chunk)
        if len(contents) > 1024:
          return None
      source = contents.decode('ascii').strip()
  except (requests.RequestException, UnicodeError):
    return None
  if EMERGENCY_URL.fullmatch(source) and not official_origin(source):
    return source
  return None


def update_source(origin, probe):
  origin_id = official_origin(origin)
  if origin_id is None:
    return origin, probe('origin'), False
  try:
    return GITHUB, probe(GITHUB), origin_id == GITLAB_ORIGIN
  except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
    # An empty result from a reachable primary is authoritative.
    pass
  try:
    return GITLAB, probe(GITLAB), True
  except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
    if (source := emergency_update_source()) is None:
      raise
    return source, probe(source), True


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
