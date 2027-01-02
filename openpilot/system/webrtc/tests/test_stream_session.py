import asyncio
import json
from pathlib import Path
import tempfile
import time
from unittest import mock

import fastcapnp as capnp
from openpilot.common.test import OpenpilotTestCase
from openpilot.cereal import messaging, log
from teleoprtc.tracks import VIDEO_CLOCK_RATE

from openpilot.system.webrtc.device.messaging import CerealOutgoingMessageProxy, CerealIncomingMessageProxy
from openpilot.starpilot.galaxy import relay_usage
from openpilot.system.webrtc.webrtcd import ServerState, StreamSession, handle_get_stream
from openpilot.system.webrtc.device.video import LiveStreamVideoStreamTrack


class FakeCandidate:
  class Type:
    Host, Relayed = 'host', 'relay'

  def type(self):
    return self.kind


class FakeConnection:
  sent, kind = 0, 'host'

  def bytes_sent(self):
    return self.sent

  def get_selected_candidate_pair(self, local, remote):
    local.kind, remote.kind = 'host', self.kind
    return True


def metered_session(test, mocker):
  directory = tempfile.TemporaryDirectory()
  test.addCleanup(directory.cleanup)
  root = Path(directory.name)
  mocker.patch('libdatachannel.Candidate', FakeCandidate)
  mocker.patch('openpilot.starpilot.storage.galaxy_storage_root', lambda: root)
  mocker.patch.object(relay_usage, 'month', lambda now=None: '2026-12')
  session = StreamSession.__new__(StreamSession)
  session.metered_bytes = 0
  session.stream = mocker.Mock(peer_connection=FakeConnection())
  return session, root


class TestStreamSession(OpenpilotTestCase):
  def setup_method(self):
    self.loop = asyncio.new_event_loop()

  def teardown_method(self):
    self.loop.stop()
    self.loop.close()

  def test_outgoing_proxy(self, mocker):
    test_msg = log.Event.new_message()
    test_msg.logMonoTime = 123
    test_msg.valid = True
    test_msg.aolSafetyWire = b"test"
    expected_dict = {"type": "aolSafetyWire", "logMonoTime": 123, "valid": True, "data": "test"}
    expected_json = json.dumps(expected_dict).encode()

    channel = mocker.Mock()
    channel.is_open.return_value = True
    proxy = CerealOutgoingMessageProxy(["aolSafetyWire"])
    def mocked_update(t):
      proxy.sm.update_msgs(0, [test_msg])

    mocker.patch.object(messaging.SubMaster, "update", side_effect=mocked_update)
    proxy.add_channel(channel)

    proxy.update()

    channel.send.assert_called_once_with(expected_json)

  def test_outgoing_proxy_raw(self, mocker):
    pm = messaging.PubMaster(["aolSafetyWire"])
    proxy = CerealOutgoingMessageProxy(["aolSafetyWire"], raw=True)
    channel = mocker.Mock()
    channel.is_open.return_value = True
    channel.max_message_size.return_value = 1024
    proxy.add_channel(channel)

    small = messaging.new_message(None, aolSafetyWire=b"test").to_bytes()
    big = messaging.new_message(None, aolSafetyWire=bytes(2048)).to_bytes()
    pm.send("aolSafetyWire", small)
    pm.send("aolSafetyWire", big)
    proxy.update()

    # raw capnp bytes are passed through, messages bigger than the channel's max are dropped
    channel.send.assert_called_once_with(small)

  def test_incoming_proxy(self, mocker):
    tested_msgs = [
      {"type": "aolSafetyWire", "data": "test"}, # primitive
      {"type": "can", "data": [{"address": 0, "dat": "", "src": 0}]}, # list
      {"type": "testJoystick", "data": {"axes": [0, 0], "buttons": [False]}}, # dict
    ]

    mocked_pubmaster = mocker.MagicMock(spec=messaging.PubMaster)

    proxy = CerealIncomingMessageProxy(mocked_pubmaster)

    for msg in tested_msgs:
      for encoded in (json.dumps(msg), json.dumps(msg).encode()):
        proxy.send(encoded)

        mocked_pubmaster.send.assert_called_once()
        mt, md = mocked_pubmaster.send.call_args.args
        msg_type = msg["type"]
        assert isinstance(msg_type, str)
        assert mt == msg_type
        assert isinstance(md, capnp._DynamicStructBuilder)
        assert hasattr(md, msg_type)

        mocked_pubmaster.reset_mock()

  def test_livestream_track(self, mocker):
    fake_msg = messaging.new_message("livestreamCabinEncodeData")

    config = {"receive.return_value": fake_msg.to_bytes()}
    mocker.patch("msgq.SubSocket", spec=True, **config)
    track = LiveStreamVideoStreamTrack("driver")

    assert track.id.startswith("driver")

    for i in range(5):
      packet = self.loop.run_until_complete(track.recv())
      if i == 0:
        start_ns = time.monotonic_ns()
        start_pts = packet.pts
      assert abs(i + packet.pts - (start_pts + (((time.monotonic_ns() - start_ns) * VIDEO_CLOCK_RATE) // 1_000_000_000))) < 450 #5ms
      assert bytes(packet) == b""

  def test_watched_camera_is_kept_on_while_sentry_runs(self, mocker):
    config = {"receive.return_value": messaging.new_message("livestreamNarrowRoadEncodeData").to_bytes()}
    mocker.patch("msgq.SubSocket", spec=True, **config)
    keep = mocker.patch("openpilot.system.webrtc.device.video.request_camera")
    track = LiveStreamVideoStreamTrack("wideRoad")
    self.loop.run_until_complete(track.recv())
    keep.assert_not_called()
    track.switch_camera("road")
    for _ in range(3):
      self.loop.run_until_complete(track.recv())
    keep.assert_called_once_with("narrow")

  def test_stream_rejects_non_json_content_type(self):
    response = self.loop.run_until_complete(handle_get_stream(ServerState(), b"{}", "text/plain"))

    assert response == (415, b'{"error": "unsupported media type"}', "application/json; charset=utf-8")

  def test_relay_meter_counts_only_relayed_video_and_stops_at_the_cap(self, mocker):
    session, root = metered_session(self, mocker)
    connection = session.stream.peer_connection
    connection.sent = 5000
    assert not session.meter_once()
    assert relay_usage.used(root) == 0
    connection.kind, connection.sent = 'relay', 7000
    assert not session.meter_once()
    assert relay_usage.used(root) == 2100
    connection.sent = 7000 + relay_usage.CAP_BYTES
    assert session.meter_once()

  def test_relay_meter_logs_a_failure_once_per_streak(self, mocker):
    session, _ = metered_session(self, mocker)
    session.logger = mocker.Mock()
    session.stop = mock.AsyncMock()
    mocker.patch.object(session, 'meter_once', side_effect=[OSError(), OSError(), False, RuntimeError(), True])
    real_sleep = asyncio.sleep
    mocker.patch('asyncio.sleep', mock.AsyncMock())

    async def run():
      await session.relay_meter()
      await real_sleep(0)
    self.loop.run_until_complete(run())
    assert session.logger.exception.call_count == 2
    session.stop.assert_awaited_once()
