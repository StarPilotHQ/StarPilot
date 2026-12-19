"""Live camera over WebRTC: video stays on the comma's network or goes through the owner's Cloudflare TURN relay."""

import ipaddress
import json
import os
from pathlib import Path
import re
import threading
import time

from openpilot.common.swaglog import cloudlog
from openpilot.common.utils import atomic_write
from openpilot.starpilot.galaxy import relay_usage

RELAY_FILE = 'live-relay-v1.json'
CLOUDFLARE_ICE = 'https://rtc.live.cloudflare.com/v1/turn/keys/{}/credentials/generate-ice-servers'
STUN = ({'urls': ['stun:stun.cloudflare.com:3478', 'stun:stun.l.google.com:19302']},)
# long enough for a route replay
CREDENTIAL_TTL = 4 * 3600
# cached credentials are handed out only while a replay started now still fits
REUSE_MIN = 2 * 3600
# slow carriers can take ~15 s to answer
HTTP_TIMEOUT = (10, 40)
# the browser gives up on the ice request at 15 s
ICE_WAIT = 10
RETRY_DELAY = 300
WARMING = 'Getting relay credentials from Cloudflare. Try again in a few seconds.'
MAX_SDP = 30000
CAMERAS = ('driver', 'road', 'wideRoad')
SDP = re.compile(r'v=0\r?\n[\x20-\x7e\r\n]*')
KEY_ID = re.compile(r'[A-Za-z0-9_-]{16,128}')
TOKEN = re.compile(r'[A-Za-z0-9_.~+/=-]{16,512}')
UNREADABLE = 'The saved relay key is unreadable. Save it again.'
CANDIDATE = re.compile(r'a=candidate:\S+ \d+ \S+ \d+ (?P<address>\S+) \d+ typ (?P<type>\S+)')
NO_RELAY = "Away from the comma's network, video goes through your Cloudflare relay. Set it up on the Live Camera page."
REMOTE_DIRECT = "Away from the comma's network, video needs your Cloudflare relay."
ICE_URL = re.compile(r'(stun|turns?):[A-Za-z0-9.:\[\]-]{1,200}(\?transport=(udp|tcp))?')


class LiveRejected(Exception):
  pass


def _lan_address(address):
  if address.endswith('.local'):
    return True
  try:
    return ipaddress.ip_address(address).is_private
  except ValueError:
    return False


def lan_or_relay(sdp):
  """Drop candidates that could connect across the public internet, keeping the relay and private network addresses."""
  kept = []
  for line in sdp.splitlines(keepends=True):
    candidate = CANDIDATE.match(line)
    if candidate is None or candidate['type'] == 'relay' or candidate['type'] == 'host' and _lan_address(candidate['address']):
      kept.append(line)
  return ''.join(kept)


def lan_or_relay_offer(sdp):
  filtered = lan_or_relay(sdp)
  if not any(map(CANDIDATE.match, filtered.splitlines())):
    raise LiveRejected(REMOTE_DIRECT)
  relay_only = all(candidate['type'] == 'relay' for candidate in map(CANDIDATE.match, sdp.splitlines()) if candidate)
  return filtered, relay_only


class LiveUnavailable(Exception):
  pass


def _ice_servers(payload):
  servers = payload.get('iceServers') if type(payload) is dict else None
  if type(servers) is dict:
    servers = [servers]
  if type(servers) is not list or not 0 < len(servers) <= 8:
    raise LiveUnavailable('Cloudflare returned no relay servers')
  result = []
  for server in servers:
    if type(server) is not dict:
      continue
    urls = server.get('urls')
    urls = [urls] if type(urls) is str else urls
    if type(urls) is not list:
      continue
    urls = [url for url in urls[:8] if type(url) is str and ICE_URL.fullmatch(url)]
    if not urls:
      continue
    entry = {'urls': urls}
    if any(url.startswith('turn') for url in urls):
      username, credential = server.get('username'), server.get('credential')
      if type(username) is not str or type(credential) is not str or not username or not credential or \
         len(username) > 512 or len(credential) > 512:
        continue
      entry.update(username=username, credential=credential)
    result.append(entry)
  if not any('credential' in entry for entry in result):
    raise LiveUnavailable('Cloudflare returned no relay servers')
  return result


class LiveCamera:
  def __init__(self, root, *, http=None, params=None, start_stream=None, clock=time.monotonic):
    self.path = Path(root) / RELAY_FILE
    self.lock = threading.Lock()
    self._http, self._params, self._start_stream, self._clock = http, params, start_stream, clock
    self._cache_lock = threading.Lock()
    self._cached = self._fetching = self._timer = None

  def http(self):
    if self._http is None:
      import requests
      self._http = requests.Session()
      # every request byte is slow on those carriers
      self._http.headers.clear()
    return self._http

  def params(self):
    if self._params is None:
      from openpilot.common.params import Params
      self._params = Params()
    return self._params

  def _read(self):
    try:
      with self.path.open('rb') as stream:
        raw = stream.read(2049)
    except FileNotFoundError:
      return None
    if len(raw) > 2048:
      raise ValueError('Relay configuration is too large')
    record = json.loads(raw)
    if type(record) is not dict or set(record) != {'keyId', 'token'} or \
       type(record['keyId']) is not str or type(record['token']) is not str:
      raise ValueError('Invalid relay configuration')
    return record

  def status(self):
    result = {'relay': False, 'keyId': '', 'usage': {'bytes': relay_usage.used(self.path.parent), 'cap': relay_usage.CAP_BYTES}}
    try:
      record = self._read()
    except (OSError, ValueError):
      return {**result, 'relayError': UNREADABLE}
    if record is not None:
      result.update(relay=True, keyId=record['keyId'][:4] + '…' + record['keyId'][-4:])
    return result

  def _generate(self, key_id, token, ttl):
    try:
      response = self.http().post(CLOUDFLARE_ICE.format(key_id), json={'ttl': ttl}, timeout=HTTP_TIMEOUT,
                                  headers={'Authorization': f'Bearer {token}'})
    except OSError as error:
      raise LiveUnavailable("Couldn't reach Cloudflare. Check the comma's internet connection.") from error
    if response.status_code in (401, 403):
      raise LiveRejected('Cloudflare refused the API token. Copy it again from your TURN key.')
    if response.status_code == 404:
      raise LiveRejected('Cloudflare has no TURN key with that ID. Check the TURN key ID.')
    if not 200 <= response.status_code < 300:
      raise LiveUnavailable(f'Cloudflare answered {response.status_code}. Try again shortly.')
    try:
      return _ice_servers(response.json())
    except ValueError as error:
      raise LiveUnavailable('Cloudflare returned no relay servers') from error

  def _fresh(self, key):
    cached = self._cached
    if cached is not None and cached[0] == key and cached[1] - self._clock() >= REUSE_MIN:
      return [dict(server) for server in cached[2]]
    return None

  def _store(self, key, expires, servers, flight=None):
    with self._cache_lock:
      # a fetch that remove() or save() superseded is dropped
      if flight is not None and self._fetching is not flight:
        return
      if flight is None:
        self._fetching = None
      self._cached = (key, expires, servers)
      self._schedule(CREDENTIAL_TTL - REUSE_MIN - 600)

  def _retry(self, flight):
    with self._cache_lock:
      if self._fetching is flight:
        self._schedule(RETRY_DELAY)

  def _schedule(self, delay):
    if self._timer is not None:
      self._timer.cancel()
    self._timer = threading.Timer(delay, self.warm)
    self._timer.daemon = True
    self._timer.start()

  def close(self):
    with self._cache_lock:
      self._cached = self._fetching = None
      if self._timer is not None:
        self._timer.cancel()
        self._timer = None

  def _refresh(self, key):
    """One credential request per key at a time; callers share its result."""
    with self._cache_lock:
      if self._fetching is not None and self._fetching[0] == key:
        return self._fetching
      flight = self._fetching = (key, threading.Event(), [])
    threading.Thread(target=self._run_refresh, args=(flight,), daemon=True).start()
    return flight

  def _run_refresh(self, flight):
    key, done, errors = flight
    now = self._clock()
    try:
      self._store(key, now + CREDENTIAL_TTL, self._generate(*key, CREDENTIAL_TTL), flight)
    except (LiveRejected, LiveUnavailable) as error:
      errors.append(error)
      if isinstance(error, LiveUnavailable):
        self._retry(flight)
    finally:
      with self._cache_lock:
        if self._fetching is flight:
          self._fetching = None
      done.set()

  def warm(self):
    """Fetch relay credentials ahead of viewers."""
    try:
      record = self._read()
    except (OSError, ValueError):
      return None
    if record is None:
      return None
    return self._refresh((record['keyId'], record['token']))

  def _relay_servers(self, record):
    key = (record['keyId'], record['token'])
    servers = self._fresh(key)
    if servers is None:
      _, done, errors = self._refresh(key)
      if not done.wait(ICE_WAIT):
        raise LiveUnavailable(WARMING)
      if errors:
        raise errors[0]
      servers = self._fresh(key)
    if servers is None:
      raise LiveUnavailable(WARMING)
    return servers

  @staticmethod
  def _validated(key_id, token):
    if type(key_id) is not str or type(token) is not str:
      raise LiveRejected('Enter the TURN key ID and API token')
    key_id, token = key_id.strip(), token.strip()
    if not KEY_ID.fullmatch(key_id):
      raise LiveRejected('That TURN key ID looks wrong. It is the long ID shown for your TURN key.')
    if not TOKEN.fullmatch(token):
      raise LiveRejected('That API token looks wrong. Paste the whole token shown when you created the key.')
    return key_id, token

  def test(self, key_id=None, token=None):
    if key_id is None and token is None:
      record = self._read()
      if record is None:
        raise LiveRejected('Save a TURN key first')
      key_id, token = record['keyId'], record['token']
    else:
      key_id, token = self._validated(key_id, token)
    self._generate(key_id, token, 60)
    return {'ok': True}

  def save(self, key_id, token, authorized):
    key_id, token = self._validated(key_id, token)
    now = self._clock()
    servers = self._generate(key_id, token, CREDENTIAL_TTL)
    with self.lock:
      if not authorized():
        raise PermissionError('Sign in to Galaxy')
      self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
      with atomic_write(str(self.path), 'wb', overwrite=True) as stream:
        stream.write(json.dumps({'keyId': key_id, 'token': token}).encode())
        stream.flush()
        os.fsync(stream.fileno())
    self._store((key_id, token), now + CREDENTIAL_TTL, servers)
    return self.status()

  def remove(self, authorized):
    with self.lock:
      if not authorized():
        raise PermissionError('Sign in to Galaxy')
      try:
        self.path.unlink()
      except FileNotFoundError:
        pass
    self.close()
    return self.status()

  def ice(self, direct_local, force_relay=False):
    """STUN on the comma's network; viewers away from it get only the relay, or a refusal when it can't be used."""
    servers = [dict(server) for server in STUN]
    if direct_local and not force_relay:
      return {'iceServers': servers, 'relay': False}
    try:
      record = self._read()
    except (OSError, ValueError):
      error = UNREADABLE
    else:
      if record is None:
        error = NO_RELAY
      elif relay_usage.exhausted(self.path.parent):
        error = "This month's free relay allowance is used. Away from the comma's network, video is off until the 1st."
      else:
        try:
          return {'iceServers': servers + self._relay_servers(record), 'relay': True}
        except (LiveRejected, LiveUnavailable) as failure:
          error = str(failure)
    if direct_local:
      return {'iceServers': servers, 'relay': False, 'relayError': error}
    raise LiveRejected(error)

  def offer(self, sdp, camera='driver', relay=False):
    if camera not in CAMERAS:
      raise LiveRejected('Choose a supported camera')
    if type(sdp) is not str or not 0 < len(sdp) <= MAX_SDP or not SDP.fullmatch(sdp) or 'm=video' not in sdp:
      raise LiveRejected('The browser sent an invalid video offer')
    if not relay:
      return self._stream(sdp, camera)
    filtered, relay_only = lan_or_relay_offer(sdp)
    answer = self._stream(filtered, camera)
    # TURN needs the comma's mapped address to permit its packets.
    if relay_only:
      return answer
    return {**answer, 'sdp': lan_or_relay(answer['sdp'])}

  def _stream(self, sdp, camera):
    if self._start_stream is not None:
      return self._start_stream(sdp, camera)
    from openpilot.system.webrtc.helpers import StreamRequestBody, post_stream_request, wait_for_webrtcd
    params = self.params()
    if not params.get_bool('IsLiveStreaming'):
      params.put_bool('IsLiveStreaming', True)
    try:
      wait_for_webrtcd()
      answer = post_stream_request(StreamRequestBody(sdp, [camera], True, all_interfaces=True, meter_relay=True))
    except Exception as error:  # post_stream_request raises plain Exception
      cloudlog.exception('live camera stream request failed')
      raise LiveUnavailable('The camera stream could not start. Try again.') from error
    if type(answer) is not dict or answer.get('error') or type(answer.get('sdp')) is not str:
      raise LiveUnavailable(answer.get('message') if type(answer) is dict and type(answer.get('message')) is str
                            else 'The camera stream could not start. Try again.')
    return {'sdp': answer['sdp'], 'type': answer.get('type', 'answer')}
