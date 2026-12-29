"""Fake-bus and routing tests for Bluetooth PANU hotspot owner."""
from __future__ import annotations

import pytest

from openpilot.starpilot.bluetooth.owner import BluetoothRejected, BluetoothUnavailable
from openpilot.starpilot.bluetooth.pan import (
  BACKOFF_SECONDS,
  GIVEN_UP_RETRY_S,
  HEALTH_FAIL_THRESHOLD,
  HEALTH_PROBE_INTERVAL_S,
  IAP2_UUID,
  NAP_UUID,
  BluetoothPanOwner,
  PanBus,
  pan_interface_unhealthy,
  pan_uplink_active,
  read_config,
)
from openpilot.starpilot.bluetooth.radio_preference import RadioPreference


PHONE_A = 'AA:BB:CC:DD:EE:01'
PHONE_B = 'AA:BB:CC:DD:EE:02'


class FakePanBus(PanBus):
  def __init__(self) -> None:
    super().__init__()
    self.bluez_bus_owner = ':1.10'
    self.adapter_path = '/org/bluez/hci0'
    self.adapter_powered = True
    self.devices: dict[str, dict] = {}
    for address, name in ((PHONE_A, 'Pat iPhone'), (PHONE_B, 'Backup iPhone')):
      self.devices[address] = {
        'path': self.adapter_path + '/dev_' + address.replace(':', '_'),
        'name': name, 'paired': True, 'connected': address == PHONE_A, 'blocked': False,
        'uuids': (IAP2_UUID, NAP_UUID), 'has_nap': True, 'network_connected': False,
      }
    self.activations: list[str] = []
    self.deactivations: list[str] = []
    self.priorities: list[bool] = []
    self.on_activate = None
    self.bound = True
    self.closed = False

  def close(self) -> None:
    self.disconnect()
    self.closed = True

  def bluez_owner(self) -> str:
    if not self.bluez_bus_owner:
      raise BluetoothUnavailable('BlueZ is down')
    return self.bluez_bus_owner

  def bluez_state(self) -> dict:
    return {'adapter_path': self.adapter_path, 'powered': self.adapter_powered,
            'devices': {address: dict(device) for address, device in self.devices.items()}}

  def connect(self, path: str) -> None:
    self.peer_path, self.interface = path, 'bnep0'
    peer = next(peer for peer in self.devices.values() if peer['path'] == path)
    peer['network_connected'] = True
    self.activations.append(path)
    if self.on_activate is not None:
      self.on_activate(path)

  def disconnect(self) -> None:
    if self.peer_path:
      self.deactivations.append(self.peer_path)
      for peer in self.devices.values():
        if peer['path'] == self.peer_path:
          peer['network_connected'] = False
    self.reset_link()

  def lease(self, preferred: bool) -> dict:
    self.priorities.append(preferred)
    self.preferred = preferred
    return {'bound': self.bound, 'dns': ['172.20.10.1']}


def make_owner(tmp_path, *, bus=None, parked=None, clock=None, routes=None, tcp_ok=None, dns_ok=None,
               radio_on: bool = True, logs=None, supported=True, order=('wifi', 'cellular', 'bluetooth')):
  bus = bus or FakePanBus()
  now = [100.0]
  pref_path = tmp_path / 'BluetoothEnabled'
  pref_path.write_bytes(b'1' if radio_on else b'0')
  log_list = logs if logs is not None else []
  owner = BluetoothPanOwner(
    parked or (lambda: True),
    root=tmp_path,
    status_path=tmp_path / 'status.json',
    radio_preference=RadioPreference(pref_path),
    bus_factory=lambda: bus,
    routes_reader=routes or list,
    route_interface=lambda: 'bnep0',
    probe_tcp_fn=tcp_ok or (lambda iface: iface == 'bnep0'),
    probe_dns_fn=dns_ok or (lambda iface, _ns: iface == 'bnep0'),
    clock=clock or (lambda: now[0]),
    log=lambda event, **fields: log_list.append((event, fields)),
    supported=lambda: supported,
    uplink_order=lambda: list(order),
  )
  return owner, bus, now, pref_path, log_list


def test_disabled_by_default_leaves_foreign_link_alone(tmp_path):
  owner, bus, *_ = make_owner(tmp_path)
  bus.devices[PHONE_B]['network_connected'] = True
  assert owner.reconcile_once()['state'] == 'disabled'
  assert bus.devices[PHONE_B]['network_connected']
  assert not bus.activations and not bus.deactivations


def _reconcile_settled(owner: BluetoothPanOwner) -> dict:
  first = owner.reconcile_once()
  return owner.reconcile_once() if first['state'] == 'connecting' else first


def test_enable_reuses_uuid_activates_only_selected_and_disable_keeps_bond(tmp_path):
  logs = []
  owner, bus, now, _, _ = make_owner(tmp_path, logs=logs)
  snap = owner.enable(PHONE_A)
  assert snap['enabled'] is True
  assert snap['address'] == PHONE_A
  first_uuid = snap['profileUuid']
  assert first_uuid

  assert owner.reconcile_once()['state'] == 'connecting'
  state = owner.reconcile_once()
  assert state['state'] == 'active'
  assert state['carryingDefault'] is True
  assert state['internetOk'] is True
  assert state['interface'] == 'bnep0'
  assert len(bus.activations) == 1
  assert bus.activations == [bus.devices[PHONE_A]['path']]
  assert pan_uplink_active(tmp_path / 'status.json', lambda: now[0]) is True

  snap2 = owner.enable(PHONE_A)
  assert snap2['profileUuid'] == first_uuid
  assert read_config(tmp_path)['profileUuid'] == first_uuid
  owner.reconcile_once()

  off = owner.disable()
  assert off['enabled'] is False
  assert off['state'] == 'disabled'
  owner.reconcile_once()
  assert not bus.peer_path
  assert len(bus.deactivations) == 1
  assert pan_uplink_active(tmp_path / 'status.json', lambda: now[0]) is False

  serialized = repr(logs)
  assert PHONE_A not in serialized
  assert 'Pat iPhone' not in serialized
  assert 'peer-' not in serialized


def test_park_gate_and_unpaired_validation(tmp_path):
  parked = [False]
  owner, bus, _, _, _ = make_owner(tmp_path, parked=lambda: parked[0])
  with pytest.raises(BluetoothRejected) as exc:
    owner.enable(PHONE_A)
  assert exc.value.code == 'park_required'

  parked[0] = True
  bus.devices[PHONE_B]['paired'] = False
  with pytest.raises(BluetoothRejected) as exc2:
    owner.enable(PHONE_B)
  assert exc2.value.code == 'not_paired'


def test_phone_switch_and_generation_guard_cancels_stale_activation(tmp_path):
  owner, bus, _, _, _ = make_owner(tmp_path)
  owner.enable(PHONE_A)

  def supersede(_active_path):
    # Simulate user switching to PHONE_B while PHONE_A activation returns
    owner._generation += 1

  bus.on_activate = supersede
  owner.reconcile_once()
  assert bus.deactivations  # Stale activation was immediately deactivated


def test_switching_peers_and_forgetting_cleans_up_link(tmp_path):
  owner, bus, _, _, _ = make_owner(tmp_path)
  owner.enable(PHONE_A)
  _reconcile_settled(owner)
  assert bus.peer_path == bus.devices[PHONE_A]['path']

  owner.enable(PHONE_B)
  state = _reconcile_settled(owner)
  assert state['address'] == PHONE_B
  assert state['state'] == 'active'
  assert bus.peer_path == bus.devices[PHONE_B]['path']

  owner.forget_peer(PHONE_B)
  owner.reconcile_once()
  assert owner.snapshot()['enabled'] is False
  assert not bus.peer_path


def test_unpairing_in_bluez_disables_and_clears_link(tmp_path):
  owner, bus, _, _, _ = make_owner(tmp_path)
  owner.enable(PHONE_A)
  _reconcile_settled(owner)
  bus.devices[PHONE_A]['paired'] = False
  state = owner.reconcile_once()
  assert state['enabled'] is False
  assert state['state'] == 'disabled'
  assert not bus.peer_path


def test_radio_off_and_blocked_suppress_attempts_without_powering_radio(tmp_path):
  owner, bus, _, pref_path, _ = make_owner(tmp_path)
  owner.enable(PHONE_A)
  _reconcile_settled(owner)
  pref_path.write_bytes(b'0')
  state = owner.reconcile_once()
  assert state['state'] == 'radio_off'
  assert not bus.peer_path
  assert pref_path.read_bytes() == b'0'  # Never turns radio back on

  # Radio returns -> resumes cleanly
  pref_path.write_bytes(b'1')
  state = _reconcile_settled(owner)
  assert state['state'] == 'active'

  # CarOnlyKeeper blocks phone -> pauses without unblocking
  bus.devices[PHONE_A]['blocked'] = True
  state = owner.reconcile_once()
  assert state['state'] == 'waiting_phone'
  assert not bus.peer_path


def test_bluez_restart_reconcile_cleanly(tmp_path):
  owner, bus, _, _, _ = make_owner(tmp_path)
  owner.enable(PHONE_A)
  _reconcile_settled(owner)
  bus.bluez_bus_owner = ':1.88'
  bus.devices[PHONE_A]['network_connected'] = False
  state = _reconcile_settled(owner)
  assert state['state'] == 'active'
  assert len(bus.activations) == 2


def test_route_preference_dead_primary_policy_and_hysteresis(tmp_path):
  routes = [[{'dst': 'default', 'dev': 'wlan0', 'metric': 600}]]
  healthy = {'wlan0': True, 'bnep0': True}
  dns_healthy = {'bnep0': True}
  owner, bus, now, _, _ = make_owner(
    tmp_path,
    routes=lambda: routes[0],
    tcp_ok=lambda iface: healthy.get(iface, False),
    dns_ok=lambda iface, _ns: dns_healthy.get(iface, False),
  )
  owner.enable(PHONE_A)
  # Working wlan0 ranked above the hotspot -> standby without ever linking to the iPhone
  s1 = _reconcile_settled(owner)
  assert s1['state'] == 'standby'
  assert s1['connected'] is False and s1['detail'] == 'Standing by; Wi-Fi is in use.'
  assert bus.activations == []
  assert not bus.priorities

  # Dead wlan0 default route remains -> one failed check is not enough to dial
  healthy['wlan0'] = False
  assert owner.reconcile_once()['state'] == 'standby'
  assert bus.activations == []
  # Promote PAN after confirming the primary is down.
  assert owner.reconcile_once()['state'] == 'connecting'
  s2 = owner.reconcile_once()
  assert s2['state'] == 'active'
  assert s2['carryingDefault'] is True
  assert bus.priorities == [False, True]

  # Primary wlan0 recovers -> policy removed and the iPhone link dropped, back to standby
  healthy['wlan0'] = True
  s3 = owner.reconcile_once()
  assert s3['state'] == 'standby'
  assert s3['carryingDefault'] is False
  assert not bus.peer_path and len(bus.deactivations) == 1
  assert not bus.preferred

  # Primary dead again, PAN DNS fails -> hysteresis requires HEALTH_FAIL_THRESHOLD failures
  healthy['wlan0'] = False
  owner.reconcile_once()
  owner.reconcile_once()
  s4 = owner.reconcile_once()
  assert s4['state'] == 'active'
  now[0] += HEALTH_PROBE_INTERVAL_S + 1
  assert owner.reconcile_once()['state'] == 'active'  # Single probe blip shouldn't flap

  dns_healthy['bnep0'] = False
  for _ in range(HEALTH_FAIL_THRESHOLD):
    now[0] += HEALTH_PROBE_INTERVAL_S + 1
    s5 = owner.reconcile_once()
  assert s5['state'] == 'error'
  assert s5['errorCode'] == 'internet_unavailable'
  assert s5['carryingDefault'] is False
  assert pan_interface_unhealthy('bnep0', tmp_path / 'status.json', lambda: now[0]) is True


@pytest.mark.parametrize('order, up, expected', [
  (['bluetooth', 'wifi', 'cellular'], {'wlan0', 'ppp0'}, 'active'),    # ranked first: used whenever the iPhone is there
  (['wifi', 'bluetooth', 'cellular'], {'ppp0'}, 'active'),             # above cellular, Wi-Fi absent
  (['wifi', 'bluetooth', 'cellular'], {'wlan0', 'ppp0'}, 'standby'),   # below working Wi-Fi
  (['wifi', 'cellular', 'bluetooth'], {'ppp0'}, 'standby'),            # last: cellular covers it
  (['bluetooth', 'wifi', 'cellular'], {'eth0'}, 'standby'),            # Ethernet always outranks the hotspot
])
def test_ranking_decides_when_the_hotspot_carries_traffic(tmp_path, order, up, expected):
  metrics = {'wlan0': 600, 'ppp0': 1000, 'eth0': 100}
  routes = [{'dst': 'default', 'dev': dev, 'metric': metrics[dev]} for dev in sorted(up)]
  owner, bus, *_ = make_owner(tmp_path, routes=lambda: routes, tcp_ok=lambda iface: iface in up or iface == 'bnep0',
                              order=order)
  owner.enable(PHONE_A)
  state = _reconcile_settled(owner)
  assert state['state'] == expected
  if expected == 'active':
    assert state['carryingDefault'] is True and len(bus.activations) == 1
    assert bus.priorities == [False, True]
  else:
    assert bus.activations == []


def test_an_attempt_the_iphone_drops_backs_off_instead_of_redialing(tmp_path):
  logs = []
  parked = [True]
  owner, bus, now, *_ = make_owner(tmp_path, logs=logs, parked=lambda: parked[0])
  bus.on_activate = lambda _path: bus.devices[PHONE_A].update(network_connected=False)
  owner.enable(PHONE_A)
  assert owner.reconcile_once()['state'] == 'connecting'
  dropped = owner.reconcile_once()
  assert dropped['state'] == 'error' and dropped['errorCode'] == 'hotspot_unavailable' and dropped['retrying'] is True
  assert 'Allow Others to Join' in dropped['detail']
  for _ in range(5):
    owner.reconcile_once()
  assert len(bus.activations) == 1

  gaps = []
  for delay in BACKOFF_SECONDS[:-1]:
    now[0] += delay - 0.5
    owner.reconcile_once()
    attempts = len(bus.activations)
    now[0] += 1.0
    owner.reconcile_once()
    owner.reconcile_once()
    gaps.append(len(bus.activations) - attempts)
  assert gaps == [1] * (len(BACKOFF_SECONDS) - 1)
  assert sum(event == 'bt_pan_attempt_dropped' for event, _ in logs) == 1  # logged once per streak, not per retry

  # One last try after the longest wait, then the iPhone is left alone: every try flashes its hotspot indicator.
  now[0] += BACKOFF_SECONDS[-1] + 1
  owner.reconcile_once()
  owner.reconcile_once()
  assert len(bus.activations) == len(BACKOFF_SECONDS) + 1
  given_up = owner.reconcile_once()
  assert given_up['state'] == 'error' and given_up['retrying'] is False and 'within the hour' in given_up['detail']
  tries = len(BACKOFF_SECONDS) + 1
  now[0] += GIVEN_UP_RETRY_S - 1
  owner.reconcile_once()
  assert len(bus.activations) == tries

  # Overnight: one quiet try an hour, each refusal going straight back to waiting, and no Retry needed.
  for _ in range(3):
    now[0] += 2
    owner.reconcile_once()
    owner.reconcile_once()
    tries += 1
    assert len(bus.activations) == tries
    assert owner.reconcile_once()['retrying'] is False
    now[0] += GIVEN_UP_RETRY_S / 2
    owner.reconcile_once()
    assert len(bus.activations) == tries
    now[0] += GIVEN_UP_RETRY_S / 2 - 2

  # A new drive, the iPhone reconnecting over Bluetooth, and Retry each earn a fresh try at once.
  now[0] += 60
  parked[0] = False
  owner.reconcile_once()
  assert len(bus.activations) == tries + 1
  bus.devices[PHONE_A]['connected'] = False
  owner.reconcile_once()
  bus.devices[PHONE_A]['connected'] = True
  owner.reconcile_once()
  assert len(bus.activations) == tries + 2
  owner.retry()
  owner.reconcile_once()
  assert len(bus.activations) == tries + 3

  # Once the phone accepts, the next refusal starts from the shortest wait again.
  bus.on_activate = None
  owner.retry()
  assert _reconcile_settled(owner)['state'] == 'active'
  assert owner._failed_attempts == 0



def test_actionable_failures_backoff_and_manual_retry(tmp_path):
  owner, bus, now, _, _ = make_owner(tmp_path)
  owner.enable(PHONE_A)

  # Missing NAP capability -> hotspot_unavailable with bounded exponential backoff
  bus.devices[PHONE_A]['has_nap'] = False
  s1 = owner.reconcile_once()
  assert s1['state'] == 'error'
  assert s1['errorCode'] == 'hotspot_unavailable'
  assert s1['retrying'] is True

  # Before backoff expires, no new activation attempt
  bus.devices[PHONE_A]['has_nap'] = True
  s2 = owner.reconcile_once()
  assert s2['retrying'] is True
  assert bus.activations == []

  # Manual retry clears backoff immediately
  owner.retry()
  s3 = _reconcile_settled(owner)
  assert s3['state'] == 'active'
  assert len(bus.activations) == 1

  owner.disable()
  owner.reconcile_once()
  owner.enable(PHONE_A)
  bus.bound = False
  assert owner.reconcile_once()['state'] == 'connecting'
  now[0] += 30
  assert owner.reconcile_once()['state'] == 'connecting'
  now[0] += 16
  failed = owner.reconcile_once()
  assert (failed['state'], failed['errorCode']) == ('error', 'address_failed')
  assert not bus.peer_path


def test_reboot_recovery_with_persisted_config(tmp_path):
  bus = FakePanBus()
  owner1, _, _, _, _ = make_owner(tmp_path, bus=bus)
  owner1.enable(PHONE_A)
  saved_uuid = owner1.snapshot()['profileUuid']
  owner1.close()

  # Simulate reboot into new owner instance with same storage root
  bus2 = FakePanBus()
  owner2, _, _, _, _ = make_owner(tmp_path, bus=bus2)
  assert owner2.snapshot()['enabled'] is True
  assert owner2.snapshot()['profileUuid'] == saved_uuid
  state = _reconcile_settled(owner2)
  assert state['state'] == 'active'
  owner2.close()


def test_missing_phone_recovers_without_losing_selection(tmp_path):
  owner, bus, *_ = make_owner(tmp_path)
  selected = owner.enable(PHONE_A)
  phone = bus.devices.pop(PHONE_A)
  assert owner.reconcile_once()['state'] == 'waiting_phone'
  bus.devices[PHONE_A] = phone
  assert _reconcile_settled(owner)['profileUuid'] == selected['profileUuid']
  assert bus.peer_path == bus.devices[PHONE_A]['path']


def test_paired_android_cannot_enable_iphone_hotspot(tmp_path):
  owner, bus, *_ = make_owner(tmp_path)
  bus.devices[PHONE_A]['uuids'] = (NAP_UUID,)
  with pytest.raises(BluetoothRejected) as error:
    owner.enable(PHONE_A)
  assert error.value.code == 'not_iphone'
  assert not owner.snapshot()['enabled']


def test_handoff_waits_for_kernel_route(tmp_path):
  owner, _, *_ = make_owner(tmp_path)
  owner.enable(PHONE_A)
  owner.route_interface = lambda: 'spuplink0'
  assert not _reconcile_settled(owner)['carryingDefault']
  owner.route_interface = lambda: 'bnep0'
  assert owner.reconcile_once()['carryingDefault']


def test_disable_while_activation_is_blocked(tmp_path):
  from concurrent.futures import ThreadPoolExecutor
  from threading import Event

  owner, bus, *_ = make_owner(tmp_path)
  owner.enable(PHONE_A)
  started, finish = Event(), Event()

  def wait_for_disable(_path):
    started.set()
    assert finish.wait(5)

  bus.on_activate = wait_for_disable
  with ThreadPoolExecutor(max_workers=2) as pool:
    pending = pool.submit(owner.reconcile_once)
    assert started.wait(2)
    try:
      assert not pool.submit(owner.disable).result(timeout=2)['enabled']
      assert owner.snapshot()['state'] == 'disabled'
    finally:
      finish.set()
    assert not pending.result(timeout=2)['enabled']
  owner.reconcile_once()
  assert not bus.peer_path


def test_fifo_status_is_ignored(tmp_path):
  import os
  status = tmp_path / 'status.json'
  os.mkfifo(status)
  assert not pan_uplink_active(status)


def test_dbus_only_connects_and_disconnects_the_pan_profile(monkeypatch):
  from openpilot.starpilot.bluetooth.pan import BLUEZ, NETWORK1_IFACE

  bus = PanBus()
  path = '/org/bluez/hci0/dev_AA_BB_CC_DD_EE_01'
  calls = []

  def call(*args, **kwargs):
    calls.append(args)
    return ('bnep0',) if args[3] == 'Connect' else ()

  monkeypatch.setattr(bus, '_call', call)
  bus.connect(path)
  assert (bus.peer_path, bus.interface) == (path, 'bnep0')
  bus.disconnect()
  assert (bus.peer_path, bus.interface) == ('', '')
  assert calls == [(BLUEZ, path, NETWORK1_IFACE, 'Connect', 's', ('nap',)), (BLUEZ, path, NETWORK1_IFACE, 'Disconnect')]


def test_external_forget_reaches_running_owner(tmp_path):
  from openpilot.starpilot.bluetooth.pan import forget_saved_peer
  owner, bus, *_ = make_owner(tmp_path)
  owner.enable(PHONE_A)
  _reconcile_settled(owner)
  forget_saved_peer(PHONE_A, tmp_path)
  assert not owner.reconcile_once()['enabled']
  assert not read_config(tmp_path)['profileUuid']


@pytest.mark.parametrize('enabled,delay', [(False, None), (True, HEALTH_PROBE_INTERVAL_S)])
def test_stable_worker_waits_for_probe_interval_or_user_action(tmp_path, enabled, delay):
  from unittest.mock import Mock

  owner, bus, *_ = make_owner(tmp_path)
  if enabled:
    owner.enable(PHONE_A)
    _reconcile_settled(owner)
  bus.bluez_owner = Mock(wraps=bus.bluez_owner)
  owner._wake.wait = Mock(side_effect=lambda timeout: owner._stop.set())
  owner._run()
  owner._wake.wait.assert_called_once_with(delay)
  assert bus.bluez_owner.call_count == int(enabled)


def test_failing_reconcile_logs_once_until_it_recovers(tmp_path):
  from unittest.mock import Mock
  owner, _bus, *_, logs = make_owner(tmp_path)
  passes = iter([OSError('bus'), OSError('bus'), OSError('bus'), None, OSError('bus')])

  def reconcile():
    error = next(passes)
    if error is not None:
      raise error
    return {'connected': False}
  owner.reconcile_once = reconcile
  waits = []
  owner._wake.wait = Mock(side_effect=lambda timeout: waits.append(timeout) or len(waits) == 5 and owner._stop.set())
  owner._run()
  assert [fields for event, fields in logs if event == 'bt_pan_reconcile_error'] == [{'error': 'OSError'}] * 2


def test_close_wakes_an_idle_worker(tmp_path):
  from threading import Event

  owner, _, *_ = make_owner(tmp_path)
  idle = Event()
  wait = owner._wake.wait

  def waiting(timeout=None):
    idle.set()
    return wait(timeout)

  owner._wake.wait = waiting
  owner.start()
  assert idle.wait(1)
  owner.close()
  assert owner._thread is not None and not owner._thread.is_alive()
  assert not (tmp_path / 'status.json').exists()


def test_retry_delay_is_bounded_after_many_failures(tmp_path):
  owner, _, now, *_ = make_owner(tmp_path)
  owner._failed_attempts = 10000
  owner._advance_backoff('hotspot_unavailable', 'Waiting', '')
  assert owner._next_attempt_at == now[0] + BACKOFF_SECONDS[-1]


@pytest.mark.parametrize('updated, interface, expected', [
  (100, 'bnep0', True),
  (65, 'bnep0', False),
  (105, 'bnep0', False),
  (10**500, 'bnep0', False),
  (100, 'wlan0', False),
  (100, ['bnep0'], False),
])
def test_status_needs_a_fresh_bluetooth_interface(tmp_path, updated, interface, expected):
  from openpilot.starpilot.galaxy.hotspot import atomic_json

  status = tmp_path / 'status.json'
  atomic_json(status, {'updated': updated, 'interface': interface, 'carryingDefault': True, 'internetOk': True})
  assert pan_uplink_active(status, lambda: 100) is expected


def test_a_kernel_without_bnep_says_so_instead_of_blaming_the_iphone(tmp_path):
  from openpilot.starpilot.bluetooth.pan import bnep_supported
  assert bnep_supported(tmp_path / 'bnep') is False
  (tmp_path / 'bnep').write_text('')
  assert bnep_supported(tmp_path / 'bnep') is True
  owner, bus, *_ = make_owner(tmp_path, supported=False)
  assert owner.snapshot()['supported'] is False
  with pytest.raises(BluetoothRejected) as error:
    owner.enable(PHONE_A)
  assert error.value.code == 'unsupported'
  # A hotspot turned on before the kernel lost support reports it rather than "Allow Others to Join".
  owner._save_config({'version': 1, 'enabled': True, 'address': PHONE_A, 'profileUuid': '11111111-2222-4333-8444-555555555555'})
  state = owner.reconcile_once()
  assert (state['state'], state['errorCode']) == ('error', 'unsupported')
