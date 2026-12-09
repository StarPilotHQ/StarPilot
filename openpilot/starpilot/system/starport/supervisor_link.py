"""Wireless link monitoring, lease adapters and connection failure details."""
from __future__ import annotations

import errno
import os
import threading
import time
import traceback
from collections.abc import Callable

from openpilot.starpilot.system.starport import device_health, reachability


LINK_CHECK_INTERVAL = 1.0    # how often the link watcher asks whether the car's Wi-Fi is still up
LINK_CHECK_SLOW = 1.0        # a link check slower than this is logged (NetworkManager answers over D-Bus)


class StrayLinkError(RuntimeError):
  """The controller holds a link to the car that the kernel lost; every new channel to the car fails with EALREADY."""


def _stray_link(error: BaseException) -> bool:
  return isinstance(error, OSError) and error.errno == errno.EALREADY


class NoLease:
  """Wired sessions use no car Wi-Fi network."""
  local_ip = None

  def release(self, restore: bool = False) -> None:
    pass


class UsbLease:
  """The link of a wired session: the USB cable, via the accessory bridge."""
  local_ip = None
  lost = "The car's USB connection ended"

  def __init__(self, bridge):
    self.bridge = bridge

  def still_connected(self) -> bool:
    return not self.bridge.closed.is_set()


LOCAL_SOCKET_ERRORS = (errno.ENOSYS, errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT)


def car_never_answered(error: BaseException) -> bool:
  """False when this device's own Bluetooth stack failed, so the car's cached channel says nothing about the car."""
  return not (isinstance(error, OSError) and error.errno in LOCAL_SOCKET_ERRORS)


def drops_cached_channel(stage: str, error: BaseException) -> bool:
  """Forget the cached RFCOMM channel only when the car answered nothing there for a reason about the channel.

  A sleeping car (page timeout, host down) or this comma's own busy Bluetooth says nothing about which channel is right."""
  if stage not in ("rfcomm", "wifi_start") or not car_never_answered(error):
    return False
  return not reachability.keeps_cached_channel(reachability.classify(stage, type(error).__name__, str(error)))


def _where(error: BaseException, depth: int = 4) -> list[str]:
  """The innermost frames of a failure, so a bare exception still says which call raised it."""
  frames = traceback.extract_tb(error.__traceback__)[-depth:]
  return [f"{os.path.basename(frame.filename)}:{frame.lineno} {frame.name}" for frame in frames]


class LinkWatch:
  """Checks the lease off the streaming thread.

  NetworkManager can take seconds to answer over D-Bus (a 5 s timeout ended three Toyota sessions on
  2026-10-08 before the car granted focus). A slow or failed check must neither stall video nor end the
  session; only a definite "not connected" does. The socket itself still fails fast on a real loss.
  """

  def __init__(self, lease, log: Callable[..., None], interval: float = LINK_CHECK_INTERVAL):
    self.lease, self.log, self.interval = lease, log, interval
    self.lost = ""
    self.wifi_dbm: int | None = None
    self.wifi_signal: int | None = None
    self._stop = threading.Event()
    self._thread = threading.Thread(target=self._run, name="aa_link_watch", daemon=True)

  def start(self) -> LinkWatch:
    self._thread.start()
    return self

  def stop(self) -> None:
    self._stop.set()  # a check stuck in D-Bus finishes on its own timeout; nothing waits for it

  def _run(self) -> None:
    check = getattr(self.lease, "still_connected", None)
    wireless = not isinstance(self.lease, (NoLease, UsbLease))
    while not self._stop.is_set():
      if wireless:
        self.wifi_dbm = device_health.wireless_link(getattr(self.lease, "interface", "wlan0")).get("wifi_dbm")
        self.wifi_signal = self._signal()
      if check is not None:
        started = time.monotonic()
        try:
          connected = check()
        except Exception as error:
          connected = True  # unknown is not lost
          self.log("link_check_failed", error=str(error) or type(error).__name__, kind=type(error).__name__,
                   ms=round((time.monotonic() - started) * 1000), where=_where(error))
        else:
          spent = time.monotonic() - started
          if spent > LINK_CHECK_SLOW:
            self.log("link_check_slow", ms=round(spent * 1000), connected=connected)
        if not connected and not self._stop.is_set():
          self.lost = getattr(self.lease, "lost", "Lost the car's Wi-Fi network")
          self.log("link_lost", reason=self.lost, wifi_dbm=self.wifi_dbm, wifi_signal=self.wifi_signal)
          return
      self._stop.wait(self.interval)

  def _signal(self) -> int | None:
    from openpilot.starpilot.system.starport.network import NetworkError
    signal = getattr(self.lease, "signal", None)
    try:
      return signal() if signal is not None else None
    except (NetworkError, TimeoutError, ValueError):
      return None
