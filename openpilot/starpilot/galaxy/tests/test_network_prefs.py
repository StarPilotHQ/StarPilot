"""Saved Wi-Fi order and per-network choices, as requests to networkd."""
import time
from unittest.mock import Mock

import pytest

from openpilot.starpilot.galaxy import network_prefs
from openpilot.starpilot.galaxy.network_prefs import NetworkSettings, SavedWifi
from openpilot.starpilot.system.tests.fake_networkd import FakeNetworkd, profile

HOME, PHONE, OTHER = (f'{digit * 8}-{digit * 4}-{digit * 4}-{digit * 4}-{digit * 12}' for digit in 'abc')
SAVED = 'Phone: 5G'


@pytest.fixture(autouse=True)
def no_radio(monkeypatch):
  monkeypatch.setattr(network_prefs, 'radio', lambda interface: {'signal': 80} if interface == 'wlan0' else {})


@pytest.fixture
def networkd():
  return FakeNetworkd(profile('Home', HOME), profile(SAVED, PHONE, priority=5), ssid='Home', connected=True)


@pytest.fixture
def pauses(monkeypatch, tmp_path):
  """The hotspot is up; it stands down when asked."""
  events, iface = [], tmp_path / 'galaxy0'
  iface.touch()
  monkeypatch.setattr(network_prefs.hotspot, 'request_pause', lambda seconds: (events.append('pause'), iface.unlink()))
  monkeypatch.setattr(network_prefs.hotspot, 'clear_pause', lambda: events.append('resume'))
  return events


def make(tmp_path, networkd, **kwargs):
  params = Mock()
  params.get_bool.return_value = False
  return NetworkSettings(tmp_path, SavedWifi(networkd), params, link=lambda: {'link': 'wifi'}, hotspot_iface=tmp_path / 'galaxy0',
                         car_iface=tmp_path / 'aa0', sleep=lambda _s: None, **kwargs)


def pause_when_joining(tmp_path):
  network_prefs.atomic_json(network_prefs.prefs_path(tmp_path), {**network_prefs.DEFAULT, 'pauseHotspot': True})


def joins(networkd):
  return [call for call in networkd.calls if call[0] in ('activate', 'connect')]


def changes(networkd):
  return [call[1:] for call in networkd.calls if call[0] == 'profile']


def test_saved_networks_are_listed_best_priority_first(tmp_path, networkd):
  snapshot = make(tmp_path, networkd).snapshot(True)
  assert [(n['name'], n['connected'], n['signal'], n['whileDriving']) for n in snapshot['networks']] == [
    (SAVED, False, None, True), ('Home', True, 80, True)]
  assert snapshot['prefer'] == 'wifi' and snapshot['cellular']['enabled'] and not snapshot['pauseHotspot']


def test_order_writes_priorities_and_rejects_a_stale_list(tmp_path, networkd):
  made = make(tmp_path, networkd)
  made.apply({'action': 'order', 'uuids': [HOME, PHONE]}, lambda: True)
  assert changes(networkd) == [(HOME, {'autoconnect-priority': 2}), (PHONE, {'autoconnect-priority': 1})]
  networkd.calls.clear()
  for order in ([HOME], [HOME, OTHER], [HOME, []], [HOME, 1], [HOME, False]):
    with pytest.raises(FileExistsError):
      made.apply({'action': 'order', 'uuids': order}, lambda: True)
  assert changes(networkd) == []


def test_per_network_choices(tmp_path, networkd):
  made = make(tmp_path, networkd)
  snapshot = made.apply({'action': 'network', 'uuid': PHONE, 'setting': 'whileDriving', 'value': False}, lambda: True)
  assert [n['whileDriving'] for n in snapshot['networks']] == [False, True] and changes(networkd) == []
  assert network_prefs.read_prefs(tmp_path)['parkedOnly'] == [PHONE]
  made.apply({'action': 'network', 'uuid': HOME, 'setting': 'metered', 'value': 'Metered'}, lambda: True)
  snapshot = made.apply({'action': 'network', 'uuid': PHONE, 'setting': 'autoJoin', 'value': False}, lambda: True)
  assert changes(networkd) == [(HOME, {'metered': 1}), (PHONE, {'autoconnect': False})]
  assert [(n['metered'], n['autoJoin']) for n in snapshot['networks']] == [('Auto', False), ('Metered', True)]
  with pytest.raises(FileExistsError):
    made.apply({'action': 'network', 'uuid': OTHER, 'setting': 'autoJoin', 'value': True}, lambda: True)
  for bad in ({'action': 'network', 'uuid': HOME, 'setting': 'metered', 'value': 'yes'}, {'action': 'reboot'}, []):
    with pytest.raises(ValueError):
      made.apply(bad, lambda: True)


def test_a_change_networkd_does_not_make_is_an_error(networkd):
  networkd.on_profile = lambda uuid, changes: None
  with pytest.raises(OSError):
    SavedWifi(networkd).modify(HOME, metered=1)


def test_preferring_cellular_raises_the_wifi_route_cost(tmp_path, networkd):
  made = make(tmp_path, networkd)
  assert made.apply({'action': 'prefer', 'value': 'cellular'}, lambda: True)['prefer'] == 'cellular'
  assert changes(networkd) == [(PHONE, {'autoconnect-priority': 2}), (HOME, {'autoconnect-priority': 1}),
                               (PHONE, {'route-metric': 2000}), (HOME, {'route-metric': 2000})]
  assert network_prefs.apply_preference(tmp_path, SavedWifi(networkd)) == 0
  made.apply({'action': 'prefer', 'value': 'wifi'}, lambda: True)
  assert [row['metric'] for row in networkd.now['profiles']] == [-1, -1]


def test_preferring_wifi_moves_up_to_the_top_saved_network_in_range(tmp_path, networkd):
  networkd.hear(**{'Home': -50, SAVED: -60})
  made = make(tmp_path, networkd)
  made.apply({'action': 'prefer', 'value': 'cellular'}, lambda: True)
  assert joins(networkd) == []
  made.apply({'action': 'prefer', 'value': 'wifi'}, lambda: True)
  assert joins(networkd) == [('activate', SAVED)]


def test_ranking_wifi_above_cellular_also_moves_up(tmp_path, networkd):
  networkd.hear(**{'Home': -50, SAVED: -60})
  made = make(tmp_path, networkd)
  made.apply({'action': 'uplinks', 'order': ['cellular', 'bluetooth', 'wifi']}, lambda: True)
  assert joins(networkd) == []
  made.apply({'action': 'uplinks', 'order': ['bluetooth', 'wifi', 'cellular']}, lambda: True)
  assert joins(networkd) == [('activate', SAVED)]

def test_reorder_moves_up_but_never_while_android_auto_is_on(tmp_path, networkd):
  networkd.hear(**{'Home': -50, SAVED: -60})
  made = make(tmp_path, networkd)
  (tmp_path / 'aa0').touch()
  made.apply({'action': 'order', 'uuids': [PHONE, HOME]}, lambda: True)
  assert joins(networkd) == []
  (tmp_path / 'aa0').unlink()
  made.apply({'action': 'order', 'uuids': [PHONE, HOME]}, lambda: True)
  assert joins(networkd) == [('activate', SAVED)]


def test_moving_up_waits_for_android_auto(tmp_path):
  car = tmp_path / 'aa0'
  assert network_prefs.may_roam(car)
  car.touch()
  assert not network_prefs.may_roam(car)


def test_a_background_move_stands_the_hotspot_down_when_set_to(tmp_path, networkd, pauses):
  pause_when_joining(tmp_path)
  works = []
  networkd.now['ssid'] = SAVED
  network_prefs.move_to(HOME, lambda: True, make(tmp_path, networkd), spawn=works.append)
  assert pauses == [] and len(works) == 1  # nothing happens on the caller's thread
  works[0]()
  assert pauses == ['pause', 'resume'] and joins(networkd) == [('activate', 'Home')]


def test_a_background_move_rechecks_after_the_pause_and_logs_a_failure(tmp_path, networkd, monkeypatch):
  works, logged = [], []
  from openpilot.common.swaglog import cloudlog
  monkeypatch.setattr(cloudlog, 'exception', logged.append)
  made, car = make(tmp_path, networkd), tmp_path / 'aa0'
  network_prefs.move_to(HOME, lambda: False, made, spawn=works.append)
  car.touch()
  network_prefs.move_to(HOME, lambda: True, made, spawn=works.append)
  for work in works:
    work()
  assert joins(networkd) == [] and logged == ['wifi_move_failed'] * 2
  car.unlink()
  networkd.refuse = {'Home'}
  network_prefs.move_to(HOME, lambda: True, made, spawn=lambda work: work())
  assert len(logged) == 3


def test_a_saved_wifi_cellular_choice_upgrades_with_the_hotspot_ranked_last(tmp_path):
  network_prefs.atomic_json(network_prefs.prefs_path(tmp_path), {'prefer': 'cellular', 'pauseHotspot': True, 'parkedOnly': [PHONE]})
  assert network_prefs.read_prefs(tmp_path) == {'order': ['cellular', 'wifi', 'bluetooth'], 'pauseHotspot': True, 'parkedOnly': [PHONE]}


def test_ranking_the_bluetooth_hotspot_keeps_the_wifi_cellular_route_cost(tmp_path, networkd):
  made = make(tmp_path, networkd)
  snapshot = made.apply({'action': 'uplinks', 'order': ['bluetooth', 'cellular', 'wifi']}, lambda: True)
  assert snapshot['order'] == ['bluetooth', 'cellular', 'wifi'] and snapshot['prefer'] == 'cellular'
  assert (HOME, {'route-metric': 2000}) in changes(networkd)
  assert made.apply({'action': 'prefer', 'value': 'wifi'}, lambda: True)['order'] == ['bluetooth', 'wifi', 'cellular']
  for bad in (['wifi', 'cellular'], ['wifi', 'wifi', 'bluetooth'], 'wifi', ['wifi', 'cellular', {}], ['wifi', 'cellular', 'bluetooth', 'bluetooth']):
    with pytest.raises(ValueError):
      made.apply({'action': 'uplinks', 'order': bad}, lambda: True)
  assert network_prefs.read_prefs(tmp_path)['order'] == ['bluetooth', 'wifi', 'cellular']


def test_cellular_switch_uses_the_existing_setting_and_changes_need_park(tmp_path, networkd):
  made = make(tmp_path, networkd)
  made.apply({'action': 'cellular', 'value': False}, lambda: True)
  made.params.put_bool.assert_called_once_with('CellularDisabled', True)
  with pytest.raises(PermissionError):
    made.apply({'action': 'pauseHotspot', 'value': True}, lambda: False)
  assert changes(networkd) == [] and network_prefs.read_prefs(tmp_path)['pauseHotspot'] is False


def test_scan_join_connect_and_forget(tmp_path, networkd):
  now = time.monotonic()
  networkd.on_scan = lambda: networkd.now.update(scanned=now, heard=[
    [name, dbm, flags, now] for name, dbm, flags in (('Home', -52, '[WPA2-PSK-CCMP][ESS]'), ('Guest: Wi-Fi', -57, '[ESS]'),
                                                     ('Office', -61, '[WPA2-PSK-CCMP][ESS]'), ('Office', -90, '[WPA2-PSK-CCMP][ESS]'),
                                                     ('Corp', -70, '[WPA2-EAP-CCMP][ESS]'), ('TheGalaxy-1234', -46, '[WPA2-PSK-CCMP][ESS]'))])
  made = make(tmp_path, networkd)
  assert made.apply({'action': 'scan'}, lambda: True)['available'] == [
    {'ssid': 'Guest: Wi-Fi', 'signal': 72, 'security': 'open'},
    {'ssid': 'Office', 'signal': 65, 'security': 'wpa'},
    {'ssid': 'Corp', 'signal': 50, 'security': 'unsupported'},
  ]
  made.apply({'action': 'join', 'ssid': 'Office', 'password': 'correct-password', 'hidden': False}, lambda: True)
  made.apply({'action': 'connect', 'uuid': PHONE}, lambda: True)
  assert joins(networkd) == [('connect', 'Office', 'correct-password', False), ('activate', SAVED)]
  snapshot = made.apply({'action': 'forget', 'uuid': PHONE}, lambda: True)
  assert ('forget', SAVED) in networkd.calls and [n['uuid'] for n in snapshot['networks']] == [HOME]
  with pytest.raises(ValueError):
    made.apply({'action': 'join', 'ssid': 'Office', 'password': 'short'}, lambda: True)


@pytest.mark.parametrize('stuck', [False, True])
def test_a_failed_join_pauses_the_hotspot_and_gives_up_in_time(tmp_path, networkd, pauses, stuck):
  pause_when_joining(tmp_path)
  networkd.stuck, networkd.refuse = stuck, set() if stuck else {'Office'}
  with pytest.raises(ValueError):
    make(tmp_path, networkd).apply({'action': 'join', 'ssid': 'Office', 'password': 'wrong-password'}, lambda: True)
  assert pauses == ['pause', 'resume'] and (('cancel',) in networkd.calls) is stuck


def test_join_refuses_when_the_hotspot_stays_up(tmp_path, networkd, pauses, monkeypatch):
  pause_when_joining(tmp_path)
  monkeypatch.setattr(network_prefs.hotspot, 'request_pause', lambda seconds: pauses.append('pause'))
  ticks = iter(range(0, 100, 5))
  with pytest.raises(ValueError):
    make(tmp_path, networkd, clock=lambda: next(ticks)).apply({'action': 'connect', 'uuid': PHONE}, lambda: True)
  assert pauses == ['pause', 'resume'] and joins(networkd) == []


def test_a_hotspot_client_gets_an_answer_before_the_join_runs(tmp_path, networkd):
  jobs = []
  made = make(tmp_path, networkd, spawn=jobs.append)
  accepted = made.apply({'action': 'connect', 'uuid': PHONE}, lambda: True, background=True)
  assert accepted['lastJoin'] == {'ssid': SAVED, 'state': 'joining', 'error': ''} and joins(networkd) == []
  with pytest.raises(FileExistsError):
    made.apply({'action': 'forget', 'uuid': PHONE}, lambda: True)
  jobs.pop()()
  assert joins(networkd) == [('activate', SAVED)]
  assert made.snapshot(True)['lastJoin'] == {'ssid': SAVED, 'state': 'joined', 'error': ''}


def test_a_failed_background_join_keeps_the_reason(tmp_path, networkd):
  jobs = []
  networkd.refuse = {'Office'}
  made = make(tmp_path, networkd, spawn=jobs.append)
  made.apply({'action': 'join', 'ssid': 'Office', 'password': 'wrong-password'}, lambda: True, background=True)
  jobs.pop()()
  last = made.snapshot(True)['lastJoin']
  assert last['state'] == 'failed' and 'password' in last['error']


def test_only_hotspot_addresses_count_as_hotspot_clients():
  assert network_prefs.via_hotspot('172.31.254.23')
  assert not network_prefs.via_hotspot('192.168.1.20') and not network_prefs.via_hotspot('127.0.0.1') and not network_prefs.via_hotspot('bad')


def test_join_leaves_the_hotspot_up_when_the_pause_is_off(tmp_path, networkd, pauses):
  make(tmp_path, networkd).apply({'action': 'connect', 'uuid': PHONE}, lambda: True)
  assert pauses == [] and joins(networkd) == [('activate', SAVED)]
