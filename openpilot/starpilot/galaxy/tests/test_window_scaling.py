from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest import mock

from openpilot.starpilot.galaxy import remote_service
from openpilot.starpilot.galaxy.window_scaling import PROBE_INTERVAL, RETRY_DELAY, TCP_INFO, WindowScaling, scaling_stripped


class Socket:
  def __init__(self, options):
    self.options = options

  def __enter__(self):
    return self

  def __exit__(self, *args):
    pass

  def getsockopt(self, level, option, size):
    assert (level, option) == (socket.IPPROTO_TCP, TCP_INFO)
    return bytes([1, 0, 0, 0, 0, self.options, 0x77, 0])[:size]


class Sysctl:
  def __init__(self, value=True):
    self.value, self.writes = value, []

  def read(self):
    return self.value

  def write(self, enabled):
    self.writes.append(enabled)
    self.value = enabled
    return True


class WindowScalingTest(unittest.TestCase):
  def guard(self, stripped, network='10.0.0.2', value=True):
    self.now = [0.]
    self.sysctl = Sysctl(value)
    self.network = [network]
    self.probes = []
    def probe():
      self.probes.append(self.sysctl.value)
      return stripped[0] if type(stripped) is list else stripped
    return WindowScaling(address=lambda: self.network[0], probe=probe, read=self.sysctl.read, write=self.sysctl.write,
                         clock=lambda: self.now[0])

  def test_probe_reads_the_negotiated_options(self):
    self.assertTrue(scaling_stripped(connect=lambda *args, **kwargs: Socket(0x07)) is False)
    self.assertTrue(scaling_stripped(connect=lambda *args, **kwargs: Socket(0x03)))
    def offline(*args, **kwargs):
      raise OSError('unreachable')
    self.assertIsNone(scaling_stripped(connect=offline))

  def test_stripping_network_turns_scaling_off_once(self):
    guard = self.guard(True)
    self.assertTrue(guard.update())
    self.assertEqual((self.probes, self.sysctl.writes), ([True], [False]))
    self.assertFalse(guard.update(), 'the same network is not probed again right away')
    self.assertEqual(len(self.probes), 1)
    self.now[0] += PROBE_INTERVAL
    self.assertFalse(guard.update(), 'still stripped: the tunnel already runs without scaling')
    self.assertEqual((self.probes, self.sysctl.writes), ([True, True], [False, True, False]))

  def test_stripping_that_starts_later_on_the_same_network_is_caught(self):
    stripped = [False]
    guard = self.guard(stripped)
    self.assertFalse(guard.update())
    self.assertTrue(self.sysctl.value)
    stripped[0] = True
    self.now[0] += PROBE_INTERVAL - 1
    self.assertFalse(guard.update())
    self.now[0] += 1
    self.assertTrue(guard.update(), 'the tunnel may hold a stripped handshake, so it reconnects')
    self.assertFalse(self.sysctl.value)
    stripped[0] = False
    self.now[0] += PROBE_INTERVAL
    self.assertFalse(guard.update())
    self.assertTrue(self.sysctl.value, 'scaling comes back once the carrier stops stripping')

  def test_healthy_network_turns_scaling_back_on(self):
    stripped = [True]
    guard = self.guard(stripped)
    guard.update()
    stripped[0], self.network[0] = False, '192.168.1.5'
    self.assertFalse(guard.update(), 'connections without scaling still work, so nothing reconnects')
    self.assertEqual(self.probes, [True, True], 'scaling is offered while probing')
    self.assertEqual(self.sysctl.writes, [False, True])
    self.assertTrue(self.sysctl.value)

  def test_offline_or_failed_probe_waits_before_retrying(self):
    guard = self.guard(None)
    self.network[0] = None
    self.assertFalse(guard.update())
    self.assertEqual(self.probes, [])
    self.network[0] = '10.0.0.2'
    self.assertFalse(guard.update())
    self.assertFalse(guard.update())
    self.assertEqual(len(self.probes), 1)
    self.now[0] += RETRY_DELAY
    guard.update()
    self.assertEqual(len(self.probes), 2)

  def test_failed_probe_keeps_scaling_off(self):
    guard = self.guard(None, value=False)
    self.assertFalse(guard.update())
    self.assertEqual((self.probes, self.sysctl.writes), ([True], [True, False]))

  def test_no_sysctl_or_sudo_does_nothing(self):
    guard = self.guard(True, value=None)
    self.assertFalse(guard.update())
    self.assertEqual(self.probes, [])
    guard = self.guard(True, value=False)
    self.sysctl.write = lambda enabled: False
    guard._write = self.sysctl.write
    self.assertFalse(guard.update())
    self.assertEqual(self.probes, [], 'never probes without scaling offered')


class TunnelReconnectTest(unittest.TestCase):
  def test_tunnel_reconnects_when_scaling_turns_off(self):
    class Process:
      def __init__(self):
        self.running = True

      def poll(self):
        return None if self.running else 0

      def terminate(self):
        self.running = False

      def wait(self, timeout=None):
        return 0

    class Pairing:
      def __init__(self, root):
        self.root = root

      def read(self):
        return {'slug': 'slug'}

      def frpc_config(self, *args):
        return ''

    started = []

    class Scaling:
      fired = False

      def update(self):
        if started and not self.fired:
          self.fired = True
          return True
        return False

    stop = threading.Event()
    def popen(*args, **kwargs):
      started.append(Process())
      if len(started) == 2:
        stop.set()
      return started[-1]
    with tempfile.TemporaryDirectory() as root, \
         mock.patch.object(remote_service, 'frpc_binary', return_value='/bin/true'), \
         mock.patch.object(remote_service.subprocess, 'Popen', popen):
      worker = threading.Thread(target=remote_service.supervise_tunnel, args=(stop, Pairing(Path(root))),
                                kwargs={'scaling': Scaling(), 'interval': .01}, daemon=True)
      worker.start()
      worker.join(5)
    self.assertFalse(worker.is_alive())
    self.assertEqual(len(started), 2)
    self.assertFalse(started[0].running, 'the old tunnel was stopped')

  def test_slow_probe_does_not_hold_the_tunnel(self):
    release = threading.Event()

    class Scaling:
      def update(self):
        release.wait(5)
        return False

    started = []
    stop = threading.Event()
    def popen(*args, **kwargs):
      started.append(mock.Mock(poll=mock.Mock(return_value=None)))
      stop.set()
      return started[-1]
    with tempfile.TemporaryDirectory() as root, \
         mock.patch.object(remote_service, 'frpc_binary', return_value='/bin/true'), \
         mock.patch.object(remote_service.subprocess, 'Popen', popen):
      worker = threading.Thread(target=remote_service.supervise_tunnel, args=(stop, mock.Mock(root=Path(root), read=lambda: {'slug': 's'},
                                frpc_config=lambda *a: '')), kwargs={'scaling': Scaling(), 'interval': .01}, daemon=True)
      worker.start()
      self.assertTrue(stop.wait(2), 'the tunnel started while the probe was stuck')
      release.set()
      worker.join(5)
    self.assertFalse(worker.is_alive())


if __name__ == '__main__':
  unittest.main()
