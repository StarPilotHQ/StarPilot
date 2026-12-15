"""Updater-owned operation records shared by every software UI."""

import re
import secrets

ACTIONS = frozenset(('download', 'update', 'update-anyway', 'fast', 'rollback', 'version', 'download-version'))


def operation(value):
  if not isinstance(value, dict) or value.get('action') not in ACTIONS or value.get('state') not in ('pending', 'complete', 'failed'):
    return None
  if not isinstance(value.get('id'), str) or re.fullmatch(r'[0-9a-f]{32}', value['id']) is None:
    return None
  if any(value.get(key) is not None and (not isinstance(value[key], str) or len(value[key]) > limit)
         for key, limit in (('target', 128), ('selectedCommit', 40), ('expectedCommit', 40), ('error', 512))):
    return None
  result = {key: value.get(key) for key in ('id', 'action', 'target', 'state', 'error')}
  if value.get('selectedCommit') is not None:
    if re.fullmatch(r'[0-9a-f]{40}', value['selectedCommit']) is None:
      return None
    result['selectedCommit'] = value['selectedCommit']
  if value.get('expectedCommit') is not None:
    if re.fullmatch(r'[0-9a-f]{40}', value['expectedCommit']) is None:
      return None
    result['expectedCommit'] = value['expectedCommit']
  if value.get('outcome') in ('restarting', 'up_to_date'):
    result['outcome'] = value['outcome']
  return result


def new_operation(action, branch, selected_commit=None, expected_commit=None):
  return dict(id=secrets.token_hex(16), action=action, target=branch, state='pending', error=None,
              **({'expectedCommit': expected_commit} if expected_commit is not None else {}),
              **({'selectedCommit': selected_commit} if selected_commit is not None else {}))
