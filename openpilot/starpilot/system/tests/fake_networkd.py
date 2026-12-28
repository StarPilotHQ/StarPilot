"""networkd as its StarPilot clients see it."""
import time
from typing import Any

KEYS = {"autoconnect": "autoconnect", "autoconnect-priority": "priority", "route-metric": "metric", "metered": "metered"}


def profile(ssid, uuid, priority=0, autoconnect=True, metric=-1, metered=0):
  return {"ssid": ssid, "uuid": uuid, "autoconnect": autoconnect, "priority": priority, "metered": metered, "metric": metric, "used": 0}


class FakeNetworkd:
  def __init__(self, *profiles, clock=time.monotonic, tick=lambda seconds: None, **state):
    self.clock, self.tick = clock, tick  # tick: a wait for a state takes that long
    self.calls, self.connected, self.refuse, self.stuck, self.down = [], False, set(), False, False
    self.joins = [["connected"]]  # the phases each car join goes through; the last one stays
    self.phases, self.car_ip = [], "192.168.180.183"
    self.in_range: dict[str, int] = {}
    self.now: dict[str, Any] = {"ssid": None, "connected": False, "hotspot": False, "details": True, "ready": True, "held": False, "car": None,
                "profiles": list(profiles), "heard": [], "scanned": 0.0} | state

  def names(self):
    return [call[0] for call in self.calls]

  def hear(self, ages=None, **levels):
    self.in_range = levels
    self.now["heard"] = [[ssid, dbm, "[WPA2-PSK-CCMP][ESS]", self.clock() - (ages or {}).get(ssid, 0)] for ssid, dbm in levels.items()]

  def request(self, name, *args):
    if self.down:
      raise OSError("networkd is not running")
    self.connected = True
    self.calls.append((name, *args))
    getattr(self, f"on_{name}", lambda *args: None)(*args)
    return self.state()

  def state(self, wait=0.0):
    if self.down:
      raise OSError("networkd is not running")
    self.connected = True
    if wait:
      self.tick(wait)
    if self.phases:
      phase = self.phases.pop(0) if len(self.phases) > 1 else self.phases[0]
      self.now["car"] = {**self.now["car"], "phase": phase, "ip": self.car_ip if phase == "connected" else "", "error": "no" if phase == "failed" else ""}
    return self.now

  def wait(self, done, timeout, cancelled=lambda: False):
    if done(self.state()):
      return True
    if not cancelled():
      self.tick(timeout)
    return False

  def close(self):
    self.connected, self.phases = False, []
    self.now.update(car=None, held=False)

  def on_scan(self):
    self.now["scanned"] = self.clock() + 0.001
    self.hear(**self.in_range)

  def on_activate(self, ssid):
    self.now.update(ssid=None if ssid in self.refuse else ssid, connected=ssid not in self.refuse and not self.stuck)

  def on_connect(self, ssid, password, hidden):
    self.on_activate(ssid)

  def on_cancel(self):
    self.now.update(ssid=None, connected=False)

  def on_forget(self, ssid):
    self.now["profiles"] = [row for row in self.now["profiles"] if row["ssid"] != ssid]

  def on_profile(self, uuid, changes):
    for row in self.now["profiles"]:
      if row["uuid"] == uuid:
        row.update({KEYS[key]: value for key, value in changes.items()})

  def on_hold(self, on):
    self.now["held"] = on

  def on_car(self, iface):
    self.now["car"] = {"iface": iface, "phase": "ready", "open": True, "error": "", "ip": ""}

  def on_car_join(self, *args):
    self.phases = list(self.joins.pop(0) if len(self.joins) > 1 else self.joins[0])

  def on_car_leave(self):
    self.phases = []
    if self.now["car"] is not None:
      self.now["car"].update(phase="ready", ip="")

  def on_car_end(self):
    self.phases = []
    self.now["car"] = None
