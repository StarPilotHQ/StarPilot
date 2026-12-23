import http.client
import json
import threading
from unittest.mock import Mock, patch

import pytest

from openpilot.starpilot.galaxy.access import GalaxyAccessOwner
from openpilot.starpilot.galaxy.home_link import (BOX_SECONDS, MAX_REQUESTS_PER_PHONE, MAX_SEALED, PREDICTION_FILE, REQUEST_SECONDS, HomeMailbox,
                                                  home_status, predicted_destination)
from openpilot.starpilot.galaxy.server import make_server

PHONE, OTHER = 'a' * 16, 'b' * 16


class Clock:
  now = 100.

  def __call__(self):
    return self.now


@pytest.fixture
def mailbox():
  clock = Clock()
  return HomeMailbox(clock), clock


def test_box_reaches_only_its_phone_and_expires(mailbox):
  box, clock = mailbox
  assert box.box(PHONE) == {'schemaVersion': 1, 'home': False, 'sealed': None, 'ageMs': None}
  box.publish({'phones': {PHONE: 'c2VhbGVk'}})
  clock.now += 2
  assert box.box(PHONE) == {'schemaVersion': 1, 'home': True, 'sealed': 'c2VhbGVk', 'ageMs': 2000}
  assert box.box(OTHER)['sealed'] is None
  clock.now += BOX_SECONDS
  assert box.box(PHONE)['home'] is False


def test_requests_need_a_connected_home_and_expire(mailbox):
  box, clock = mailbox
  with pytest.raises(LookupError):
    box.request({'phone': PHONE, 'sealed': 'b3Blbg=='})
  box.publish({'phones': {PHONE: 'c2VhbGVk'}})
  with pytest.raises(LookupError):
    box.request({'phone': OTHER, 'sealed': 'b3Blbg=='})
  box.request({'phone': PHONE, 'sealed': 'b3Blbg=='})
  assert box.pending() == [{'phone': PHONE, 'sealed': 'b3Blbg=='}]
  assert box.publish({'phones': {PHONE: 'bmV3'}})['requests'] == box.pending()
  clock.now += REQUEST_SECONDS
  assert box.pending() == []


def test_requests_are_bounded_per_phone(mailbox):
  box, _ = mailbox
  box.publish({'phones': {PHONE: 'eA==', OTHER: 'eQ=='}})
  for _ in range(MAX_REQUESTS_PER_PHONE):
    box.request({'phone': PHONE, 'sealed': 'b3Blbg=='})
  with pytest.raises(BlockingIOError):
    box.request({'phone': PHONE, 'sealed': 'b3Blbg=='})
  box.request({'phone': OTHER, 'sealed': 'b3Blbg=='})


@pytest.mark.parametrize('payload', [None, {}, {'phones': []}, {'phones': {'short': 'eA=='}}, {'phones': {PHONE: ''}}, {'phones': {PHONE: 'not sealed!'}},
                                     {'phones': {PHONE: 'A' * (MAX_SEALED + 1)}}, {'phones': {f'{i:016x}': 'eA==' for i in range(9)}},
                                     {'phones': {}, 'extra': 1}])
def test_invalid_updates_are_refused(mailbox, payload):
  with pytest.raises(ValueError):
    mailbox[0].publish(payload)


def test_status_survives_every_missing_part():
  empty = home_status(device=None, vehicle={}, navigation={}, prediction=None, system={}, drives={}, requests=[])
  assert empty['state'] is None and empty['location'] is None and empty['trip'] is None and empty['lastDrive'] is None
  assert set(empty['health'].values()) == {None}
  full = home_status(device='d' * 32, vehicle={'state': 'driving'},
                     navigation={'destination': {'latitude': 1, 'longitude': 2, 'name': 'Private place'}, 'status': 'guiding',
                                 'instruction': {'remainingDurationSeconds': 299.6, 'remainingDistanceMeters': float('nan')},
                                 'location': {'latitude': 1.5, 'longitude': 2.5, 'validForMs': 900}},
                     prediction=None, system={'batteryVoltage': 12.4, 'vitals': {'cpuTempC': 60.}, 'storage': {'freeGiB': 9}},
                     drives={'lastDrive': {'routeId': 'r', 'takeovers': 2, 'model': 'x'}}, requests=[])
  assert full['trip'] == {'latitude': 1., 'longitude': 2., 'arrived': False, 'remainingSeconds': 300, 'remainingMeters': None}
  assert full['location']['live'] and full['health']['batteryVoltage'] == 12.4
  assert full['lastDrive']['takeovers'] == 2 and 'model' not in full['lastDrive']


def test_prediction_must_be_fresh_and_sound(tmp_path):
  def write(**changes):
    value = {'latitude': 1., 'longitude': 2., 'confidence': .8, 'expiresAt': 1100., **changes}
    (tmp_path / PREDICTION_FILE).write_text(json.dumps(value))
    return predicted_destination(tmp_path, wall=lambda: 1000.)
  assert predicted_destination(tmp_path) is None
  assert write() == {'latitude': 1., 'longitude': 2., 'confidence': .8}
  for bad in ({'expiresAt': 1000.}, {'confidence': 2}, {'latitude': 95.}, {'expiresAt': None}):
    assert write(**bad) is None
  (tmp_path / PREDICTION_FILE).write_text('[]')
  assert predicted_destination(tmp_path) is None


@pytest.fixture
def home_http(tmp_path):
  access = GalaxyAccessOwner(tmp_path / 'access')
  access.configure('password123', lambda: True)
  server = make_server(port=0, owner=access, parked=Mock(return_value=True), starport_setup=Mock(), cloud_offroad=lambda: True)
  worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
  worker.start()

  def request(path, payload=None, cookie='', origin=None):
    connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
    headers = {'Cookie': cookie}
    if payload is not None:
      headers.update({'Content-Type': 'application/json', 'Origin': origin or f'http://127.0.0.1:{server.server_port}'})
    try:
      connection.request('GET' if payload is None else 'POST', path, None if payload is None else json.dumps(payload), headers)
      response = connection.getresponse()
      return response.status, json.loads(response.read()), dict(response.getheaders())
    finally:
      connection.close()
  try:
    yield request
  finally:
    server.shutdown()
    worker.join(timeout=2)
    server.server_close()


def test_http_requires_a_session_and_relays_sealed_messages(home_http):
  for path, payload in (('/api/home/status', None), ('/api/home/box?phone=' + PHONE, None),
                        ('/api/home/publish', {'phones': {}}), ('/api/home/request', {'phone': PHONE, 'sealed': 'eA=='})):
    assert home_http(path, payload)[0] == 401
  with patch('openpilot.starpilot.galaxy.server.direct_local_connection', return_value=True):
    cookie = home_http('/api/auth/session')[2]['Set-Cookie'].split(';', 1)[0]
    assert home_http('/api/home/publish', {'phones': {}}, cookie, 'https://evil.test')[0] == 403
    assert home_http('/api/home/request', {'phone': PHONE, 'sealed': 'eA=='}, cookie)[0] == 409
    assert home_http('/api/home/publish', {'phones': {PHONE: 'A' * MAX_SEALED}}, cookie)[0] == 200
    assert len(home_http('/api/home/box?phone=' + PHONE, cookie=cookie)[1]['sealed']) == MAX_SEALED
    assert home_http('/api/home/box?phone=nope', cookie=cookie)[0] == 400
    assert home_http('/api/home/request', {'phone': PHONE, 'sealed': 'b3Blbg=='}, cookie)[0] == 200
    status, body, _ = home_http('/api/home/status', cookie=cookie)
    assert status == 200 and body['schemaVersion'] == 1
    assert body['requests'] == [{'phone': PHONE, 'sealed': 'b3Blbg=='}]
