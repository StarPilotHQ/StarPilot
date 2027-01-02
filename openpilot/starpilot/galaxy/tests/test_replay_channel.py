import json
import queue
import tempfile
import threading
import unittest
from unittest import mock

from openpilot.starpilot.galaxy import relay_usage
from openpilot.starpilot.galaxy.live_camera import LiveRejected
import os

from openpilot.starpilot.galaxy.recording_media import MediaLease, RecordingMediaBusy, RecordingMediaMissing
from openpilot.starpilot.galaxy.replay_channel import CHUNK, FOOTAGE_BATCH, ReplayChannels, ReplayPeer
from openpilot.starpilot.galaxy.replay_http import ReplayHTTPError
from openpilot.starpilot.galaxy.sentry_events import SentryEventsUnavailable

SESSION, CLIENT = 'a' * 32, 'b' * 32
DATA = bytes(range(256)) * 900  # three and a half chunks
FOOTAGE = bytes(range(256)) * 5000  # one full batch and part of a second


class FakeReplay:
  def __init__(self, batch=(DATA, 9), live=True, error=None):
    self.batch, self.live, self.error, self.requests = batch, live, error, []

  def actor(self, identity, client_id):
    return 'actor-' + client_id

  def collect_media(self, current, args, *, relayed=False):
    self.requests.append(args)
    if self.error:
      raise self.error
    return self.batch

  def media_live(self, current, args):
    return self.live


class FakeSource:
  def __init__(self):
    self.closed = False

  def current(self):
    return True

  def close(self):
    self.closed = True


class FakeFootage:
  def __init__(self, path, error=None):
    self.path, self.error, self.opened, self.sources = path, error, [], []

  def open(self, name, *, camera):
    self.opened.append((name, camera))
    if self.error:
      raise self.error
    source = FakeSource()
    self.sources.append(source)
    return MediaLease(source, os.open(self.path, os.O_RDONLY))


def browser(label='replay'):
  from libdatachannel import Configuration, PeerConnection
  pc = PeerConnection(Configuration())
  gathered, opened, messages = threading.Event(), threading.Event(), queue.Queue()
  def on_gathering(state):
    if state == PeerConnection.GatheringState.Complete:
      gathered.set()

  pc.on_gathering_state_change(on_gathering)
  channel = pc.create_data_channel(label)
  channel.on_open(opened.set)
  channel.on_message(messages.put)
  pc.set_local_description()
  assert gathered.wait(5)
  return pc, channel, opened, messages, str(pc.local_description())


class ReplayChannelTest(unittest.TestCase):
  def setUp(self):
    directory = tempfile.TemporaryDirectory()
    self.addCleanup(directory.cleanup)
    self.root = directory.name

  def connect(self, replay, current=lambda: True, footage=None, *, sentry=None, remote=False):
    from libdatachannel import Description
    channels = ReplayChannels(replay, self.root, footage=footage, sentry=sentry)
    pc, channel, opened, messages, offer = browser()
    answer = channels.open(offer, ('token', b'g'), current, relay=remote)
    self.assertEqual(answer['type'], 'answer')
    pc.set_remote_description(Description(answer['sdp'], Description.Type.Answer))
    self.assertTrue(opened.wait(10), 'data channel opened')
    self.addCleanup(pc.close)
    self.addCleanup(channels.close)
    return channels, channel, messages

  def request(self, channel, messages, request_id=7):
    channel.send(json.dumps({'id': request_id, 'sessionId': SESSION, 'clientId': CLIENT, 'epoch': 3, 'sequence': 5}))
    return self.read(messages)

  def read(self, messages):
    header = json.loads(messages.get(timeout=10))
    body = b''
    if header.get('status') == 200:
      while len(body) < header['length']:
        body += bytes(messages.get(timeout=10))
    return header, body

  def test_media_crosses_the_channel_in_chunks_with_its_sequence(self):
    replay = FakeReplay()
    _, channel, messages = self.connect(replay)
    header, body = self.request(channel, messages)
    self.assertEqual(header, {'id': 7, 'status': 200, 'epoch': 3, 'next': 9, 'length': len(DATA)})
    self.assertEqual(body, DATA)
    self.assertEqual(replay.requests, [{'sessionId': SESSION, 'clientId': 'actor-' + CLIENT, 'epoch': 3, 'sequence': 5}])
    self.assertGreater(len(DATA) // CHUNK, 2)

  def footage(self, error=None):
    path = os.path.join(self.root, 'footage.mp4')
    with open(path, 'wb') as f:
      f.write(FOOTAGE)
    source = FakeFootage(path, error)
    return source, lambda: source

  def ask_footage(self, channel, messages, offset, camera='fcamera', request_id=11):
    channel.send(json.dumps({'id': request_id, 'type': 'footage', 'segment': 'route--0', 'camera': camera, 'offset': offset}))
    return self.read(messages)

  def test_footage_crosses_the_channel_in_batches(self):
    source, footage = self.footage()
    _, channel, messages = self.connect(FakeReplay(), footage=footage, remote=True)
    header, first = self.ask_footage(channel, messages, 0)
    self.assertEqual(header, {'id': 11, 'status': 200, 'size': len(FOOTAGE), 'length': FOOTAGE_BATCH})
    header, rest = self.ask_footage(channel, messages, FOOTAGE_BATCH)
    self.assertEqual(header['length'], len(FOOTAGE) - FOOTAGE_BATCH)
    self.assertEqual(first + rest, FOOTAGE)
    self.assertEqual(source.opened, [('route--0', 'fcamera')] * 2)
    self.assertTrue(all(lease.closed for lease in source.sources))

  def test_footage_errors_answer_instead_of_bytes(self):
    for error, status in ((RecordingMediaMissing(), 404), (RecordingMediaBusy(), 503), (ValueError(), 400)):
      with self.subTest(status=status):
        _, footage = self.footage(error)
        _, channel, messages = self.connect(FakeReplay(), footage=footage)
        header, _ = self.ask_footage(channel, messages, 0)
        self.assertEqual(header['status'], status)

  def test_footage_past_the_end_and_signed_out_viewers_get_no_bytes(self):
    _, footage = self.footage()
    _, channel, messages = self.connect(FakeReplay(), footage=footage)
    self.assertEqual(self.ask_footage(channel, messages, len(FOOTAGE))[0]['status'], 416)
    _, footage = self.footage()
    signed_in = True
    _, channel, messages = self.connect(FakeReplay(), current=lambda: signed_in, footage=footage)
    signed_in = False
    self.assertEqual(self.ask_footage(channel, messages, 0)[0]['status'], 401)

  def test_invalid_footage_request_closes_the_channel(self):
    source, footage = self.footage()
    channels, channel, messages = self.connect(FakeReplay(), footage=footage)
    peer, = channels.peers
    channel.send(json.dumps({'id': 1, 'type': 'footage', 'segment': 'route--0', 'camera': 'rlog', 'offset': 0}))
    self.assertTrue(peer.closed.wait(5))
    self.assertEqual(source.opened, [])

  def test_sentry_clips_cross_the_channel(self):
    source, _ = self.footage()
    def clip(event, camera):
      if event != 'c' * 32:
        raise SentryEventsUnavailable
      return source.open(event, camera=camera)
    channels, channel, messages = self.connect(FakeReplay(), sentry=clip, remote=True)
    def ask(event, camera='cabin', offset=0):
      channel.send(json.dumps({'id': 5, 'type': 'sentry', 'event': event, 'camera': camera, 'offset': offset}))
    ask('c' * 32, offset=FOOTAGE_BATCH)
    header, body = self.read(messages)
    self.assertEqual((header['size'], body), (len(FOOTAGE), FOOTAGE[FOOTAGE_BATCH:]))
    self.assertEqual(source.opened, [('c' * 32, 'cabin')])
    ask('d' * 32)
    self.assertEqual(self.read(messages)[0]['status'], 404)
    peer, = channels.peers
    ask('../secret')
    self.assertTrue(peer.closed.wait(5))

  def test_owner_answers_pass_through(self):
    _, channel, messages = self.connect(FakeReplay(batch=None))
    self.assertEqual(self.request(channel, messages)[0], {'id': 7, 'status': 202})
    _, channel, messages = self.connect(FakeReplay(error=ReplayHTTPError('media_evicted', 'Replay video changed; reconnect the video')))
    self.assertEqual(self.request(channel, messages, 8)[0],
                     {'id': 8, 'status': 409, 'error': 'Replay video changed; reconnect the video', 'code': 'media_evicted'})

  def test_signed_out_viewer_gets_no_media(self):
    replay = FakeReplay()
    signed_in = True
    _, channel, messages = self.connect(replay, current=lambda: signed_in)
    signed_in = False
    self.assertEqual(self.request(channel, messages)[0]['status'], 401)
    self.assertEqual(replay.requests, [])

  def test_close_stops_and_joins_every_viewer(self):
    channels, _, _ = self.connect(FakeReplay())
    peer, = channels.peers
    channels.close()
    self.assertFalse(peer.thread.is_alive())
    self.assertEqual(channels.peers, [])

  def test_hosted_page_can_stream_over_lan_without_relay(self):
    _, channel, messages = self.connect(FakeReplay(), remote=True)
    self.assertEqual(self.request(channel, messages)[1], DATA)

  def test_relay_only_viewer_gets_mapped_address(self):
    channels = ReplayChannels(FakeReplay(), self.root)
    offer = 'v=0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\na=candidate:1 1 UDP 1 104.30.1.1 3478 typ relay\r\n'
    mapped = 'a=candidate:2 1 UDP 1 8.8.8.8 1234 typ srflx raddr 192.168.1.2 rport 1234\r\n'
    with mock.patch.object(channels, 'connect') as connect, mock.patch('openpilot.starpilot.galaxy.replay_channel.ReplayPeer') as peer:
      peer.return_value.answer.return_value = mapped
      self.assertEqual(channels.open(offer, ('token', b'g'), lambda: True, relay=True)['sdp'], mapped)
      connect.assert_called_once_with(True)
      self.assertTrue(peer.call_args.kwargs['relayed'])

  def test_remote_offers_reject_public_only_candidates(self):
    channels = ReplayChannels(FakeReplay(), self.root)
    offer = 'v=0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\na=candidate:1 1 UDP 1 8.8.8.8 1234 typ host\r\n'
    with self.assertRaisesRegex(LiveRejected, 'Cloudflare relay'):
      channels.open(offer, ('token', b'g'), lambda: True, relay=True)
    self.assertEqual(channels.peers, [])

  def test_rejects_offers_without_a_data_channel(self):
    channels = ReplayChannels(FakeReplay(), self.root)
    for sdp in (None, '', 'v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n', 'v=0\r\n' + 'a' * 40000 + 'm=application'):
      with self.assertRaises(LiveRejected):
        channels.open(sdp, ('token', b'g'), lambda: True)
    self.assertEqual(channels.peers, [])


class FakeCandidate:
  class Type:
    Relayed, Host = 'relay', 'host'

  def __init__(self):
    self.kind = 'host'

  def type(self):
    return self.kind


class FakeConnection:
  def __init__(self, sent=0, kind='host'):
    self.sent, self.kind, self.closed = sent, kind, False

  def close(self):
    self.closed = True

  def bytes_sent(self):
    return self.sent

  def get_selected_candidate_pair(self, local, remote):
    remote.kind = self.kind
    return True


class ReplayMeterTest(unittest.TestCase):
  def setUp(self):
    directory = tempfile.TemporaryDirectory()
    self.addCleanup(directory.cleanup)
    self.root = directory.name
    patcher = mock.patch('libdatachannel.Candidate', FakeCandidate)
    patcher.start()
    self.addCleanup(patcher.stop)

  def peer(self, connection, clock):
    channels = ReplayChannels(FakeReplay(), self.root, clock=clock)
    peer = ReplayPeer.__new__(ReplayPeer)
    peer.channels, peer.pc, peer.counted, peer.current = channels, connection, 0, lambda: True
    peer.channel, peer.closed, peer.requests = mock.Mock(), threading.Event(), queue.Queue()
    peer.last_request = clock()
    channels.peers.append(peer)
    return peer

  def test_relayed_replay_bytes_count_toward_the_live_camera_allowance(self):
    connection = FakeConnection(5000)
    peer = self.peer(connection, lambda: 0.)
    self.assertFalse(peer.meter())
    self.assertEqual(relay_usage.used(self.root), 0)
    connection.kind, connection.sent = 'relay', 7000
    self.assertFalse(peer.meter())
    self.assertEqual(relay_usage.used(self.root), 2100)

  def test_used_allowance_disconnects_the_viewer(self):
    relay_usage.add(relay_usage.CAP_BYTES, self.root)
    times = iter(range(0, 1000, 10))
    peer = self.peer(FakeConnection(10, 'relay'), lambda: float(next(times)))
    peer.last_request = 0.
    peer.channel.is_open.return_value = True
    peer.run()
    peer.channel.send.assert_called_with(json.dumps({'type': 'disconnect', 'reason': 'relay_allowance'}))
    self.assertEqual(peer.channels.peers, [])
    self.assertTrue(peer.pc.closed)

  def test_idle_viewer_is_closed(self):
    times = iter([0., 0., 200., 200., 200.])
    peer = self.peer(FakeConnection(), lambda: next(times))
    peer.run()
    self.assertTrue(peer.pc.closed)
    peer.channel.send.assert_not_called()


if __name__ == '__main__':
  unittest.main()
