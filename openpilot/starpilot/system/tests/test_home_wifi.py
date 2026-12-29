"""A parked comma moves up to a better-ranked saved network."""
from typing import Any

from openpilot.starpilot.galaxy import network_prefs
from openpilot.starpilot.galaxy.network_prefs import SavedWifi
from openpilot.starpilot.system.home_wifi import CHECK_S, ROAM_GAP_MAX_S, ROAM_GAP_S, ROAM_SKIP_S, HomeWifiKeeper, tend
from openpilot.starpilot.system.tests.fake_networkd import FakeNetworkd, profile

HOME, PHONE = (f"{digit * 8}-{digit * 4}-{digit * 4}-{digit * 4}-{digit * 12}" for digit in "ab")


class World:
  def __init__(self, monkeypatch, joins=True, **home):
    self.now, self.logged, self.moves, self.joins = 1000.0, [], [], joins
    monkeypatch.setattr(network_prefs.time, "monotonic", lambda: self.now)
    monkeypatch.setattr(network_prefs, "radio", lambda interface: {})
    self.networkd: Any = FakeNetworkd(profile("Home", HOME, **{"priority": 2, **home}), profile("Phone", PHONE, priority=1), clock=lambda: self.now,
                                      ssid="Phone", connected=True)
    self.keeper = HomeWifiKeeper(lambda name, **fields: self.logged.append(name), self.move, SavedWifi(self.networkd))

  def move(self, uuid):
    self.moves.append(self.now)
    if self.joins:
      self.networkd.now["ssid"] = "Home"

  def run(self, seconds):
    end = self.now + seconds
    while self.now < end:
      self.keeper.step(self.now)
      self.now += 5


def test_moves_up_once_the_better_network_is_heard(monkeypatch):
  world = World(monkeypatch)
  world.networkd.hear(Phone=-50)
  world.run(ROAM_GAP_S * 3)
  assert world.moves == [] and world.networkd.names().count("scan") == 2  # the gap grows while it stays away
  world.networkd.hear(Phone=-50, Home=-60)
  world.run(ROAM_GAP_MAX_S)
  assert len(world.moves) == 1 and world.logged == ["home_wifi_roam"]


def test_stays_on_the_best_network_without_scanning(monkeypatch):
  world = World(monkeypatch)
  world.networkd.now["ssid"] = "Home"
  world.networkd.hear(Phone=-40, Home=-70)
  world.run(ROAM_GAP_MAX_S)
  assert world.moves == [] and world.networkd.calls == []


def test_leaves_networks_without_auto_join_and_a_held_or_idle_radio_alone(monkeypatch):
  for world in (World(monkeypatch, autoconnect=False), World(monkeypatch), World(monkeypatch)):
    world.networkd.hear(Phone=-50, Home=-50)
    if world.networkd.now["profiles"][0]["autoconnect"]:
      world.networkd.now.update(held=True)
    world.run(ROAM_GAP_S * 2)
    assert world.moves == [] and world.networkd.calls == []
  world.networkd.now.update(held=False, ssid=None, connected=False)
  world.run(ROAM_GAP_S * 2)
  assert world.moves == []


def test_a_network_that_does_not_hold_is_passed_over_longer_each_time(monkeypatch):
  world = World(monkeypatch, joins=False)
  world.networkd.hear(Phone=-50, Home=-50)
  world.run(ROAM_SKIP_S * 4)
  assert len(world.moves) == 3
  gaps = [later - earlier for earlier, later in zip(world.moves, world.moves[1:], strict=False)]
  assert gaps[0] >= ROAM_SKIP_S and gaps == sorted(gaps)


def test_a_missing_networkd_is_logged_once(monkeypatch):
  world = World(monkeypatch)
  world.networkd.down = True
  world.run(CHECK_S * 5)
  assert world.logged == ["home_wifi_check_failed"]
  world.networkd.down = False
  world.networkd.hear(Phone=-50, Home=-50)
  world.run(CHECK_S * 2)
  assert len(world.moves) == 1


def test_only_steps_while_parked_with_the_radio_free():
  calls = []
  keeper: Any = type("Keeper", (), {"step": lambda self, now: calls.append(now), "close": lambda self: calls.append("close")})()
  tend(keeper, 5.0, parked=lambda: True, may_roam=lambda: True)
  tend(keeper, 6.0, parked=lambda: True, may_roam=lambda: False)
  tend(keeper, 7.0, parked=lambda: False, may_roam=lambda: True)
  assert calls == [5.0, "close", "close"]
