"""networkd lease for the head unit's projection Wi-Fi.

networkd joins the car on ``aa0`` beside home Wi-Fi, or on ``wlan0`` in its place, and gives that link neither a default
route nor DNS, so the car's local network cannot take over Internet traffic. Everything the lease holds ends with its
connection to networkd: release, a crash or a restart all bring saved Wi-Fi back.
"""

from __future__ import annotations

import ipaddress
import json
import subprocess
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from openpilot.starpilot.system.networkd_client import NetworkdClient, heard, radio
from openpilot.starpilot.system.starport.bootstrap import WifiCredentials

DHCP_RESTARTS = 3
DEVICE_READY_TIMEOUT_S = 8.0
# The car sends its Wi-Fi details ~4 s after ignition, but a Honda's access point took ~55 s from ignition to appear
# (2026-09-30 drives). After a reported failed join that car stopped auto-launching projection until the driver tapped
# Android Auto, so wait for a slow access point rather than give up. The car's reported BSSID gets most of the time;
# the SSID-only retry covers head units that report the wrong radio.
JOIN_TIMEOUT_S = 120.0
BSSID_SHARE = 0.75
SECURITY_WPA3 = (32,)
DRIVE_JOIN_TIMEOUT_S = 20.0
DRIVE_SCAN_WAIT_S = 5.0
DRIVE_SCAN_EVERY_S = 45.0   # a forced scan takes the shared radio off the car's channel, so not on every check
AP_FRESH_S = 20.0           # a network not heard in the latest scan has been driven away from
FAILED_SKIP_S = 120.0       # a network that just refused a join is passed over for this long


class NetworkError(RuntimeError):
  pass


class DedicatedUnavailable(NetworkError):
  """The dedicated car interface cannot be used this session; projection falls back to wlan0."""


class JoinTimeout(NetworkError):
  """The car's network never came up in time."""


def static_address(endpoint_ip: str) -> str:
  """An unused address beside the dongle's own, for dongles whose DHCP server never answers."""
  try:
    address = ipaddress.ip_address(endpoint_ip)
  except ValueError:
    return ""
  if address.version != 4 or not address.is_private:
    return ""
  octets = str(address).split(".")
  octets[3] = "77" if octets[3] != "77" else "78"
  return ".".join(octets)


def interface_networks(run=subprocess.run) -> dict[str, list[ipaddress.IPv4Network]]:
  """The IPv4 subnets on each Wi-Fi and Ethernet interface."""
  try:
    rows = json.loads(run(["ip", "-j", "-4", "address", "show"], capture_output=True, timeout=5, check=True).stdout)
  except (OSError, ValueError, subprocess.SubprocessError) as error:
    raise NetworkError("Cannot read the comma's addresses") from error
  return {row["ifname"]: [ipaddress.IPv4Network(f"{entry['local']}/{entry['prefixlen']}", strict=False) for entry in row.get("addr_info", [])]
          for row in rows if row.get("ifname", "").startswith(("wlan", "eth", "usb", "aa"))}


class NetworkLease:
  def __init__(self, log: Callable[..., None], interface: str = "wlan0", dedicated: bool = False, client: NetworkdClient | None = None):
    """``dedicated``: the interface exists only for the car, so saved networks keep wlan0."""
    self.log = log
    self.interface = interface
    self.dedicated = dedicated
    self.local_ip = ""
    self.dhcp_patience = 0.0
    self.static_ip = ""
    self.endpoint_ip: Callable[[], str] = lambda: ""
    self._client = client or NetworkdClient()
    self._failed_at: dict[str, float] = {}
    self._scanned_at = -DRIVE_SCAN_EVERY_S

  def _request(self, *request) -> dict:
    try:
      return self._client.request(*request)
    except OSError as error:
      raise NetworkError(str(error)) from error

  def _state(self, wait: float = 0.0) -> dict:
    try:
      return self._client.state(wait)
    except OSError as error:
      raise NetworkError(str(error)) from error

  def _car(self, wait: float = 0.0) -> dict:
    """The car's Wi-Fi as networkd sees it, if it is still ours."""
    car = self._state(wait)["car"]
    return car if car is not None and car["iface"] == self.interface else {"open": False, "phase": "lost", "error": "networkd let go of it", "ip": ""}

  def prepare_device(self, cancelled: Callable[[], bool] = lambda: False) -> None:
    """Ahead of the join: have networkd take the interface. It then also scans for the car's access point."""
    if self._car()["open"]:
      return
    if not self.dedicated:
      self._request("hold", True)  # saved networks do not come back between attempts
    self._request("car", self.interface)
    deadline = time.monotonic() + DEVICE_READY_TIMEOUT_S
    while not (car := self._car(0.25))["open"]:
      if cancelled():
        raise NetworkError("cancelled")
      if time.monotonic() >= deadline:
        message = f"{self.interface} is not ready for Wi-Fi: {car['error'] or 'networkd did not take it'}"
        raise DedicatedUnavailable(message) if self.dedicated else NetworkError(message)

  def acquire(self, credentials: WifiCredentials, timeout: float = JOIN_TIMEOUT_S, cancelled: Callable[[], bool] = lambda: False,
              dhcp_patience: float = 0.0, endpoint_ip: Callable[[], str] = lambda: "", static_first: bool = False) -> str:
    """Join the projection network and return the comma's IPv4 address on it.

    The BSSID the car reports is tried first (fast, unambiguous); if that
    attempt fails, one retry matches the SSID alone in case the reported BSSID
    belongs to a different radio of the head unit.
    """
    self.dhcp_patience = dhcp_patience
    self.endpoint_ip = endpoint_ip
    self.static_ip = static_address(endpoint_ip()) if static_first else ""
    attempts = [credentials]
    if credentials.bssid:
      attempts.append(replace(credentials, bssid=""))
    last_error: NetworkError | None = None
    for index, attempt in enumerate(attempts):
      try:
        share = 1.0 if len(attempts) == 1 else (BSSID_SHARE if index == 0 else 1.0 - BSSID_SHARE)
        return self._acquire_once(attempt, timeout * share, cancelled)
      except DedicatedUnavailable:
        raise
      except NetworkError as error:
        last_error = error
        if cancelled() or index == len(attempts) - 1:
          raise
        self.log("wifi_retry_without_bssid", error=str(error))
    raise last_error or NetworkError("Could not join the projection network")

  def _acquire_once(self, credentials: WifiCredentials, timeout: float, cancelled: Callable[[], bool]) -> str:
    deadline = time.monotonic() + timeout
    restarts = 0
    while True:
      self.prepare_device(cancelled)
      self.log("wifi_joining", interface=self.interface, **{k: v for k, v in credentials.describe().items() if k != "key_length"},
               static_ip=self.static_ip)
      self._request("car_join", credentials.ssid, "" if credentials.open else credentials.key, credentials.bssid,
                    not credentials.open and credentials.security in SECURITY_WPA3, self.static_ip)
      if self._wait_joined(deadline, timeout, cancelled, restarts < DHCP_RESTARTS):
        break
      restarts += 1
      self.static_ip = static_address(self.endpoint_ip())
      self.log("wifi_dhcp_restart", interface=self.interface, patience_s=self.dhcp_patience, restarts=restarts, static_ip=self.static_ip)
    self.local_ip = self._car()["ip"]
    if not self.local_ip:
      raise NetworkError("Joined the projection network but received no IPv4 address")
    if self.dedicated:
      self._check_overlap()
    self.log("wifi_joined", interface=self.interface, local_ip=self.local_ip, **self._radio())
    return self.local_ip

  def _wait_joined(self, deadline: float, timeout: float, cancelled: Callable[[], bool], may_restart: bool) -> bool:
    """True once connected; False when DHCP sat unanswered past dhcp_patience and the join should start over."""
    dhcp_since = 0.0
    wait = 0.0
    while True:
      if cancelled():
        raise NetworkError("cancelled")
      car = self._car(wait)
      wait = 0.25
      if car["phase"] == "connected":
        return True
      if car["phase"] not in ("joining", "dhcp"):
        raise NetworkError(f"Could not join the projection network: {car['error'] or car['phase']}")
      now = time.monotonic()
      if now >= deadline:
        raise JoinTimeout(f"Timed out joining the projection network after {timeout:.0f} s")
      if car["phase"] != "dhcp":
        dhcp_since = 0.0
      elif may_restart and self.dhcp_patience > 0:
        dhcp_since = dhcp_since or now
        if now - dhcp_since >= self.dhcp_patience:
          return False

  def _radio(self) -> dict:
    """Channels at join time; a car and home Wi-Fi on different channels share the radio's airtime."""
    found = radio(self.interface)
    if self.dedicated and (freq := radio("wlan0").get("freq")):
      found["wlan0_freq"] = freq
    return found

  def _check_overlap(self) -> None:
    """The car's subnet must not also be reachable through home Wi-Fi, or replies to the head unit leave on wlan0."""
    networks = interface_networks()
    ours = networks.pop(self.interface, [])
    for other in (network for others in networks.values() for network in others):
      if any(network.overlaps(other) for network in ours):
        self.log("wifi_subnet_overlap", car=str(ours[0]), other=str(other))
        raise DedicatedUnavailable(f"The car's network {ours[0]} overlaps {other}")

  def hold_autoconnect(self) -> bool:
    """Stop wlan0 hunting for a network until release(restore=True). True when held."""
    if self._state()["connected"] and self._carrier():
      return False  # connected again; nothing to hold
    return self._request("hold", True)["held"]

  def _carrier(self) -> bool:
    try:
      return Path(f"/sys/class/net/{self.interface}/carrier").read_text().strip() == "1"
    except OSError:
      return True

  def drive_join(self, allowed: Callable[[str], bool], before: Callable[[], bool] = lambda: True,
                 after: Callable[[], None] = lambda: None, timeout: float = DRIVE_JOIN_TIMEOUT_S,
                 cancelled: Callable[[], bool] = lambda: False) -> str:
    """Join the best allowed saved network in range by hand while auto-join stays paused.

    Returns "connected" (already on a network), "none" (nothing to join), "joined" or "failed".
    """
    def idle() -> bool:
      state = self._state()
      return not cancelled() and state["ready"] and not state["connected"] and not state["ssid"] and not state["hotspot"]

    if cancelled():
      return "none"
    if self._state()["connected"]:
      return "connected" if self._carrier() else "none"
    if not idle():
      return "none"
    self._scan(cancelled)
    if not idle():
      return "none"
    now = time.monotonic()
    self._failed_at = {uuid: at for uuid, at in self._failed_at.items() if now - at < FAILED_SKIP_S}
    signals = self._heard()
    candidates = [(row["priority"], signals[row["ssid"]], row["uuid"], row["ssid"]) for row in self._state()["profiles"]
                  if row["autoconnect"] and allowed(row["uuid"]) and row["ssid"] in signals and row["uuid"] not in self._failed_at]
    if not candidates:
      return "none"
    _, _, uuid, ssid = max(candidates)
    if not before():
      after()
      return "none"
    try:
      if not idle():
        return "none"
      state = self._request("activate", ssid)
      deadline = time.monotonic() + timeout
      while time.monotonic() < deadline:
        if state["connected"] and state["ssid"] == ssid:
          return "joined"
        if state["ssid"] != ssid:
          break  # refused, or stopped because the car link stalled
        state = self._state(0.25)
      else:
        self._request("cancel")
    except NetworkError as error:
      self.log("wifi_drive_join_failed", error=str(error))
    finally:
      after()
    self._failed_at[uuid] = time.monotonic()
    return "failed"

  def _scan(self, cancelled: Callable[[], bool] = lambda: False) -> None:
    """Scan while auto-join is paused and wait briefly for the result."""
    if cancelled() or time.monotonic() - self._scanned_at < DRIVE_SCAN_EVERY_S:
      return
    self._scanned_at = time.monotonic()
    before = self._state()["scanned"]
    self._request("scan")
    try:
      self._client.wait(lambda state: state["scanned"] > before, DRIVE_SCAN_WAIT_S, cancelled)
    except OSError as error:
      raise NetworkError(str(error)) from error

  def _heard(self) -> dict[str, int]:
    """Strongest signal per network name among access points heard in the latest scan."""
    state, now = self._state(), time.monotonic()
    since = now - AP_FRESH_S
    if 0 <= now - state["scanned"] <= DRIVE_SCAN_EVERY_S + DRIVE_SCAN_WAIT_S + 5:
      since = min(since, state["scanned"] - 5)  # between forced scans, what the last one heard still counts
    return heard(state, since)

  def signal(self) -> int | None:
    """Signal strength (0-100) of the joined network."""
    return radio(self.interface).get("signal")

  def still_connected(self) -> bool:
    return self._car()["phase"] == "connected"

  def release(self, restore: bool = True) -> None:
    """Leave the car's network. Safe to call repeatedly.

    ``restore=False`` is for a retry: saved Wi-Fi stays off a shared interface until the session finally stops.
    """
    self.local_ip = ""
    try:
      if self._client.connected:
        self._client.request("car_end" if restore else "car_leave")
    except OSError as error:
      self.log("wifi_release_failed", error=str(error))
    finally:
      if restore:
        self._client.close()
