"""The projection Wi-Fi lease on networkd: joins, fallbacks, holds and joins by hand during a drive."""
import ipaddress

import pytest

from openpilot.starpilot.system.starport import network
from openpilot.starpilot.system.starport.bootstrap import WifiCredentials
from openpilot.starpilot.system.starport.network import DedicatedUnavailable, JoinTimeout, NetworkError, NetworkLease
from openpilot.starpilot.system.tests.fake_networkd import FakeNetworkd, profile

BSSID = "aa:bb:cc:dd:ee:ff"
HOME, PHONE, OFF = profile("home", "home-id", 2), profile("phone", "phone-id", 5), profile("off", "off-id", 9, autoconnect=False)


class Log:
  def __init__(self):
    self.events = []

  def __call__(self, name, **fields):
    self.events.append((name, fields))

  def names(self):
    return [name for name, _ in self.events]


@pytest.fixture(autouse=True)
def now(monkeypatch):
  clock = [1000.0]
  monkeypatch.setattr(network.time, "monotonic", lambda: clock[0])
  monkeypatch.setattr(network, "radio", lambda interface: {"signal": 55, "freq": 5745 if interface == "aa0" else 2437})
  monkeypatch.setattr(network, "interface_networks", dict)
  monkeypatch.setattr(NetworkLease, "_carrier", lambda lease: True)
  return clock


def fake(now, *profiles, **state):
  return FakeNetworkd(*profiles, clock=lambda: now[0], tick=lambda seconds: now.__setitem__(0, now[0] + seconds), **state)


def make(client, interface="aa0", dedicated=True):
  return NetworkLease(Log(), interface, dedicated=dedicated, client=client)


def credentials(bssid=BSSID):
  return WifiCredentials(ssid="car", key="password", bssid=bssid, security=8, ap_type=0)


def car_joins(client):
  return [call for call in client.calls if call[0] == "car_join"]


def test_aa0_joins_beside_home_wifi_and_ends_with_the_lease(now):
  client = fake(now)
  lease = make(client)
  assert lease.acquire(credentials()) == "192.168.180.183"
  assert client.names() == ["car", "car_join"] and car_joins(client) == [("car_join", "car", "password", BSSID, False, "")]
  joined = dict(lease.log.events)["wifi_joined"]
  assert joined["freq"] == 5745 and joined["wlan0_freq"] == 2437 and joined["signal"] == lease.signal() == 55
  assert lease.still_connected()
  lease.release()
  assert client.names()[-1] == "car_end" and not client.connected and not lease.local_ip
  lease.release()
  assert client.names().count("car_end") == 1


def test_a_shared_wlan0_keeps_saved_networks_off_until_the_final_release(now):
  client = fake(now)
  lease = make(client, "wlan0", dedicated=False)
  lease.acquire(credentials())
  assert client.names() == ["hold", "car", "car_join"]
  lease.release(restore=False)
  assert client.names()[-1] == "car_leave" and client.connected and client.now["held"]
  lease.acquire(credentials())
  assert client.names().count("car") == 1  # it still has the interface
  lease.release()
  assert not client.connected and not client.now["held"]


def test_the_name_alone_is_tried_after_the_reported_access_point(now):
  client = fake(now)
  client.joins = [["joining", "failed"], ["connected"]]
  lease = make(client)
  lease.acquire(credentials())
  assert [call[3] for call in car_joins(client)] == [BSSID, ""] and "wifi_retry_without_bssid" in lease.log.names()


def test_a_slow_access_point_is_waited_for_then_times_out(now):
  client = fake(now)
  client.joins = [["joining"] * 200 + ["dhcp", "connected"]]
  make(client).acquire(credentials())
  assert len(car_joins(client)) == 1 and now[0] - 1000 > 45
  client = fake(now)
  client.joins, started = [["joining"]], now[0]
  with pytest.raises(JoinTimeout):
    make(client).acquire(credentials(), timeout=20)
  assert 20 <= now[0] - started < 22


def test_unanswered_dhcp_starts_over_on_a_static_address_only_with_patience(now):
  client = fake(now)
  client.joins = [["dhcp"], ["connected"]]
  lease = make(client)
  lease.acquire(credentials(), dhcp_patience=5, endpoint_ip=lambda: "192.168.50.1")
  assert [call[5] for call in car_joins(client)] == ["", "192.168.50.77"] and "wifi_dhcp_restart" in lease.log.names()
  client = fake(now)
  client.joins = [["dhcp"] * 60 + ["connected"]]
  make(client).acquire(credentials())
  assert len(car_joins(client)) == 1


def test_aawireless_gets_a_static_address_first(now):
  client = fake(now)
  make(client).acquire(credentials(), endpoint_ip=lambda: "192.168.50.1", static_first=True)
  assert [call[5] for call in car_joins(client)] == ["192.168.50.77"]


def test_a_car_subnet_that_overlaps_home_moves_to_wlan0_without_a_second_join(now, monkeypatch):
  net = ipaddress.IPv4Network
  monkeypatch.setattr(network, "interface_networks", lambda: {"aa0": [net("192.168.180.0/24")], "wlan0": [net("192.168.0.0/16")]})
  client = fake(now)
  lease = make(client)
  with pytest.raises(DedicatedUnavailable, match="overlaps"):
    lease.acquire(credentials())
  assert len(car_joins(client)) == 1 and "wifi_subnet_overlap" in lease.log.names()


@pytest.mark.parametrize("dedicated", [True, False])
def test_an_interface_that_never_gets_ready_says_so(now, dedicated):
  client = fake(now)
  client.on_car = lambda iface: client.now.update(car={"iface": iface, "phase": "starting", "open": False, "error": "FAIL", "ip": ""})
  with pytest.raises(NetworkError, match="is not ready for Wi-Fi: FAIL") as raised:
    make(client, "aa0" if dedicated else "wlan0", dedicated).acquire(credentials(""))
  assert isinstance(raised.value, DedicatedUnavailable) is dedicated and not car_joins(client)


def test_a_missing_networkd_is_a_network_error(now):
  client = fake(now)
  client.down = True
  lease = make(client)
  for call in (lambda: lease.acquire(credentials()), lease.still_connected, lease.hold_autoconnect):
    with pytest.raises(NetworkError):
      call()
  lease.release()


def test_a_network_the_user_picked_ends_the_lease_on_wlan0(now):
  client = fake(now)
  lease = make(client, "wlan0", dedicated=False)
  lease.acquire(credentials())
  client.phases = []
  client.now["car"] = {"iface": "aa0", "phase": "lost", "open": False, "error": "the user picked another network", "ip": ""}
  assert not lease.still_connected()


def test_cancel_stops_the_join_without_a_retry(now):
  client = fake(now)
  client.joins = [["joining"]]
  with pytest.raises(NetworkError, match="cancelled"):
    make(client).acquire(credentials(), cancelled=lambda: now[0] > 1003)
  assert len(car_joins(client)) == 1 and now[0] < 1005


@pytest.mark.parametrize("connected, held", [(False, True), (True, False)])
def test_auto_join_is_held_only_without_a_network(now, connected, held):
  client = fake(now, HOME, ssid="home" if connected else None, connected=connected)
  lease = make(client, "wlan0")
  assert lease.hold_autoconnect() is held and client.now["held"] is held
  lease.release()
  assert not client.now["held"]


def test_drive_join_picks_the_best_allowed_network(now):
  client, order = fake(now, HOME, PHONE, OFF), []
  client.hear(home=-60, phone=-50, off=-40)
  lease = make(client, "wlan0")
  lease.hold_autoconnect()
  assert lease.drive_join(lambda uuid: False) == "none"
  assert lease.drive_join(lambda uuid: uuid != "phone-id", before=lambda: order.append("pause") or True, after=lambda: order.append("resume")) == "joined"
  assert client.calls[-1] == ("activate", "home") and order == ["pause", "resume"] and client.now["held"]
  assert lease.drive_join(lambda uuid: True) == "connected"


def test_drive_join_skips_networks_out_of_range_and_ones_that_just_refused(now):
  client = fake(now, HOME, PHONE)
  client.refuse, activated = {"home", "phone"}, lambda: [call[1] for call in client.calls if call[0] == "activate"]
  client.hear(phone=-50)
  lease = make(client, "wlan0")
  assert lease.drive_join(lambda uuid: True) == "failed" and activated() == ["phone"]
  client.hear(home=-50, phone=-50)
  assert lease.drive_join(lambda uuid: True) == "failed" and activated() == ["phone", "home"]
  assert lease.drive_join(lambda uuid: True) == "none"
  now[0] += network.FAILED_SKIP_S
  assert lease.drive_join(lambda uuid: True) == "failed" and activated() == ["phone", "home", "phone"]


def test_drive_join_that_hangs_is_cancelled_and_the_hotspot_resumes(now):
  client, order = fake(now, HOME), []
  client.stuck = True
  client.hear(home=-50)
  assert make(client, "wlan0").drive_join(lambda uuid: True, after=lambda: order.append("resume")) == "failed"
  assert client.names()[-1] == "cancel" and order == ["resume"] and now[0] - 1000 < network.DRIVE_JOIN_TIMEOUT_S + 1


@pytest.mark.parametrize("change", ["cancel", "state"])
def test_drive_join_does_not_start_after_a_change_during_the_pause(now, change):
  client, stopped, resumed = fake(now, HOME), [], []
  client.hear(home=-50)

  def before():
    if change == "cancel":
      stopped.append(True)
    else:
      client.now.update(ssid="home", connected=True)
    return True

  assert make(client, "wlan0").drive_join(lambda uuid: True, before, lambda: resumed.append(True), cancelled=lambda: bool(stopped)) == "none"
  assert "activate" not in client.names() and resumed == [True]


def test_drive_scans_are_throttled(now):
  client = fake(now, HOME)
  lease = make(client, "wlan0")
  for _ in range(3):
    assert lease.drive_join(lambda uuid: True) == "none"
  assert client.names().count("scan") == 1
  now[0] += network.DRIVE_SCAN_EVERY_S
  lease.drive_join(lambda uuid: True)
  assert client.names().count("scan") == 2
