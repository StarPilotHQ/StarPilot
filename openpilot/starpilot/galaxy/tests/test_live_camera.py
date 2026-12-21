import http.client
import json
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest
from unittest import mock

from openpilot.starpilot.galaxy import live_camera, relay_usage
from openpilot.starpilot.galaxy.access import GalaxyAccessOwner
from openpilot.starpilot.galaxy.live_camera import CREDENTIAL_TTL, HTTP_TIMEOUT, REUSE_MIN, RETRY_DELAY, LiveCamera, LiveRejected, LiveUnavailable
from openpilot.starpilot.galaxy.server import make_server

KEY_ID = 'a' * 32
TOKEN = 'b' * 64
CLOUDFLARE = {'iceServers': [
  {'urls': ['stun:stun.cloudflare.com:3478']},
  {'urls': ['turn:turn.cloudflare.com:3478?transport=udp', 'turns:turn.cloudflare.com:5349?transport=tcp', 'https://evil.invalid'],
   'username': 'user', 'credential': 'secret'},
]}
OFFER = 'v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=-\r\nm=video 9 UDP/TLS/RTP/SAVPF 102\r\na=rtpmap:102 H264/90000\r\n'
RELAY = 'a=candidate:2 1 udp 41885439 104.30.1.1 3478 typ relay raddr 0.0.0.0 rport 0\r\n'
RELAYED = OFFER + RELAY
LAN_HOST = 'a=candidate:1 1 udp 2122260223 192.168.1.5 50000 typ host\r\n'
MDNS_HOST = 'a=candidate:4 1 udp 2122260223 4f1c2d3e-aaaa-bbbb-cccc-0123456789ab.local 50002 typ host\r\n'
PUBLIC_HOST = 'a=candidate:5 1 udp 2122262783 2600:1700:abcd::5 50003 typ host\r\n'
SRFLX = 'a=candidate:3 1 udp 1686052607 8.8.8.8 50001 typ srflx raddr 192.168.1.5 rport 50000\r\n'


class Response:
  def __init__(self, status, body):
    self.status_code, self.body = status, body

  def json(self):
    return self.body


class Http:
  def __init__(self, status=201, body=CLOUDFLARE):
    self.status, self.body, self.calls = status, body, []

  def post(self, url, **kwargs):
    self.calls.append((url, kwargs))
    if self.status is None:
      raise OSError('offline')
    return Response(self.status, self.body)


class LiveCameraTest(unittest.TestCase):
  def setUp(self):
    self.directory = tempfile.TemporaryDirectory()
    self.root = Path(self.directory.name)

  def tearDown(self):
    self.directory.cleanup()

  def test_local_viewers_get_stun_only_and_no_relay_call(self):
    http = Http()
    live = LiveCamera(self.root, http=http)
    live.save(KEY_ID, TOKEN, lambda: True)
    http.calls.clear()
    result = live.ice(direct_local=True)
    self.assertFalse(result['relay'])
    self.assertTrue(all(url.startswith('stun:') for server in result['iceServers'] for url in server['urls']))
    self.assertEqual(http.calls, [])
    self.assertTrue(live.ice(direct_local=True, force_relay=True)['relay'])

  def test_remote_viewers_get_filtered_cloudflare_servers(self):
    http = Http()
    live = LiveCamera(self.root, http=http)
    live.save(KEY_ID, TOKEN, lambda: True)
    result = live.ice(direct_local=False)
    self.assertTrue(result['relay'])
    turn = [server for server in result['iceServers'] if 'credential' in server]
    self.assertEqual(turn, [{'urls': ['turn:turn.cloudflare.com:3478?transport=udp', 'turns:turn.cloudflare.com:5349?transport=tcp'],
                             'username': 'user', 'credential': 'secret'}])
    url, kwargs = http.calls[-1]
    self.assertIn(KEY_ID, url)
    self.assertEqual(kwargs['headers'], {'Authorization': f'Bearer {TOKEN}'})
    self.assertEqual(kwargs['json'], {'ttl': CREDENTIAL_TTL})
    self.assertEqual(kwargs['timeout'], HTTP_TIMEOUT)

  def test_relay_credentials_are_cached_until_near_expiry(self):
    now = [1000.]
    http = Http()
    live = LiveCamera(self.root, http=http, clock=lambda: now[0])
    live.save(KEY_ID, TOKEN, lambda: True)
    live.ice(direct_local=False)['iceServers'][-1]['username'] = 'mutated'
    self.assertEqual(live.ice(direct_local=False)['iceServers'][-1]['username'], 'user', 'callers get copies')
    now[0] += CREDENTIAL_TTL - REUSE_MIN
    live.ice(direct_local=False)
    self.assertEqual(len(http.calls), 1, 'saving fetched the credentials viewers use')
    now[0] += 1
    live.ice(direct_local=False)
    self.assertEqual(len(http.calls), 2, 'refreshed once less than REUSE_MIN is left')
    live.remove(lambda: True)
    with self.assertRaisesRegex(LiveRejected, 'Set it up'):
      live.ice(direct_local=False)

  def test_slow_cloudflare_does_not_hold_viewers(self):
    release = threading.Event()
    class SlowHttp(Http):
      def post(self, url, **kwargs):
        release.wait(5)
        return super().post(url, **kwargs)
    http = SlowHttp()
    live = LiveCamera(self.root, http=http)
    live.path.write_text(json.dumps({'keyId': KEY_ID, 'token': TOKEN}))
    with mock.patch.object(live_camera, 'ICE_WAIT', .05):
      for _ in range(3):
        with self.assertRaisesRegex(LiveRejected, 'Try again in a few seconds'):
          live.ice(direct_local=False)
    release.set()
    deadline = time.monotonic() + 2
    while live._cached is None and time.monotonic() < deadline:
      time.sleep(.01)
    self.assertEqual(len(http.calls), 1, 'waiting viewers share one request')
    self.assertTrue(live.ice(direct_local=False)['relay'])
    self.assertEqual(len(http.calls), 1)

  def test_warm_fetches_ahead_and_retries_only_when_unreachable(self):
    http = Http(None)
    live = LiveCamera(self.root, http=http)
    self.assertIsNone(live.warm())
    live.path.write_text(json.dumps({'keyId': KEY_ID, 'token': TOKEN}))
    with mock.patch.object(LiveCamera, '_schedule') as schedule:
      self.assertTrue(live.warm()[1].wait(2))
      schedule.assert_called_once_with(RETRY_DELAY)
      http.status = 201
      self.assertTrue(live.warm()[1].wait(2))
      schedule.assert_called_with(CREDENTIAL_TTL - REUSE_MIN - 600)
      self.assertTrue(live.ice(direct_local=False)['relay'])
      self.assertEqual(len(http.calls), 2)
      live._cached, http.status = None, 401
      self.assertTrue(live.warm()[1].wait(2))
      self.assertEqual(schedule.call_count, 2, 'a refused token is not retried')
      with self.assertRaisesRegex(LiveRejected, 'refused'):
        live.ice(direct_local=False)

  def test_remove_drops_a_fetch_still_running(self):
    release = threading.Event()
    class SlowHttp(Http):
      def post(self, url, **kwargs):
        release.wait(5)
        return super().post(url, **kwargs)
    live = LiveCamera(self.root, http=SlowHttp())
    live.path.write_text(json.dumps({'keyId': KEY_ID, 'token': TOKEN}))
    _, done, _ = live.warm()
    live.remove(lambda: True)
    release.set()
    self.assertTrue(done.wait(2))
    self.assertIsNone(live._cached)
    self.assertIsNone(live._timer)

  def test_close_stops_the_refresh_timer(self):
    live = LiveCamera(self.root, http=Http())
    live.save(KEY_ID, TOKEN, lambda: True)
    timer = live._timer
    assert timer is not None
    self.assertTrue(timer.is_alive())
    live.close()
    timer.join(2)
    self.assertFalse(timer.is_alive())
    self.assertIsNone(live._cached)

  def test_remote_viewers_never_fall_back_to_direct(self):
    http = Http()
    live = LiveCamera(self.root, http=http)
    with self.assertRaisesRegex(LiveRejected, 'Set it up'):
      live.ice(direct_local=False)
    live.path.write_text(json.dumps({'keyId': KEY_ID, 'token': TOKEN}))
    http.status = None
    with self.assertRaisesRegex(LiveRejected, 'Cloudflare'):
      live.ice(direct_local=False)
    result = live.ice(direct_local=True, force_relay=True)
    self.assertFalse(result['relay'])
    self.assertIn('Cloudflare', result['relayError'])

  def test_remote_offers_keep_only_lan_and_relay_paths(self):
    seen = []
    answer = OFFER + PUBLIC_HOST + LAN_HOST + SRFLX
    live = LiveCamera(self.root, start_stream=lambda sdp, camera: seen.append(sdp) or {'sdp': answer, 'type': 'answer'})
    for sdp in (OFFER, OFFER + PUBLIC_HOST + SRFLX):
      with self.assertRaisesRegex(LiveRejected, 'Cloudflare relay'):
        live.offer(sdp, relay=True)
    self.assertEqual(live.offer(OFFER + LAN_HOST + SRFLX, relay=True)['sdp'], OFFER + LAN_HOST)
    self.assertEqual(seen[-1], OFFER + LAN_HOST)
    result = live.offer(OFFER + LAN_HOST + MDNS_HOST + PUBLIC_HOST + SRFLX + RELAY, relay=True)
    self.assertEqual(seen[-1], OFFER + LAN_HOST + MDNS_HOST + RELAY)
    self.assertEqual(result['sdp'], OFFER + LAN_HOST)
    self.assertEqual(live.offer(RELAYED, relay=True)['sdp'], answer)
    self.assertEqual(seen[-1], RELAYED)
    self.assertEqual(live.offer(RELAYED + SRFLX, relay=True)['sdp'], OFFER + LAN_HOST)
    self.assertEqual(live.offer(OFFER + SRFLX)['sdp'], answer, 'viewers on the comma network are unchanged')

  def test_save_checks_with_cloudflare_and_keeps_token_private(self):
    for status, error in ((401, LiveRejected), (404, LiveRejected), (500, LiveUnavailable), (None, LiveUnavailable)):
      with self.assertRaises(error):
        LiveCamera(self.root, http=Http(status)).save(KEY_ID, TOKEN, lambda: True)
    self.assertFalse((self.root / 'live-relay-v1.json').exists())
    with self.assertRaises(LiveRejected):
      LiveCamera(self.root, http=Http()).save('short', TOKEN, lambda: True)
    live = LiveCamera(self.root, http=Http())
    status = live.save(KEY_ID, TOKEN, lambda: True)
    self.assertEqual(status, {'relay': True, 'keyId': 'aaaa…aaaa', 'usage': {'bytes': 0, 'cap': relay_usage.CAP_BYTES}})
    self.assertNotIn(TOKEN, json.dumps(status))
    self.assertEqual(stat.S_IMODE((self.root / 'live-relay-v1.json').stat().st_mode), 0o600)
    self.assertEqual(live.test(), {'ok': True})
    self.assertEqual(live.remove(lambda: True), {'relay': False, 'keyId': '', 'usage': {'bytes': 0, 'cap': relay_usage.CAP_BYTES}})

  def test_offer_validation(self):
    started = []
    live = LiveCamera(self.root, start_stream=lambda sdp, camera: started.append((sdp, camera)) or {'sdp': 'answer', 'type': 'answer'})
    for bad in ('', 'hello', 'v=0\r\nm=audio 9\r\n', 'v=0\r\nm=video\x00', 'v=0\r\nm=video ' + 'x' * 30000, None):
      with self.assertRaises(LiveRejected):
        live.offer(bad)
    self.assertEqual(live.offer(OFFER), {'sdp': 'answer', 'type': 'answer'})
    self.assertEqual(live.offer(OFFER, 'wideRoad'), {'sdp': 'answer', 'type': 'answer'})
    with self.assertRaises(LiveRejected):
      live.offer(OFFER, 'rear')
    self.assertEqual(started, [(OFFER, 'driver'), (OFFER, 'wideRoad')])


  def test_unreadable_relay_file_is_reported_and_direct_still_works(self):
    live = LiveCamera(self.root, http=Http())
    live.path.write_text('{not json')
    self.assertEqual(live.status()['relay'], False)
    self.assertIn('unreadable', live.status()['relayError'])
    with self.assertRaisesRegex(LiveRejected, 'unreadable'):
      live.ice(direct_local=False)
    self.assertFalse(live.ice(direct_local=True)['relay'])

  def test_used_up_allowance_turns_the_relay_off(self):
    calls = []
    live = LiveCamera(self.root, http=lambda *args: calls.append(args))
    live.path.write_text(json.dumps({'keyId': 'k' * 32, 'token': 't' * 40}))
    with mock.patch.object(relay_usage, 'month', lambda now=None: '2026-12'):
      relay_usage.add(relay_usage.CAP_BYTES, self.root)
      with self.assertRaisesRegex(LiveRejected, 'allowance'):
        live.ice(False)
      self.assertEqual(live.status()['usage']['bytes'], relay_usage.used(self.root))
    self.assertEqual(calls, [])


class LiveCameraHTTPTest(unittest.TestCase):
  def test_session_parked_and_relay_routes(self):
    with tempfile.TemporaryDirectory() as directory:
      access = GalaxyAccessOwner(Path(directory).resolve() / 'access')
      access.configure('password123', lambda: True)
      parked = True
      def start_stream(sdp, camera):
        if camera == 'wideRoad':
          raise OSError('webrtcd down')
        return {'sdp': 'answer', 'type': 'answer', 'camera': camera}
      live = LiveCamera(Path(directory), http=Http(), start_stream=start_stream)
      server = make_server(port=0, owner=access, parked=lambda: parked, live_camera=live)
      worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
      worker.start()

      def request(path, payload=None, cookie=None, method='POST'):
        connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
        headers = {'Forwarded': 'for=203.0.113.8', 'Content-Type': 'application/json',
                   'Origin': f'http://127.0.0.1:{server.server_port}'}
        if cookie:
          headers['Cookie'] = cookie
        try:
          connection.request(method, path, None if method == 'GET' else json.dumps(payload), headers)
          response = connection.getresponse()
          body = response.read()
          return response.status, json.loads(body or b'{}'), dict(response.getheaders())
        finally:
          connection.close()
      try:
        self.assertEqual(request('/api/cameras/live/ice', {})[0], 401)
        self.assertEqual(request('/api/cameras/live', method='GET')[0], 401)
        status, _, headers = request('/api/auth/login', {'password': 'password123'})
        self.assertEqual(status, 200)
        cookie = headers['Set-Cookie'].split(';', 1)[0]
        status, body, _ = request('/api/cameras/live', cookie=cookie, method='GET')
        self.assertEqual((status, body['relay'], body['parked']), (200, False, True))
        status, body, _ = request('/api/cameras/live/relay', {'keyId': KEY_ID, 'token': TOKEN}, cookie)
        self.assertEqual((status, body['relay']), (200, True))
        status, body, _ = request('/api/cameras/live/ice', {}, cookie)
        self.assertEqual((status, body['relay']), (200, True))
        status, body, _ = request('/api/cameras/live/offer', {'sdp': OFFER}, cookie)
        self.assertEqual(status, 409, 'away from home, an offer with direct candidates is refused')
        self.assertIn('Cloudflare relay', body['error'])
        self.assertEqual(request('/api/cameras/live/offer', {'sdp': RELAYED}, cookie)[1]['camera'], 'driver')
        self.assertEqual(request('/api/cameras/live/offer', {'sdp': RELAYED, 'camera': 'road'}, cookie)[1]['camera'], 'road')
        self.assertEqual(request('/api/cameras/live/offer', {'sdp': RELAYED, 'camera': 'rear'}, cookie)[0], 409)
        self.assertEqual(request('/api/cameras/live/offer', {'sdp': RELAYED + 'a=x\r\n' * 600}, cookie)[0], 200)
        with mock.patch('openpilot.starpilot.galaxy.server.cloudlog') as log:
          status, body, _ = request('/api/cameras/live/offer', {'sdp': RELAYED, 'camera': 'wideRoad'}, cookie)
        self.assertEqual((status, body['error']), (503, 'Live camera is unavailable'))
        log.exception.assert_called_once()
        parked = False
        status, body, _ = request('/api/cameras/live/offer', {'sdp': RELAYED}, cookie)
        self.assertEqual(status, 409)
        self.assertIn('vehicle off', body['error'])
        self.assertEqual(request('/api/cameras/live/relay', {'remove': True}, cookie)[1]['relay'], False)
        parked = True
        self.assertEqual(request('/api/cameras/live/offer', {'sdp': OFFER + LAN_HOST}, cookie)[0], 200)
        self.assertEqual(request('/api/cameras/live/relay', {'bogus': 1}, cookie)[0], 400)
      finally:
        server.shutdown()
        server.server_close()
        worker.join(2)


if __name__ == '__main__':
  unittest.main()
