"""Move a parked comma up to a better-ranked saved Wi-Fi network once it is heard.

networkd rejoins saved networks by itself, but stays on the one it has.
"""

from __future__ import annotations

from collections.abc import Callable

from openpilot.starpilot.galaxy.network_prefs import SavedWifi

CHECK_S = 30.0        # how often the saved networks are read
SCAN_S = 8.0          # a scan's results are read this long after it was asked for
ROAM_GAP_S = 120.0    # between scans for a better-ranked network, doubling up to ROAM_GAP_MAX_S while none is heard
ROAM_GAP_MAX_S = 900.0
ROAM_SKIP_S = 900.0   # a network moved to that did not hold is passed over for this long, doubling up to ROAM_SKIP_MAX_S
ROAM_SKIP_MAX_S = 14400.0


class HomeWifiKeeper:
  def __init__(self, log: Callable[..., None], move: Callable[[str], None], wifi: SavedWifi | None = None):
    self.log = log
    self._move = move  # joins a saved network by UUID off this thread, standing the hotspot down first when set to
    self._wifi = wifi or SavedWifi()
    self._check_at = 0.0
    self._last_error = ""
    self._roam_at = 0.0
    self._roam_gap = ROAM_GAP_S
    self._scanning = False
    self._tried: dict[str, tuple[float, float]] = {}  # UUID: (retry at, next skip)

  def step(self, now: float) -> None:
    if now < self._check_at:
      return
    self._check_at = now + CHECK_S
    try:
      self._step(now)
      self._last_error = ""
    except OSError as error:
      self.close()
      self._scanning = False
      if str(error) != self._last_error:
        self._last_error = str(error)
        self.log("home_wifi_check_failed", error=str(error))

  def close(self) -> None:
    self._wifi.close()

  def _better(self, now: float) -> list[dict]:
    rows = self._wifi.saved()
    current = next((row for row in rows if row["connected"]), None)
    if current is None or self._wifi.held():
      return []
    self._tried.pop(current["uuid"], None)
    return [row for row in rows if row["autoJoin"] and row["priority"] > current["priority"] and now >= self._tried.get(row["uuid"], (0.0, 0.0))[0]]

  def _step(self, now: float) -> None:
    if now < self._roam_at:
      return
    if not self._better(now):
      self._scanning, self._roam_gap, self._roam_at = False, ROAM_GAP_S, now + ROAM_GAP_S
      return
    if not self._scanning:
      self._wifi.scan(wait=0)
      self._scanning, self._check_at = True, now + SCAN_S
      return
    self._scanning = False
    target = next((row for row in self._better(now) if row["heard"]), None)
    if target is None:
      self._roam_at = now + self._roam_gap
      self._roam_gap = min(self._roam_gap * 2, ROAM_GAP_MAX_S)
      return
    self._move(target["uuid"])
    self.log("home_wifi_roam")
    skip = self._tried.get(target["uuid"], (0.0, ROAM_SKIP_S))[1]
    self._tried[target["uuid"]] = (now + skip, min(skip * 2, ROAM_SKIP_MAX_S))
    self._roam_gap, self._roam_at = ROAM_GAP_S, now + ROAM_GAP_S


def tend(keeper: HomeWifiKeeper, now: float, parked: Callable[[], bool], may_roam: Callable[[], bool]) -> None:
  """Step the keeper only while parked and Android Auto leaves the radio alone."""
  if parked() and may_roam():
    keeper.step(now)
  else:
    keeper.close()
