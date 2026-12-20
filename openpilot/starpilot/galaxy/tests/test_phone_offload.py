import http.client
import json
import threading
from unittest.mock import Mock, patch

import pytest


@pytest.fixture(autouse=True)
def _announce_in_tmp(tmp_path, monkeypatch):
  monkeypatch.setenv("STARPILOT_PHONE_ANNOUNCE_PATH", str(tmp_path / "announce.json"))

from openpilot.starpilot.galaxy.access import GalaxyAccessOwner
from openpilot.starpilot.galaxy.companion import CompanionRegistry
from openpilot.starpilot.galaxy.phone_offload import PhoneOffloadSettings
from openpilot.starpilot.galaxy.server import make_server


class FakeParams:
  def __init__(self):
    self.values = {}

  def get(self, key):
    return self.values.get(key)

  def get_bool(self, key):
    return self.values.get(key) == "1"

  def put(self, key, value):
    self.values[key] = value

  def put_bool(self, key, value):
    self.values[key] = "1" if value else "0"


def test_app_address_is_stored():
  params = FakeParams()
  result = PhoneOffloadSettings(params).apply({"enabled": True, "host": "172.20.10.2:5601"}, "192.168.1.9")
  assert result == {"enabled": True, "host": "172.20.10.2:5601", "source": "app"}
  assert params.values == {"PhoneOffloadHost": "172.20.10.2:5601", "PhoneOffload": "1"}


def test_peer_address_is_the_fallback_and_port_defaults():
  params = FakeParams()
  result = PhoneOffloadSettings(params).apply({"enabled": True}, "192.168.10.50")
  assert result == {"enabled": True, "host": "192.168.10.50:5601", "source": "peer"}
  assert PhoneOffloadSettings(params).apply({"enabled": True, "host": "192.168.10.51"}, "10.0.0.1")["host"] == "192.168.10.51:5601"


def test_off_keeps_the_last_address():
  params = FakeParams()
  settings = PhoneOffloadSettings(params)
  settings.apply({"enabled": True, "host": "192.168.10.50:5601"}, "")
  assert settings.apply({"enabled": False}, "") == {"enabled": False, "host": "192.168.10.50:5601"}
  assert params.values["PhoneOffload"] == "0"


@pytest.mark.parametrize("payload,peer", [
  ({"enabled": "yes"}, "192.168.10.5"), ({}, "192.168.10.5"), ({"enabled": True, "host": "8.8.8.8:5601"}, ""),
  ({"enabled": True, "host": "127.0.0.1:5601"}, ""), ({"enabled": True, "host": "192.168.10.5:0"}, ""),
  ({"enabled": True, "host": "192.168.10.5:70000"}, ""), ({"enabled": True, "host": "phone.local"}, ""),
  ({"enabled": True, "host": "0.0.0.0"}, ""), ({"enabled": True}, "::1"), ({"enabled": True}, "8.8.4.4"),
])
def test_bad_requests_change_nothing(payload, peer):
  params = FakeParams()
  with pytest.raises(ValueError):
    PhoneOffloadSettings(params).apply(payload, peer)
  assert params.values == {}


def test_route_needs_a_local_session(tmp_path):
  access = GalaxyAccessOwner(tmp_path / 'access')
  access.configure('password123', lambda: True)
  offload = Mock()
  offload.apply.side_effect = lambda payload, peer: {'enabled': True} if payload.get('enabled') else (_ for _ in ()).throw(ValueError('bad'))
  aa = Mock()
  aa.enabled.return_value = False
  server = make_server(port=0, owner=access, companion=CompanionRegistry(tmp_path / 's', tmp_path / 'l', tmp_path / 't'),
                       parked=Mock(return_value=True), starport_setup=aa, phone_offload=offload)
  worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
  worker.start()
  origin = f'http://127.0.0.1:{server.server_port}'

  def post(payload, cookie=''):
    connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
    try:
      connection.request('POST', '/api/companion/offload', json.dumps(payload),
                         {'Cookie': cookie, 'Content-Type': 'application/json', 'Origin': origin})
      response = connection.getresponse()
      return response.status, json.loads(response.read())
    finally:
      connection.close()
  try:
    assert post({'enabled': True})[0] == 401
    with patch('openpilot.starpilot.galaxy.server.direct_local_connection', return_value=True):
      connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
      connection.request('GET', '/api/auth/session')
      cookie = connection.getresponse().getheader('Set-Cookie').split(';', 1)[0]
      connection.close()
      assert post({'enabled': True}, cookie) == (200, {'enabled': True})
      assert post({'enabled': False}, cookie) == (400, {'error': 'bad'})
    server.remote_transport = True
    assert post({'enabled': True}, cookie)[0] == 403
    assert offload.apply.call_count == 2
  finally:
    server.shutdown()
    worker.join(timeout=2)
    server.server_close()


def test_road_mask_flag_is_accepted_and_echoed(tmp_path):
  params = FakeParams()
  settings = PhoneOffloadSettings(params, announce=str(tmp_path / "a.json"))
  result = settings.apply({"enabled": True, "host": "192.168.10.50:5601", "roadMask": True}, "")
  assert result == {"enabled": True, "host": "192.168.10.50:5601", "source": "app", "roadMask": True}
  assert settings.road_mask is True
  assert "roadMask" not in settings.apply({"enabled": True, "host": "192.168.10.50:5601", "roadMask": "yes"}, "")
  assert settings.road_mask is None
  assert settings.apply({"enabled": False, "roadMask": False}, "")["enabled"] is False


def test_the_phone_model_name_is_optional_stored_and_readable(tmp_path):
  from openpilot.starpilot.galaxy.phone_offload import read_announce
  path = str(tmp_path / "announce.json")
  settings = PhoneOffloadSettings(FakeParams(), announce=path)
  result = settings.apply({"enabled": True, "host": "192.168.10.50:5601", "roadMask": True, "model": " Lookout Teacher S "}, "")
  assert result["model"] == "Lookout Teacher S" and settings.model == "Lookout Teacher S"
  assert read_announce(path) == {"enabled": True, "roadMask": True, "model": "Lookout Teacher S"}
  assert "model" not in settings.apply({"enabled": True, "host": "192.168.10.50:5601", "model": 7}, "")
  assert read_announce(path)["model"] is None
  assert "model" not in settings.apply({"enabled": True, "host": "192.168.10.50:5601", "model": "bad\nname"}, "")
  assert len(settings.apply({"enabled": True, "host": "192.168.10.50:5601", "model": "m" * 200}, "")["model"]) == 64
  assert read_announce(str(tmp_path / "missing.json")) == {}
