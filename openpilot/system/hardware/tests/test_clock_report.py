from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from openpilot.system.hardware import clock_report as clocks


def write(path: Path, value: str) -> None:
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(value + '\n')


class TestClockReport(TestCase):
  def tree(self, root: Path, big_cur: str) -> tuple[Path, Path]:
    cpu, gpu = root / 'cpu', root / 'gpu'
    write(cpu / 'online', '0-7')
    for name, cpus, cur in (('policy0', '0 1 2 3', '1689600'), ('policy4', '4 5 6 7', big_cur)):
      write(cpu / 'cpufreq' / name / 'related_cpus', cpus)
      write(cpu / 'cpufreq' / name / 'scaling_governor', 'performance')
      write(cpu / 'cpufreq' / name / 'scaling_cur_freq', cur)
      write(cpu / 'cpufreq' / name / 'scaling_max_freq', '1689600')
      write(cpu / 'cpufreq' / name / 'cpuinfo_max_freq', '2803200')
    write(gpu / 'gpuclk', '710000000')
    write(gpu / 'devfreq' / 'governor', 'performance')
    return cpu, gpu

  def test_snapshot_flags_slow_cluster(self):
    with TemporaryDirectory() as d:
      cpu, gpu = self.tree(Path(d), '1209600')
      state = clocks.snapshot(cpu, gpu, cpu / 'devfreq')
    self.assertEqual(state['slow'], ['policy4'])
    self.assertEqual(state['online'], '0-7')
    self.assertEqual(state['policies']['policy4']['related_cpus'], '4 5 6 7')
    self.assertEqual(state['gpu']['clock'], '710000000')
    self.assertIsNone(state['gpu']['max_clock'])

  def test_snapshot_flags_unpinned_memory_buses(self):
    with TemporaryDirectory() as d:
      cpu, gpu = self.tree(Path(d), '1689600')
      devfreq = Path(d) / 'devfreq'
      for bus, governor, cur in (('soc:qcom,cpubw', 'performance', '14236'), ('soc:qcom,memlat-cpu4', 'mem_latency', '6881'),
                                 ('soc:qcom,l3-cpu4', 'cpufreq', '300000000')):
        write(devfreq / bus / 'governor', governor)
        write(devfreq / bus / 'cur_freq', cur)
        write(devfreq / bus / 'max_freq', '14236' if bus == 'soc:qcom,cpubw' else cur)
      write(devfreq / 'soc:qcom,cpubw' / 'cur_freq', '1525')
      state = clocks.snapshot(cpu, gpu, devfreq)
    self.assertEqual(state['slow'], ['soc:qcom,cpubw', 'soc:qcom,memlat-cpu4'])
    self.assertEqual(state['buses']['soc:qcom,l3-cpu4']['governor'], 'cpufreq')

  def test_snapshot_normal_clusters(self):
    with TemporaryDirectory() as d:
      cpu, gpu = self.tree(Path(d), '1689600')
      self.assertEqual(clocks.snapshot(cpu, gpu, cpu / 'devfreq')['slow'], [])

  def test_lowered_limit_still_counts_as_slow(self):
    with TemporaryDirectory() as d:
      cpu, gpu = self.tree(Path(d), '1209600')
      write(cpu / 'cpufreq' / 'policy4' / 'scaling_max_freq', '1209600')
      self.assertEqual(clocks.snapshot(cpu, gpu, cpu / 'devfreq')['slow'], ['policy4'])

  def test_missing_files(self):
    with TemporaryDirectory() as d:
      state = clocks.snapshot(Path(d) / 'cpu', Path(d) / 'gpu', Path(d) / 'devfreq')
    self.assertEqual(state['policies'], {})
    self.assertIsNone(state['online'])

  def test_reports_after_start_then_periodically(self):
    sent = []
    report = clocks.ClockReport(lambda name, **kw: sent.append((name, kw)), read=lambda: {'slow': ['policy4']})
    report.update(False, 0.)
    report.update(True, 1.)
    report.update(True, 5.9)
    self.assertEqual(sent, [])
    report.update(True, 6.)
    report.update(True, 20.)
    report.update(True, 36.)
    self.assertEqual([kw['first'] for _, kw in sent], [True, False])
    self.assertTrue(all(name == 'hardwared.clocks' for name, _ in sent))
    self.assertEqual(['error' in kw for _, kw in sent], [True, False])
    report.update(False, 40.)
    report.update(True, 41.)
    report.update(True, 46.)
    self.assertEqual([kw['first'] for _, kw in sent], [True, False, True])
    self.assertIn('error', sent[-1][1])

  def test_normal_clocks_never_log_as_errors(self):
    sent = []
    report = clocks.ClockReport(lambda name, **kw: sent.append(kw), read=lambda: {'slow': []})
    for now in (0., 5., 35., 65.):
      report.update(True, now)
    self.assertEqual(len(sent), 3)
    self.assertFalse(any('error' in kw for kw in sent))

  def test_real_logger_levels(self):
    from openpilot.common.logging_extra import SwagLogger
    levels = []

    class Logger(SwagLogger):
      def error(self, msg, *args, **kwargs):
        levels.append('error')

      def info(self, msg, *args, **kwargs):
        levels.append('info')

    logger = Logger()
    states = iter([{'slow': []}, {'slow': ['policy4']}, {'slow': ['policy4']}, {'slow': []}])
    report = clocks.ClockReport(logger.event, read=lambda: next(states))
    for now in (0., 5., 35., 65., 95.):
      report.update(True, now)
    self.assertEqual(levels, ['info', 'error', 'info', 'info'])

  def test_read_failure_is_ignored(self):
    def fail():
      raise OSError('gone')
    report = clocks.ClockReport(lambda *a, **k: None, read=fail)
    report.update(True, 0.)
    report.update(True, 5.)
    self.assertFalse(report.first)
