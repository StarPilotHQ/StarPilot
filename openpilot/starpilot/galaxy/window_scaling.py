"""Some cellular carriers strip TCP window scaling from the server's SYN-ACK but not from the comma's SYN.
The server then advertises scaled windows that the comma reads as bytes, so uploads crawl at a few hundred
bytes per round trip (Galaxy's tunnel, Cloudflare). Without scaling both sides use real windows up to 64 KB."""

from pathlib import Path
import socket
import subprocess
import time

from openpilot.common.swaglog import cloudlog

SYSCTL = Path('/proc/sys/net/ipv4/tcp_window_scaling')
PROBE = ('1.1.1.1', 443)
# Linux values, so the module also imports on macOS
TCP_INFO = getattr(socket, 'TCP_INFO', 11)
TCPI_OPT_WSCALE = 4
RETRY_DELAY = 60
# the stripping comes and goes on the same network
PROBE_INTERVAL = 600


def network_address(probe=PROBE):
  """The comma's source address toward the internet; it changes with the network. Sends nothing."""
  try:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
      sock.connect(probe)
      return sock.getsockname()[0]
  except OSError:
    return None


def scaling_stripped(probe=PROBE, connect=socket.create_connection):
  """True when a connection came up without window scaling although the comma offered it."""
  try:
    with connect(probe, timeout=5) as sock:
      info = sock.getsockopt(socket.IPPROTO_TCP, TCP_INFO, 8)
  except OSError:
    return None
  return not info[5] & TCPI_OPT_WSCALE


def read_scaling():
  try:
    return SYSCTL.read_text().strip() == '1'
  except OSError:
    return None


def write_scaling(enabled):
  try:
    subprocess.run(['sudo', '-n', 'sysctl', '-q', '-w', f'net.ipv4.tcp_window_scaling={int(enabled)}'], check=True, timeout=5,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
  except (OSError, subprocess.SubprocessError):
    return False
  return True


class WindowScaling:
  def __init__(self, *, address=network_address, probe=scaling_stripped, read=read_scaling, write=write_scaling, clock=time.monotonic):
    self._address, self._probe, self._read, self._write, self._clock = address, probe, read, write, clock
    self.network = None
    self.next_probe = 0.

  def _set(self, enabled):
    return self._read() == enabled or self._write(enabled)

  def update(self):
    """Probe on a new network and every PROBE_INTERVAL. True when scaling was just turned off, so long-lived
    connections should reconnect."""
    network = self._address()
    if network is None or (network == self.network and self._clock() < self.next_probe):
      return False
    was_enabled = self._read()
    if was_enabled is None:
      return False
    # the probe needs scaling offered; a connection opened in this moment can still get the stripped handshake
    stripped = self._probe() if self._set(True) else None
    self.network = network
    if stripped is None:
      if not was_enabled:
        self._set(False)
      self.next_probe = self._clock() + RETRY_DELAY
      return False
    self.next_probe = self._clock() + PROBE_INTERVAL
    if stripped == was_enabled:
      cloudlog.event('galaxy.window_scaling', stripped=stripped)
    return stripped and self._set(False) and was_enabled
