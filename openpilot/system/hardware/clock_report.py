from pathlib import Path

from openpilot.common.swaglog import cloudlog

CPU = Path('/sys/devices/system/cpu')
GPU = Path('/sys/class/kgsl/kgsl-3d0')
FIRST_DELAY = 5.
INTERVAL = 30.
SLOW_RATIO = .9
ONROAD_CAP = 1689600


def _read(path: Path) -> str | None:
  try:
    return path.read_text().strip()
  except (OSError, UnicodeDecodeError):
    return None


def _int(value: str | None) -> int | None:
  try:
    return int(value) if value is not None else None
  except ValueError:
    return None


def snapshot(cpu: Path = CPU, gpu: Path = GPU) -> dict:
  policies = {}
  slow = []
  for policy in sorted(cpu.glob('cpufreq/policy*')):
    state = {key: _read(policy / key) for key in
             ('related_cpus', 'scaling_governor', 'scaling_cur_freq', 'scaling_max_freq', 'cpuinfo_max_freq')}
    policies[policy.name] = state
    cur, top = _int(state['scaling_cur_freq']), _int(state['cpuinfo_max_freq'])
    cap = min(top, ONROAD_CAP) if top else ONROAD_CAP
    if cur is not None and cur < cap * SLOW_RATIO:
      slow.append(policy.name)
  gpu_state = {key: _read(gpu / name) for key, name in
               (('clock', 'gpuclk'), ('max_clock', 'max_gpuclk'), ('governor', 'devfreq/governor'),
                ('min_pwrlevel', 'min_pwrlevel'), ('max_pwrlevel', 'max_pwrlevel'))}
  return {'online': _read(cpu / 'online'), 'policies': policies, 'gpu': gpu_state, 'slow': slow}


class ClockReport:
  def __init__(self, report=cloudlog.event, read=snapshot):
    self.report = report
    self.read = read
    self.next_report: float | None = None
    self.first = True

  def update(self, started: bool, now: float) -> None:
    if not started:
      self.next_report = None
      self.first = True
      return
    if self.next_report is None:
      self.next_report = now + FIRST_DELAY
    if now < self.next_report:
      return
    self.next_report = now + INTERVAL
    try:
      state = self.read()
      self.report('hardwared.clocks', first=self.first, error=bool(state['slow']), **state)
    except Exception:
      pass
    self.first = False
