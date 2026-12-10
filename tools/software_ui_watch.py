"""Restart the local Software UI after source edits, retaining its device filesystem."""

import os
from pathlib import Path
import signal
import subprocess
import time

from tools.host_runtime import HostRuntime, stop


def source_state(source):
  """Watch tracked and nonignored files, including additions and deletions."""
  names = subprocess.check_output(['git', '-C', str(source), 'ls-files', '--cached', '--others', '--exclude-standard', '-z'])
  state = {}
  for raw in names.split(b'\0'):
    if not raw:
      continue
    name = os.fsdecode(raw)
    try:
      info = (source / name).lstat()
    except FileNotFoundError:
      continue
    state[name] = (info.st_mtime_ns, info.st_size, info.st_mode, info.st_ino)
  state['.git:HEAD'] = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'])
  return state


def needs_build(changed):
  return any(Path(name).suffix in ('.c', '.cc', '.cpp', '.cxx', '.h', '.hh', '.hpp', '.hxx', '.pyx', '.pxd', '.capnp', '.S') or
             Path(name).name in ('SConstruct', 'SConscript', 'pyproject.toml', 'uv.lock') for name in changed)


def update_running(root):
  from tools.software_ui import request
  try:
    reply = request(root, {'action': 'state'})
    status = reply['software']['updater']
    fast = status.get('fast') or {}
    return ((reply.get('operations', {}).get('request') or {}).get('state') == 'pending' or status['state'] != 'idle' or
            fast.get('check', {}).get('state') == 'checking' or (fast.get('operation') or {}).get('state') == 'pending')
  except (OSError, RuntimeError, KeyError, ValueError):
    return True


def watch(args, *, runtime=None, interval=.3):
  if runtime is None and os.environ.get('SP_HOST_RUNTIME') == '1':
    raise RuntimeError('Launch --watch with ./tools/software-ui outside an existing host-tool session')
  source = Path(os.environ.get('SP_SOFTWARE_UI_SOURCE', Path(__file__).resolve().parents[1])).resolve()
  runtime = runtime if runtime is not None else HostRuntime(source, 'shared')
  child = None
  def interrupt(*_):
    raise KeyboardInterrupt
  previous_term = signal.signal(signal.SIGTERM, interrupt)
  try:
    with runtime.locked():
      try:
        seen = source_state(source)
        runtime.sync()
        runtime.prepare()
        runtime.build('python', max(1, os.cpu_count() or 4))
        arguments = [str(runtime.venv / 'bin/python'), '-m', 'tools.software_ui', '--root', str(args.root), '--profile', args.profile]
        if args.seconds:
          arguments += ['--seconds', str(args.seconds)]
        def launch():
          runtime.private_ipc()
          return subprocess.Popen(arguments, cwd=runtime.work, env=runtime.environment(), start_new_session=True)
        child = launch()
        pending_since = None
        changed = set()
        print('Watching local source files; close the UI or press Ctrl+C to stop.', flush=True)
        while True:
          time.sleep(interval)
          if child.poll() == 0:
            return 0
          current = source_state(source)
          if current != seen:
            changed.update(name for name in current.keys() | seen.keys() if current.get(name) != seen.get(name))
            seen, pending_since = current, time.monotonic()
          if pending_since is not None and time.monotonic() - pending_since >= .5:
            if child.poll() is None and update_running(args.root):
              continue
            stop(child, timeout=35)
            print('Source changed; reloading Software UI.', flush=True)
            runtime.sync()
            if any(Path(name).name in ('pyproject.toml', 'uv.lock') for name in changed):
              runtime.prepare()
            if needs_build(changed):
              runtime.build('python', max(1, os.cpu_count() or 4))
            child = launch()
            changed.clear()
            pending_since = None
          # A failed child stays stopped until the next edit, so syntax errors can
          # be corrected without restarting the watcher itself.
      finally:
        if child is not None:
          stop(child, timeout=35)
  except KeyboardInterrupt:
    return 130
  finally:
    signal.signal(signal.SIGTERM, previous_term)
