import os
from typing import cast

import pytest

from openpilot.starpilot.system import home_wifi
from openpilot.starpilot.system.home_wifi import HomeWifiKeeper, candidate, choose, tend
from openpilot.starpilot.system.starport import network

DEVICE = "/dev/wlan0"


def profile(ssid, timestamp=0, **connection):
  settings = {"connection": {"type": ("s", "802-11-wireless"), "id": ("s", f"openpilot connection {ssid}"), "timestamp": ("t", timestamp)},
              "802-11-wireless": {"ssid": ("ay", ssid.encode()), "mode": ("s", "infrastructure")}}
  for key, value in connection.items():
    settings["connection"][key.replace("_", "-")] = value
  return settings


class FakeLease:
  """NetworkManager as the keeper sees it: one Wi-Fi device, saved profiles, and access points with ages in seconds."""

  def __init__(self, world):
    self.world, self.router = world, None

  def _wifi_devices(self):
    if self.world.failing:
      raise network.NetworkError("NetworkManager did not answer")
    return [(DEVICE, "wlan0")]

  def _get(self, path, interface, name):
    world = self.world
    if path == DEVICE:
      return {"State": world.state, "Autoconnect": world.autoconnect, "ActiveConnection": "/active/1" if world.current else "/",
              "LastScan": -1 if world.scanned_at is None else int(world.scanned_at * 1000)}[name]
    if path == "/active/1":
      return {"Connection": world.current}[name]
    ssid, seen = world.access_points[path]
    return {"Ssid": ssid.encode(), "LastSeen": int(seen)}[name]

  def _call(self, path, interface, member, signature=None, body: tuple = (), timeout=10.0):
    world = self.world
    world.calls.append(member)
    if member == "RequestScan":
      world.scanned_at = world.clock + 3  # results land before the keeper looks again
      world.access_points = {f"/ap/{index}": (ssid, world.scanned_at) for index, ssid in enumerate(world.in_range)}
      return ()
    if member == "ListConnections":
      return (list(world.profiles),)
    if member == "GetSettings":
      return (world.profiles[path],)
    if member == "GetAllAccessPoints":
      return (list(world.access_points),)
    if member == "ActivateConnection":
      world.activated.append(body[0])
      world.current = body[0]
      return ("/active/1",)
    raise AssertionError(member)


class World:
  def __init__(self, in_range=("RayNetOutside",)):
    self.clock = 1000.0
    self.state, self.autoconnect = network.DEVICE_STATE_DISCONNECTED, True
    self.scanned_at = None
    self.failing = False
    self.current = ""
    self.in_range = list(in_range)
    self.access_points = {}
    self.profiles = {"/settings/1": profile("RayNetOutside", 50), "/settings/2": profile("Fantasia-5G", 40)}
    self.calls, self.activated, self.events = [], [], []
    self.keeper = HomeWifiKeeper(lambda event, **fields: self.events.append(event), lease=lambda log, interface: cast("network.NetworkLease", FakeLease(self)),
                                 boottime=lambda: self.clock)

  def run(self, seconds, rejoin=True, roam=False):
    for _ in range(int(seconds)):
      self.clock += 1
      self.keeper.step(self.clock, rejoin, roam)


def test_candidate_takes_only_saved_networks_networkmanager_would_join():
  assert candidate(profile("Home", 7), "wlan0") == (0, 7, b"Home")
  assert candidate(profile("Home", 7, autoconnect_priority=("i", 3)), "wlan0") == (3, 7, b"Home")
  assert candidate(profile("Home", autoconnect=("b", False)), "wlan0") is None
  assert candidate(profile("Home", id=("s", network.CONNECTION_ID)), "wlan0") is None  # the car's projection network
  assert candidate(profile("Home", interface_name=("s", "aa0")), "wlan0") is None
  assert candidate(profile("Home", interface_name=("s", "wlan0")), "wlan0") == (0, 0, b"Home")
  hotspot = profile("weedle")
  hotspot["802-11-wireless"]["mode"] = ("s", "ap")
  assert candidate(hotspot, "wlan0") is None
  assert candidate({"connection": {"type": ("s", "gsm")}}, "wlan0") is None


def test_choose_prefers_the_best_ranked_then_most_recently_used_network_in_range():
  saved = [(0, 40, b"A", "/a"), (0, 50, b"B", "/b"), (0, 60, b"C", "/c"), (2, 10, b"D", "/d")]
  assert choose(saved, {b"A", b"B"}) == "/b"
  assert choose(saved, {b"A", b"B", b"D"}) == "/d"
  assert choose(saved, {b"Other"}) == ""


def ranked_world(in_range):
  world = World(in_range=in_range)
  world.profiles = {"/settings/home": profile("Home", 10, autoconnect_priority=("i", 3)),
                    "/settings/phone": profile("Phone", 90, autoconnect_priority=("i", 2))}
  world.state, world.current = network.DEVICE_STATE_ACTIVATED, "/settings/phone"
  return world


def test_moves_up_from_the_phone_hotspot_once_home_wifi_is_heard():
  world = ranked_world(in_range=("Phone",))
  world.run(600, roam=True)
  assert world.activated == [] and 3 <= world.calls.count("RequestScan") <= 6  # 120 s apart, then further
  world.in_range = ["Phone", "Home"]
  world.run(1000, roam=True)
  assert world.activated == ["/settings/home"] and world.events == ["home_wifi_roam"]
  calls = len(world.calls)
  world.run(600, roam=True)
  assert world.activated == ["/settings/home"] and "RequestScan" not in world.calls[calls:]  # on the top network: no scans


def test_does_not_move_up_unless_allowed_or_while_starport_holds_wlan0():
  world = ranked_world(in_range=("Phone", "Home"))
  world.run(600)
  assert world.calls == []
  world.autoconnect = False
  world.run(600, roam=True)
  assert world.calls == [] and world.activated == []


def test_moves_through_the_given_joiner_by_uuid():
  world, moved = ranked_world(in_range=("Phone", "Home")), []
  world.profiles["/settings/home"]["connection"]["uuid"] = ("s", "home-uuid")
  world.keeper._move = moved.append
  world.run(30, roam=True)
  assert moved == ["home-uuid"] and world.activated == [] and world.events == ["home_wifi_roam"]


def test_a_move_that_does_not_hold_is_not_retried_right_away():
  world = ranked_world(in_range=("Phone", "Home"))
  world.run(30, roam=True)
  assert world.activated == ["/settings/home"]
  world.current = "/settings/phone"  # Home refused; NetworkManager went back to the phone
  world.run(home_wifi.ROAM_SKIP_S - 60, roam=True)
  assert world.activated == ["/settings/home"]
  world.run(300, roam=True)
  assert world.activated == ["/settings/home", "/settings/home"]


def test_rejoins_a_saved_network_networkmanager_left_alone():
  world = World()
  world.run(home_wifi.GRACE_S - 1)
  assert world.calls == []  # NetworkManager's own autoconnect goes first
  world.run(60)
  assert world.activated == ["/settings/1"] and world.events == ["home_wifi_rejoin"]
  assert world.calls.count("RequestScan") == 1


def test_a_join_that_does_not_hold_is_retried_with_a_growing_gap():
  world = World()
  world.run(3600)
  assert 6 <= len(world.activated) <= 10  # 60, 120, 240, 480 s, then every 600 s: not one per check
  world.state = network.DEVICE_STATE_ACTIVATED
  world.run(60)
  world.state, before = network.DEVICE_STATE_DISCONNECTED, len(world.activated)
  world.run(110)
  assert len(world.activated) == before + 1  # connected once, so the gap starts over


def test_keeps_out_while_autoconnect_is_paused_or_a_join_is_under_way():
  for change in ({"autoconnect": False}, {"state": network.DEVICE_STATE_PREPARE}, {"state": network.DEVICE_STATE_ACTIVATED}):
    world = World()
    for name, value in change.items():
      setattr(world, name, value)
    world.run(600)
    assert world.calls == [] and world.activated == []


def test_scans_less_often_away_from_every_saved_network():
  world = World(in_range=("CoffeeShop",))
  world.run(3600)
  assert world.activated == []
  assert 10 <= world.calls.count("RequestScan") <= 16  # 60 s apart at first, 300 s once nothing turns up
  world.in_range = ["Fantasia-5G"]
  world.run(400)
  assert world.activated == ["/settings/2"]


def test_a_dbus_failure_is_logged_once_and_checked_again():
  world = World()

  def broken(log, interface):
    raise FileNotFoundError("no system bus")
  world.keeper._lease = broken
  world.run(300)
  assert world.events == ["home_wifi_check_failed"]
  world.keeper._lease = lambda log, interface: cast("network.NetworkLease", FakeLease(world))
  world.run(120)
  assert world.activated == ["/settings/1"]


def test_holds_one_connection_and_replaces_it_only_after_an_error():
  world, opened = World(), []

  def lease(log, interface):
    opened.append(1)
    return FakeLease(world)
  world.keeper._lease = lease
  world.run(3600)
  assert len(opened) == 1  # 2026-11-20: one per check ran the daemon out of file descriptors in 4.2 h
  world.failing = True
  world.run(60)
  world.failing = False
  world.run(60)
  assert len(opened) >= 2 and world.events.count("home_wifi_check_failed") == 1


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs Linux /proc")
def test_closing_a_router_leaves_no_descriptor_behind():
  import socket
  from jeepney.io.threading import DBusConnection, DBusRouter

  def cycle():
    ours, theirs = socket.socketpair()
    router = DBusRouter(DBusConnection(ours))
    home_wifi.close_router(router)
    theirs.close()

  cycle()  # anything allocated once is counted in the baseline
  before = len(os.listdir("/proc/self/fd"))
  for _ in range(50):
    cycle()
  assert len(os.listdir("/proc/self/fd")) == before


def test_keeps_home_wifi_only_while_parked_with_the_hotspot_down(monkeypatch):
  steps, closed = [], []
  keeper = HomeWifiKeeper(lambda *args, **kwargs: None)
  monkeypatch.setattr(keeper, "step", lambda now, rejoin, roam, hotspot: steps.append((now, rejoin, roam, hotspot)))
  monkeypatch.setattr(keeper, "close", lambda: closed.append(True))
  tend(keeper, 1.0, parked=lambda: False, hotspot_up=lambda: False, may_roam=lambda: True)
  tend(keeper, 2.0, parked=lambda: True, hotspot_up=lambda: True)
  tend(keeper, 3.0, parked=lambda: True, hotspot_up=lambda: False)
  tend(keeper, 4.0, parked=lambda: True, hotspot_up=lambda: True, may_roam=lambda: True)
  tend(keeper, 5.0, parked=lambda: True, hotspot_up=lambda: True, may_roam=lambda: True, hotspot_unused=lambda: True)
  tend(keeper, 6.0, parked=lambda: True, hotspot_up=lambda: True, may_roam=lambda: False, hotspot_unused=lambda: True)
  tend(keeper, 7.0, parked=lambda: False, hotspot_up=lambda: True, may_roam=lambda: True, hotspot_unused=lambda: True)
  assert steps == [(3.0, True, False, False), (4.0, False, True, True), (5.0, True, True, True)] and len(closed) == 4


def test_rejoins_past_an_unused_hotspot_by_standing_it_down():
  world, joined, unused = World(), [], False
  world.profiles["/settings/1"]["connection"]["uuid"] = ("s", "home-uuid")
  world.keeper._rejoin = joined.append

  def run(seconds):
    for _ in range(seconds):
      world.clock += 1
      tend(world.keeper, world.clock, lambda: True, lambda: True, lambda: True, lambda: unused)
  run(6 * 3600)
  assert joined == [] and world.activated == [] and "RequestScan" not in world.calls  # a phone is on it
  unused = True
  run(90)
  assert joined == ["home-uuid"] and world.activated == [] and world.events == ["home_wifi_rejoin"]
  world.in_range = []
  run(3600)
  assert len(joined) <= 2  # nothing saved in range: the hotspot is left alone
