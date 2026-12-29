"""Device services on either AGNOS: systemd up to 20, runit from 21. Standard library only, root helpers run it by itself."""
from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

SERVICES = Path('/run/service')
OVERRIDES = Path('/run/service-overrides')  # an executable here replaces a service's command until the next boot
SYSLOG = Path(__file__).with_name('syslog.py')
STATUS = re.compile(r'(run|down|finish): [^:]+: (?:\(pid (\d+)\) )?')
STATES = {'run': 'active', 'down': 'inactive', 'finish': 'deactivating'}


def runit() -> bool:
  return SERVICES.is_dir()


def name(unit: str) -> str:
  return unit.removesuffix('.service')


def command(action: str, unit: str, wait: int = 14) -> list[str]:
  """Start, stop or restart a service, as root. It returns when that's done, after ``wait`` seconds at most on runit."""
  return ['sv', '-w', str(wait), action, name(unit)] if runit() else ['systemctl', action, unit]


def journal() -> list[str]:
  """The command that reads the device's log, with journalctl's options."""
  return [sys.executable, str(SYSLOG)] if runit() else ['journalctl']


def _status(unit: str, run: Callable) -> tuple[str, int]:
  reply = run(['sudo', '-n', 'sv', 'status', name(unit)], check=False, capture_output=True, text=True, timeout=5)
  match = STATUS.match(reply.stdout)
  return (STATES[match[1]], int(match[2] or 0)) if match else ('unknown', 0)


def state(unit: str, run: Callable = subprocess.run) -> str:
  """systemd's name for it: active, activating, inactive, deactivating..."""
  if not runit():
    return run(['systemctl', 'show', '--property=ActiveState', '--value', unit], check=True, capture_output=True, text=True, timeout=5).stdout.strip()
  found, _ = _status(unit, run)
  check = SERVICES / name(unit) / 'check'
  if found == 'active' and check.exists() and run([str(check)], check=False, capture_output=True, timeout=5).returncode != 0:
    return 'activating'
  return found


def main_pid(unit: str, run: Callable = subprocess.run) -> int:
  if runit():
    found, pid = _status(unit, run)
    return pid if found == 'active' else 0
  return int(run(['sudo', '-n', 'systemctl', 'show', unit, '--property=MainPID', '--value'],
                 check=True, capture_output=True, text=True, timeout=20).stdout.strip())
