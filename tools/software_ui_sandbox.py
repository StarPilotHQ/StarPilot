"""Disposable device filesystem using the production Git updater and UI backend."""

import fcntl
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import tempfile

MARKER = '.software-ui-sandbox.json'


def git(repo, *arguments):
  return subprocess.check_output(['git', '-c', 'core.hooksPath=/dev/null', '-C', str(repo), *arguments],
                                 stderr=subprocess.STDOUT, text=True).strip()


def initialize(root):
  root = Path(root).absolute()
  if root.is_symlink() or root.exists() and any(root.iterdir()):
    raise ValueError('Initialize a new, empty sandbox directory')
  root.mkdir(parents=True, exist_ok=True)
  publisher = root / 'publisher'
  publisher.mkdir()
  git(publisher, 'init', '-b', 'testing')
  git(publisher, 'config', 'user.name', 'Software UI simulator')
  git(publisher, 'config', 'user.email', 'software-ui@example.invalid')
  from openpilot.common.vendor_manifest import DEPENDENCIES
  manifest = {'schema_version': 1, 'upstream': {'url': 'https://github.com/commaai/openpilot.git', 'commit': '1' * 40},
              'dependencies': [{'path': name, 'url': f'https://github.com/commaai/{name}.git', 'commit': '2' * 40,
                                'tree': '3' * 40, 'exclude': []} for name in sorted(DEPENDENCIES)]}
  for name in DEPENDENCIES:
    (publisher / name).mkdir()
    (publisher / name / 'README.md').write_text('Simulator fixture: tracked dependency source\n')
  (publisher / 'upstream-sync.json').write_text(json.dumps(manifest))
  (publisher / 'prebuilt').touch()
  (publisher / 'launch_env.sh').write_text('export AGNOS_VERSION="simulator"\n')
  (publisher / 'RELEASES.md').write_text('# Simulator baseline\n\nInitial version.\n')
  (publisher / 'REVISION.txt').write_text('Initial installed version\n')
  brand = publisher / 'openpilot/starpilot/ui/brand.py'
  brand.parent.mkdir(parents=True)
  brand.write_text('DISPLAY_VERSION = "7.0.0"\n')
  commit_release(publisher, 'Initial simulator release')
  git(publisher, 'branch', 'stable')
  git(root, 'clone', '--bare', str(publisher), str(root / 'remote.git'))
  git(publisher, 'remote', 'add', 'origin', str(root / 'remote.git'))
  git(root, 'clone', '--no-local', '--branch', 'testing', str(root / 'remote.git'), str(root / 'installed'))
  (root / MARKER).write_text(json.dumps({'schemaVersion': 1}))
  return root


def commit_release(repo, message):
  from openpilot.common.prebuilt_manifest import write_receipt
  git(repo, 'add', '--all')
  write_receipt(repo)
  git(repo, 'add', 'prebuilt.json')
  git(repo, 'commit', '-m', message)
  return git(repo, 'rev-parse', 'HEAD')


def publish(root, message):
  root = checked_root(root)
  publisher = root / 'publisher'
  if (root / 'worktree-snapshot.json').is_file():
    parent = git(root / 'remote.git', 'rev-parse', 'testing')
    tree = git(root / 'remote.git', 'rev-parse', parent + '^{tree}')
    commit = git(publisher, 'commit-tree', tree, '-p', parent, '-m', message)
    git(publisher, 'update-ref', 'refs/starpilot/published', commit)
    git(root / 'remote.git', 'update-ref', 'refs/heads/testing', commit)
    return commit
  (publisher / 'REVISION.txt').write_text(message + '\n')
  commit = commit_release(publisher, message)
  git(publisher, 'push', 'origin', 'HEAD:testing')
  return commit


def snapshot_worktree(root, source):
  """Publish HEAD or an isolated-index commit of the source's current files."""
  root = checked_root(root)
  source = Path(git(Path(source).resolve(), 'rev-parse', '--show-toplevel')).resolve()
  if root.is_relative_to(source) or source.is_relative_to(root):
    raise ValueError('Keep the simulator filesystem outside the source worktree')
  head = git(source, 'rev-parse', '--verify', 'HEAD')
  object_path = Path(git(source, 'rev-parse', '--git-path', 'objects'))
  objects = object_path if object_path.is_absolute() else source / object_path
  publisher = root / 'publisher'
  # Reuse immutable source objects without writing to the source Git directory.
  (publisher / '.git/objects/info/alternates').write_text(str(objects.resolve()) + '\n')
  (root / 'remote.git/objects/info/alternates').write_text(str(publisher / '.git/objects') + '\n')
  git(root / 'remote.git', 'config', 'uploadpack.allowFilter', 'true')
  git(root / 'remote.git', 'config', 'uploadpack.allowAnySHA1InWant', 'true')
  dirty = bool(subprocess.check_output(['git', '--no-optional-locks', '-C', str(source), 'status', '--porcelain', '-z',
                                       '--untracked-files=all']))
  commit = head
  tree = git(source, 'rev-parse', 'HEAD^{tree}')
  if dirty:
    with tempfile.TemporaryDirectory(prefix='snapshot-index.', dir=root) as temporary:
      env = dict(os.environ, GIT_INDEX_FILE=str(Path(temporary) / 'index'))
      def index_git(*arguments, data=None):
        return subprocess.check_output(['git', '--literal-pathspecs', '--git-dir=' + str(publisher / '.git'),
                                        '--work-tree=' + str(source), '-c', 'core.hooksPath=/dev/null',
                                        '-c', 'filter.lfs.process=', '-c', 'filter.lfs.clean=', '-c', 'filter.lfs.required=false',
                                        *arguments], cwd=source, env=env, input=data, stderr=subprocess.STDOUT).decode().strip()
      index_git('read-tree', head)
      files = subprocess.check_output(['git', '-C', str(source), 'ls-files', '--cached', '--others', '--exclude-standard', '-z'])
      index_git('add', '--force', '--all', '--pathspec-from-file=-', '--pathspec-file-nul', data=files)
      tree = index_git('write-tree')
      try:
        previous = git(publisher, 'rev-parse', '--verify', 'refs/starpilot/worktree')
        same = git(publisher, 'rev-parse', previous + '^{tree}') == tree and git(publisher, 'rev-parse', previous + '^') == head
      except subprocess.CalledProcessError:
        same = False
      commit = previous if same else index_git('commit-tree', tree, '-p', head, '-m', 'Temporary Software UI worktree snapshot')
  git(publisher, 'update-ref', 'refs/starpilot/worktree', commit)
  git(root / 'remote.git', 'update-ref', 'refs/heads/testing', commit)
  result = {'source': str(source), 'sourceHead': head, 'commit': commit, 'tree': tree, 'dirty': dirty}
  (root / 'worktree-snapshot.json').write_text(json.dumps(result))
  return result


def checked_root(root):
  root = Path(root).absolute()
  if root.is_symlink() or not (root / MARKER).is_file() or json.loads((root / MARKER).read_text()) != {'schemaVersion': 1}:
    raise ValueError('Not an initialized Software UI sandbox')
  root = root.resolve()
  for name in ('publisher', 'remote.git', 'installed', 'staging', 'metadata.git', 'params'):
    if (root / name).is_symlink():
      raise ValueError('Sandbox roots must not be symlinks')
  return root


def ensure_initialized(root):
  root = Path(root).absolute()
  return checked_root(root) if (root / MARKER).is_file() else initialize(root)


class SandboxHardware:
  def get_os_version(self):
    return 'simulator'

  def get_device_type(self):
    return 'pc'


class ParkedSource:
  def update_ready(self, offroad):
    return offroad

  def close(self):
    pass


class Sandbox:
  """Only mount/firmware/reboot boundaries differ from a parked device.

  Run one instance per process: the production updater's filesystem constants
  are redirected for its lifetime. No staged Python or shell code is executed.
  """
  _active_root = None

  def __init__(self, root):
    self.root = checked_root(root)
    self._lock_file = (self.root / 'running.lock').open('a')
    try:
      fcntl.flock(self._lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
      if Sandbox._active_root is not None:
        raise RuntimeError('Run each sandbox in its own process')
    except Exception:
      self._lock_file.close()
      raise
    from openpilot.common.params import Params
    from openpilot.starpilot.galaxy.software_operations import SoftwareOperations
    from openpilot.system.updated import updated
    self.module = updated
    self.installed = self.root / 'installed'
    self.merged = self.root / 'staging/merged'
    self.finalized = self.root / 'staging/finalized'
    self.params = Params(str(self.root / 'params'))
    changes = {'BASEDIR': str(self.installed), 'OVERLAY_MERGED': str(self.merged), 'FINALIZED': str(self.finalized),
               'METADATA_ROOT': self.root / 'metadata.git', 'AGNOS': False, 'HARDWARE': SandboxHardware(), 'init_overlay': self.prepare_staging,
               'set_consistent_flag': self.consistent, 'dismount_overlay': lambda: None,
               'OVERLAY_INIT': self.installed / '.overlay_init', 'STAGING_ROOT': str(self.root / 'staging'),
               'OVERLAY_UPPER': str(self.root / 'staging/upper')}
    self._original = {key: getattr(updated, key) for key in changes}
    Sandbox._active_root = self.root
    for key, value in changes.items():
      setattr(updated, key, value)
    try:
      self.updater = updated.Updater(params=self.params, physical_source=ParkedSource)
      self._queue = queue.Queue()
      self._stopped = threading.Event()
      self._identity = (os.getpid(), 1)
      self.params.put_bool('DoReboot', False, block=True)
      self.params.put_bool('DoShutdown', False, block=True)
      self.params.put_bool('DisableUpdates', False, block=True)
      self.params.put_bool('IsOffroad', True, block=True)
      self.params.put('UpdaterState', 'idle', block=True)
      if not self.params.get('UpdaterTargetBranch'):
        self.params.put('UpdaterTargetBranch', 'testing', block=True)
      self.identity()
      if (self.finalized / '.overlay_consistent').is_file():
        self.updater._staged_target = (git(self.finalized, 'branch', '--show-current'), git(self.finalized, 'rev-parse', 'HEAD'))
      self.updater.check_for_update()
      self.updater.set_params(False, 0, None)
      self.owner = SoftwareOperations(self.params, parked=lambda: self.params.get_bool('IsOffroad'), process=self,
                                      installed=self.installed, finalized=self.finalized, metadata=self.root / 'metadata.git')
      self._thread = threading.Thread(target=self.work, daemon=True)
      self._thread.start()
    except Exception:
      if hasattr(self, 'updater'):
        self.updater.close()
      for key, value in self._original.items():
        setattr(updated, key, value)
      Sandbox._active_root = None
      self._lock_file.close()
      raise

  def identity(self):
    for key, value in (('GitBranch', git(self.installed, 'branch', '--show-current')),
                       ('GitCommit', git(self.installed, 'rev-parse', 'HEAD')), ('Version', '7.0.0')):
      self.params.put(key, value, block=True)

  def prepare_staging(self):
    if self.merged.exists():
      return
    self.merged.parent.mkdir(parents=True, exist_ok=True)
    git(self.root, 'clone', '--no-local', '--no-hardlinks', str(self.installed), str(self.merged))
    git(self.merged, 'remote', 'set-url', 'origin', git(self.installed, 'remote', 'get-url', 'origin'))

  def consistent(self, ready):
    marker = self.finalized / '.overlay_consistent'
    if ready:
      marker.touch(exist_ok=False)
    else:
      marker.unlink(missing_ok=True)

  def current_identity(self):
    return None if self._stopped.is_set() else self._identity

  def available(self):
    return not self._stopped.is_set()

  def send(self, action, **fields):
    if action in ('check', 'versions'):
      self.updater.request_check(branch=fields.get('branch'), commit=fields.get('commit'))
      return self._identity
    if self.params.get('UpdaterState') != 'idle':
      raise RuntimeError('An update is already running')
    self.updater.begin_operation(action, fields.get('branch'), fields.get('selected_commit'), commit=fields.get('commit'))
    self.params.put('UpdaterState', 'downloading...', block=True)
    self._queue.put((action, fields))
    return self._identity

  def boot(self):
    with self.owner.lock:
      if (self.finalized / '.overlay_consistent').is_file():
        previous = self.root / 'previous'
        if previous.exists():
          shutil.rmtree(previous)
        self.installed.rename(previous)
        self.finalized.rename(self.installed)
        (self.installed / '.overlay_consistent').unlink()
      self.params.put_bool('DoReboot', False, block=True)
      self.owner.request = None
      self.owner._baseline = None
      self.identity()
      self.updater.set_params(False, 0, None)

  def work(self):
    while not self._stopped.is_set():
      try:
        action, fields = self._queue.get(timeout=.1)
      except queue.Empty:
        if self.params.get_bool('DoReboot'):
          self.boot()
        else:
          self.updater.maybe_restart()
        continue
      error = None
      try:
        if action == 'download':
          self.updater.check_for_update()
          self.updater.fetch_update()
        else:
          self.updater.fast_update(fields['branch'], fields['commit'], rollback=action == 'rollback',
                                   retry_conflict=action == 'update-anyway', automatic=action == 'update',
                                   selected_commit=fields.get('selected_commit'), download_only=action == 'download-version')
        self.module.write_time_to_param(self.params, 'UpdaterLastFetchTime')
      except Exception as exception:
        error = str(exception)
        self.updater.progress('error', error)
      finally:
        self.identity()
        self.updater.set_params(error is None, 1 if error else 0, error)
        self.updater.finish_operation(error)
        self.params.put('UpdaterState', 'idle', block=True)
        self._queue.task_done()

  def close(self):
    # SoftwareOperations.close also calls process.close; only the sandbox owns
    # worker lifetime, so the UI should call shutdown after its adapter closes.
    pass

  def shutdown(self):
    self._stopped.set()
    self.updater.close()
    self._thread.join(timeout=35)
    if self._thread.is_alive():
      raise RuntimeError('Updater has not stopped; its sandbox remains locked')
    for key, value in self._original.items():
      setattr(self.module, key, value)
    Sandbox._active_root = None
    self._lock_file.close()
