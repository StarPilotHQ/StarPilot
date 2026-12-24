import subprocess
import hashlib
import json
import os
import stat
import struct
from pathlib import Path
from unittest.mock import Mock

import pytest

from openpilot.starpilot.galaxy.hotspot import DEFAULT, HotspotSettings, atomic_json, hotspot_name, validate_config
from openpilot.starpilot.galaxy import hotspot_worker
from openpilot.starpilot.galaxy.hotspot_netlink import WirelessInterfaces, attribute, attributes
from openpilot.starpilot.galaxy.hotspot_worker import (HOLD, STANDALONE_SETTLE_S, HotspotBackend, HotspotController, choose_channel,
                                                       hostapd_config, joining, overlapping_routes, radio_channel)

CONFIG = {'enabled': True, 'ssid': 'TheGalaxy-6b86', 'password': '1234567890123456'}
DONGLE = 'b0c4a280b2f96b86'


def backend_mock(ready=True, ap_channel=None):
  backend = Mock()
  backend.alive.return_value = True
  backend.ap_status.return_value = {'ready': ready, 'channel': ap_channel}
  backend.activating.return_value = False
  backend.connected = set()
  backend.joined = 0
  return backend


@pytest.mark.parametrize('change', [{'enabled': 1}, {'ssid': 'bad\nssid'}, {'password': 'short'},
                                  {'password': 'has spaces in it'}, {'extra': True}, {'password': 'é' * 12}])
def test_strict_settings(change):
  with pytest.raises(ValueError):
    validate_config({**CONFIG, **change})


def test_settings_revision_permissions_and_credentials(tmp_path):
  settings = HotspotSettings(tmp_path, tmp_path / 'status', clock=lambda: 100, dongle_id=lambda: DONGLE)
  assert settings.read() == {**DEFAULT, 'ssid': 'TheGalaxy-6b86'}
  initial = settings.snapshot(True)
  payload = {'revision': initial['revision'], 'config': {**initial['config'], 'enabled': True}}
  with pytest.raises(PermissionError):
    settings.save(payload, lambda: False)
  assert not settings.path.exists()
  saved = settings.save(payload, lambda: True)
  assert len(saved['config']['password']) == 24
  assert stat.S_IMODE(settings.path.stat().st_mode) == 0o600
  with pytest.raises(FileExistsError):
    settings.save(payload, lambda: True)
  unchanged = settings.save({'revision': saved['revision'], 'config': {**saved['config'], 'password': ''}}, lambda: True)
  assert unchanged['config'] == saved['config']
  runtime = {'revision': saved['revision'], 'updated': 99, 'active': True, 'state': 'active', 'reason': '', 'channel': 149}
  atomic_json(settings.status_path, runtime)
  assert settings.snapshot(False)['active']
  assert not settings.snapshot(False)['editable']
  for updates in ({'updated': 80}, {'updated': 101}, {'revision': 'wrong'}):
    atomic_json(settings.status_path, {**runtime, **updates})
    assert settings.snapshot(True)['state'] == 'unavailable'


def test_settings_reject_symlink_and_oversize(tmp_path):
  settings = HotspotSettings(tmp_path, tmp_path / 'status', dongle_id=lambda: DONGLE)
  target = tmp_path / 'elsewhere'
  target.write_text(json.dumps(CONFIG))
  settings.path.symlink_to(target)
  with pytest.raises(OSError):
    settings.read()
  settings.path.unlink()
  settings.path.write_text(' ' * 4097)
  with pytest.raises(ValueError):
    settings.read()


def test_fixed_name_migration_password_and_restart(tmp_path):
  settings = HotspotSettings(tmp_path, dongle_id=lambda: DONGLE)
  atomic_json(settings.path, {**CONFIG, 'ssid': 'Old custom name'})
  assert settings.read() == CONFIG
  current = settings.snapshot(True)
  with pytest.raises(ValueError, match='fixed'):
    settings.save({'revision': current['revision'], 'config': {**CONFIG, 'ssid': 'Other name'}}, lambda: True)
  custom = {**CONFIG, 'password': 'my-new-password-123'}
  settings.save({'revision': current['revision'], 'config': custom}, lambda: True)
  restarted = HotspotSettings(tmp_path, dongle_id=lambda: DONGLE)
  assert restarted.read() == custom
  assert hotspot_name(DONGLE.upper()) == 'TheGalaxy-6b86'


@pytest.mark.parametrize('dongle', [None, '', 'UnregisteredDevice', '1234', 'x' * 16, b'0123456789abcdef'])
def test_unregistered_name_is_not_invented(dongle):
  with pytest.raises(ValueError, match='dongle ID'):
    hotspot_name(dongle)


@pytest.mark.parametrize('status,expected', [('wpa_state=COMPLETED\nfreq=5745', ('a', 149)),
  ('wpa_state=COMPLETED\nfreq=2412', ('g', 1)), ('wpa_state=DISCONNECTED\nfreq=5745', ('g', 6)),
  ('wpa_state=INACTIVE', ('g', 6)), ('wpa_state=SCANNING', ('g', 6)),
  ('wpa_state=ASSOCIATING', HOLD), ('wpa_state=4WAY_HANDSHAKE\nfreq=5745', HOLD),
  ('wpa_state=INTERFACE_DISABLED', None), ('FAIL', None),
  ('wpa_state=COMPLETED\nfreq=6000', None)])
def test_channel(status, expected):
  assert radio_channel(status) == expected


def test_automatic_standalone_connected_and_back():
  now = [100.]
  backend = backend_mock()
  controller = HotspotController(backend, clock=lambda: now[0])
  for status, expected in [('DISCONNECTED', ('g', 6)), ('COMPLETED\nfreq=5745', ('a', 149)), ('DISCONNECTED', ('g', 6))]:
    backend.channel.return_value = radio_channel('wpa_state=' + status)
    assert controller.tick(CONFIG)['state'] == 'starting'
    backend.start.assert_called_with(CONFIG, expected)
    assert controller.tick(CONFIG)['active']
    now[0] += STANDALONE_SETTLE_S + 1
  assert backend.start.call_count == 3
  assert controller.tick({**CONFIG, 'enabled': False})['state'] == 'disabled'


def test_radio_not_ready_does_not_back_off():
  now = [100.]
  backend = backend_mock()
  controller = HotspotController(backend, clock=lambda: now[0])
  backend.channel.side_effect = subprocess.CalledProcessError(255, 'wpa_cli')
  for _ in range(10):
    assert controller.tick(CONFIG)['state'] == 'waiting'
    now[0] += 2
  backend.channel.side_effect = None
  backend.channel.return_value = radio_channel('wpa_state=DISCONNECTED')
  assert controller.tick(CONFIG)['state'] == 'starting'


def test_joined_on_standalone_channel_does_not_wait_for_settle():
  now = [100.]
  backend = backend_mock()
  backend.channel.return_value = ('g', 6)
  backend.connected = {6}
  controller = HotspotController(backend, clock=lambda: now[0])
  controller.station_seen = now[0]
  assert controller.tick(CONFIG)['state'] == 'starting'
  backend.start.assert_called_once_with(CONFIG, ('g', 6))


def test_backend_joined_on_standalone_channel_is_connected_not_idle(tmp_path):
  run = Mock(side_effect=lambda args, **kwargs: Mock(returncode=0, stdout='wpa_state=COMPLETED\nfreq=2437'))
  backend = HotspotBackend(tmp_path, run=run, interfaces=Mock())
  assert backend.channel() == ('g', 6) and backend.connected == {6} and backend.idle == []


@pytest.mark.parametrize('results,expected', [
  ([('a', 149)], ('a', 149)), ([('g', 6)], ('g', 6)), ([None], None), ([HOLD, ('a', 149)], HOLD),
  ([('a', 149), HOLD], HOLD), ([('g', 1), ('a', 149)], ('g', 1)), ([('g', 6), ('a', 149)], ('a', 149)),
  ([None, ('a', 149)], ('a', 149)), ([('g', 6), None], ('g', 6))])
def test_choose_channel(results, expected):
  assert choose_channel(results) == expected


@pytest.mark.parametrize('station,state,expected', [
  ('wlan0', {'ssid': None, 'connected': False}, False), ('wlan0', {'ssid': 'Home', 'connected': False}, True),
  ('wlan0', {'ssid': 'Home', 'connected': True}, False), ('aa0', {'car': None}, False),
  ('aa0', {'car': {'iface': 'aa0', 'phase': 'joining'}}, True), ('aa0', {'car': {'iface': 'aa0', 'phase': 'dhcp'}}, True),
  ('aa0', {'car': {'iface': 'aa0', 'phase': 'connected'}}, False), ('aa0', {'car': {'iface': 'wlan0', 'phase': 'joining'}}, False)])
def test_joining(station, state, expected):
  assert joining(state, station) is expected

def test_join_leaves_running_ap_alone():
  now = [100.]
  backend = backend_mock(ap_channel=1)
  controller = HotspotController(backend, clock=lambda: now[0])
  backend.channel.return_value = ('g', 1)
  controller.tick(CONFIG)
  assert controller.tick(CONFIG)['active']
  backend.start.reset_mock()
  backend.stop.reset_mock()
  # Android Auto drops home Wi-Fi, scans, associates and joins the car on channel 149.
  for channel in (('g', 6), HOLD, ('g', 6), HOLD):
    backend.channel.return_value = channel
    now[0] += 2
    assert controller.tick(CONFIG)['active']
  backend.stop.assert_not_called()
  backend.start.assert_not_called()
  backend.ap_status.return_value = {'ready': True, 'channel': 149}
  backend.channel.return_value = ('a', 149)
  assert controller.tick(CONFIG)['channel'] == 149
  backend.stop.assert_not_called()
  backend.start.assert_not_called()
  # Only a station gone for good moves the AP to its standalone channel.
  backend.channel.return_value = ('g', 6)
  now[0] += STANDALONE_SETTLE_S - 1
  assert controller.tick(CONFIG)['active']
  backend.start.assert_not_called()
  now[0] += 2
  assert controller.tick(CONFIG)['state'] == 'starting'
  backend.start.assert_called_once_with(CONFIG, ('g', 6))


def test_hold_does_not_start_ap():
  backend = backend_mock()
  backend.channel.return_value = HOLD
  controller = HotspotController(backend, clock=lambda: 100)
  assert controller.tick(CONFIG)['state'] == 'waiting'
  backend.start.assert_not_called()
  backend.stop.assert_not_called()


def test_backend_channel_reports_idle_stations_and_asks_networkd_only_for_them(tmp_path):
  run, networkd = Mock(return_value=Mock(returncode=0, stdout='wpa_state=DISCONNECTED\n')), Mock()
  networkd.state.return_value = {'ssid': 'Home', 'connected': False, 'car': None}
  backend = HotspotBackend(tmp_path, run=run, interfaces=Mock(), networkd=networkd)
  assert backend.channel() == ('g', 6) and backend.idle == ['wlan0']
  networkd.state.assert_not_called()
  assert backend.activating()
  networkd.state.side_effect = OSError('networkd is not running')
  assert not backend.activating()
  run.return_value = Mock(returncode=0, stdout='wpa_state=COMPLETED\nfreq=5745')
  networkd.state.reset_mock()
  assert backend.channel() == ('a', 149) and backend.connected == {149}
  assert not backend.activating()
  networkd.state.assert_not_called()

def test_backend_skips_car_station_without_status(tmp_path, monkeypatch):
  monkeypatch.setattr(Path, 'exists', lambda self: True)
  def command(args, **kwargs):
    if args[2] == 'aa0':
      assert kwargs['check'] is False
      return Mock(returncode=255, stdout='Failed to connect to non-global ctrl_ifname: aa0')
    return Mock(returncode=0, stdout='wpa_state=COMPLETED\nfreq=2412')
  backend = HotspotBackend(tmp_path, run=Mock(side_effect=command), interfaces=Mock())
  assert backend.channel() == ('g', 1)


def test_backend_counts_connected_stations(tmp_path, monkeypatch):
  monkeypatch.setattr(Path, 'exists', lambda self: True)
  run = Mock(return_value=Mock(returncode=0, stdout='wpa_state=COMPLETED\nfreq=2437'))
  backend = HotspotBackend(tmp_path, run=run, interfaces=Mock())
  backend.channel()
  assert backend.joined == 2
  assert backend.connected == {6} and backend.idle == []


def test_ap_does_not_start_while_car_and_network_are_both_connected():
  backend = backend_mock()
  backend.channel.return_value = ('a', 149)
  backend.joined = 2
  controller = HotspotController(backend, clock=lambda: 100)
  assert controller.tick(CONFIG)['state'] == 'waiting'
  backend.start.assert_not_called()
  assert controller.failures == 0
  backend.joined = 1
  assert controller.tick(CONFIG)['state'] == 'starting'
  backend.start.assert_called_once_with(CONFIG, ('a', 149))


def test_running_ap_stays_put_while_car_and_network_are_both_connected():
  backend = backend_mock(ap_channel=36)
  controller = HotspotController(backend, clock=lambda: 100)
  backend.channel.return_value = ('a', 36)
  controller.tick(CONFIG)
  backend.start.reset_mock()
  backend.stop.reset_mock()
  backend.joined = 2
  backend.channel.return_value = ('a', 149)
  backend.ap_status.return_value = {'ready': True, 'channel': 36}
  assert controller.tick(CONFIG)['active']
  backend.start.assert_not_called()
  backend.stop.assert_not_called()


def test_networkd_join_holds_the_running_ap():
  now = [100.]
  backend = backend_mock(ap_channel=1)
  controller = HotspotController(backend, clock=lambda: now[0])
  backend.channel.return_value = ('g', 1)
  controller.tick(CONFIG)
  backend.start.reset_mock()
  backend.channel.return_value = ('g', 6)
  now[0] += STANDALONE_SETTLE_S + 1
  backend.activating.return_value = True
  assert controller.tick(CONFIG)['active']
  backend.start.assert_not_called()
  backend.activating.reset_mock()
  backend.channel.return_value = ('g', 1)
  backend.activating.return_value = False
  controller.tick(CONFIG)
  backend.activating.assert_not_called()  # nothing to change, so nothing to ask


def test_ap_moved_by_the_driver_to_another_station_stays_there():
  backend = backend_mock(ap_channel=36)
  controller = HotspotController(backend, clock=lambda: 100)
  backend.channel.return_value = ('a', 36)
  controller.tick(CONFIG)
  backend.start.reset_mock()
  backend.stop.reset_mock()
  backend.connected = {36, 149}
  backend.ap_status.return_value = {'ready': True, 'channel': 149}
  for _ in range(3):
    assert controller.tick(CONFIG) == {'active': True, 'state': 'active', 'reason': '', 'channel': 149}
  backend.start.assert_not_called()
  backend.stop.assert_not_called()


def test_dfs_channel_that_will_not_start_falls_back_to_standalone():
  now = [100.]
  backend = backend_mock(ready=False)
  controller = HotspotController(backend, clock=lambda: now[0])
  backend.channel.return_value = ('a', 100)
  assert controller.tick(CONFIG)['state'] == 'starting'
  now[0] += 16
  assert controller.tick(CONFIG)['state'] == 'error'
  now[0] += 16
  backend.ap_status.return_value = {'ready': True, 'channel': 6}
  assert controller.tick(CONFIG)['state'] == 'starting'
  backend.start.assert_called_with(CONFIG, ('g', 6))


def test_backend_ap_status(tmp_path):
  run = Mock(return_value=Mock(returncode=0, stdout='state=ENABLED\nchannel=149\n'))
  backend = HotspotBackend(tmp_path, run=run, interfaces=Mock())
  assert backend.ap_status() == {'ready': True, 'channel': 149}
  assert run.call_count == 1
  run.return_value = Mock(returncode=255, stdout='')
  assert backend.ap_status() == {'ready': False, 'channel': None}


def test_routes_and_config():
  assert not overlapping_routes([{'dst': 'default'}, {'dst': '192.168.180.0/24'}, {'dst': '172.31.254.0/24', 'dev': 'galaxy0'}])
  assert overlapping_routes([{'dst': '172.31.0.0/16', 'dev': 'wlan0'}])
  assert overlapping_routes([{'dst': '172.31.254.1', 'dev': 'eth0'}])
  config = hostapd_config(CONFIG, ('a', 149))
  assert 'interface=galaxy0\n' in config and 'channel=149\n' in config and 'wpa=2\n' in config
  assert 'country_code' not in config
  with pytest.raises(ValueError):
    hostapd_config({**CONFIG, 'ssid': 'Galaxy\ninterface=wlan0'}, ('a', 149))


def test_controller_lifecycle_and_channel_recovery():
  backend = backend_mock()
  backend.channel.return_value = ('a', 149)
  now = [100.]
  controller = HotspotController(backend, clock=lambda: now[0])
  assert controller.tick(CONFIG)['state'] == 'starting'
  assert controller.tick(CONFIG)['active']
  backend.start.assert_called_once_with(CONFIG, ('a', 149))
  backend.channel.return_value = ('a', 36)
  assert controller.tick(CONFIG)['state'] == 'error'  # rate limit restarts
  now[0] += 16
  assert controller.tick(CONFIG)['state'] == 'starting'
  backend.start.assert_called_with(CONFIG, ('a', 36))
  backend.channel.return_value = None
  assert controller.tick(CONFIG)['state'] == 'waiting'
  assert controller.applied is None
  assert controller.tick({**CONFIG, 'enabled': False})['state'] == 'disabled'
  backend.stop.assert_called()


def test_controller_readiness_and_failed_child():
  backend = backend_mock(ready=False)
  backend.channel.return_value = ('a', 149)
  now = [0]
  controller = HotspotController(backend, clock=lambda: now[0])
  assert controller.tick(CONFIG)['state'] == 'starting'
  assert controller.tick(CONFIG)['state'] == 'starting'
  now[0] = 16
  assert controller.tick(CONFIG)['state'] == 'error'
  assert controller.applied is None
  now[0] = 32
  backend.start.side_effect = OSError('failed')
  assert controller.tick(CONFIG)['state'] == 'error'
  backend.stop.assert_called()


def test_backend_failure_rolls_back_only_owned_interface(tmp_path):
  run = Mock(return_value=Mock(stdout='[]'))
  interfaces = Mock()
  backend = HotspotBackend(tmp_path, run=run, interfaces=interfaces)
  backend.firewall = '/sbin/iptables-legacy'
  def command(args, **kwargs):
    if args[:3] == ['ip', 'address', 'add']:
      raise OSError('failed')
    return Mock(stdout='[]')
  run.side_effect = command
  with pytest.raises(OSError):
    backend.start(CONFIG, ('a', 149))
  interfaces.return_value.create.assert_called_once_with('galaxy0')
  interfaces.return_value.delete.assert_called_once_with('galaxy0')
  commands = [call.args[0] for call in run.call_args_list]
  assert all('wlan0' not in command and 'p2p0' not in command for command in commands)
  assert not backend.owned


def test_missing_hostapd_never_creates_the_interface(tmp_path, monkeypatch):
  monkeypatch.setattr(hotspot_worker, 'HOSTAPD', tmp_path / 'missing')
  interfaces = Mock()
  backend = HotspotBackend(tmp_path, run=Mock(return_value=Mock(stdout='[]')), interfaces=interfaces)
  backend.firewall = '/sbin/iptables-legacy'
  with pytest.raises(RuntimeError, match='hostapd'):
    backend.start(CONFIG, ('a', 149))
  interfaces.assert_not_called()


def test_bundled_hostapd_matches_its_checksum():
  bundled = Path(hotspot_worker.__file__).parent / 'bin'
  for line in (bundled / 'hostapd.sha256').read_text().splitlines():
    digest, name = line.split()
    path = bundled / name
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest and os.access(path, os.X_OK)
  assert {hotspot_worker.HOSTAPD.name, hotspot_worker.HOSTAPD_CLI.name} <= {line.split()[1] for line in
                                                                         (bundled / 'hostapd.sha256').read_text().splitlines()}


def test_repeated_failures_back_off_and_success_resets():
  backend = backend_mock()
  backend.channel.return_value = ('a', 149)
  backend.start.side_effect = RuntimeError('hostapd is missing')
  now = [0.]
  controller = HotspotController(backend, clock=lambda: now[0])
  starts = []
  for _ in range(400):
    calls = backend.start.call_count
    controller.tick(CONFIG)
    if backend.start.call_count > calls:
      starts.append(now[0])
    now[0] += 2
  gaps = [later - earlier for earlier, later in zip(starts, starts[1:], strict=False)]
  assert gaps[:5] == [30, 60, 120, 240, 300] and max(gaps) == 300
  backend.start.side_effect = None
  now[0] += 300
  assert controller.tick(CONFIG)['state'] == 'starting'
  assert controller.tick(CONFIG)['active'] and controller.failures == 0 and controller.backoff() == 15
  controller.failures = 10000
  assert controller.backoff() == hotspot_worker.MAX_RETRY_S


def test_ap_that_keeps_exiting_backs_off():
  backend = backend_mock()
  backend.channel.return_value = ('a', 149)
  backend.alive.return_value = False  # hostapd exits right after each start
  now = [0.]
  controller = HotspotController(backend, clock=lambda: now[0])
  starts = []
  for _ in range(200):
    calls = backend.start.call_count
    controller.tick(CONFIG)
    if backend.start.call_count > calls:
      starts.append(now[0])
    now[0] += 2
  gaps = [later - earlier for earlier, later in zip(starts, starts[1:], strict=False)]
  assert gaps[0] >= 30 and gaps[0] < gaps[1] < gaps[2] <= 300 and controller.failures >= 3


def test_backend_conflict_does_not_create(tmp_path):
  interfaces = Mock()
  backend = HotspotBackend(tmp_path, run=Mock(return_value=Mock(stdout='[{"dst":"172.31.0.0/16"}]')), interfaces=interfaces)
  backend.firewall = '/sbin/iptables-legacy'
  with pytest.raises(RuntimeError):
    backend.start(CONFIG, ('a', 149))
  interfaces.assert_not_called()


def test_netlink_encoding_and_refusal():
  assert attributes(attribute(4, b'galaxy0\0')) == {4: b'galaxy0\0'}
  with pytest.raises(ValueError):
    attributes(b'\x03\x00\x01\x00')
  wireless = WirelessInterfaces.__new__(WirelessInterfaces)
  wireless.interfaces = Mock(return_value={'wlan0': {'type': 2, 'phy': 0, 'index': 1}, 'galaxy0': {'index': 7}})
  wireless.query = Mock()
  wireless.family = 22
  with pytest.raises(RuntimeError):
    wireless.create('galaxy0')
  wireless.query.assert_not_called()
  wireless.delete('galaxy0')
  wireless.query.assert_called_once_with(22, 8, attribute(3, b'\x07\0\0\0'), ack=True)


def test_netlink_new_interface_payloads():
  wireless = WirelessInterfaces.__new__(WirelessInterfaces)
  wireless.interfaces = Mock(return_value={'wlan0': {'type': 2, 'phy': 0, 'index': 1}})
  wireless.query = Mock()
  wireless.family = 22
  wireless.create('galaxy0')
  ap = attribute(1, struct.pack('I', 0)) + attribute(4, b'galaxy0\0') + attribute(5, struct.pack('I', 3))
  wireless.query.assert_called_with(22, 7, ap, ack=True)
  wireless.create('aa0', iftype=2)
  station = attribute(1, struct.pack('I', 0)) + attribute(4, b'aa0\0') + attribute(5, struct.pack('I', 2))
  wireless.query.assert_called_with(22, 7, station, ack=True)


def test_a_pause_request_expires_on_its_own_and_a_bad_file_never_pauses(tmp_path):
  from openpilot.starpilot.galaxy import hotspot
  path, now = tmp_path / 'pause.json', [100.0]
  assert not hotspot.paused(path, lambda: now[0])
  hotspot.request_pause(30, path, lambda: now[0])
  assert hotspot.paused(path, lambda: now[0])
  now[0] += 31
  assert not hotspot.paused(path, lambda: now[0])
  hotspot.request_pause(10_000, path, lambda: now[0])
  now[0] += hotspot.MAX_PAUSE_S + 1
  assert not hotspot.paused(path, lambda: now[0])
  path.write_text('{"until": 1e18}')
  assert not hotspot.paused(path, lambda: now[0])  # a stale or forged file cannot hold the hotspot down
  hotspot.clear_pause(path)
  hotspot.clear_pause(path)
  assert not path.exists()


def test_hotspot_reports_how_many_phones_are_on_it(tmp_path):
  run = Mock(return_value=Mock(returncode=0, stdout='state=ENABLED\nchannel=149\nnum_sta_no_ht=0\nnum_sta[0]=2\n'))
  assert HotspotBackend(root=tmp_path, run=run).ap_status() == {'ready': True, 'channel': 149, 'clients': 2}


def test_backend_turns_away_held_phones_and_lets_them_back(tmp_path):
  run = Mock(return_value=Mock(returncode=0, stdout='OK\n'))
  backend = HotspotBackend(tmp_path, run=run, interfaces=Mock())
  mac = '6a:11:22:33:44:55'
  backend.deny([mac])
  assert run.call_args_list[0].args[0][-3:] == ['deny_acl', 'ADD_MAC', mac]
  assert run.call_args_list[1].args[0][-2:] == ['disassociate', mac]
  backend.deny([mac])
  assert run.call_count == 2
  backend.deny([])
  assert run.call_args_list[-1].args[0][-3:] == ['deny_acl', 'DEL_MAC', mac] and backend.denied == set()
  assert 'macaddr_acl=0\n' in hostapd_config(CONFIG, ('a', 149))
  assert all('wmm_enabled=1\nieee80211n=1\n' in hostapd_config(CONFIG, channel) for channel in (('a', 149), ('g', 6)))


def test_held_phones_expire_when_projection_stops(tmp_path):
  from openpilot.starpilot.galaxy.hotspot import held_phones, hold_phones
  path, now = tmp_path / 'hold.json', [10.0]
  hold_phones(['6a:11:22:33:44:55'], path, clock=lambda: now[0])
  assert held_phones(path, clock=lambda: now[0]) == ['6a:11:22:33:44:55']
  now[0] = 50.0
  assert held_phones(path, clock=lambda: now[0]) == []
  with pytest.raises(ValueError):
    hold_phones(['not a mac'], path)
