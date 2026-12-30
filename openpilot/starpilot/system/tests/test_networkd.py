"""StarPilot's side of networkd: holds, the car's Wi-Fi and saved network settings, against a fake wpa_supplicant."""
import json
import os
import re
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

from openpilot.starpilot.system.networkd_client import NetworkdClient, NetworkdError
from openpilot.system import networkd as nd

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="macOS has no SOCK_SEQPACKET unix sockets")

CAR = "aa:bb:cc:dd:ee:ff"


class Radio:
  """wpa_supplicant for all interfaces"""
  def __init__(self):
    self.air = {"home": "00:00:00:00:00:01", "phone": "00:00:00:00:00:02"}
    self.wrong_key: set[str] = set()
    self.commands: list[tuple[str, str]] = []
    self.nets: dict[str, dict[int, dict]] = {"wlan0": {}, "aa0": {}}
    self.on: dict[str, int | None] = {}
    self.stopped = False

  def sent(self, iface, start):
    return [cmd for i, cmd in self.commands if i == iface and cmd.startswith(start)]

  def reachable(self, net):
    """It is enabled, in range and accepts the password."""
    ssid = bytes.fromhex(net["ssid"]).decode()
    return net["enabled"] and self.air.get(ssid, "") == net.get("bssid", self.air.get(ssid)) and ssid not in self.wrong_key

  def handle(self, ctrl, iface, cmd):
    self.commands.append((iface, cmd))
    nets = self.nets.get(iface, {})
    name, _, rest = cmd.partition(" ")
    if name == "ADD_NETWORK":
      nid = next(i for i in range(100) if i not in nets)
      nets[nid] = {"enabled": False, "priority": "0"}
      return str(nid)
    if name == "SET_NETWORK":
      nid, key, value = rest.split(" ", 2)
      nets[int(nid)][key] = value
    elif name in ("ENABLE_NETWORK", "DISABLE_NETWORK"):
      for nid in nets if rest == "all" else [int(rest)]:
        nets[nid]["enabled"] = name == "ENABLE_NETWORK"
        if nets[nid]["enabled"] and self.on.get(iface) is None and self.reachable(nets[nid]):
          self.on[iface] = nid  # with a fresh scan it does not wait for the others
    elif name == "SELECT_NETWORK":
      for nid, net in nets.items():
        net["enabled"] = nid == int(rest)
        if net["enabled"] and bytes.fromhex(net["ssid"]).decode() in self.wrong_key:
          ctrl.unread.append(f'CTRL-EVENT-SSID-TEMP-DISABLED id={nid} ssid="x" auth_failures=1 duration=10 reason=WRONG_KEY')
    elif name == "REMOVE_NETWORK":
      nets.pop(int(rest), None)
    elif name == "STATUS":
      return self.status(iface, nets)
    elif name == "SCAN":
      ctrl.unread.append("CTRL-EVENT-SCAN-RESULTS ")
    elif cmd == "BSS RANGE=ALL MASK=0x1":
      return "\n".join(f"id={i}" for i in range(len(self.air)))
    elif cmd.startswith("BSS RANGE="):
      first, last = map(int, re.findall(r"RANGE=(\d+)-(\d+)", cmd)[0])
      age = "age=3\n" if cmd.endswith("0x1c81") else ""
      return "\n".join(f"id={i}\nlevel=-50\n{age}flags=[WPA2-PSK-CCMP][ESS]\nssid={ssid}" for i, ssid in list(enumerate(self.air))[first:last + 1])
    elif name == "BSS":
      return "id=0" if rest in self.air.values() else ""
    return "OK"

  def status(self, iface, nets):
    if (on := self.on.get(iface)) not in nets or not self.reachable(nets[on]):
      ready = [nid for nid, net in nets.items() if self.reachable(net)]
      self.on[iface] = max(ready, key=lambda nid: int(nets[nid]["priority"]), default=None)
    if (on := self.on[iface]) is None:
      return "wpa_state=SCANNING"
    return f"id={on}\nssid={bytes.fromhex(nets[on]['ssid']).decode()}\nwpa_state=COMPLETED\nid_str={nets[on].get('id_str', '').strip(chr(34))}"


class FakeDhcp:
  answers = True

  def __init__(self, iface, ip, metric=0, local=False):
    self.iface, self.metric, self.local, self.bound = iface, metric, local, ""
    self.sock, self.peer = socket.socketpair()
    self.next_send, self.expires = 0.0, float("inf")
    self.opts = {6: socket.inet_aton("172.20.10.1")}

  def step(self):
    if self.answers:
      self.bound = "192.168.180.183" if self.local else "10.0.0.5"
    self.next_send = time.monotonic() + 1

  def set_metric(self, metric):
    self.metric = metric


class World:
  def __init__(self, tmp_path, monkeypatch):
    self.radio = radio = Radio()
    self.ran: list[tuple[str, ...]] = []
    self.stop = False
    self.interfaces = [(1, "lo"), (5, "wlan0")]
    self.keyfiles = tmp_path / "keyfiles"
    sys_net = tmp_path / "net"
    for path in (self.keyfiles, sys_net / "wlan0", sys_net / "aa0"):
      path.mkdir(parents=True)
    (sys_net / "wlan0/flags").write_text("0x1003")

    class Ctrl(nd.WpaCtrl):
      def __init__(self, path=nd.CTRL_PATH, attach=True):
        self.unread = []
        self.iface = os.path.basename(path)
        self.sock, self.peer = socket.socketpair()

      def request(self, cmd):
        if radio.stopped:
          self.sock.close()
          raise OSError("wpa_supplicant is gone")
        return radio.handle(self, self.iface, cmd)

    real_exists, real_select = os.path.exists, nd.select.select
    monkeypatch.setattr(nd, "WpaCtrl", Ctrl)
    monkeypatch.setattr(nd, "Dhcp", FakeDhcp)
    monkeypatch.setattr(nd, "RUN", tmp_path)
    monkeypatch.setattr(nd, "SOCKET", tmp_path / "socket")
    monkeypatch.setattr(nd, "CTRL_GLOBAL", tmp_path / "global")
    monkeypatch.setattr(nd, "RESOLV_CONF", tmp_path / "resolv.conf")
    monkeypatch.setattr(nd, "GALAXY_HOTSPOT", tmp_path / "galaxy0")
    monkeypatch.setattr(nd, "KEYFILE_DIR", str(self.keyfiles))
    monkeypatch.setattr(nd, "Path", lambda path: Path(str(path).replace("/sys/class/net", str(sys_net))))
    monkeypatch.setattr(nd, "set_dns", lambda *args: None)
    monkeypatch.setattr(nd, "run", self.run)
    monkeypatch.setattr(nd.shutil, "chown", lambda *args: None)
    monkeypatch.setattr(nd.os.path, "exists", lambda path: real_exists(str(path).replace("/sys/class/net", str(sys_net))))
    monkeypatch.setattr(nd.socket, "if_nameindex", lambda: self.interfaces)
    monkeypatch.setattr(nd.select, "select", lambda r, w, x, timeout: real_select(r, w, x, min(timeout, 0.01)))
    monkeypatch.setattr(nd, "CAR_LOST_TIMEOUT", 0.2)
    monkeypatch.setattr(nd, "CAR_BSSID_TIMEOUT", 0.2)

  def run(self, *cmd, may_fail=False):
    self.ran.append(cmd)
    if cmd[0] == "wpa_supplicant":
      self.radio.stopped = False
      self.radio.nets = {"wlan0": {}, "aa0": {}}
    return True

  def save(self, ssid, used, **connection):
    cp = nd.new_keyfile(ssid, "password", False)
    for key, value in connection.items():
      cp["connection"][key.replace("_", "-")] = value
    nd.write_keyfile(cp, str(self.keyfiles / f"{ssid}.nmconnection"), used)

  def start(self):
    self.networkd = nd.Networkd()
    self.thread = threading.Thread(target=self.loop)
    self.thread.start()
    return self.client()

  def loop(self):
    while not self.stop:
      try:
        self.networkd.step()
      except Exception:  # as main() does
        time.sleep(0.01)

  def client(self):
    client = NetworkdClient(nd.SOCKET)
    assert client.wait(lambda state: state["ready"], 3)
    return client

  def close(self):
    self.stop = True
    if hasattr(self, "thread"):
      self.thread.join(5)
      self.networkd.server.close()


@pytest.fixture
def world(tmp_path, monkeypatch):
  made = World(tmp_path, monkeypatch)
  yield made
  made.close()


def on(client, ssid, timeout=3.0):
  return client.wait(lambda state: state["ssid"] == ssid and state["connected"], timeout)


def phase(client, *names):
  return client.wait(lambda state: state["car"] is not None and state["car"]["phase"] in names, 3)


def join_car(world, client, iface="aa0", bssid=CAR, static=""):
  world.radio.air["car"] = CAR
  client.request("car", iface)
  assert phase(client, "ready")
  client.request("car_join", "car", "password", bssid, False, static)


def test_the_users_order_wins_over_the_last_used(world):
  world.save("home", 2000)
  world.save("phone", 1000, autoconnect_priority="5")
  client = world.start()
  assert on(client, "phone")
  assert {row["ssid"]: row["priority"] for row in client.state()["profiles"]} == {"home": 0, "phone": 5}


def test_a_network_without_auto_join_is_only_joined_by_hand(world):
  world.save("home", 1000)
  world.save("phone", 2000, autoconnect="false")
  client = world.start()
  assert on(client, "home")
  client.request("activate", "phone")
  assert on(client, "phone")
  del world.radio.air["phone"]
  assert on(client, "home")
  world.radio.air["phone"] = "00:00:00:00:00:02"
  del world.radio.air["home"]
  assert not on(client, "phone", 0.3)


def test_a_hold_lasts_as_long_as_its_client(world):
  world.save("home", 1000)
  holder = world.start()
  watcher = world.client()
  assert on(watcher, "home")
  assert holder.request("hold", True)["held"]
  assert on(watcher, "home")  # what is up stays up
  home = world.radio.air.pop("home")
  assert watcher.wait(lambda state: not state["connected"], 3)
  world.radio.air["home"] = home
  assert not on(watcher, "home", 0.3)
  world.radio.stopped = True  # and it outlives wpa_supplicant
  assert not on(watcher, "home", 1.5)
  holder.request("activate", "home")
  assert on(watcher, "home")
  world.radio.air.pop("home")
  assert watcher.wait(lambda state: not state["connected"], 3)
  world.radio.air["home"] = home
  assert not on(watcher, "home", 0.3)
  holder.close()
  assert on(watcher, "home")


def test_the_car_on_aa0_leaves_home_wifi_alone(world):
  world.save("home", 1000)
  client = world.start()
  assert on(client, "home")
  before = len(world.radio.sent("wlan0", "DISABLE_NETWORK") + world.radio.sent("wlan0", "SELECT_NETWORK"))
  join_car(world, client)
  assert phase(client, "connected") and client.state()["car"]["ip"] == "192.168.180.183"
  dhcp = world.networkd.car.dhcp
  assert dhcp.local and dhcp.metric == nd.CAR_METRIC and world.radio.sent("aa0", "SET ps 0")
  assert on(client, "home") and len(world.radio.sent("wlan0", "DISABLE_NETWORK") + world.radio.sent("wlan0", "SELECT_NETWORK")) == before
  watcher = world.client()
  client.close()
  assert watcher.wait(lambda state: state["car"] is None, 3) and world.radio.sent("global", "INTERFACE_REMOVE aa0")
  assert on(watcher, "home")


def test_the_car_on_wlan0_gives_it_back(world):
  world.save("home", 1000)
  client = world.start()
  assert on(client, "home")
  join_car(world, client, "wlan0")
  assert phase(client, "connected") and not client.state()["connected"]
  watcher = world.client()
  client.close()
  assert on(watcher, "home")


def test_a_network_the_user_picks_ends_the_car_on_wlan0(world):
  world.save("home", 1000)
  world.save("phone", 2000)
  client = world.start()
  join_car(world, client, "wlan0")
  assert phase(client, "connected")
  world.client().request("activate", "home")
  assert phase(client, "lost") and on(client, "home")


def test_static_address_without_a_default_route(world):
  client = world.start()
  join_car(world, client, static="192.168.50.77")
  assert phase(client, "connected") and client.state()["car"]["ip"] == "192.168.50.77"
  routes = [cmd for cmd in world.ran if cmd[:2] == ("ip", "route") and "aa0" in cmd]
  assert routes == [("ip", "route", "replace", "192.168.50.0/24", "dev", "aa0", "src", "192.168.50.77", "metric", "3000")]


def test_car_joins_that_cannot_work_fail_early(world):
  client = world.start()
  world.radio.wrong_key.add("car")
  join_car(world, client)
  assert phase(client, "failed") and client.state()["car"]["error"] == "wrong key"
  world.radio.wrong_key.clear()
  client.request("car_join", "car", "password", "00:00:00:00:00:99", False, "")
  assert client.wait(lambda state: state["car"]["phase"] == "joining", 1)
  time.sleep(0.05)
  for _ in range(8):
    world.networkd.car.ctrl.unread.append("CTRL-EVENT-SCAN-RESULTS ")
    time.sleep(0.05)
  assert phase(client, "failed") and "another access point" in client.state()["car"]["error"]
  client.request("car_join", "car", "password", "", False, "")
  assert phase(client, "connected")
  del world.radio.air["car"]
  assert phase(client, "lost")
  client.request("car_join", "car", "short", "", False, "")
  assert phase(client, "failed") and "password" in client.state()["car"]["error"]


def test_only_the_owner_can_move_the_car(world):
  client = world.start()
  join_car(world, client)
  assert phase(client, "connected")
  world.client().request("car_end")
  assert client.state()["car"]["phase"] == "connected"


def test_an_owner_that_stops_reading_keeps_the_car(world):
  world.save("home", 1000)
  for i in range(20):
    world.radio.air[f"neighbor {i} with a long name"] = f"00:00:00:00:01:{i:02x}"
  client = world.start()
  assert on(client, "home")
  owner = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
  owner.connect(str(nd.SOCKET))
  for request in (["details"], ["car", "aa0"]):
    owner.send(json.dumps(request).encode())
  uuid = client.state()["profiles"][0]["uuid"]
  for i in range(400):
    client.request("profile", uuid, {"metered": 1 + i % 2})
  assert client.state()["car"] is not None
  owner.close()
  assert client.wait(lambda state: state["car"] is None, 3)


def test_profile_changes_are_kept_and_apply_at_once(world):
  world.save("home", 1000)
  client = world.start()
  assert on(client, "home")
  uuid = client.state()["profiles"][0]["uuid"]
  row = client.request("profile", uuid, {"route-metric": 2000, "metered": 1, "autoconnect-priority": 3, "autoconnect": False})["profiles"][0]
  assert (row["metric"], row["metered"], row["priority"], row["autoconnect"]) == (2000, 1, 3, False)
  assert world.networkd.leases["wlan0"].metric == 2000 and on(client, "home")
  saved = dict(nd.read_keyfiles())[str(world.keyfiles / "home.nmconnection")]
  assert saved is not None and saved["ipv4"]["route-metric"] == "2000" and saved["connection"]["autoconnect"] == "false"
  assert os.path.getmtime(world.keyfiles / "home.nmconnection") == row["used"]


def test_a_join_given_up_on_returns_to_the_saved_network(world):
  world.save("home", 1000)
  client = world.start()
  assert on(client, "home")
  state = client.request("connect", "nowhere", "password", False)
  assert state["ssid"] == "nowhere" and not state["connected"]
  client.request("cancel")
  assert on(client, "home") and client.state()["saved"] == ["home"] and len(list(world.keyfiles.glob("*.nmconnection"))) == 1


def test_the_best_network_comes_back_after_a_hold(world):
  world.save("home", 1000)
  world.save("phone", 500, autoconnect_priority="5")
  air, world.radio.air = world.radio.air, {}
  client = world.start()
  client.request("hold", True)
  world.radio.air = air
  assert not client.wait(lambda state: state["connected"], 0.2)
  client.request("hold", False)
  assert client.wait(lambda state: state["connected"], 3) and client.state()["ssid"] == "phone"


def test_giving_up_leaves_a_network_without_an_address_at_once(world, monkeypatch):
  world.save("home", 1000)
  monkeypatch.setattr(FakeDhcp, "answers", False)
  client = world.start()
  client.request("activate", "home")
  assert not on(client, "home", 0.3)
  before = len(world.radio.sent("wlan0", "REASSOCIATE"))
  client.request("cancel")
  time.sleep(0.2)
  assert len(world.radio.sent("wlan0", "REASSOCIATE")) > before


def test_scans_are_slower_while_the_galaxy_hotspot_is_up(world, tmp_path):
  client = world.start()
  (tmp_path / "galaxy0").touch()
  before = client.state()["scanned"]
  client.request("scan")
  assert client.wait(lambda state: state["scanned"] > before, 3)
  assert {row[0] for row in client.state()["heard"]} == {"home", "phone"} and world.radio.sent("wlan0", "AUTOSCAN exponential:2:60")


def test_a_missing_networkd_is_reported(world):
  with pytest.raises(NetworkdError):
    NetworkdClient(nd.SOCKET).state()


def test_the_cars_dhcp_lease_never_becomes_the_way_to_the_internet(monkeypatch):
  ran, dns = [], []
  monkeypatch.setattr(nd, "run", lambda *cmd, may_fail=False: ran.append(cmd))
  monkeypatch.setattr(nd, "set_dns", lambda iface, servers, after_cellular=False: dns.append(servers))
  dhcp = object.__new__(nd.Dhcp)
  dhcp.iface, dhcp.metric, dhcp.local, dhcp.bound = "aa0", str(nd.CAR_METRIC), True, ""
  dhcp.apply("192.168.180.183", {1: bytes([255, 255, 255, 0]), 3: bytes([192, 168, 180, 1]), 6: bytes([8, 8, 8, 8])})
  assert dns == [[]] and not [cmd for cmd in ran if cmd[:4] == ("ip", "route", "replace", "default")]


def test_pan_lease_priority_and_release_belong_to_the_requesting_client(world, tmp_path):
  bnep = tmp_path / "net" / "bnep0"
  bnep.mkdir()
  (bnep / "carrier").write_text("1\n")
  world.interfaces.append((8, "bnep0"))
  client = world.start()
  other = world.client()
  assert client.state()["pan"]["iface"] == ""
  assert "bnep0" not in world.networkd.leases

  assert client.request("pan", "bnep0", False)["pan"]["owned"] is True
  assert client.wait(lambda state: state["pan"]["bound"], 2)
  assert client.state()["pan"]["dns"] == ["172.20.10.1"]
  assert world.networkd.leases["bnep0"].metric == nd.PAN_STANDBY_METRIC
  assert other.request("pan", "bnep0", True)["pan"]["owned"] is False
  assert client.request("pan", "bnep0", True)["pan"]["preferred"] is True
  assert world.networkd.leases["bnep0"].metric == nd.PAN_ACTIVE_METRIC
  client.close()
  assert other.wait(lambda state: state["pan"]["iface"] == "", 2)
  assert "bnep0" not in world.networkd.leases
  assert ("ip", "-4", "route", "flush", "dev", "bnep0") in world.ran
  other.close()
