import itertools
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from openpilot.starpilot.sentry_mode.live import Buffer, Detector, Live, SECOND, still
from openpilot.starpilot.sentry_mode.notifications import message_text
from openpilot.starpilot.sentry_mode.storage import EventStore, StorageUnavailable
from openpilot.starpilot.galaxy.sentry_events import SentryEvents


def test_prior_only():
  buffer = Buffer()
  buffer.observe(SECOND, b"first", True)
  buffer.observe(11 * SECOND + 1, b"empty", False)
  assert buffer.evidence(11 * SECOND + 1) == (b"empty", {})
  buffer.observe(12 * SECOND, b"before", True)
  assert buffer.evidence(22 * SECOND) == (b"before", {"personAgeMs": 10000})
  buffer.observe(13 * SECOND, b"after", True)
  assert buffer.evidence(12 * SECOND) == (b"before", {"personAgeMs": 0})
  assert buffer.evidence(11 * SECOND) == (None, {})


def test_alert_before_clip_and_deletion(tmp_path):
  store = EventStore(tmp_path / "events")
  live = Live(store)
  live.until = 2**63
  live.buffer.observe(17 * SECOND, b"\xff\xd8person\xff\xd9", True)
  live.buffer.observe(20 * SECOND, b"\xff\xd8empty\xff\xd9", False)
  for i in range(21):
    live.buffer.append(i * SECOND, i % 5 == 0, bytes([i]))
  receipt = live.record("warning", 20 * SECOND, lambda: True)
  event = store.snapshot()["events"][0]
  assert "3.0 seconds earlier" in message_text(event)
  assert store.image(receipt.event_id, "wide") == b"\xff\xd8person\xff\xd9"
  assert not store.media(receipt.event_id)
  for i in range(21, 51):
    live.buffer.append(i * SECOND, i % 5 == 0, bytes([i]))
    live.save(i * SECOND)
  galaxy = SentryEvents(store)
  result = galaxy.snapshot()["events"][0]
  assert result["clip"] and result["personAgeMs"] == 3000
  assert galaxy.clip(receipt.event_id) == bytes(range(5, 51))
  store.delete(receipt.event_id)
  with pytest.raises(OSError):
    store.save_clip(receipt.event_id, [b"deleted"])
  with pytest.raises(StorageUnavailable):
    store.clip("../private")


def test_cabin_photo_is_saved_only_while_cabin_recording_is_on(tmp_path):
  from openpilot.starpilot.sentry_mode.preferences import Preferences
  live = Live(EventStore(tmp_path / "events"))
  live.until = 2**63
  live.cabin.observe(19 * SECOND, b"\xff\xd8cabin\xff\xd9", False)
  road = b"\xff\xd8road\xff\xd9"
  receipt = live.record("warning", 20 * SECOND, lambda: True, trigger="approach", jpeg=road)
  assert live.store.images(receipt.event_id) == ["wide"]
  live.preferences = Preferences(True, live=True, cabin=True)
  receipt = live.record("warning", 20 * SECOND, lambda: True, trigger="approach", jpeg=road)
  assert live.store.image(receipt.event_id, "cabin") == b"\xff\xd8cabin\xff\xd9"
  receipt = live.record("warning", 40 * SECOND, lambda: True, trigger="approach", jpeg=road)
  assert live.store.images(receipt.event_id) == ["wide"], "a stale photo is never used"


def test_a_camera_or_dsp_outage_is_logged_once(tmp_path):
  module = "openpilot.starpilot.sentry_mode.live."
  for work, source in (("vision", "openpilot.starpilot.sentry_mode.people.person_net"), ("cabin_stills", "msgq.visionipc.VisionIpcClient")):
    live = Live(EventStore(tmp_path / "events"))
    live.until = 60 * SECOND
    clock = itertools.count(0, SECOND)
    with patch.dict("sys.modules", cv2=Mock()), patch(source, side_effect=RuntimeError) as failing, \
         patch(module + "boot_ns", side_effect=lambda clock=clock: next(clock)), patch(module + "time.sleep"), patch(module + "cloudlog") as log:
      getattr(live, work)()
    assert failing.call_count > 3
    log.exception.assert_called_once()


def test_still_shrinks_a_padded_frame_and_rejects_a_short_one():
  cv2 = pytest.importorskip("cv2")
  import numpy as np
  frame = SimpleNamespace(width=1280, stride=1344, height=720, uv_offset=1344 * 736, data=bytes([128]) * (1344 * 1096))
  jpeg = still(cv2, frame)
  assert cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR).shape == (360, 640, 3)
  frame.data = b""
  assert still(cv2, frame) is None


def test_partial_clip_starts_with_keyframe():
  buffer = Buffer()
  buffer.append(1, False, b"unusable")
  buffer.append(2, True, b"key")
  buffer.pending["a"] = 3
  buffer.append(4, False, b"delta")
  assert not list(buffer.finish(5))
  assert list(buffer.finish(5, flush=True)) == [("a", [b"key", b"delta"])]


class FakeNet:
  def setInput(self, image):
    assert image.shape == (1, 12, 192, 320)

  def forward(self, names):
    import numpy as np
    from openpilot.starpilot.sentry_mode.people import OUTPUTS
    return [np.full(OUTPUTS[name], -1, np.float32) for name in names]


def test_detector_padded_luma():
  pytest.importorskip("cv2")
  detector = Detector(FakeNet())
  jpeg, person = detector.detect(SimpleNamespace(width=640, stride=672, height=360, uv_offset=672 * 368, data=bytes(672 * 548)), SECOND)
  assert not person and jpeg.startswith(b"\xff\xd8")
  assert detector.detect(SimpleNamespace(width=640, stride=672, height=360, data=b""), SECOND) is None

def test_quiet_scene_periodic_scan_and_motion_wakeup():
  pytest.importorskip("cv2")
  detector = Detector(FakeNet())
  frame = SimpleNamespace(width=640, stride=640, height=360, uv_offset=640 * 360, data=bytes(640 * 540))
  assert [i for i in range(11) if detector.detect(frame, i * SECOND // 5)] == [0, 5, 10]
  frame.data = bytes([100]) * (640 * 540)
  assert detector.detect(frame, 22 * SECOND // 10)
  assert detector.detect(frame, 24 * SECOND // 10)
  assert detector.detect(frame, 43 * SECOND // 10)
  assert detector.detect(frame, 45 * SECOND // 10) is None


def test_person_head_and_duplicate_suppression():
  pytest.importorskip("cv2")
  import numpy as np
  from openpilot.starpilot.sentry_mode.people import OUTPUTS, VEHICLES, decode
  heads = FakeNet().forward(OUTPUTS)
  for i in (0, 1):
    idx = (20 >> i) * (80 >> i) + (40 >> i)
    heads[3*i][idx] = [0, 0, np.log(8 >> i), np.log(16 >> i)]
    heads[3*i + 1][idx] = 4
    heads[3*i + 2][idx, 0] = 4 - i
  boxes = decode(heads, 640, 384)
  assert len(boxes) == 1
  assert boxes[0] == pytest.approx((0.45, 0.25, 0.1, 1/3))
  assert decode(heads, 640, 384, VEHICLES, 70) == []
  heads[2][20 * 80 + 40, 4] = heads[5][10 * 40 + 20, 4] = 5
  assert decode(heads, 640, 384) == [] and len(decode(heads, 640, 384, VEHICLES, 70)) == 1


def test_approach_then_linger_and_loss():
  from openpilot.starpilot.sentry_mode.tracking import Tracker
  tracker = Tracker()
  events = []
  for i in range(100):
    h = min(0.48, 0.20 + 0.025 * i)
    events.extend(tracker.update(i * SECOND // 5, [(0.45, 0.4, 0.15, h)]))
  assert events == ["approach", "linger"]
  tracker = Tracker()
  for i in range(24):
    assert tracker.update(i * SECOND, [(0.1 if i < 12 else 0.8, 0.1, 0.1, 0.4)]) == []
  assert tracker.update(40 * SECOND, [(0.8, 0.1, 0.1, 0.4)]) == []


def test_independent_alerts_and_muted_impact(tmp_path):
  from openpilot.starpilot.sentry_mode.preferences import Preferences
  live = Live(EventStore(tmp_path / "events"))
  live.until = 2**63
  live.buffer.alerts.extend([("approach", SECOND, b"a"), ("linger", SECOND, b"b")])
  assert live.next_alert(Preferences(True, live=True, linger=True), SECOND - 1) is None
  assert live.next_alert(Preferences(True, live=True, linger=True), SECOND) == ("linger", SECOND, b"b")
  live.record("warning", SECOND, lambda: True, trigger="impact", muted=True)
  assert live.store.snapshot()["events"][0]["muted"]
  assert SentryEvents(live.store).snapshot()["events"][0]["trigger"] == "impact"


def test_deep_idle_avoids_full_scans_and_wakes_on_scene_change():
  pytest.importorskip("cv2")
  detector = Detector(FakeNet())
  frame = SimpleNamespace(width=640, stride=640, height=360, uv_offset=640 * 360, data=bytes(640 * 540))
  assert detector.detect(frame, SECOND)
  assert detector.detect(frame, 12 * SECOND)
  assert detector.detect(frame, 13 * SECOND) is None
  assert detector.detect(frame, 14 * SECOND)
  frame.data = bytes([150]) * (640 * 540)
  assert detector.detect(frame, 142 * SECOND // 10)


def test_detector_respects_independent_score_thresholds():
  pytest.importorskip("cv2")
  from openpilot.starpilot.sentry_mode.preferences import Preferences

  class Scores(FakeNet):
    def forward(self, names):
      heads = super().forward(names)
      for category, score in ((1, -1.05), (0, 1.0)):
        idx = 20 * 80 + 20 + 30 * category
        heads[0][idx] = -5
        heads[0][idx, category] = score
        heads[3][idx] = [4, 8, 4, 8]
      return heads

  frame = SimpleNamespace(width=640, stride=640, height=384, uv_offset=640 * 384, data=bytes(640 * 576))
  for person, vehicle, expected in ((35, 70, (0, 1)), (25, 70, (1, 1)), (25, 80, (1, 0))):
    detector = Detector(Scores(), Preferences(vehicle=True, person_score=person, vehicle_score=vehicle))
    _, boxes = detector.detect(frame, SECOND)
    assert (len(boxes), len(detector.cars)) == expected
