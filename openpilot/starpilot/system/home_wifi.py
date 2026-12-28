"""Rejoin a saved Wi-Fi network that NetworkManager has stopped joining on its own.

After three association timeouts NetworkManager treats a network as a wrong password and leaves it out of autoconnect
until someone joins it by hand, so a parked comma can sit in range of home Wi-Fi for days. While parked, this does
what that tap does: with wlan0 disconnected and autoconnect on, it scans now and then and activates the best-ranked
saved network in range. It also moves wlan0 up to a better-ranked network once heard, which NetworkManager never does.
"""

from __future__ import annotations

import os
import stat
import time
from collections.abc import Callable

from openpilot.starpilot.system.starport.network import (
  CONNECTION_ID, DEVICE_STATE_ACTIVATED, DEVICE_STATE_DISCONNECTED, NM_ACTIVE_IFACE, NM_AP_IFACE, NM_DEVICE_IFACE, NM_IFACE, NM_PATH,
  NM_SETTINGS_CONNECTION_IFACE, NM_WIRELESS_IFACE, NetworkError, NetworkLease,
)

NM_SETTINGS_PATH = "/org/freedesktop/NetworkManager/Settings"
NM_SETTINGS_IFACE = "org.freedesktop.NetworkManager.Settings"
CHECK_S = 30.0        # how often the device state is read
GRACE_S = 45.0        # NetworkManager's own autoconnect gets this long after a disconnect before the keeper steps in
SCAN_WAIT_S = 10.0    # a requested scan is read this much later (2026-11-19: scans took 2.5-5 s)
SCAN_FRESH_S = 60.0   # results older than this are not trusted; the keeper scans again
SCAN_GAP_S = 60.0     # between scans that found no saved network, doubling up to SCAN_GAP_MAX_S
SCAN_GAP_MAX_S = 300.0
RETRY_S = 60.0        # between joins that did not hold, doubling up to RETRY_MAX_S
RETRY_MAX_S = 600.0
ROAM_GAP_S = 120.0    # between scans for a better-ranked network, doubling up to ROAM_GAP_MAX_S while none is heard
ROAM_GAP_MAX_S = 900.0
ROAM_SKIP_S = 900.0   # a network moved to that did not hold is passed over for this long, doubling up to ROAM_SKIP_MAX_S
ROAM_SKIP_MAX_S = 14400.0


def close_router(router) -> None:
  """Close a D-Bus router with its connection and stop pipe; jeepney 0.9.0 leaks both."""
  conn = getattr(router, "conn", None)
  try:
    router.close()
  finally:
    try:
      if conn is not None:
        conn.close()
    finally:
      for name in ("_stop_r", "_stop_w") if conn is not None else ():
        fd = getattr(conn, name, -1)
        setattr(conn, name, -1)
        try:
          if fd >= 0 and stat.S_ISFIFO(os.fstat(fd).st_mode):
            os.close(fd)
        except OSError:
          pass


def _boottime() -> float:
  """NetworkManager's AccessPoint.LastSeen clock."""
  return time.clock_gettime(time.CLOCK_BOOTTIME) if hasattr(time, "CLOCK_BOOTTIME") else time.monotonic()


def _value(settings: dict, section: str, key: str, default=None):
  entry = settings.get(section, {}).get(key)
  return entry[1] if entry is not None else default


def candidate(settings: dict, interface: str) -> tuple[int, int, bytes] | None:
  """(auto-join priority, last used, SSID) for a saved profile NetworkManager would autoconnect on ``interface``, else None."""
  if _value(settings, "connection", "type") != "802-11-wireless" or _value(settings, "connection", "id") == CONNECTION_ID:
    return None
  if not _value(settings, "connection", "autoconnect", True):
    return None
  if _value(settings, "connection", "interface-name", interface) not in ("", interface):
    return None
  if _value(settings, "802-11-wireless", "mode", "infrastructure") != "infrastructure":
    return None  # the comma's own hotspot
  ssid = bytes(_value(settings, "802-11-wireless", "ssid", b""))
  if not ssid:
    return None
  return int(_value(settings, "connection", "autoconnect-priority", 0)), int(_value(settings, "connection", "timestamp", 0)), ssid


def choose(saved: list[tuple[int, int, bytes, str]], visible: set[bytes]) -> str:
  """The profile path of the best-ranked saved network in range, the most recently used on a tie, or ""."""
  in_range = [entry for entry in saved if entry[2] in visible]
  return max(in_range, key=lambda entry: entry[:2])[3] if in_range else ""


class HomeWifiKeeper:
  def __init__(self, log: Callable[..., None], interface: str = "wlan0",
               lease: Callable[..., NetworkLease] = NetworkLease, boottime: Callable[[], float] = _boottime,
               move: Callable[[str], None] | None = None, rejoin: Callable[[str], None] | None = None):
    self.log = log
    self._move = move  # joins a profile by UUID off this thread, standing the hotspot down first when set to
    self._rejoin = rejoin  # the same for a rejoin while the hotspot is up, which always stands it down
    self.interface = interface
    self._lease = lease
    self._boottime = boottime
    self._held: NetworkLease | None = None  # one connection, kept between checks
    self._check_at = 0.0
    self._idle_since: float | None = None
    self._attempt_at = 0.0
    self._retry = RETRY_S
    self._scan_at = 0.0
    self._scan_gap = SCAN_GAP_S
    self._judged_scan = -1
    self._last_error = ""
    self._roam_at = 0.0
    self._roam_gap = ROAM_GAP_S
    self._roam_scanning = False
    self._roam_tried: dict[str, tuple[float, float]] = {}  # profile: (retry at, next skip)
    self._uuids: dict[str, str] = {}

  def step(self, now: float, rejoin: bool = True, roam: bool = False, hotspot: bool = False) -> None:
    if now < self._check_at:
      return
    self._check_at = now + CHECK_S
    try:
      if self._held is None:
        self._held = self._lease(self.log, self.interface)
      self._step(self._held, now, rejoin, roam, hotspot)
      self._last_error = ""
    except (NetworkError, OSError) as error:
      self.close()  # the next check starts on a new connection
      if str(error) != self._last_error:  # a comma without NetworkManager would otherwise log this every check
        self._last_error = str(error)
        self.log("home_wifi_check_failed", error=str(error))

  def close(self) -> None:
    held, self._held = self._held, None
    if held is not None and held.router is not None:
      try:
        close_router(held.router)
      except OSError:
        pass

  def _step(self, lease: NetworkLease, now: float, rejoin: bool = True, roam: bool = False, hotspot: bool = False) -> None:
    device = next((path for path, name in lease._wifi_devices() if name == self.interface), "")
    if not device:
      return
    state = int(lease._get(device, NM_DEVICE_IFACE, "State"))
    if state == DEVICE_STATE_ACTIVATED:
      self._idle_since = None
      self._retry, self._attempt_at, self._scan_gap, self._scan_at = RETRY_S, 0.0, SCAN_GAP_S, 0.0
      if roam and lease._get(device, NM_DEVICE_IFACE, "Autoconnect"):  # StarPort turns it off while it holds wlan0
        self._roam(lease, device, now)
      return
    if state != DEVICE_STATE_DISCONNECTED or not rejoin or not lease._get(device, NM_DEVICE_IFACE, "Autoconnect"):
      self._idle_since = None
      return
    if self._idle_since is None:
      self._idle_since = now
    if now - self._idle_since < GRACE_S or now < self._attempt_at:
      return
    last_scan = int(lease._get(device, NM_WIRELESS_IFACE, "LastScan"))  # ms on the boot clock, -1 before the first scan
    if last_scan < 0 or self._boottime() - last_scan / 1000.0 > SCAN_FRESH_S:
      if now >= self._scan_at:
        lease._call(device, NM_WIRELESS_IFACE, "RequestScan", "a{sv}", ({},))
        self._scan_at = now + self._scan_gap
        self._check_at = now + SCAN_WAIT_S
      return
    if last_scan == self._judged_scan:
      return  # these results already had no saved network in them, or the join they led to is still being given time
    self._judged_scan = last_scan
    profile = choose(self._saved(lease), self._visible(lease, device))
    if not profile:
      self._scan_gap = min(self._scan_gap * 2, SCAN_GAP_MAX_S)
      self._scan_at = now + self._scan_gap
      return
    if hotspot:
      if self._rejoin is None or not self._uuids.get(profile):
        return
      self._rejoin(self._uuids[profile])
    else:
      lease._call(NM_PATH, NM_IFACE, "ActivateConnection", "ooo", (profile, device, "/"))
    self.log("home_wifi_rejoin", interface=self.interface, idle_s=round(now - self._idle_since, 1), retry_s=self._retry)
    self._attempt_at = now + self._retry
    self._retry = min(self._retry * 2, RETRY_MAX_S)

  def _roam(self, lease: NetworkLease, device: str, now: float) -> None:
    if now < self._roam_at:
      return
    active = str(lease._get(device, NM_DEVICE_IFACE, "ActiveConnection"))
    current = str(lease._get(active, NM_ACTIVE_IFACE, "Connection")) if active not in ("", "/") else ""
    self._roam_tried = {path: tried for path, tried in self._roam_tried.items() if path != current}
    saved = self._saved(lease)
    mine = next((entry for entry in saved if entry[3] == current), None)
    better = [entry for entry in saved if mine is not None and entry[0] > mine[0] and now >= self._roam_tried.get(entry[3], (0.0, 0.0))[0]]
    if not better:
      self._roam_gap, self._roam_at, self._roam_scanning = ROAM_GAP_S, now + ROAM_GAP_S, False
      return
    last_scan = int(lease._get(device, NM_WIRELESS_IFACE, "LastScan"))
    fresh = last_scan >= 0 and self._boottime() - last_scan / 1000.0 <= SCAN_FRESH_S
    if not fresh and not self._roam_scanning:
      self._roam_scanning = True
      try:
        lease._call(device, NM_WIRELESS_IFACE, "RequestScan", "a{sv}", ({},))
      except NetworkError:
        pass  # already scanning; the next check reads what it hears
      self._check_at = now + SCAN_WAIT_S
      return
    self._roam_scanning = False
    visible = self._visible(lease, device, since=last_scan / 1000.0 - 5) if fresh else set()
    in_range = [entry for entry in better if entry[2] in visible]
    if not in_range:
      self._roam_at = now + self._roam_gap
      self._roam_gap = min(self._roam_gap * 2, ROAM_GAP_MAX_S)
      return
    target = max(in_range, key=lambda entry: entry[:2])[3]
    if self._move is not None and self._uuids.get(target):
      self._move(self._uuids[target])
    else:
      lease._call(NM_PATH, NM_IFACE, "ActivateConnection", "ooo", (target, device, "/"))
    self.log("home_wifi_roam", interface=self.interface)
    skip = self._roam_tried.get(target, (0.0, ROAM_SKIP_S))[1]
    self._roam_tried[target] = (now + skip, min(skip * 2, ROAM_SKIP_MAX_S))
    self._roam_gap, self._roam_at = ROAM_GAP_S, now + ROAM_GAP_S

  def _saved(self, lease: NetworkLease) -> list[tuple[int, int, bytes, str]]:
    saved = []
    for path in lease._call(NM_SETTINGS_PATH, NM_SETTINGS_IFACE, "ListConnections")[0]:
      try:
        settings = lease._call(path, NM_SETTINGS_CONNECTION_IFACE, "GetSettings")[0]
      except NetworkError:
        continue  # deleted meanwhile
      found = candidate(settings, self.interface)
      if found is not None:
        saved.append((*found, path))
        self._uuids[path] = str(_value(settings, "connection", "uuid", ""))
    return saved

  def _visible(self, lease: NetworkLease, device: str, since: float | None = None) -> set[bytes]:
    if since is None:
      since = self._boottime() - SCAN_FRESH_S - SCAN_WAIT_S
    visible = set()
    for path in lease._call(device, NM_WIRELESS_IFACE, "GetAllAccessPoints")[0]:
      try:
        seen = int(lease._get(path, NM_AP_IFACE, "LastSeen"))  # s on the boot clock, -1 when never
        if seen >= 0 and seen >= since:
          visible.add(bytes(lease._get(path, NM_AP_IFACE, "Ssid")))
      except NetworkError:
        continue  # aged out meanwhile
    return visible


def tend(keeper: HomeWifiKeeper, now: float, parked: Callable[[], bool], hotspot_up: Callable[[], bool],
         may_roam: Callable[[], bool] = lambda: False, hotspot_unused: Callable[[], bool] = lambda: False) -> None:
  """Step the keeper only while parked: rejoins wait for the Galaxy hotspot to be down or have no phone on it, moving up
  waits for may_roam."""
  rejoin = roam = hotspot = False
  if parked():
    hotspot, roam = hotspot_up(), may_roam()
    rejoin = not hotspot or roam and hotspot_unused()
  if rejoin or roam:
    keeper.step(now, rejoin, roam, hotspot)
  else:
    keeper.close()
