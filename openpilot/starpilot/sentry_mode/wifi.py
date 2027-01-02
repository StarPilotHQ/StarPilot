"""Saved Wi-Fi networks where parked Sentry stays off, read from networkd."""

from collections.abc import Collection
import threading
import time

from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.system.networkd_client import NetworkdClient

CHECK_SECONDS = 5.0
LEFT_SECONDS = 60.0  # A shorter drop in the connection does not turn Sentry back on.
SAVED_SECONDS = 3.0


def connected_network(state: dict) -> str | None:
  if not state["connected"] or state["hotspot"]:
    return None
  return next((row["uuid"] for row in state["profiles"] if row["ssid"] == state["ssid"]), None)


class SavedNetworks:
  """Names of the saved networks by ID; empty while networkd is unavailable."""
  def __init__(self, client=None, clock=time.monotonic):
    self.client, self.clock = client or NetworkdClient(), clock
    self.read_at: float | None = None
    self.names: dict[str, str] = {}

  def __call__(self) -> dict[str, str]:
    now = self.clock()
    if self.read_at is None or now - self.read_at > SAVED_SECONDS:
      try:
        rows = self.client.state()["profiles"]
        self.names = {row["uuid"]: row["ssid"] for row in sorted(rows, key=lambda row: row["ssid"].lower())}
      except (OSError, ValueError, KeyError, TypeError):
        self.names = {}
      self.read_at = self.clock()  # a slow failure must not be retried at once
    return self.names


class QuietWifi:
  """Whether the comma is on a chosen network. Anything unknown counts as away, so Sentry stays on."""
  def __init__(self, client=None, clock=time.monotonic):
    self.client, self.clock = client or NetworkdClient(), clock
    self.networks: frozenset[str] = frozenset()
    self.seen: tuple[str, float] | None = None
    self.stop = threading.Event()
    self.worker: threading.Thread | None = None
    self.failed = False

  def __call__(self, networks: Collection[str]) -> bool:
    self.networks = frozenset(networks)
    if not self.networks:
      return False
    # networkd can take seconds to answer, which would disarm the 10 Hz motion loop.
    if self.worker is None or not self.worker.is_alive():
      self.worker = threading.Thread(target=self._run, name="sentry-wifi", daemon=True)
      self.worker.start()
    seen = self.seen
    return seen is not None and seen[0] in self.networks and 0 <= self.clock() - seen[1] < LEFT_SECONDS

  def check(self) -> None:
    try:
      network = connected_network(self.client.state())
      self.failed = False
    except (OSError, ValueError, KeyError, TypeError):
      if not self.failed:
        cloudlog.exception("Sentry cannot read the Wi-Fi network")
      self.failed = True
      return
    if network in self.networks:
      self.seen = network, self.clock()

  def _run(self) -> None:
    while self.networks and not self.stop.is_set():
      self.check()
      self.stop.wait(CHECK_SECONDS)
    self.client.close()

  def close(self) -> None:
    self.stop.set()
    if self.worker is not None:
      self.worker.join(timeout=1)
