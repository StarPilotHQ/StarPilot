"""Replay, footage and Sentry video for viewers away from the comma, over a WebRTC data channel instead of the Galaxy tunnel."""

import json
import os
import queue
import threading
import time

from openpilot.common.swaglog import cloudlog
from openpilot.starpilot.galaxy import relay_usage
from openpilot.starpilot.galaxy.live_camera import MAX_SDP, SDP, STUN, LiveRejected, LiveUnavailable, lan_or_relay, lan_or_relay_offer
from openpilot.starpilot.galaxy.recording_media import (CAMERA_SOURCES, RecordingMediaBusy, RecordingMediaChanged, RecordingMediaMissing,
                                                        RecordingMediaUnavailable, RecordingMediaUnsupported)
from openpilot.starpilot.galaxy.replay_http import ReplayHTTPError, media_args
from openpilot.starpilot.galaxy.sentry_events import ID as EVENT_ID, SentryEventsUnavailable

LABEL = 'replay'
CHUNK = 64 * 1024
FOOTAGE_BATCH = 1024 * 1024
FOOTAGE_ERRORS = ((RecordingMediaMissing, 404, 'This camera is not saved for this segment.'),
                  (RecordingMediaChanged, 409, 'The recording changed. Refresh the route.'),
                  (RecordingMediaUnsupported, 415, 'This camera recording format is unsupported.'),
                  (RecordingMediaBusy, 503, 'The comma is preparing other footage. Try again.'),
                  (RecordingMediaUnavailable, 503, 'Footage is unavailable. Try again.'))
MAX_PEERS = 2
IDLE_SECONDS = 120
METER_SECONDS = 5
# Closing a channel's native wrapper while its callbacks run can deadlock; keep closed ones alive.
_retained = []


class ReplayPeer:
  def __init__(self, channels, identity, current, connection, *, relayed=False):
    self.relayed = relayed
    self.channels, self.identity, self.current, self.pc = channels, identity, current, connection
    self.channel = None
    self.requests: queue.Queue = queue.Queue(maxsize=4)
    self.gathered, self.closed = threading.Event(), threading.Event()
    self.last_request = channels.clock()
    self.counted = 0
    self.thread = threading.Thread(target=self.run, name='galaxy-replay-channel', daemon=True)
    connection.on_gathering_state_change(self._gathering)
    connection.on_state_change(self._state)
    connection.on_data_channel(self._data_channel)

  def _gathering(self, state):
    from libdatachannel import PeerConnection
    if state == PeerConnection.GatheringState.Complete:
      self.gathered.set()

  def _state(self, state):
    from libdatachannel import PeerConnection
    if state in (PeerConnection.State.Disconnected, PeerConnection.State.Failed, PeerConnection.State.Closed):
      self.closed.set()

  def _data_channel(self, channel):
    if channel.label() != LABEL or self.channel is not None:
      return
    self.channel = channel
    channel.on_message(self._message)
    channel.on_closed(self.closed.set)

  def _message(self, message):
    try:
      self.requests.put_nowait(message)
    except queue.Full:
      self.closed.set()

  def answer(self, sdp, timeout=5.):
    from libdatachannel import Description
    self.pc.set_remote_description(Description(sdp, Description.Type.Offer))
    self.pc.set_local_description(Description.Type.Answer)
    if not self.gathered.wait(timeout):
      raise LiveUnavailable('The comma could not prepare the video connection. Try again.')
    return str(self.pc.local_description())

  def send(self, message):
    # One batch (at most 1 MB) is in flight at a time; buffered_amount() crashes in this binding.
    if self.closed.is_set() or self.channel is None or not self.channel.is_open():
      raise ConnectionError('Replay channel closed')
    self.channel.send(message)

  def reply(self, request_id, **fields):
    self.send(json.dumps({'id': request_id, **fields}))

  def serve(self, raw):
    """One media request: a JSON header, then the bytes in CHUNK-sized binary messages."""
    try:
      request = json.loads(raw) if isinstance(raw, str) else None
      if type(request) is not dict:
        raise ValueError('Invalid replay request')
      request_id = request.get('id')
      if type(request_id) is not int or not 0 <= request_id < 2**31:
        raise ValueError('Invalid replay request')
      if request.get('type') in ('footage', 'sentry'):
        self.last_request = self.channels.clock()
        (self.serve_footage if request['type'] == 'footage' else self.serve_sentry)(request_id, request)
        return
      args = media_args({key: value for key, value in request.items() if key != 'id'})
    except ValueError:
      self.closed.set()
      return
    self.last_request = self.channels.clock()
    replay = self.channels.replay
    try:
      if not self.current():
        raise ReplayHTTPError('session_expired', 'Sign in to Galaxy', 401)
      args['clientId'] = replay.actor(self.identity, args['clientId'])
      batch = replay.collect_media(self.current, args, relayed=self.relayed)
      if batch is None:
        self.reply(request_id, status=202)
        return
      data, following = batch
      self.reply(request_id, status=200, epoch=args['epoch'], next=following, length=len(data))
      for offset in range(0, len(data), CHUNK):
        if not replay.media_live(self.current, args):
          self.closed.set()  # The header went out; retire the channel instead of exposing stale bytes.
          return
        self.send(data[offset:offset + CHUNK])
    except ReplayHTTPError as error:
      self.reply(request_id, status=error.status, error=error.message, code=error.code)
    except (OSError, RuntimeError, ImportError):
      self.reply(request_id, status=503, error='Replay is unavailable. Refresh before trying again.', code='owner_unavailable')

  def serve_footage(self, request_id, request):
    segment, camera, offset = request.get('segment'), request.get('camera'), request.get('offset')
    if set(request) != {'id', 'type', 'segment', 'camera', 'offset'} or type(segment) is not str or not 0 < len(segment) <= 128 or \
       camera not in CAMERA_SOURCES or type(offset) is not int or not 0 <= offset < 2**31 or self.channels.footage is None:
      raise ValueError('Invalid footage request')
    if not self.current():
      self.reply(request_id, status=401, error='Sign in to Galaxy')
      return
    try:
      lease = self.channels.footage().open(segment, camera=camera)
    except ValueError:
      self.reply(request_id, status=400, error='Invalid recording identity')
      return
    except (RecordingMediaUnavailable, OSError) as error:
      status, message = next(((status, message) for kind, status, message in FOOTAGE_ERRORS if isinstance(error, kind)), FOOTAGE_ERRORS[-1][1:])
      self.reply(request_id, status=status, error=message)
      return
    self.send_file(request_id, lease, offset)

  def serve_sentry(self, request_id, request):
    event, camera, offset = request.get('event'), request.get('camera'), request.get('offset')
    if set(request) != {'id', 'type', 'event', 'camera', 'offset'} or type(event) is not str or not EVENT_ID.fullmatch(event) or \
       camera not in ('wide', 'cabin') or type(offset) is not int or not 0 <= offset < 2**31 or self.channels.sentry is None:
      raise ValueError('Invalid Sentry request')
    if not self.current():
      self.reply(request_id, status=401, error='Sign in to Galaxy')
      return
    try:
      lease = self.channels.sentry(event, camera)
    except SentryEventsUnavailable:
      self.reply(request_id, status=404, error='This clip is no longer saved.')
      return
    self.send_file(request_id, lease, offset)

  def send_file(self, request_id, lease, offset):
    """One batch of a saved video, up to FOOTAGE_BATCH bytes from offset."""
    try:
      if offset >= lease.size:
        self.reply(request_id, status=416, error='Footage offset is past the end')
        return
      data = os.pread(lease.video_fd, min(FOOTAGE_BATCH, lease.size - offset), offset)
      self.reply(request_id, status=200, size=lease.size, length=len(data))
      for start in range(0, len(data), CHUNK):
        if not self.current() or not lease.source.current():
          self.closed.set()
          return
        self.send(data[start:start + CHUNK])
    finally:
      lease.close()

  def meter(self):
    self.counted, exhausted = relay_usage.meter(self.pc, self.counted, self.channels.root)
    return exhausted

  def run(self):
    metered = self.channels.clock()
    try:
      while not self.closed.is_set():
        try:
          raw = self.requests.get(timeout=1.)
        except queue.Empty:
          raw = None
        if raw is not None:
          self.serve(raw)
        now = self.channels.clock()
        if now - self.last_request > IDLE_SECONDS or not self.current():
          break
        if now - metered >= METER_SECONDS:
          metered = now
          if self.meter():
            cloudlog.warning('galaxy.replay_channel.relay_allowance_used')
            if self.channel is not None and self.channel.is_open():
              self.channel.send(json.dumps({'type': 'disconnect', 'reason': 'relay_allowance'}))
            break
    except ConnectionError:
      pass  # The viewer left.
    except (OSError, RuntimeError, ValueError):
      cloudlog.exception('replay channel failed')
    finally:
      self.close()

  def stop(self):
    self.closed.set()
    try:
      self.requests.put_nowait(None)
    except queue.Full:
      pass

  def close(self):
    if self.channels.forget(self):
      try:
        self.meter()
      except (OSError, RuntimeError, ValueError):
        cloudlog.exception('replay channel relay meter failed')
      self.closed.set()
      if self.channel is not None:
        _retained.append(self.channel)
        self.channel.close()
      self.pc.close()


class ReplayChannels:
  def __init__(self, replay, root=None, *, footage=None, sentry=None, connect=None, clock=time.monotonic):
    self.replay, self.root, self.footage, self.sentry, self.clock = replay, root, footage, sentry, clock
    self._connect = connect
    self.lock = threading.Lock()
    self.peers = []

  def connect(self, relay_only=False):
    if self._connect is not None:
      return self._connect()
    from libdatachannel import Configuration, IceServer, PeerConnection
    config = Configuration()
    config.disable_auto_negotiation = True
    if relay_only:
      config.ice_servers = [IceServer(url) for server in STUN for url in server['urls']]
    return PeerConnection(config)

  def forget(self, peer):
    with self.lock:
      if peer not in self.peers:
        return False
      self.peers.remove(peer)
      return True

  def open(self, sdp, identity, current, relay=False):
    if type(sdp) is not str or not 0 < len(sdp) <= MAX_SDP or not SDP.fullmatch(sdp) or 'm=application' not in sdp:
      raise LiveRejected('The browser sent an invalid replay offer')
    relay_only = False
    if relay:
      sdp, relay_only = lan_or_relay_offer(sdp)
    peer = ReplayPeer(self, identity, current, self.connect(relay_only), relayed=relay_only)
    with self.lock:
      self.peers.append(peer)
      retired = self.peers[:-MAX_PEERS]
    for old in retired:
      old.stop()
    try:
      answer = peer.answer(sdp)
    except BaseException:
      peer.close()
      raise
    peer.thread.start()
    return {'sdp': lan_or_relay(answer) if relay and not relay_only else answer, 'type': 'answer'}

  def close(self, timeout=2.):
    with self.lock:
      peers = list(self.peers)
    for peer in peers:
      peer.stop()
    for peer in peers:
      if peer.thread.is_alive():
        peer.thread.join(timeout)
