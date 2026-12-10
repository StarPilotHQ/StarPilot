from pathlib import Path

from openpilot.common.swaglog import cloudlog

CPU = Path('/sys/devices/system/cpu')
GPU = Path('/sys/class/kgsl/kgsl-3d0')
DEVFREQ = Path('/sys/class/devfreq')
BUSES = ('soc:qcom,cpubw', 'soc:qcom,memlat-cpu4', 'soc:qcom,l3-cpu4')
PINNED_BUSES = ('soc:qcom,cpubw', 'soc:qcom,memlat-cpu4')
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


def snapshot(cpu: Path = CPU, gpu: Path = GPU, devfreq: Path = DEVFREQ) -> dict:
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
  buses = {}
  for bus in BUSES:
    state = {key: _read(devfreq / bus / key) for key in ('governor', 'cur_freq', 'max_freq')}
    buses[bus] = state
    cur, top = _int(state['cur_freq']), _int(state['max_freq'])
    if bus in PINNED_BUSES and state['governor'] is not None and (state['governor'] != 'performance' or
                                                                 (cur is not None and top and cur < top * SLOW_RATIO)):
      slow.append(bus)
  return {'online': _read(cpu / 'online'), 'policies': policies, 'gpu': gpu_state, 'buses': buses, 'slow': slow}


class ClockReport:
  def __init__(self, report=cloudlog.event, read=snapshot):
    self.report = report
    self.read = read
    self.next_report: float | None = None
    self.first = True
    self.reported_slow: list | None = None

  def update(self, started: bool, now: float) -> None:
    if not started:
      self.next_report = None
      self.first = True
      self.reported_slow = None
      return
    if self.next_report is None:
      self.next_report = now + FIRST_DELAY
    if now < self.next_report:
      return
    self.next_report = now + INTERVAL
    try:
      state = self.read()
      slow = state['slow']
      flags = {'error': True} if slow and slow != self.reported_slow else {}
      self.reported_slow = slow
      self.report('hardwared.clocks', first=self.first, **state, **flags)
    except Exception:
      pass
    self.first = False
