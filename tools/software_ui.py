"""Software-only native UI with real Git sandbox storage and virtual input."""

import argparse
import json
from pathlib import Path
import queue
import socket
import sys
import threading
import time


def request(root, payload):
  with socket.socket(socket.AF_UNIX) as client:
    client.settimeout(10)
    client.connect(str(Path(root).absolute() / 'control.sock'))
    client.sendall(json.dumps(payload).encode() + b'\n')
    reply = json.loads(client.makefile('rb').readline(1024 * 1024))
  if 'error' in reply:
    raise RuntimeError(reply['error'])
  return reply


class Controls:
  def __init__(self, root):
    self.path = root / 'control.sock'
    self.path.unlink(missing_ok=True)
    self.server = socket.socket(socket.AF_UNIX)
    self.server.bind(str(self.path))
    self.path.chmod(0o600)
    self.server.listen(4)
    self.server.settimeout(.2)
    self.commands = queue.Queue(maxsize=32)
    self.stopped = threading.Event()
    self.thread = threading.Thread(target=self.listen, daemon=True)
    self.thread.start()
    self.events = []
    self.screenshots = []

  def listen(self):
    while not self.stopped.is_set():
      try:
        client, _ = self.server.accept()
      except TimeoutError:
        continue
      except OSError:
        break
      with client:
        client.settimeout(5)
        try:
          payload = json.loads(client.makefile('rb').readline(8192))
          done, result = threading.Event(), []
          self.commands.put((payload, done, result), timeout=1)
          if not done.wait(5):
            raise TimeoutError('UI did not respond')
          reply = result[0]
        except Exception as error:
          reply = {'error': str(error)}
        try:
          client.sendall(json.dumps(reply).encode() + b'\n')
        except OSError:
          pass

  def before_frame(self, app, sandbox, view):
    from openpilot.system.ui.lib.application import MouseEvent, MousePos
    now = time.monotonic()
    while not self.commands.empty():
      payload, done, result = self.commands.get_nowait()
      try:
        action = payload['action']
        if action in ('tap', 'drag'):
          x, y = float(payload['x']), float(payload['y'])
          end_x, end_y = (float(payload['endX']), float(payload['endY'])) if action == 'drag' else (x, y)
          duration = float(payload.get('duration', .12 if action == 'tap' else .5))
          if not (0 < duration <= 5 and all(0 <= px < app.width and 0 <= py < app.height for px, py in ((x, y), (end_x, end_y)))):
            raise ValueError('Input must be inside the UI and last at most five seconds')
          if self.events:
            raise ValueError('Wait for the current gesture to finish')
          self.events.append((now, MouseEvent(MousePos(x, y), 0, True, False, True, now)))
          steps = max(2, int(duration * 60))
          for index in range(1, steps + 1):
            fraction = index / steps
            stamp = now + duration * fraction
            pos = MousePos(x + (end_x - x) * fraction, y + (end_y - y) * fraction)
            self.events.append((stamp, MouseEvent(pos, 0, False, index == steps, index != steps, stamp)))
          reply = {'accepted': action}
        elif action == 'screenshot':
          path = Path(payload['path']).absolute()
          path.parent.mkdir(parents=True, exist_ok=True)
          self.screenshots.append((path, done, result))
          continue
        elif action == 'state':
          from dataclasses import asdict
          reply = {'software': sandbox.owner.status.snapshot(), 'operations': sandbox.owner.snapshot(include_history=False),
                   'size': [app.width, app.height]}
          snapshot_path = sandbox.root / 'worktree-snapshot.json'
          if snapshot_path.is_file():
            reply['worktreeSnapshot'] = json.loads(snapshot_path.read_text())
          if hasattr(view, 'snapshot'):
            reply['rows'] = [asdict(row) for row in view.snapshot().rows]
        elif action == 'quit':
          app.request_close()
          reply = {'closing': True}
        else:
          raise ValueError('Unknown simulator command')
      except Exception as error:
        reply = {'error': str(error)}
      result.append(reply)
      done.set()
    due = [event for stamp, event in self.events if stamp <= now]
    self.events = [(stamp, event) for stamp, event in self.events if stamp > now]
    app._mouse_events.extend(due)
    if due:
      app._last_mouse_event = due[-1]

  def after_present(self):
    for path, done, result in self.screenshots:
      try:
        import ctypes
        from openpilot.starpilot.ui.raylib import native_library_path
        screenshot = ctypes.CDLL(native_library_path).TakeScreenshot
        screenshot.argtypes = [ctypes.c_char_p]
        screenshot.restype = None
        import os
        screenshot(os.path.relpath(path).encode())
        if not path.is_file():
          raise RuntimeError('Screenshot was not written')
        result.append({'screenshot': str(path)})
      except Exception as error:
        result.append({'error': str(error)})
      done.set()
    self.screenshots.clear()

  def close(self):
    self.stopped.set()
    self.server.close()
    self.thread.join(timeout=1)
    self.path.unlink(missing_ok=True)


def run(args):
  import os
  if os.environ.get('SP_HOST_RUNTIME') != '1':
    raise RuntimeError('Run through ./tools/software-ui to use the local StarPilot host environment')
  # Configure profile before importing gui_app or ui_state.
  os.environ['BIG'] = '1' if args.profile == 'large' else '0'
  os.environ.setdefault('SCALE', '1')
  from tools.software_ui_sandbox import Sandbox, ensure_initialized, snapshot_worktree
  root = ensure_initialized(args.root)
  source = os.environ.get('SP_SOFTWARE_UI_SOURCE', str(Path(__file__).resolve().parents[1]))
  snapshot = snapshot_worktree(root, source)
  print(json.dumps({'worktreeSnapshot': snapshot}), flush=True)
  sandbox = Sandbox(root)
  controls = None
  update = None
  fonts = None
  try:
    from openpilot.starpilot.ui.host_launch import font_directory
    from openpilot.starpilot.ui.presentation import BitmapFonts, Profile, shared_gui_fonts
    from openpilot.system.ui.lib.application import gui_app
    from openpilot.selfdrive.ui.ui_state import ui_state
    from openpilot.starpilot.ui.software_update import NativeSoftwareUpdate
    gui_app.init_window(f'Software UI sandbox — {args.profile}')
    gui_app.set_show_touches(False)
    ui_state.params = sandbox.params
    ui_state.started = False
    update = NativeSoftwareUpdate(lambda: sandbox.params.get_bool('IsOffroad'), owner=sandbox.owner)
    if args.profile == 'large':
      from openpilot.selfdrive.ui.layouts.settings.software import SoftwareLayout
      from openpilot.starpilot.ui.starpilot_settings_adapter_large import StarPilotSettingsAdapterLarge
      fonts = BitmapFonts(Profile.LARGE, font_directory(dict(os.environ)), shared_fonts=shared_gui_fonts())
      panel = SoftwareLayout(update)
      # The on-device StarPilot adapter, including its pagination and detail dialogs.
      view = StarPilotSettingsAdapterLarge(panel, fonts, 'Software', gui_app.request_close)
    else:
      from openpilot.selfdrive.ui.mici.layouts.settings.software import SoftwareLayoutMici
      view = SoftwareLayoutMici(update)
    # Uninstall is outside this software-updater sandbox.
    items = view.panel._scroller._items if args.profile == 'large' else view._scroller._items
    for item in items:
      if 'uninstall' in str(getattr(item, 'title', getattr(item, 'text', ''))).lower():
        item.set_visible(False)
    gui_app.push_widget(view)
    controls = Controls(sandbox.root)
    started = time.monotonic()
    print(json.dumps({'root': str(sandbox.root), 'profile': args.profile, 'socket': str(controls.path),
                      'size': [gui_app.width, gui_app.height]}), flush=True)
    def before_frame():
      controls.before_frame(gui_app, sandbox, view)
      if args.seconds and time.monotonic() - started >= args.seconds:
        gui_app.request_close()
    for _ in gui_app.render(before_frame=before_frame, after_present=controls.after_present):
      pass
  finally:
    if controls:
      controls.close()
    if update:
      update.close()
    if fonts:
      fonts.close()
    sandbox.shutdown()


def main(argv=None):
  argv = list(sys.argv[1:] if argv is None else argv)
  commands = ('init', 'publish', 'run', 'state', 'screenshot', 'tap', 'drag', 'quit')
  if not argv or argv[0] not in commands:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True, help='Disposable fake device filesystem (created on first launch)')
    parser.add_argument('--profile', choices=('large', 'small'), default='large')
    parser.add_argument('--seconds', type=float, default=0, help='Exit after this many seconds (smoke tests)')
    parser.add_argument('--publish', metavar='MESSAGE', help='Create and push a fixture update instead of launching the UI')
    parser.add_argument('--watch', action='store_true', help='Reload the UI after local source files change')
    args = parser.parse_args(argv)
    if args.watch and args.publish is not None:
      parser.error('--watch cannot be combined with --publish')
    if args.publish is not None:
      from tools.software_ui_sandbox import publish
      print(publish(args.root, args.publish))
    elif args.watch:
      from tools.software_ui_watch import watch
      return watch(args)
    else:
      run(args)
    return
  parser = argparse.ArgumentParser(description=__doc__)
  sub = parser.add_subparsers(dest='command', required=True)
  for command in commands:
    child = sub.add_parser(command)
    child.add_argument('--root', type=Path, required=True, help='Disposable fake device filesystem')
    if command == 'publish':
      child.add_argument('message')
    if command == 'run':
      child.add_argument('--profile', choices=('large', 'small'), default='large')
      child.add_argument('--watch', action='store_true', help='Reload the UI after local source files change')
      child.add_argument('--seconds', type=float, default=0, help='Exit after this many seconds (smoke tests)')
    if command in ('tap', 'drag'):
      child.add_argument('x', type=float)
      child.add_argument('y', type=float)
    if command == 'drag':
      child.add_argument('endX', type=float)
      child.add_argument('endY', type=float)
      child.add_argument('--duration', type=float, default=.5)
    if command == 'screenshot':
      child.add_argument('path')
  args = parser.parse_args(argv)
  if args.command == 'run':
    if args.watch:
      from tools.software_ui_watch import watch
      return watch(args)
    run(args)
    return
  if args.command in ('init', 'publish'):
    from tools.software_ui_sandbox import initialize, publish
    print(initialize(args.root) if args.command == 'init' else publish(args.root, args.message))
  else:
    payload = vars(args).copy()
    payload['action'] = payload.pop('command')
    payload.pop('root')
    print(json.dumps(request(args.root, payload), indent=2))


if __name__ == '__main__':
  raise SystemExit(main())
