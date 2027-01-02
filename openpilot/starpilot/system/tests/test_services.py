import json
import os
import signal
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from openpilot.starpilot.system import pipe_worker, services, syslog

NOW = datetime.now(UTC)
RADIO = 'starpilot-bluetooth-radio.service'


@pytest.fixture
def runit(monkeypatch, tmp_path):
  monkeypatch.setattr(services, 'SERVICES', tmp_path)
  return tmp_path


def replies(status, check=0):
  def run(args, **kwargs):
    return SimpleNamespace(stdout=status, returncode=0) if 'sv' in args else SimpleNamespace(stdout='', returncode=check)
  return run


def test_systemd_commands_are_unchanged(monkeypatch, tmp_path):
  monkeypatch.setattr(services, 'SERVICES', tmp_path / 'missing')
  assert services.command('start', RADIO, wait=28) == ['systemctl', 'start', RADIO]
  assert services.journal() == ['journalctl']
  assert services.state(RADIO, lambda *args, **kwargs: SimpleNamespace(stdout='activating\n')) == 'activating'
  assert services.main_pid(RADIO, lambda *args, **kwargs: SimpleNamespace(stdout='12\n')) == 12


@pytest.mark.parametrize('status,state,pid', [
  ('run: x: (pid 41) 5s; run: log: (pid 40) 6s\n', 'active', 41),
  ('run: x: (pid 41) 5s, normally down, want down\n', 'active', 41),
  ('down: x: 3s, normally up\n', 'inactive', 0),
  ('finish: x: (pid 9) 1s\n', 'deactivating', 0),
  ('fail: x: unable to change to service directory\n', 'unknown', 0),
  ('', 'unknown', 0),
])
def test_runit_state(runit, status, state, pid):
  assert services.state('x', replies(status)) == state
  assert services.main_pid('x', replies(status)) == pid


def test_runit_service_is_activating_until_its_check_passes(runit):
  (runit / 'starpilot-bluetooth-radio').mkdir()
  (runit / 'starpilot-bluetooth-radio/check').touch()
  running = 'run: starpilot-bluetooth-radio: (pid 41) 5s\n'
  assert services.state(RADIO, replies(running, check=1)) == 'activating'
  assert services.state(RADIO, replies(running)) == 'active'
  assert services.command('stop', RADIO) == ['sv', '-w', '14', 'stop', 'starpilot-bluetooth-radio']


def test_worker_command_and_session_follow_the_init_system(monkeypatch, tmp_path):
  started = []
  def popen(command, **kwargs):
    started.append((command, kwargs['start_new_session']))
  monkeypatch.setattr(services, 'SERVICES', tmp_path / 'missing')
  pipe_worker.spawn('unit', 'module', popen)
  monkeypatch.setattr(services, 'SERVICES', tmp_path)
  pipe_worker.spawn('unit', 'module', popen)
  assert 'systemd-run' in started[0][0] and '--unit=unit' in started[0][0] and not started[0][1]
  assert started[1] == (['sudo', '-n', sys.executable, '-B', '-u', '-m', 'openpilot.starpilot.system.pipe_worker', 'module'], True)


@pytest.mark.skipif(not hasattr(os, 'sched_setaffinity'), reason='needs Linux')
def test_nothing_a_worker_started_outlives_it():
  script = "import subprocess; print(subprocess.Popen(['sleep', '60']).pid, flush=True)"
  worker = f"""import subprocess, sys
from openpilot.starpilot.system import pipe_worker
sys.exit(pipe_worker.supervise('', popen=lambda *args, **kwargs: subprocess.Popen([sys.executable, '-c', {script!r}], **kwargs)))"""
  result = subprocess.run([sys.executable, '-c', worker], capture_output=True, text=True, timeout=20)
  assert result.returncode == 0, result.stderr
  try:
    with open(f'/proc/{int(result.stdout)}/stat') as stat:
      assert stat.read().rsplit(')', 1)[1].split()[0] == 'Z'
  except FileNotFoundError:
    pass


def line(age, tag, message, severity=6):
  return f'{(NOW - timedelta(seconds=age)).isoformat()} {severity} {tag}: {message}\n'


@pytest.fixture
def log(tmp_path):
  path = tmp_path / 'messages'
  (tmp_path / 'messages.1').write_text(line(9000, 'networkd', 'old') + line(300, 'networkd', 'rotated'))
  path.write_text(line(200, 'kernel', 'Bluetooth: hci0: up', 4) + 'cut off\n' + line(100, 'bluetoothd[7]', 'agent: ready') +
                  line(50, 'networkd', 'wlan0: joined') + line(1, 'bluetooth', 'exited'))
  return path


def shown(capsys, log, *args):
  assert syslog.main(['--no-pager', '-q', *args], log) == 0
  return capsys.readouterr().out.splitlines()


def test_log_selects_like_journalctl(capsys, log):
  assert shown(capsys, log, '-o', 'cat', '--since', '-2h', '-n', '400', '-t', 'networkd', '-t', 'wpa_supplicant') == ['rotated', 'wlan0: joined']
  assert shown(capsys, log, '-o', 'cat', '--since', '-2h', '-n', '1', '-t', 'networkd') == ['wlan0: joined']
  assert shown(capsys, log, '-o', 'cat', '-u', 'bluetooth.service') == ['agent: ready', 'exited']
  assert shown(capsys, log, '-o', 'cat', '-k', '--since=-60s') == []
  assert shown(capsys, log, '-o', 'cat', '-k', '--grep', 'hci0') == ['Bluetooth: hci0: up']
  assert shown(capsys, log, '-o', 'cat', '_COMM=pulseaudio') == []
  window = [(NOW - timedelta(seconds=age)).strftime('%Y-%m-%d %H:%M:%S UTC') for age in (150, 60)]
  assert shown(capsys, log, '-o', 'cat', '--since', window[0], '--until', window[1]) == ['agent: ready']


def test_log_formats(capsys, log):
  entry = json.loads(shown(capsys, log, '-o', 'json', '-u', 'bluetooth')[0])
  assert entry == {'__REALTIME_TIMESTAMP': str(int((NOW - timedelta(seconds=100)).timestamp() * 1e6)), 'PRIORITY': '6',
                   'SYSLOG_IDENTIFIER': 'bluetoothd', '_PID': '7', 'MESSAGE': 'agent: ready'}
  precise = shown(capsys, log, '-o', 'short-iso-precise', '--utc', '-u', 'bluetooth')[0]
  assert precise.startswith((NOW - timedelta(seconds=100)).strftime('%Y-%m-%dT%H:%M:%S.')) and precise.endswith(' bluetoothd[7]: agent: ready')
  since = f'@{int((NOW - timedelta(seconds=120)).timestamp())}'
  assert float(shown(capsys, log, '-o', 'short-unix', '--since', since)[0].split()[0]) == pytest.approx(NOW.timestamp() - 100, abs=.01)


def test_missing_or_empty_log(capsys, tmp_path):
  (tmp_path / 'messages.1').touch()
  assert shown(capsys, tmp_path / 'messages', '-n', '5') == []


def test_stopping_the_supervisor_stops_the_worker(monkeypatch):
  for name in ('sched_setscheduler', 'sched_setaffinity'):
    monkeypatch.setattr(os, name, lambda *args: None, raising=False)
  monkeypatch.setattr(os, 'sched_getaffinity', lambda pid: {0}, raising=False)
  monkeypatch.setattr(os, 'sched_param', lambda priority: priority, raising=False)
  monkeypatch.setattr(os, 'SCHED_OTHER', 0, raising=False)
  monkeypatch.setattr(os, 'setpriority', lambda *args: None)
  handlers, killed = {}, []
  monkeypatch.setattr(signal, 'signal', handlers.__setitem__)
  monkeypatch.setattr(signal, 'alarm', lambda seconds: killed.append(seconds))
  monkeypatch.setattr(os, 'killpg', lambda pid, number: killed.append((pid, number)))
  child = SimpleNamespace(pid=5, terminate=lambda: killed.append('term'))
  child.wait = lambda: handlers[signal.SIGTERM]() or 3
  assert pipe_worker.supervise('module', popen=lambda *args, **kwargs: child) == 3
  assert killed == ['term', 8, (5, signal.SIGKILL)]
