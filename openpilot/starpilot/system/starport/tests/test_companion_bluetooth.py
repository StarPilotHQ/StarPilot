"""Actual owner and daemon imports with hardware operations replaced by fakes."""
import threading
import time
from types import SimpleNamespace
import unittest

from unittest.mock import Mock, patch

import pytest
from openpilot.starpilot.bluetooth.owner import BluetoothRejected as Rejected
from openpilot.starpilot.system.starport.bluetooth_bridge import SharedBluetoothOwner as OwnerMethods
from openpilot.starpilot.system.starport import daemon

CAR = '02:00:00:00:00:01'
ADAPTER = '02:00:00:00:00:02'
HFP = '0000111e-0000-1000-8000-00805f9b34fb'
SESSION = ('galaxy', 'live-proof')

class CompanionTests(unittest.TestCase):
  def setUp(self):
    self.state: dict = {'parked': True, 'valid': True, 'enabled': True, 'selected': ADAPTER}
    self.devices: dict[str, dict] = {CAR: {'address': CAR, 'path': '/org/bluez/hci0/dev_00_92_A5_2F_68_32',
      'paired': True, 'connected': False, 'uuids': [HFP]},
      ADAPTER: {'address': ADAPTER, 'path': '/org/bluez/hci0/dev_50_5A_65_8B_8B_82',
      'paired': True, 'connected': True, 'uuids': []}}
    self.calls = []
    self.hook = lambda: None
    self.owner = OwnerMethods.__new__(OwnerMethods)
    self.owner.lock = threading.RLock()
    self.owner.parked = lambda: self.state['parked']
    self.owner.session_valid = lambda session: session == SESSION and self.state['valid']
    self.owner.companion_devices = {}
    self.forgotten = []
    self.client = SimpleNamespace(adapter_identity=lambda: ('/org/bluez/hci0', {'Powered': True}, ':1.5'),
      _objects=dict, _devices=lambda objects: list(self.devices.values()),
      operation=lambda operation, address: self.forgotten.append((operation, address)))
    self.owner._client = Mock(side_effect=lambda: self.client)
    def call(*args, **kwargs):
      self.calls.append((args, kwargs))
      self.hook()
      self.devices[CAR]['connected'] = args[2] == 'ConnectProfile'
    self.phone = SimpleNamespace(device=lambda address: self.devices.get(address), _call=call)
    self.lease = Mock(phone=self.phone, receiver=ADAPTER, session=None, released=False,
      adapter_path='/org/bluez/hci0', bluez_sender=':1.5', device_path=self.devices[ADAPTER]['path'], enabled=lambda: self.state['enabled'],
      selected_receiver=lambda: self.state['selected'])
    self.owner.phone_lease = self.lease
    self.owner.snapshot = Mock(side_effect=lambda session: {'version': 1, 'available': True, 'parked': self.state['parked'],
      'powered': True, 'discovering': False, 'errorCode': None, 'pairing': None,
      'devices': [{'address': address, 'connected': device['connected']} for address, device in self.devices.items()]})

  def test_explicit_car_hfp_admission_and_disconnect_preserve_adapter_and_lease(self):
    self.assertFalse(self.owner.companion_accepts(CAR))
    def callback(): self.assertTrue(self.owner.companion_accepts(CAR))
    self.hook = callback
    result = self.owner.companion_action('connect', CAR, SESSION)
    assert result is not None
    self.assertEqual(self.calls[0], ((self.devices[CAR]['path'], 'org.bluez.Device1', 'ConnectProfile', 's', (HFP,)), {'timeout': 12.0}))
    self.assertTrue(result['devices'][0]['connected'])
    self.assertIs(self.owner.phone_lease, self.lease)
    self.owner.companion_action('disconnect', CAR, SESSION)
    self.assertEqual(self.calls[1][0][2], 'Disconnect')
    self.assertFalse(self.owner.companion_accepts(CAR))
    self.assertTrue(self.devices[ADAPTER]['connected'])
    self.assertFalse(self.lease.released)

  def test_selected_adapter_and_unpaired_or_foreign_peers_never_change_radio(self):
    for address, alteration in [(ADAPTER, {}), (CAR, {'paired': False}),
                                (CAR, {'path': '/org/bluez/hci1/dev_car'})]:
      before = dict(self.devices[address])
      self.devices[address].update(alteration)
      with self.assertRaises(Rejected):
        self.owner.companion_action('connect', address, SESSION)
      self.devices[address] = before
    self.assertEqual(self.calls, [])
    self.assertEqual(self.owner.companion_devices, {})

  def test_accessory_connect_preserves_the_selected_car_and_projection(self):
    from openpilot.starpilot.system.starport.supervisor import Supervisor
    self.devices[CAR]['uuids'] = []  # HID controller, not an HFP car.
    def operation(operation, address):
      self.forgotten.append((operation, address))
      self.devices[address]['connected'] = operation == 'connect'
    self.client.operation = operation
    host = Supervisor.__new__(Supervisor)
    host.log = Mock()
    host._lock = threading.RLock()
    host.config = {'receiver_address': ADAPTER, 'companion_address': 'saved-car', 'companion_name': 'My car'}
    host._shared_bluetooth_owner = self.owner
    with patch.object(host, '_phone', return_value=self.phone), patch('openpilot.starpilot.system.starport.identity.save_config') as save:
      host.companion_bluetooth_action('connect', CAR, SESSION)
      host.companion_bluetooth_action('disconnect', CAR, SESSION)
      save.assert_not_called()
    self.assertEqual(self.forgotten, [('connect', CAR), ('disconnect', CAR)])
    self.assertEqual(host.config['companion_address'], 'saved-car')
    self.assertEqual(self.owner.companion_devices, {})
    self.assertFalse(self.lease.released)

  def test_session_pairing_and_changed_owner_are_fail_closed(self):
    alterations = [('valid', False), ('enabled', False), ('selected', CAR)]
    for key, value in alterations:
      before = self.state[key]
      self.state[key] = value
      with self.assertRaises(Rejected):
        self.owner.companion_action('connect', CAR, SESSION)
      self.state[key] = before
    self.lease.session = SESSION
    with self.assertRaises(Rejected) as error:
      self.owner.companion_action('connect', CAR, SESSION)
    self.assertEqual(error.exception.code, 'busy')
    self.assertEqual(self.calls, [])
    self.assertFalse(self.lease.released)

  def test_no_owner_is_only_fallback_case_and_unsupported_operations_stay_denied(self):
    self.owner.phone_lease = None
    self.assertIsNone(self.owner.companion_action('connect', CAR, SESSION))
    for operation in ('scan', 'pair', 'power', 'stop_scan'):
      with self.assertRaises(ValueError):
        self.owner.companion_action(operation, CAR, SESSION)
    self.assertEqual(self.calls, [])

  def test_forget_removes_another_device_while_projection_keeps_its_lease(self):
    other = '02:00:00:00:00:09'
    self.devices[other] = {'address': other, 'path': '/org/bluez/hci0/dev_old', 'paired': True, 'connected': False, 'uuids': []}
    self.owner.companion_devices[other] = self.devices[other]['path']
    result = self.owner.companion_action('forget', other, SESSION)
    self.assertIsNotNone(result)
    self.assertEqual(self.forgotten, [('forget', other)])
    self.assertNotIn(other, self.owner.companion_devices)
    self.assertFalse(self.lease.released)
    self.assertIs(self.owner.phone_lease, self.lease)

  def test_forget_never_removes_the_projection_receiver_or_foreign_devices(self):
    with self.assertRaises(Rejected) as error:
      self.owner.companion_action('forget', ADAPTER, SESSION)
    self.assertEqual(error.exception.code, 'projection_active')
    self.devices[CAR]['path'] = '/org/bluez/hci1/dev_car'
    with self.assertRaises(Rejected):
      self.owner.companion_action('forget', CAR, SESSION)
    del self.devices[CAR]
    with self.assertRaises(Rejected):
      self.owner.companion_action('forget', CAR, SESSION)
    self.assertEqual(self.forgotten, [])

  def test_forget_is_fail_closed_during_pairing_and_for_expired_sessions(self):
    self.state['valid'] = False
    with self.assertRaises(Rejected):
      self.owner.companion_action('forget', CAR, SESSION)
    self.state['valid'] = True
    self.lease.session = SESSION
    with self.assertRaises(Rejected):
      self.owner.companion_action('forget', CAR, SESSION)
    self.assertEqual(self.forgotten, [])

  def test_failed_connect_revokes_new_admission_without_releasing_projection(self):
    def failure(): raise TimeoutError('D-Bus operation timed out')
    self.hook = failure
    with self.assertRaises(TimeoutError):
      self.owner.companion_action('connect', CAR, SESSION)
    self.assertFalse(self.owner.companion_accepts(CAR))
    self.assertFalse(self.lease.released)
    self.assertIs(self.owner.phone_lease, self.lease)
    self.assertTrue(self.devices[ADAPTER]['connected'])

  def test_source_change_during_operation_does_not_claim_success(self):
    for key in ('valid',):
      self.state[key] = True
      self.hook = lambda key=key: self.state.update({key: False})
      with self.assertRaises(Rejected):
        self.owner.companion_action('connect', CAR, SESSION)
      self.assertEqual(self.owner.companion_devices, {})
      self.state[key] = True

  def test_companion_callback_revalidates_bond_path_and_projection_selection(self):
    self.owner.companion_action('connect', CAR, SESSION)
    for key, value in [('paired', False), ('path', '/org/bluez/hci0/new_device'), ('uuids', [])]:
      before = self.devices[CAR][key]
      self.devices[CAR][key] = value
      self.owner.maintain_phone_role()
      self.assertFalse(self.owner.companion_accepts(CAR))
      self.devices[CAR][key] = before
      self.owner.companion_action('connect', CAR, SESSION)
    self.state['selected'] = CAR
    self.assertFalse(self.owner.companion_accepts(CAR))

  def test_hfp_callback_never_queries_bluez_while_connect_waits_for_callback(self):
    def callback():
      original = self.phone.device
      self.phone.device = lambda address: (_ for _ in ()).throw(AssertionError('Callback queried BlueZ'))
      try:
        self.assertTrue(self.owner.companion_accepts(CAR))
      finally:
        self.phone.device = original
    self.hook = callback
    self.owner.companion_action('connect', CAR, SESSION)

  def test_saved_companion_reconnect_confirms_car_before_adapter_work(self):
    def callback(): self.assertTrue(self.owner.companion_accepts(CAR))
    self.hook = callback
    result = self.owner.prepare_companion(CAR, lambda: CAR, connect=True)
    self.assertTrue(result['connected'])
    self.assertEqual(self.calls[0][0][2:5], ('ConnectProfile', 's', (HFP,)))
    self.assertTrue(self.devices[ADAPTER]['connected'])
    self.assertFalse(self.lease.released)

  def test_saved_companion_standby_admission_and_reconnect_fail_closed(self):
    self.owner.prepare_companion(CAR, lambda: CAR)
    self.assertTrue(self.owner.companion_accepts(CAR))
    self.assertEqual(self.calls, [])
    self.owner.companion_devices.clear()
    with self.assertRaises(Rejected):
      self.owner.prepare_companion(CAR, lambda: ADAPTER, connect=True)
    self.devices[CAR]['paired'] = False
    with self.assertRaises(Rejected):
      self.owner.prepare_companion(CAR, lambda: CAR, connect=True)
    self.assertEqual(self.calls, [])
    self.assertEqual(self.owner.companion_devices, {})

  def test_saved_companion_changed_during_connect_revokes_callback(self):
    selected = [CAR]
    self.hook = lambda: selected.__setitem__(0, ADAPTER)
    with self.assertRaises(Rejected):
      self.owner.prepare_companion(CAR, lambda: selected[0], connect=True)
    self.assertFalse(self.owner.companion_accepts(CAR))
    self.assertFalse(self.lease.released)

  def test_manual_car_save_cannot_cross_receiver_change(self):
    from openpilot.starpilot.system.starport.supervisor import Supervisor
    host = Supervisor.__new__(Supervisor)
    host.log = Mock()
    host._lock = threading.RLock()
    host._thread, host._bluez = None, None
    host.config = {'receiver_address': ADAPTER, 'companion_address': '', 'companion_name': ''}
    host._shared_bluetooth_owner = self.owner
    host._phone = Mock(side_effect=lambda: self.phone)
    host._unselect_car_audio = Mock(side_effect=lambda address: None)
    self.phone.acquire = lambda: None
    self.phone.set_trusted = lambda address: None
    self.devices[CAR]['name'] = 'My car'
    replacement = '02:00:00:00:00:03'
    self.devices[replacement] = dict(self.devices[ADAPTER], address=replacement, name='New adapter', starport=True)
    started, switched = threading.Event(), threading.Event()
    saved, threads = [], []
    def change_receiver():
      started.set()
      host.select_receiver(replacement)
      switched.set()
    def during_connect():
      thread = threading.Thread(target=change_receiver)
      threads.append(thread)
      thread.start()
      self.assertTrue(started.wait(1))
      self.assertFalse(switched.wait(.05))
    self.hook = during_connect
    with patch('openpilot.starpilot.system.starport.identity.save_config', side_effect=lambda config: saved.append(dict(config))):
      host.companion_bluetooth_action('connect', CAR, SESSION)
      for thread in threads:
        thread.join(1)
        self.assertFalse(thread.is_alive())
    self.assertTrue(switched.is_set())
    self.assertEqual(saved[0]['receiver_address'], ADAPTER)
    self.assertEqual(saved[0]['companion_address'], CAR)
    self.assertEqual(saved[-1]['receiver_address'], replacement)
    self.assertEqual(saved[-1]['companion_address'], '')

  def test_manual_car_save_revalidates_source_after_action(self):
    from openpilot.starpilot.system.starport.supervisor import Supervisor
    host = Supervisor.__new__(Supervisor)
    host.log = Mock()
    host._lock = threading.RLock()
    host.config = {'receiver_address': ADAPTER, 'companion_address': '', 'companion_name': ''}
    host._shared_bluetooth_owner = self.owner
    host._phone = Mock(side_effect=lambda: self.phone)
    self.devices[CAR]['name'] = 'My car'
    # Simulate revocation immediately after the owner's connection returned.
    action = self.owner.companion_action
    def revoke_after_action(*args):
      result = action(*args)
      self.state['valid'] = False
      return result
    with patch.object(self.owner, 'companion_action', side_effect=revoke_after_action), \
         patch('openpilot.starpilot.system.starport.identity.save_config') as save:
      with self.assertRaisesRegex(RuntimeError, 'authorization changed'):
        host.companion_bluetooth_action('connect', CAR, SESSION)
      save.assert_not_called()
    self.assertEqual(host.config['companion_address'], '')

  def test_forgetting_the_selected_car_stops_its_retry_then_deletes_it(self):
    from openpilot.starpilot.system.starport.supervisor import Supervisor
    host = Supervisor.__new__(Supervisor)
    host.log = Mock()
    host._lock = threading.RLock()
    host.config = {'receiver_address': ADAPTER}
    host._shared_bluetooth_owner = self.owner
    host.auto = Mock()
    alive = {'value': True}
    host._session_alive = Mock(side_effect=lambda: alive['value'])
    host.stop = Mock(side_effect=lambda: alive.update(value=False))
    host.forget_receiver = Mock(return_value=True)
    self.owner.request = Mock(return_value={'devices': []})  # test double
    self.assertEqual(host.companion_bluetooth_action('forget', ADAPTER.lower(), SESSION), {'devices': []})
    host.auto.manual_stop.assert_called_once_with(True)
    host.stop.assert_called_once_with()
    self.owner.request.assert_called_once_with('forget', address=ADAPTER.lower())
    host.forget_receiver.assert_called_once_with(ADAPTER.lower())
    host.forget_receiver.side_effect = OSError('Cannot save config')
    with self.assertRaisesRegex(OSError, 'Cannot save config'):
      host.companion_bluetooth_action('forget', ADAPTER, SESSION)

  def test_forgetting_the_selected_car_waits_out_pairing_and_expired_sessions(self):
    from openpilot.starpilot.system.starport.supervisor import Supervisor
    host = Supervisor.__new__(Supervisor)
    host.log = Mock()
    host.config = {'receiver_address': ADAPTER}
    host._shared_bluetooth_owner = self.owner
    host.stop = Mock()
    self.lease.session = SESSION
    with self.assertRaises(Rejected) as error:
      host.companion_bluetooth_action('forget', ADAPTER, SESSION)
    self.assertEqual(error.exception.code, 'busy')
    self.lease.session = None
    self.state['valid'] = False
    with self.assertRaises(Rejected) as error:
      host.companion_bluetooth_action('forget', ADAPTER, SESSION)
    self.assertEqual(error.exception.code, 'session_expired')
    host.stop.assert_not_called()

  def daemon_call(self, operation='connect', address=CAR, valid=True, parked=True):
    supervisor = SimpleNamespace(companion_bluetooth_action=self.owner.companion_action,
      bind_source_session=lambda session: self.fail('Companion command must not rebind projection source'))
    verifier = SimpleNamespace(valid=lambda source: valid)
    request = {'command': 'bluetooth_action', 'source': SESSION[1], 'operation': operation, 'address': address}
    with patch('openpilot.common.params.Params') as params:
      params.return_value.get_bool.return_value = True
      return daemon.handle(Mock(wraps=supervisor), request, Mock(wraps=verifier), parked=lambda: parked)

  def test_daemon_returns_snapshot_or_unhandled_only_without_owner(self):
    result = self.daemon_call()
    self.assertTrue(result['handled'])
    self.assertIn('bluetooth', result)
    self.owner.phone_lease = None
    self.assertEqual(self.daemon_call(), {'handled': False})

  def test_daemon_denials_and_timeouts_never_produce_normal_owner_fallback(self):
    self.assertEqual(self.daemon_call(address=ADAPTER), {'handled': True, 'error_code': 'projection_active',
                                                         'message': 'Stop projection before changing its adapter'})
    self.lease.session = SESSION
    self.assertEqual(self.daemon_call(), {'handled': True, 'error_code': 'busy', 'message': 'Finish Android Auto pairing first'})
    self.lease.session = None
    def timeout(): raise TimeoutError('No profile reply')
    self.hook = timeout
    self.assertEqual(self.daemon_call(), {'handled': True, 'error_code': 'service_unavailable'})
    self.assertFalse(self.lease.released)

  def test_power_off_goes_through_the_owner_and_power_on_is_a_no_op(self):
    self.owner.request = Mock(return_value={'powered': False})  # test double
    self.assertEqual(self.owner.companion_power(False, SESSION), {'powered': False})
    self.owner.request.assert_called_once_with('power', enabled=False, session=SESSION)
    self.owner.request.reset_mock()
    result = self.owner.companion_power(True, SESSION)
    assert result is not None
    self.assertTrue(result['powered'])
    self.owner.request.assert_not_called()

  def test_power_refusals_and_no_lease(self):
    self.state['valid'] = False
    with self.assertRaises(Rejected) as error:
      self.owner.companion_power(False, SESSION)
    self.assertEqual(error.exception.code, 'session_expired')
    self.state['valid'] = True
    self.lease.session = SESSION
    with self.assertRaises(Rejected) as error:
      self.owner.companion_power(False, SESSION)
    self.assertEqual(error.exception.code, 'busy')
    self.lease.session = None
    self.owner.phone_lease = None
    self.assertIsNone(self.owner.companion_power(False, SESSION))

  def power_call(self, enabled=False, valid=True, parked=True):
    supervisor = SimpleNamespace(companion_power=self.owner.companion_power,
      bind_source_session=lambda session: self.fail('Companion command must not rebind projection source'))
    request = {'command': 'bluetooth_power', 'source': SESSION[1], 'enabled': enabled}
    with patch('openpilot.common.params.Params') as params:
      params.return_value.get_bool.return_value = True
      return daemon.handle(Mock(wraps=supervisor), request, Mock(wraps=SimpleNamespace(valid=lambda source: valid)), parked=lambda: parked)

  def test_daemon_power_command_requires_proof_park_and_a_boolean(self):
    self.owner.request = Mock(return_value={'powered': False})  # test double
    self.assertEqual(self.power_call(), {'handled': True, 'bluetooth': {'powered': False}})
    self.assertEqual(self.power_call(parked=False), {'handled': True, 'error_code': 'park_required'})
    with self.assertRaises(RuntimeError):
      self.power_call(valid=False)
    with self.assertRaises(ValueError):
      self.power_call(enabled='off')  # wrong type on purpose
    self.lease.session = SESSION
    self.assertEqual(self.power_call(), {'handled': True, 'error_code': 'busy', 'message': 'Finish Android Auto pairing first'})
    self.owner.phone_lease = None
    self.assertEqual(self.power_call(), {'handled': False})

  def test_daemon_requires_live_source_and_park_before_touching_owner(self):
    with self.assertRaises(RuntimeError):
      self.daemon_call(valid=False)
    self.assertEqual(self.daemon_call(parked=False), {'handled': True, 'error_code': 'park_required'})
    self.assertEqual(self.calls, [])

  def test_existing_companion_connection_remains_available_onroad(self):
    self.state["parked"] = False
    self.hook = lambda: self.state.update(parked=False)
    result = self.owner.companion_action("connect", CAR, SESSION)
    assert result is not None
    self.assertFalse(result["parked"])
    self.assertTrue(self.owner.companion_accepts(CAR))
    self.assertFalse(self.lease.released)

if __name__ == '__main__':
  unittest.main()


def adapter_host(car_uuids=(HFP,)):
  from openpilot.starpilot.system.starport.supervisor import Supervisor
  host = Supervisor.__new__(Supervisor)
  host.config = {'receiver_address': ADAPTER, 'companion_address': '', 'car_type': 'adapter', 'connection': 'wireless'}
  host._wired_car = ''
  host._pairing_until = 0.0
  host._shared_bluetooth_owner = Mock(companion_accepts=Mock(return_value=False))
  host.log = Mock()
  phone = Mock()
  phone.devices.return_value = [
    {'address': ADAPTER, 'name': 'Adapter', 'paired': True, 'connected': True, 'uuids': []},
    {'address': CAR, 'name': 'HandsFreeLink', 'paired': True, 'connected': False, 'uuids': list(car_uuids)},
  ]
  return host, phone


def test_refused_car_is_named_in_the_adapter_error():
  host, phone = adapter_host()
  assert not host._hfp_accepts(CAR.lower())
  message = host._missing_adapter_car(phone, ADAPTER)
  assert message.startswith('Pair your car too') and 'HandsFreeLink' in message
  assert host.log.call_args.kwargs == {
    'paired': [{'tail': '01', 'handsfree': True, 'connected': False, 'services': ['111e']}], 'refused_tail': '01',
    'adapter_connected': True}


def test_adapter_car_note_is_logged_only_when_it_changes():
  host, phone = adapter_host()
  host._missing_adapter_car(phone, ADAPTER)
  host._missing_adapter_car(phone, ADAPTER)
  assert host.log.call_count == 1
  phone.devices.return_value[0]['connected'] = False
  host._missing_adapter_car(phone, ADAPTER)
  assert host.log.call_count == 2 and host.log.call_args.kwargs['adapter_connected'] is False


def test_old_or_other_adapter_refusal_is_not_shown(monkeypatch):
  from openpilot.starpilot.system.starport import supervisor
  host, phone = adapter_host()
  host._hfp_accepts(CAR)
  monkeypatch.setattr(supervisor.time, 'monotonic', lambda: 10_000.0)
  assert host._missing_adapter_car(phone, ADAPTER).endswith('Tap Pair car in StarPort setup')
  host._refused_car = ('02:00:00:00:00:09', CAR, 10_000.0)
  assert host._missing_adapter_car(phone, ADAPTER).endswith('Tap Pair car in StarPort setup')


def test_accessory_without_handsfree_keeps_the_usual_error():
  host, phone = adapter_host(car_uuids=('0000110b-0000-1000-8000-00805f9b34fb',))
  assert host._missing_adapter_car(phone, ADAPTER).endswith('Tap Pair car in StarPort setup')
  assert host.log.call_args.kwargs['paired'][0]['services'] == ['110b']


def test_selected_car_or_builtin_setup_records_no_refusal():
  host, _ = adapter_host()
  host.config['companion_address'] = '02:00:00:00:00:03'
  host._hfp_accepts(CAR)
  host.config.update(companion_address='', car_type='builtin')
  host._hfp_accepts(CAR)
  assert host._refused_car[1] == ''


def test_device_list_failure_propagates():
  host, phone = adapter_host()
  phone.devices.side_effect = RuntimeError('BlueZ is not running')
  with pytest.raises(RuntimeError, match='BlueZ'):
    host._missing_adapter_car(phone, ADAPTER)


def test_adapter_car_connect_outcomes_are_logged():
  host, _ = adapter_host()
  host._companion_action = Mock(return_value=None)
  assert host.companion_bluetooth_action('connect', CAR, SESSION) is None
  assert host.log.call_args.kwargs == {'tail': '01', 'outcome': 'not_holding_bluetooth'}
  host._companion_action.side_effect = RuntimeError('Selected car connection was not confirmed')
  with pytest.raises(RuntimeError):
    host.companion_bluetooth_action('connect', CAR, SESSION)
  assert host.log.call_args.kwargs['outcome'] == 'failed'
  host.log.reset_mock()
  host._companion_action = Mock(return_value=None)
  host.companion_bluetooth_action('disconnect', CAR, SESSION)
  host.log.assert_not_called()


def adapter_supervisor(tmp_path, monkeypatch, phone):
  from openpilot.starpilot.system.starport.tests.fake_head_unit import make_identity
  from openpilot.starpilot.system.starport.tests.test_starport import make_supervisor
  sup, _ = make_supervisor(make_identity(tmp_path / 'identity'), tmp_path, monkeypatch, lambda *a, **k: None)
  sup.config.update(car_type='adapter', connection='wireless', car_profile_override='default')
  sup._phone = lambda: phone
  return sup


def car_phone(uuids=(HFP,), paired=True):
  car = {'address': CAR, 'name': 'HandsFreeLink', 'paired': paired, 'connected': False, 'uuids': list(uuids)}
  return Mock(devices=Mock(return_value=[car]), device=Mock(return_value=car))


def test_pair_car_window_saves_the_car_behind_the_adapter(tmp_path, monkeypatch):
  phone = car_phone()
  sup = adapter_supervisor(tmp_path, monkeypatch, phone)
  sup._pairing_known, sup._pairing_target = set(), 'car'
  monkeypatch.setattr(sup, 'pairing_status', lambda: {'active': True, 'approved': True, 'receiver': {'address': CAR}})
  monkeypatch.setattr(sup, 'cancel_pairing', Mock())
  sup._select_new_car()
  assert (sup.config['companion_address'], sup.config['companion_name'], sup.config['companion_learned']) == (CAR, 'HandsFreeLink', False)
  phone.set_trusted.assert_called_once_with(CAR)
  sup.cancel_pairing.assert_called_once()


@pytest.mark.parametrize('uuids, approved', [((), True), ((HFP,), False)])
def test_pair_car_window_ignores_a_device_without_hands_free_or_approval(tmp_path, monkeypatch, uuids, approved):
  sup = adapter_supervisor(tmp_path, monkeypatch, car_phone(uuids))
  sup._pairing_known, sup._pairing_target = set(), 'car'
  monkeypatch.setattr(sup, 'pairing_status', lambda: {'active': True, 'approved': approved, 'receiver': {'address': CAR}})
  sup._select_new_car()
  assert sup.config['companion_address'] == ''


def test_pairing_target_is_validated(tmp_path, monkeypatch):
  sup = adapter_supervisor(tmp_path, monkeypatch, car_phone())
  with pytest.raises(ValueError):
    sup.prepare_pairing(target='phone')
  sup.config['car_type'] = 'builtin'
  with pytest.raises(RuntimeError, match='adapter'):
    sup.prepare_pairing(target='car')


def unfocused_session(granted=None, held=60.0):
  return SimpleNamespace(focus_granted_at=granted, focus_changed_at=1.0, focus_requested_at=time.monotonic() - held,
                         car_bluetooth_address=lambda: CAR.lower())


def test_a_car_that_kept_its_own_screen_is_learned_when_paired_with_hands_free(tmp_path, monkeypatch):
  sup = adapter_supervisor(tmp_path, monkeypatch, car_phone())
  sup.log = Mock()
  sup._learn_adapter_car(unfocused_session(), sup.config['receiver_address'])
  assert (sup.config['companion_address'], sup.config['companion_learned']) == (CAR, True)
  assert CAR not in str(sup.log.call_args_list) and CAR.lower() not in str(sup.log.call_args_list)


@pytest.mark.parametrize('session, phone, receiver', [
  (unfocused_session(granted=2.0), car_phone(), None),
  (None, car_phone(), None),
  (unfocused_session(), car_phone(paired=False), None),
  (unfocused_session(), car_phone(uuids=()), None),
  (unfocused_session(), car_phone(), 'AA:BB:CC:DD:EE:99'),
])
def test_a_car_is_not_learned_without_evidence_or_after_the_adapter_changed(tmp_path, monkeypatch, session, phone, receiver):
  sup = adapter_supervisor(tmp_path, monkeypatch, phone)
  if session is None:
    session = unfocused_session(held=2.0)
  sup._learn_adapter_car(session, receiver or sup.config['receiver_address'])
  assert sup.config['companion_address'] == '' and not sup.config['companion_learned']


@pytest.mark.parametrize('learned, error', [(True, 'Pair your car too'), (False, 'refused')])
def test_only_a_learned_car_that_will_not_connect_lets_the_adapter_go_ahead(tmp_path, monkeypatch, learned, error):
  bluez = Mock()
  bluez.device.return_value = {'address': 'AA:BB:CC:DD:EE:01', 'paired': True, 'starport': True, 'uuids': []}
  bluez.devices.return_value = [{**bluez.device.return_value, 'connected': True}]
  sup = adapter_supervisor(tmp_path, monkeypatch, bluez)
  sup.config.update(companion_address=CAR, companion_name='HandsFreeLink', companion_learned=learned)
  sup._shared_bluetooth_owner = Mock(prepare_companion=Mock(side_effect=Rejected('refused')))
  with pytest.raises((RuntimeError, Rejected), match=error):
    sup._attempt(None)


def test_forgetting_the_adapter_clears_a_learned_car(tmp_path, monkeypatch):
  sup = adapter_supervisor(tmp_path, monkeypatch, car_phone())
  sup.config.update(companion_address=CAR, companion_name='HandsFreeLink', companion_learned=True)
  sup.forget_receiver(sup.config['receiver_address'])
  assert (sup.config['companion_address'], sup.config['companion_learned']) == ('', False)
