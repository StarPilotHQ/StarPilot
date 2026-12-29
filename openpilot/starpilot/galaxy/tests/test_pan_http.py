"""HTTP API tests for /api/bluetooth/pan and Bluetooth status integration."""
from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from openpilot.starpilot.bluetooth.owner import BluetoothRejected
from openpilot.starpilot.galaxy.access import GalaxyAccessOwner
from openpilot.starpilot.galaxy.server import make_server


class FakeBluetooth:
  def __init__(self):
    self.parked = True
    self.calls = []

  def snapshot(self, *, session=None):
    return {'version': 1, 'available': True, 'parked': self.parked, 'powered': True,
            'discovering': False, 'devices': [], 'errorCode': None, 'pairing': None}

  def request(self, operation, *, address=None, enabled=None, session=None, prompt_id=None, accepted=None, value=''):
    self.calls.append((operation, address))
    return self.snapshot()

  def cancel_session(self, identity):
    pass


class FakePanOwner:
  def __init__(self):
    self.parked = True
    self.enabled = False
    self.address = ''
    self.calls = []
    self.forgotten = []
    self.closed = False

  def snapshot(self):
    return {
      'version': 1,
      'enabled': self.enabled,
      'address': self.address,
      'peerName': 'iPhone' if self.enabled else '',
      'profileUuid': '11111111-2222-4333-8444-555555555555' if self.enabled else '',
      'state': 'waiting_phone' if self.enabled else 'disabled',
      'connected': False,
      'internetOk': False,
      'carryingDefault': False,
      'interface': '',
      'errorCode': None,
      'detail': '',
      'retrying': False,
      'parked': self.parked,
    }

  def enable(self, address):
    if not self.parked:
      raise BluetoothRejected('Park required', code='park_required')
    self.enabled = True
    self.address = address
    self.calls.append(('enable', address))
    return self.snapshot()

  def disable(self):
    self.enabled = False
    self.address = ''
    self.calls.append(('disable', None))
    return self.snapshot()

  def retry(self):
    if not self.enabled:
      raise BluetoothRejected('Not enabled', code='not_enabled')
    self.calls.append(('retry', None))
    return self.snapshot()

  def forget_peer(self, address):
    self.forgotten.append(address)
    if self.address == address:
      self.disable()

  def close(self):
    self.closed = True


class BluetoothPanHttpTest(unittest.TestCase):
  def setUp(self):
    temp = tempfile.TemporaryDirectory()
    self.addCleanup(temp.cleanup)
    access = GalaxyAccessOwner(Path(temp.name) / 'access')
    self.assertTrue(access.configure('password123', lambda: True))
    self.bluetooth = FakeBluetooth()
    self.pan = FakePanOwner()
    starport = Mock()
    starport.enabled.return_value = False
    self.server = make_server(port=0, owner=access, bluetooth=self.bluetooth,
                              bluetooth_pan=self.pan, starport_setup=starport, parked=lambda: self.pan.parked)
    self.worker = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
    self.worker.start()
    self.addCleanup(self.stop)

  def stop(self):
    self.server.shutdown()
    self.worker.join(timeout=2)
    self.server.server_close()

  def request(self, path, payload=None, cookie=''):
    conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
    headers = {'Cookie': cookie}
    if payload is not None:
      headers.update({'Content-Type': 'application/json', 'Origin': f'http://127.0.0.1:{self.server.server_port}'})
    try:
      conn.request('POST' if payload is not None else 'GET', path,
                   body=json.dumps(payload) if payload is not None else None, headers=headers)
      resp = conn.getresponse()
      return resp.status, json.loads(resp.read()), dict(resp.getheaders())
    finally:
      conn.close()

  def login(self):
    code, _, headers = self.request('/api/auth/login', {'password': 'password123'})
    self.assertEqual(code, 200)
    return headers['Set-Cookie'].split(';', 1)[0]

  def test_pan_endpoints_auth_validation_and_lifecycle(self):
    self.assertEqual(self.request('/api/bluetooth/pan')[0], 401)
    self.assertEqual(self.request('/api/bluetooth/pan', {'operation': 'disable'})[0], 401)
    cookie = self.login()

    code, status, _ = self.request('/api/bluetooth/status', cookie=cookie)
    self.assertEqual(code, 200)
    self.assertEqual(status['pan']['enabled'], False)

    for bad in (
      {'operation': 'enable'},
      {'operation': 'enable', 'address': 'bad'},
      {'operation': 'disable', 'address': 'AA:BB:CC:DD:EE:FF'},
      {'operation': 'unknown'},
    ):
      self.assertEqual(self.request('/api/bluetooth/pan', bad, cookie)[0], 400)

    self.pan.parked = False
    code, body, _ = self.request('/api/bluetooth/pan', {'operation': 'enable', 'address': 'AA:BB:CC:DD:EE:FF'}, cookie)
    self.assertEqual(code, 409)
    self.assertEqual(body['code'], 'park_required')

    self.pan.parked = True
    code, body, _ = self.request('/api/bluetooth/pan', {'operation': 'enable', 'address': 'aa:bb:cc:dd:ee:ff'}, cookie)
    self.assertEqual(code, 200)
    self.assertTrue(body['enabled'])
    self.assertEqual(body['address'], 'AA:BB:CC:DD:EE:FF')

    code, body, _ = self.request('/api/bluetooth/pan', {'operation': 'retry'}, cookie)
    self.assertEqual(code, 200)
    self.assertEqual(self.pan.calls[-1], ('retry', None))

    # Forgetting device via /api/bluetooth/action cleans up PAN too
    self.assertEqual(self.request('/api/bluetooth/action', {'operation': 'forget', 'address': 'AA:BB:CC:DD:EE:FF'}, cookie)[0], 200)
    self.assertEqual(self.pan.forgotten, ['AA:BB:CC:DD:EE:FF'])
    self.assertFalse(self.pan.enabled)

    # A hotspot that cannot let go (e.g. driving) never fails the Bluetooth forget itself
    with patch.object(self.pan, 'forget_peer', side_effect=BluetoothRejected('Park first', code='park_required')):
      self.assertEqual(self.request('/api/bluetooth/action', {'operation': 'forget', 'address': 'AA:BB:CC:DD:EE:FF'}, cookie)[0], 200)

    # Retired actions on /api/bluetooth/action stay 400
    self.assertEqual(self.request('/api/bluetooth/action', {'operation': 'pan_connect', 'address': 'AA:BB:CC:DD:EE:FF'}, cookie)[0], 400)


if __name__ == '__main__':
  unittest.main()
