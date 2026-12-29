import json
import socket
from unittest.mock import patch

import pytest

from openpilot.system.ui.lib import wifi_manager as wifi


@pytest.fixture
def client():
  with patch.object(wifi, 'Params', None):
    manager = wifi.WifiManager()
  local, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
  with local, peer:
    local.setblocking(False)
    peer.settimeout(1)
    manager._sock = local
    yield manager, peer


def test_network_transitions(client):
  manager, peer = client
  events = []
  manager.add_callbacks(activated=lambda: events.append('joined'), disconnected=lambda: events.append('lost'))
  manager.activate_connection('home')
  assert json.loads(peer.recv(1024)) == ['activate', 'home']
  peer.send(b'{"seen":0,"ssid":"old","connected":true}')
  manager.process_callbacks()
  assert manager.connecting_to_ssid == 'home' and not events
  peer.send(b'{"seen":1,"ssid":"home","connected":true,"ip":"192.168.1.2","metered":2}')
  manager.process_callbacks()
  assert manager.connected_ssid == 'home' and events == ['joined']
  assert manager.ipv4_address == '192.168.1.2' and manager.current_network_metered == wifi.MeteredType.NO
  peer.close()
  manager.process_callbacks()
  assert manager.wifi_state == wifi.WifiState() and not manager.ipv4_address
  assert events == ['joined', 'lost']


def test_password_retry_and_forget(client):
  manager, peer = client
  auth, forgotten = [], []
  manager.add_callbacks(need_auth=auth.append, forgotten=forgotten.append)
  manager.connect_to_network('home', 'testpassword', hidden=True)
  assert json.loads(peer.recv(1024)) == ['connect', 'home', 'testpassword', True]
  for _ in range(2):
    peer.send(b'{"seen":1,"wrong_password":"home"}')
    manager.process_callbacks()
  assert auth == ['home']
  manager.forget_connection('home')
  assert json.loads(peer.recv(1024)) == ['forget', 'home']
  peer.send(b'{"seen":2}')
  manager.process_callbacks()
  assert forgotten == ['home']


def test_scan_and_hotspot(client):
  manager, peer = client
  peer.send(b'{"networks":[["a","-90","[ESS]","home"],["b","-40","[WPA2-PSK]","home"]]}')
  manager.process_callbacks()
  assert manager.networks == [wifi.Network('home', 100, wifi.SecurityType.WPA, False)]
  manager.set_ipv4_forward(True)
  manager.set_tethering_active(True)
  assert json.loads(peer.recv(1024)) == ['hotspot', True, 'weedle', True]
  manager.stop()
  assert peer.recv(1024) == b''
