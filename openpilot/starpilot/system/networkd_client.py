"""StarPilot's connection to networkd, which owns Wi-Fi. What a client holds ends when it closes or dies."""
from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path

SOCKET = Path("/run/networkd/socket")  # networkd is in AGNOS

HEARD_MAX_AGE_S = 180.0


class NetworkdError(OSError):
  pass


def strength(dbm: float) -> int:
  """0-100, on the scale the Wi-Fi settings show"""
  return round((max(-100, min(-40, dbm)) + 100) / 60 * 100)


def heard(state: dict, since: float) -> dict[str, int]:
  """The strongest signal (0-100) of each network heard since then (monotonic)."""
  found: dict[str, int] = {}
  for ssid, dbm, _, seen in state["heard"]:
    if seen >= since:
      found[ssid] = max(found.get(ssid, 0), strength(dbm))
  return found


def radio(interface: str) -> dict[str, int]:
  """Signal (0-100) and frequency of the interface's network, from wpa_supplicant."""
  from openpilot.common.hardware.comma.hardware import wpa_supplicant_cmd
  try:
    poll = wpa_supplicant_cmd("SIGNAL_POLL", interface=interface)
    return {"signal": strength(int(poll["RSSI"])), "freq": int(poll["FREQUENCY"])}
  except (OSError, ValueError, KeyError):
    return {}


class NetworkdClient:
  def __init__(self, path: Path = SOCKET, timeout: float = 5.0):
    self.path, self.timeout = path, timeout
    self._sock: socket.socket | None = None
    self._sent = 0
    self._state: dict = {}
    self._lock = threading.RLock()

  def _connect(self) -> None:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    sock.settimeout(self.timeout)
    try:
      sock.connect(str(self.path))
    except OSError as error:
      sock.close()
      raise NetworkdError("networkd is not running") from error
    self._sock, self._sent, self._state = sock, 0, {}
    self._exchange("details")
    if not self._state.get("details"):
      self.close()
      raise NetworkdError("networkd is too old for StarPilot")

  def _read(self, timeout: float) -> bool:
    """One state; False when none came in time."""
    assert self._sock is not None
    self._sock.settimeout(timeout)
    try:
      data = self._sock.recv(1 << 20)
    except (TimeoutError, BlockingIOError):
      return False
    if not data:
      raise ConnectionResetError("networkd hung up")
    self._state = json.loads(data)
    return True

  def _exchange(self, *request) -> None:
    assert self._sock is not None
    self._sock.settimeout(self.timeout)
    self._sock.send(json.dumps(request).encode())
    self._sent += 1
    deadline = time.monotonic() + self.timeout
    while self._state.get("seen", -1) < self._sent:
      if (left := deadline - time.monotonic()) <= 0 or not self._read(left):
        raise NetworkdError("networkd did not answer")

  def _guard(self, work: Callable[[], None]) -> dict:
    with self._lock:
      try:
        if self._sock is not None:
          try:
            work()
            return self._state
          except ConnectionError:  # networkd restarted, or hung up on a client that had not read for long
            self.close()
        self._connect()
        work()
      except OSError as error:
        self.close()
        raise error if isinstance(error, NetworkdError) else NetworkdError(str(error) or "networkd hung up") from error
      return self._state

  def request(self, *request) -> dict:
    """Send a request; returns the state after it."""
    return self._guard(lambda: self._exchange(*request))

  def state(self, wait: float = 0.0) -> dict:
    """The latest state, waiting up to that long for a change."""
    def read():
      if self._read(wait):
        while self._read(0.0):
          pass
    return self._guard(read)

  def wait(self, done: Callable[[dict], bool], timeout: float, cancelled: Callable[[], bool] = lambda: False) -> bool:
    """Whether a state came in time that satisfies ``done``."""
    deadline = time.monotonic() + timeout
    state = self.state()
    while not done(state):
      if cancelled() or (left := deadline - time.monotonic()) <= 0:
        return False
      state = self.state(min(left, 0.25))
    return True

  @property
  def connected(self) -> bool:
    return self._sock is not None

  def close(self) -> None:
    with self._lock:
      sock, self._sock = self._sock, None
      if sock is not None:
        sock.close()
