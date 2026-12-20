"""Asynchronous adapter to the same software backend used by Galaxy."""

import threading
import time
import re

from openpilot.starpilot.software.branches import branch_choices

from openpilot.starpilot.galaxy.software_operations import SoftwareOperations

CAPABILITIES = {'check': 'canCheck', 'download': 'canDownload', 'select': 'canSelect', 'install': 'canInstall',
                'update': 'canFastUpdate', 'fast': 'canFastUpdate', 'rollback': 'canRollback', 'preferences': 'canConfigure',
                'update-anyway': 'canUpdateAnyway', 'versions': 'canCheck', 'version': 'canFastUpdate',
                'download-version': 'canFastUpdate', 'restart': 'canConfigure'}


class NativeSoftwareUpdate:
  def __init__(self, permitted, *, owner=None):
    self.permitted = permitted
    self.owner = owner if owner is not None else SoftwareOperations()
    self.status = None
    self.history_requested = False
    self.draft_branch = None
    self.selected_commit = None
    self.error = ""
    self.busy = False
    self.refreshing = False
    self.lock = threading.Lock()
    self.next_refresh = 0.0

  @property
  def operations(self):
    return self.status['operations'] if self.status is not None else {}

  @property
  def download_action(self):
    if self.available('download'):
      return 'download'
    return 'check'

  def refresh(self):
    if self.busy or self.refreshing or time.monotonic() < self.next_refresh:
      return
    self.next_refresh = time.monotonic() + 1.0
    self.refreshing = True
    self._start(None)

  def submit(self, action, *, branch=None, **fields):
    if self.status is None or not self.available(action):
      return False
    if action == 'check' and self.draft_branch is not None and self.branch != self.status['updater'].get('targetBranch'):
      action, branch = 'versions', self.branch
    payload = {'action': action, **fields}
    if action == 'versions':
      self.history_requested = True
    if action not in ('check', 'preferences', 'restart'):
      payload['branch'] = branch or (self.status['installed']['branch'] if action == 'rollback' else
                                     self.branch)
    if action == 'update-anyway':
      payload['branch'] = self.operations['request']['target']
    self.busy = True
    self.error = ""
    self._start(payload)
    return True

  def _start(self, payload):
    def work():
      try:
        with self.lock:
          if payload is not None:
            if payload['action'] == 'download' and self.owner.status.snapshot()['updater'].get('targetBranch') != payload['branch']:
              self.owner.action('select', {'action': 'select', 'branch': payload['branch']}, authorized=self.permitted)
            self.owner.action(payload['action'], payload, authorized=self.permitted)
            if payload['action'] == 'select':
              self.owner.action('check', {'action': 'check'}, authorized=self.permitted)
          status = self.owner.status.snapshot()
          status['operations'] = self.owner.snapshot(include_history=self.history_requested)
          self.status = status
          self.error = ''
      except Exception as error:
        self.error = str(error)
      finally:
        if payload is None:
          self.refreshing = False
        else:
          self.busy = False

    threading.Thread(target=work, daemon=True).start()

  def disabled_reason(self):
    if not self.permitted():
      return "Turn off the car and wait for Offroad to manage updates."
    if self.busy or self.status is None:
      return self.error or "Wait for the updater to finish and try again."
    return self.operations.get("reason") or self.operation_detail or "Check for an available update first."

  def available(self, action):
    if not self.permitted() or self.busy or self.status is None:
      return False
    if action == 'restart' and ((self.operations.get('request') or {}).get('state') == 'pending' or
                                (self.operations.get('progress') or {}).get('stage') not in (None, 'error', 'complete')):
      return False
    if action == 'download':
      return bool((self.operations.get('canDownload') or self.operations.get('canSelect')) and self.download_available)
    return self.operations.get(CAPABILITIES[action]) is True

  @property
  def branch(self):
    return self.draft_branch or self.operations.get('selectedTarget') or (self.status or {}).get('installed', {}).get('branch') or ''

  @property
  def branches(self):
    return self.operations.get('branchChoices') or branch_choices(self.operations.get('availableBranches', []))

  @property
  def history(self):
    return self.operations.get('history') or {}

  @property
  def recent(self):
    recent = self.history.get('recent') or {}
    return recent if recent.get('branch') == self.branch else {}

  @property
  def download_available(self):
    installed = (self.status or {}).get('installed') or {}
    updater = (self.status or {}).get('updater') or {}
    head = self.recent.get('head')
    changed = head != installed.get('commit') if head else updater.get('targetChangeFound') is True
    changed = changed or self.branch != installed.get('branch')
    prepared = head and head == self.operations.get('preparedCommit') and self.branch == updater.get('targetBranch')
    return bool(changed and not prepared)

  def enable_history(self):
    if not self.history_requested:
      self.history_requested = True
      self.next_refresh = 0

  def choose_branch(self, branch):
    if not self.available('versions') or branch not in self.operations.get('availableBranches', []):
      return False
    self.draft_branch, self.selected_commit = branch, None
    return self.submit('versions', branch=branch)

  @property
  def prepared_commit(self):
    updater = (self.status or {}).get('updater') or {}
    if updater.get('finalizedUpdateReady') and updater.get('targetBranch') == self.branch == self.operations.get('selectedTarget'):
      return self.operations.get('preparedCommit')
    return None

  @property
  def versions(self):
    installed = (self.status or {}).get('installed') or {}
    current = installed.get('commit')
    recent = self.recent.get('entries') or []
    has_current = self.branch == installed.get('branch') or any(row['hash'] == current for row in recent)
    downloaded = self.history.get('downloaded', [])[:1] if self.prepared_commit else []
    previous = self.history.get('previous')
    rows = {}
    for row in [*recent, *downloaded, *(self.history.get('installed', []) if has_current else [])]:
      rows[row['hash']] = row
    if previous and (previous['hash'] in rows or previous['hash'] == self.selected_commit):
      rows[previous['hash']] = previous
    if has_current and current and current not in rows:
      rows[current] = {'hash': current, 'date': '', 'subject': 'Installed version'}
    return list(rows.values())

  @property
  def selected_version(self):
    current = (self.status or {}).get('installed', {}).get('commit')
    return next((row for row in self.versions if row['hash'] == (self.selected_commit or current)), None)

  def version_label(self, row):
    current = (self.status or {}).get('installed', {}).get('commit')
    previous = (self.history.get('previous') or {}).get('hash')
    downloaded = set(self.history.get('downloadedCommits') or []) | {self.prepared_commit}
    badge = 'Installed' if row['hash'] == current else 'Previous version' if row['hash'] == previous else (
      'Downloaded' if row['hash'] in downloaded else 'Not downloaded')
    return f"{row['subject']} · {row['hash'][:7]} · {row.get('date', '')[:10]} · {badge}"

  def selection_payload(self, *, download_only=False):
    row = self.selected_version
    installed = (self.status or {}).get('installed') or {}
    if row is None or row['hash'] == installed.get('commit'):
      return None
    sha = row['hash']
    if not download_only and sha == (self.history.get('previous') or {}).get('hash'):
      return {'action': 'rollback', 'branch': installed['branch']} if self.available('rollback') else None
    downloaded = set(self.history.get('downloadedCommits') or []) | {self.prepared_commit}
    if download_only and sha in downloaded:
      return None
    fields = {'branch': self.branch, 'expectedCommit': installed['commit'], 'selectedCommit': sha}
    if not download_only and sha == self.prepared_commit and self.available('install'):
      return {'action': 'install', **fields}
    members = [*(self.recent.get('entries') or []), *(self.history.get('installed', []) if self.branch == installed.get('branch') else [])]
    if not self.available('version') or not self.recent or not any(entry['hash'] == sha for entry in members):
      return None
    return {'action': 'download-version' if download_only else 'version', **fields}

  @property
  def release_notes(self):
    sha = (self.selected_version or {}).get('hash')
    current = (self.status or {}).get('installed', {}).get('commit')
    if sha == current:
      return self.history.get('currentReleaseNotes') or ''
    if sha is not None and sha == self.prepared_commit:
      return self.history.get('downloadedReleaseNotes') or ''
    return ''

  @property
  def metadata_detail(self):
    check = ((self.status or {}).get('updater', {}).get('fast') or {}).get('check') or {}
    detail = check.get('detail', '') if check.get('state') in ('checking', 'error') else ''
    return '' if check.get('state') == 'error' and detail == self.operation_detail else detail

  @property
  def operation_detail(self):
    progress = self.operations.get('progress') or {}
    request = self.operations.get('request') or {}
    detail = progress.get('detail') or request.get('error') or ''
    percent = progress.get('percent')
    if percent is not None and not re.search(r'\d+%', detail):
      detail = f'{detail} ({percent:g}%)'
    return detail

  def detail(self):
    return self.error or self.operation_detail or self.metadata_detail

  def view_state(self, current_version, *, offroad, branch_locked):
    from openpilot.starpilot.ui.software_state import DownloadLabel, SoftwareRequest, SoftwareState
    actions = set()
    if offroad:
      actions.update((SoftwareRequest.OPEN_UNINSTALL_CONFIRMATION, SoftwareRequest.OPEN_ERROR_LOG))
      for request, action in ((SoftwareRequest.CHECK_FOR_UPDATES, 'check'), (SoftwareRequest.DOWNLOAD_UPDATE, 'download'),
                              (SoftwareRequest.FAST_UPDATE, 'update'), (SoftwareRequest.ROLLBACK, 'rollback'),
                              (SoftwareRequest.SET_AUTOMATIC_UPDATES, 'preferences')):
        if self.available(action):
          actions.add(request)
      if not branch_locked and self.available('select'):
        actions.add(SoftwareRequest.OPEN_BRANCH_CHOOSER)
    return SoftwareState(offroad=offroad, disabled_reason=self.disabled_reason() if offroad else "",
                         current_version=current_version, automatic_updates=self.operations.get('automaticDownloads'),
                         download_status=self.detail() or self.operations.get('reason') or 'Check for new versions',
                         download_label=DownloadLabel.DOWNLOAD if self.download_action == 'download' else DownloadLabel.CHECK,
                         target_branch=self.operations.get('selectedTarget') or '', available_actions=frozenset(actions))

  def close(self):
    with self.lock:
      self.owner.close()
